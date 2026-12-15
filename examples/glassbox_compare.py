"""Normalize the units and labels used by the synthetic Glassbox report."""

from decimal import Decimal, InvalidOperation
import re


_GROUPS = {
    "Price in USD": ("USD", ("Workbook price", "PDF offer", "Web price")),
    "Quantity": ("units", ("Workbook quantity", "Meeting quantity")),
    "Capacity in mL": ("mL", ("Video capacity", "Pack label")),
    "Delivery": ("days", ("PDF offer", "Campaign delivery")),
}
_LABELS = {
    "USD": r"\b(?:price|fiyat)\b",
    "units": r"\b(?:quantity|sipariş|miktar[ıi]?)\b",
    "mL": r"\b(?:capacity|kapasite)\b",
    "days": r"\b(?:delivery|teslim)\b",
}
_NUMBER = r"(?<![\w.,])[-+]?\d+(?:[.,]\d+)*(?![.,]\d)"
_ONES = dict(zip("sıfır bir iki üç dört beş altı yedi sekiz dokuz".split(), range(10), strict=True))
_TENS = dict(zip("on yirmi otuz kırk elli altmış yetmiş seksen doksan".split(), range(10, 100, 10), strict=True))
_DIGIT_WORD = "|".join((*_ONES, *_TENS, "yüz"))
_UNITS = {
    "USD": r"\bUSD\b|\$",
    "units": r"\b(?:units?|adet(?:tir)?)\b",
    "mL": r"\b(?:ml|milliliters?|mililitre)\b",
    "days": r"\b(?:days?|gün)\b",
}
_VALUES = {
    "USD": re.compile(rf"(?:\bUSD|\$)\s*(?P<prefix>{_NUMBER})|(?P<suffix>{_NUMBER})\s*\bUSD\b", re.I),
    "units": re.compile(rf"(?P<quantity>{_NUMBER}|\b(?:{_DIGIT_WORD})(?:\s+(?:{_DIGIT_WORD})){{0,3}})"
                        rf"\s*{_UNITS['units']}", re.I),
    "mL": re.compile(rf"(?P<capacity>{_NUMBER})\s*(?:ml|milliliters?|mililitre)\b", re.I),
    "days": re.compile(rf"(?P<delivery>{_NUMBER})\s*{_UNITS['days']}", re.I),
}


def _turkish_integer(text):
    words = text.casefold().split()
    hundreds = 0
    if words[:1] == ["yüz"]:
        hundreds, words = 100, words[1:]
    elif len(words) >= 2 and words[1] == "yüz" and words[0] in _ONES and _ONES[words[0]]:
        hundreds, words = _ONES[words[0]] * 100, words[2:]
    if not words and hundreds:
        return hundreds
    if len(words) == 1:
        tens_or_ones = _ONES.get(words[0], _TENS.get(words[0]))
        return hundreds + tens_or_ones if tens_or_ones is not None else None
    if len(words) == 2 and words[0] in _TENS and words[1] in _ONES and _ONES[words[1]]:
        return hundreds + _TENS[words[0]] + _ONES[words[1]]
    return None


def _normalize(value, unit):
    if type(value) in (int, float):
        number_text = str(value)
    elif isinstance(value, str):
        number_text = value.strip().replace(",", ".")
        if unit == "units" and number_text and number_text[0].isalpha():
            number_text = _turkish_integer(number_text)
            if number_text is None:
                return None
    else:
        return None
    try:
        number = Decimal(number_text)
    except InvalidOperation:
        return None
    if not number.is_finite() or (unit == "units" and number != number.to_integral_value()):
        return None
    return format(number.normalize() if number else Decimal(0), "f")


def _segments(rows):
    """Return text and native spans, joining OCR words belonging to the same line."""
    lines = {}
    for row in rows:
        text = row["value"]
        if not isinstance(text, str):
            continue
        position = row["location"]
        if "line" in position and "word" in position:
            key = (row["method"], position.get("page"), position.get("frame_ms"),
                   position.get("stream"), position["line"])
            lines.setdefault(key, []).append(row)
        else:
            yield text, [(0, len(text), row)]
    for raw in lines.values():
        text, spans = "", []
        for row in sorted(raw, key=lambda item: item["location"]["word"]):
            start = len(text)
            text += row["value"] + " "
            spans.append((start, len(text), row))
        yield text, spans


def _rows(response, *, tentative=False):
    kinds = ("extraction", "measurement", "uncertainty") if tentative else ("extraction", "measurement")
    return [row for row in response.get("observations", []) if row["kind"] in kinds]


def _values(entry, unit):
    result = _rows(entry["extract"], tentative=True)
    if "header" in entry:
        headers = _rows(entry["header"])
        if len(headers) == 1 and isinstance(headers[0]["value"], str):
            text = headers[0]["value"]
            if re.search(_LABELS[unit], text, re.I) and re.search(_UNITS[unit], text, re.I):
                for row in result:
                    if type(row["value"]) in (int, float):
                        yield _normalize(row["value"], unit), row, row["kind"] == "uncertainty"
        return
    for text, spans in _segments(result):
        labels = list(re.finditer(_LABELS[unit], text, re.I))
        for match in _VALUES[unit].finditer(text):
            label = next((word for word in reversed(labels) if word.end() <= match.start()), None)
            if label is None:
                continue
            connector = text[label.end():match.start()]
            connector = re.sub(r"\b(?:is|was|are|takes?|of|in|olarak)\b", "", connector, flags=re.I)
            if connector.strip(" :=–—-\t"):
                continue
            start, end = match.span(match.lastgroup)
            row = next(row for left, right, row in spans if left < end and start < right)
            uncertain = any(segment["kind"] == "uncertainty" and
                            ((left < label.end() and label.start() < right)
                             or (left < match.end() and match.start() < right))
                            for left, right, segment in spans)
            yield _normalize(match[match.lastgroup], unit), row, uncertain


def compare(cases):
    """Report agreement only after every expected source yields one normalized reading."""
    groups = []
    for metric, (unit, labels) in _GROUPS.items():
        sources = []
        for label in labels:
            matches = {}
            tentative = {}
            for value, row, uncertain in _values(cases[label], unit):
                if value is not None:
                    destination = tentative if uncertain else matches
                    destination.setdefault(value, row["id"])
            status = ("found" if len(matches) == 1 else "ambiguous" if matches
                      else "uncertain" if tentative else "missing")
            sources.append({"case": label, "status": status,
                            "readings": [{"value": value, "observation": key} for value, key in matches.items()],
                            "tentative": [{"value": value, "observation": key} for value, key in tentative.items()]})
        values = {reading["value"] for source in sources for reading in source["readings"]}
        status = ("insufficient" if any(source["status"] != "found" for source in sources)
                  else "agreement" if len(values) == 1 else "conflict")
        possible = status == "insufficient" and bool(values) and any(
            reading["value"] not in values for source in sources for reading in source["tentative"]
        )
        groups.append({"metric": metric, "unit": unit, "status": status, "sources": sources,
                       "review": "possible_conflict" if possible else None})
    return groups
