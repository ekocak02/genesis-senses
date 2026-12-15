import json
import os
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from examples.brief import Brief
from genesis_senses import run


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fixture(count=12):
    source = {"id": "synthetic-ledger", "revision": "a" * 64}
    observations = []
    for index in range(count):
        hidden = index % 4 == 0
        observations.append({
            "id": f"{index:064x}", "source": source.copy(),
            "observed_at": "2026-01-01T00:00:00Z",
            "kind": "uncertainty" if hidden else "measurement",
            "location": {"sheet": "Samples", "cell": f"A{index + 1}", "visibility": "hidden" if hidden else "visible"},
            "value": {"stored": index, "visibility": "hidden" if hidden else "visible"},
            "method": "synthetic.measure", "method_version": "1",
            "limitations": ["Only the stored value was read."] + (["The cell is hidden."] if hidden else []),
            "unit": "W", "uncertainty": {"reason": "hidden cell"} if hidden else None,
            "valid_at": "2026-01-01" if hidden else "2026-01-02",
        })
    return {"schema": "senses.v1", "ok": True, "truncated": False, "source": source,
            "generation": "b" * 64, "observations": observations}


class BriefTests(unittest.TestCase):
    def test_projection_preserves_qualifiers_and_resolves_each_exact_original(self):
        full = fixture()
        brief = Brief(full, scope="reader-scope")
        view = brief.view()
        self.assertEqual(view["status"], "observations")
        self.assertEqual(view["source"], "synthetic-ledger")
        body = encoded(view)
        for private in (b"reader-scope", b"aaaaaaaa", b"bbbbbbbb", b"000000000", b"observed_at"):
            self.assertNotIn(private, body)
        for row, original in zip(view["rows"], full["observations"], strict=True):
            result = dict(zip(view["columns"], row, strict=True))
            for field in ("kind", "location", "value", "unit", "uncertainty", "valid_at"):
                self.assertEqual(result[field], original[field])
            self.assertEqual(view["methods"][result["method"]], [original["method"], original["method_version"]])
            self.assertEqual([view["limitations"][key] for key in result["limitations"]], original["limitations"])
            current = deepcopy(full)
            current["observations"][0]["observed_at"] = "2026-01-01T00:05:00Z"
            self.assertEqual(brief.resolve(result["ref"], scope="reader-scope", refresh=lambda: current), original)
        self.assertEqual(body.count(b"The cell is hidden."), 1)
        self.assertEqual(body.count(b"synthetic.measure"), 1)

    def test_real_reread_required_in_same_scope_and_generation(self):
        with TemporaryDirectory() as workspace:
            path = Path(workspace, "measure.txt")
            elsewhere = Path(workspace, "copy.txt")
            data = b"Stored value: 14 W\n"
            path.write_bytes(data)
            os.utime(path, ns=(10_000_000_000, 10_000_000_000))
            elsewhere.write_bytes(data)
            source = {"id": "synthetic-measure", "path": path.name}
            request = {"source": source, "selector": {"line": 1}}
            captured = run("extract", request, root=workspace, agent="reader")
            brief = Brief(captured, scope="scope-a")
            ref = brief.view()["rows"][0][0]
            fresh = run("extract", request, root=workspace, agent="reader")
            refresh = Mock(side_effect=lambda: run("extract", request, root=workspace, agent="reader"))
            self.assertEqual(brief.resolve(ref, scope="scope-a", refresh=refresh), captured["observations"][0])
            refresh.assert_called_once_with()
            refresh.reset_mock()
            with self.assertRaises(ValueError):
                brief.resolve(ref, scope="scope-b", refresh=refresh)
            refresh.assert_not_called()
            with self.assertRaises(ValueError):
                brief.resolve(ref, scope="scope-a", refresh=lambda: run("extract", request, root=workspace, agent="other"))
            alias = run("extract", request | {"source": source | {"path": elsewhere.name}}, root=workspace, agent="reader")
            self.assertEqual(alias["source"], fresh["source"])
            with self.assertRaises(ValueError):
                brief.resolve(ref, scope="scope-a", refresh=lambda: alias)
            path.write_bytes(b"Stored value: 62 W\n")
            changed = run("extract", request, root=workspace, agent="reader")
            self.assertNotEqual(changed["source"], fresh["source"])
            with self.assertRaises(ValueError):
                brief.resolve(ref, scope="scope-a", refresh=lambda: changed)
            path.write_bytes(data)
            os.utime(path, ns=(20_000_000_000, 20_000_000_000))
            restored = run("extract", request, root=workspace, agent="reader")
            self.assertEqual(restored["source"], fresh["source"])
            with self.assertRaises(ValueError):
                brief.resolve(ref, scope="scope-a", refresh=refresh)

    def test_partial_empty_and_error_states_preserve_evidence_boundary(self):
        full = fixture(1)
        brief = Brief(full | {"truncated": True}, scope="scope")
        view = brief.view()
        self.assertEqual(view["status"], "partial")
        ref, = [row[0] for row in view["rows"]]
        self.assertEqual(brief.resolve(ref, scope="scope", refresh=lambda: full), full["observations"][0])
        unread = Mock(return_value=full)
        with self.assertRaises(ValueError):
            brief.resolve(ref[:-1] + "2", scope="scope", refresh=unread)
        unread.assert_not_called()
        empty = Brief(full | {"observations": []}, scope="scope")
        self.assertEqual(empty.view(), {"status": "empty", "source": "synthetic-ledger"})
        denial = {"schema": "senses.v1", "ok": False, "error": {"code": "denied", "message": "private host message"}}
        failed = Brief(denial, scope="scope")
        self.assertEqual(failed.view(), {"status": "error", "code": "denied"})
        with self.assertRaises(ValueError):
            brief.resolve(ref, scope="scope", refresh=lambda: denial)
        with self.assertRaises(ValueError):
            Brief(denial | {"observations": full["observations"]}, scope="scope")

    def test_reference_distinguishes_briefs_and_rejects_spliced_evidence(self):
        full = fixture(2)
        one = Brief(full, scope="scope")
        two = Brief(full, scope="scope")
        ref = one.view()["rows"][0][0]
        self.assertNotEqual(ref, two.view()["rows"][0][0])
        with self.assertRaises(ValueError):
            two.resolve(ref, scope="scope", refresh=lambda: full)
        spliced = deepcopy(full)
        spliced["observations"][0]["value"]["stored"] = 500
        with self.assertRaises(ValueError):
            one.resolve(ref, scope="scope", refresh=lambda: spliced)
        view = one.view()
        view["rows"].clear()
        self.assertEqual(len(one.view()["rows"]), 2)
        fresh = deepcopy(full)
        full["observations"][0]["value"]["stored"] = 500
        self.assertEqual(one.resolve(ref, scope="scope", refresh=lambda: fresh), fresh["observations"][0])

    def test_synthetic_projection_uses_fewer_context_bytes(self):
        full = fixture()
        view = Brief(full, scope="scope").view()
        self.assertLess(len(encoded(view)), len(encoded(full)))


if __name__ == "__main__":
    unittest.main()
