# Connect Senses to Cortex

The host application can use Senses alone or pass selected observations to an independently installed Cortex. Senses has no Cortex dependency. The adapter in `genesis_senses.bridge` takes a Cortex-compatible callable such as the installed package's `run`, or a wrapper around its JSON CLI.

## Keep native evidence

Retrieve an observation inside the host's allowed workspace. Keep the full observation and the authorized source snapshot or a reference to recover it. The observation carries a content digest, native location, method, time, limitations and uncertainty. A derived one-line quotation gives Cortex a compatible source. Its quote check establishes a literal match to that line. Opening the original cell, image, page or media timestamp remains a separate step.

Example request using a trusted workspace chosen by the host.

~~~python
from genesis_senses import bridge, run as senses_run
from genesis_cortex import run as cortex_run

request = {"source": {"id": "offer", "path": "offer.txt"}, "selector": {"line": 1}}
result = senses_run("extract", request, root=workspace)
if not result["ok"] or not result["observations"]:
    raise ValueError("No authorized price observation")
observation_id = result["observations"][0]["id"]
link = bridge.evidence(result, observation_id)
quote = cortex_run("verify", bridge.quote_request(link))
~~~

Treat Senses failures and `quote_verified`, `review` and `no_evidence` as distinct outcomes. Reopen a source with its exact digest in the Senses `revision` request field to detect drift.

## Bind approval to the source and destination

The host supplies the destination identity, scope and authority. Cortex 0.1.0, 0.2.0 and 0.3.0 accept `owner` and `shared` write scopes. Choose the scope from trusted grants and verify that the selected evidence can be disclosed there. The authority object has three fields.

- `policy` identifies the exact trusted policy and grant set for this request.
- `source_binding` identifies the physical file or remote resource behind the Senses logical ID. Two resources may have the same logical ID and identical bytes. Use a different opaque binding for each resource.
- `generation` is a nonnegative monotonic host value. Advance it on source or permission changes, including return to older bytes. Persist it with the source authority in a real host. The digest can return to its earlier value when content is restored. The updated generation invalidates earlier approval.

~~~python
target = {
    "document": "memory",
    "record_id": "offer-delivery",
    "scope": "shared",
    "date": "2026-12-15",
    "authority": {
        "policy": authoritative_policy_id,
        "source_binding": authoritative_source_id,
        "generation": authoritative_generation,
    },
}
plan = bridge.preview(
    cortex_run, result, observation_id, target=target, markdown=authorized_markdown,
)
~~~

Show the full evidence link and Cortex draft to the approver. Retain the planned request in an authorized area. Treat the digest as the identity of the reviewed data. An authenticated host approval is a separate event. The host reopens the current authorized source, refreshes the target context and passes the exact reviewed digest only after that event.

~~~python
updated_markdown = bridge.confirm(
    cortex_run,
    plan,
    approval=approved_digest,
    current=fresh_senses_result,
    target=fresh_host_target,
    markdown=current_authorized_markdown,
)
~~~

The adapter compares source identity and revision, observation location and content, authority and destination Markdown. When the Senses result provides an opaque `generation`, the adapter binds it as well. Re-extractions may have a different observation ID or timestamp. Their remaining observation fields must match. The host can persist the returned Markdown and native evidence link together after its own consistency check.

Measurements and extracted values without stated uncertainty use Cortex's measurement route and require approval before becoming an observation. Interpretations, OCR and observations carrying uncertainty have a hypothesis as their final target. A Senses uncertainty-only result cannot be projected into a memory write. The adapter rejects supersession based on uncertain evidence. For an eligible replacement, set `target["supersedes"]` and review the direct Cortex `add` preview. The previous date still shows the earlier record. A decision depending on that record can acquire a review signal and keeps its original text.

## Run Glassbox

Use the following from the Senses source root. The core proof uses the standard library and a Cortex 0.1.0, 0.2.0 or 0.3.0 executable in a separate environment. Glassbox checks the version before starting, reports the selected release, and rejects other versions.

~~~sh
python -m examples.glassbox --core-only --output output-core \
  --cortex "$CORTEX_BIN" --simulate-approval
~~~

The full example uses a generated workbook, offer PDF, JPEG label, presentation and local HTML, plus optional synthetic audio and video inputs. For an order quantity comparison, use a labeled Turkish phrase such as `Sipariş miktarı yüz yirmi adet.` Use a readable video label such as `CAPACITY 480 ML` in a segment located by the scene and subtitle strategy. The comparison normalizes labeled values to their declared units. Agreement and conflict require an eligible reading from every participating source. An uncertain divergent reading remains an insufficient comparison and gets a separate review indicator. Pillow is needed to create the JPEG. Use the vision and media provider settings to enable PDF, OCR and speech recognition in the report.

~~~sh
python -m examples.glassbox_assets fixtures --meeting "$SYNTHETIC_MP3" --video "$SYNTHETIC_MP4"
python -m examples.glassbox --fixtures fixtures --output output-glassbox \
  --settings "$TRUSTED_SENSES_SETTINGS"
~~~

Add `--cortex "$CORTEX_BIN" --simulate-approval` for the Cortex comparison and `--turkish` for an additional Turkish view. Open `report.html` locally and follow the links from each interpretation to the observation, exact source position and copied artifact. The report includes time-fragment links for media and a JSON evidence ledger. It preserves unavailable readers and estimates. The example replays the current price revision and records the refusal to replay the previous revision at the changed path.
