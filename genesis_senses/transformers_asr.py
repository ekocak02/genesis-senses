"""Local-only Transformers speech recognition with explicit device selection."""

from contextlib import nullcontext
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re

from .errors import SensesError


_RATE = 16_000
_MAX_SAMPLES = _RATE * 120
_COHERE = "cohere_asr_v2"
_LOCAL = {"local_files_only": True, "trust_remote_code": False, "token": False}
_GENERATION = {"num_beams", "max_new_tokens"}
_OPTIONS = _GENERATION | {"dtype", "transcript_mode"}
_ASSET_SUFFIXES = {".json", ".jinja", ".safetensors", ".model", ".spm", ".tiktoken", ".txt", ".vocab", ".bpe"}
_RUNTIME_ERRORS = (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, OverflowError)


def _require(condition, code, message):
    if not condition:
        raise SensesError(code, message)


def _settings(config):
    _require(type(config) is dict and config.get("provider") == "transformers"
             and config.keys() <= {"provider", "model", "device", "options"},
             "invalid_request", "Invalid Transformers ASR configuration.")
    folder = config.get("model")
    _require(type(folder) is str and folder and "\x00" not in folder and Path(folder).is_absolute(),
             "invalid_request", "Transformers ASR requires an absolute local model directory.")
    options, device = config.get("options", {}), config.get("device", "cpu")
    _require(type(options) is dict and options.keys() <= _OPTIONS and device in ("cpu", "cuda"),
             "invalid_request", "Invalid Transformers ASR device or options.")
    dtype = options.get("dtype", "float16" if device == "cuda" else "float32")
    _require(dtype == "float32" or (dtype == "float16" and device == "cuda"),
             "invalid_request", "Use float32 on CPU or float16 or float32 on CUDA.")
    for key, maximum in (("num_beams", 8), ("max_new_tokens", 512)):
        _require(key not in options or (type(options[key]) is int and 1 <= options[key] <= maximum),
                 "invalid_request", "Transformers ASR generation options exceed supported limits.")
    _require(options.get("transcript_mode", "verbatim") in ("verbatim", "clean"),
             "invalid_request", "The transcript mode must be verbatim or clean.")
    return Path(folder), device, dtype, options


