"""Bounded structural observations for archives and interchange formats."""

from contextlib import contextmanager
import gzip
from io import BytesIO
import json
from math import isfinite
from pathlib import PurePosixPath
import posixpath
import re
import stat
import struct
import tarfile
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
import zipfile
import zlib

from .errors import SensesError


SUFFIXES = (".zip", ".tar", ".tgz", ".gz", ".epub", ".gltf", ".glb", ".obj", ".stl",
            ".psd", ".xcf", ".rtf", ".yaml", ".yml", ".xml", ".7z")
ARCHIVE_BYTES = 16 * 1024 * 1024
MEMBER_BYTES = 8 * 1024 * 1024
DIRECTORY_BYTES = 512 * 1024
MAX_MEMBERS = 256
TEXT_BYTES = 1024 * 1024
MAX_NODES = 4096
MAX_DEPTH = 32
MAX_VALUE_CHARS = 8192
_DTD = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


def _require(ok, message, code="invalid_source"):
    if not ok:
        raise SensesError(code, message)


def _observation(method, value, location=None, limitations=(), version="1"):
    return {"kind": "extraction", "method": method, "method_version": version,
            "location": {} if location is None else location, "value": value, "limitations": list(limitations)}


def _selector(selector, fields):
    _require(selector.keys() <= fields, "Unsupported selector for this format", "invalid_request")


def _one_based(value):
    _require(type(value) is int and value > 0, "Expected a one-based position", "invalid_request")
    return value


def _member_name(name):
    normalized = name.removesuffix("/")
    parts = normalized.split("/")
    _require(normalized and len(normalized.encode("utf-8")) <= 512 and "\\" not in name and ":" not in name
             and not any(ord(character) < 32 or ord(character) == 127 for character in name)
             and not any(part in {"", ".", ".."} for part in parts), "Unsafe archive member name", "denied")
    return normalized


@contextmanager
def _zip(content):
    tail = content[-65557:]
    offset = tail.rfind(b"PK\x05\x06")
    _require(offset >= 0 and len(tail) - offset >= 22, "Invalid ZIP end record")
    _, disk, directory_disk, local_count, count, size, position, comment = struct.unpack_from("<4s4H2IH", tail, offset)
    _require(disk == directory_disk == 0 and local_count == count and comment == len(tail) - offset - 22,
             "Split or malformed ZIP archive", "unsupported")
    _require(count <= MAX_MEMBERS and size <= DIRECTORY_BYTES, "ZIP directory exceeds limit", "limit")
    _require(position + size <= len(content) - len(tail) + offset, "Invalid ZIP directory position")
    with zipfile.ZipFile(BytesIO(content)) as archive:
        items = archive.infolist()
        _require(len(items) == count, "ZIP directory entry count differs from trailer")
        _require(sum(item.file_size for item in items) <= ARCHIVE_BYTES * 2, "ZIP expansion exceeds limit", "limit")
        members = {}
        for item in items:
            name = _member_name(item.orig_filename)
            file_type = stat.S_IFMT(item.external_attr >> 16)
            _require(file_type in (0, stat.S_IFREG, stat.S_IFDIR) and not item.flag_bits & 1,
                     "Linked, special, or encrypted ZIP member", "denied")
            _require(name not in members, "Duplicate ZIP member name")
            _require(item.file_size <= MEMBER_BYTES, "ZIP member exceeds limit", "limit")
            members[name] = item
        yield archive, members


def _archive_items(members, mode, selector, method):
    _selector(selector, {"member"})
    if "member" in selector:
        name = selector["member"]
        _require(type(name) is str, "Member name must be text", "invalid_request")
        _require(name in members, "Archive member was not found", "not_found")
        rows = [(name, members[name])]
    else:
        rows = members.items()
    if mode == "discover" and "member" not in selector:
        return [_observation(method, {"members": list(members), "member_count": len(members)},
                             limitations=("Directory metadata only. Member bytes were not inspected.",))]
    return [_observation(method, value, {"member": name}, ("Directory metadata only.",)) for name, value in rows]


