"""Pinned local Turkish ASR exports for the optional Sherpa CPU runtime."""

from functools import lru_cache
from hashlib import file_digest
from importlib.metadata import version
from pathlib import Path
from stat import S_ISREG

from .errors import SensesError


_RUNTIME = "1.13.8"
_RATE = 16_000
_MAX_MS = 30_000
_MODELS = {
    "kulak-tdt": ("886194bb06f71460169cd741e1fd8ed515fd9d1c", "sherpa-onnx-tdt", {
        "encoder": ("encoder.int8.onnx", 37_776_818,
                    "8b19aa33674fc55ef6a37f01569be19e1b7fed5057ec1bea483c19d3ef07e4ea"),
        "decoder": ("decoder.int8.onnx", 3_955_864,
                    "ef9ae1cc76112970f959da1351b702436ace8a3c94e7631952ba54cb4c806919"),
        "joiner": ("joiner.int8.onnx", 1_247_562,
                   "526499204410eb962dac609aed2140dbeff8d5f7e98037c187d735031ef80664"),
        "tokens": ("tokens.txt", 10_138,
                   "af3092629f214e420ee9a4b563663227cd1998cdd23e1a08a41d489142499c03"),
    }),
    "zipformer-rnnt": ("adc8d7e604ee6aabd96ee3d67d7f41332547f478", "offline-full-context", {
        "encoder": ("encoder.int8.onnx", 28_150_751,
                    "f997550f7db7da936efdb636d4de8f698dde94673541bfc00d582799276d1646"),
        "decoder": ("decoder.int8.onnx", 278_030,
                    "f856a1dc35983cb9090d7f1db9b39c1d38e8ff0b5838f37f6d1f05975c8f8e1d"),
        "joiner": ("joiner.int8.onnx", 163_417,
                   "560df254116a1c614c427626774ef66d6bb3fbda3eaa0d3d602ce3eae3a04980"),
        "tokens": ("tokens.txt", 5_739,
                   "d76b4d3fed0e7a6cd9f3d1f294a86dd8e1eb0fdc92454577d3d8b9ca30a01557"),
    }),
}


def validate(backend, *, device, language, threads, duration_ms):
    if type(backend) is not str or backend not in _MODELS:
        raise SensesError("invalid_request", "Unsupported ASR backend.")
    if device != "cpu" or language not in ("auto", "tr") or type(threads) is not int or not 1 <= threads <= 32:
        raise SensesError("invalid_request", "Select Turkish audio and a valid CPU setting for this ASR backend.")
    if not 25 <= duration_ms <= _MAX_MS:
        raise SensesError("limit", "Select a single Turkish utterance from 25 milliseconds up to 30 seconds.")


def _snapshot(files):
    observed = []
    try:
        for _, path, size, _ in files:
            metadata = path.stat(follow_symlinks=False)
            if not S_ISREG(metadata.st_mode) or metadata.st_size != size or path.resolve(strict=True) != path:
                raise OSError("Unexpected artifact type, size, or path")
            observed.append((metadata.st_dev, metadata.st_ino, metadata.st_ctime_ns, metadata.st_mtime_ns))
    except (OSError, RuntimeError, ValueError):
        raise SensesError("unavailable", "The pinned local Turkish ASR files are missing or invalid.") from None
    return tuple(observed)


@lru_cache(maxsize=2)
def _load(backend, threads, files, snapshot):
    try:
        if _snapshot(files) != snapshot:
            raise ValueError("Model files changed before loading")
        for _, path, _, digest in files:
            with path.open("rb") as source:
                if file_digest(source, "sha256").hexdigest() != digest:
                    raise ValueError("Model SHA-256 differs from the expected release")
        if _snapshot(files) != snapshot:
            raise ValueError("Model files changed during verification")
        if any(version(package) != _RUNTIME for package in ("sherpa-onnx", "sherpa-onnx-core")):
            raise ImportError("Unsupported Sherpa runtime")
        from sherpa_onnx import OfflineRecognizer

        arguments = {role: str(path) for role, path, _, _ in files}
        if backend == "kulak-tdt":
            arguments["model_type"] = "nemo_transducer"
        model = OfflineRecognizer.from_transducer(**arguments, num_threads=threads, sample_rate=_RATE,
                                                   feature_dim=80, provider="cpu", decoding_method="greedy_search")
        if _snapshot(files) != snapshot:
            raise ValueError("Model files changed during loading")
        return model
    except (ImportError, OSError, RuntimeError, ValueError):
        raise SensesError("unavailable", "The pinned Turkish ASR model or Sherpa CPU runtime could not be loaded.") from None


def transcribe(samples, *, backend, model_dir, threads):
    if type(model_dir) is not str or not Path(model_dir).is_absolute():
        raise SensesError("unavailable", "Configure an absolute local model directory for Turkish ASR.")
    revision, export, pins = _MODELS[backend]
    folder = Path(model_dir) / export
    files = tuple((role, folder / filename, size, digest) for role, (filename, size, digest) in pins.items())
    model = _load(backend, threads, files, _snapshot(files))
    if backend == "kulak-tdt":
        # Match the model publisher's front end for the pinned Sherpa release.
        samples = samples * 8
    try:
        stream = model.create_stream()
        stream.accept_waveform(_RATE, samples)
        model.decode_stream(stream)
        return stream.result.text.strip(), f"{_RUNTIME}+{revision[:16]}"
    except (OSError, RuntimeError, ValueError):
        raise SensesError("unavailable", "The local Turkish ASR backend could not decode this interval.") from None
