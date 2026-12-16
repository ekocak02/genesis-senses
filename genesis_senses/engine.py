"""Read-only Senses dispatch, scoped source snapshots, and observation envelopes."""

from contextlib import ExitStack
from datetime import datetime, timezone
import errno
from hashlib import sha256
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import stat
from urllib.parse import urlsplit
from zipfile import ZipFile

from . import changes, providers, text
from .errors import ERROR_CODES, SensesError


SCHEMA = "senses.v1"
DEFAULT_BUDGET = 8192
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MODES = ("discover", "inspect", "extract")
_COMMANDS = (*MODES, "passport", "compare")
_KINDS = {"extraction", "measurement", "detection", "interpretation", "inference", "change", "uncertainty"}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_HOST = re.compile(r"[a-z\d](?:[a-z\d.-]*[a-z\d])?", re.ASCII)
_REQUIRED = {"kind", "location", "value", "method", "method_version", "limitations"}
_OPTIONAL = {"unit", "uncertainty", "valid_at"}
_OBSERVATION_FIELDS = _REQUIRED | {"id", "source", "observed_at", "unit", "uncertainty"}
_RESPONSE_FIELDS = {"schema", "ok", "source", "observations", "truncated"}
_PROVIDERS = ("office", "vision", "media", "web", "formats")
_PLAIN_TEXT_BASENAMES = {"LICENSE", "SHA256SUMS"}
_EXTRAS = {"office": (), "vision": ("pypdfium2", "Pillow"), "media": ("av", "faster-whisper"),
           "web": ("playwright",), "formats": ("PyYAML",)}


def _require(condition, code="invalid_request", message="Invalid Senses request"):
    if not condition:
        raise SensesError(code, message)


def _encoded(value, *, sort=False):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=sort, separators=(",", ":")).encode("utf-8")


def _digest(value):
    return sha256(_encoded(value, sort=True)).hexdigest()


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _source(data):
    source = data.get("source")
    _require(type(source) is dict and source.keys() in ({"id", "path"}, {"id", "url"}))
    identifier = source["id"]
    _require(type(identifier) is str and 0 < len(identifier) <= 128 and identifier.strip() and "\0" not in identifier)
    return source


def _local_path(path):
    _require(type(path) is str and 0 < len(path) <= 4096 and "\0" not in path and "\\" not in path,
             "denied", "Source path is outside the allowed workspace")
    parts = path.split("/")
    _require(all(part not in ("", ".", "..") for part in parts), "denied", "Source path is outside the allowed workspace")
    return parts


def _read_file(root, parts, maximum, *, with_generation=False):
    _require(os.name == "posix" and hasattr(os, "O_NOFOLLOW"), "unavailable", "Scoped file access is unavailable")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        _require(root.resolve(strict=True) == root, "denied", "Workspace path must identify an independent directory")
        with ExitStack() as stack:
            directory = os.open(root, directory_flags)
            stack.callback(os.close, directory)
            workspace = os.fstat(directory) if with_generation else None
            ancestors = []
            for part in parts[:-1]:
                opened = os.open(part, directory_flags, dir_fd=directory)
                stack.callback(os.close, opened)
                ancestors.append((directory, part, opened))
                directory = opened
            expected = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            _require(stat.S_ISREG(expected.st_mode) and expected.st_nlink == 1,
                     "denied", "Source is not an independent regular file")
            _require(expected.st_size <= maximum, "limit", "Source exceeds the byte limit")
            fd = os.open(parts[-1], file_flags, dir_fd=directory)
            stack.callback(os.close, fd)
            before = os.fstat(fd)
            _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "denied", "Source is not an independent regular file")
            _require(_stamp(expected) == _stamp(before), "stale", "Source changed while it was being opened")
            _require(before.st_size <= maximum, "limit", "Source exceeds the byte limit")
            content = bytearray()
            while chunk := os.read(fd, min(1024 * 1024, before.st_size + 1 - len(content))):
                content.extend(chunk)
                _require(len(content) <= maximum, "limit", "Source exceeds the byte limit")
            try:
                _require(len(content) == before.st_size and _stamp(os.fstat(fd)) == _stamp(before)
                         and _stamp(os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)) == _stamp(before),
                         "stale", "Source changed while it was being read")
                for parent, part, opened in ancestors:
                    _require(os.path.samestat(os.stat(part, dir_fd=parent, follow_symlinks=False), os.fstat(opened)),
                             "stale", "Source location changed while it was being read")
            except FileNotFoundError as error:
                raise SensesError("stale", "Source location changed while it was being read") from error
            if not with_generation:
                return bytes(content)
            directory_ids = [(workspace.st_dev, workspace.st_ino)]
            for _, _, opened in ancestors:
                info = os.fstat(opened)
                directory_ids.append((info.st_dev, info.st_ino))
            generation = _digest(["senses.local-generation.v1", directory_ids, _stamp(before)])
            return bytes(content), generation
    except FileNotFoundError as error:
        raise SensesError("not_found", "Source was not found") from error
    except OSError as error:
        code = "denied" if error.errno in (errno.ELOOP, errno.ENOTDIR, errno.EACCES, errno.EPERM) else "unavailable"
        raise SensesError(code, "Scoped source could not be opened") from error