def _zip_items(content, mode, selector):
    with _zip(content) as (_, members):
        return _archive_items({name: {"size_bytes": item.file_size, "compressed_bytes": item.compress_size,
                                      "type": "directory" if item.is_dir() else "file"}
                               for name, item in members.items()}, mode, selector, "zip.directory")


def _tar_items(content, mode, selector, suffix):
    if suffix in {".tgz", ".gz"}:
        with gzip.GzipFile(fileobj=BytesIO(content)) as stream:
            content = stream.read(ARCHIVE_BYTES + 1)
        _require(len(content) <= ARCHIVE_BYTES, "Gzip expansion exceeds limit", "limit")
    with tarfile.open(fileobj=BytesIO(content), mode="r:") as archive:
        members = {}
        for item in archive:
            _require(len(members) < MAX_MEMBERS and 0 <= item.size <= MEMBER_BYTES, "TAR member exceeds limit", "limit")
            _require((item.isfile() or item.isdir()) and not item.issparse(), "Linked or special TAR member", "denied")
            _require(item.offset_data + item.size <= len(content), "Truncated TAR member")
            name = _member_name(item.name)
            _require(name not in members, "Duplicate TAR member name")
            members[name] = {"size_bytes": item.size, "type": "directory" if item.isdir() else "file"}
    return _archive_items(members, mode, selector, "tar.directory")


def _text(content):
    _require(len(content) <= TEXT_BYTES, "Text exceeds format limit", "limit")
    return content.decode("utf-8-sig")


def _xml_tree(content):
    text = _text(content)
    _require(not _DTD.search(text), "Document type and entity declarations are disabled", "denied")
    root = ElementTree.fromstring(text)
    stack = [(root, 1)]
    nodes = []
    while stack:
        item, depth = stack.pop()
        _require(len(nodes) < MAX_NODES and depth <= MAX_DEPTH, "XML structure exceeds limit", "limit")
        nodes.append(item)
        stack.extend((child, depth + 1) for child in reversed(item))
    return root, nodes


def _local_name(element):
    return element.tag.rsplit("}", 1)[-1]


def _xml(content, mode, selector):
    _selector(selector, {"element"})
    root, nodes = _xml_tree(content)
    if mode == "discover" and "element" not in selector:
        return [_observation("xml.structure", {"root": root.tag, "elements": len(nodes)})]
    number = _one_based(selector.get("element", 1))
    _require(number <= len(nodes), "XML element was not found", "not_found")
    item = nodes[number - 1]
    value = {"tag": item.tag, "attributes": dict(item.attrib), "text": (item.text or "").strip()}
    _require(len(json.dumps(value, ensure_ascii=False)) <= MAX_VALUE_CHARS, "XML element value exceeds limit", "limit")
    return [_observation("xml.structure", value, {"element": number}, ("Direct element text only.",))]


def _member_xml(archive, names, name):
    _require(name in names and not names[name].is_dir(), "EPUB resource was not found", "invalid_source")
    item = names[name]
    _require(item.file_size <= TEXT_BYTES, "EPUB resource exceeds limit", "limit")
    with archive.open(item) as source:
        return _xml_tree(source.read(TEXT_BYTES + 1))


def _epub_path(package, href):
    url = urlsplit(href)
    _require(not url.scheme and not url.netloc and not url.query and not url.fragment,
             "External EPUB chapter references are disabled", "denied")
    member = unquote(url.path, errors="strict")
    _require(member and not member.startswith("/"), "Expected a relative EPUB chapter reference", "denied")
    return _member_name(posixpath.normpath(str(PurePosixPath(package).parent / member)))


