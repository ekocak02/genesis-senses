"""Synthetic tests for the Senses access and observation contract."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from genesis_senses import run
from genesis_senses import engine, web


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = {"id": "example", "path": "note.md"}

    def call(self, command, **data):
        return run(command, {"source": self.source, **data}, root=self.root)

    def test_markdown_discover_inspect_extract_and_pin(self):
        raw = "# Sample\r\nPoêle.\r\n## Details\r\nValue: 64 W.\r\n".encode()
        (self.root / "note.md").write_bytes(raw)
        plan = self.call("discover")
        self.assertEqual(plan["source"], {"id": "example", "revision": sha256(raw).hexdigest()})
        self.assertEqual(plan["observations"][0]["value"]["headings"], [
            {"text": "Sample", "line": 1, "level": 1}, {"text": "Details", "line": 3, "level": 2},
        ])
        inspect = self.call("inspect", selector={"heading": "Details"}, revision=plan["source"]["revision"])
        self.assertEqual(inspect["observations"][-1]["value"], "Value: 64 W.")
        extract = self.call("extract", selector={"line": 2}, revision=plan["source"]["revision"],
                            generation=plan["generation"])
        item, = extract["observations"]
        self.assertEqual((item["value"], item["location"]), ("Poêle.", {"line": 2}))
        self.assertEqual(item["source"], extract["source"])
        self.assertEqual(extract["generation"], plan["generation"])
        self.assertTrue(item["observed_at"].endswith("Z"))
        self.assertEqual(extract["schema"], "senses.v1")
        self.assertEqual(self.call("extract", selector={"line": 99})["error"]["code"], "not_found")
        (self.root / "note.md").write_bytes(raw + b"changed\n")
        result = self.call("extract", revision=plan["source"]["revision"])
        self.assertEqual(result["error"]["code"], "stale")
        self.assertNotIn("observations", result)

    def test_denied_paths_symlinks_and_hardlinks_never_return_evidence(self):
        with TemporaryDirectory() as outside:
            other = Path(outside) / "private.txt"
            other.write_text("OUTSIDE", encoding="utf-8")
            (self.root / "link.txt").symlink_to(other)
            (self.root / "folder").symlink_to(other.parent, target_is_directory=True)
            os.link(other, self.root / "hard.txt")
            for path in ("../private.txt", str(other), "link.txt", "folder/private.txt", "hard.txt"):
                with self.subTest(path=path):
                    result = run("extract", {"source": {"id": "global", "path": path}}, root=self.root)
                    self.assertEqual(result["error"]["code"], "denied")
                    self.assertNotIn("observations", result)
                    self.assertNotIn(str(other), repr(result))
        self.assertEqual(run("extract", {"source": self.source})["error"]["code"], "denied")
        self.assertEqual(run("extract", {"source": {"id": "remote", "url": "https://example.test"}})
                         ["error"]["code"], "denied")

    def test_unsupported_and_bounded_source_are_distinct(self):
        (self.root / "unknown.bin").write_bytes(b"01234")
        result = run("discover", {"source": {"id": "test", "path": "unknown.bin"}}, root=self.root)
        self.assertEqual(result["error"]["code"], "unsupported")
        (self.root / "note.md").write_text("Too large for test limit.", encoding="utf-8")
        result = run("extract", {"source": self.source}, root=self.root, settings={"max_source_bytes": 2})
        self.assertEqual(result["error"]["code"], "limit")

    def test_named_plain_text_uses_original_bytes_and_line_selectors(self):
        (self.root / "dist").mkdir()
        manifest_line = f"{'0' * 64}  ../missing.whl"
        for name, line in (("LICENSE", "Lisans koşulları"), ("dist/SHA256SUMS", manifest_line)):
            with self.subTest(name=name):
                self.source["path"] = name
                raw = ("\ufeff" + line + "\r\n").encode("utf-8")
                path = self.root / name
                path.write_bytes(raw)
                catalog = self.call("discover")
                self.assertTrue(catalog["ok"], catalog)
                self.assertEqual(catalog["source"]["revision"], sha256(raw).hexdigest())
                self.assertEqual(catalog["observations"][0]["value"], {"lines": 1, "headings": []})
                pins = {"revision": catalog["source"]["revision"], "generation": catalog["generation"]}
                for command in ("inspect", "extract"):
                    result = self.call(command, selector={"line": 1}, **pins)
                    self.assertTrue(result["ok"], result)
                    row, = result["observations"]
                    self.assertEqual((row["method"], row["location"], row["value"]), ("text", {"line": 1}, line))

                raw_after = raw + b"Added line\r\n"
                path.write_bytes(raw_after)
                stale = self.call("extract", selector={"line": 1}, **pins)
                self.assertEqual(stale["error"]["code"], "stale")
                self.assertNotIn("observations", stale)
                change = self.call("compare", selector={"line": 1}, previous=result)
                self.assertTrue(change["ok"], change)
                event, = change["observations"]
                self.assertEqual(event["value"]["status"], "revision_changed")
                self.assertEqual(event["value"]["current_revision"], sha256(raw_after).hexdigest())
                restored = path.with_name("replacement.txt")
                restored.write_bytes(raw)
                restored.replace(path)
                stale = self.call("compare", selector={"line": 1}, previous=result)
                self.assertEqual(stale["error"]["code"], "stale")
                self.assertNotIn("observations", stale)

    def test_named_plain_text_respects_filename_scope_and_text_limits(self):
        source = {"source": {"id": "fixture", "path": "LICENSE"}}
        self.assertEqual(run("extract", source)["error"]["code"], "denied")
        (self.root / "LICENSE").symlink_to("license")
        (self.root / "license").write_bytes(b"Unknown name")
        self.assertEqual(run("extract", source, root=self.root)["error"]["code"], "denied")
        for name in ("license", "UNKNOWN", "SHA256SUMS-old", "SHA256SUMS.sig"):
            with self.subTest(name=name), patch.object(engine, "_read_file") as opened:
                (self.root / name).write_bytes(b"Unknown name")
                result = run("extract", {"source": {"id": "fixture", "path": name}}, root=self.root)
                self.assertEqual(result["error"]["code"], "unsupported")
                self.assertNotIn("observations", result)
                opened.assert_not_called()

        for name, raw in (("LICENSE", b"Text\0more text"), ("SHA256SUMS", b"\xff\xd8\xff")):
            with self.subTest(name=name):
                path = self.root / name
                path.unlink(missing_ok=True)
                path.write_bytes(raw)
                source = {"source": {"id": "fixture", "path": name}}
                for settings, code in (({}, "invalid_source"), ({"max_source_bytes": 1}, "limit")):
                    result = run("extract", source, root=self.root, settings=settings)
                    self.assertEqual(result["error"]["code"], code)
                    self.assertNotIn("observations", result)

    def test_special_sources_are_rejected_before_opening_the_leaf(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("FIFOs need POSIX")
        (self.root / "original.txt").write_bytes(b"fixture")
        os.mkfifo(self.root / "fifo.txt")
        os.link(self.root / "original.txt", self.root / "copy.txt")
        for name in ("fifo.txt", "copy.txt"):
            with self.subTest(name=name), patch.object(engine.os, "open", wraps=os.open) as opened:
                result = run("extract", {"source": {"id": "fixture", "path": name}}, root=self.root)
                self.assertEqual(result["error"]["code"], "denied")
                self.assertNotIn(name, [call.args[0] for call in opened.call_args_list])

    def test_web_scope_and_rendered_revision_with_no_network(self):
        source = {"id": "synthetic-site", "url": "https://fixture.example/index.html"}
        with patch.object(web, "fetch", return_value=b"<p>Remote fixture</p>") as fetch:
            denied = run("extract", {"source": source}, allow_hosts=("other.example",))
            self.assertEqual(denied["error"]["code"], "denied")
            fetch.assert_not_called()
            allowed = run("extract", {"source": source}, allow_hosts=("fixture.example",))
            self.assertTrue(allowed["ok"])
            self.assertNotIn("generation", allowed)
            self.assertEqual(fetch.call_args.kwargs["settings"]["url"], source["url"])
        raw = b"<p>Static fixture</p>"
        prepared = b"<p>Captured fixture</p>"
        (self.root / "fixture.html").write_bytes(raw)
        with patch.object(web, "prepare", return_value=prepared) as prepare:
            result = run("extract", {"source": {"id": "fixture", "path": "fixture.html"}}, root=self.root,
                         settings={"url": "https://ignored.example"})
            self.assertEqual(result["source"]["revision"], sha256(prepared).hexdigest())
            self.assertEqual(prepare.call_args.args, (raw,))
            self.assertNotIn("url", prepare.call_args.kwargs["settings"])

    def test_observation_budget_counts_utf8_keeps_complete_items(self):
        (self.root / "note.md").write_text("çığ\n" * 4, encoding="utf-8")
        all_rows = self.call("extract")["observations"]
        encode = lambda rows: json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        budget = len(encode(all_rows[:1]))
        limited = self.call("extract", budget=budget)
        self.assertEqual(len(limited["observations"]), 1)
        self.assertLessEqual(len(encode(limited["observations"])), budget)
        self.assertTrue(limited["truncated"])
        too_small = self.call("extract", budget=2)
        self.assertEqual(too_small["error"]["code"], "limit")
        self.assertNotIn("observations", too_small)

    def test_csv_tsv_json_and_technical_text(self):
        for path, content, selector, expected in (
            ("values.csv", 'Name,Value\n"A, one",64\n', {"row": 2, "column": "Value"}, "64"),
            ("values.tsv", "Name\tValue\nA\t64\n", {"row": 2, "column": 2}, "64"),
            ("value.json", '{"nested":{"a/b": [true]}}', {"pointer": "/nested/a~1b/0"}, True),
            ("code.sql", "select 1;\n", {"line": 1}, "select 1;"),
        ):
            with self.subTest(path=path):
                (self.root / path).write_text(content, encoding="utf-8")
                result = run("extract", {"source": {"id": "fixture", "path": path}, "selector": selector},
                             root=self.root)
                self.assertEqual(result["observations"][0]["value"], expected)
        (self.root / "value.json").write_text('{"a":1,"a":2}', encoding="utf-8")
        result = run("extract", {"source": {"id": "fixture", "path": "value.json"}}, root=self.root)
        self.assertEqual(result["error"]["code"], "invalid_source")

    def test_passport_binds_agent_and_permission_without_opening_sources(self):
        first = run("passport", {}, root=self.root, agent="reader")
        second = run("passport", {}, agent="reader")
        self.assertNotIn("generation", first)
        self.assertNotEqual(first["source"]["revision"], second["source"]["revision"])
        self.assertEqual(first["observations"][0]["value"]["permissions"]["filesystem"], "scoped")
        self.assertEqual(second["observations"][0]["value"]["permissions"]["filesystem"], "denied")
        capabilities = first["observations"][0]["value"]["capabilities"]
        self.assertEqual(capabilities["text"]["format_status"][".txt"]["status"], "verified")
        self.assertNotEqual(capabilities["text"]["format_status"][".json"]["status"], "verified")
        self.assertNotEqual(capabilities["vision"]["format_status"][".pdf"]["status"], "verified")
        self.assertNotEqual(capabilities["media"]["format_status"][".mp4"]["status"], "verified")
        self.assertEqual(capabilities["microphone"]["status"], "denied")
        self.assertNotIn(str(self.root), repr(first))

    def test_compare_preserves_surviving_positions_when_a_range_shrinks(self):
        for suffix, label in (("txt", "line"), ("md", "line"), ("csv", "row"), ("tsv", "row")):
            with self.subTest(suffix=suffix):
                self.source["path"] = "values." + suffix
                path = self.root / self.source["path"]
                selector = {"start_" + label: 1, "end_" + label: 3}
                path.write_text("A\nB\nC\n", encoding="utf-8")
                previous = self.call("extract", selector=selector)
                deps = {row["id"]: [name] for row, name in zip(previous["observations"], "ABC", strict=True)}
                path.write_text("A\nB2\n", encoding="utf-8")
                self.assertEqual(self.call("extract", selector=selector)["error"]["code"], "not_found")
                result = self.call("compare", selector=selector, previous=previous, dependencies=deps)
                events = [(row["location"][label], row["value"]["status"], row["value"]["dependencies"])
                          for row in result["observations"]]
                self.assertEqual(events, [(2, "modified", ["B"]), (3, "removed", ["C"])])

    def test_compare_skips_only_the_missing_cell_in_a_ragged_table(self):
        for suffix, separator in (("csv", ","), ("tsv", "\t")):
            with self.subTest(suffix=suffix):
                self.source["path"] = "table." + suffix
                path = self.root / self.source["path"]
                selector = {"start_row": 2, "end_row": 4, "column": "value"}
                path.write_text("key,value\na,1\nb,2\nc,3\n".replace(",", separator), encoding="utf-8")
                previous = self.call("extract", selector=selector)
                deps = {row["id"]: [name] for row, name in zip(previous["observations"], "abc", strict=True)}
                path.write_text("key,value\na,1\nb\nc,4\n".replace(",", separator), encoding="utf-8")
                self.assertEqual(self.call("extract", selector=selector)["error"]["code"], "not_found")
                result = self.call("compare", selector=selector, previous=previous, dependencies=deps)
                events = [(row["location"], row["value"]["status"], row["value"]["after"], row["value"]["dependencies"])
                          for row in result["observations"]]
                self.assertEqual(events, [({"row": 3, "column": 2}, "removed", None, ["b"]),
                                          ({"row": 4, "column": 2}, "modified", "4", ["c"])])

    def test_compare_tracks_dependency_and_scope(self):
        path = self.root / "note.md"
        path.write_text("Power: 90 W.\n", encoding="utf-8")
        selector = {"line": 1}
        previous = self.call("extract", selector=selector)
        path.write_text("Power: 60 W.\n", encoding="utf-8")
        request = dict(previous=previous, selector=selector,
                       dependencies={previous["observations"][0]["id"]: ["decision"]})
        result = self.call("compare", **request)
        item, = result["observations"]
        self.assertEqual(item["kind"], "change")
        self.assertEqual((item["value"]["before"], item["value"]["after"], item["value"]["dependencies"]),
                         ("Power: 90 W.", "Power: 60 W.", ["decision"]))
        self.assertEqual(self.call("compare", **request, seen=[item["value"]["event_id"]])["observations"], [])
        unauthorized = run("compare", {"source": self.source, **request}, root=self.root, agent="different")
        self.assertFalse(unauthorized["ok"])
        self.assertNotIn("observations", unauthorized)
        narrowed = run("compare", {"source": self.source, **request}, root=self.root, settings={"max_source_bytes": 1024})
        self.assertEqual(narrowed["error"]["code"], "stale")

    def test_compare_first_line_against_an_empty_text_measurement(self):
        self.source["path"] = "change.txt"
        path = self.root / "change.txt"
        path.write_bytes(b"")
        before = self.call("extract")
        self.assertEqual(self.call("extract", selector={"line": 1})["error"]["code"], "not_found")
        path.write_text("New evidence.\n", encoding="utf-8")

        result = self.call("compare", previous=before)
        self.assertTrue(result["ok"], result)
        baseline, = before["observations"]
        self.assertEqual((baseline["kind"], baseline["location"], baseline["value"]),
                         ("measurement", {"section": "source"}, {"line_count": 0}))
        self.assertEqual(before["source"]["revision"], sha256(b"").hexdigest())
        events = {row["value"]["status"]: (row["location"], row["value"]["before"], row["value"]["after"])
                  for row in result["observations"]}
        self.assertEqual(events, {"removed": ({"section": "source"}, {"line_count": 0}, None),
                                  "added": ({"line": 1}, None, "New evidence.")})

        changed_scope = run("compare", {"source": self.source, "previous": before}, root=self.root, agent="other")
        self.assertEqual(changed_scope["error"]["code"], "stale")
        self.assertNotIn("observations", changed_scope)

    def test_compare_rejects_return_to_same_content_after_an_in_place_change(self):
        path = self.root / self.source["path"]
        original = b"Power A\n"
        selector = {"line": 1}
        path.write_bytes(original)
        os.utime(path, ns=(10_000_000_000, 10_000_000_000))
        before = self.call("extract", selector=selector)
        unchanged = self.call("compare", selector=selector, previous=before)
        self.assertTrue(unchanged["ok"], unchanged)
        self.assertEqual(unchanged["observations"], [])

        path.write_bytes(b"Power B\n")
        between = self.call("compare", selector=selector, previous=before)
        self.assertTrue(between["ok"], between)
        self.assertEqual(between["observations"][0]["value"]["after"], "Power B")
        path.write_bytes(original)
        os.utime(path, ns=(20_000_000_000, 20_000_000_000))

        replay = self.call("compare", selector=selector, previous=before)
        self.assertEqual(replay.get("error", {}).get("code"), "stale", replay)
        self.assertNotIn("observations", replay)
        fresh = self.call("extract", selector=selector, revision=sha256(original).hexdigest())
        self.assertEqual(fresh["source"], before["source"])
        self.assertNotEqual(fresh["generation"], before["generation"])
        self.assertNotEqual(fresh["observations"][0]["id"], before["observations"][0]["id"])
        self.assertEqual(self.call("extract", selector=selector, generation=before["generation"])["error"]["code"], "stale")
        stripped = {key: value for key, value in fresh.items() if key != "generation"}
        spliced = before | {"generation": fresh["generation"]}
        for previous in (stripped, spliced):
            result = self.call("compare", selector=selector, previous=previous)
            self.assertEqual(result["error"]["code"], "stale")
            self.assertNotIn("observations", result)

    def test_equal_bytes_replacement_and_different_path_do_not_reuse_local_evidence(self):
        path = self.root / self.source["path"]
        copy = self.root / "copy.md"
        path.write_bytes(b"Same contents\n")
        original = path.stat()
        copy.write_bytes(path.read_bytes())
        os.utime(copy, ns=(original.st_atime_ns, original.st_mtime_ns))
        before = self.call("extract")
        alternate = run("compare", {"source": self.source | {"path": copy.name}, "previous": before}, root=self.root)
        self.assertEqual(alternate["error"]["code"], "stale")
        copy.replace(path)
        self.assertEqual(path.stat().st_mtime_ns, original.st_mtime_ns)
        replay = self.call("compare", previous=before)
        self.assertEqual(replay.get("error", {}).get("code"), "stale", replay)
        self.assertNotIn("source", replay)
        self.assertEqual(self.call("extract")["source"], before["source"])


if __name__ == "__main__":
    unittest.main()
