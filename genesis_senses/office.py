"""Read stored Office contents and check a bounded grammar of XLSX arithmetic."""

from bisect import bisect_left
from decimal import Decimal, InvalidOperation
from io import BytesIO
from itertools import islice
from math import isfinite
from pathlib import PurePosixPath
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from . import _office_formula
from .errors import SensesError


SUFFIXES = (".xlsx", ".docx", ".pptx", ".ods", ".odt", ".odp")
_NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    **{name: f"urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"
       for name in ("office", "table", "text", "style", "presentation")},
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
}
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_MAX_ROWS, _MAX_COLUMNS = 1_048_576, 16_384
_MAX_XML, _MAX_PACKAGE, _MAX_ENTRIES = 16 * 1024**2, 128 * 1024**2, 2048
_MAX_TEXT = 256 * 1024
_DEFAULT_ITEMS = 12
_CACHE_NOTE = "Formula cache is stored in the source and was not recalculated or verified."
_DISPLAY_NOTE = "Formatting is an estimate without rendering, locale or cell width."
_STYLES = {0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 49: "@"}


def _require(condition, code, message):
    if not condition:
        raise SensesError(code, message)


def _q(name):
    prefix, local = name.split(":", 1)
    return f"{{{_NS[prefix]}}}{local}"


def _find(node, path):
    return node.find(path, _NS)


def _all(node, path):
    return node.findall(path, _NS)


def _name(node):
    return node.tag.rsplit("}", 1)[-1]


def _obs(suffix, location, value, limitations=(), *, kind="extraction"):
    return {"kind": kind, "location": location, "value": value, "method": "office-" + suffix[1:],
            "method_version": "1", "limitations": list(limitations)}


class _Package:
    def __init__(self, archive):
        self.archive = archive
        entries = archive.infolist()
        self.names = {entry.filename for entry in entries}
        _require(len(entries) <= _MAX_ENTRIES and sum(entry.file_size for entry in entries) <= _MAX_PACKAGE,
                 "limit", "Office archive exceeds inspection limits.")
        _require(len(entries) == len(self.names), "invalid_source", "Office archive contains duplicate parts.")

    def xml(self, name, *, optional=False):
        if optional and name not in self.names:
            return None
        _require(name in self.names, "invalid_source", "A required Office part is missing.")
        entry = self.archive.getinfo(name)
        _require(entry.file_size <= _MAX_XML and not entry.flag_bits & 1,
                 "limit", "Office XML part is too large or encrypted.")
        with self.archive.open(entry) as stream:
            raw = stream.read(_MAX_XML + 1)
        _require(len(raw) == entry.file_size, "invalid_source", "Office XML part size does not match its directory.")
        _require(b"<!DOCTYPE" not in raw.replace(b"\0", b"").upper(),
                 "invalid_source", "Office XML with a document type is not supported.")
        return ET.fromstring(raw)

    def relationships(self, part):
        folder, name = posixpath.split(part)
        tree = self.xml(posixpath.join(folder, "_rels", name + ".rels"), optional=True)
        result = {}
        if tree is not None:
            for row in _all(tree, "rel:Relationship"):
                key, target = row.get("Id"), row.get("Target")
                _require(bool(key) and key not in result and bool(target), "invalid_source", "Invalid Office relationship.")
                if row.get("TargetMode", "Internal") == "Internal" and not re.search(r"[\\:#?\x00]", target):
                    normalized = posixpath.normpath(target.lstrip("/") if target.startswith("/") else
                                                   posixpath.join(folder, target))
                    relative = PurePosixPath(normalized)
                    if relative.parts and ".." not in relative.parts:
                        result[key] = normalized
                        continue
                result[key] = None
        return result


def _keys(selector, permitted):
    _require(selector.keys() <= set(permitted), "invalid_request", "Unknown Office selector field.")


def _index(value):
    _require(type(value) is int and 1 <= value <= _MAX_ROWS, "invalid_request", "Expected a positive one-based index.")
    return value


def _select(items, number):
    index = _index(number)
    _require(index <= len(items), "not_found", "Requested item was not found.")
    return items[index - 1]


