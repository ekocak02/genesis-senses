"""Opt-in host projection of a trusted Senses evidence envelope."""

from copy import deepcopy
import json
import re
from secrets import token_urlsafe

from genesis_senses.errors import ERROR_CODES


_DIGEST = re.compile(r"[0-9a-f]{64}")
_RESPONSE = {"schema", "ok", "source", "observations", "truncated"}
_FIELDS = {"id", "source", "observed_at", "kind", "location", "value", "method",
           "method_version", "limitations", "unit", "uncertainty"}
_KINDS = {"extraction", "measurement", "detection", "interpretation", "inference", "change", "uncertainty"}
_COLUMNS = ["ref", "kind", "location", "value", "unit", "uncertainty", "valid_at", "method", "limitations"]


def _require(condition, message="Invalid Senses evidence envelope"):
    if not condition:
        raise ValueError(message)


def _digest(value):
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _validate(envelope):
    _require(type(envelope) is dict and envelope.get("schema") == "senses.v1")
    if envelope.get("ok") is False:
        error = envelope.get("error")
        _require(envelope.keys() == {"schema", "ok", "error"} and type(error) is dict
                 and error.keys() == {"code", "message"} and type(error["code"]) is str
                 and error["code"] in ERROR_CODES and type(error["message"]) is str)
        return

    _require(envelope.get("ok") is True and _RESPONSE <= envelope.keys() <= _RESPONSE | {"generation"})
    source, observations = envelope["source"], envelope["observations"]
    _require(type(source) is dict and source.keys() == {"id", "revision"}
             and type(source["id"]) is str and bool(source["id"].strip()) and _digest(source["revision"])
             and ("generation" not in envelope or _digest(envelope["generation"]))
             and type(envelope["truncated"]) is bool and type(observations) is list
             and (not envelope["truncated"] or bool(observations)))
    for row in observations:
        _require(type(row) is dict and _FIELDS <= row.keys() <= _FIELDS | {"valid_at"}
                 and row["source"] == source and _digest(row["id"]) and type(row["observed_at"]) is str
                 and type(row["kind"]) is str and row["kind"] in _KINDS and type(row["location"]) is dict
                 and type(row["method"]) is str and type(row["method_version"]) is str
                 and type(row["limitations"]) is list and all(type(item) is str for item in row["limitations"])
                 and (row["unit"] is None or type(row["unit"]) is str)
                 and ("valid_at" not in row or type(row["valid_at"]) is str))
    _json(envelope)


def _evidence(row):
    return _json({key: value for key, value in row.items() if key != "observed_at"})


class Brief:
    """Keep the full evidence on the host and create references for one agent view."""

    def __init__(self, envelope, *, scope):
        _require(type(scope) is str and bool(scope.strip()), "A trusted scope is required")
        _validate(envelope)
        self._full = deepcopy(envelope)
        self._scope = scope
        self._refs = {}
        self._view = self._project()

    def _project(self):
        envelope = self._full
        if not envelope["ok"]:
            return {"status": "error", "code": envelope["error"]["code"]}
        source = envelope["source"]["id"]
        if not envelope["observations"]:
            return {"status": "empty", "source": source}

        prefix = token_urlsafe(9)
        methods, limits, rows = {}, {}, []
        for index, row in enumerate(envelope["observations"], start=1):
            ref = f"{prefix}.{index}"
            self._refs[ref] = row
            method = methods.setdefault((row["method"], row["method_version"]), len(methods))
            limitations = [limits.setdefault(item, len(limits)) for item in row["limitations"]]
            rows.append([ref, row["kind"], row["location"], row["value"], row["unit"], row["uncertainty"],
                         row.get("valid_at"), method, limitations])
        status = "partial" if envelope["truncated"] else "observations"
        return {"status": status, "source": source, "columns": _COLUMNS, "methods": [list(pair) for pair in methods],
                "limitations": list(limits), "rows": rows}

    def view(self):
        """Return the agent-facing JSON data."""
        return deepcopy(self._view)

    def resolve(self, ref, *, scope, refresh):
        """Return the original observation to the host after an authorized reread."""
        _require(type(scope) is str and scope == self._scope, "Evidence scope changed")
        _require(type(ref) is str and ref in self._refs, "Unknown evidence reference")
        original = self._refs[ref]
        current = refresh()
        _validate(current)
        _require(current["ok"] and current["source"] == self._full["source"]
                 and current.get("generation") == self._full.get("generation"), "Evidence source or revision changed")
        expected = _evidence(original)
        _require(any(row["id"] == original["id"] and _evidence(row) == expected for row in current["observations"]),
                 "Evidence is missing or no longer matches")
        return deepcopy(original)
