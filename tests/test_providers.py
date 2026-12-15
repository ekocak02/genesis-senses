"""Provider selection and transcript provenance from the public API and CLI."""

from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from genesis_senses import run
from genesis_senses.errors import SensesError


PROJECT = Path(__file__).resolve().parents[1]
REQUEST = {"source": {"id": "speech", "path": "clip.wav"}, "selector": {"kind": "transcript", "start_ms": 250, "end_ms": 750},
           "options": {"language": "tr"}}
HAVE_MEDIA = importlib.util.find_spec("av") and importlib.util.find_spec("numpy")


class ProviderTests(unittest.TestCase):
    def test_invalid_shape_conflict_and_permission_flags_are_rejected(self):
        for arguments in (
            {"provider_config": {"provider": "transformers", "secret": "sensitive"}},
            {"provider_config": {"provider": "unregistered"}},
            {"provider_config": {"provider": "plugin:../code"}},
            {"provider_config": {"provider": "transformers", "model": None}},
            {"provider_config": {"provider": "transformers", "options": {1: "not a JSON key"}}},
            {"provider_config": {"provider": "transformers", "options": {"number": float("nan")}}},
            {"provider_config": {"provider": "whisper", "model": "/model", "options": {"threads": True}}},
            {"provider_config": {"provider": "whisper", "model": "/model", "options": {"executable": "sensitive"}}},
            {"provider_config": {"provider": "whisper"}},
            {"provider_config": {"provider": "whisper", "model": "relative/path"}},
            {"provider_config": {"provider": "whisper", "model": "/model", "device": "cuda:0"}},
            {"provider_config": {"provider": "kulak-tdt", "model": "/model", "device": "cuda"}},
            {"provider_config": {"provider": "zipformer-rnnt", "model": "https://model.test"}},
            {"provider_config": {"provider": "whisper"}, "transcriber": object()},
            {"provider_config": {"provider": "whisper"}, "settings": {"asr_threads": 3}},
            {"transcriber": object(), "settings": {"asr_backend": "whisper"}},
            {"allow_provider_network": 1},
            {"trust_provider_code": "yes"},
            {"trust_provider_code": True},
            {"provider_config": {"provider": "whisper"}, "allow_provider_network": True},
            {"provider_config": {"provider": "transformers"}, "trust_provider_code": True},
            {"provider_config": {"provider": "plugin:test"}, "trust_provider_code": True, "allow_provider_network": True},
            {"provider_config": {"provider": "openai-compatible"}, "trust_provider_code": True, "allow_provider_network": True},
            {"transcriber": SimpleNamespace(name="host", revision="r", transcribe=Mock()), "allow_provider_network": True},
        ):
            with self.subTest(arguments=arguments):
                result = run("passport", {}, **arguments)
                self.assertEqual(result["error"]["code"], "invalid_request", result)
                self.assertNotIn("sensitive", json.dumps(result))

    def test_untrusted_selection_and_permissions_do_not_reach_any_loader(self):
        from genesis_senses import providers

        with patch.object(providers, "entry_points") as registry, patch.object(providers, "import_module") as imports:
            self.assertEqual(run("passport", {}, provider_config={"provider": "plugin:test"})["error"]["code"], "denied")
            denied = run("passport", {}, provider_config={"provider": "openai-compatible"},
                         settings={"allow_provider_network": True}, allow_hosts=("example.test",))
            self.assertEqual(denied["error"]["code"], "denied")
            for field in ("provider_config", "transcriber", "trust_provider_code", "allow_provider_network"):
                self.assertEqual(run("extract", {**REQUEST, field: True})["error"]["code"], "invalid_request")
        registry.assert_not_called()
        imports.assert_not_called()

    def test_passport_reports_unverified_configuration_and_separate_network_permissions(self):
        from genesis_senses import providers

        config = {"provider": "openai-compatible", "model": "private-model", "options": {"base_url": "https://private.test"}}
        with patch.object(providers, "entry_points") as registry, patch.object(providers, "import_module") as imports:
            hosted = run("passport", {}, provider_config=config, allow_provider_network=True)
            local = run("passport", {}, provider_config={"provider": "plugin:" + "a" * 128}, trust_provider_code=True,
                        allow_hosts=("web.test",))
            too_long = run("passport", {}, provider_config={"provider": "plugin:" + "a" * 129}, trust_provider_code=True)
            self.assertEqual(too_long["error"]["code"], "invalid_request")
        registry.assert_not_called()
        imports.assert_not_called()
        for reply, provider, web_network, provider_network in (
            (hosted, "openai-compatible", "denied", "authorized"), (local, "plugin", "restricted", "denied"),
        ):
            self.assertTrue(reply["ok"], reply)
            values = reply["observations"][0]["value"]
            self.assertEqual(values["capabilities"]["asr_model"],
                             {"status": "unknown", "configured": True, "verified": False, "provider": provider})
            self.assertEqual(values["permissions"]["network"], web_network)
            self.assertEqual(values["permissions"]["provider_network"], provider_network)
            self.assertNotIn("private", json.dumps(reply))
        stock = run("passport", {})["observations"][0]["value"]
        self.assertNotIn("provider_network", stock["permissions"])
        self.assertEqual(stock["capabilities"]["asr_model"], {"status":"unavailable", "configured": False, "verified": False})

    def test_cli_json_and_provider_flags_are_strict(self):
        with TemporaryDirectory() as directory:
            config = Path(directory) / "provider.json"
            options = ["--provider-config", str(config)]
            for content, flags in (
                (b'{"provider":"transformers","options":{"sensitive":1,"sensitive":2}}', options),
                (b'{"provider":"transformers","provider":"sensitive"}', options),
                (b'{"provider":"transformers"}', options * 2),
                (b'{"provider":"transformers"}', ["--trust-provider-code"] * 2),
                (b'{"provider":"transformers"}', ["--allow-provider-network"] * 2),
            ):
                config.write_bytes(content)
                result = self.invoke("passport", *flags)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(result.stderr, b"")
                self.assertNotIn(b"sensitive", result.stdout)
                self.assertEqual(json.loads(result.stdout)["error"]["code"], "invalid_request")
            config.write_bytes(b'{"provider":"openai-compatible"}')
            denied = self.invoke("passport", *options)
            self.assertEqual(denied.returncode, 1, denied.stdout)
            self.assertEqual(json.loads(denied.stdout)["error"]["code"], "denied")
            approved = self.invoke("passport", *options, "--allow-provider-network")
            self.assertEqual(approved.returncode, 0, approved.stdout)

    def invoke(self, *args):
        return subprocess.run([sys.executable, "-BS", "-m", "genesis_senses", *args], cwd=PROJECT,
                              env={}, input=b"{}", capture_output=True, check=False, timeout=10)