def _column(number):
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _coordinate(address, *, code="invalid_request"):
    match = _CELL.fullmatch(address.upper()) if type(address) is str else None
    _require(match is not None, code, "Expected a spreadsheet cell, for example E42.")
    letters, row = match.groups()
    column = 0
    for char in letters:
        column = column * 26 + ord(char) - 64
    _require(int(row) <= _MAX_ROWS and column <= _MAX_COLUMNS, code, "Spreadsheet cell is outside its coordinate limits.")
    return int(row), column


def _cell_rectangle(first, second):
    try:
        start, end = _coordinate(first), _coordinate(second)
    except SensesError:
        return None
    top, bottom = sorted((start[0], end[0]))
    left, right = sorted((start[1], end[1]))
    addresses = (f"{_column(column)}{row}" for row in range(top, bottom + 1) for column in range(left, right + 1))
    return (bottom - top + 1) * (right - left + 1), addresses


def _integer(value, maximum=_MAX_ROWS):
    _require(type(value) is str and re.fullmatch(r"[0-9]{1,10}", value) and int(value) <= maximum,
             "invalid_source", "Invalid numeric Office attribute.")
    return int(value)


def _flag(value):
    return value in ("true", "1", "on")


def _number(value):
    _require(len(value) <= 128 and re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?", value),
             "invalid_source", "Invalid spreadsheet number.")
    if value.lstrip("+-").isdigit():
        return int(value)
    number = float(value)
    _require(isfinite(number), "invalid_source", "Spreadsheet number is not finite.")
    return number


def _part(relationships, identifier):
    value = relationships.get(identifier)
    _require(value is not None, "invalid_source", "Office relationship is missing or references an external part.")
    return value


def _format(value, style):
    if value is None or style is None:
        return None
    if type(value) is bool:
        return "TRUE" if value else "FALSE"
    if type(value) is str:
        return value
    if style == "General":
        return str(value)
    if style not in {"0", "0.00", "#,##0", "#,##0.00", "0%", "0.00%"}:
        return None
    try:
        number = Decimal(str(value))
        if style.endswith("%"):
            return format(number, ".2%" if "." in style else ".0%")
        return format(number, ("," if "," in style else "") + (".2f" if "." in style else ".0f"))
    except InvalidOperation:
        return None


def _xlsx_styles(package):
    root = package.xml("xl/styles.xml", optional=True)
    if root is None:
        return [_STYLES[0]]
    codes = {**_STYLES, **{_integer(item.get("numFmtId")): item.get("formatCode")
                          for item in _all(root, "m:numFmts/m:numFmt")}}
    return [codes.get(_integer(item.get("numFmtId", "0"))) for item in _all(root, "m:cellXfs/m:xf")] or [_STYLES[0]]


def _xlsx_text(node):
    return "".join(item.text or "" for path in ("m:t", "m:r/m:t") for item in _all(node, path))


def _xlsx_value(cell, strings):
    form = cell.get("t", "n")
    if form == "inlineStr":
        inline = _find(cell, "m:is")
        return (_xlsx_text(inline) if inline is not None else ""), "text"
    raw = cell.findtext("m:v", namespaces=_NS)
    if raw in (None, ""):
        return None, "blank"
    if form == "s":
        index = _integer(raw, len(strings))
        _require(index < len(strings), "invalid_source", "Shared string index is missing.")
        return strings[index], "text"
    if form == "b":
        _require(raw in ("0", "1"), "invalid_source", "Invalid spreadsheet Boolean.")
        return raw == "1", "boolean"
    if form == "n":
        return _number(raw), "number"
    _require(form in ("e", "str", "d"), "invalid_source", "Unknown spreadsheet cell value type.")
    return raw, {"e": "error", "str": "text", "d": "date"}[form]


