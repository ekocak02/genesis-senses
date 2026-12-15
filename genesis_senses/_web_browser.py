"""Optional Chromium worker. The browser itself receives no network or profile."""

import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from time import monotonic
from urllib.parse import urlsplit

from .errors import ERROR_CODES, SensesError


_VIEWPORT = {"width": 960, "height": 540}
_ASSET_TYPES = {"script", "stylesheet", "image", "font", "xhr", "fetch"}
_VISIBLE_DOM = r"""() => {
    const source = document.querySelectorAll('*');
    if (source.length > 24000) return null;
    const copy = document.documentElement.cloneNode(true);
    const nodes = [copy, ...copy.querySelectorAll('*')];
    for (let index = 0; index < source.length; index++) {
        const css = getComputedStyle(source[index]);
        const hidden = ['hidden', 'collapse'].includes(css.visibility) || css.display === 'none' ||
                       Number(css.opacity) === 0;
        nodes[index].removeAttribute('data-senses-unpainted');
        if (hidden) nodes[index].setAttribute('data-senses-unpainted', '');
        if (source[index] instanceof HTMLOptionElement)
            nodes[index].toggleAttribute('selected', source[index].selected);
    }
    const html = copy.outerHTML;
    return html.length <= 4000000 ? html : null;
}"""
_ASSESS = r"""() => [...document.querySelectorAll('[id]')].slice(0, 512).map(node => {
    const rect = node.getBoundingClientRect();
    const css = getComputedStyle(node);
    const center = [rect.x + rect.width / 2, rect.y + rect.height / 2];
    const visible = node.getClientRects().length > 0 && rect.width > 0 && rect.height > 0 &&
        !['hidden', 'collapse'].includes(css.visibility) && Number(css.opacity) !== 0;
    const inViewport = visible && center[0] >= 0 && center[1] >= 0 &&
        center[0] < innerWidth && center[1] < innerHeight;
    const hit = inViewport ? document.elementFromPoint(...center) : null;
    const covered = Boolean(inViewport && hit && !node.contains(hit));
    const disabled = node.matches(':disabled') || Boolean(node.closest('[aria-disabled="true"]'));
    const pointer = Boolean(inViewport && hit && node.contains(hit) && css.pointerEvents !== 'none');
    const round = number => Math.round(number * 100) / 100;
    return {id: node.id.slice(0, 256), tag: node.tagName.toLowerCase(), visible, disabled,
        covered, in_viewport: inViewport, interactable_at_center: pointer && !disabled,
        bounds: [rect.x, rect.y, rect.width, rect.height].map(round)};
})"""
_DOM_AND_UI = f"""() => {{
    const dom = ({_VISIBLE_DOM})();
    return [dom, dom === null ? [] : ({_ASSESS})()];
}}"""


@asynccontextmanager
async def _closing(resource):
    try:
        yield resource
    finally:
        await resource.close()


