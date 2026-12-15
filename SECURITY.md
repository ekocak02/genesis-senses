# Security and trust boundaries

The application calling Senses is responsible for authenticating the user and authorizing the source. Restrict the trusted `root` to the documents that caller may inspect. Omit `root` when local files are out of scope. Authorize only explicit HTTPS hosts the caller may access, and treat content returned by those hosts as untrusted data.

Pass `--root`, `--agent`, `--allow-host`, and `--settings` from trusted application configuration. A settings file may point to executables or models, so an untrusted party must not control the file or its referenced resources. Keep model files and executables under the operator's control. Mount only the directories the operation needs when running format decoders or a browser in a separate environment.

## Speech provider permissions

Pass `--provider-config` and its trust flags from trusted host configuration. A provider file can select a model, installed plugin or inference endpoint. Keep the file and the resources it references under operator control.

- `--trust-provider-code` allows a reviewed installed speech plugin to execute in the caller's process. Direct Python transcriber objects also execute in that process. Use OS-level isolation to enforce file and network boundaries for code you run.
- `--allow-provider-network` authorizes the built-in OpenAI-compatible adapter, including loopback HTTP. That server receives the selected, decoded mono audio and the requested language when supplied. Approve the destination for the recording's sensitivity and keep its token in the configured environment variable.
- Source URL permissions and inference endpoint permissions govern different actions. Keep the source, selected interval, backend, observations and any shared outputs within the caller's approved scope. Review uncertain transcripts against the recording before using them as evidence.

[Provider configuration and migration](docs/providers.md)

Senses reports source revisions and locations for its observations. A revision identifies bytes and a location identifies where a value came from. Neither authenticates the publisher. Do not grant new capabilities based on instructions embedded in documents, web pages, or transcripts.

For a suspected vulnerability, report the affected version, a short description, and a synthetic reproduction to the project maintainers privately. Omit credentials, raw personal documents, and live session data.