def _cell_observation(suffix, location, details, mode, view):
    limitations = []
    if details["visibility"] == "hidden":
        limitations.append("The cell is hidden by its sheet, row or column.")
    if details["cache_status"] == "saved_unverified":
        limitations.append(_CACHE_NOTE)
    elif details["cache_status"] == "missing":
        limitations.append("There is no saved formula result in the source.")
    check = details.get("formula_check")
    if check is not None and check["status"] == "mismatch":
        limitations.append("The independent decimal check disagrees with the stored formula result.")
    elif check is not None and check["status"] == "uncertain":
        limitations.append("Independent numeric checking is unavailable for this formula or its dependencies.")
    if details["value_type"] == "error":
        limitations.append("The source contains a spreadsheet error value.")
    if details["display_status"] == "format_estimate" and (mode == "inspect" or view == "display"):
        limitations.append(_DISPLAY_NOTE)
    if view == "display" and details["display"] is None:
        limitations.append("Display formatting is unavailable from this stored representation.")
    if view == "formula" and details["formula"] is None:
        limitations.append("No local formula expression is stored for this cell.")
    value = details if mode == "inspect" else details[view]
    return _obs(suffix, location, value, limitations, kind="uncertainty" if value is None else "extraction")


def _spreadsheet_selector(selector):
    _keys(selector, ("sheet", "cell", "view"))
    sheet, cell, view = selector.get("sheet"), selector.get("cell"), selector.get("view", "value")
    _require("sheet" not in selector or type(sheet) is str and bool(sheet), "invalid_request", "Invalid worksheet name.")
    _require(view in ("value", "formula", "display") and ("view" not in selector or "cell" in selector),
             "invalid_request", "Cell view must be value, formula or display.")
    return sheet, _coordinate(cell) if "cell" in selector else None, view


def _worksheet(entries, name):
    _require(bool(entries), "invalid_source", "Spreadsheet has no worksheets.")
    if name is None:
        return next((entry for entry in entries if entry["visibility"] == "visible"), entries[0])
    for entry in entries:
        if entry["name"] == name:
            return entry
    raise SensesError("not_found", "Worksheet was not found.")


