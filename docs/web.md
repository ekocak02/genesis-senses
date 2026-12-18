# Web and browser evidence

HTML discovery, inspection and extraction work with `.html` and `.htm` content through the standard library. Pass explicit file access through the normal root setting. For live sources, use a public HTTPS URL and supply the exact host through the trusted CLI or Python configuration.

```sh
python -m genesis_senses discover --allow-host www.example.org <<'JSON'
{"source":{"id":"public-page","url":"https://www.example.org/"}}
JSON
```

Discovery can return the title, headings, landmarks, publisher metadata, canonical address and links. Local relative links remain unresolved references, including a fragment when supplied. A linked PDF is an unopened candidate. To inspect one over the web, make a separate authorized request to its HTTPS address and supply its host explicitly. The web acquisition layer accepts a static PDF when its URL, MIME type and bytes describe a PDF. Page extraction uses the PDF provider.

## Select evidence

| Selector | Result |
| --- | --- |
| `{"id":"web-price"}` | Visible text at an unambiguous element ID. When supplied by that element, its located `target`, `cite`, or `datetime` also appears in `location`. |
| `{"tag":"p","text":"Matched words"}` | Literal text in the normalized visible text of a matching element. `text_offset` uses zero-based character offsets within that normalized element text. |
| `{"id":"rates","row":2,"column":2}` | Text from the second DOM cell of the second visible table row. Headers count as cells. Spanning cells keep their DOM positions. |
| `{"view":"ui","id":"submit"}` | Captured visibility, bounds, disabled state, overlap and center hit test. |
| `{"view":"accessibility"}` | A bounded Chromium accessibility snapshot. |
| `{"view":"screenshot"}` | A base64 PNG of the captured viewport when `options.screenshot` is true. Choose an output budget that can hold one PNG observation. |

Static locations refer to the initial HTML. Browser locations refer to the serialized captured DOM. Locations contain a one-based line and column when an element is available. Base64 images, accessible names, site text and link targets remain input data. The UI measurement does not click anything. A center hit test cannot establish keyboard access or whether an interaction will succeed.

`target` and `cite` describe publisher-supplied addresses. A live page resolves relative addresses against its acquired HTTPS URL. A local page preserves relative addresses as written. Discovery returns `<time>` elements as separate `datetime` observations, with the declared value or an unambiguous ISO date or timestamp present as text. Time labels keep their boundaries in the surrounding visible text, including when a neighboring price has no whitespace in the source.

## Choose a rendering method

- `options.render="static"` is the default. The parser can identify common hidden markup, initial closed disclosures and basic inline styles such as `opacity: 0`. Visibility is an inference from those markers. Final visibility depends on browser layout, scripts and stylesheets.
- `options.render="browser"` runs isolated Chromium. It captures a DOM snapshot, accessibility markup and ID-addressable interface measurements. A fixed grace period after DOMContentLoaded gives bounded time for initialization. Very late updates can be absent.
- `options.render="auto"` starts with static HTML. It renders pages with signs of an unfinished scripted shell. It may retain initial content when a page updates a populated DOM later.

