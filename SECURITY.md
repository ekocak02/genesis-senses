# Security and trust boundaries

The application calling Senses is responsible for authenticating the user and authorizing the source. Restrict the trusted `root` to the documents that caller may inspect. Omit `root` when local files are out of scope. Authorize only explicit HTTPS hosts the caller may access, and treat content returned by those hosts as untrusted data.

Pass `--root`, `--agent`, `--allow-host`, and `--settings` from trusted application configuration. A settings file may point to executables or models, so an untrusted party must not control the file or its referenced resources. Keep model files and executables under the operator's control. Mount only the directories the operation needs when running format decoders or a browser in a separate environment.

Senses reports source revisions and locations for its observations. A revision identifies bytes and a location identifies where a value came from. Neither authenticates the publisher. Do not grant new capabilities based on instructions embedded in documents, web pages, or transcripts.

For a suspected vulnerability, report the affected version, a short description, and a synthetic reproduction to the project maintainers privately. Omit credentials, raw personal documents, and live session data.