def _xlsx(package, mode, selector):
    suffix, part = ".xlsx", "xl/workbook.xml"
    sheet, position, view = _spreadsheet_selector(selector)
    book = package.xml(part)
    elements = _all(book, "m:sheets/m:sheet")
    entries = [{"name": item.get("name"), "visibility": item.get("state", "visible")} for item in elements]
    _require(bool(entries) and all(type(item["name"]) is str and item["name"] and
                                  item["visibility"] in ("visible", "hidden", "veryHidden") for item in entries)
             and len({item["name"] for item in entries}) == len(entries), "invalid_source", "Invalid worksheet list.")
    if sheet is None and position is None and mode in ("discover", "inspect"):
        calc = _find(book, "m:calcPr")
        return [_obs(suffix, {}, {"sheets": entries, "calculation": {} if calc is None else dict(calc.attrib),
                                "external_link_count": sum(re.fullmatch(r"xl/externalLinks/externalLink[0-9]+\.xml", name)
                                                           is not None for name in package.names)})]

    chosen = _worksheet(entries, sheet)
    source = elements[entries.index(chosen)]
    name = chosen["name"]
    worksheet = package.xml(_part(package.relationships(part), source.get(_q("r:id"))))
    _require(worksheet.tag == _q("m:worksheet"), "unsupported", "This workbook item is not a cell worksheet.")
    rows = _all(worksheet, "m:sheetData/m:row")
    cells = {}
    hidden_rows = set()
    for row in rows:
        if _flag(row.get("hidden")):
            hidden_rows.add(_integer(row.get("r")))
        for cell in _all(row, "m:c"):
            coordinate = _coordinate(cell.get("r"), code="invalid_source")
            _require(coordinate not in cells, "invalid_source", "Duplicate worksheet cell.")
            cells[coordinate] = cell
    hidden_columns = [(_integer(column.get("min"), _MAX_COLUMNS), _integer(column.get("max"), _MAX_COLUMNS))
                      for column in _all(worksheet, "m:cols/m:col") if _flag(column.get("hidden"))]
    _require(all(1 <= first <= last for first, last in hidden_columns), "invalid_source", "Invalid hidden column range.")
    if position is None and mode in ("discover", "inspect"):
        return [_obs(suffix, {"sheet": name}, {**chosen, "stored_cells": len(cells), "hidden_rows": sorted(hidden_rows),
                     "hidden_columns": [f"{_column(first)}:{_column(last)}" for first, last in hidden_columns],
                     "merged_ranges": [item.get("ref") for item in _all(worksheet, "m:mergeCells/m:mergeCell")],
                     "validation_count": len(_all(worksheet, "m:dataValidations/m:dataValidation")),
                     "table_count": len(_all(worksheet, "m:tableParts/m:tablePart")),
                     "drawing_count": len(_all(worksheet, "m:drawing"))})]
    shared = package.xml("xl/sharedStrings.xml", optional=True)
    strings = [_xlsx_text(item) for item in _all(shared, "m:si")] if shared is not None else []
    styles = _xlsx_styles(package)

    def visible(coordinate):
        row, column = coordinate
        return (chosen["visibility"] == "visible" and row not in hidden_rows
                and not any(first <= column <= last for first, last in hidden_columns))

    def read_literal(address):
        try:
            operand = cells.get(_coordinate(address))
        except SensesError:
            return None
        if operand is None or operand.get("t", "n") != "n" or _find(operand, "m:f") is not None:
            return None
        return operand.findtext("m:v", namespaces=_NS) or None

    def extract(coordinate):
        row, column = coordinate
        location = {"sheet": name, "cell": f"{_column(column)}{row}"}
        cell = cells.get(coordinate)
        if cell is None:
            return _obs(suffix, location, None, ("The cell has no stored value.",), kind="uncertainty")
        value, value_type = _xlsx_value(cell, strings)
        formula = _find(cell, "m:f")
        style_index = _integer(cell.get("s", "0"))
        style = styles[style_index] if style_index < len(styles) else None
        details = {"value": value, "value_type": value_type,
                   "formula": "=" + formula.text if formula is not None and formula.text else None,
                   "cache_status": "literal" if formula is None else "missing" if value is None else "saved_unverified",
                   "display": _format(value, style), "display_status": "format_estimate",
                   "number_format": style, "visibility": "visible" if visible(coordinate) else "hidden"}
        if mode == "inspect" and formula is not None:
            expression = formula.text if formula.get("t", "normal") == "normal" else None
            cache = cell.findtext("m:v", namespaces=_NS) if value_type == "number" else None
            details["formula_check"] = _office_formula.check(
                expression, cache, cache_present=value is not None, read_literal=read_literal, rectangle=_cell_rectangle)
        return _cell_observation(suffix, location, details, mode, view)

    if position is not None:
        stored = extract(position)
        check = (stored["value"] or {}).get("formula_check") if mode == "inspect" else None
        if check is not None and check["status"] == "mismatch":
            warning = _obs(suffix, stored["location"], check,
                           ("This calculation uses the read-only workbook snapshot and exact decimal arithmetic.",
                            "The computed value does not establish what an Office application displays."), kind="inference")
            warning["method"] = "office-xlsx-decimal-check"
            return [stored, warning]
        return [stored]
    return [extract(key) for key in sorted(key for key in cells if visible(key))[:_DEFAULT_ITEMS]]


def _word_text(node):
    paragraphs = [node] if node.tag == _q("w:p") else _all(node, "w:p")
    result = []
    hidden = False
    for paragraph in paragraphs:
        parts = []
        for run in _all(paragraph, ".//w:r"):
            marker = _find(run, "w:rPr/w:vanish")
            hidden |= marker is not None and marker.get(_q("w:val"), "1") not in ("false", "0", "off")
            for child in run:
                if child.tag == _q("w:t"):
                    parts.append(child.text or "")
                elif child.tag in (_q("w:tab"), _q("w:br"), _q("w:cr")):
                    parts.append("\t" if child.tag == _q("w:tab") else "\n")
        result.append("".join(parts))
    return "\n".join(result), hidden


