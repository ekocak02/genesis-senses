# Audio and video

Install the `media` extra to enable PyAV decoding, sampled video, and local Whisper inference. Standalone UTF-8 SubRip and WebVTT only need the core package. Supported containers are WAV, MP3, M4A, FLAC, Ogg, MP4, MOV, Matroska, WebM, and AVI. A particular file may use a codec unavailable in the installed FFmpeg libraries. AVI uses the explicit local demuxer and the same nested I/O restrictions as the other media formats.

| Selector `kind` | Evidence returned |
| --- | --- |
| `tracks` | Container duration in milliseconds and stream indices, types, and codec names. This is the default for `discover` on containers. |
| `scene` | Frame presentation timestamps, selection cues, and dominant color measurements. |
| `ocr` | Located text lines from selected video frames, with pixel word boxes and recognition confidence when available. |
| `subtitle` | Authored text cues at their source intervals. Supports standalone SRT/VTT and text subtitle tracks embedded in supported containers. |
| `transcript` | Automatic speech recognition with time bounds from the selected backend. |
| `audio_activity` | RMS activity intervals and a frequency estimate when an interval contains one sustained dominant tone. |

`start_ms` and `end_ms` select a half-open interval relative to the media timeline. Omit them to inspect the available duration. `stream` selects a container stream index. `frame_ms` requests the first frame at or after the requested time and reports the actual decoded timestamp. Standalone subtitles have no stream or frame selector. Transcription and RMS inspection accept at most 120 seconds per call. Seek to the relevant interval in longer media.

```python
from genesis_senses import run

timeline = run("discover", {
    "source": {"id": "training", "path": "training.mp4"},
    "selector": {"kind": "subtitle"},
}, root="/path/to/authorized-media")

clip = run("extract", {
    "source": {"id": "meeting", "path": "meeting.mp3"},
    "selector": {"kind": "transcript", "start_ms": 0, "end_ms": 4000},
    "options": {"language": "tr"},
}, root="/path/to/authorized-media", settings={
    "asr_model": "/path/to/local/converted-whisper-model",
    "asr_device": "cpu",
})
```

The default speech path uses a local CTranslate2 Whisper model. Pass its materialized directory containing `config.json`, `model.bin`, and `tokenizer.json` through trusted settings, or use a `whisper` provider configuration. Preprovision those files independently. `asr_device` explicitly selects `cpu` or `cuda`, with CPU as the default. CUDA requires a compatible CTranslate2 build and NVIDIA libraries. A CUDA failure is reported on that device. `asr_threads` sets the CPU thread count, from 1 to 32. `options.language` accepts a model language code such as `tr`, or `auto` for language detection. The observation's method identifies the selected device. Check transcripts against the recording before quoting.

Each Whisper segment includes measured decoder scores and the applied thresholds. A candidate is classified as uncertainty if a required score is unavailable or falls outside the bounds. The minimum average log probability is −0.55, minimum word probability is 0.35, and minimum mean word probability is 0.65. The maximum no-speech score is 0.25 and maximum compression ratio is 2.4. These are local evidence thresholds. Passing them does not establish transcription accuracy or a calibrated probability.

## Optional Turkish CPU backends

The `turkish-asr` extra enables Sherpa ONNX 1.13.8 for two pinned Turkish models. Select `kulak-tdt` or `zipformer-rnnt` in a speech provider configuration, or set `asr_backend` and `asr_model` through trusted legacy settings. The model path is the absolute directory containing the export subdirectory.

