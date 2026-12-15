"""Host-side projection and approval binding for the Cortex 0.1.0 contract."""

from datetime import date
from hashlib import sha256
from hmac import compare_digest
import json
import re


_SCHEMA = "senses-cortex-bridge.v1"
_SHA = re.compile(r"[0-9a-f]{64}")
_IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,128}")
_KINDS = ("measurement", "extraction", "interpretation")
_TARGET_FIELDS = {"document", "record_id", "scope", "authority", "date"}
_AUTHORITY_FIELDS = {"policy", "source_binding", "generation"}
_PROJECTION = "senses-evidence"
_EVIDENCE_FIELDS = {"id", "source", "observed_at", "location", "value", "kind", "method",
                    "method_version", "limitations", "uncertainty"}


def _require(condition, error):
    if not condition:
        raise ValueError(error)


def _json(value):
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
        text.encode("utf-8")
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError("Expected UTF-8 JSON data") from error
    return text


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _is_sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _is_identifier(value):
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _source(source):
    identifier = source.get("id") if isinstance(source, dict) else None
    _require(isinstance(identifier, str) and identifier.strip() and len(identifier) <= 128
             and "\0" not in identifier and _is_sha(source.get("revision")),
             "Expected a revision-bound source")
    return source


def _observations(result):
    _require(isinstance(result, dict) and result.get("schema") == "senses.v1" and result.get("ok") is True
             and isinstance(result.get("observations"), list), "No authorized Senses evidence")
    _require("generation" not in result or _is_sha(result["generation"]), "Invalid Senses source generation")
    return _source(result.get("source")), result["observations"]


def _observation(row, source):
    _require(isinstance(row, dict) and _EVIDENCE_FIELDS <= row.keys()
             and _source(row["source"]) == source and row["kind"] in _KINDS
             and isinstance(row["location"], dict) and bool(row["location"])
             and isinstance(row["limitations"], list)
             and all(isinstance(row[key], str) and row[key] for key in
                     ("id", "observed_at", "method", "method_version")),
             "Expected an addressable observation, measurement or interpretation")
    return row


def evidence(result, observation_id):
    """Copy one full observation from an authorized Senses response."""
    source, rows = _observations(result)
    matches = [row for row in rows if isinstance(row, dict) and row.get("id") == observation_id]
    _require(isinstance(observation_id, str) and len(matches) == 1, "Observation is missing or ambiguous")
    return json.loads(_json(_observation(matches[0], source)))


def _projection(observation):
    _require(isinstance(observation, dict), "Expected an observation")
    source = _source(observation.get("source"))
    row = _observation(observation, source)
    value = {"value": row["value"]}
    if row.get("unit") is not None:
        value["unit"] = row["unit"]
    quotation = f"{_json(source['id'])} {row['kind']} at {_json(row['location'])}: {_json(value)}"
    _require(len(quotation.encode("utf-8")) <= 4096 and len(quotation.splitlines()) == 1,
             "Evidence projection must fit one short line")
    return quotation


def quote_request(observation):
    """Build Cortex verify input for the derived line. Keep the full source link separately."""
    quotation = _projection(observation)
    location = {"source": _PROJECTION, "line": 1}
    return {"documents": {_PROJECTION: quotation}, "locations": [location],
            "claims": [location | {"quote": quotation}]}


def _target(target):
    _require(isinstance(target, dict) and _TARGET_FIELDS <= target.keys() <= _TARGET_FIELDS | {"supersedes"}
             and all(_is_identifier(target[key]) for key in ("document", "record_id"))
             and target["scope"] in ("owner", "shared")
             and isinstance(target["date"], str) and date.fromisoformat(target["date"]).isoformat() == target["date"]
             and ("supersedes" not in target or _is_identifier(target["supersedes"])), "Invalid Cortex target")
    authority = target["authority"]
    _require(isinstance(authority, dict) and authority.keys() == _AUTHORITY_FIELDS
             and all(isinstance(authority[key], str) and 0 < len(authority[key]) <= 256
                     for key in ("policy", "source_binding"))
             and type(authority["generation"]) is int and authority["generation"] >= 0,
             "Expected host authorization, a physical source binding and a monotonic generation")
    return target | {"authority": authority.copy()}


def _copied_fields(row):
    return {key: value for key, value in row.items() if key not in {"id", "observed_at"}}


def preview(cortex, result, observation_id, *, target, markdown):
    """Prepare a memory write for independent approval, with native evidence preserved."""
    _require(isinstance(markdown, str), "Expected current Markdown")
    requested = _target(target)
    linked = evidence(result, observation_id)
    method = linked["method"].casefold()
    interpretation = (linked["kind"] == "interpretation" or linked["uncertainty"] is not None
                      or "ocr" in method or "tesseract" in method)
    _require(not (interpretation and "supersedes" in requested), "Uncertain evidence cannot replace a record")
    candidate = {"id": requested["record_id"], "text": _projection(linked)}
    proposal = candidate | {"kind": "hypothesis" if interpretation else "observation"}
    if "supersedes" in requested:
        proposal["supersedes"] = requested["supersedes"]
    fields = {"scope": requested["scope"], "date": requested["date"]}
    add = fields | {"proposal": proposal, "origin": "agent"}
    request = add | {"markdown": markdown}
    routed = None
    if not interpretation and "supersedes" not in requested:
        routed = cortex("route", fields | {"markdown": markdown, "event": "measurement", "candidate": candidate})
        _require(routed.get("add") == request, "Cortex route changed the add request")
    response = cortex("add", request)
    draft, digest = response.get("draft"), response.get("approval")
    _require(_is_sha(digest) and isinstance(draft, dict) and draft.get("target_kind") == proposal["kind"]
             and isinstance(draft.get("record"), dict) and draft["record"].get("kind") == "hypothesis"
             and (routed is None or routed.get("approval") == digest), "Unexpected Cortex preview")
    plan = {"schema": _SCHEMA, "target": requested, "evidence": linked, "draft": draft,
            "markdown_revision": _digest(markdown), "source_generation": result.get("generation"),
            "add": add, "cortex_approval": digest}
    return plan | {"approval": _digest(_json(plan))}


def confirm(cortex, plan, *, approval, current, target, markdown):
    """Return updated Markdown after the host supplies approval and fresh evidence."""
    _require(isinstance(plan, dict) and plan.get("schema") == _SCHEMA and _is_sha(approval)
             and _is_sha(plan.get("approval")), "Explicit host approval required")
    review = {key: value for key, value in plan.items() if key != "approval"}
    _require(compare_digest(approval, plan["approval"]) and compare_digest(approval, _digest(_json(review))),
             "Approval does not match the preview")
    _require(isinstance(markdown, str) and _digest(markdown) == plan["markdown_revision"]
             and _target(target) == plan["target"], "Cortex document or authority changed")
    source, rows = _observations(current)
    original = plan["evidence"]
    _require(source == original["source"] and current.get("generation") == plan["source_generation"],
             "Evidence revision, generation or source changed")
    signature = _json(_copied_fields(original))
    matches = [row for row in rows if isinstance(row, dict) and _json(_copied_fields(row)) == signature]
    _require(len(matches) == 1, "Evidence location or observation changed")
    _observation(matches[0], source)
    updated = cortex("add", plan["add"] | {"markdown": markdown}, confirm=plan["cortex_approval"])
    _require(isinstance(updated.get("markdown"), str), "Unexpected Cortex confirmation result")
    return updated["markdown"]