def _paragraphs(element):
    excluded = {"script", "style", "svg", "head", "template", "noscript"}

    def visible_text(node):
        chunks = [node.text or ""]
        for child in node:
            if _local_name(child) not in excluded and "hidden" not in child.attrib:
                chunks.append(visible_text(child))
            chunks.append(child.tail or "")
        return "".join(chunks)

    stack = [element]
    while stack:
        node = stack.pop()
        tag = _local_name(node)
        if tag in excluded or "hidden" in node.attrib:
            continue
        if tag in {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote"}:
            text = " ".join(visible_text(node).split())
            if text:
                yield text
        else:
            stack.extend(reversed(node))


def _epub(content, mode, selector):
    _selector(selector, {"chapter", "paragraph"})
    with _zip(content) as (archive, members):
        _require("mimetype" in members and members["mimetype"].file_size == len(b"application/epub+zip")
                 and archive.read(members["mimetype"]) == b"application/epub+zip", "Invalid EPUB media type")
        _, container = _member_xml(archive, members, "META-INF/container.xml")
        roots = [node.get("full-path") for node in container if _local_name(node) == "rootfile"]
        _require(len(roots) == 1 and type(roots[0]) is str, "Expected one EPUB package document", "unsupported")
        package = _member_name(roots[0])
        _, nodes = _member_xml(archive, members, package)
        items = {}
        spine = []
        title = ""
        for node in nodes:
            tag = _local_name(node)
            if tag == "title" and not title:
                title = (node.text or "").strip()
                _require(len(title) <= MAX_VALUE_CHARS, "EPUB title exceeds limit", "limit")
            elif tag == "item":
                key, href = node.get("id"), node.get("href")
                _require(key and key not in items and href, "Invalid EPUB manifest item")
                items[key] = (href, node.get("media-type"))
            elif tag == "itemref":
                spine.append(node.get("idref"))
        _require(len(spine) <= MAX_MEMBERS and all(key in items for key in spine), "Invalid or oversized EPUB spine")
        if mode == "discover" and not selector:
            return [_observation("epub.spine", {"title": title, "chapters": len(spine)}, {"member": package})]
        chapter = _one_based(selector.get("chapter", 1))
        _require(chapter <= len(spine), "EPUB chapter was not found", "not_found")
        href, kind = items[spine[chapter - 1]]
        _require(kind == "application/xhtml+xml", "Only XHTML spine entries are supported", "unsupported")
        name = _epub_path(package, href)
        tree, _ = _member_xml(archive, members, name)
        passages = list(_paragraphs(tree))
        if "paragraph" in selector or mode == "extract":
            number = _one_based(selector.get("paragraph", 1))
            _require(number <= len(passages), "EPUB paragraph was not found", "not_found")
            value = passages[number - 1]
            _require(len(value) <= MAX_VALUE_CHARS, "EPUB paragraph exceeds limit", "limit")
            return [_observation("epub.xhtml", value, {"member": name, "chapter": chapter, "paragraph": number},
                                 ("Extracted XHTML text. CSS layout and visibility were not evaluated.",))]
        return [_observation("epub.xhtml", {"paragraphs": len(passages)}, {"member": name, "chapter": chapter})]


def _json_unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate key in glTF JSON")
        result[key] = value
    return result


def _invalid_json_number(_):
    raise SensesError("invalid_source", "Nonfinite glTF JSON number")


def _json_float(raw):
    number = float(raw)
    _require(isfinite(number), "Nonfinite glTF JSON number")
    return number


def _gltf(content, binary):
    if binary:
        magic, version, total = struct.unpack_from("<4sII", content)
        _require(magic == b"glTF" and version == 2 and total == len(content), "Invalid GLB header")
        length, kind = struct.unpack_from("<II", content, 12)
        _require(kind == 0x4E4F534A and length % 4 == 0 and 20 + length <= total, "Invalid GLB JSON chunk")
        offset = 20 + length
        while offset < total:
            chunk_size, chunk_type = struct.unpack_from("<II", content, offset)
            _require(chunk_type != kind and chunk_size % 4 == 0 and offset + 8 + chunk_size <= total, "Invalid GLB chunk")
            offset += 8 + chunk_size
        content = content[20:20 + length]
    gltf = json.loads(_text(content), object_pairs_hook=_json_unique,
                      parse_constant=_invalid_json_number, parse_float=_json_float)
    _require(type(gltf) is dict and type(gltf.get("asset")) is dict and gltf["asset"].get("version") == "2.0",
             "Expected a glTF 2.0 asset")
    fields = ("scenes", "nodes", "meshes", "materials", "textures", "images", "buffers", "animations")
    parts = {field: gltf.get(field, []) for field in fields}
    _require(all(type(items) is list and all(type(item) is dict for item in items) for items in parts.values()),
             "Invalid glTF object list")
    references = sum("uri" in item for item in parts["buffers"] + parts["images"])
    return {"version": "2.0", **{field: len(items) for field, items in parts.items()}, "uri_references": references}


def _xyz(parts):
    _require(len(parts) == 3, "Expected a three-dimensional point")
    coordinates = tuple(map(float, parts))
    _require(all(isfinite(value) for value in coordinates), "Invalid geometry coordinate")
    return coordinates


def _bounds(points):
    minimum, maximum = None, None
    for point in points:
        _require(all(isfinite(value) for value in point), "Invalid geometry coordinate")
        if minimum is None:
            minimum, maximum = list(point), list(point)
        else:
            for axis, value in enumerate(point):
                minimum[axis] = min(minimum[axis], value)
                maximum[axis] = max(maximum[axis], value)
    return None if minimum is None else {"min": minimum, "max": maximum}


def _obj(content):
    vertices = []
    faces = 0
    last_index = 0
    for line in _text(content).splitlines():
        parts = line.partition("#")[0].split()
        if not parts:
            continue
        if parts[0] == "v":
            _require(len(parts) in {4, 5}, "Unsupported OBJ vertex layout", "unsupported")
            if len(parts) == 5:
                _require(float(parts[4]) == 1, "Non-unit homogeneous OBJ vertices are unsupported", "unsupported")
            vertices.append(_xyz(parts[1:4]))
        elif parts[0] == "f":
            indices = [int(token.split("/", 1)[0]) for token in parts[1:]]
            _require(len(indices) >= 3 and all(index and index >= -len(vertices) for index in indices),
                     "Invalid OBJ face indices")
            last_index = max(last_index, max(indices))
            faces += 1
    _require(vertices and last_index <= len(vertices), "Invalid OBJ vertex references")
    return {"vertices": len(vertices), "faces": faces, "bounds": _bounds(vertices)}


def _stl(content):
    if len(content) >= 84:
        triangles, = struct.unpack_from("<I", content, 80)
        if 84 + triangles * 50 == len(content):
            def vertices():
                for triangle in struct.iter_unpack("<12fH", memoryview(content)[84:]):
                    yield triangle[3:6]
                    yield triangle[6:9]
                    yield triangle[9:12]
            return {"encoding": "binary", "triangles": triangles, "bounds": _bounds(vertices())}
    lines = [line.split() for line in _text(content).splitlines() if line.strip()]
    _require(lines and lines[0][0] == "solid" and lines[-1][0] == "endsolid", "Invalid STL structure")
    body = lines[1:-1]
    _require(len(body) % 7 == 0, "Incomplete ASCII STL triangle")
    vertices = []
    for offset in range(0, len(body), 7):
        normal, begin, first, second, third, end, facet = body[offset:offset + 7]
        _require(normal[:2] == ["facet", "normal"] and begin == ["outer", "loop"] and end == ["endloop"]
                 and facet == ["endfacet"] and all(row[0] == "vertex" for row in (first, second, third)),
                 "Invalid ASCII STL triangle")
        _xyz(normal[2:])
        vertices.extend(_xyz(row[1:]) for row in (first, second, third))
    return {"encoding": "ascii", "triangles": len(body) // 7, "bounds": _bounds(vertices)}


def _psd(content):
    signature, version, reserved, channels, height, width, depth, color = struct.unpack_from(">4sH6sHIIHH", content)
    _require(signature == b"8BPS" and version == 1 and reserved == b"\0" * 6 and 1 <= channels <= 56
             and 1 <= width <= 30_000 and 1 <= height <= 30_000 and depth in (1, 8, 16, 32)
             and color in (0, 1, 2, 3, 4, 7, 8, 9), "Invalid or unsupported PSD header")
    return {"version": version, "width": width, "height": height, "channels": channels,
            "bits_per_channel": depth, "color_mode_code": color}


def _xcf(content):
    tag = content[:14]
    _require(re.fullmatch(rb"gimp xcf (?:file|v[0-9]{3})\x00", tag), "Invalid XCF header")
    revision = 0 if tag[9:13] == b"file" else int(tag[10:13])
    width, height, color = struct.unpack_from(">III", content, 14)
    _require(0 < width and 0 < height and color in (0, 1, 2), "Invalid XCF dimensions or color mode")
    value = {"version": revision, "width": width, "height": height, "base_type_code": color}
    if revision >= 4:
        value["precision_code"], = struct.unpack_from(">I", content, 26)
    return value


def _seven_zip(content):
    _require(len(content) >= 32 and content[:6] == b"7z\xbc\xaf\x27\x1c", "Invalid 7z signature")
    major, minor, initial_crc, offset, size, expected = struct.unpack_from("<BBIQQI", content, 6)
    _require(major == 0 and zlib.crc32(content[12:32]) == initial_crc, "Invalid 7z start header")
    _require(size <= DIRECTORY_BYTES, "7z next header exceeds limit", "limit")
    start = 32 + offset
    _require(start + size <= len(content), "Truncated 7z next header")
    header = content[start:start + size]
    _require(zlib.crc32(header) == expected and (not header or header[0] in (0x01, 0x17)), "Invalid 7z next header")
    return {"version": f"{major}.{minor}", "next_header_offset": start, "next_header_bytes": size,
            "encoded_header": header.startswith(b"\x17")}


_RTF_TOKEN = re.compile(r"(?P<brace>[{}])|\\(?P<word>[A-Za-z]+)(?P<arg>-?[0-9]+)? ?|"
                        r"\\'(?P<hex>[0-9a-fA-F]{2})|\\(?P<escape>[^A-Za-z'])|"
                        r"(?P<plain>[^\\{}\r\n]+)|[\r\n]+")
_RTF_SKIP = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "field", "header", "footer"}
_RTF_FORMAT = {"ansi", "deff", "deflang", "viewkind", "f", "fs", "b", "i", "ul", "ulnone", "cf", "highlight",
               "plain", "pard", "ql", "qc", "qr", "qj", "sa", "sb", "li", "ri", "fi", "lang", "ltrch", "rtlch"}


def _rtf_paragraphs(content):
    _require(len(content) <= TEXT_BYTES, "RTF input exceeds limit", "limit")
    source = content.decode("cp1252").strip()
    _require(source.startswith("{\\rtf1") and source.endswith("}"), "Expected an RTF 1 document")
    stack = []
    paragraphs = []
    pieces = []

    def finish_paragraph():
        text = "".join(pieces).strip()
        if text:
            paragraphs.append(text)
        pieces.clear()

    end = 0
    fallback = 0
    for token in _RTF_TOKEN.finditer(source):
        _require(token.start() == end, "Invalid RTF escape")
        end = token.end()
        brace, word, argument, byte, escaped, plain = token.groups()
        if brace == "{":
            _require(len(stack) < MAX_DEPTH and (stack or token.start() == 0), "Invalid or oversized RTF group")
            stack.append(stack[-1].copy() if stack else [False, 1])
        elif brace == "}":
            _require(stack, "Unbalanced RTF group")
            stack.pop()
            fallback = 0
        else:
            _require(stack, "RTF content outside root group")
            if word == "bin":
                raise SensesError("unsupported", "Binary RTF destinations are unsupported")
            if escaped == "*" or word in _RTF_SKIP:
                stack[-1][0] = True
            if stack[-1][0]:
                continue
            if word == "uc":
                count = int(argument)
                _require(0 <= count <= 4, "Unsupported RTF fallback length", "unsupported")
                stack[-1][1] = count
            elif word == "u":
                code = int(argument)
                _require(-32768 <= code <= 32767 and not 0xD800 <= code % 65536 <= 0xDFFF,
                         "Unsupported RTF Unicode code point", "unsupported")
                pieces.append(chr(code % 65536))
                fallback = stack[-1][1]
            elif word == "par":
                finish_paragraph()
            elif word in {"line", "tab"}:
                pieces.append("\n" if word == "line" else "\t")
            elif word is not None:
                _require(word in _RTF_FORMAT or (word == "rtf" and argument == "1")
                         or (word == "ansicpg" and argument == "1252"), "Unsupported RTF control word", "unsupported")
            elif byte is not None or escaped is not None or plain is not None:
                if byte is not None:
                    text = bytes.fromhex(byte).decode("cp1252")
                elif escaped is not None:
                    _require(escaped in "{}\\~-_", "Unsupported RTF escape", "unsupported")
                    text = {"~": "\u00a0", "-": "\u00ad", "_": "\u2011"}.get(escaped, escaped)
                else:
                    text = plain
                skipped = min(fallback, len(text))
                fallback -= skipped
                pieces.append(text[skipped:])
    _require(not stack and end == len(source), "Unbalanced RTF input")
    finish_paragraph()
    return paragraphs


def _rtf(content, mode, selector):
    _selector(selector, {"paragraph"})
    paragraphs = _rtf_paragraphs(content)
    if mode == "discover" and not selector:
        return [_observation("rtf.text", {"paragraphs": len(paragraphs)})]
    number = _one_based(selector.get("paragraph", 1))
    _require(number <= len(paragraphs), "RTF paragraph was not found", "not_found")
    text = paragraphs[number - 1]
    _require(len(text) <= MAX_VALUE_CHARS, "RTF paragraph exceeds limit", "limit")
    return [_observation("rtf.text", text, {"paragraph": number}, ("Basic RTF text. Layout was not evaluated.",))]


def _yaml(content, mode, selector):
    _selector(selector, {"pointer"})
    try:
        import yaml
    except ImportError:
        raise SensesError("unavailable", "YAML support requires the formats extra") from None
    source = _text(content)
    events = yaml.events
    depth = 0
    count = 0
    documents = 0
    try:
        for event in yaml.parse(source, Loader=yaml.BaseLoader):
            _require(not getattr(event, "anchor", None) and not getattr(event, "tag", None)
                     and not isinstance(event, events.AliasEvent), "YAML aliases, anchors, and explicit tags are disabled", "denied")
            if isinstance(event, events.DocumentStartEvent):
                documents += 1
                _require(documents == 1, "Expected a single YAML document", "unsupported")
            elif isinstance(event, events.CollectionStartEvent):
                depth += 1
                count += 1
            elif isinstance(event, events.CollectionEndEvent):
                depth -= 1
            elif isinstance(event, events.ScalarEvent):
                count += 1
            _require(depth <= MAX_DEPTH and count <= MAX_NODES, "YAML structure exceeds limit", "limit")
        node = yaml.compose(source, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        raise SensesError("invalid_source", "Invalid YAML document") from None
    _require(node is not None, "Empty YAML document")

    def mapping(item):
        result = {}
        for key, value in item.value:
            _require(isinstance(key, yaml.ScalarNode) and key.value not in result, "Invalid or duplicate YAML key")
            _require(len(key.value) <= 512, "YAML key exceeds limit", "limit")
            result[key.value] = value
        return result

    pending = [node]
    while pending:
        item = pending.pop()
        if isinstance(item, yaml.MappingNode):
            pending.extend(mapping(item).values())
        elif isinstance(item, yaml.SequenceNode):
            pending.extend(item.value)
    pointer = selector.get("pointer", "")
    _require(type(pointer) is str and len(pointer) <= MAX_VALUE_CHARS and (not pointer or pointer.startswith("/"))
             and re.search(r"~(?![01])", pointer) is None, "Invalid YAML pointer", "invalid_request")
    for segment in pointer.split("/")[1:]:
        key = segment.replace("~1", "/").replace("~0", "~")
        if isinstance(node, yaml.MappingNode):
            node = mapping(node).get(key)
        elif isinstance(node, yaml.SequenceNode) and re.fullmatch(r"0|[1-9][0-9]{0,3}", key) and int(key) < len(node.value):
            node = node.value[int(key)]
        else:
            node = None
        _require(node is not None, "YAML position was not found", "not_found")
    if isinstance(node, yaml.MappingNode):
        keys = list(mapping(node))
        value = {"type": "mapping", "keys": keys[:64], "key_count": len(keys)}
    elif isinstance(node, yaml.SequenceNode):
        value = {"type": "sequence", "items": len(node.value)}
    else:
        value = node.value
    _require(len(json.dumps(value, ensure_ascii=False)) <= MAX_VALUE_CHARS, "YAML value exceeds limit", "limit")
    location = {"pointer": pointer, "line": node.start_mark.line + 1, "column": node.start_mark.column + 1}
    return [_observation("yaml.structure", value, location, ("Scalars are returned as strings.",), f"1+pyyaml.{yaml.__version__}")]


def _metadata(suffix, content, selector):
    _selector(selector, {"field"})
    readers = {".obj": _obj, ".stl": _stl, ".psd": _psd, ".xcf": _xcf, ".7z": _seven_zip}
    if suffix in {".gltf", ".glb"}:
        fields = _gltf(content, binary=suffix == ".glb")
        method = f"{suffix[1:]}.structure"
        limit = "JSON structure only. Referenced resources and binary geometry were not loaded."
    else:
        fields = readers[suffix](content)
        if suffix in {".obj", ".stl"}:
            method = f"{suffix[1:]}.geometry"
            limit = "Vertex geometry only. Topology, appearance, and external references were not evaluated."
        else:
            method = f"{suffix[1:]}.header"
            limit = "Header metadata only. Content and rendering were not verified."
    location = {"offset": 0}
    if "field" in selector:
        field = selector["field"]
        _require(type(field) is str, "Field name must be text", "invalid_request")
        _require(field in fields, "Metadata field was not found", "not_found")
        location["field"] = field
        fields = fields[field]
    return [_observation(method, fields, location, (limit,))]


def read(content: bytes, suffix: str, *, mode: str, selector: dict, options: dict, settings: dict) -> list[dict]:
    """Return bounded observations without accessing external resources or the filesystem."""
    _require(suffix in SUFFIXES, "Unsupported source format", "unsupported")
    _require(mode in {"discover", "inspect", "extract"} and type(selector) is dict and options == {},
             "Invalid structured format request", "invalid_request")
    _require(len(content) <= ARCHIVE_BYTES, "Source exceeds format limit", "limit")
    try:
        if suffix == ".zip":
            return _zip_items(content, mode, selector)
        if suffix in {".tar", ".tgz", ".gz"}:
            return _tar_items(content, mode, selector, suffix)
        if suffix == ".epub":
            return _epub(content, mode, selector)
        if suffix == ".xml":
            return _xml(content, mode, selector)
        if suffix == ".rtf":
            return _rtf(content, mode, selector)
        if suffix in {".yaml", ".yml"}:
            return _yaml(content, mode, selector)
        return _metadata(suffix, content, selector)
    except SensesError:
        raise
    except (ValueError, TypeError, OSError, EOFError, RecursionError, struct.error, zlib.error,
            ElementTree.ParseError, zipfile.BadZipFile, tarfile.TarError):
        raise SensesError("invalid_source", "Malformed structured source") from None