| `asr_backend` | Pinned export subdirectory |
| --- | --- |
| `kulak-tdt` | `sherpa-onnx-tdt` from [ufakzeka-kulak at revision 886194b](https://huggingface.co/ufakai/ufakzeka-kulak/tree/886194bb06f71460169cd741e1fd8ed515fd9d1c/sherpa-onnx-tdt) |
| `zipformer-rnnt` | `offline-full-context` from [Turkish Zipformer at revision adc8d7e](https://huggingface.co/oayk/zipformer-asr-turkish-v1/tree/adc8d7e604ee6aabd96ee3d67d7f41332547f478/offline-full-context) |

Preprovision each selected export's `encoder.int8.onnx`, `decoder.int8.onnx`, `joiner.int8.onnx`, and `tokens.txt`. The provider checks SHA-256 and file size before initializing the recognizer. The extra installs the runtime. Model weights stay in the provided local directory, and recognition requires no network.

Use `kind: transcript`, `options.language: tr`, and a half-open interval enclosing one utterance, between 25 milliseconds and 30 seconds. These backends use `asr_device: cpu` and honor `asr_threads`. Without an explicit language they still decode Turkish. A nonempty candidate is an `uncertainty` observation with `uncertainty.text: unscored` and `uncertainty.time: requested_window`. Its time bounds describe the input window. It provides no individual word or speech-segment timestamps. An empty decode returns no observations. Review the recording before using the candidate as evidence.

## Other speech providers

The `transformers-asr` extra supports local models using supported standard Transformers architectures. A trusted Python caller can also supply a recognizer object. An installed plugin requires an explicit trust flag. The OpenAI-compatible adapter requires the separate network permission and sends the selected audio to its configured endpoint. These provider paths return unscored candidates at the requested window bounds. The evidence type is `uncertainty`. [Configuration, provider capabilities and trust boundaries](providers.md)

## Video OCR and signal measurements

Video OCR requires Pillow plus local Tesseract and separately installed language data. Use trusted `tesseract` and `tessdata` settings. `options.ocr_languages` selects a list such as `["tur", "eng"]`. Low-confidence OCR is reported as uncertainty. A detected visual change does not establish what its text says.

Scene observations measure the pixels of a 32 × 32 RGB copy of the decoded frame. The dominant group includes a median `rgb` triplet. A broad hue or neutral `color` label requires at least 60% of the pixels in one group. Below that threshold, `color` is null and the observation still provides the measured fraction and RGB. The label covers the frame as a whole and does not identify the color of an individual object.

An audio activity row supplies `frequency_hz` when analysis of the whole active interval supports an estimate. Audio is downmixed and resampled to 16 kHz. Each window, up to one second, must place at least 90% of its non-DC spectral power around one peak, and the peak must stay within one frequency bin across windows. The estimate covers 20–7000 Hz and requires at least 200 ms of activity. The output reports the minimum peak power fraction, frequency resolution, and variation between windows. Multiple or varying tones can leave only the RMS activity interval, and tones spaced more closely than the analysis resolution may combine.

## Sparse strategies

- `A` retains every sampled frame on a fixed grid. The default grid interval is five seconds.
- `B` retains the first sampled frame and substantial color changes. The default probe interval is 500 ms before the sampling cap is applied.
- `C` also considers localized visual changes, authored subtitle starts, and audio-activity starts on intervals up to 120 seconds. A localized visual change is a cue for inspection, which may or may not reveal text.

Choose the strategy with `options.strategy`. The default is `C`. With C, the reader considers every decoded frame in presentation order when stream metadata indicates no more than one frame per second, 16,384 frames, and 512 million decoded pixels. Decoding enforces those frame and pixel budgets. Scene observations label this route `scan: all_frames` and include the selected landmarks. `options.sample_ms` forces grid sampling and controls its spacing. The reader widens the grid when necessary to stay within 128 probes, with up to 64 extra subtitle or audio cues. `options.limit` bounds the returned observations from 1 to 128. A video OCR request checks up to 24 selected frames. Sparse scans may miss short events. Select a narrower window to inspect its scene boundaries and frame text more closely.

The media reader decodes authorized source bytes supplied by the engine with nested demuxer I/O disabled. Authorized inference uses only audio selected for the request. Live microphones, cameras and desktop sessions are outside the reader's source interface.