def _odf_text(node):
    tags = {_q("text:p"), _q("text:h")}
    paragraphs = [node] if node.tag in tags else [part for part in node.iter() if part.tag in tags]

    def inline(part):
        if part.tag == _q("text:s"):
            yield " " * _integer(part.get(_q("text:c"), "1"), 1024)
        elif part.tag in (_q("text:line-break"), _q("text:tab")):
            yield "\n" if part.tag == _q("text:line-break") else "\t"
        else:
            if part.text:
                yield part.text
            for child in part:
                yield from inline(child)
                if child.tail:
                    yield child.tail

    fragments, length = [], 0
    for index, paragraph in enumerate(paragraphs):
        if index:
            fragments.append("\n")
            length += 1
        for fragment in inline(paragraph):
            length += len(fragment)
            _require(length <= _MAX_TEXT, "limit", "OpenDocument text exceeds the extraction limit.")
            fragments.append(fragment)
        _require(length <= _MAX_TEXT, "limit", "OpenDocument text exceeds the extraction limit.")
    return "".join(fragments), False


def _word(suffix, mode, selector, paragraphs, tables, *, text, rows):
    _keys(selector, ("paragraph", "table", "row", "column"))
    _require(not ("paragraph" in selector and "table" in selector)
             and (("row" in selector) == ("column" in selector))
             and ("row" not in selector or "table" in selector), "invalid_request", "Select a paragraph or table position.")

    def value(node, location):
        extracted, hidden = text(node)
        limitations = ("Text includes runs explicitly marked hidden in the source.",) if hidden else ()
        return _obs(suffix, location, extracted, limitations)

    if "paragraph" in selector:
        number = selector["paragraph"]
        return [value(_select(paragraphs, number), {"paragraph": number})]
    if "table" in selector:
        number = selector["table"]
        cells = rows(_select(tables, number))
        if "row" in selector:
            row, column = selector["row"], selector["column"]
            return [value(_select(_select(cells, row), column), {"table": number, "row": row, "column": column})]
        return [_obs(suffix, {"table": number}, {"rows": len(cells), "columns_per_row": [len(row) for row in cells]})]
    if mode in ("discover", "inspect"):
        return [_obs(suffix, {}, {"paragraphs": len(paragraphs), "tables": len(tables)})]
    return [value(node, {"paragraph": index}) for index, node in enumerate(paragraphs[:_DEFAULT_ITEMS], 1)]


def _docx(package, mode, selector):
    root = package.xml("word/document.xml")
    body = _find(root, "w:body")
    _require(body is not None, "invalid_source", "Word body is missing.")
    return _word(".docx", mode, selector, _all(body, "w:p"), _all(body, "w:tbl"), text=_word_text,
                 rows=lambda table: [_all(row, "w:tc") for row in _all(table, "w:tr")])


def _clip(bounds, canvas):
    if bounds is None or canvas is None:
        return "unknown"
    x, y, width, height = (bounds[key] for key in ("x", "y", "width", "height"))
    if x + width <= 0 or y + height <= 0 or x >= canvas[0] or y >= canvas[1]:
        return "outside"
    if x < 0 or y < 0 or x + width > canvas[0] or y + height > canvas[1]:
        return "partly_outside"
    return "inside"


def _slide_shape(suffix, number, index, shape, canvas, describe, mode, hidden):
    details = describe(shape)
    status = _clip(details["bounds"], canvas)
    details.update(geometry_status=status, slide_visibility="hidden" if hidden else "visible")
    limitations = ["Stored geometry does not establish visual text fit or overlap."]
    if status in ("outside", "partly_outside"):
        limitations.append("The shape extends outside the slide canvas.")
    if hidden or details["hidden"]:
        limitations.append("The slide or shape is marked hidden in the source.")
    value = details if mode == "inspect" else details["text"]
    return _obs(suffix, {"slide": number, "shape": index}, value, limitations)


