"""Bounded HTML observation and explicitly authorized HTTPS acquisition."""

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
import json
import re
import socket
import ssl
from threading import Timer
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit

from .errors import SensesError


SUFFIXES = (".html", ".htm")
HTML_LIMIT = 4 * 1024 * 1024
PDF_LIMIT = 16 * 1024 * 1024
_HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HEADER_ENCODING = re.compile(r"charset\s*=\s*[\"']?([a-z0-9_-]+)", re.IGNORECASE)
_ENCODINGS = {"utf-8": "utf-8-sig", "utf8": "utf-8-sig", "iso-8859-9": "iso8859-9",
              "windows-1254": "cp1254", "windows-1252": "cp1252", "iso-8859-1": "latin-1"}
_REDIRECTS = {301, 302, 303, 307, 308}
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_IGNORED = {"script", "style", "template", "noscript", "head", "iframe", "object", "svg"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_TEXT = _HEADINGS | {"p", "li", "dt", "dd", "blockquote", "pre", "caption", "th", "td", "label", "button", "figcaption"}
_DATE_KEYS = {"article:published_time", "article:modified_time", "datepublished", "datemodified"}
_META_KEYS = _DATE_KEYS | {"og:site_name", "og:title", "author", "citation_title", "description"}
_MODES = {"static", "browser", "auto"}
_WHITESPACE_RUNS = re.compile(r"\s+|\S+")
_ISO_DATE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?"
)


class _CaptureBytes(bytes):
    """Provider-created metadata, never inferred from document bytes."""

    def __new__(cls, raw, *, url=None, charset=None, rendered=None):
        value = super().__new__(cls, raw)
        value.url = url
        value.charset = charset
        value.rendered = rendered
        return value


def _url(url, allow_hosts=None):
    if (not isinstance(url, str) or not url or len(url) > 2048 or "\\" in url
            or any(ord(char) <= 32 or ord(char) >= 127 for char in url)):
        raise SensesError("denied", "Expected a public HTTPS URL")
    try:
        parsed = urlsplit(url)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise SensesError("denied", "Expected a public HTTPS URL") from None
    if (parsed.scheme != "https" or not host or not _HOST.fullmatch(host) or parsed.username is not None
            or parsed.password is not None or port not in (None, 443) or host.rsplit(".", 1)[1].isdigit()
            or (allow_hosts is not None and host not in allow_hosts)):
        raise SensesError("denied", "HTTPS host or URL is outside the authorized scope")
    return urlunsplit(("https", host, parsed.path or "/", parsed.query, "")), host


def _addresses(host):
    try:
        rows = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        addresses = tuple(dict.fromkeys(ip_address(row[4][0]) for row in rows))
    except (OSError, ValueError):
        raise SensesError("unavailable", "Public host resolution failed") from None
    if not addresses or any(not item.is_global or item.is_multicast or item.is_reserved for item in addresses):
        raise SensesError("denied", "The host resolved outside public unicast address space")
    return tuple(str(item) for item in addresses[:8])


