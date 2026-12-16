"""Read UTF-8 text, Markdown, delimited tables and JSON from explicit bytes."""

import csv
from decimal import Decimal, InvalidOperation
from io import StringIO
import json
import re

from .errors import SensesError


SUFFIXES = (".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".py", ".sql", ".js", ".ts",
            ".jsx", ".tsx", ".css", ".sh", ".toml", ".ini", ".cfg", ".rst")
METHOD_VERSION = "1"
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+)$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_MAX_ITEMS = 1000


def _require(condition, message="Invalid selector", code="invalid_request"):
    if not condition:
        raise SensesError(code, message)


def _observation(method, location, value, limitations=(), *, kind="extraction"):
    return dict(kind=kind, location=location, value=value, method=method,
                method_version=METHOD_VERSION, limitations=list(limitations))


def _range(selector, label, count, mode):
    start, stop = "start_" + label, "end_" + label
    if label in selector:
        _require(start not in selector and stop not in selector)
        first = last = selector[label]
    elif start in selector or stop in selector:
        _require(start in selector and stop in selector)
        first, last = selector[start], selector[stop]
    elif not count:
        return range(0), False
    else:
        first, last = 1, min(count, 20 if mode == "inspect" else _MAX_ITEMS)
        return range(first, last + 1), last < count
    _require(type(first) is int and type(last) is int and 1 <= first <= last)
    if mode != "compare":
        _require(last <= count, "Requested position was not found", "not_found")
    _require(last - first < _MAX_ITEMS, "Select a smaller range", "limit")
    return range(first, min(last, count) + 1), False


def _headings(lines):
    headings = []
    fence = ""
    for number, line in enumerate(lines, 1):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        elif match := _HEADING.match(line):
            title = re.sub(r"[ \t]+#+[ \t]*$", "", match[2]).strip()
            headings.append({"text": title, "line": number, "level": len(match[1])})
    return headings


def _text(text, mode, selector, markdown):
    method = "markdown" if markdown else "text"
    lines = text.splitlines()
    _require(selector.keys() <= {"line", "start_line", "end_line"} | ({"heading"} if markdown else set()))
    headings = _headings(lines) if markdown and (mode == "discover" or "heading" in selector) else []
    if mode == "discover":
        _require(not selector, "Text discovery does not take a selector")
        extra = ("Only the first 100 headings are listed",) if len(headings) > 100 else ()
        return [_observation(method, {"section": "map"},
                             {"lines": len(lines), "headings": headings[:100]}, extra)]
    if not lines and not selector:
        return [_observation(method, {"section": "source"}, {"line_count": 0}, kind="measurement")]
    if "heading" in selector:
        _require(selector.keys() == {"heading"} and type(selector["heading"]) is str and selector["heading"].strip())
        matches = [index for index, heading in enumerate(headings) if heading["text"] == selector["heading"]]
        _require(bool(matches), "Heading was not found", "not_found")
        _require(len(matches) == 1, "Heading is ambiguous; select line numbers")
        index, = matches
        selected = headings[index]
        last = next((row["line"] - 1 for row in headings[index + 1:] if row["level"] <= selected["level"]), len(lines))
        selector = {"start_line": selected["line"], "end_line": last}
    numbers, limited = _range(selector, "line", len(lines), mode)
    limits = ("Default range; use an explicit selector to read further",) if limited else ()
    return [_observation(method, {"line": number}, lines[number - 1], limits if index == 0 else ())
            for index, number in enumerate(numbers)]