def _artifacts(folder):
    _require(folder.is_dir() and folder.resolve() == folder, "unavailable",
             "The local Transformers ASR model directory is unavailable.")
    _require((folder / "config.json").is_file() and not (folder / "adapter_config.json").exists(),
             "unavailable", "A standalone local Transformers ASR model is required.")
    _require((folder / "model.safetensors").is_file() or (folder / "model.safetensors.index.json").is_file(),
             "unavailable", "Local safetensors weights are required for Transformers ASR.")
    artifacts = {}
    for path in folder.rglob("*"):
        _require(not path.is_symlink(), "unavailable", "Transformers ASR requires materialized model files.")
        if path.suffix in _ASSET_SUFFIXES:
            _require(path.is_file(), "unavailable", "Invalid Transformers ASR model artifact.")
            artifacts[path.relative_to(folder).as_posix()] = path
    _require("config.json" in artifacts and "adapter_config.json" not in artifacts,
             "unavailable", "A standalone local Transformers ASR model is required.")
    index = artifacts.get("model.safetensors.index.json")
    if index is not None:
        weights = json.loads(index.read_bytes())["weight_map"]
        _require(type(weights) is dict and bool(weights) and all(
            type(name) is str and re.fullmatch(r"[\w.-]+\.safetensors", name) and name in artifacts
            for name in weights.values()
        ), "unavailable", "The local safetensors shard index is invalid.")
    _require("model.safetensors" in artifacts or index is not None, "unavailable",
             "Local safetensors weights are required for Transformers ASR.")
    digest = sha256()
    for name, path in sorted(artifacts.items()):
        with path.open("rb") as stream:
            digest.update(name.encode("utf-8") + b"\x00" + file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def _feature_rate(feature):
    _require(feature.sampling_rate == _RATE, "unsupported", "The Transformers ASR model must accept 16 kHz audio.")


def _loader(transformers, architecture, options):
    if type(architecture) in transformers.AutoModelForSpeechSeq2Seq._model_mapping:
        _require("transcript_mode" not in options or architecture.model_type == _COHERE, "invalid_request",
                 "A transcript mode applies only to native Cohere ASR v2.")
        return transformers.AutoModelForSpeechSeq2Seq, (
            "transformers-cohere-asr-v2" if architecture.model_type == _COHERE else "transformers-seq2seq")
    if type(architecture) in transformers.AutoModelForCTC._model_mapping:
        _require(not ((_GENERATION | {"transcript_mode"}) & options.keys()), "invalid_request",
                 "Generation options are unavailable for CTC models.")
        return transformers.AutoModelForCTC, "transformers-ctc"
    raise SensesError("unsupported", "The local model is not a supported native CTC or speech sequence-to-sequence model.")


def _cohere_decode(torch, processor, model, device, dtype, mode, generate, logits_processor):
    class ObserveNumerics(logits_processor):
        def __init__(self):
            self.valid = torch.ones((), dtype=torch.bool, device=device)

        def __call__(self, input_ids, scores):
            self.valid.logical_and_(torch.isfinite(scores.amax(dim=-1)).all())
            return scores

    def decode(samples, language):
        ready = processor.apply_transcription_request(audio=samples, language=language, transcript_mode=mode)
        chunks = ready["audio_chunk_index"]
        inputs = {name: tensor.to(device) for name, tensor in ready.items() if isinstance(tensor, torch.Tensor)}
        observer = ObserveNumerics()
        with torch.amp.autocast("cuda", dtype=torch.float16) if dtype == "float16" else nullcontext():
            tokens = model.generate(**inputs, **generate, return_dict_in_generate=False, logits_processor=[observer])
        _require(bool(observer.valid.item()), "unavailable", "The configured model produced invalid decoder scores.")
        return _cohere_text(processor, tokens.detach().cpu(), chunks, language)

    return decode


def _cohere_text(processor, tokens, chunks, language):
    # Native reassembly can require a base-model language token that a fine-tuning export replaces.
    if len(chunks) == 1 or language == "tr":
        parts = processor.batch_decode(tokens, skip_special_tokens=True)
        return " ".join(part.strip() for part in parts if part.strip())
    (text,) = processor.decode(tokens, audio_chunk_index=chunks, skip_special_tokens=True)
    return text


def _pipeline_decode(pipeline, name, model_type, generate, generation_config):
    def decode(samples, language):
        if name == "transformers-ctc":
            return pipeline(samples)["text"]
        arguments = generate
        if model_type == "whisper":
            arguments = dict(generate)
            multilingual = getattr(generation_config, "is_multilingual", None)
            if multilingual is not False and getattr(generation_config, "task_to_id", None):
                arguments["task"] = "transcribe"
            if language is not None:
                if multilingual is not False and getattr(generation_config, "lang_to_id", None):
                    arguments["language"] = language
                else:
                    _require(language == "en", "unsupported", "This Whisper model does not support a language override.")
        return pipeline(samples, generate_kwargs=arguments)["text"]

    return decode


class _Provider:
    def __init__(self, name, revision, torch, decode):
        self.name, self.revision = name, revision
        self._torch, self._decode = torch, decode

    def transcribe(self, samples, *, sample_rate, language):
        try:
            import numpy as np
        except ImportError:
            raise SensesError("unavailable", "NumPy is required for Transformers ASR.") from None
        _require(type(sample_rate) is int and sample_rate == _RATE and isinstance(samples, np.ndarray)
                 and samples.ndim == 1 and samples.dtype == np.float32 and samples.flags.c_contiguous
                 and samples.size > 0, "invalid_request", "Transformers ASR requires contiguous mono float32 audio at 16 kHz.")
        _require(samples.size <= _MAX_SAMPLES, "limit", "The Transformers ASR window exceeds 120 seconds.")
        _require(np.isfinite(samples).all() and samples.min() >= -1 and samples.max() <= 1,
                 "invalid_request", "Transformers ASR audio samples must be finite and normalized.")
        _require(type(language) is str and (language == "auto" or re.fullmatch(r"[a-z]{2,3}", language)),
                 "invalid_request", "Invalid Transformers ASR language.")
        try:
            with self._torch.inference_mode():
                text = self._decode(samples, None if language == "auto" else language)
            _require(type(text) is str, "unavailable", "The local Transformers ASR model returned an invalid transcript.")
            return text.strip()
        except SensesError:
            raise
        except _RUNTIME_ERRORS:
            raise SensesError("unavailable", "Transcription failed on the configured Transformers ASR device.") from None


def create(config):
    """Initialize a native ASR provider from a caller-selected local checkpoint."""
    folder, device, dtype, options = _settings(config)
    try:
        digest = _artifacts(folder)
        import torch
        import transformers

        _require(device == "cpu" or torch.cuda.is_available(), "unavailable",
                 "CUDA is unavailable for the configured Transformers ASR model.")
        target = "cuda:0" if device == "cuda" else "cpu"
        path = str(folder)
        architecture = transformers.AutoConfig.from_pretrained(path, **_LOCAL)
        loader, name = _loader(transformers, architecture, options)
        if architecture.model_type == _COHERE:
            processor = transformers.AutoProcessor.from_pretrained(path, **_LOCAL)
            _feature_rate(processor.feature_extractor)
        else:
            feature = transformers.AutoFeatureExtractor.from_pretrained(path, **_LOCAL)
            _feature_rate(feature)
            tokenizer = transformers.AutoTokenizer.from_pretrained(path, **_LOCAL)
        model = loader.from_pretrained(path, config=architecture, dtype=getattr(torch, dtype),
                                       use_kernels=False, use_safetensors=True, **_LOCAL).to(target).eval()
        _require(model.device.type == device and (device != "cuda" or model.device.index == 0), "unavailable",
                 "The Transformers ASR model did not initialize on the configured device.")
        generate = {} if name == "transformers-ctc" else {
            "num_beams": options.get("num_beams", 1), "max_new_tokens": options.get("max_new_tokens", 256),
            "do_sample": False,
        }
        mode = options.get("transcript_mode", "verbatim") if architecture.model_type == _COHERE else None
        if architecture.model_type == _COHERE:
            decode = _cohere_decode(torch, processor, model, target, dtype, mode, generate, transformers.LogitsProcessor)
        else:
            pipeline = transformers.AutomaticSpeechRecognitionPipeline(model=model, tokenizer=tokenizer,
                                                                        feature_extractor=feature, device=target)
            decode = _pipeline_decode(pipeline, name, architecture.model_type, generate,
                                      getattr(model, "generation_config", None))
        configuration = json.dumps([digest, name, architecture.model_type, device, dtype, generate, mode], sort_keys=True)
        revision = sha256(configuration.encode("utf-8")).hexdigest()[:16]
        return _Provider(name, f"{transformers.__version__}+{revision}", torch, decode)
    except SensesError:
        raise
    except _RUNTIME_ERRORS:
        raise SensesError("unavailable", "The local Transformers ASR model could not be initialized.") from None
