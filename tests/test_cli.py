"""Exercise the JSON CLI against synthetic sources and transport boundaries."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


PROJECT = Path(__file__).resolve().parents[1]
SOURCE = b"Synthetic measurements\nDistance: 12 m\n"
REQUEST = {"source": {"id": "measurements", "path": "distance.txt"}, "selector": {"line": 2}}


class CliTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.workspace = self.directory / "workspace"
        self.workspace.mkdir()
        self.home = self.directory / "home"
        self.home.mkdir()
        (self.workspace / "distance.txt").write_bytes(SOURCE)

    def invoke(self, *args, data=None, raw=None):
        if raw is None:
            raw = json.dumps({} if data is None else data).encode("utf-8")
        return subprocess.run(
            [sys.executable, "-BS", "-m", "genesis_senses", *args], cwd=PROJECT,
            env={"HOME": str(self.home)}, input=raw, capture_output=True, timeout=10, check=False,
        )

    def envelope(self, result, code):
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, b"")
        response = json.loads(result.stdout)
        self.assertEqual(response["schema"], "senses.v1")
        return response

    def test_extract_exact_source_revision_from_trusted_root(self):
        from genesis_senses import run

        request = self.invoke("extract", "--root", str(self.workspace), data=REQUEST)
        response = self.envelope(request, 0)
        self.assertTrue(response["ok"])
        self.assertEqual(response["source"], {"id": "measurements", "revision": sha256(SOURCE).hexdigest()})
        self.assertIn("Distance: 12 m", json.dumps(response["observations"]))
        direct = run("extract", REQUEST, root=self.workspace)
        self.assertEqual(direct["source"], response["source"])

    def test_denies_untrusted_filesystem_scope(self):
        response = self.envelope(self.invoke("extract", data=REQUEST), 1)
        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["code"], "denied")
        self.assertNotIn("observations", response)
        forged = dict(REQUEST, root=str(self.workspace))
        response = self.envelope(self.invoke("extract", data=forged), 1)
        self.assertFalse(response["ok"])
        self.assertNotIn("observations", response)

    def test_compact_cli_encoding_matches_the_observation_budget(self):
        result = self.invoke("extract", "--root", str(self.workspace), data=REQUEST)
        response = self.envelope(result, 0)
        array = json.dumps(response["observations"], ensure_ascii=False, separators=(",", ":")).encode()
        self.assertIn(b'"observations":' + array, result.stdout)
        limited = dict(REQUEST, budget=len(array) - 1)
        smaller = self.envelope(self.invoke("extract", "--root", str(self.workspace), data=limited), 1)
        self.assertEqual(smaller["error"]["code"], "limit")
        self.assertNotIn("observations", smaller)

    def test_argument_and_json_errors_never_echo_the_input(self):
        for args, raw in (
            (("sensitive-fixture",), b"{}"),
            (("extract",), b'{} {"sensitive-fixture":true}'),
            (("extract",), b'{"source":{"sensitive-fixture":1,"sensitive-fixture":2}}'),
            (("extract",), b'{"sensitive-fixture":NaN}'),
            (("extract",), b'{"sensitive-fixture":1e400}'),
            (("extract",), b'{"sensitive-fixture":"\\ud800"}'),
            (("extract",), b'{"sensitive-fixture":"\xff"}'),
            (("extract",), b'[]'),
            (("extract",), b''),
            (("--root", "sensitive-fixture", "extract", "--root", "other"), b"{}"),
        ):
            with self.subTest(args=args, raw=raw):
                result = self.invoke(*args, raw=raw)
                response = self.envelope(result, 2)
                self.assertEqual(response["error"]["code"], "invalid_request")
                self.assertNotIn(b"sensitive-fixture", result.stdout)
                self.assertNotIn("observations", response)

    def test_settings_file_is_trusted_and_must_be_a_json_object(self):
        path = self.directory / "synthetic-settings.json"
        path.write_text("{}", encoding="utf-8")
        result = self.invoke("--settings", str(path), "extract", "--root", str(self.workspace), data=REQUEST)
        self.assertTrue(self.envelope(result, 0)["ok"])
        path.write_text('{"sensitive-fixture":1,"sensitive-fixture":2}', encoding="utf-8")
        result = self.invoke("extract", "--settings", str(path), data=REQUEST)
        self.assertFalse(self.envelope(result, 2)["ok"])
        self.assertNotIn(b"sensitive-fixture", result.stdout)
        self.assertNotIn(str(path).encode(), result.stdout)

    def test_version(self):
        from genesis_senses import __version__

        result = self.invoke("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.decode().strip(), f"genesis-senses {__version__}")


if __name__ == "__main__":
    unittest.main()
