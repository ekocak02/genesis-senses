"""Run the synthetic Glassbox approval experiment with an installed Cortex CLI."""

from pathlib import Path
import json
import os
import subprocess

from genesis_senses import bridge


FIRST, TODAY = "2026-12-14", "2026-12-15"
SUPPORTED_CORTEX = ("0.1.0", "0.2.0", "0.3.0")
BASE = (
    "# Glassbox memory\n\n```cortex\n"
    '{"id":"baseline","kind":"fact","scope":"shared","date":"2026-12-13","text":"Glassbox is a fixture."}\n'
    "```\n"
)


class Cortex:
    def __init__(self, executable):
        self.executable = Path(executable).resolve(strict=True)
        name, _, version = self._call("--version").strip().partition(" ")
        if name != "genesis-cortex" or version not in SUPPORTED_CORTEX:
            raise ValueError("Glassbox requires Cortex 0.1.0, 0.2.0 or 0.3.0")
        self.version = version

    def _call(self, *args, data=None):
        raw = None if data is None else json.dumps(data, ensure_ascii=False, allow_nan=False)
        process = subprocess.run([str(self.executable), *args], input=raw, text=True, encoding="utf-8",
                                 capture_output=True, timeout=20,
                                 env={"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"})
        if process.returncode:
            raise ValueError("Installed Cortex rejected the request")
        return process.stdout

    def __call__(self, command, data, *, confirm=None):
        flags = () if confirm is None else ("--confirm", confirm)
        return json.loads(self._call(command, *flags, data=data))


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _rejected(call):
    try:
        call()
    except ValueError:
        return True
    raise ValueError("An invalid approval unexpectedly succeeded")


def _reads(markdown, **extra):
    return {"documents": {"memory": markdown}, "audience": "shared", "today": TODAY, **extra}


def _target(authority, record_id, day, **extra):
    return {"document": "memory", "record_id": record_id, "scope": "shared",
            "date": day, "authority": authority, **extra}


def _one(result):
    _check(result.get("ok") is True and len(result["observations"]) == 1, "Expected one exact price observation")
    return result["observations"][0]["id"]


def _decision(cortex, markdown):
    request = {"markdown": markdown, "scope": "shared", "date": FIRST, "origin": "user",
               "proposal": {"id": "launch-decision", "kind": "decision", "text": "Glassbox pilot only.",
                            "reason": "The initial Glassbox price justifies a pilot.",
                            "revisit": ["price-first"]}}
    plan = cortex("add", request)
    return cortex("add", request, confirm=plan["approval"])["markdown"]


