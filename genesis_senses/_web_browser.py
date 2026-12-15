"""Optional Chromium worker. The browser itself receives no network or profile."""

import base64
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

from .errors import SensesError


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

    def handle(route):
        nonlocal first, remaining, requests
        request = route.request
        if first and request.url == page_url and request.resource_type == "document" and request.method == "GET":
            first = False
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if (not remaining or requests >= 12 or monotonic() >= deadline or request.method != "GET"
                or request.resource_type not in _ASSET_TYPES or urlsplit(request.url).hostname != host):
            route.abort()
            return
        requests += 1
        try:
            normalized, _ = _url(request.url, {host})
            _, mime, payload = _download(normalized, {host}, limit=min(remaining, 768 * 1024), deadline=deadline)
            remaining -= len(payload)
            route.fulfill(status=200, content_type=mime or "application/octet-stream", body=payload)
        except (SensesError, ValueError):
            route.abort()

    return handle


def _capture(data):
    from playwright.sync_api import sync_playwright

    url = data["url"] or "https://senses.invalid/in-memory"
    with tempfile.TemporaryDirectory(prefix="senses-browser-") as temporary, sync_playwright() as browser_tools:
        binary = data["chromium"] or browser_tools.chromium.executable_path
        if not data["chromium"] and not Path(binary).is_file():
            candidate = next(Path(binary).parent.parent.parent.glob("chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"), None)
            if candidate is not None:
                binary = str(candidate)
        wrapper = _launcher(Path(temporary), binary)
        browser = browser_tools.chromium.launch(executable_path=wrapper, headless=True, timeout=6500,
                                                args=["--disable-gpu", "--no-proxy-server", "--disable-dev-shm-usage",
                                                      "--js-flags=--max-old-space-size=128"])
        try:
            session = browser.new_context(viewport=_VIEWPORT, accept_downloads=False, service_workers="block")
            session.route("**/*", _router(url, data["html"], data["assets"]))
            page = session.new_page()
            page.on("dialog", lambda dialog: dialog.dismiss())
            if page.evaluate("""() => {
                const heading = document.body.appendChild(document.createElement('h1'));
                const style = document.head.appendChild(document.createElement('style'));
                return [heading, document.head, style].map(node => getComputedStyle(node).display);
            }""") != ["block", "none", "none"]:
                raise SensesError("unavailable", "Browser user-agent styles could not be loaded")
            page.goto(url, wait_until="domcontentloaded", timeout=6500)
            page.wait_for_timeout(350)
            dom = page.evaluate(_VISIBLE_DOM)
            if dom is None:
                raise SensesError("limit", "Rendered DOM exceeds the capture limit")
            accessibility = page.locator("body").aria_snapshot(timeout=3000)[:12000]
            screenshot = None
            if data["screenshot"]:
                png = page.screenshot(animations="disabled", timeout=3500)
                if len(png) > 512 * 1024:
                    raise SensesError("limit", "Browser screenshot exceeds the capture limit")
                screenshot = base64.b64encode(png).decode("ascii")
            return {"dom": dom, "ui": page.evaluate(_ASSESS), "accessibility": accessibility,
                    "screenshot": screenshot, "viewport": _VIEWPORT, "runtime": browser.version}
        finally:
            browser.close()


def _worker():
    try:
        data = json.loads(sys.stdin.buffer.read())
        result = {"capture": _capture(data)}
    except SensesError as error:
        result = {"error": error.code}
    except Exception:
        result = {"error": "unavailable"}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


def capture(html, *, url, assets, screenshot, settings):
    """Run the browser worker with a hard deadline and a disposable home."""
    executable = settings.get("chromium")
    if executable is not None and (not isinstance(executable, str) or not Path(executable).is_absolute()):
        raise SensesError("invalid_request", "Chromium executable must be an absolute trusted setting")
    install_root = settings.get("web_browsers_path") or str(Path.home() / ".cache" / "ms-playwright")
    if not isinstance(install_root, str) or not Path(install_root).is_absolute():
        raise SensesError("invalid_request", "Browser install path must be an absolute trusted setting")
    payload = json.dumps({"html": html, "url": url, "assets": assets, "screenshot": screenshot,
                          "chromium": executable}, ensure_ascii=False).encode("utf-8")
    entry = "import sys; sys.path.insert(0, sys.argv[1]); from genesis_senses._web_browser import _worker; _worker()"
    with tempfile.TemporaryDirectory(prefix="senses-web-home-") as home:
        environment = {"PATH": "/usr/bin:/bin", "HOME": home, "TMPDIR": home, "LANG": "C.UTF-8",
                       "PLAYWRIGHT_BROWSERS_PATH": install_root}
        process = subprocess.Popen([sys.executable, "-IB", "-c", entry, str(Path(__file__).resolve().parents[1])],
                                   env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            raw, _ = process.communicate(payload, timeout=16)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise SensesError("unavailable", "Browser capture deadline exceeded") from None
    try:
        response = json.loads(raw)
    except (ValueError, UnicodeError):
        response = {"error": "unavailable"}
    if process.returncode != 0 or "capture" not in response:
        code = response.get("error", "unavailable")
        raise SensesError(code, "Isolated Chromium capture failed")
    return response["capture"]
