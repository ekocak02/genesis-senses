# Senses command reference

The Python API and CLI share the `senses.v1` response envelope. `genesis-senses --version` and `genesis_senses.__version__` identify the package version. This guide describes `0.3.0`.

```text
genesis-senses COMMAND [--root DIR] [--agent ID] [--allow-host HOST ...] [--settings FILE]
                       [--provider-config FILE] [--trust-provider-code] [--allow-provider-network]
```

The CLI reads one UTF-8 JSON object from stdin and writes one UTF-8 JSON object to stdout. It rejects duplicate object keys and nonfinite numbers. The request limit is 8 MiB. Each trusted settings or provider file has a 64 KiB limit. Exit code 0 indicates success, 1 indicates a rejected or failed operation, and 2 indicates invalid CLI arguments or input. `--help` and `--version` produce human-readable output.

## Requests

`passport` can be called with `{}`. Use a source object with a logical `id` and a relative `path` for filesystem operations. A source URL uses `url` in place of `path`. URL acquisition requires an HTTPS origin authorized by the host. There is no default filesystem root or host authorization.

```json
{
  "source": {"id": "measurements", "path": "pump.txt"},
  "selector": {"line": 2},
  "options": {},
  "budget": 8192
}
```

`selector` and `options` are optional objects. The selector addresses an item within the source. Options configure allowed method choices for that provider. Standard core selectors include one-based `line`, `start_line` and `end_line` for text, `heading` for Markdown, row and column selectors for CSV, and an RFC 6901 `pointer` for JSON.

The optional `revision` pins an operation to a SHA-256 source digest. Local requests can also pin `generation` using the opaque value returned by a previous successful read. Pass both values to reopen the same local snapshot. A file replacement or rewrite can change its generation even if its bytes match. A mismatch in either supplied pin returns `stale`. URL requests accept `revision` alone.

`budget` limits the UTF-8 byte length of the resulting observations array. An omitted or empty selector uses the provider's default for the command.

For `compare`, include the complete earlier `extract` response in `previous`, including `generation` for local sources. Keep the logical source, selector, options, and trusted authorization settings the same. The current bytes are read again. To detect a new revision, omit the old top-level revision and generation pins. A changed local generation with the same bytes returns `stale`. The response contains change observations with the two revisions and deterministic event IDs. An optional `dependencies` mapping associates earlier observation IDs with caller-defined identifiers. `seen` accepts prior event IDs that the caller has already processed. The caller must supply the earlier response from its own trusted storage.

## Responses

A successful response contains `schema`, `ok`, `source`, `observations`, and `truncated`. The source includes a logical identifier and revision. Successful local reads also include a top-level `generation`. The value identifies an observed local file generation within the configured workspace. URL reads and `passport` omit this field. An observation includes its own identifier, source, observation time, method and method version, kind, location, value, unit, limitations, and uncertainty. A provider can include `valid_at` when the source supplies a meaningful validity date.

Failures return `schema`, `ok: false`, and `error`, with no evidence. The error object contains `code` and `message`. Machine-readable codes include `invalid_request`, `denied`, `unsupported`, `unavailable`, `limit`, `invalid_source`, `stale`, and `not_found`.

## Provider settings

Pass a trusted JSON file using `--settings` when an optional reader needs a configured local resource. Library callers provide the same mapping through the `settings` argument. Do not put local resource paths or authorization flags in request JSON.

The trusted resource settings used by optional providers include `chromium` for a local browser, `tesseract` and `tessdata` for local OCR, and `asr_model` for a local speech-recognition model. Their availability affects the passport and whether an operation succeeds.

For a `transcript` selector, a trusted caller may supply a separate speech provider configuration via `--provider-config FILE`. In Python, pass `provider_config` or a directly supplied `transcriber` to `run`. Keep local resources and the speech provider configuration out of input JSON. Use `--trust-provider-code` for a reviewed installed plugin and `--allow-provider-network` for the built-in OpenAI-compatible route. `--allow-host` governs source URL acquisition. [Provider schemas, examples and migration](providers.md)

For an external speech provider selection, `passport` reports its category under `capabilities.asr_model`. The capability is configured with status `unknown` because the passport does not initialize the recognizer. `permissions.provider_network` is `authorized` for the configured OpenAI-compatible route and `denied` for other external selections.
