"""Local, bounded media decoding, timestamped speech, and sparse video evidence."""

from contextlib import contextmanager
from functools import lru_cache
from hashlib import file_digest
from importlib.metadata import version
import io
import math
from numbers import Real
from pathlib import Path
import re

from .errors import SensesError


_FORMATS = {
    ".wav": "wav", ".mp3": "mp3", ".m4a": "mov", ".flac": "flac", ".ogg": "ogg",
    ".mp4": "mov", ".mov": "mov", ".mkv": "matroska", ".webm": "matroska",
}
_SUBTITLES = {".srt", ".vtt"}
SUFFIXES = (*_FORMATS, *sorted(_SUBTITLES))
_KINDS = {"tracks", "scene", "ocr", "subtitle", "transcript", "audio_activity"}
_SELECTORS = {"kind", "start_ms", "end_ms", "frame_ms", "stream"}
_OPTIONS = {"strategy", "sample_ms", "limit", "language", "ocr_languages"}
_MAX_SOURCE = 64 * 1024 * 1024
_MAX_SPAN = 24 * 60 * 60 * 1000
_MAX_AUDIO = 120_000
_MAX_DIMENSION = 4096
_MAX_SEEK_FRAMES = 4096
_RATE = 16_000
_TIMESTAMP = re.compile(r"(?:(\d{2,}):)?([0-5]\d):([0-5]\d)[,.](\d{3})")
_ASR_MINIMUM = {"average_log_probability": -0.55, "minimum_word_probability": 0.35,
                "mean_word_probability": 0.65}
_ASR_MAXIMUM = {"no_speech_probability": 0.25, "compression_ratio": 2.4}


def _require(condition, code, message):
    if not condition:
        raise SensesError(code, message)


def _number(value, low, high, name):
    _require(type(value) is int and low <= value <= high, "invalid_request", f"Invalid {name}.")
    return value


def _observation(kind, method, location, value, *, revision="1", limitations=(), **metadata):
    return {"kind": kind, "method": method, "method_version": revision, "location": location,
            "value": value, "limitations": list(limitations), **metadata}


def _deny_open(_url, _flags, _options):
    raise OSError("Nested media I/O is denied")


@contextmanager
def _open(content, suffix):
    try:
        import av
    except ImportError:
        raise SensesError("unavailable", "PyAV is required for this media format.") from None
    options = {"protocol_whitelist": "pipe", "probesize": "1048576", "analyzeduration": "4000000"}
    if _FORMATS[suffix] == "mov":
        options.update(enable_drefs="0", use_absolute_path="0")
    try:
        with av.open(io.BytesIO(content), format=_FORMATS[suffix], options=options, io_open=_deny_open) as container:
            yield container
    except SensesError:
        raise
    except (av.FFmpegError, OSError, ValueError, OverflowError):
        raise SensesError("invalid_source", "Media bytes could not be decoded within the reader's bounds.") from None


def _pyav_version():
    return version("av")


def _numpy():
    try:
        import numpy
    except ImportError:
        raise SensesError("unavailable", "NumPy is required for sampled media processing.") from None
    return numpy


def _origin(container):
    return (container.start_time or 0) / 1000


def _duration(container):
    if container.duration is not None:
        return max(0, round(container.duration / 1000))
    end_times = [round(((stream.start_time or 0) + stream.duration) * float(stream.time_base) * 1000 - _origin(container))
                 for stream in container.streams if stream.duration is not None and stream.time_base is not None]
    return max(end_times, default=None)


def _track(container, kind, selected=None, *, required=True):
    tracks = [track for track in container.streams if track.type == kind and (selected is None or track.index == selected)]
    _require(tracks or not required, "not_found", f"No matching {kind} track.")
    return tracks[0] if tracks else None