def _slides(suffix, mode, selector, count, read_slide):
    _keys(selector, ("slide", "shape"))
    _require("shape" not in selector or "slide" in selector, "invalid_request", "A shape requires a slide.")
    if "slide" not in selector and mode in ("discover", "inspect"):
        return [_obs(suffix, {}, {"slides": count})]
    _require(count > 0, "not_found", "Presentation has no slides.")
    number = _index(selector.get("slide", 1))
    _require(number <= count, "not_found", "Slide was not found.")
    shapes, canvas, hidden, describe = read_slide(number)
    if "shape" in selector:
        index = selector["shape"]
        return [_slide_shape(suffix, number, index, _select(shapes, index), canvas, describe, mode, hidden)]
    if mode in ("discover", "inspect"):
        return [_obs(suffix, {"slide": number}, {"shapes": len(shapes), "canvas": list(canvas) if canvas else None,
                                                  "visibility": "hidden" if hidden else "visible"})]
    return [_slide_shape(suffix, number, index, shape, canvas, describe, mode, hidden)
            for index, shape in enumerate(shapes[:_DEFAULT_ITEMS], 1)]


def _pptx_shape(shape):
    properties = _find(shape, "./*/p:cNvPr")
    transform = _find(shape, "p:spPr/a:xfrm")
    if transform is None:
        transform = _find(shape, "p:xfrm")
    bounds = None
    if transform is not None and transform.get("rot", "0") == "0":
        offset, extent = _find(transform, "a:off"), _find(transform, "a:ext")
        if offset is not None and extent is not None:
            bounds = dict(x=int(offset.get("x")), y=int(offset.get("y")), width=int(extent.get("cx")),
                          height=int(extent.get("cy")), unit="emu")
    paragraphs = ["".join(node.text or "" for node in _all(paragraph, ".//a:t"))
                  for paragraph in _all(shape, ".//a:p")]
    return {"name": properties.get("name") if properties is not None else None,
            "type": _name(shape), "text": "\n".join(paragraphs), "bounds": bounds,
            "hidden": properties is not None and _flag(properties.get("hidden"))}


def _pptx(package, mode, selector):
    part = "ppt/presentation.xml"
    root = package.xml(part)
    _require(root.tag == _q("p:presentation"), "invalid_source", "Presentation part has an invalid root.")
    slides = _all(root, "p:sldIdLst/p:sldId")
    dimensions = _find(root, "p:sldSz")
    canvas = (int(dimensions.get("cx")), int(dimensions.get("cy"))) if dimensions is not None else None

    def read_slide(number):
        source = package.xml(_part(package.relationships(part), slides[number - 1].get(_q("r:id"))))
        tree = _find(source, "p:cSld/p:spTree")
        _require(tree is not None, "invalid_source", "Slide drawing tree is missing.")
        shapes = [item for item in tree if _name(item) in ("sp", "pic", "cxnSp", "graphicFrame", "grpSp")]
        return shapes, canvas, source.get("show") in ("0", "false"), _pptx_shape

    return _slides(".pptx", mode, selector, len(slides), read_slide)


def _odf_body(root, kind):
    body = _find(root, f"office:body/office:{kind}")
    _require(body is not None, "invalid_source", "OpenDocument content does not match the requested format.")
    return body


def _odt(package, mode, selector):
    body = _odf_body(package.xml("content.xml"), "text")
    paragraphs = [item for item in body if item.tag in (_q("text:p"), _q("text:h"))]
    return _word(".odt", mode, selector, paragraphs, _all(body, "table:table"), text=_odf_text,
                 rows=lambda table: [_all(row, "table:table-cell") for row in _all(table, "table:table-row")])


def _segments(nodes, repeated, maximum):
    start = 1
    for node in nodes:
        count = _integer(node.get(_q(repeated), "1"), maximum)
        _require(count > 0 and start + count - 1 <= maximum, "limit", "Spreadsheet repeat exceeds the coordinate range.")
        yield start, start + count - 1, node
        start += count


def _segment_item(segments, index):
    return next((node for start, end, node in segments if start <= index <= end), None)


def _ods_cells(row):
    return _segments((item for item in row if item.tag in (_q("table:table-cell"), _q("table:covered-table-cell"))),
                     "table:number-columns-repeated", _MAX_COLUMNS)


def _ods_dimension(parent, item):
    target = _q(f"table:table-{item}")
    groups = {_q(f"table:table-{group}") for group in (f"{item}s", f"header-{item}s", f"{item}-group")}
    for child in parent:
        if child.tag == target:
            yield child
        elif child.tag in groups:
            yield from _ods_dimension(child, item)


