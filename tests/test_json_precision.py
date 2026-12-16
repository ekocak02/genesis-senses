"""JSON observations must survive the response's numeric serialization."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from genesis_senses import run


class JSONPrecisionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "prices.json"
        self.request = {"source": {"id": "prices", "path": self.path.name}, "selector": {"pointer": "/price"}}

    def read(self, price, previous=None):
        self.path.write_text('{"price":' + price + '}', encoding="utf-8")
        if previous is None:
            return run("extract", self.request, root=self.root)
        record = previous["observations"][0]["id"]
        return run("compare", dict(self.request, previous=previous, dependencies={record: ["quote"]}), root=self.root)

    def test_refuse_lossy_decimals_in_extract_and_compare(self):
        for token in ("1234567890123456.78", "1234567890123456.79", "1e-400", "2e-400", "[0.1,1e-400]"):
            with self.subTest(token=token):
                previous = self.read("0.0")
                for result in (self.read(token), self.read(token, previous)):
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["error"]["code"], "unsupported")
                    self.assertNotIn("observations", result)

    def test_only_emitted_values_require_round_trip_precision(self):
        self.path.write_text('{"name":"Garden","price":{"raw":1234567890123456.78}}', encoding="utf-8")
        name = dict(self.request, selector={"pointer": "/name"})
        self.assertEqual(run("extract", name, root=self.root)["observations"][0]["value"], "Garden")
        for mode in ("discover", "inspect"):
            summary = run(mode, self.request, root=self.root)
            self.assertEqual(summary["observations"][0]["value"]["keys"], ["raw"])
        self.assertEqual(run("extract", self.request, root=self.root)["error"]["code"], "unsupported")

    def test_invalid_json_outside_selection_is_still_rejected(self):
        for fragment in ('"a":1,"a":2', '"a":NaN', '"a":Infinity', '"a":1e400', '"a":1.'):
            with self.subTest(fragment=fragment):
                self.path.write_text('{"price":0.5,' + fragment + '}', encoding="utf-8")
                result = run("extract", self.request, root=self.root)
                self.assertEqual(result["error"]["code"], "invalid_source")

    def test_round_trip_decimal_changes_and_equivalent_spellings(self):
        original = self.read("2.340")
        event = self.read("2.35", original)["observations"][0]["value"]
        self.assertEqual((event["status"], event["dependencies"], event["after"]), ("modified", ["quote"], 2.35))
        equivalent = self.read("234e-2", original)["observations"][0]["value"]
        self.assertEqual((equivalent["status"], equivalent["dependencies"]), ("revision_changed", []))

    def test_preserve_nested_json_types(self):
        result = self.read('[9007199254740993, 0.1, true, null, {"unit":"kg"}]')
        values = result["observations"][0]["value"]
        self.assertEqual(values, [9007199254740993, 0.1, True, None, {"unit": "kg"}])
        self.assertEqual(list(map(type, values)), [int, float, bool, type(None), dict])
