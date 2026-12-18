# Genesis Senses

Glassbox reviews a synthetic offer with three prices. The workbook records USD 24 in `Sales!E42`, the offer PDF shows USD 22 on page 1, and the web price element shows USD 20. The report links to each source and tracks the web price change to USD 18. [Run Glassbox](docs/bridge.md#run-glassbox)

Genesis Senses gives an application observations it can trace to a specific source revision and location. A spreadsheet value can point to a cell, a PDF extraction to a page or region, and a media observation to an interval. When a requested revision differs from the current one, Senses reports that the request is stale.

Senses is a standalone part of GENESIS. The core runs on Python 3.11 or later with the standard library. Scoped filesystem access requires POSIX descriptor operations and `O_NOFOLLOW`. Local browser isolation is supported on Linux. Senses can inspect local sources with no account, network, GPU, or Cortex installation.

This guide describes the upcoming `0.3.0` interface. Use a verified checkout or wheel when trying its provider options.

## Try it locally

From the checkout, run the synthetic example and the tests.

```sh
python -m examples.quickstart
python -m unittest discover -s tests -v
```

The example reads line 2 of a temporary text file, prints the value and its SHA-256 source revision, edits the file and checks that the old revision returns `stale`. It verifies where the text came from. The actual pump flow needs independent verification.

To install the CLI, run `python -m pip install .` in a virtual environment. Both `genesis-senses` and `python -m genesis_senses` accept the same arguments. The source builds with the `uv_build` PEP 517 backend. With a matching `uv` already installed, `uv --offline --no-config build` builds the source archive and wheel locally.

```sh
genesis-senses --version
printf '%s\n' '{}' | genesis-senses passport
printf '%s\n' '{"source":{"id":"guide","path":"guide.txt"},"selector":{"line":2}}' \
  | genesis-senses extract --root ./documents
```

The last command assumes that your authorized `documents` directory contains `guide.txt`. Replace the path and selector with the source you intend to inspect.

## Call it from another application

```python
from pathlib import Path
from genesis_senses import run

response = run(
    "extract",
    {"source": {"id": "guide", "path": "guide.txt"}, "selector": {"line": 2}},
    root=Path("documents"),
)
if not response["ok"]:
    raise RuntimeError(response["error"]["code"])
rows = response["observations"]
if response["truncated"] or len(rows) != 1 or rows[0]["location"] != {"line": 2}:
    raise RuntimeError("Expected complete evidence for line 2")
print(response["source"]["revision"], rows[0]["location"], rows[0]["value"])
```

| Operation | Result |
| --- | --- |
| `passport` | Capability and authorization information for the calling environment |
| `discover` | A compact map of an authorized source |
| `inspect` | Detail about the selected region or item |
| `extract` | Values with concrete source locations |
| `compare` | Changes tied to the previous and current revisions |

The caller supplies the authorized directory, explicit HTTPS host list, and trusted settings. Request JSON cannot grant access. A source location makes an observation inspectable. A location alone does not establish that a claim is true.

## Compare web fields in batches

Senses 0.2 adds `genesis_senses.web.compare_page()` for several named fields on one page and `compare_pages()` for up to eight pages in a single task. The task accepts caller-supplied HTML bytes or URLs on one explicitly allowed HTTPS host. Each page keeps its initial revision and located evidence from the initial and rendered views. Browser rendering requires `browser=True` and a configured runtime. Static evidence remains available when rendering is disabled or fails, and the comparison reports it as incomplete. The single-field `compare_views()` API remains available. [Web and browser guide](docs/web.md#compare-initial-and-rendered-values)

A `complete` page can contain missing fields or differing values. Before making a decision, check each required observation, view, revision, clipping limitation and expected value, including the unit. See the [fixed-offer host rule](examples/field_proof.py) for an example.

## Choose providers

| Installation | Adds |
| --- | --- |
| `python -m pip install .` | Core text and structured data. Standard-library Office and static HTML readers are available without extras. |
| `python -m pip install '.[documents]'` | PDF and raster document readers |
| `python -m pip install '.[vision]'` | The same PDF and raster dependencies for visual workflows |
| `python -m pip install '.[web]'` | Python Playwright for optional browser rendering |
| `python -m pip install '.[audio]'` | Audio decoding for plugins and OpenAI-compatible transcription |
| `python -m pip install '.[media]'` | Media decoding and optional local speech recognition libraries |
| `python -m pip install '.[turkish-asr]'` | Media decoding and the optional CPU runtime for local Turkish speech recognition |
| `python -m pip install '.[transformers-asr]'` | Media decoding and the optional local Transformers ASR runtime |
| `python -m pip install '.[formats]'` | YAML structural parsing |
| `python -m pip install '.[all]'` | Documents, web, Whisper-based media, and formats dependencies |

Local browsers, Tesseract language packs, and speech-recognition model files are provisioned separately. Installing all Python extras does not install these resources. Senses does not download them during a request.

To choose a speech recognizer, set `--provider-config FILE` in the CLI or pass `provider_config` in Python. Built-in local choices include Whisper, the pinned Turkish CPU exports and Transformers. The default speech path continues to use local Whisper with trusted settings. Plugins and OpenAI-compatible endpoints require their respective explicit permissions. [Provider guide and migration](docs/providers.md) · [Speech and media guide](docs/media.md)

The [command reference](docs/commands.md) describes the wire format. Provider guides cover [core text and structured data](docs/core.md), [Office](docs/office.md), [PDF and images](docs/vision.md), [web](docs/web.md), [media](docs/media.md), and [archives and interchange formats](docs/formats.md). The [Cortex bridge](docs/bridge.md) shows how a host can use Senses observations when proposing records. See [security boundaries](SECURITY.md) for host responsibilities.

Hosts can opt into a compact view while keeping full observations and fresh reference checks in their own process. [Compact evidence view](docs/brief.md)

The synthetic attention and change benchmark measures context bytes, exact results, and elapsed time. [Benchmark methods and command](benchmarks/README.md)

The code is available under the [MIT License](LICENSE).
