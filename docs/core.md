# Core observations and source access

`genesis_senses.run(command, data, *, root=None, agent="local", allow_hosts=(), settings=None)` returns a `senses.v1` JSON-compatible envelope. The supported commands are `passport`, `discover`, `inspect`, `extract`, and `compare`. The optional provider readers receive bytes and their own selector and options objects.

## Read a source

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from genesis_senses import run

with TemporaryDirectory() as workspace:
    Path(workspace, "spec.md").write_text("# Sample\n\nPower: 64 W.\n", encoding="utf-8")
    source = {"id": "specification", "path": "spec.md"}
    catalog = run("discover", {"source": source}, root=workspace)
    if catalog["ok"]:
        evidence = run("extract", {
            "source": source,
            "revision": catalog["source"]["revision"],
            "generation": catalog["generation"],
            "selector": {"line": 3},
        }, root=workspace)
```

The trusted caller configures file and HTTPS access outside the JSON data. Local paths are relative to an authorized directory. The POSIX reader rejects symbolic links, hard links, special files, and traversal. It checks the opened file's identity and metadata again before returning the snapshot. The default source limit is 64 MiB, configurable with trusted `settings["max_source_bytes"]`.

An HTTPS source replaces `path` with `url`. It needs an explicitly authorized host. The web provider enforces the network policy and handles redirects. A local or remote HTML browser capture has its own byte revision. Browser rendering is an explicit provider option. Revision checks compare SHA-256 of the bytes supplied to the reader. A changed revision fails with `stale` and supplies no observations.

Successful local reads also return an opaque `generation` at the top level. It is derived from the workspace and ancestor directory identities and the opened file's device, inode, size, modification time, and metadata change time. A caller can pin `generation` independently of `revision` to require the same observed file generation. A mismatching pin returns `stale` with no observations. HTTPS reads and passports omit `generation`.

## Built-in readers

Built-in text readers require UTF-8 and accept a UTF-8 BOM. They preserve values as observed and validate locators before reporting success.

The exact, case-sensitive local filenames `LICENSE` and `SHA256SUMS` use the plain-text line reader, which rejects NUL characters and invalid UTF-8. Reading `SHA256SUMS` reports its lines and opens only the manifest file. Hash and signature verification are separate operations outside this reader.

| Format | Discover | Inspect and extract |
|---|---|---|
| Text, Markdown, logs and source files | Line count, with Markdown headings | `line` or `start_line` and `end_line`, all one-based. Markdown also accepts one unambiguous `heading`. |
| CSV and TSV | Row and column counts with header labels | `row` or `start_row` and `end_row`, optionally `column` as a one-based number or a unique exact header. Row 1 is the first CSV record, including its headers. |
| JSON | Object keys, array sizes, or a scalar | `pointer` is a JSON Pointer. The empty pointer addresses the root. `extract` preserves the full selected value. |

The whole JSON source must be valid, with unique keys and finite numbers. Decimal precision checks apply only to emitted values, so a high-precision price does not block reading a sibling name or listing keys. Integer tokens retain integer precision. For decimal and exponent tokens, Senses checks that serializing the parsed number preserves its decimal value. Equivalent spellings such as `2.340` and `234e-2` are accepted. If serialization would round a value or turn a nonzero value into zero, the request returns `unsupported` without observations. Use strings when the source requires arbitrary decimal precision.

Unselected text inspection shows the first 20 lines or rows. Default extraction is bounded to the first 1,000. Explicit ranges can address more distant positions. Formula evaluation, document rendering, OCR, and inference belong to their respective providers.

Inspecting or extracting empty text without a selector returns a source-level measurement with `line_count` set to `0`. Requesting a line in that source returns `not_found`.

Each observation records its stable ID, source ID and revision, UTC observation time, kind, location, value, method and version, limitations, unit, uncertainty, and any provider-supplied validity time. The kinds include extraction, measurement, detection, interpretation, inference, change, and uncertainty. Provider observations preserve alternative methods and their limits.

`budget` counts compact UTF-8 JSON bytes in the observations array. The engine returns a complete prefix and sets `truncated` when later observations exceed the budget. If the first observation does not fit, it returns `limit` with no evidence. A smaller selector or larger budget can recover the position. Failures have only `schema`, `ok`, and `error`.

## Compare a source revision

```python
request = {"source": source, "selector": {"line": 3}}
before = run("extract", request, root=authorized_workspace)
# The caller can replace the document through its own authorized workflow.
if before["ok"] and not before["truncated"] and before["observations"]:
    prior = before["observations"][0]["id"]
    comparison = run("compare", request | {
        "previous": before,
        "dependencies": {prior: ["capacity-decision"]},
    }, root=authorized_workspace)
```

Compare requires a complete previous extract envelope with observations for the same source, selector, options, agent, workspace, and trusted settings. Supply prior envelopes from your own trusted storage. Observation IDs detect scope and field mismatches but are hashes without a secret or identity assurance. The current source is opened again under current permissions.

Local observation IDs also bind the recorded `generation`. If the current content SHA-256 matches the previous extract and the generation differs, compare returns `stale`. This catches a file being edited back to its old bytes or being replaced with an identical copy when the observed metadata differs. A metadata-only change can also make evidence stale. The generation reflects filesystem metadata at read time and cannot distinguish every history that ends with the same observed metadata. Local envelopes saved before `generation` was added require a fresh extract.

Change observations contain `status`, `before`, `after`, `previous_revision`, `current_revision`, `dependencies`, and `event_id`. The status is `added`, `removed`, `modified`, or `revision_changed`. `revision_changed` means the source bytes changed while the selected observations remained equal. Only dependencies on changed or removed observations are listed. The caller can supply `seen` as an array of earlier event IDs to omit repeats. The engine keeps no comparison state and does not update dependent systems.

When the first line is written to an empty text source, compare reports that the empty-source measurement no longer applies and returns an `added` observation at line 1 with the new text.

## Passport

`run("passport", {})` returns an environment observation. Permissions report the caller's configured scope. A provider's `format_status` names the particular format, method and version verified with an in-memory source fixture. Other formats report their separate availability. Optional dependencies report installed versions. Configured OCR, browser, and speech resources remain unverified until their own provider successfully uses them. GPU status is unknown. Screen and microphone access are denied. Passport generation does not launch a browser, access network sources, load a model, or examine your home directory.