For browser capture, install the `web` extra and an explicit Chromium runtime on Linux with working Bubblewrap. Keep the browser's installed companion resources beside the executable. Capture checks the browser's default display rules before opening a page and reports `unavailable` if those rules are missing. The provider never downloads a browser at runtime. `settings.chromium` can select an absolute executable in a dedicated browser installation. `settings.web_browsers_path` can point to an absolute Playwright browser cache. The supported runtime and API are described in the [Playwright browser documentation](https://playwright.dev/python/docs/browsers) and [accessibility snapshot documentation](https://playwright.dev/python/docs/aria-snapshots).

The browser process uses a temporary profile and a network-unshared namespace. With `options.browser_assets=true`, the parent can fetch a small number of public same-host HTTPS assets through the same address and TLS checks. The default blocks subresources. Local HTML never receives this network access. Redirects are authorized separately, private addresses are rejected, and credentials and proxy configuration are excluded. Live access that needs an account or an unapproved host returns a failure. The independent DOM, accessibility and screenshot samples can observe different moments in a page that keeps changing.

## Compare initial and rendered values

Use a paired observation when a price, availability, selectable option, status, control, date or conflicting claim could affect a decision. Use static discovery or literal quotation for the parts that only need to be located in the initial HTML. That distinction matters when a page updates a populated field without a loading marker.

`genesis_senses.web.compare_views()` preserves both views of one selected field. `compare_page()` does the same for up to 32 named selectors using one initial acquisition and one optional browser capture. Both take explicit HTML bytes or an authorized public HTTPS URL. Each `static` observation is tied to the initial `source_revision`. Each `browser` observation gives the rendered revision and its own location.

```python
from genesis_senses.web import compare_page

result = compare_page(
    html_bytes,
    selectors={
        "price": {"id": "price"},
        "availability": {"id": "stock"},
        "size": {"id": "choose-size", "field": "selection"},
    },
    browser=True,
    settings={"chromium": trusted_chromium_path},
)
```

A URL requires an explicit `allow_hosts` entry. A browser run requires `browser=True`. Subresources require `browser_assets=True` as well. `compare_page()` returns `status`, `source_revision` and `fields`. Each field has a `status`, `source_revision`, `static` and `browser`, matching the single-field `compare_views()` result. A field is `different`, `same` or `no_evidence` after comparing valid content views. Disallowed or unavailable browser access leaves the initial observation and marks the field `incomplete`. An unauthorized source provides no observations. A field's error leaves other selected fields available.

`status="complete"` means the requested views were processed. A customer price can be 40 in the initial HTML and absent in the browser. The page is then `complete`, the price is `different` and its browser side is `not_found`. A selected field absent from both views is `no_evidence`. For a price approval, require compatible observations marked `located` on both sides and agreement on the price and unit. An `observed` interface result supplies a browser measurement and an HTML declaration. Assess the measured state separately when it affects an action.

DOM text and table-cell values retain up to 900 normalized characters. A longer value carries the limitation `HTML observation text was truncated` (`genesis_senses.web.TEXT_TRUNCATED`). This also marks truncated fallback text in selected options and bounded discovery metadata. Two clipped prefixes may compare as `same`. A host that requires full field evidence should reject that limitation and select a narrower location. The core engine's `truncated` flag separately reports observations left out by the response budget. Neither the response budget nor shorter returned text sets a deadline for acquisition and extraction.

For a fixed offer whose price and tax must agree in both HTML and Chromium, see [`examples/field_proof.py`](../examples/field_proof.py). The host retains the initial and browser revisions and approved field values, including currency, during review. Before a subsequent decision, it reacquires the page and checks the current observations against that reviewed record. For example, with trusted `reviewed` and `current` results from `compare_page()`:

```python
from examples.field_proof import offer_fields_match

accepted = offer_fields_match(
    current,
    source_revision=reviewed["source_revision"],
    browser_revision=reviewed["fields"]["price"]["browser"]["revision"],
    expected={"price": "40 TL", "tax": "20%"},
)
```

Here both named selectors identify plain DOM text elements with matching IDs. The rule rejects locations for explicit attribute selectors, publisher references and dates, table cells and measurements. An empty element can otherwise supply an attribute such as `href` or `datetime` as its value. The reviewed record and expected values belong to the trusted host, and the host must check review evidence before saving them. Any required missing field, different currency or value, incomplete view, changed revision or clipped field prevents acceptance. Other applications may need unit normalization or a browser-only field policy. Fresh acquisition limits the age of the evidence, while a changing page can still update after capture.

Use `field="datetime"`, `field="cite"` or `field="target"` to compare the declared attribute separately from its label. Selecting `field="selection"` on a `select` preserves the selected options as structured value and label pairs. The initial observation is based on the HTML declaration and the single-select default. The browser observations reflect the captured control properties. With `view="ui"`, one side extracts the selected control's initial markup declarations and the other measures its rendered state and screen bounds. Both original evidence types remain available, with a field status of `observed` when both are located.

`compare_pages({"first": {"source": html_bytes, "selectors": selectors}, ...}, browser=True, settings=...)` processes up to eight pages in one bounded task. Sources must be explicit local bytes or URLs on a single authorized HTTPS host. Completed acquisition resolves each page before browser reuse and refuses a shared browser run across distinct final hosts. The result has `status` and `pages`, with one `compare_page()` result per name. The worker reuses only its temporary Chromium process, opens and closes a fresh context for each page and has a sixteen-second browser deadline for the entire task. Completed captures can be reported if a later page fails. Unfinished fields remain `incomplete`; there is no browser left running after the call.

Tasks with multiple local HTML byte sources and asset loading disabled can run two fresh contexts at once. URL, asset-enabled and single-page work remains serial. Chromium samples the DOM and control measurements together. The concurrent path checks whether those observations shifted while capturing accessibility or a requested screenshot. A detected shift gets one more capture attempt. If the views keep moving, that page's browser side is `stale` and its comparison remains `incomplete`. A late change can still arrive after the capture window.

## Compare a research claim

`genesis_senses.web.research(entries)` groups observations using the comparison key chosen by the caller. Each entry includes `claim`, `source`, `revision`, `location` and `value`. Optionally include the publisher's `canonical` HTTPS URL observed during discovery. The helper retains each value and source location, marks unequal JSON values as `conflicting_values`, and reports canonical addresses shared by multiple source IDs. The caller decides whether two values have comparable units, products and dates. A canonical address is publisher metadata and can be inaccurate.