def experiment(cortex, price, copy_price, new_bytes):
    """Run an explicitly approved synthetic lifecycle through concrete source and Cortex adapters."""
    original_bytes = price.path.read_bytes()
    before = price.read()
    target = _target(price.authority(), "price-first", FIRST)
    initial = bridge.preview(cortex, before, _one(before), target=target, markdown=BASE)
    quote_request = bridge.quote_request(initial["evidence"])
    quoted = cortex("verify", quote_request)
    bad_quote = quote_request | {"claims": [dict(quote_request["claims"][0], quote="Not the offered line.")]}
    _check(quoted["status"] == "quote_verified" and cortex("verify", bad_quote)["status"] == "review",
           "Cortex quote contract failed")
    same_bytes = copy_price.read()
    _check(before["source"] == same_bytes["source"], "Copy did not share the same logical id and digest")
    other_target = target | {"authority": copy_price.authority()}
    denied = price.read(authorized=False)
    _check(denied.get("error", {}).get("code") == "denied" and "observations" not in denied,
           "Unauthorized source access should return no evidence")
    checks = {
        "denied_source_rejected": _rejected(lambda: bridge.confirm(
            cortex, initial, approval=initial["approval"], current=denied, target=target, markdown=BASE)),
        "wrong_approval_rejected": _rejected(lambda: bridge.confirm(
            cortex, initial, approval="0" * 64, current=before, target=target, markdown=BASE)),
        "wrong_document_rejected": _rejected(lambda: bridge.confirm(
            cortex, initial, approval=initial["approval"], current=before,
            target=target | {"document": "wrong"}, markdown=BASE)),
        "changed_markdown_rejected": _rejected(lambda: bridge.confirm(
            cortex, initial, approval=initial["approval"], current=before, target=target, markdown=BASE + "\n")),
        "different_binding_rejected": _rejected(lambda: bridge.confirm(
            cortex, initial, approval=initial["approval"], current=same_bytes, target=other_target, markdown=BASE)),
        "scope_or_authority_rejected": _rejected(lambda: bridge.confirm(
            cortex, initial, approval=initial["approval"], current=before,
            target=target | {"scope": "owner"}, markdown=BASE)),
    }
    first_note = bridge.confirm(cortex, initial, approval=initial["approval"],
                                current=price.read(), target=target, markdown=BASE)
    with_decision = _decision(cortex, first_note)
    watched = cortex("observe", _reads(with_decision))
    price.write(new_bytes)
    after = price.read()
    checks["old_projection_still_quotes"] = cortex("verify", quote_request)["status"] == "quote_verified"
    stale = cortex("add", initial["add"] | {"markdown": BASE}, confirm=initial["cortex_approval"])
    checks["bare_cortex_receipt_cannot_see_revision"] = stale["markdown"] == first_note
    checks["bridge_rejects_changed_revision"] = _rejected(lambda: bridge.confirm(
        cortex, initial, approval=initial["approval"], current=after, target=target, markdown=BASE))
    price.write(original_bytes)
    restored = price.read()
    _check(restored["source"] == before["source"], "Restored bytes did not restore the content digest")
    checks["restored_bytes_generation_rejected"] = _rejected(lambda: bridge.confirm(
        cortex, initial, approval=initial["approval"], current=restored,
        target=target | {"authority": price.authority()}, markdown=BASE))
    price.write(new_bytes)
    after = price.read()

    next_target = _target(price.authority(), "price-current", TODAY, supersedes="price-first")
    next_plan = bridge.preview(cortex, after, _one(after), target=next_target, markdown=with_decision)
    updated = bridge.confirm(cortex, next_plan, approval=next_plan["approval"], current=price.read(),
                             target=next_target, markdown=with_decision)
    historical = cortex("context", _reads(updated, query="Glassbox", as_of=FIRST))
    current = cortex("context", _reads(updated, query="Glassbox"))
    old_cards = {row["id"]: row for row in historical["cards"]}
    new_cards = {row["id"]: row for row in current["cards"]}
    _check("price-first" in old_cards and "price-current" not in old_cards and "price-first" not in new_cards
           and "price-current" in new_cards, "Cortex date-bound supersession failed")
    _check("revisit:price-current" in new_cards["launch-decision"]["alerts"]
           and all(old_cards["launch-decision"][key] == new_cards["launch-decision"][key]
                   for key in ("text", "reason", "date")),
           "Dependent decision must stay intact and be flagged for review")
    events = cortex("observe", _reads(updated, previous=watched["state"]))
    morning = cortex("morning", _reads(updated, night=events["night"]))
    _check(any(row["type"] == "revisit" for row in events["events"]) and morning["shown"] >= 1,
           "Observe/morning omitted the review signal")
    uncertain = json.loads(json.dumps(after))
    uncertain["observations"][0].update(kind="extraction", method="fixture.ocr",
                                         uncertainty={"confidence": 0.62}, value="48O")
    uncertain_target = _target(price.authority(), "ocr-draft", TODAY)
    ocr_plan = bridge.preview(cortex, uncertain, _one(uncertain), target=uncertain_target, markdown=updated)
    with_hypothesis = bridge.confirm(cortex, ocr_plan, approval=ocr_plan["approval"], current=uncertain,
                                     target=uncertain_target, markdown=updated)
    ocr_row = next(json.loads(line) for line in with_hypothesis.splitlines()
                   if line.startswith("{") and json.loads(line)["id"] == "ocr-draft")
    checks["uncertain_ocr_stays_hypothesis"] = ocr_row["kind"] == "hypothesis"
    _check(all(checks.values()), "An approval control failed")
    return {"cortex": cortex.version, "checks": checks, "historical_price": old_cards["price-first"],
            "current_price": new_cards["price-current"], "decision": new_cards["launch-decision"],
            "morning": morning["text"], "records": {"price-first": initial["evidence"],
                                                     "price-current": next_plan["evidence"]}}
