# Speech providers

Senses 0.3.0 lets the host choose a recognizer for a media request with `selector.kind` set to `transcript`. File access and HTTPS source access still use the original authorization settings. Other media observations use their own selectors. The default speech path uses a preprovisioned local Whisper model supplied through trusted settings.

| Provider | Extra to install | Model and permission |
| --- | --- | --- |
| `whisper` | `media` | Local CTranslate2 Whisper directory |
| `kulak-tdt` or `zipformer-rnnt` | `turkish-asr` | Pinned local Turkish export on CPU |
| `transformers` | `transformers-asr` | Materialized local model with supported native code |
| `openai-compatible` | `audio` | Configured endpoint and explicit network permission |
| `plugin:NAME` | `audio` plus the separate provider package | Reviewed installed plugin and explicit code trust |

From the Senses checkout, install an extra in the environment you use to run the CLI. For example, `python -m pip install '.[transformers-asr]'` installs the Transformers runtime dependencies. Acquire the model weights separately and check their license and version. A provider config file can live in a separate application directory.

## Send a request

In that work directory, save this as `speech.json`. The example expects an authorized local file at `media/clip.wav`. The same source shape works for the other supported audio containers.

```json
{
  "source": {"id": "clip", "path": "clip.wav"},
  "selector": {"kind": "transcript", "start_ms": 0, "end_ms": 1000},
  "options": {"language": "tr"}
}
```

Use `--provider-config FILE` for a trusted JSON object with a `provider` name. Common optional fields are `model`, `device` and `options` as an object. The chosen adapter determines which fields are required. Supply `options.language` on the request to guide recognition. The default is `auto`. Provider permissions stay outside request JSON.

```sh
genesis-senses extract --root ./media --provider-config speech-provider.json < speech.json
```

The Python form loads the same files.

```python
import json
from pathlib import Path

from genesis_senses import run

request = json.loads(Path("speech.json").read_text(encoding="utf-8"))
config = json.loads(Path("speech-provider.json").read_text(encoding="utf-8"))
result = run("extract", request, root=Path("media"), provider_config=config)
if result["ok"]:
    for observation in result["observations"]:
        print(observation["kind"], observation["location"], observation["value"])
else:
    print(result["error"]["code"])
```

The example assumes a built-in local provider. For an installed plugin, add `--trust-provider-code` in the CLI or `trust_provider_code=True` in Python. For the OpenAI-compatible backend, add `--allow-provider-network` or `allow_provider_network=True`. Set only the permission required by the selected provider. Source URL permission only governs acquisition of the source. [Security boundaries](../SECURITY.md)

## Local providers

### Whisper and the pinned Turkish exports

To configure Whisper explicitly, save this as `speech-provider.json` and replace the path with your actual materialized directory.

```json
{
  "provider": "whisper",
  "model": "/opt/models/whisper-base",
  "device": "cpu",
  "options": {"threads": 4}
}
```

The built-in Whisper and Turkish routes require an absolute local `model` directory and accept `options.threads` from 1 to 32. `device` defaults to `cpu`. Whisper can also use `cuda`. The two Turkish exports require their pinned layout. [Model layouts, interval limits and evidence thresholds](media.md)

### Transformers

Install `transformers-asr` and prepare an absolute, resolved model directory with materialized files. The adapter supports native CTC and speech sequence-to-sequence models in the installed Transformers runtime, including local Whisper and native Cohere ASR v2 models with compatible processors. The model must accept 16 kHz audio and provide safetensors weights, either a single file or a supported shard index. The adapter loads standard packaged model implementations with repository code disabled. It uses the requested device and reports failure if that device is unavailable.

Save this as `speech-provider.json` after selecting a compatible local sequence-to-sequence model.

```json
{
  "provider": "transformers",
  "model": "/opt/models/speech-model",
  "device": "cpu",
  "options": {"dtype": "float32", "num_beams": 1, "max_new_tokens": 256}
}
```

Choose `cpu` for float32, or `cuda` for float16 or float32. The defaults are CPU and float32 on CPU, with float16 on CUDA. Sequence-to-sequence models accept `num_beams` from 1 to 8 and `max_new_tokens` from 1 to 512. For CTC, omit generation options. Only native Cohere ASR v2 accepts `transcript_mode`, with `verbatim` as the default or `clean` for its clean transcript mode. Language overrides depend on the checkpoint. An English-only Whisper checkpoint accepts `auto` or `en`. Fixed-language CTC and other sequence-to-sequence models follow their own language capabilities.

## OpenAI-compatible endpoint

Install the `audio` extra for decoding. Use an endpoint already running with the transcription API and the selected model. For a loopback service, save this as `remote-speech.json` and replace the model identifier if needed.

```json
{
  "provider": "openai-compatible",
  "model": "example-transcription-model",
  "options": {
    "base_url": "http://127.0.0.1:8000/v1",
    "timeout": 30
  }
}
```

```sh
genesis-senses extract --root ./media --provider-config remote-speech.json \
  --allow-provider-network < speech.json
```