class _PinnedHTTPS(HTTPSConnection):
    def __init__(self, host, address, timeout):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs(ssl.Purpose.SERVER_AUTH)
        super().__init__(host, 443, timeout=timeout, context=context)
        self.address = address
        self._deadline_socket = None

    def connect(self):
        transport = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(transport, server_hostname=self.host)
            self._deadline_socket = self.sock
        except BaseException:
            transport.close()
            raise

    def interrupt(self):
        transport = self._deadline_socket
        if transport is not None:
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _request(url, host, addresses, limit, deadline):
    parsed = urlsplit(url)
    path = parsed.path + ("?" + parsed.query if parsed.query else "")
    for address in addresses:
        if deadline <= monotonic():
            break
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        connection = _PinnedHTTPS(host, address, min(4.0, remaining))
        timer = Timer(remaining, connection.interrupt)
        timer.start()
        try:
            connection.request("GET", path, headers={"User-Agent": "Senses/0.1", "Accept-Encoding": "identity",
                                                       "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.5"})
            response = connection.getresponse()
            headers = {key.lower(): value for key, value in response.getheaders()}
            if response.status != 200:
                return response.status, headers, b""
            if headers.get("content-encoding", "identity").lower() != "identity":
                raise SensesError("unsupported", "Compressed HTTPS responses are unsupported")
            length = headers.get("content-length")
            if length is not None and (not length.isascii() or not length.isdecimal() or len(length) > 12):
                raise SensesError("invalid_source", "Invalid HTTPS body length")
            if length is not None and int(length) > limit:
                raise SensesError("limit", "HTTPS body exceeds the acquisition limit")
            body = bytearray()
            while len(body) <= limit:
                if monotonic() >= deadline:
                    raise SensesError("unavailable", "HTTPS acquisition timed out")
                chunk = response.read1(min(65536, limit + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
            if len(body) > limit:
                raise SensesError("limit", "HTTPS body exceeds the acquisition limit")
            if length is not None and len(body) != int(length):
                raise SensesError("invalid_source", "HTTPS body length does not match the response")
            return response.status, headers, bytes(body)
        except (OSError, HTTPException):
            continue
        finally:
            timer.cancel()
            connection.close()
            timer.join()
    raise SensesError("unavailable", "Public HTTPS connection failed or timed out")


def _download(url, hosts, *, limit=HTML_LIMIT, deadline=None):
    deadline = monotonic() + 12 if deadline is None else deadline
    for _ in range(5):
        normalized, host = _url(url, hosts)
        status, headers, body = _request(normalized, host, _addresses(host), limit, deadline)
        if status not in _REDIRECTS:
            if status in (401, 403, 407):
                raise SensesError("denied", "Public HTTPS access was denied")
            if status in (404, 410):
                raise SensesError("not_found", "Public HTTPS resource was not found")
            if status != 200:
                raise SensesError("unavailable", "Public HTTPS resource did not return success")
            return normalized, headers.get("content-type", ""), body
        target = headers.get("location")
        if not target:
            raise SensesError("invalid_source", "HTTPS redirect has no destination")
        url = urljoin(normalized, target)
    raise SensesError("limit", "HTTPS redirect limit reached")


def _render_mode(options):
    mode = options.get("render", "static")
    if not isinstance(mode, str) or mode not in _MODES:
        raise SensesError("invalid_request", "Invalid HTML render mode")
    for key in ("browser_assets", "screenshot"):
        if key in options and type(options[key]) is not bool:
            raise SensesError("invalid_request", "Browser options must be Boolean")
    return mode


def fetch(url: str, *, allow_hosts, options: dict, settings: dict) -> bytes:
    """Fetch an explicitly allowed public HTTPS document without using a proxy."""
    hostlist = {host.lower() for host in allow_hosts if isinstance(host, str)}
    normalized, _ = _url(url, hostlist)
    pdf = urlsplit(normalized).path.lower().endswith(".pdf")
    limit = min(PDF_LIMIT if pdf else HTML_LIMIT, settings.get("max_source_bytes", PDF_LIMIT))
    final, content_type, data = _download(normalized, hostlist, limit=limit)
    mime = content_type.split(";", 1)[0].strip().lower()
    if pdf:
        if _render_mode(options) != "static" or mime not in {"application/pdf", "application/octet-stream"} or not data.startswith(b"%PDF-"):
            raise SensesError("unsupported", "The response is not a supported static PDF")
        return data
    if mime not in {"text/html", "application/xhtml+xml"}:
        raise SensesError("unsupported", "HTTPS response is not HTML")
    charset = _HEADER_ENCODING.search(content_type)
    content = _CaptureBytes(data, url=final, charset=charset[1].lower() if charset else None)
    return prepare(content, options=options, settings=settings)


@dataclass
class _Node:
    tag: str
    attrs: dict
    line: int
    column: int
    parent: object = None
    parts: list = field(default_factory=list)
    hidden: bool = False


class _HTML(HTMLParser):
    def __init__(self, text, *, rendered=False):
        super().__init__(convert_charrefs=True)
        self.root = _Node("document", {}, 1, 1)
        self.stack = [self.root]
        self.nodes = []
        self.rendered = rendered
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        if len(self.nodes) >= 24000 or len(self.stack) > 128:
            raise SensesError("limit", "HTML structure exceeds the observation limit")
        if ((tag == "li" and self.stack[-1].tag == tag) or (tag == "p" and self.stack[-1].tag == tag)
                or (tag in ("td", "th", "tr") and self.stack[-1].tag in ("td", "th"))):
            self.stack.pop()
        line, offset = self.getpos()
        attributes = {key: value or "" for key, value in attrs}
        style = re.sub(r"\s+|!important", "", attributes.get("style", "").lower())
        parent = self.stack[-1]
        collapsed = (parent.tag == "details" and "open" not in parent.attrs
                     and (tag != "summary" or any(isinstance(part, _Node) and part.tag == "summary"
                                                  for part in parent.parts)))
        hidden = (parent.hidden or collapsed or tag in _IGNORED or "hidden" in attributes
                  or attributes.get("aria-hidden") == "true"
                  or (self.rendered and "data-senses-unpainted" in attributes)
                  or re.search(r"(?:^|;)(?:display:none|visibility:hidden|opacity:(?:0+(?:\.0*)?|\.0+)%?)(?:;|$)",
                               style) is not None)
        node = _Node(tag, attributes, line, offset + 1, parent, hidden=hidden)
        parent.parts.append(node)
        self.nodes.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].parts.append(data)


def _decode(content):
    if len(content) > HTML_LIMIT or b"\0" in content:
        raise SensesError("invalid_source", "HTML input is too large or is not text")
    encoding = getattr(content, "charset", None)
    if encoding is None:
        declared = re.search(rb"<meta[^>]{0,240}charset\s*=\s*[\"']?([a-zA-Z0-9_-]+)", content[:4096], re.I)
        encoding = declared[1].decode("ascii").lower() if declared else "utf-8"
    if encoding not in _ENCODINGS:
        raise SensesError("unsupported", "Unsupported HTML character encoding")
    try:
        return content.decode(_ENCODINGS[encoding])
    except UnicodeDecodeError:
        raise SensesError("invalid_source", "HTML bytes do not match their declared encoding") from None


def _chunks(node, include_hidden=False):
    if not include_hidden and node.hidden:
        return
    if not include_hidden and node.tag == "details" and "open" not in node.attrs:
        summary = next((part for part in node.parts if isinstance(part, _Node) and part.tag == "summary"), None)
        if summary is not None:
            yield from _chunks(summary)
        return
    for part in node.parts:
        if isinstance(part, str):
            yield part
        else:
            if part.hidden and not include_hidden:
                continue
            if part.tag in _TEXT or part.tag in {"br", "div", "section", "time"}:
                yield " "
            yield from _chunks(part, include_hidden)
            if part.tag == "time":
                yield " "


def _text(node, limit=900, *, include_hidden=False):
    pieces = []
    size = 0
    gap = False
    for part in _chunks(node, include_hidden):
        for match in _WHITESPACE_RUNS.finditer(part):
            run = match[0]
            if run[0].isspace():
                gap = bool(pieces)
                continue
            if gap:
                pieces.append(" ")
                size += 1
                gap = False
            piece = run[:limit - size]
            pieces.append(piece)
            size += len(piece)
            if size >= limit:
                return "".join(pieces).rstrip()
    return "".join(pieces)


def _dynamic(page):
    scripts = [node for node in page.nodes if node.tag == "script" and node.attrs.get("type", "").lower()
               in {"", "module", "text/javascript", "application/javascript"}]
    if not scripts:
        return False
    for node in page.nodes:
        if not node.hidden and (node.attrs.get("aria-busy") == "true"
                                or (node.attrs.get("id", "").lower() in {"app", "root", "__next"} and not _text(node))):
            return True
        if node.tag == "noscript" and "javascript" in _text(node, include_hidden=True).casefold():
            return True
    body = next((node for node in page.nodes if node.tag == "body"), page.root)
    # Retain one extra position if position 80 is a normalized inter-word space.
    return len(_text(body, 81)) < 80


def prepare(content: bytes, *, options: dict, settings: dict) -> bytes:
    """Capture rendered HTML before the caller computes the source revision."""
    mode = _render_mode(options)
    if mode == "static":
        return content
    text = _decode(content)
    if mode == "auto" and not _dynamic(_HTML(text)):
        return content
    from ._web_browser import capture

    url = getattr(content, "url", None)
    captured = capture(text, url=url, assets=bool(url and options.get("browser_assets", False)),
                       screenshot=options.get("screenshot", False), settings=settings)
    raw = json.dumps(captured, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _CaptureBytes(raw, url=url, rendered=captured)


def _record(value, location, rendered, *, limitations=(), kind="extraction", **fields):
    method = "chromium" if rendered else "html-parser"
    return {"kind": kind, "location": location, "value": value, "method": method, "method_version": "1",
            "limitations": list(limitations), **fields}


def _location(node, url, rendered, **fields):
    location = {"view": "browser" if rendered else "static", **fields}
    if url:
        location["url"] = url
    if node is not None:
        location.update(tag=node.tag, line=node.line, column=node.column)
        if node.attrs.get("id"):
            location["id"] = node.attrs["id"][:256]
        if node.tag in {"a", "area"} and (target := _reference(node.attrs.get("href"), url)):
            location["target"] = target
        if origin := _reference(node.attrs.get("cite"), url):
            location["cite"] = origin
        if temporal := _time_value(node):
            location["datetime"] = temporal
    return location


def _target(raw, current):
    if not raw or (not current and not raw.startswith("https://")):
        return None
    try:
        return _url(urljoin(current or "", raw))[0]
    except (SensesError, ValueError):
        return None


def _reference(raw, current):
    """Describe an address without treating it as an authorized input."""
    if (not raw or len(raw) > 2048 or "\\" in raw
            or any(ord(char) < 32 or ord(char) == 127 for char in raw)):
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        joined = urljoin(current or "", raw)
        parts = urlsplit(joined)
        if not current and not parts.scheme and not parts.netloc and not raw.startswith("//"):
            return raw
        normalized, _ = _url(joined)
        return normalized + "#" + parts.fragment if parts.fragment else normalized
    except (SensesError, ValueError):
        return None


def _time_value(node):
    if node.tag != "time" or node.hidden:
        return None
    declared = node.attrs.get("datetime", "").strip()
    if declared:
        return declared if len(declared) <= 128 else None
    value = _text(node, 129)
    if not _ISO_DATE.fullmatch(value):
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return value


def _metadata(node, url, rendered):
    if node.tag == "title":
        title = _text(node, include_hidden=True)
        if title:
            yield _record(title, _location(node, url, rendered, field="title"), rendered)
    if node.tag == "meta":
        key = (node.attrs.get("property") or node.attrs.get("name") or node.attrs.get("itemprop") or "").lower()
        value = node.attrs.get("content", "").strip()[:900]
        if key in _META_KEYS and value:
            yield _record(value, _location(node, url, rendered, field=key), rendered,
                          limitations=("Publisher-supplied metadata",))
    elif temporal := _time_value(node):
        yield _record(temporal, _location(node, url, rendered, field="datetime"), rendered,
                      limitations=("Publisher-supplied time",))
    elif node.tag == "link" and "canonical" in node.attrs.get("rel", "").lower().split():
        target = _target(node.attrs.get("href"), url)
        if target:
            yield _record(target, _location(node, url, rendered, field="canonical", target=target), rendered,
                          limitations=("Claimed origin supplied by the publisher",))
    elif node.tag in {"a", "area"} and not node.hidden:
        target = _reference(node.attrs.get("href"), url)
        if target:
            relation = "linked-pdf" if urlsplit(target).path.lower().endswith(".pdf") else "related-link"
            label = _text(node, 300) or node.attrs.get("alt", "")[:300]
            yield _record(label or target, _location(node, url, rendered, field=relation, target=target), rendered,
                          limitations=("Candidate link. Destination was not requested",))


def _under(node, ancestor):
    parent = node.parent
    while parent is not None:
        if parent is ancestor:
            return True
        if parent.tag == ancestor.tag:
            return False
        parent = parent.parent
    return False


def _cell(page, table, row, col):
    rows = [node for node in page.nodes if node.tag == "tr" and not node.hidden and _under(node, table)]
    if row > len(rows):
        raise SensesError("not_found", "The requested HTML table row is absent")
    cells = [node for node in page.nodes if node.tag in {"th", "td"} and not node.hidden and _under(node, rows[row - 1])]
    if col > len(cells):
        raise SensesError("not_found", "The requested HTML table column is absent")
    return cells[col - 1]


def _selector(selector):
    if selector.keys() - {"id", "tag", "text", "row", "column", "view", "limit"}:
        raise SensesError("invalid_request", "Unsupported HTML selector field")
    for key in ("id", "tag", "text", "view"):
        if key in selector and (type(selector[key]) is not str or not selector[key] or len(selector[key]) > 256
                                or "\0" in selector[key]):
            raise SensesError("invalid_request", "Invalid HTML selector text")
    view = selector.get("view", "dom")
    if view not in {"dom", "ui", "screenshot", "accessibility"}:
        raise SensesError("invalid_request", "Unsupported HTML observation view")
    if ("row" in selector) != ("column" in selector):
        raise SensesError("invalid_request", "HTML table row and column must be supplied together")
    for key in ("row", "column", "limit"):
        if key in selector and (type(selector[key]) is not int or not 1 <= selector[key] <= 10000):
            raise SensesError("invalid_request", "HTML indices must be positive integers")
    if view != "dom" and selector.keys() - {"id", "view"}:
        raise SensesError("invalid_request", "This browser view accepts only an optional element ID")
    return view


def _browser_view(view, selector, captured, url):
    if captured is None:
        raise SensesError("unavailable", "Requested view requires an authorized browser capture")
    location = _location(None, url, True, field=view)
    identifier = selector.get("id")
    if view == "ui":
        if identifier is None:
            raise SensesError("invalid_request", "UI state requires an element ID")
        items = [item for item in captured["ui"] if item["id"] == identifier]
        if len(items) != 1:
            raise SensesError("not_found", "Browser element was absent or ambiguous")
        return [_record(items[0], location | {"id": identifier}, True, kind="measurement",
                        limitations=("Hit testing uses the element center in the captured viewport",))]
    if view == "accessibility":
        if identifier is not None:
            raise SensesError("invalid_request", "Accessibility view covers the captured page")
        return [_record(captured["accessibility"], location, True,
                        limitations=("Browser accessibility snapshot",))]
    if identifier is not None:
        raise SensesError("invalid_request", "Screenshot view covers the captured viewport")
    if captured.get("screenshot") is None:
        raise SensesError("unavailable", "Screenshot capture was not requested")
    return [_record({"format": "png", "encoding": "base64", "data": captured["screenshot"],
                     "width": captured["viewport"]["width"], "height": captured["viewport"]["height"]},
                    location, True, kind="measurement", limitations=("Captured browser viewport only",))]


def read(content: bytes, suffix: str, *, mode: str, selector: dict, options: dict, settings: dict) -> list[dict]:
    """Describe safe HTML structure, or extract observations at selected locations."""
    if suffix not in SUFFIXES or mode not in {"discover", "inspect", "extract"}:
        raise SensesError("unsupported", "Unsupported HTML operation")
    view = _selector(selector)
    captured = content.rendered if type(content) is _CaptureBytes else None
    url = getattr(content, "url", None) or settings.get("url")
    if view != "dom":
        return _browser_view(view, selector, captured, url)
    rendered = captured is not None
    page = _HTML(captured["dom"] if rendered else _decode(content), rendered=rendered)
    limit = min(selector.get("limit", 48), 96)
    if mode == "discover" and not selector.keys() - {"view", "limit"}:
        decisive = []
        general = []
        for node in page.nodes:
            if node.tag in _HEADINGS | {"caption"} and not node.hidden:
                value = _text(node)
                if value:
                    decisive.append(_record(value, _location(node, url, rendered, field="heading"), rendered))
            elif node.tag == "html" and node.attrs.get("lang"):
                decisive.append(_record(node.attrs["lang"][:64], _location(node, url, rendered, field="language"), rendered))
            elif node.tag in {"table", "form", "main", "article"} and not node.hidden:
                decisive.append(_record(node.tag, _location(node, url, rendered, field="landmark"), rendered))
            for record in _metadata(node, url, rendered):
                if record["location"]["field"] == "related-link":
                    general.append(record)
                else:
                    decisive.append(record)
        return (decisive + general)[:limit]

    nodes = [node for node in page.nodes if not node.hidden]
    if "tag" in selector:
        nodes = [node for node in nodes if node.tag == selector["tag"].lower()]
    if "id" in selector:
        nodes = [node for node in nodes if node.attrs.get("id") == selector["id"]]
        if len(nodes) > 1:
            raise SensesError("invalid_source", "HTML element ID is ambiguous")
    if "row" in selector:
        tables = [node for node in nodes if node.tag == "table"]
        if len(tables) != 1:
            raise SensesError("not_found", "Identify exactly one visible HTML table")
        row, col = selector["row"], selector["column"]
        cell = _cell(page, tables[0], row, col)
        return [_record(_text(cell), _location(cell, url, rendered, row=row, table_column=col,
                                             table_id=tables[0].attrs.get("id") or None), rendered,
                        limitations=("Row and column refer to DOM cells",))]
    if "id" not in selector and "tag" not in selector:
        nodes = [node for node in nodes if node.tag in _TEXT]
    phrase = selector.get("text")
    rows = []
    seen = set()
    for node in nodes:
        value = _text(node)
        location = _location(node, url, rendered)
        if not value and "id" in selector and phrase is None:
            value = location.get("target") or location.get("cite") or location.get("datetime", "")
        if not value or (phrase is not None and phrase not in value):
            continue
        if not selector.keys() - {"limit", "view"} and value in seen:
            continue
        seen.add(value)
        limitation = ("Browser DOM capture" if rendered else
                      "Initial HTML visibility is inferred from markup and inline styles. Scripts and stylesheets were not evaluated")
        if phrase is not None:
            location["text_offset"] = value.index(phrase)
        rows.append(_record(phrase or value, location, rendered, limitations=(limitation,)))
        if len(rows) == limit:
            break
    if not rows and selector.keys() - {"limit", "view"}:
        raise SensesError("not_found", "No matching visible HTML text was located")
    return rows


def _view_result(content, selector, settings):
    revision = sha256(content).hexdigest()
    try:
        observations = read(content, ".html", mode="extract", selector=selector, options={}, settings=settings)
    except SensesError as error:
        if error.code != "not_found":
            raise
        observations = []
    return {"status": "located" if observations else "not_found", "revision": revision, "observations": observations}


def compare_views(source: bytes | str, *, selector: dict, allow_hosts=(), browser=False, browser_assets=False,
                  settings=None) -> dict:
    """Keep both located values when an explicitly requested browser view is available."""
    if (not isinstance(selector, dict) or "id" not in selector
            or selector.keys() - {"id", "tag", "row", "column"}
            or type(browser) is not bool or type(browser_assets) is not bool):
        raise SensesError("invalid_request", "A dual-view comparison needs a specific HTML element selector")
    _selector(selector)
    settings = {} if settings is None else settings
    if not isinstance(settings, dict):
        raise SensesError("invalid_request", "Browser settings must be an object")
    if isinstance(source, str):
        if source.split("?", 1)[0].split("#", 1)[0].lower().endswith(".pdf"):
            raise SensesError("unsupported", "Dual-view comparison requires HTML")
        content = fetch(source, allow_hosts=allow_hosts, options={"render": "static"}, settings=settings)
    elif isinstance(source, bytes):
        content = bytes(source)
    else:
        raise SensesError("invalid_request", "Expected explicit HTML bytes or an authorized HTTPS URL")
    static = _view_result(content, selector, settings)
    result = {"status": "incomplete", "source_revision": static["revision"], "static": static,
              "browser": {"status": "disabled", "observations": []}}
    if not browser:
        return result
    try:
        captured = prepare(content, options={"render": "browser", "browser_assets": browser_assets}, settings=settings)
        rendered = _view_result(captured, selector, settings)
    except SensesError as error:
        result["browser"]["status"] = error.code
        return result
    result["browser"] = rendered
    before = [item["value"] for item in static["observations"]]
    after = [item["value"] for item in rendered["observations"]]
    result["status"] = "no_evidence" if not before and not after else "same" if before == after else "different"
    return result


def research(entries: list[dict]) -> dict:
    """Group explicitly comparable observations while retaining source evidence.

    A canonical URL reports a claimed common origin. Distinct literal values
    call for review. This function makes no independence or truth judgment.
    """
    required = {"claim", "source", "revision", "location", "value"}
    if type(entries) is not list or len(entries) > 128:
        raise SensesError("invalid_request", "Expected a bounded list of research observations")
    groups = {}
    origins = {}
    for entry in entries:
        if not isinstance(entry, dict) or not required <= entry.keys() <= required | {"canonical"}:
            raise SensesError("invalid_request", "Invalid research observation")
        claim, source, revision = entry["claim"], entry["source"], entry["revision"]
        if (not isinstance(claim, str) or not claim.strip() or len(claim) > 128
                or not isinstance(source, str) or not source.strip() or len(source) > 128
                or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision)
                or type(entry["location"]) is not dict):
            raise SensesError("invalid_request", "Research evidence lacks a source revision or location")
        try:
            canonical_value = json.dumps(entry["value"], ensure_ascii=False, allow_nan=False, sort_keys=True)
        except (TypeError, ValueError):
            raise SensesError("invalid_request", "Research values must be finite JSON") from None
        rows, values = groups.setdefault(claim, ([], set()))
        values.add(canonical_value)
        rows.append(dict(entry))
        if "canonical" in entry:
            canonical = _target(entry["canonical"], None) if isinstance(entry["canonical"], str) else None
            if not canonical:
                raise SensesError("invalid_request", "Research origin must be a HTTPS URL")
            origins.setdefault(canonical, set()).add(source)
    claims = [{"claim": claim, "status": "conflicting_values" if len(values) > 1 else "consistent_value",
               "evidence": rows} for claim, (rows, values) in groups.items()]
    shared = [{"canonical": canonical, "sources": sorted(sources)} for canonical, sources in sorted(origins.items())
              if len(sources) > 1]
    return {"claims": claims, "shared_origins": shared}