def _track_summary(container):
    tracks = [dict(index=track.index, type=track.type, codec=track.codec_context.name
                   if track.codec_context is not None else None) for track in container.streams]
    return [_observation("measurement", "pyav-tracks", {}, {"duration_ms": _duration(container), "tracks": tracks},
                         revision=_pyav_version(), limitations=("Container timestamps and stream metadata.",))]


def _window(selector, duration):
    start = selector.get("start_ms", 0)
    end = selector.get("end_ms", duration)
    _require(end is not None, "invalid_request", "Select end_ms when the duration is unknown.")
    _require(start < end <= _MAX_SPAN, "invalid_request", "Select a valid half-open time interval.")
    _require(duration is None or end <= duration, "invalid_request", "The interval exceeds the media duration.")
    return start, end


def _seek(container, stream, start):
    _require(stream.time_base is not None, "unsupported", "The stream has no seekable time base.")
    offset = math.floor((start + _origin(container)) / (1000 * float(stream.time_base)))
    container.seek(offset, stream=stream, backward=True, any_frame=False)


def _time(container, pts, base):
    return None if pts is None or base is None else round(pts * float(base) * 1000 - _origin(container))


def _timed_loc(start, end, stream=None):
    location = {"start_ms": start, "end_ms": end}
    if stream is not None:
        location["stream"] = stream
    return location


