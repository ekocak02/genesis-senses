"""Compare explicit source observations and return repeatable change events."""

from hashlib import sha256
import json
import re

from .errors import SensesError


_DIGEST = re.compile(r"[0-9a-f]{64}")
_LOCATION_ID = ("kind", "location", "method", "method_version")
_EVIDENCE = ("value", "unit", "limitations", "uncertainty", "valid_at")


def _encoded(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _positions(observations):
    counts, positions = {}, {}
    for row in observations:
        key = _encoded([row[field] for field in _LOCATION_ID])
        position = counts.get(key, 0)
        counts[key] = position + 1
        positions[key, position] = row
    return positions


def _event(source, previous_revision, old, new, dependencies):
    row = new if new is not None else old
    location = row["location"] if row is not None else {"section": "source"}
    status = ("revision_changed" if row is None else "modified" if old is not None and new is not None
              else "added" if new is not None else "removed")
    identity = [source, previous_revision, status, location, old["id"] if old else None, new["id"] if new else None]
    event_id = sha256(_encoded(identity)).hexdigest()
    return {"kind": "change", "location": location, "method": "comparison", "method_version": "1", "limitations": [],
            "value": {"status": status, "before": old["value"] if old is not None else None,
                      "after": new["value"] if new is not None else None,
                      "previous_revision": previous_revision, "current_revision": source["revision"],
                      "dependencies": dependencies, "event_id": event_id}}


def compare(previous, current, *, dependencies=None, seen=None) -> list[dict]:
    """Compare trusted comparable envelopes. Dependency and history inputs are explicit."""
    dependencies = {} if dependencies is None else dependencies
    seen = [] if seen is None else seen
    known = {row["id"] for row in previous["observations"]}
    if (type(dependencies) is not dict or not dependencies.keys() <= known
            or any(type(values) is not list or any(type(value) is not str or not value.strip() for value in values)
                   for values in dependencies.values())
            or type(seen) is not list or any(type(item) is not str or not _DIGEST.fullmatch(item) for item in seen)):
        raise SensesError("invalid_request", "Invalid change dependencies or event identifiers")
    hidden = set(seen)
    before, after = _positions(previous["observations"]), _positions(current["observations"])
    source, previous_revision = current["source"], previous["source"]["revision"]
    events = []
    for key in dict.fromkeys((*before, *after)):
        old, new = before.get(key), after.get(key)
        if old is not None and new is not None and _encoded([old.get(k) for k in _EVIDENCE]) == _encoded(
                [new.get(k) for k in _EVIDENCE]):
            continue
        affected = sorted(set(dependencies.get(old["id"], ()))) if old else []
        events.append(_event(source, previous_revision, old, new, affected))
    if not events and previous_revision != source["revision"]:
        events.append(_event(source, previous_revision, None, None, []))
    return [event for event in events if event["value"]["event_id"] not in hidden]
