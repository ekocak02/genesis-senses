# Genesis Senses

Glassbox reviews a synthetic offer with three prices. The workbook records USD 24 in `Sales!E42`, the offer PDF shows USD 22 on page 1, and the web price element shows USD 20. The report links to each source and tracks the web price change to USD 18. [Run Glassbox](docs/bridge.md#run-glassbox)

Genesis Senses gives an application observations it can trace to a specific source revision and location. A spreadsheet value can point to a cell, a PDF extraction to a page or region, and a media observation to an interval. When a requested revision differs from the current one, Senses reports that the request is stale.

Senses is a standalone part of GENESIS. The core runs on Python 3.11 or later with the standard library. Scoped filesystem access requires POSIX descriptor operations and `O_NOFOLLOW`. Local browser isolation is supported on Linux. Senses can inspect local sources with no account, network, GPU, or Cortex installation.

## Try it locally

From the checkout, run the synthetic example and the tests.

```sh
python -m examples.quickstart
python -m unittest discover -s tests -v
```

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
if response["ok"]:
    for observation in response["observations"]:
        print(observation["location"], observation["value"])
else:
    print(response["error"]["code"])
```

| Operation | Result |
| --- | --- |
| `passport` | Capability and authorization information for the calling environment |
| `discover` | A compact map of an authorized source |
| `inspect` | Detail about the selected region or item |
| `extract` | Values with concrete source locations |
| `compare` | Changes tied to the previous and current revisions |

The caller supplies the authorized directory, explicit HTTPS host list, and trusted settings. Request JSON cannot grant access. A source location makes an observation inspectable. A location alone does not establish that a claim is true.

## Choose providers

| Installation | Adds |
| --- | --- |
| `python -m pip install .` | Core text and structured data. Standard-library Office and static HTML readers are available without extras. |
| `python -m pip install '.[documents]'` | PDF and raster document readers |
| `python -m pip install '.[vision]'` | The same PDF and raster dependencies for visual workflows |
| `python -m pip install '.[web]'` | Python Playwright for optional browser rendering |
| `python -m pip install '.[media]'` | Media decoding and optional local speech recognition libraries |
| `python -m pip install '.[formats]'` | YAML structural parsing |
| `python -m pip install '.[all]'` | All optional Python provider dependencies |

Local browsers, Tesseract language packs, and speech-recognition model files are provisioned separately. Installing all Python extras does not install these resources. Senses does not download them during a request.

The [command reference](docs/commands.md) describes the wire format. Provider guides cover [core text and structured data](docs/core.md), [Office](docs/office.md), [PDF and images](docs/vision.md), [web](docs/web.md), [media](docs/media.md), and [archives and interchange formats](docs/formats.md). The [Cortex bridge](docs/bridge.md) shows how a host can use Senses observations when proposing records. See [security boundaries](SECURITY.md) for host responsibilities.

Hosts can opt into a compact view while keeping full observations and fresh reference checks in their own process. [Compact evidence view](docs/brief.md)

The synthetic attention and change benchmark measures context bytes, exact results, and elapsed time. [Benchmark methods and command](benchmarks/README.md)

The code is available under the [MIT License](LICENSE).