def _host(value):
    _require(type(value) is str and 0 < len(value) <= 253)
    host = value.rstrip(".").lower()
    _require(_HOST.fullmatch(host) and ".." not in host)
    return host


def _web_target(url, hosts):
    _require(type(url) is str and 0 < len(url) <= 4096 and not any(ord(char) <= 32 for char in url),
             "denied", "Only authorized HTTPS URLs are supported")
    try:
        target = urlsplit(url)
        permitted = (target.scheme == "https" and target.hostname is not None and target.username is None
                     and target.password is None and target.port in (None, 443) and _host(target.hostname) in hosts)
    except ValueError:
        permitted = False
    _require(permitted, "denied", "Only authorized HTTPS URLs are supported")
    return target


def _provider(name):
    try:
        return import_module(f".{name}", __package__)
    except ModuleNotFoundError as error:
        code = "unsupported" if error.name == f"{__package__}.{name}" else "unavailable"
        raise SensesError(code, "Requested source provider is unavailable") from error
    except ImportError as error:
        raise SensesError("unavailable", "Requested source provider is unavailable") from error


def _reader(suffix):
    if suffix in text.SUFFIXES:
        return text
    for name in _PROVIDERS:
        try:
            module = _provider(name)
        except SensesError:
            continue
        if suffix in getattr(module, "SUFFIXES", ()):
            _require(callable(getattr(module, "read", None)), "unavailable", "Requested source provider is unavailable")
            return module
    raise SensesError("unsupported", "No reader supports this source format")


def _settings(value):
    _require(value is None or type(value) is dict)
    settings = (value or {}).copy()
    maximum = settings.get("max_source_bytes", MAX_SOURCE_BYTES)
    _require(type(maximum) is int and 0 < maximum <= 2**31)
    return settings, maximum


def _settings_digest(settings):
    def path(value):
        if isinstance(value, os.PathLike):
            return os.fspath(value)
        raise TypeError("Trusted settings must contain data or paths")

    raw = json.dumps(settings, ensure_ascii=False, sort_keys=True, allow_nan=False, default=path).encode("utf-8")
    return sha256(raw).hexdigest()


def _observe(row, source, binding, now, generation=None):
    _require(type(row) is dict and _REQUIRED <= row.keys() <= _REQUIRED | _OPTIONAL
             and type(row["kind"]) is str and row["kind"] in _KINDS
             and type(row["location"]) is dict and type(row["method"]) is str and bool(row["method"].strip())
             and type(row["method_version"]) is str and bool(row["method_version"].strip())
             and type(row["limitations"]) is list and all(type(item) is str for item in row["limitations"])
             and ("unit" not in row or row["unit"] is None or type(row["unit"]) is str)
             and ("valid_at" not in row or type(row["valid_at"]) is str),
             "unavailable", "Provider returned an invalid observation")
    payload = {"unit": None, "uncertainty": None} | row
    try:
        identity = _digest([binding, source, payload] if generation is None else [binding, source, generation, payload])
    except (TypeError, ValueError, RecursionError) as error:
        raise SensesError("unavailable", "Provider returned an invalid observation") from error
    return {"id": identity, "source": source.copy(), "observed_at": now} | payload