@unittest.skipUnless(HAVE_MEDIA, "PyAV and NumPy are optional")
class AudioProviderTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.path = self.root / "clip.wav"
        with wave.open(str(self.path), "wb") as audio:
            audio.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x00\x20" * 16_000 + b"\x00\x40" * 16_000)

    def test_direct_transcriber_receives_only_the_selected_mono_window(self):
        import numpy as np

        calls = []

        def transcribe(samples, *, sample_rate, language):
            calls.append((samples, sample_rate, language))
            return "  Aday metin.  "

        direct = SimpleNamespace(name="synthetic-transcriber", revision="t1", transcribe=transcribe)
        response = run("extract", REQUEST, root=self.root, transcriber=direct)
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["source"], {"id": "speech", "revision": sha256(self.path.read_bytes()).hexdigest()})
        row, = response["observations"]
        self.assertEqual((row["kind"], row["method"], row["method_version"], row["value"]),
                         ("uncertainty", direct.name, direct.revision, "Aday metin."))
        self.assertEqual(row["location"], {"start_ms": 250, "end_ms": 750, "stream": 0})
        self.assertEqual(row["uncertainty"], {"text": "unscored", "time": "requested_window"})
        (samples, rate, language), = calls
        self.assertEqual((samples.shape, samples.dtype, rate, language), ((8_000,), np.float32, 16_000, "tr"))
        self.assertTrue(samples.flags.c_contiguous)
        self.assertTrue(np.all(samples == 0.25))

    def test_factory_only_loads_for_authorized_transcripts_and_endpoint_opt_in(self):
        from genesis_senses import providers

        adapter = self.adapter()
        factory = Mock(return_value=adapter)
        config = {"provider": "openai-compatible", "model": "test-remote", "options": {"url": "private-settings-label"}}
        with patch.object(providers, "import_module", return_value=SimpleNamespace(create=factory)) as imports:
            denied = run("extract", REQUEST, root=self.root, provider_config=config)
            self.assertEqual(denied["error"]["code"], "denied")
            unpermitted = run("extract", REQUEST, provider_config=config, allow_provider_network=True)
            self.assertEqual(unpermitted["error"]["code"], "denied")
            tracks = run("discover", {"source": REQUEST["source"]}, root=self.root, provider_config=config,
                         allow_provider_network=True)
            self.assertTrue(tracks["ok"], tracks)
            imports.assert_not_called()
            approved = run("extract", REQUEST, root=self.root, provider_config=config, allow_provider_network=True)
        self.assertTrue(approved["ok"], approved)
        factory.assert_called_once_with(config)
        adapter.transcribe.assert_called_once()
        self.assertNotIn("private-settings-label", json.dumps(approved))

    def test_trusted_plugin_requires_unique_entry_and_hides_code_errors(self):
        from genesis_senses import providers

        config = {"provider": "plugin:external"}
        adapter = self.adapter()
        entry = SimpleNamespace(name="external", load=Mock(return_value=Mock(return_value=adapter)))
        with patch.object(providers, "entry_points", return_value=[entry, entry]) as registry:
            failed = run("extract", REQUEST, root=self.root, provider_config=config, trust_provider_code=True)
            self.assertEqual(failed["error"]["code"], "unavailable")
            registry.assert_called_once_with(group="genesis_senses.transcribers")
            entry.load.assert_not_called()
        with patch.object(providers, "entry_points", return_value=[entry]):
            permitted = run("extract", REQUEST, root=self.root, provider_config=config, trust_provider_code=True)
            self.assertTrue(permitted["ok"], permitted)
            entry.load.assert_called_once()
            adapter.transcribe.side_effect = SensesError("unavailable", "PRIVATE AUDIO")
            failed = run("extract", REQUEST, root=self.root, provider_config=config, trust_provider_code=True)
            self.assertEqual(failed["error"]["code"], "unavailable")
            self.assertNotIn("PRIVATE AUDIO", json.dumps(failed))

    def test_invalid_or_empty_external_text_is_handled_safely(self):
        for output in (False, b"text", "a\0b", "\ud800", "x" * 65_537):
            with self.subTest(output=type(output)):
                reply = run("extract", REQUEST, root=self.root, transcriber=self.adapter(output))
                self.assertEqual(reply["error"]["code"], "unavailable", reply)
        blank = run("extract", REQUEST, root=self.root, transcriber=self.adapter(" \t\n"))
        self.assertEqual(blank["observations"], [])

    def test_compare_is_bound_to_provider_options_and_direct_identity(self):
        from genesis_senses import providers

        direct = self.adapter()
        previous = run("extract", REQUEST, root=self.root, transcriber=direct)
        same = run("compare", {**REQUEST, "previous": previous}, root=self.root, transcriber=self.adapter())
        self.assertEqual(same["observations"], [])
        changed = run("compare", {**REQUEST, "previous": previous}, root=self.root, transcriber=self.adapter(revision="new"))
        self.assertEqual(changed["error"]["code"], "stale")
        config = {"provider": "transformers", "model": "first", "options": {"arg": "hidden parameter"}}
        factory = Mock(return_value=direct)
        with patch.object(providers, "import_module", return_value=SimpleNamespace(create=factory)):
            old = run("extract", REQUEST, root=self.root, provider_config=config)
            for new in ({**config, "model": "second"}, {**config, "options": {"arg": "altered"}},
                        {**config, "device": "cpu"}):
                stale = run("compare", {**REQUEST, "previous": old}, root=self.root, provider_config=new)
                self.assertEqual(stale["error"]["code"], "stale")
                self.assertNotIn("hidden parameter", json.dumps(stale))
        factory.assert_called_once()

    def test_builtin_provider_config_uses_existing_whisper_path(self):
        from genesis_senses import media

        config = {"provider": "whisper", "model": "/approved/model", "device": "cpu", "options": {"threads": 2}}
        with patch.object(media, "_resource"), patch.object(media, "_transcribe", return_value=[]) as legacy:
            result = run("extract", REQUEST, root=self.root, provider_config=config)
            self.assertTrue(result["ok"], result)
        settings = legacy.call_args.args[-2]
        self.assertEqual(settings, {"asr_backend": "whisper", "asr_model": "/approved/model",
                                    "asr_device": "cpu", "asr_threads": 2})

    def test_cli_suppresses_installed_plugin_diagnostics_on_success_and_failure(self):
        installed = self.root / "site"
        installed.mkdir()
        entry = installed / "fixture_plugin-1.0.dist-info"
        entry.mkdir()
        (entry / "entry_points.txt").write_text(
            "[genesis_senses.transcribers]\nnoisy = fixture_plugin:create\n", encoding="utf-8")
        (installed / "fixture_plugin.py").write_text(
            "import sys\n"
            "print('private import', file=sys.stderr)\n"
            "class Fixture:\n"
            "    name = 'fixture'\n"
            "    revision = '1'\n"
            "    def transcribe(self, samples, *, sample_rate, language):\n"
            "        print('private wave', samples.shape)\n"
            "        if self.fail:\n"
            "            raise SystemExit('private failure')\n"
            "        return 'candidate'\n"
            "def create(config):\n"
            "    print('private config', config, file=sys.stderr)\n"
            "    result = Fixture()\n"
            "    result.fail = config['options']['fail']\n"
            "    return result\n", encoding="utf-8")
        config = self.root / "backend.json"
        for fail, status in ((False, 0), (True, 1)):
            config.write_text(json.dumps({"provider": "plugin:noisy", "options": {"fail": fail}}), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-B", "-m", "genesis_senses", "extract", "--root", str(self.root), "--trust-provider-code",
                 "--provider-config", str(config)], cwd=PROJECT, env={"PYTHONPATH": str(installed), "HOME": str(self.root)},
                input=json.dumps(REQUEST).encode(), capture_output=True, timeout=10, check=False)
            self.assertEqual(result.returncode, status, result.stdout)
            self.assertEqual(result.stderr, b"")
            self.assertNotIn(b"private", result.stdout)
            response = json.loads(result.stdout)
            if fail:
                self.assertEqual(response["error"]["code"], "unavailable")
            else:
                self.assertEqual(response["observations"][0]["value"], "candidate")

    @staticmethod
    def adapter(output="test", *, revision="r1"):
        return SimpleNamespace(name="mock", revision=revision, transcribe=Mock(return_value=output))


if __name__ == "__main__":
    unittest.main()