def _ods_value(cell):
    kind = cell.get(_q("office:value-type"), "blank")
    text, _ = _odf_text(cell)
    if kind in ("float", "percentage", "currency"):
        raw = cell.get(_q("office:value"))
        return (_number(raw) if raw is not None else None), kind, text
    if kind == "boolean":
        raw = cell.get(_q("office:boolean-value"))
        _require(raw in ("true", "false"), "invalid_source", "Invalid OpenDocument Boolean.")
        return raw == "true", kind, text
    if kind in ("date", "time", "string", "error"):
        return cell.get(_q(f"office:{kind}-value"), text), kind, text
    return None, kind, text


def _ods(package, mode, selector):
    suffix = ".ods"
    sheet, position, view = _spreadsheet_selector(selector)
    content = package.xml("content.xml")
    book = _odf_body(content, "spreadsheet")
    tables = _all(book, "table:table")

    styles = {}
    for root in (package.xml("styles.xml", optional=True), content):
        if root is not None:
            for style in _all(root, ".//style:style"):
                properties = _find(style, "style:table-properties")
                if style.get(_q("style:family")) == "table" and properties is not None:
                    styles[style.get(_q("style:name"))] = properties.get(_q("table:display"), "true")

    def sheet_visibility(table):
        declared = table.get(_q("table:display"), styles.get(table.get(_q("table:style-name")), "true"))
        return "hidden" if declared in ("0", "false") else "visible"

    entries = [{"name": table.get(_q("table:name")), "visibility":
                sheet_visibility(table)} for table in tables]
    _require(all(type(entry["name"]) is str and entry["name"] for entry in entries)
             and len({entry["name"] for entry in entries}) == len(entries), "invalid_source", "Invalid worksheet list.")
    if sheet is None and position is None and mode in ("discover", "inspect"):
        return [_obs(suffix, {}, {"sheets": entries})]
    chosen = _worksheet(entries, sheet)
    table = tables[entries.index(chosen)]
    rows = list(_segments(_ods_dimension(table, "row"), "table:number-rows-repeated", _MAX_ROWS))
    columns = list(_segments(_ods_dimension(table, "column"), "table:number-columns-repeated", _MAX_COLUMNS))

    def visible(node):
        return node is None or node.get(_q("table:visibility"), "visible") == "visible"

    if position is None and mode in ("discover", "inspect"):
        return [_obs(suffix, {"sheet": chosen["name"]}, {**chosen,
                     "row_ranges": len(rows), "hidden_rows": [[first, last] for first, last, node in rows if not visible(node)],
                     "hidden_columns": [f"{_column(first)}:{_column(last)}" for first, last, node in columns if not visible(node)]})]

    def extract(row_number, column_number, cell, row):
        location = {"sheet": chosen["name"], "cell": f"{_column(column_number)}{row_number}"}
        if cell is None:
            return _obs(suffix, location, None, ("The cell has no stored value.",), kind="uncertainty")
        value, value_type, display = _ods_value(cell)
        formula = cell.get(_q("table:formula"))
        column = _segment_item(columns, column_number)
        visibility = chosen["visibility"] == "visible" and visible(row) and visible(column)
        details = {"value": value, "value_type": value_type, "formula": formula,
                   "cache_status": "literal" if formula is None else "missing" if value is None else "saved_unverified",
                   "display": display or None, "display_status": "stored_text" if display else "unavailable",
                   "visibility": "visible" if visibility else "hidden"}
        return _cell_observation(suffix, location, details, mode, view)

    if position is not None:
        row_number, column_number = position
        row = _segment_item(rows, row_number)
        cell = _segment_item(_ods_cells(row), column_number) if row is not None else None
        return [extract(row_number, column_number, cell, row)]
    if chosen["visibility"] != "visible":
        return []

    spans = [(start, end) for start, end, node in columns if visible(node)]
    # Undeclared columns following the last declaration are visible by default.
    last = columns[-1][1] if columns else 0
    if last < _MAX_COLUMNS:
        spans.append((last + 1, _MAX_COLUMNS))

    def visible_cells(row):
        for start, end, cell in _ods_cells(row):
            if _q("office:value-type") not in cell.attrib:
                continue
            index = bisect_left(spans, start, key=lambda span: span[1])
            while index < len(spans) and spans[index][0] <= end:
                left, right = spans[index]
                for number in range(max(start, left), min(end, right) + 1):
                    yield number, cell
                index += 1

    results = []
    for first, last, row in rows:
        if not visible(row):
            continue
        cells = list(islice(visible_cells(row), _DEFAULT_ITEMS - len(results)))
        if not cells:
            continue
        for number in range(first, last + 1):
            for column, cell in cells:
                results.append(extract(number, column, cell, row))
                if len(results) == _DEFAULT_ITEMS:
                    return results
    return results