def _reply(source, observations, budget, generation=None):
    selected, size = [], 2
    for row in observations:
        size += len(_encoded(row)) + bool(selected)
        if size > budget:
            _require(bool(selected), "limit", "The first observation exceeds the budget; select a smaller position or raise the budget")
            break
        selected.append(row)
    response = {"schema": SCHEMA, "ok": True, "source": source, "observations": selected,
                "truncated": len(selected) < len(observations)}
    if generation is not None:
        response["generation"] = generation
    return response


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _main_source(source, root, hosts, options, settings, maximum):
    generation = None
    if "path" in source:
        _require(root is not None, "denied", "Filesystem access requires an authorized workspace")
        path = source["path"]
        parts = _local_path(path)
        suffix = ".txt" if parts[-1] in _PLAIN_TEXT_BASENAMES else PurePosixPath(path).suffix.lower()
        reader = _reader(suffix)
        content, generation = _read_file(root, parts, maximum, with_generation=True)
        if suffix in (".html", ".htm") and hasattr(reader, "prepare"):
            content = reader.prepare(content, options=options, settings=settings)
    else:
        url = source["url"]
        target = _web_target(url, hosts)
        suffix = ".pdf" if PurePosixPath(target.path).suffix.lower() == ".pdf" else ".html"
        web = _provider("web")
        reader = _reader(suffix)
        settings["url"] = url
        content = web.fetch(url, allow_hosts=hosts, options=options, settings=settings)
    _require(isinstance(content, bytes), "unavailable", "Provider returned invalid source bytes")
    _require(len(content) <= maximum, "limit", "Source exceeds the byte limit")
    return content, suffix, reader, generation


def _baseline(value, source, binding):
    local = "path" in source
    allowed = _RESPONSE_FIELDS | ({"generation"} if local else set())
    valid = (type(value) is dict and _RESPONSE_FIELDS <= value.keys() <= allowed and value["schema"] == SCHEMA
             and value["ok"] is True and value["truncated"] is False and type(value["source"]) is dict
             and value["source"].keys() == {"id", "revision"} and value["source"]["id"] == source["id"]
             and type(value["source"]["revision"]) is str and _DIGEST.fullmatch(value["source"]["revision"])
             and type(value["observations"]) is list and bool(value["observations"]))
    _require(valid, "invalid_request", "Compare requires a complete prior extract envelope for this source")
    generation = value.get("generation")
    if local:
        _require(type(generation) is str and _DIGEST.fullmatch(generation), "stale",
                 "Previous local evidence does not include a valid generation")
    for row in value["observations"]:
        _require(type(row) is dict and _OBSERVATION_FIELDS <= row.keys() <= _OBSERVATION_FIELDS | {"valid_at"}
                 and row["source"] == value["source"] and type(row["observed_at"]) is str,
                 "invalid_request", "Previous observation is invalid")
        evidence = {key: item for key, item in row.items() if key not in ("source", "id", "observed_at")}
        _require(_observe(evidence, value["source"], binding, row["observed_at"], generation) == row,
                 "stale", "Previous observations do not match this source, selector or permission scope")
    return value


def _extra_status(name):
    try:
        return {"status": "installed", "version": version(name)}
    except PackageNotFoundError:
        return {"status": "unavailable"}


def _document_fixture():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body><w:p><w:r><w:t>passport</w:t></w:r></w:p></w:body></w:document>')
    return stream.getvalue()


def _format_dependency(provider, suffix):
    if provider == "vision":
        return "pypdfium2" if suffix == ".pdf" else None if suffix == ".svg" else "Pillow"
    if provider == "media" and suffix not in (".srt", ".vtt"):
        return "av"
    if provider == "formats" and suffix in (".yaml", ".yml"):
        return "PyYAML"
    return None


