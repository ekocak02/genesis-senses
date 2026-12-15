from contextlib import nullcontext
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from genesis_senses import transformers_asr
from genesis_senses.errors import SensesError


class TransformersASRTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root / "config.json").write_text("{}")
        (self.root / "model.safetensors").write_bytes(b"test weights")
        self.config = {"provider": "transformers", "model": str(self.root), "device": "cpu"}
        self.torch = SimpleNamespace(
            cuda=SimpleNamespace(is_available=Mock(return_value=False)), float32="float32", float16="float16",
            inference_mode=nullcontext,
        )
        self.model = Mock(device=SimpleNamespace(type="cpu", index=None))
        self.model.to.return_value = self.model
        self.model.eval.return_value = self.model
        self.model_class = type("NativeCTCConfig", (), {})
        self.architecture = self.model_class()
        self.architecture.model_type = "wav2vec2"
        self.pipeline = Mock(return_value={"text": " speech "})
        self.transformers = SimpleNamespace(
            __version__="5.27.1",
            AutoConfig=SimpleNamespace(from_pretrained=Mock(return_value=self.architecture)),
            AutoModelForCTC=SimpleNamespace(_model_mapping={self.model_class: self.model},
                                            from_pretrained=Mock(return_value=self.model)),
            AutoModelForSpeechSeq2Seq=SimpleNamespace(_model_mapping={}, from_pretrained=Mock(return_value=self.model)),
            AutoTokenizer=SimpleNamespace(from_pretrained=Mock()),
            AutoFeatureExtractor=SimpleNamespace(from_pretrained=Mock(return_value=SimpleNamespace(sampling_rate=16000))),
            AutomaticSpeechRecognitionPipeline=Mock(return_value=self.pipeline),
        )
        self.numpy = SimpleNamespace(ndarray=MockSamples, float32="float32", isfinite=lambda _: Boolean(True))
        modules = patch.dict(sys.modules, {"torch": self.torch, "transformers": self.transformers, "numpy": self.numpy})
        modules.start()
        self.addCleanup(modules.stop)

    def test_ctc_uses_local_native_safetensors_and_only_forwards_waveform(self):
        adapter = transformers_asr.create(self.config)
        self.assertEqual(adapter.name, "transformers-ctc")
        self.assertRegex(adapter.revision, r"^5\.27\.1\+[0-9a-f]{16}$")
        samples = MockSamples()
        self.assertEqual(adapter.transcribe(samples, sample_rate=16000, language="tr"), "speech")
        self.pipeline.assert_called_once_with(samples)
        self.model.to.assert_called_once_with("cpu")
        load = self.transformers.AutoModelForCTC.from_pretrained.call_args
        self.assertEqual(load.args, (str(self.root),))
        self.assertIs(load.kwargs["use_safetensors"], True)
        self.assertIs(load.kwargs["use_kernels"], False)
        for function in (self.transformers.AutoConfig.from_pretrained, self.transformers.AutoTokenizer.from_pretrained,
                         self.transformers.AutoFeatureExtractor.from_pretrained, self.transformers.AutoModelForCTC.from_pretrained):
            self.assertIs(function.call_args.kwargs["local_files_only"], True)
            self.assertIs(function.call_args.kwargs["trust_remote_code"], False)

    def test_sequence_to_sequence_uses_bounded_generation_and_whisper_language(self):
        self.transformers.AutoModelForSpeechSeq2Seq._model_mapping[self.model_class] = self.model
        self.architecture.model_type = "whisper"
        self.model.generation_config = SimpleNamespace(
            is_multilingual=True, lang_to_id={"<|tr|>": 2}, task_to_id={"transcribe": 3})
        adapter = transformers_asr.create(self.config | {"options": {"num_beams": 4, "max_new_tokens": 10}})
        self.assertEqual(adapter.name, "transformers-seq2seq")
        self.assertNotEqual(adapter.revision, transformers_asr.create(self.config | {"options": {"num_beams": 2}}).revision)
        default = transformers_asr.create(self.config).revision
        self.assertEqual(default, transformers_asr.create(
            self.config | {"options": {"num_beams": 1, "dtype": "float32", "max_new_tokens": 256}},
        ).revision)
        samples = MockSamples()
        adapter.transcribe(samples, sample_rate=16000, language="tr")
        self.pipeline.assert_called_once_with(
            samples, generate_kwargs={"num_beams": 4, "max_new_tokens": 10, "do_sample": False,
                                      "task": "transcribe", "language": "tr"},
        )

    def test_english_whisper_does_not_receive_unsupported_multilingual_controls(self):
        self.transformers.AutoModelForSpeechSeq2Seq._model_mapping[self.model_class] = self.model
        self.architecture.model_type = "whisper"
        self.model.generation_config = SimpleNamespace(is_multilingual=False)
        adapter = transformers_asr.create(self.config)
        samples = MockSamples()
        self.assertEqual(adapter.transcribe(samples, sample_rate=16000, language="en"), "speech")
        self.pipeline.assert_called_once_with(
            samples, generate_kwargs={"num_beams": 1, "max_new_tokens": 256, "do_sample": False})
        with self.assertRaises(SensesError) as error:
            adapter.transcribe(samples, sample_rate=16000, language="tr")
        self.assertEqual(error.exception.code, "unsupported")

    def test_cohere_turkish_fine_tune_uses_batch_decode_without_base_language_token(self):
        processor = Mock()
        processor.batch_decode.return_value = [" bir ", " iki "]
        tokens = object()
        self.assertEqual(transformers_asr._cohere_text(processor, tokens, [(0, 0), (0, 1)], "tr"), "bir iki")
        processor.batch_decode.assert_called_once_with(tokens, skip_special_tokens=True)
        processor.decode.assert_not_called()

    def test_cuda_is_explicit_and_has_no_cpu_fallback(self):
        with self.assertRaises(SensesError) as error:
            transformers_asr.create(self.config | {"device": "cuda"})
        self.assertEqual(error.exception.code, "unavailable")
        self.transformers.AutoModelForCTC.from_pretrained.assert_not_called()
        self.torch.cuda.is_available.return_value = True
        with self.assertRaises(SensesError) as error:
            transformers_asr.create(self.config | {"device": "cuda"})
        self.assertEqual(error.exception.code, "unavailable")
        self.model.to.assert_called_once_with("cuda:0")

    def test_rejects_nonlocal_missing_unsafe_and_incompatible_settings(self):
        for changes in ({"model": "owner/model"}, {"model": "https://example.com/model"},
                        {"options": {"trust_remote_code": True}}, {"options": {"num_beams": True}},
                        {"options": {"dtype": "float16"}}, {"options": {"transcript_mode": "clean"}}):
            with self.subTest(changes=changes), self.assertRaises(SensesError):
                transformers_asr.create(self.config | changes)
        (self.root / "model.safetensors").rename(self.root / "pytorch_model.bin")
        with self.assertRaises(SensesError) as error:
            transformers_asr.create(self.config)
        self.assertEqual(error.exception.code, "unavailable")
        self.transformers.AutoModelForCTC.from_pretrained.assert_not_called()

    def test_shards_must_remain_in_model_directory(self):
        index = self.root / "model.safetensors.index.json"
        (self.root / "model.safetensors").unlink()
        for relative in ("../outside.safetensors", "/outside.safetensors", "missing.safetensors"):
            index.write_text('{"weight_map": {"parameter": "' + relative + '"}}')
            with self.subTest(relative=relative), self.assertRaises(SensesError):
                transformers_asr.create(self.config)
        index.write_text('{"weight_map": {"parameter": "part.safetensors"}}')
        (self.root / "part.safetensors").write_bytes(b"local shard")
        self.assertEqual(transformers_asr.create(self.config).name, "transformers-ctc")

    def test_audio_contract_and_revision_change(self):
        first = transformers_asr.create(self.config)
        (self.root / "model.safetensors").write_bytes(b"other local weights")
        second = transformers_asr.create(self.config)
        self.assertNotEqual(first.revision, second.revision)
        for samples, rate in (([], 16000), (MockSamples(), 44100), (MockSamples(0), 16000),
                              (MockSamples(16000 * 120 + 1), 16000)):
            with self.subTest(rate=rate), self.assertRaises(SensesError):
                first.transcribe(samples, sample_rate=rate, language="auto")
        self.pipeline.assert_not_called()


class Boolean:
    def __init__(self, value):
        self.value = value

    def all(self):
        return self.value


class MockSamples:
    ndim, dtype = 1, "float32"
    flags = SimpleNamespace(c_contiguous=True)

    def __init__(self, size=100):
        self.size = size

    def min(self):
        return -0.1

    def max(self):
        return 0.1


if __name__ == "__main__":
    unittest.main()
