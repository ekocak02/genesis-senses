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
TEXT_LIMIT = 900
TEXT_TRUNCATED = "HTML observation text was truncated"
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
        self.ids = {}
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
        if attributes.get("id"):
            self.ids.setdefault(attributes["id"], []).append(node)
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


def _text(node, limit=TEXT_LIMIT, *, include_hidden=False):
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


def _bounded_text(node, limit=TEXT_LIMIT, *, include_hidden=False):
    # Read two extra positions to detect a word boundary at the limit.
    value = _text(node, limit + 2, include_hidden=include_hidden)
    return value[:limit].rstrip(), len(value) > limit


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
    return _rendered_bytes(content, captured)


def _rendered_bytes(content, captured):
    raw = json.dumps(captured, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _CaptureBytes(raw, url=getattr(content, "url", None), rendered=captured)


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
        title, clipped = _bounded_text(node, include_hidden=True)
        if title:
            yield _record(title, _location(node, url, rendered, field="title"), rendered,
                          limitations=(TEXT_TRUNCATED,) if clipped else ())
    if node.tag == "meta":
        key = (node.attrs.get("property") or node.attrs.get("name") or node.attrs.get("itemprop") or "").lower()
        value = node.attrs.get("content", "").strip()
        if key in _META_KEYS and value:
            limitations = ("Publisher-supplied metadata",)
            if len(value) > TEXT_LIMIT:
                limitations += (TEXT_TRUNCATED,)
            yield _record(value[:TEXT_LIMIT], _location(node, url, rendered, field=key), rendered,
                          limitations=limitations)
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
            label, clipped = _bounded_text(node, 300)
            if not label:
                alternate = node.attrs.get("alt", "")
                label, clipped = alternate[:300], len(alternate) > 300
            limitations = ("Candidate link. Destination was not requested",)
            if clipped:
                limitations += (TEXT_TRUNCATED,)
            yield _record(label or target, _location(node, url, rendered, field=relation, target=target), rendered,
                          limitations=limitations)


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
    return _read_dom(page, mode, selector, url, rendered)


def _read_dom(page, mode, selector, url, rendered):
    limit = min(selector.get("limit", 48), 96)
    if mode == "discover" and not selector.keys() - {"view", "limit"}:
        decisive = []
        general = []
        for node in page.nodes:
            if node.tag in _HEADINGS | {"caption"} and not node.hidden:
                value, clipped = _bounded_text(node)
                if value:
                    decisive.append(_record(value, _location(node, url, rendered, field="heading"), rendered,
                                            limitations=(TEXT_TRUNCATED,) if clipped else ()))
            elif node.tag == "html" and node.attrs.get("lang"):
                language = node.attrs["lang"]
                decisive.append(_record(language[:64], _location(node, url, rendered, field="language"), rendered,
                                        limitations=(TEXT_TRUNCATED,) if len(language) > 64 else ()))
            elif node.tag in {"table", "form", "main", "article"} and not node.hidden:
                decisive.append(_record(node.tag, _location(node, url, rendered, field="landmark"), rendered))
            for record in _metadata(node, url, rendered):
                if record["location"]["field"] == "related-link":
                    general.append(record)
                else:
                    decisive.append(record)
        return (decisive + general)[:limit]

    identifier = selector.get("id")
    nodes = [node for node in (page.ids.get(identifier, ()) if identifier is not None else page.nodes)
             if not node.hidden]
    if "tag" in selector:
        nodes = [node for node in nodes if node.tag == selector["tag"].lower()]
    if identifier is not None and len(nodes) > 1:
        raise SensesError("invalid_source", "HTML element ID is ambiguous")
    if "row" in selector:
        tables = [node for node in nodes if node.tag == "table"]
        if len(tables) != 1:
            raise SensesError("not_found", "Identify exactly one visible HTML table")
        row, col = selector["row"], selector["column"]
        cell = _cell(page, tables[0], row, col)
        value, clipped = _bounded_text(cell)
        limitations = ("Row and column refer to DOM cells",)
        if clipped:
            limitations += (TEXT_TRUNCATED,)
        return [_record(value, _location(cell, url, rendered, row=row, table_column=col,
                                             table_id=tables[0].attrs.get("id") or None), rendered,
                        limitations=limitations)]
    if "id" not in selector and "tag" not in selector:
        nodes = [node for node in nodes if node.tag in _TEXT]
    phrase = selector.get("text")
    rows = []
    seen = set()
    for node in nodes:
        value, clipped = _bounded_text(node)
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
        limitations = (limitation, TEXT_TRUNCATED) if clipped else (limitation,)
        rows.append(_record(phrase or value, location, rendered, limitations=limitations))
        if len(rows) == limit:
            break
    if not rows and selector.keys() - {"limit", "view"}:
        raise SensesError("not_found", "No matching visible HTML text was located")
    return rows


@dataclass(frozen=True)
class _View:
    page: _HTML
    revision: str
    url: str | None
    capture: dict | None


def _view(content, settings):
    captured = content.rendered if type(content) is _CaptureBytes else None
    rendered = captured is not None
    page = _HTML(captured["dom"] if rendered else _decode(content), rendered=rendered)
    return _View(page, sha256(content).hexdigest(), getattr(content, "url", None) or settings.get("url"), captured)


def _comparison_selector(selector):
    fields = {"datetime", "cite", "target", "selection"}
    if (not isinstance(selector, dict) or "id" not in selector
            or selector.keys() - {"id", "tag", "row", "column", "view", "field"}):
        raise SensesError("invalid_request", "A dual-view comparison needs a specific HTML element selector")
    view = _selector({key: value for key, value in selector.items() if key != "field"})
    field = selector.get("field")
    if (view not in {"dom", "ui"} or ("field" in selector and
            (type(field) is not str or field not in fields or view != "dom" or "row" in selector))):
        raise SensesError("invalid_request", "Invalid field for a dual-view comparison")
    return dict(selector)


def _comparison_settings(browser, browser_assets, settings):
    if type(browser) is not bool or type(browser_assets) is not bool:
        raise SensesError("invalid_request", "Browser permissions must be Boolean")
    if settings is not None and not isinstance(settings, dict):
        raise SensesError("invalid_request", "Browser settings must be an object")
    return dict(settings or {})


def _comparison_source(source, allow_hosts, settings):
    if isinstance(source, str):
        if source.split("?", 1)[0].split("#", 1)[0].lower().endswith(".pdf"):
            raise SensesError("unsupported", "Dual-view comparison requires HTML")
        return fetch(source, allow_hosts=allow_hosts, options={"render": "static"}, settings=settings)
    if isinstance(source, bytes):
        return bytes(source)
    raise SensesError("invalid_request", "Expected explicit HTML bytes or an authorized HTTPS URL")


def _select_state(view, node):
    options = [item for item in view.page.nodes if item.tag == "option" and _under(item, node)]
    selected = [item for item in options if "selected" in item.attrs]
    if view.capture is None and "multiple" not in node.attrs:
        size = node.attrs.get("size", "")
        if selected:
            selected = selected[-1:]
        elif not size.isascii() or not size.isdecimal() or len(size) <= 6 and int(size) <= 1:
            selected = [item for item in options if "disabled" not in item.attrs
                        and not (item.parent.tag == "optgroup" and "disabled" in item.parent.attrs)][:1]
    values = []
    clipped = False
    for item in selected:
        text, truncated = _bounded_text(item, include_hidden=True)
        values.append({"value": item.attrs.get("value", text), "label": item.attrs.get("label", text)})
        if truncated and ("value" not in item.attrs or "label" not in item.attrs):
            clipped = True
    return values, clipped


def _field_observations(view, selector):
    identifier = selector["id"]
    nodes = view.page.ids.get(identifier, ())
    if len(nodes) > 1:
        raise SensesError("invalid_source", "HTML element ID is ambiguous")
    if not nodes or ("tag" in selector and nodes[0].tag != selector["tag"].lower()):
        raise SensesError("not_found", "The selected field is absent")
    node = nodes[0]
    rendered = view.capture is not None
    field = selector.get("field")
    location = _location(node, view.url, rendered)
    if selector.get("view") == "ui":
        if rendered:
            item, = _browser_view("ui", selector, view.capture, view.url)
            item["location"].update(location, bounds=item["value"]["bounds"])
            return [item]
        disabled = "disabled" in node.attrs
        ancestor = node
        while ancestor is not None and not disabled:
            disabled = ancestor.attrs.get("aria-disabled") == "true"
            ancestor = ancestor.parent
        state = {"id": identifier, "tag": node.tag, "hidden_by_markup": node.hidden, "disabled": disabled}
        return [_record(state, location | {"field": "ui"}, False,
                        limitations=("HTML declarations only. Browser interaction was not measured",))]
    if field is None:
        return _read_dom(view.page, "extract", selector, view.url, rendered)
    if node.hidden:
        raise SensesError("not_found", "The selected field is hidden")
    if field == "selection" and node.tag == "select":
        value, clipped = _select_state(view, node)
        limitations = ("Selected options from the rendered control" if rendered else
                       "Initial options from HTML declarations and the single-select default",)
        if clipped:
            limitations += (TEXT_TRUNCATED,)
    elif field in location:
        value = location[field]
        limitations = ("Publisher-supplied HTML field",)
    else:
        raise SensesError("not_found", "The selected field is absent")
    return [_record(value, location | {"field": field}, rendered, limitations=limitations)]


def _view_result(view, selector, *, strict=False):
    try:
        rows = _field_observations(view, selector)
    except SensesError as error:
        if strict and error.code != "not_found":
            raise
        return {"status": error.code, "revision": view.revision, "observations": []}
    return {"status": "located" if rows else "not_found", "revision": view.revision, "observations": rows}


def _empty_side(code):
    return {"status": code, "observations": []}


def _pair(static, rendered, revision, selector):
    status = "incomplete"
    if {static["status"], rendered["status"]} <= {"located", "not_found"}:
        before, after = static["observations"], rendered["observations"]
        if not before and not after:
            status = "no_evidence"
        elif before and after and selector.get("view") == "ui":
            status = "observed"
        else:
            initial = [(row["kind"], row["value"]) for row in before]
            final = [(row["kind"], row["value"]) for row in after]
            status = "same" if initial == final else "different"
    return {"status": status, "source_revision": revision, "static": static, "browser": rendered}


def _render_view(content, browser_assets, settings):
    return _view(prepare(content, options={"render": "browser", "browser_assets": browser_assets}, settings=settings),
                 settings)


def compare_views(source: bytes | str, *, selector: dict, allow_hosts=(), browser=False, browser_assets=False,
                  settings=None) -> dict:
    """Keep both located values when an explicitly requested browser view is available."""
    selector = _comparison_selector(selector)
    settings = _comparison_settings(browser, browser_assets, settings)
    content = _comparison_source(source, allow_hosts, settings)
    initial = _view(content, settings)
    static = _view_result(initial, selector, strict=True)
    rendered = _empty_side("disabled")
    if browser:
        try:
            rendered = _view_result(_render_view(content, browser_assets, settings), selector, strict=True)
        except SensesError as error:
            rendered = _empty_side(error.code)
    return _pair(static, rendered, initial.revision, selector)


def _named_values(value, maximum):
    if (not isinstance(value, dict) or not 1 <= len(value) <= maximum or any(
            type(key) is not str or not key.strip() or len(key) > 64 or not key.isprintable() for key in value)):
        raise SensesError("invalid_request", "Expected a bounded mapping of named comparisons")
    return value


def _selectors(selectors):
    return {name: _comparison_selector(selector) for name, selector in _named_values(selectors, 32).items()}


def _static_page(source, selectors, allow_hosts, settings):
    content = None
    revision = None
    try:
        content = _comparison_source(source, allow_hosts, settings)
        initial = _view(content, settings)
    except SensesError as error:
        static = {name: _empty_side(error.code) for name in selectors}
        browser_status = error.code
        content = None
    else:
        revision = initial.revision
        static = {name: _view_result(initial, selector) for name, selector in selectors.items()}
        browser_status = "disabled"
    fields = {name: _pair(static[name], _empty_side(browser_status), revision, selector)
              for name, selector in selectors.items()}
    return content, {"status": "incomplete", "source_revision": revision, "fields": fields}


def _finish_page(page, selectors, view):
    for name, selector in selectors.items():
        rendered = _empty_side(view.code) if isinstance(view, SensesError) else _view_result(view, selector)
        static = page["fields"][name]["static"]
        page["fields"][name] = _pair(static, rendered, page["source_revision"], selector)
    if all(field["status"] != "incomplete" for field in page["fields"].values()):
        page["status"] = "complete"
    return page


def compare_page(source: bytes | str, *, selectors: dict, allow_hosts=(), browser=False, browser_assets=False,
                 settings=None) -> dict:
    """Compare named critical fields using one initial acquisition and one optional render."""
    selectors = _selectors(selectors)
    settings = _comparison_settings(browser, browser_assets, settings)
    content, page = _static_page(source, selectors, allow_hosts, settings)
    if browser and content is not None:
        try:
            rendered = _render_view(content, browser_assets, settings)
        except SensesError as error:
            rendered = error
        _finish_page(page, selectors, rendered)
    return page


def _scope_for_pages(sources):
    scopes = set()
    for source in sources:
        if isinstance(source, bytes):
            scopes.add(None)
            continue
        if not isinstance(source, str):
            raise SensesError("invalid_request", "Expected explicit HTML bytes or an authorized HTTPS URL")
        try:
            _, host = _url(source)
        except SensesError:
            continue
        scopes.add(host)
    return scopes


def compare_pages(pages: dict, *, allow_hosts=(), browser=False, browser_assets=False, settings=None) -> dict:
    """Compare a bounded same-host or local task with isolated contexts in one optional worker."""
    settings = _comparison_settings(browser, browser_assets, settings)
    allow_hosts = tuple(allow_hosts)
    requests = {}
    for name, entry in _named_values(pages, 8).items():
        if not isinstance(entry, dict) or entry.keys() != {"source", "selectors"}:
            raise SensesError("invalid_request", "Each page requires a source and named selectors")
        requests[name] = (entry["source"], _selectors(entry["selectors"]))
    if len(_scope_for_pages(source for source, _ in requests.values())) > 1:
        raise SensesError("invalid_request", "A browser task requires local bytes or one HTTPS host")

    results, contents = {}, {}
    for name, (source, selectors) in requests.items():
        content, results[name] = _static_page(source, selectors, allow_hosts, settings)
        if content is not None:
            contents[name] = content
    if browser and contents:
        _finish_task(results, requests, contents, browser_assets, settings)
    status = "complete" if all(result["status"] == "complete" for result in results.values()) else "incomplete"
    return {"status": status, "pages": results}


def _finish_task(results, requests, contents, browser_assets, settings):
    from ._web_browser import capture_many

    urls = [getattr(content, "url", None) for content in contents.values()]
    origins = {urlsplit(url).hostname if url else None for url in urls}
    try:
        if len(origins) > 1:
            raise SensesError("denied", "Redirects left the task's common browser host")
        jobs = [{"html": _decode(content), "url": url, "assets": bool(browser_assets and url), "screenshot": False}
                for content, url in zip(contents.values(), urls, strict=True)]
        parallel = (len(jobs) > 1 and not browser_assets
                    and all(isinstance(source, bytes) for source, _ in requests.values()))
        captures = capture_many(jobs, settings=settings, parallel=parallel)
    except SensesError as error:
        captures = [error] * len(contents)
    for (name, content), captured in zip(contents.items(), captures, strict=True):
        if isinstance(captured, SensesError):
            view = captured
        else:
            try:
                view = _view(_rendered_bytes(content, captured), settings)
            except SensesError as error:
                view = error
        _finish_page(results[name], requests[name][1], view)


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