def _probe(name):
    fixtures = {
        "text": (".txt", b"passport\n", {"line": 1}),
        "vision": (".svg", b'<svg><text id="sample">passport</text></svg>', {"element": "sample"}),
        "media": (".srt", b"1\n00:00:00,000 --> 00:00:01,000\npassport\n", {"kind": "subtitle"}),
        "web": (".html", b"<p>passport</p>", {}),
        "formats": (".xml", b"<sample>passport</sample>", {"element": 1}),
    }
    extras = {item: _extra_status(item) for item in _EXTRAS.get(name, ())}
    try:
        provider = text if name == "text" else _provider(name)
    except SensesError:
        return {"status": "unavailable", "optional_dependencies": extras}
    suffix, content, selector = (".docx", _document_fixture(), {"paragraph": 1}) if name == "office" else fixtures[name]
    available = callable(getattr(provider, "read", None))
    format_status = {}
    for extension in getattr(provider, "SUFFIXES", ()):
        dependency = _format_dependency(name, extension)
        status = "declared" if not available else extras[dependency]["status"] if dependency else "available"
        format_status[extension] = {"status": status, **({"dependency": dependency} if dependency else {})}
    statuses = {details["status"] for details in format_status.values()}
    capability = {"status": "declared" if not available else "degraded" if "unavailable" in statuses else "available",
                  "format_status": format_status, "optional_dependencies": extras}
    if available:
        try:
            observations = provider.read(content, suffix, mode="extract", selector=selector, options={}, settings={})
            verified = next((row for row in observations if "passport" in repr(row["value"])), None)
        except (ValueError, OSError, TypeError, KeyError, ImportError, RuntimeError):
            verified = None
        if verified is not None:
            format_status[suffix] = {"status": "verified", "method": verified["method"],
                                     "version": verified["method_version"], "test": "in-memory extract"}
    return capability


def _passport(root, agent, hosts, settings, budget, selection):
    capabilities = {provider: _probe(provider) for provider in ("text", *_PROVIDERS)}
    for name in ("tesseract", "tessdata", "chromium", "asr_model"):
        capabilities[name] = {"status": "unknown" if settings.get(name) else "unavailable",
                              "configured": bool(settings.get(name)), "verified": False}
    capabilities["gpu"] = {"status": "unknown", "verified": False}
    capabilities["microphone"] = {"status": "denied", "verified": False}
    capabilities["screen"] = {"status": "denied", "verified": False}
    permissions = {"filesystem": "scoped" if root is not None else "denied",
                   "network": "restricted" if hosts else "denied", "https_hosts": list(hosts),
                   "microphone": "denied", "screen": "denied"}
    settings_revision = _settings_digest(settings)
    if selection is not None:
        provider = selection.provider
        capabilities["asr_model"] = {"status": "unknown", "configured": True, "verified": False, "provider": provider}
        permissions["provider_network"] = "authorized" if provider == "openai-compatible" else "denied"
        settings_revision = _digest([settings_revision, selection.binding])
    value = {"agent": agent, "workspace": _digest(str(root)) if root is not None else None,
             "settings_revision": settings_revision,
             "environment": {"os": platform.system(), "architecture": platform.machine(), "python": platform.python_version()},
             "permissions": permissions, "capabilities": capabilities}
    source = {"id": "passport", "revision": _digest(value)}
    row = _observe(dict(kind="measurement", location={"section": "environment"}, value=value, method="passport",
                        method_version="1", limitations=["Configured permissions do not imply a successful tool invocation"]),
                   source, "passport", _now())
    return _reply(source, [row], budget)