def _timestamp(raw):
    match = _TIMESTAMP.fullmatch(raw)
    _require(match is not None, "invalid_source", "Malformed subtitle timecode.")
    h, m, s, ms = (int(value or 0) for value in match.groups())
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def _text_cues(content, suffix):
    try:
        text = content.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError:
        raise SensesError("invalid_source", "Subtitle files must be UTF-8.") from None
    if suffix == ".vtt":
        _require(re.match(r"^WEBVTT(?:[ \t][^\n]*)?(?:\n|$)", text), "invalid_source", "Missing WebVTT header.")
    for block in re.split(r"\n[ \t]*\n", text.strip()):
        lines = block.strip("\n").splitlines()
        if not lines or (suffix == ".vtt" and lines[0].split(maxsplit=1)[0] in ("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        if "-->" not in lines[0] and len(lines) > 1:
            lines = lines[1:]
        pair = lines[0].split("-->")
        _require(len(pair) == 2 and pair[1].split(), "invalid_source", "Malformed subtitle cue.")
        start, end = _timestamp(pair[0].strip()), _timestamp(pair[1].split()[0])
        value = "\n".join(lines[1:]).strip()
        _require(start < end <= _MAX_SPAN and value, "invalid_source", "Malformed subtitle cue interval or text.")
        yield start, end, value


def _sub_text(item):
    def decoded(value):
        return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value or "")

    value = decoded(getattr(item, "text", None)) or decoded(getattr(item, "dialogue", None))
    if not value:
        value = decoded(getattr(item, "ass", None)).split(",", 8)[-1]
    return re.sub(r"\{\\[^}]*\}", "", value).replace(r"\N", "\n").strip()


def _embedded(container, stream, *, start=0, end=_MAX_SPAN):
    for attempt, packet in enumerate(container.demux(stream)):
        _require(attempt < 12_000, "limit", "Too many subtitle packets; select a shorter interval.")
        here = _time(container, packet.pts, packet.time_base)
        if here is None:
            continue
        if here >= end:
            break
        if packet.duration:
            span = round(packet.duration * float(packet.time_base) * 1000)
        elif (stream.frames == 1 and stream.duration and
              _time(container, stream.start_time, stream.time_base) == here):
            # Some MP4 muxers declare only the track extent for its single cue.
            span = round(stream.duration * float(stream.time_base) * 1000)
        else:
            continue
        stop = here + span
        if stop <= start:
            continue
        parts = []
        for item in packet.decode():
            parts.extend(_sub_text(rect) for rect in getattr(item, "rects", (item,)))
        value = "\n".join(part for part in parts if part)
        if value and stop > max(0, here):
            yield max(0, here), stop, value


def _subtitle_rows(cues, start, end, limit, stream=None):
    rows = []
    for begin, stop, value in cues:
        if stop <= start or begin >= end:
            continue
        method = "pyav-subtitle" if stream is not None else "text-subtitle"
        rows.append(_observation("extraction", method, _timed_loc(begin, stop, stream), value,
                                 revision=_pyav_version() if stream is not None else "1",
                                 limitations=("Authored subtitle text may differ from the speech.",)))
        if len(rows) >= limit:
            break
    return rows


def _audio_samples(container, stream, start, end):
    import av

    np = _numpy()
    _require(end - start <= _MAX_AUDIO, "limit", "Select no more than 120 seconds of audio.")
    if start:
        _seek(container, stream, max(0, start - 1000))
    frames = iter(container.decode(stream))
    output = np.zeros((end - start) * _RATE // 1000, dtype=np.float32)
    resampler = av.AudioResampler(format="s16", layout="mono", rate=_RATE)
    copied = 0
    baseline = start * _RATE // 1000
    previous = 0

    def place(frame):
        nonlocal copied, previous
        clock = None if frame.pts is None else frame.pts * float(frame.time_base) * 1000 - _origin(container)
        offset = previous if clock is None else round(clock * _RATE / 1000)
        pcm = frame.to_ndarray()[0]
        previous = offset + len(pcm)
        a, b = max(0, baseline - offset), min(len(pcm), baseline + len(output) - offset)
        if a < b:
            output[offset + a - baseline:offset + b - baseline] = pcm[a:b] / 32768
            copied += b - a

    for index, frame in enumerate(frames):
        _require(index < 30_000, "limit", "Audio decode exceeded the bounded window.")
        here = _time(container, frame.pts, frame.time_base)
        if here is not None and here > end + 50:
            break
        for converted in resampler.resample(frame):
            place(converted)
    for converted in resampler.resample(None):
        place(converted)
    _require(copied, "not_found", "No decoded audio appears in the selected interval.")
    return output


def _activities(samples, start, end):
    np = _numpy()
    window = _RATE // 10
    begin = None
    for index in range(0, len(samples), window):
        chunk = samples[index:index + window]
        here = start + 1000 * index // _RATE
        active = float(np.sqrt(np.mean(chunk ** 2))) >= 0.012
        if active and begin is None:
            begin = here
        if not active and begin is not None:
            yield begin, here
            begin = None
    if begin is not None:
        yield begin, end


def _resource(path):
    required = ("config.json", "model.bin", "tokenizer.json")
    _require(type(path) is str and Path(path).is_absolute(), "unavailable", "Configure a local ASR model directory.")
    directory = Path(path)
    _require(directory.is_dir() and all((directory / name).is_file() for name in required), "unavailable",
             "The local ASR model directory is incomplete.")
    return tuple((directory / name).stat().st_mtime_ns for name in required)


@lru_cache(maxsize=2)
def _model(path, device, threads, files):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise SensesError("unavailable", "faster-whisper is required for transcription.") from None
    try:
        with (Path(path) / "model.bin").open("rb") as model_file:
            digest = file_digest(model_file, "sha256").hexdigest()
        instance = WhisperModel(path, device=device, compute_type="int8" if device == "cpu" else "float16",
                                cpu_threads=threads, local_files_only=True)
    except (OSError, RuntimeError, ValueError):
        raise SensesError("unavailable", f"The local {device} ASR model could not be initialized.") from None
    return instance, f"{version('faster-whisper')}+{digest[:16]}"


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) else None


def _asr_quality(segment, device):
    words = [_finite(word.probability) for word in (segment.words or ())]
    valid_words = words and all(value is not None and 0 <= value <= 1 for value in words)
    metrics = {"average_log_probability": _finite(segment.avg_logprob),
               "no_speech_probability": _finite(segment.no_speech_prob),
               "compression_ratio": _finite(segment.compression_ratio),
               "minimum_word_probability": min(words) if valid_words else None,
               "mean_word_probability": sum(words) / len(words) if valid_words else None}
    reliable = (all(metrics[key] is not None and metrics[key] >= minimum for key, minimum in _ASR_MINIMUM.items())
                and all(metrics[key] is not None and 0 <= metrics[key] <= maximum for key, maximum in _ASR_MAXIMUM.items()))
    return reliable, {"device": device, "scores": {key: round(value, 4) if value is not None else None
                                                   for key, value in metrics.items()},
                      "required_minimum": dict(_ASR_MINIMUM), "required_maximum": dict(_ASR_MAXIMUM)}


def _transcribe(samples, start, end, stream, options, settings, limit):
    path = settings.get("asr_model")
    files = _resource(path)
    device, threads = settings.get("asr_device", "cpu"), settings.get("asr_threads", 4)
    _require(device in ("cpu", "cuda") and type(threads) is int and 1 <= threads <= 32,
             "invalid_request", "Invalid local ASR settings.")
    model, revision = _model(path, device, threads, files)
    language = options.get("language", "auto")
    rows = []
    try:
        segments, _ = model.transcribe(samples, language=None if language == "auto" else language,
                                       task="transcribe", temperature=0, beam_size=3, vad_filter=True,
                                       condition_on_previous_text=False, word_timestamps=True)
        for segment in segments:
            lower, upper = max(start, start + round(segment.start * 1000)), min(end, start + round(segment.end * 1000))
            value = segment.text.strip()
            if lower >= upper or not value:
                continue
            reliable, uncertainty = _asr_quality(segment, device)
            limitations = ("Automatic speech recognition; text may be wrong.", "Segment timestamps are estimates.",
                           "Decoder scores and quality thresholds are not calibrated confidence.")
            if not reliable:
                limitations += ("Candidate text did not pass the ASR quality thresholds.",)
            rows.append(_observation("extraction" if reliable else "uncertainty", f"faster-whisper-{device}",
                                     _timed_loc(lower, upper, stream), value, revision=revision,
                                     limitations=limitations, uncertainty=uncertainty))
            if len(rows) >= limit:
                break
    except (OSError, RuntimeError, ValueError, OverflowError):
        raise SensesError("unavailable", f"Transcription failed on the configured {device} device.") from None
    return rows


def _grid(start, end, step, limit):
    return tuple(range(start, end, max(step, math.ceil((end - start) / limit))))


def _frame(container, stream, point):
    width, height = stream.codec_context.width, stream.codec_context.height
    _require(0 < width <= _MAX_DIMENSION and 0 < height <= _MAX_DIMENSION, "limit", "Video dimensions exceed reader bounds.")
    _seek(container, stream, point)
    for index, frame in enumerate(container.decode(stream)):
        _require(index < _MAX_SEEK_FRAMES, "limit", "Too many frames between the seek point and target.")
        timestamp = _time(container, frame.pts, frame.time_base)
        if timestamp is not None and timestamp >= point:
            return timestamp, frame
    return None


def _landmarks(container, stream, start, end, options, cues):
    np = _numpy()
    strategy = options.get("strategy", "C")
    step = options.get("sample_ms", 5000 if strategy == "A" else 500)
    grid = _grid(start, end, step, 128)
    points = sorted(set(grid) | set(cues))[:256]
    previous, last_time = None, -1
    pending = None
    for point in points:
        found = _frame(container, stream, point)
        if found is None or not last_time <= found[0] < end:
            continue
        timestamp, frame = found
        if timestamp == last_time:
            pending[2].extend(cue for cue in cues.get(point, ()) if cue not in pending[2])
            continue
        if pending is not None and pending[2]:
            yield pending
        last_time = timestamp
        triggers = list(cues.get(point, ()))
        if strategy == "A":
            triggers.append("sample")
        else:
            image = frame.reformat(width=32, height=32, format="rgb24").to_ndarray().astype(np.int16)
            if previous is None:
                triggers.append("sample")
            else:
                pixels = np.abs(image - previous) / 255
                if float(pixels.mean()) >= 0.12:
                    triggers.append("scene_change")
                elif strategy == "C" and float(pixels.reshape(4, 8, 4, 8, 3).mean(axis=(1, 3, 4)).max()) >= 0.08:
                    triggers.append("localized_visual_change")
            previous = image
        pending = (timestamp, frame, triggers)
    if pending is not None and pending[2]:
        yield pending


def _cues(content, suffix, start, end):
    cues = {}
    with _open(content, suffix) as container:
        subtitle = _track(container, "subtitle", required=False)
        if subtitle is not None:
            for index, (stamp, _, _) in enumerate(_embedded(container, subtitle, start=start, end=end)):
                if index >= 32:
                    break
                if start <= stamp < end:
                    cues.setdefault(stamp, []).append("subtitle_start")
    if end - start <= _MAX_AUDIO:
        with _open(content, suffix) as container:
            stream = _track(container, "audio", required=False)
            if stream is not None:
                try:
                    samples = _audio_samples(container, stream, start, end)
                except SensesError as error:
                    if error.code != "not_found":
                        raise
                else:
                    for index, (stamp, _) in enumerate(_activities(samples, start, end)):
                        if index >= 32:
                            break
                        cues.setdefault(stamp, []).append("audio_activity")
    return cues


def _ocr(frame, timestamp, stream, options, settings):
    try:
        from .vision import OCR_CONFIDENCE, ocr_image
    except ImportError:
        raise SensesError("unavailable", "The vision OCR provider is required for video OCR.") from None
    blob = io.BytesIO()
    try:
        frame.to_image().save(blob, format="PNG")
    except ImportError:
        raise SensesError("unavailable", "Pillow is required for video OCR.") from None
    language = tuple(options.get("ocr_languages", ("eng",)))
    lines = {}
    for token in ocr_image(blob.getvalue(), languages=language, settings=settings, psm=6):
        local = token["location"]
        lines.setdefault(local.get("line", 0), []).append(token)
    observations = []
    for line, tokens in lines.items():
        location = {"frame_ms": timestamp, "stream": stream, "line": line}
        boxes = [row["location"]["bbox"] for row in tokens if "bbox" in row["location"]]
        if boxes and len(boxes) == len(tokens):
            location["word_boxes"] = boxes
            location["box_unit"] = "px"
        scores = [row["uncertainty"]["confidence"] for row in tokens if "uncertainty" in row]
        confidence = {"device": "cpu", "minimum_word_confidence": min(scores) if scores else None,
                      "scale": [0, 100], "required_minimum_word_confidence": OCR_CONFIDENCE}
        kind = "uncertainty" if len(scores) != len(tokens) or any(row["kind"] == "uncertainty" for row in tokens) else "extraction"
        observations.append(_observation(kind, "video-ocr", location,
                                         " ".join(token["value"] for token in tokens),
                                         revision=tokens[0]["method_version"],
                                         limitations=("OCR text and frame selection may miss or misread text.",
                                                      "Recognition confidence is an engine score, not a probability."),
                                         uncertainty=confidence))
    return observations


def _video(content, suffix, container, selector, options, settings, start, end, limit, kind):
    stream = _track(container, "video", selector.get("stream"))
    frame_ms = selector.get("frame_ms")
    if frame_ms is not None:
        _require(start <= frame_ms < end, "invalid_request", "The frame lies outside the selected interval.")
        found = _frame(container, stream, frame_ms)
        _require(found is not None and found[0] < end, "not_found", "No frame appears at or after that time.")
        items = ((found[0], found[1], ["requested_frame"]),)
    else:
        cues = _cues(content, suffix, start, end) if options.get("strategy", "C") == "C" else {}
        items = _landmarks(container, stream, start, end, options, cues)
    rows = []
    for index, (stamp, frame, triggers) in enumerate(items):
        if kind == "scene":
            rows.append(_observation("measurement", "video-landmarks", {"frame_ms": stamp, "stream": stream.index},
                                     {"strategy": options.get("strategy", "C"), "cues": triggers}, revision=_pyav_version(),
                                     limitations=("Sparse samples approximate transitions. A visual cue is not text evidence.",)))
        else:
            rows.extend(_ocr(frame, stamp, stream.index, options, settings))
            if index >= 23:
                break
        if len(rows) >= limit:
            break
    return rows[:limit]


def read(content: bytes, suffix: str, *, mode: str, selector: dict, options: dict, settings: dict) -> list[dict]:
    """Read supplied bytes with bounded, explicit local media operations."""
    _require(type(content) is bytes and content and len(content) <= _MAX_SOURCE, "limit", "Invalid or oversized media input.")
    _require(suffix in SUFFIXES, "unsupported", "Unsupported media format.")
    _require(mode in ("discover", "inspect", "extract", "compare") and type(selector) is dict
             and type(options) is dict and type(settings) is dict and selector.keys() <= _SELECTORS
             and options.keys() <= _OPTIONS, "invalid_request", "Invalid media selector, options, or mode.")
    for field in ("start_ms", "end_ms", "frame_ms", "stream"):
        if field in selector:
            _number(selector[field], 0, _MAX_SPAN if field != "stream" else 255, field)
    if "kind" in selector:
        _require(type(selector["kind"]) is str and selector["kind"] in _KINDS, "invalid_request",
                 "Unsupported media selector kind.")
    limit = _number(options.get("limit", 64), 1, 128, "limit")
    _number(options.get("sample_ms", 500), 100, _MAX_SPAN, "sample_ms")
    strategy, language = options.get("strategy", "C"), options.get("language", "auto")
    _require(strategy in ("A", "B", "C") and type(language) is str
             and (language == "auto" or re.fullmatch(r"[a-z]{2,3}", language)), "invalid_request", "Invalid strategy or language.")
    languages = options.get("ocr_languages", ["eng"])
    _require(type(languages) is list and 1 <= len(languages) <= 4 and all(type(lang) is str
             and re.fullmatch(r"[a-z]{3}", lang) for lang in languages), "invalid_request", "Invalid OCR languages.")
    if suffix in _SUBTITLES:
        _require(selector.get("kind", "subtitle") == "subtitle" and not ({"stream", "frame_ms"} & selector.keys()),
                 "invalid_request", "Use subtitle and a time interval for a subtitle file.")
        start, end = _window(selector, _MAX_SPAN)
        return _subtitle_rows(_text_cues(content, suffix), start, end, limit)

    with _open(content, suffix) as container:
        video = _track(container, "video", required=False)
        kind = selector.get("kind", "tracks" if mode == "discover" else "scene" if video is not None else "transcript")
        _require("frame_ms" not in selector or kind in ("scene", "ocr"), "invalid_request",
                 "frame_ms applies only to scene and OCR operations.")
        if kind == "tracks":
            return _track_summary(container)
        start, end = _window(selector, _duration(container))
        selected = selector.get("stream")
        if kind == "subtitle":
            stream = _track(container, "subtitle", selected)
            return _subtitle_rows(_embedded(container, stream, start=start, end=end), start, end, limit, stream.index)
        if kind in ("scene", "ocr"):
            return _video(content, suffix, container, selector, options, settings, start, end, limit, kind)
        stream = _track(container, "audio", selected)
        if kind == "transcript":
            _resource(settings.get("asr_model"))
        samples = _audio_samples(container, stream, start, end)
        if kind == "transcript":
            return _transcribe(samples, start, end, stream.index, options, settings, limit)
        return [_observation("measurement", "audio-rms", _timed_loc(a, b, stream.index), {"active": True},
                             limitations=("RMS activity is not evidence of speech.",))
                for a, b in list(_activities(samples, start, end))[:limit]]
