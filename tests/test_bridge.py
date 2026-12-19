import copy
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples.glassbox_bridge import Cortex as InstalledCortex
from examples.glassbox_compare import _values, compare
from examples.glassbox_html import render, snapshot_url
from genesis_senses import bridge


def observation(kind="measurement"):
    source = {"id": "web-price", "revision": "a" * 64}
    return {
        "schema": "senses.v1", "ok": True, "source": source, "truncated": False,
        "observations": [{
            "id": "obs-first", "source": source.copy(), "kind": kind,
            "location": {"element": "price"}, "value": 24, "unit": "USD",
            "observed_at": "2026-12-15T00:00:00Z", "method": "fixture", "method_version": "1",
            "limitations": [], "uncertainty": None,
        }],
    }


class Cortex:
    def __init__(self):
        self.calls = []

    def __call__(self, command, data, *, confirm=None):
        self.calls.append((command, copy.deepcopy(data), confirm))
        if command == "route":
            add = {"markdown": data["markdown"], "scope": data["scope"], "date": data["date"],
                   "proposal": data["candidate"] | {"kind": "observation"}, "origin": "agent"}
            return {"add": add, "approval": "c" * 64}
        if command == "add":
            if confirm is not None:
                return {"markdown": "confirmed markdown"}
            return {"draft": {"record": data["proposal"] | {"kind": "hypothesis"},
                              "target_kind": data["proposal"]["kind"]}, "approval": "c" * 64}
        raise AssertionError(command)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.cortex = Cortex()
        self.result = observation()
        self.target = {"document": "memory", "record_id": "web-price-first", "scope": "shared",
                       "authority": {"policy": "team-reader-v1", "source_binding": "original-resource",
                                     "generation": 1}, "date": "2026-12-15"}
        self.markdown = "# Memory\n"

    def prepare(self, result=None, target=None):
        return bridge.preview(self.cortex, result or self.result, "obs-first",
                              target=target or self.target, markdown=self.markdown)

    def apply(self, plan, result=None, target=None, markdown=None, approval=None):
        return bridge.confirm(
            self.cortex, plan, approval=plan["approval"] if approval is None else approval,
            current=result or self.result, target=target or self.target,
            markdown=self.markdown if markdown is None else markdown,
        )

    def test_quote_targets_a_projection_and_preserves_original_location(self):
        link = bridge.evidence(self.result, "obs-first")
        request = bridge.quote_request(link)
        self.assertEqual(request["locations"], [{"source": "senses-evidence", "line": 1}])
        self.assertEqual(request["claims"][0]["quote"], request["documents"]["senses-evidence"])
        self.assertEqual(link["location"], {"element": "price"})
        self.assertEqual(link["unit"], "USD")
        self.assertEqual(link["source"]["revision"], "a" * 64)
        self.assertEqual(link["method"], "fixture")

    def test_preview_routes_measurement_and_approval_rechecks_fresh_evidence(self):
        plan = self.prepare()
        self.assertEqual(plan["draft"]["record"]["kind"], "hypothesis")
        self.assertEqual(plan["draft"]["target_kind"], "observation")
        self.assertEqual([call[0] for call in self.cortex.calls], ["route", "add"])
        self.assertTrue(all(call[2] is None for call in self.cortex.calls))
        fresh = observation()
        fresh["observations"][0].update(id="obs-later", observed_at="2026-12-15T00:01:00Z")
        self.assertEqual(self.apply(plan, result=fresh), "confirmed markdown")
        self.assertEqual(self.cortex.calls[-1][2], "c" * 64)

    def test_source_revision_location_value_target_and_draft_are_bound(self):
        plan = self.prepare()
        fresh = observation()
        fresh["source"]["revision"] = fresh["observations"][0]["source"]["revision"] = "b" * 64
        mismatches = [
            {"result": fresh}, {"target": self.target | {"authority": self.target["authority"] | {"policy": "new"}}},
            {"target": self.target | {"scope": "owner"}}, {"target": self.target | {"document": "wrong"}},
            {"markdown": self.markdown + "changed"}, {"approval": "9" * 64},
        ]
        for key, value in (("value", 19), ("location", {"element": "different"}), ("uncertainty", "unknown")):
            fresh = observation()
            fresh["observations"][0][key] = value
            mismatches.append({"result": fresh})
        for args in mismatches:
            with self.subTest(fields=list(args)), self.assertRaises(ValueError):
                self.apply(plan, **args)
        altered = copy.deepcopy(plan)
        altered["draft"]["record"]["kind"] = "decision"
        with self.assertRaises(ValueError):
            self.apply(altered)
        self.assertTrue(all(call[2] is None for call in self.cortex.calls))

    def test_old_bytes_and_identical_other_sources_do_not_reuse_approval(self):
        plan = self.prepare()
        identical = observation()
        for change in ({"generation": 3}, {"source_binding": "same-bytes-different-resource"}):
            target = self.target | {"authority": self.target["authority"] | change}
            with self.assertRaisesRegex(ValueError, "authority changed"):
                self.apply(plan, result=identical, target=target)
        missing_binding = self.target | {"authority": {"policy": "team-reader-v1", "generation": 1}}
        with self.assertRaises(ValueError):
            self.prepare(target=missing_binding)
        baseline = observation() | {"generation": "a" * 64}
        current = observation() | {"generation": "b" * 64}
        plan = self.prepare(result=baseline)
        with self.assertRaisesRegex(ValueError, "generation"):
            self.apply(plan, result=current)

    def test_supersession_uses_add_and_interpretation_stays_hypothesis(self):
        current = self.prepare(target=self.target | {"supersedes": "web-price-first"})
        self.assertEqual(self.cortex.calls[0][0], "add")
        self.assertEqual(self.cortex.calls[0][1]["proposal"]["supersedes"], "web-price-first")
        interpret = self.prepare(result=observation("interpretation"))
        self.assertEqual(interpret["draft"]["target_kind"], "hypothesis")
        self.assertEqual(self.apply(interpret, result=observation("interpretation")), "confirmed markdown")
        with self.assertRaises(ValueError):
            self.prepare(result=observation("interpretation"), target=self.target | {"supersedes": "old"})

    def test_uncertain_ocr_stays_hypothesis_after_confirmation(self):
        result = observation("extraction")
        result["observations"][0].update(method="ocr", uncertainty={"confidence": 0.62})
        plan = self.prepare(result=result)
        self.assertEqual(plan["draft"]["target_kind"], "hypothesis")
        self.assertEqual(self.apply(plan, result=result), "confirmed markdown")
        self.assertEqual(self.cortex.calls[-1][1]["proposal"]["kind"], "hypothesis")
        with self.assertRaises(ValueError):
            self.prepare(result=result, target=self.target | {"supersedes": "old"})
        result["observations"][0]["uncertainty"] = None
        self.assertEqual(self.prepare(result=result)["draft"]["target_kind"], "hypothesis")

    def test_denial_missing_and_unsupported_evidence_fail(self):
        for result, identifier in (
            ({"schema": "senses.v1", "ok": False, "error": {"code": "denied"}}, "obs-first"),
            (observation(), "missing"), (observation("uncertainty"), "obs-first"),
        ):
            with self.assertRaises(ValueError):
                bridge.evidence(result, identifier)

    def test_html_keeps_raw_data_escaped_and_links_native_media_locations(self):
        result = observation()
        row = result["observations"][0]
        row.update(value="<script>fixture</script>", location={"start_ms": 420, "end_ms": 1900})
        data = {"cases": {"Meeting quantity": {"path": "sources/before/meeting.mp3", "discover": result,
                                             "inspect": result, "extract": result}},
                "comparisons": [{"metric": "Quantity", "unit": "units", "status": "agreement",
                                 "sources": [{"case": "Meeting quantity", "status": "found",
                                              "readings": [{"value": "71", "observation": "obs-first"}]}]}],
                "prices": {"before": {"observations": []}, "after": {"observations": []}}}
        html = render(data, lang="tr")
        self.assertIn("#observation-1-1", html)
        self.assertIn("meeting.mp3#t=0.42,1.9", html)
        self.assertIn('<audio controls preload="metadata"', html)
        self.assertIn("&lt;script&gt;fixture&lt;/script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertIn(row["source"]["revision"], html)
        with self.assertRaises(ValueError):
            snapshot_url("https://example.invalid/meeting.mp3", row)


class GlassboxVersionTests(unittest.TestCase):
    def test_adapter_keeps_the_version_reported_by_each_supported_cli(self):
        with TemporaryDirectory() as temporary:
            executable = Path(temporary) / "cortex"
            executable.touch()
            for version in ("0.1.0", "0.2.0", "0.3.0"):
                reply = CompletedProcess([], 0, f"genesis-cortex {version}\n", "")
                with self.subTest(version=version), patch("examples.glassbox_bridge.subprocess.run", return_value=reply) as launch:
                    self.assertEqual(InstalledCortex(executable).version, version)
                    self.assertEqual(launch.call_count, 1)
                    self.assertEqual(launch.call_args.args[0], [str(executable.resolve()), "--version"])

    def test_adapter_rejects_unknown_or_malformed_cli_versions(self):
        with TemporaryDirectory() as temporary:
            executable = Path(temporary) / "cortex"
            executable.touch()
            for output in ("genesis-cortex 0.3.1\n", "genesis-cortex 0.3.0rc1\n", "other-cortex 0.2.0\n", "genesis-cortex 0.2.0\nextra\n", ""):
                reply = CompletedProcess([], 0, output, "")
                with self.subTest(output=output), patch("examples.glassbox_bridge.subprocess.run", return_value=reply):
                    with self.assertRaises(ValueError):
                        InstalledCortex(executable)


class GlassboxComparisonTests(unittest.TestCase):
    def test_turkish_quantity_accepts_copula_as_a_complete_unit(self):
        texts = (
            ("Sipariş miktarı 74 adet.", "74"),
            ("Sipariş miktarı yüz kırk iki adettir.", "142"),
            ("Sipariş miktarı 74 adetlik ambalaj.", None),
            ("Sipariş miktarı 74 adettirce.", None),
            ("Seri numarası 74 adettir.", None),
        )
        for text, expected in texts:
            with self.subTest(text=text):
                row = {"value": text, "kind": "extraction", "location": {"line": 1}}
                result = list(_values({"extract": {"observations": [row]}}, "units"))
                self.assertEqual([item[0] for item in result], [expected] if expected is not None else [])

    def test_conflict_agreement_insufficient_and_value_change(self):
        def entry(*values, header=None):
            def row(index, value):
                return {"id": str(index), "value": value, "kind": "extraction", "location": {"line": index}}
            result = {"extract": {"observations": [row(number, value) for number, value in enumerate(values, 1)]}}
            if header:
                result["header"] = {"observations": [row(1, header)]}
            return result

        cases = {
            "Workbook price": entry(31.5, header="Price (USD)"),
            "Workbook quantity": entry(104, header="Quantity (units)"),
            "PDF offer": entry("Offer price: USD 31,50", "Delivery: 11 days"),
            "Web price": entry("Price: $31.50"),
            "Meeting quantity": entry("Sipariş miktarı yüz dört adet."),
            "Video capacity": entry("CAPACITY 650ML"),
            "Pack label": entry("Capacity 630 mL"),
            "Campaign delivery": entry("Delivery: 9 days"),
        }
        groups = {row["metric"]: row for row in compare(cases)}
        self.assertEqual(groups["Price in USD"]["status"], "agreement")
        self.assertEqual(groups["Quantity"]["status"], "agreement")
        self.assertEqual(groups["Capacity in mL"]["status"], "conflict")
        self.assertEqual(groups["Delivery"]["status"], "conflict")
        self.assertEqual(groups["Quantity"]["sources"][1]["readings"][0]["value"], "104")
        cases["Web price"] = entry("Price: $63.00")
        cases["Meeting quantity"] = entry("Unrelated serial number 104 units. Quantity unreported.",
                                          "Quantity: see unrelated serial number 104 units.")
        cases["Pack label"] = entry("Capacity 630 mL", "Capacity 710 mL")
        mutated = {row["metric"]: row for row in compare(cases)}
        self.assertEqual(mutated["Price in USD"]["status"], "conflict")
        self.assertEqual(mutated["Price in USD"]["sources"][2]["readings"][0]["value"], "63")
        self.assertEqual(mutated["Quantity"]["status"], "insufficient")
        self.assertEqual(mutated["Quantity"]["sources"][1]["status"], "missing")
        self.assertEqual(mutated["Capacity in mL"]["status"], "insufficient")
        self.assertEqual(mutated["Capacity in mL"]["sources"][1]["status"], "ambiguous")
        cases["Meeting quantity"] = entry("Sipariş miktarı yüz seksen adet.")
        cases["Meeting quantity"]["extract"]["observations"][0]["kind"] = "uncertainty"
        tentative = next(row for row in compare(cases) if row["metric"] == "Quantity")
        self.assertEqual(tentative["status"], "insufficient")
        self.assertEqual(tentative["review"], "possible_conflict")
        self.assertEqual(tentative["sources"][1]["tentative"], [{"value": "180", "observation": "1"}])


if __name__ == "__main__":
    unittest.main()