def _table(text, suffix, mode, selector):
    method = "tsv" if suffix == ".tsv" else "csv"
    _require(selector.keys() <= {"row", "start_row", "end_row", "column"})
    try:
        rows = list(csv.reader(StringIO(text, newline=""), delimiter="\t" if method == "tsv" else ",", strict=True))
    except csv.Error as error:
        raise SensesError("invalid_source", "Invalid delimited table") from error
    headers = rows[0] if rows else []
    width = max(map(len, rows), default=0)
    if mode == "discover":
        _require(not selector, "Table discovery does not take a selector")
        extra = ("Only the first 100 column labels are listed",) if len(headers) > 100 else ()
        return [_observation(method, {"section": "map"}, {"rows": len(rows), "columns": width, "headers": headers[:100]}, extra)]
    numbers, limited = _range(selector, "row", len(rows), mode)
    column = selector.get("column")
    if "column" in selector:
        if type(column) is str:
            matches = [index for index, name in enumerate(headers, 1) if name == column]
            _require(bool(matches), "Column heading was not found", "not_found")
            _require(len(matches) == 1, "Column heading is ambiguous; select a column number")
            column, = matches
        _require(type(column) is int and column >= 1)
        _require(column <= width, "Column was not found", "not_found")
    limits = ("Default range; use an explicit selector to read further",) if limited else ()
    output = []
    for index, number in enumerate(numbers):
        row = rows[number - 1]
        location, value = {"row": number}, row
        if column is not None:
            if mode == "compare" and column > len(row):
                continue
            _require(column <= len(row), "Cell was not found in the selected row", "not_found")
            location["column"], value = column, row[column - 1]
        output.append(_observation(method, location, value, limits if index == 0 else ()))
    return output


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _constant(_value):
    raise ValueError("Invalid JSON constant")


class _InexactFloat(float):
    """Mark a number whose decimal value would change in the JSON response."""


def _json_float(token):
    number = float(token)
    return number if Decimal(token) == Decimal(repr(number)) else _InexactFloat(number)


def _check_precision(value):
    if isinstance(value, _InexactFloat):
        raise SensesError("unsupported", "JSON number cannot be represented without precision loss")
    if isinstance(value, (dict, list)):
        for part in value.values() if isinstance(value, dict) else value:
            _check_precision(part)


def _pointer(value, pointer):
    _require(type(pointer) is str and (not pointer or pointer.startswith("/")), "Invalid JSON Pointer")
    for part in pointer.split("/")[1:]:
        _require(re.search(r"~(?![01])", part) is None, "Invalid JSON Pointer escape")
        key = part.replace("~1", "/").replace("~0", "~")
        if type(value) is dict and key in value:
            value = value[key]
        elif type(value) is list and re.fullmatch(r"0|[1-9][0-9]*", key):
            _require(len(key) <= len(str(len(value))) and int(key) < len(value), "JSON position was not found", "not_found")
            value = value[int(key)]
        else:
            raise SensesError("not_found", "JSON position was not found")
    return value


def _json_document(text, mode, selector):
    _require(selector.keys() <= {"pointer"})
    try:
        value = json.loads(text, object_pairs_hook=_unique, parse_constant=_constant, parse_float=_json_float)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, InvalidOperation, RecursionError) as error:
        raise SensesError("invalid_source", "Invalid JSON document") from error
    pointer = selector.get("pointer", "")
    value = _pointer(value, pointer)
    limitation = ()
    if mode in ("discover", "inspect") and type(value) in (dict, list):
        size = len(value)
        if type(value) is dict:
            members = list(value)[:100]
            value = {"type": "object", "size": size, "keys": members}
            limitation = ("Only the first 100 keys are listed",) if size > 100 else ()
        else:
            value = {"type": "array", "size": size}
    _check_precision(value)
    return [_observation("json", {"pointer": pointer}, value, limitation)]


def read(content: bytes, suffix: str, *, mode: str, selector: dict, options: dict, settings: dict) -> list[dict]:
    """Read structured positions and preserve extracted text without interpretation."""
    _require(not options, "This provider does not take options")
    _require(mode in ("discover", "inspect", "extract", "compare"), "Invalid text reading mode")
    try:
        text = content.decode("utf-8-sig", errors="strict")
        if "\0" in text:
            raise ValueError("NUL in text")
    except ValueError as error:
        raise SensesError("invalid_source", "Expected a UTF-8 text source") from error
    if suffix in (".csv", ".tsv"):
        return _table(text, suffix, mode, selector)
    if suffix == ".json":
        return _json_document(text, mode, selector)
    _require(suffix in SUFFIXES, "Unsupported text source", "unsupported")
    return _text(text, mode, selector, suffix in (".md", ".markdown"))