The adapter posts multipart audio to `/audio/transcriptions` under the base URL. It sends the selected window as 16 kHz mono PCM16 WAV, requests a JSON response and includes an explicit language when provided. The destination must accept that request and return transcript text. Use HTTPS or loopback HTTP with no credentials, query or fragment in the URL. The adapter avoids proxies and redirects. If authentication is required, set `options.api_key_env` to its environment variable name. Keep the token itself in that variable. The timeout defaults to 30 seconds and accepts a value greater than zero and at most 120.

The network permission applies to loopback too. The selected audio is transferred to the configured server. Approve that destination for the recording's sensitivity before enabling it.

## Add an external provider package

For another runtime or model format, install a separate package that registers a factory under `genesis_senses.transcribers`. A provider named `plugin:demo` resolves the installed entry point named `demo`. Install one matching entry point and keep its name exact. Senses calls the factory with the supplied trusted configuration when it needs a recognizer.

Create `senses-demo-transcriber/pyproject.toml` in your separate work directory.

```toml
[build-system]
requires = ["uv_build>=0.12.19,<0.13"]
build-backend = "uv_build"

[project]
name = "senses-demo-transcriber"
version = "0.0.1"
requires-python = ">=3.11"

[project.entry-points."genesis_senses.transcribers"]
demo = "senses_demo_transcriber:create"

[tool.uv.build-backend]
module-root = ""
```

Create `senses-demo-transcriber/senses_demo_transcriber/__init__.py`. This fixture returns a constant string to exercise the provider interface.

```python
class DemoTranscriber:
    name = "demo-transcriber"
    revision = "fixture-v1"

    def transcribe(self, samples, *, sample_rate, language):
        if sample_rate != 16000 or len(samples) == 0:
            raise ValueError("Expected a 16 kHz audio window")
        return "Synthetic provider candidate."


def create(config):
    if config.get("model", "fixture-v1") != "fixture-v1":
        raise ValueError("Unknown fixture model")
    return DemoTranscriber()
```

Activate the environment containing Senses and its `audio` extra. With compatible `uv` already installed, build and install the reviewed package without a package-index fetch.

```sh
uv --offline --no-config build --wheel --out-dir ./senses-demo-transcriber/dist ./senses-demo-transcriber
uv --offline --no-config pip install --no-deps ./senses-demo-transcriber/dist/senses_demo_transcriber-0.0.1-py3-none-any.whl
```

Save `plugin-speech.json` alongside `speech.json` for the installed plugin.

```json
{"provider": "plugin:demo", "model": "fixture-v1"}
```

For this fixture, you can create `media/clip.wav` in a new work directory using Python's standard library.

```python
from pathlib import Path
import wave

folder = Path("media")
folder.mkdir(exist_ok=True)
with wave.open(str(folder / "clip.wav"), "wb") as output:
    output.setparams((1, 2, 16000, 16000, "NONE", "not compressed"))
    output.writeframes(bytes(32000))
```

Run the same request with the installed plugin.

```sh
genesis-senses extract --root ./media --provider-config plugin-speech.json \
  --trust-provider-code < speech.json
```

## Interpret the result and reuse a recognizer

A transcriber exposes stable, printable `name` and `revision` strings and a `transcribe(samples, *, sample_rate, language)` method that returns text. Senses supplies mono float32 PCM at 16 kHz from the selected window, up to 120 seconds. A plugin can impose tighter model bounds. Return valid UTF-8 text within 64 KiB, with line breaks or tabs where needed. Empty text after trimming yields no observation.

For a plugin, direct recognizer, Transformers model or OpenAI-compatible endpoint, the observation kind is `uncertainty`. `method` and `method_version` identify the backend and revision. `location` carries `start_ms`, `end_ms` and the audio stream. `uncertainty.text` is `unscored` and `uncertainty.time` is `requested_window`. These are the input window bounds. Use the underlying recording to check the content and timing. Local Whisper supplies segment estimates and decoder quality scores through its separate native path.

For a long-lived host, construct a recognizer once and pass it directly across calls. This example reuses a local Transformers recognizer.

```python
from genesis_senses import run
from genesis_senses.transformers_asr import create

recognizer = create(config)
first = run("extract", first_request, root=workspace, transcriber=recognizer)
second = run("extract", second_request, root=workspace, transcriber=recognizer)
```

Here `config` contains `provider: transformers` and `workspace` is the authorized root. A direct recognizer object and a provider configuration are mutually exclusive. Configured factories are loaded for the transcription request. Plugins and direct objects execute in the host process and require host-enforced isolation when their file or network access needs to be restricted.

## Migrate from settings-based speech selection

Existing `settings` and `--settings` calls retain their behavior. To migrate to a speech provider file, move the selection fields for one request.

| Earlier trusted settings field | Provider file equivalent |
| --- | --- |
| `asr_backend` | `provider`, with `whisper` as the default native backend |
| `asr_model` | `model` |
| `asr_device` | `device` |
| `asr_threads` | `options.threads` for the native providers |

Continue to supply other trusted resources, such as Tesseract or Chromium, through `settings`. Use the legacy ASR fields or the new provider configuration or direct transcriber on a call. Refresh your stored comparison baseline when you change providers or models. The comparison binds the configured provider selection. For direct transcribers it binds the supplied `name` and `revision`. Keep those strings stable for the same model and increment the revision when its behavior changes.
