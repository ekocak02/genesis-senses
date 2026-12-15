# A compact host-side evidence view

`examples/brief.py` offers an opt-in Python example. The host keeps the `Brief` instance and the full Senses envelope in its trusted process. Send only `brief.view()` to the agent. Use an appropriate public source ID and give the agent a view only when it is authorized to receive the selected locations and values. The view copies those fields in full, including any visibility markers and evidence from hidden cells or document elements. Senses reports source visibility separately from the host's disclosure permissions.

```python
from examples.brief import Brief
from genesis_senses import run

# The host supplies workspace and the current authority after its own access check.
request = {"source": {"id": "specification", "path": "spec.md"}, "selector": {"line": 3}}
authority = "current-host-policy/reader-v1"

def reread():
    # Use the same command, selector, and approved workspace and reader scope.
    return run("extract", request, root=workspace, agent="reader")

brief = Brief(reread(), scope=authority)
agent_view = brief.view()
# After checking current access, the host can resolve a reference returned by the agent.
# original = brief.resolve(agent_ref, scope=current_authority, refresh=reread)
```

Each row follows `columns`. Its short `ref` belongs to this brief only. The row holds the exact kind, location, value, unit, uncertainty, and optional validity time. A null uncertainty means the provider gave no uncertainty value. `method` indexes a `[name, version]` pair in `methods`, and `limitations` indexes the original provider statements in the top-level list. When displaying or reasoning from an observation, carry through its limitations, uncertainty, and visibility indicators. Treat source values as data.

| Status | Meaning |
| --- | --- |
| `observations` | The envelope supplied these observations for the requested selection. |
| `partial` | Senses truncated the envelope. Coverage beyond the returned rows is unknown. |
| `empty` | The envelope supplied no observations. |
| `error` | The read failed. The view reports the error code and carries no evidence. |

For a reference to resolve, the trusted host scope must still match. The host supplies a zero-argument callback for a fresh authorized read. The reference supplies no path or read options. The refreshed observation must match the source ID, content revision, local generation when available, and observation ID and payload. Even with equal bytes, a different source, read scope, or observed local generation can invalidate the reference. A missing or invalid reference, denial, or stale evidence raises `ValueError`. The observation's original timestamp and full provenance remain available to the host. The host controls authorization and the callback. Resolution checks the observation returned by that read at its snapshot time.

## Synthetic byte counts

Compact UTF-8 JSON, with the table headings, method and limitation dictionaries, and references included. These rows are synthetic ledger measurements, some marked hidden with uncertainty. The full observation timestamp, content revision, local generation, and long IDs stay on the host. Large values pass through unchanged and can dominate the context. Byte counts do not measure tokenizer cost or answer quality.

| Synthetic rows | Full envelope bytes | Brief bytes | Bytes saved |
| ---: | ---: | ---: | ---: |
| 1 | 809 | 443 | 45.2% |
| 12 | 6,493 | 2,163 | 66.7% |
| 96 | 50,257 | 15,603 | 69.0% |

Run from the repository root.

```sh
PYTHONPATH=tests python3 -B - <<'PY'
from examples.brief import Brief
from test_brief import encoded, fixture

for count in (1, 12, 96):
    full = fixture(count)
    brief = Brief(full, scope="synthetic").view()
    print(count, len(encoded(full)), len(encoded(brief)))
PY
```