def _launcher(directory, executable):
    cage = shutil.which("bwrap")
    path = Path(executable).resolve(strict=True)
    if not cage or not path.is_file() or not os.access(path, os.X_OK):
        raise SensesError("unavailable", "A Chromium executable and Linux bubblewrap are required")
    # Bind only known Chromium companion files from the installation directory.
    command = [cage, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--cap-drop", "ALL",
               "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--dir", "/tmp/profile",
               "--setenv", "HOME", "/tmp/profile", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8",
               "--ro-bind", "/usr", "/usr", "--dir", "/browser"]
    for name in ("/bin", "/lib", "/lib64"):
        if os.path.islink(name):
            command.extend(("--symlink", os.readlink(name), name))
        elif os.path.isdir(name):
            command.extend(("--ro-bind", name, name))
    for name in ("/etc/fonts", "/etc/ld.so.cache"):
        if os.path.exists(name):
            command.extend(("--ro-bind", name, name))
    command.extend(("--ro-bind", str(path), "/browser/" + path.name))
    resource_names = {"icudtl.dat", "v8_context_snapshot.bin", "snapshot_blob.bin", "libffmpeg.so", "libEGL.so",
                      "libGLESv2.so", "libvulkan.so.1", "libvk_swiftshader.so", "vk_swiftshader_icd.json",
                      "chrome_crashpad_handler", "resources.pak", "chrome_100_percent.pak", "chrome_200_percent.pak",
                      "headless_command_resources.pak", "headless_lib_data.pak", "headless_lib_strings.pak",
                      "locales", "hyphen-data"}
    for name in sorted(resource_names):
        resource = path.parent / name
        if (resource.is_file() or (name in {"locales", "hyphen-data"} and resource.is_dir())) and not resource.is_symlink():
            command.extend(("--ro-bind", str(resource), "/browser/" + name))
    command.extend(("--chdir", "/browser", "--", "/browser/" + path.name))
    wrapper = directory / "browser"
    wrapper.write_text("#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n', encoding="utf-8")
    wrapper.chmod(0o700)
    return str(wrapper)


def _router(page_url, html, assets):
    from .web import _download, _url

    first = True
    remaining = (2 * 1024 * 1024) if assets else 0
    requests = 0
    deadline = monotonic() + 5
    host = urlsplit(page_url).hostname

    async def handle(route):
        nonlocal first, remaining, requests
        request = route.request
        if first and request.url == page_url and request.resource_type == "document" and request.method == "GET":
            first = False
            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if (not remaining or requests >= 12 or monotonic() >= deadline or request.method != "GET"
                or request.resource_type not in _ASSET_TYPES or urlsplit(request.url).hostname != host):
            await route.abort()
            return
        requests += 1
        try:
            normalized, _ = _url(request.url, {host})
            _, mime, payload = _download(normalized, {host}, limit=min(remaining, 768 * 1024), deadline=deadline)
            remaining -= len(payload)
            await route.fulfill(status=200, content_type=mime or "application/octet-stream", body=payload)
        except (SensesError, ValueError):
            await route.abort()

    return handle


async def _snapshot_page(page, *, screenshot, check_stability):
    for _ in range(2 if check_stability else 1):
        moment = await page.evaluate(_DOM_AND_UI)
        dom, ui = moment
        if dom is None:
            raise SensesError("limit", "Rendered DOM exceeds the capture limit")
        accessibility = (await page.locator("body").aria_snapshot(timeout=3000))[:12000]
        image = None
        if screenshot:
            png = await page.screenshot(animations="disabled", timeout=3500)
            if len(png) > 512 * 1024:
                raise SensesError("limit", "Browser screenshot exceeds the capture limit")
            image = base64.b64encode(png).decode("ascii")
        if not check_stability or moment == await page.evaluate(_DOM_AND_UI):
            return {"dom": dom, "ui": ui, "accessibility": accessibility, "screenshot": image}
    raise SensesError("stale", "Browser page changed during the capture")


async def _capture_page(browser, data, *, check_stability):
    url = data["url"] or "https://senses.invalid/in-memory"
    context = await browser.new_context(viewport=_VIEWPORT, accept_downloads=False, service_workers="block")
    async with _closing(context) as session:
        await session.route("**/*", _router(url, data["html"], data["assets"]))
        page = await session.new_page()

        async def dismiss(dialog):
            await dialog.dismiss()

        page.on("dialog", dismiss)
        if await page.evaluate("""() => {
            const heading = document.body.appendChild(document.createElement('h1'));
            const style = document.head.appendChild(document.createElement('style'));
            return [heading, document.head, style].map(node => getComputedStyle(node).display);
        }""") != ["block", "none", "none"]:
            raise SensesError("unavailable", "Browser user-agent styles could not be loaded")
        await page.goto(url, wait_until="domcontentloaded", timeout=6500)
        await page.wait_for_timeout(350)
        snapshot = await _snapshot_page(page, screenshot=data["screenshot"], check_stability=check_stability)
        return snapshot | {"viewport": _VIEWPORT, "runtime": browser.version}


async def _capture_jobs(browser, jobs, *, parallel):
    parallel = parallel is True and len(jobs) > 1 and all(job["url"] is None and job["assets"] is False for job in jobs)

    async def one(index, job):
        try:
            result = {"capture": await _capture_page(browser, job, check_stability=parallel)}
        except SensesError as error:
            result = {"error": error.code}
        except Exception:
            result = {"error": "unavailable"}
        return {"index": index, **result}

    if not parallel:
        for index, job in enumerate(jobs):
            yield await one(index, job)
        return

    slots = asyncio.Semaphore(2)

    async def limited(index, job):
        async with slots:
            return await one(index, job)

    tasks = [limited(index, job) for index, job in enumerate(jobs)]
    for completed in asyncio.as_completed(tasks):
        yield await completed


async def _captures(data):
    from playwright.async_api import async_playwright

    with tempfile.TemporaryDirectory(prefix="senses-browser-") as temporary:
        async with async_playwright() as browser_tools:
            browser = await _launch(browser_tools, temporary, data["chromium"])
            async with _closing(browser):
                async for result in _capture_jobs(browser, data["jobs"], parallel=data.get("parallel", False)):
                    yield result


async def _launch(browser_tools, temporary, executable):
    binary = executable or browser_tools.chromium.executable_path
    if not executable and not Path(binary).is_file():
        candidate = next(Path(binary).parent.parent.parent.glob(
            "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"), None)
        if candidate is not None:
            binary = str(candidate)
    wrapper = _launcher(Path(temporary), binary)
    return await browser_tools.chromium.launch(executable_path=wrapper, headless=True, timeout=6500,
                                               args=["--disable-gpu", "--no-proxy-server", "--disable-dev-shm-usage",
                                                     "--js-flags=--max-old-space-size=128"])


def _worker():
    data = json.loads(sys.stdin.buffer.read())

    async def publish():
        async for result in _captures(data):
            print(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")), flush=True)

    asyncio.run(publish())


def _worker_results(raw, count):
    error = SensesError("unavailable", "Isolated Chromium capture did not complete")
    results = [error] * count
    seen = set()
    for line in raw.split(b"\n")[:-1]:
        try:
            result = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        index = result.get("index") if isinstance(result, dict) else None
        if type(index) is not int or not 0 <= index < count:
            continue
        if index in seen:
            results[index] = error
            continue
        seen.add(index)
        if result.keys() == {"index", "capture"} and isinstance(result["capture"], dict):
            results[index] = result["capture"]
        elif result.keys() == {"index", "error"} and isinstance(result["error"], str) and result["error"] in ERROR_CODES:
            results[index] = SensesError(result["error"], "Isolated Chromium capture failed")
    return results


def capture_many(jobs, *, settings, parallel=False):
    """Run one disposable Chromium worker and keep only completed captures."""
    executable = settings.get("chromium")
    if executable is not None and (not isinstance(executable, str) or not Path(executable).is_absolute()):
        raise SensesError("invalid_request", "Chromium executable must be an absolute trusted setting")
    install_root = settings.get("web_browsers_path") or str(Path.home() / ".cache" / "ms-playwright")
    if not isinstance(install_root, str) or not Path(install_root).is_absolute():
        raise SensesError("invalid_request", "Browser install path must be an absolute trusted setting")
    payload = json.dumps({"jobs": jobs, "chromium": executable, "parallel": parallel}, ensure_ascii=False).encode("utf-8")
    entry = "import sys; sys.path.insert(0, sys.argv[1]); from genesis_senses._web_browser import _worker; _worker()"
    with tempfile.TemporaryDirectory(prefix="senses-web-home-") as home:
        environment = {"PATH": "/usr/bin:/bin", "HOME": home, "TMPDIR": home, "LANG": "C.UTF-8",
                       "PLAYWRIGHT_BROWSERS_PATH": install_root}
        process = subprocess.Popen([sys.executable, "-IB", "-c", entry, str(Path(__file__).resolve().parents[1])],
                                   env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        timed_out = False
        try:
            raw, _ = process.communicate(payload, timeout=16)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raw, _ = process.communicate()
    if len(jobs) == 1 and (timed_out or process.returncode != 0):
        raw = b""
    return _worker_results(raw, len(jobs))


def capture(html, *, url, assets, screenshot, settings):
    """Run one capture with the regular isolated browser deadline."""
    result, = capture_many([{"html": html, "url": url, "assets": assets, "screenshot": screenshot}], settings=settings)
    if isinstance(result, SensesError):
        raise result
    return result
