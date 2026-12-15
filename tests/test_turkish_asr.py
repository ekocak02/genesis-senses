from hashlib import sha256
import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from genesis_senses import run


def write_audio(path, seconds=1):
    with wave.open(str(path), "wb") as writer:
        writer.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x00\x20" * (seconds * 16_000))


@unittest.skipUnless(importlib.util.find_spec("av") and importlib.util.find_spec("numpy"), "Media dependencies are optional")
class TurkishASRTests(unittest.TestCase):
    def setUp(self):
        # Keep native modules loaded when the Sherpa mock restores sys.modules.
        importlib.import_module("av")
        importlib.import_module("numpy")
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "clip.wav"
        write_audio(self.source)

    def call(self, backend, *, selector=None, options=None, **settings):
        trusted = {"asr_backend": backend, "asr_model": str(self.root / "model"), **settings}
        data = {"source": {"id": "clip", "path": "clip.wav"},
                "selector": {"kind": "transcript", **(selector or {})}, "options": options or {}}
        return run("extract", data, root=self.root, settings=trusted)

    def test_ctc_unknown_language_cuda_and_oversized_windows_are_rejected(self):
        for backend, options, settings in (
            ("kulak-ctc", {}, {}),
            ("zipformer-rnnt", {"language": "en"}, {}),
            ("kulak-tdt", {}, {"asr_device": "cuda"}),
            ("kulak-tdt", {"asr_backend": "zipformer-rnnt"}, {}),
        ):
            with self.subTest(backend=backend, options=options, settings=settings):
                reply = self.call(backend, options=options, **settings)
                self.assertEqual(reply["error"]["code"], "invalid_request", reply)
        write_audio(self.source, 31)
        reply = self.call("kulak-tdt")
        self.assertEqual(reply["error"]["code"], "limit", reply)

    def test_product_uncertainty_keeps_exact_requested_location_for_both_models(self):
        from genesis_senses import _turkish_asr as asr

        folder, pins = self.artifacts()
        stream = SimpleNamespace(accept_waveform=Mock(), result=SimpleNamespace(text="Yerel aday."))
        recognizer = SimpleNamespace(create_stream=lambda: stream, decode_stream=Mock())
        init = Mock(return_value=recognizer)
        runtime = SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_transducer=init))
        self.addCleanup(asr._load.cache_clear)
        with patch.dict(sys.modules, {"sherpa_onnx": runtime}), patch.object(asr, "version", return_value="1.13.8"):
            for backend, gain in (("kulak-tdt", 8), ("zipformer-rnnt", 1)):
                with self.subTest(backend=backend), patch.dict(asr._MODELS, {backend: ("revision", folder, pins)}):
                    result = self.call(backend, selector={"start_ms": 100, "end_ms": 700})
                    self.assertTrue(result["ok"], result)
                    observation, = result["observations"]
                    self.assertEqual(observation["kind"], "uncertainty")
                    self.assertEqual(observation["method"], f"sherpa-onnx-{backend}")
                    self.assertEqual(observation["location"], {"stream": 0, "start_ms": 100, "end_ms": 700})
                    self.assertEqual(observation["value"], "Yerel aday.")
                    self.assertEqual(observation["uncertainty"],
                                     {"device": "cpu", "text": "unscored", "time": "requested_window"})
                    args = init.call_args.kwargs
                    self.assertEqual(args["provider"], "cpu")
                    self.assertEqual(args.get("model_type"), "nemo_transducer" if gain == 8 else None)
                    rate, received = stream.accept_waveform.call_args.args
                    self.assertEqual(rate, 16_000)
                    self.assertEqual(len(received), 9600)
                    self.assertAlmostEqual(float(received.max()), 0.25 * gain)
        self.assertEqual(init.call_count, 2)

    def test_cached_model_is_invalidated_by_tampered_artifact_or_link(self):
        from genesis_senses import _turkish_asr as asr

        folder, pins = self.artifacts()
        model_file = self.root / "model" / folder / pins["encoder"][0]
        stream = SimpleNamespace(accept_waveform=Mock(), result=SimpleNamespace(text=""))
        recognizer = SimpleNamespace(create_stream=lambda: stream, decode_stream=Mock())
        init = Mock(return_value=recognizer)
        runtime = SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_transducer=init))
        self.addCleanup(asr._load.cache_clear)
        with patch.dict(sys.modules, {"sherpa_onnx": runtime}), patch.object(asr, "version", return_value="1.13.8"), patch.dict(
            asr._MODELS, {"zipformer-rnnt": ("revision", folder, pins)}
        ):
            for _ in range(2):
                reply = self.call("zipformer-rnnt")
                self.assertTrue(reply["ok"], reply)
                self.assertEqual(reply["observations"], [])
            init.assert_called_once()
            original = model_file.read_bytes()
            model_file.write_bytes(b"X" * len(original))
            self.assertEqual(self.call("zipformer-rnnt")["error"]["code"], "unavailable")
            model_file.unlink()
            outside = self.root / "other.onnx"
            outside.write_bytes(original)
            model_file.symlink_to(outside)
            self.assertEqual(self.call("zipformer-rnnt")["error"]["code"], "unavailable")
        init.assert_called_once()

    def artifacts(self):
        folder = "test-export"
        root = self.root / "model" / folder
        root.mkdir(parents=True)
        pins = {}
        for role in ("encoder", "decoder", "joiner", "tokens"):
            filename = f"{role}.txt" if role == "tokens" else f"{role}.int8.onnx"
            content = role.encode("ascii")
            (root / filename).write_bytes(content)
            pins[role] = (filename, len(content), sha256(content).hexdigest())
        return folder, pins


if __name__ == "__main__":
    unittest.main()