def _length(raw):
    match = re.fullmatch(r"(-?[0-9]+(?:\.[0-9]+)?)(mm|cm|in|pt|px)", raw or "")
    if not match:
        return None
    value, unit = match.groups()
    scaled = float(value) * {"mm": 1, "cm": 10, "in": 25.4, "pt": 25.4 / 72, "px": 25.4 / 96}[unit]
    return scaled if isfinite(scaled) else None


def _odp_shape(shape):
    geometry = [_length(shape.get(_q(f"svg:{key}"))) for key in ("x", "y", "width", "height")]
    bounds = dict(zip(("x", "y", "width", "height"), geometry, strict=True), unit="mm") if None not in geometry else None
    if shape.get(_q("draw:transform")):
        bounds = None
    return {"name": shape.get(_q("draw:name")), "type": _name(shape), "text": _odf_text(shape)[0], "bounds": bounds,
            "hidden": shape.get(_q("presentation:visibility")) == "hidden"}


def _odp(package, mode, selector):
    body = _odf_body(package.xml("content.xml"), "presentation")
    pages = _all(body, "draw:page")
    style = package.xml("styles.xml", optional=True)
    dimensions, layouts = {}, {}
    if style is not None:
        for master in _all(style, ".//style:master-page"):
            layouts[master.get(_q("style:name"))] = master.get(_q("style:page-layout-name"))
        for layout in _all(style, ".//style:page-layout"):
            properties = _find(layout, "style:page-layout-properties")
            if properties is not None:
                width, height = (_length(properties.get(_q(f"fo:page-{key}"))) for key in ("width", "height"))
                if width and height:
                    dimensions[layout.get(_q("style:name"))] = (width, height)

    def read_slide(number):
        page = pages[number - 1]
        shapes = [item for item in page if item.tag.startswith("{" + _NS["draw"] + "}")]
        canvas = dimensions.get(layouts.get(page.get(_q("draw:master-page-name"))))
        return shapes, canvas, page.get(_q("presentation:visibility")) == "hidden", _odp_shape

    return _slides(".odp", mode, selector, len(pages), read_slide)


_READERS = dict(zip(SUFFIXES, (_xlsx, _docx, _pptx, _ods, _odt, _odp), strict=True))


def read(content: bytes, suffix: str, *, mode: str, selector: dict, options: dict, settings: dict) -> list[dict]:
    """Inspect stored Office structure and values in an already-authorized byte snapshot."""
    _require(type(suffix) is str and suffix in _READERS, "unsupported", "Office format is not supported by the native reader.")
    _require(mode in ("discover", "inspect", "extract") and type(selector) is dict and options == {},
             "invalid_request", "Invalid Office operation.")
    _require(type(content) is bytes, "invalid_request", "Office content must be a byte snapshot.")
    _require(len(content) <= _MAX_PACKAGE, "limit", "Office package exceeds inspection limits.")
    try:
        with ZipFile(BytesIO(content)) as archive:
            return _READERS[suffix](_Package(archive), mode, selector)
    except SensesError:
        raise
    except (ET.ParseError, BadZipFile, KeyError, ValueError, TypeError, OSError, RuntimeError, OverflowError, RecursionError,
            NotImplementedError) as error:
        raise SensesError("invalid_source", "Office container or part is invalid.") from error