def _run(command, data, root, agent, allow_hosts, settings, transcriber, provider_config,
         trust_provider_code, allow_provider_network):
    _require(type(command) is str and command in _COMMANDS and type(data) is dict
             and type(agent) is str and bool(agent.strip()) and len(agent) <= 128 and "\0" not in agent)
    entries = {"source", "selector", "options", "revision", "generation", "budget"}
    allowed = {"budget"} if command == "passport" else entries | ({"previous", "dependencies", "seen"} if command == "compare" else set())
    _require(data.keys() <= allowed)
    budget = data.get("budget", DEFAULT_BUDGET)
    _require(type(budget) is int and budget >= 2)
    _require(not isinstance(allow_hosts, (str, bytes)))
    hosts = tuple(sorted({_host(host) for host in allow_hosts}))
    root = Path(os.path.abspath(root)) if root is not None else None
    settings, maximum = _settings(settings)
    settings.pop("url", None)
    selection = providers.configure(settings, transcriber=transcriber, provider_config=provider_config,
                                    trust_provider_code=trust_provider_code, allow_provider_network=allow_provider_network)
    if command == "passport":
        return _passport(root, agent, hosts, settings, budget, selection)
    source = _source(data)
    if "path" in source:
        _require(root is not None, "denied", "Filesystem access requires an authorized workspace")
        _local_path(source["path"])
    else:
        _web_target(source["url"], hosts)
    options, selector = data.get("options", {}), data.get("selector", {})
    _require(type(options) is dict and type(selector) is dict)
    revision = data.get("revision")
    _require("revision" not in data or (type(revision) is str and _DIGEST.fullmatch(revision)))
    wanted_generation = data.get("generation")
    _require("generation" not in data or ("path" in source and type(wanted_generation) is str
                                         and _DIGEST.fullmatch(wanted_generation)))
    mode = "extract" if command == "compare" else command
    identity = [str(root), agent, hosts, _settings_digest(settings), source, mode, selector, options]
    if selection is not None:
        identity.append(selection.binding)
    binding = _digest(identity)
    previous = _baseline(data.get("previous"), source, binding) if command == "compare" else None
    content, suffix, provider, generation = _main_source(source, root, hosts, options, settings, maximum)
    current = {"id": source["id"], "revision": sha256(content).hexdigest()}
    _require(revision is None or revision == current["revision"], "stale", "Requested source revision no longer matches")
    _require(wanted_generation is None or wanted_generation == generation, "stale", "Requested source generation no longer matches")
    if previous is not None and generation is not None:
        _require(previous["source"]["revision"] != current["revision"] or previous["generation"] == generation,
                 "stale", "Source generation changed despite matching content")
    read_options = ({key: value for key, value in options.items() if key not in ("render", "browser_assets", "screenshot")}
                    if suffix == ".pdf" and "url" in source else options)
    resources = {"transcriber": selection} if selection is not None and provider.__name__ == f"{__package__}.media" else {}
    # Keep the extract binding, but let the text reader retain surviving range positions.
    if previous is not None and provider is text and suffix != ".json":
        mode = "compare"
    try:
        rows = provider.read(content, suffix, mode=mode, selector=selector, options=read_options, settings=settings, **resources)
    except SensesError as error:
        if previous is None or error.code != "not_found":
            raise
        rows = []
    _require(type(rows) is list, "unavailable", "Provider returned invalid observations")
    now = _now()
    observations = [_observe(row, current, binding, now, generation) for row in rows]
    if previous is not None:
        events = changes.compare(previous, {"source": current, "observations": observations},
                                  dependencies=data.get("dependencies"), seen=data.get("seen"))
        observations = [_observe(row, current, binding, now, generation) for row in events]
    return _reply(current, observations, budget, generation)


def run(command: str, data: dict, *, root=None, agent="local", allow_hosts=(), settings=None, transcriber=None,
        provider_config=None, trust_provider_code=False, allow_provider_network=False) -> dict:
    """Run a read-only command within explicit, caller-configured permissions."""
    try:
        return _run(command, data, root, agent, allow_hosts, settings, transcriber, provider_config,
                    trust_provider_code, allow_provider_network)
    except SensesError as error:
        code = error.code if error.code in ERROR_CODES else "unavailable"
        message = error.message if code == error.code else "Provider failed"
    except (TypeError, ValueError, RecursionError, OverflowError):
        code, message = "invalid_request", "Invalid Senses request"
    except (OSError, ImportError, RuntimeError, AttributeError):
        code, message = "unavailable", "Source or provider is unavailable"
    return {"schema": SCHEMA, "ok": False, "error": {"code": code, "message": message}}
