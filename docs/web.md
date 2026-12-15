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

For an important field, `genesis_senses.web.compare_views()` can preserve both views in one result. It takes caller-supplied HTML bytes or a public HTTPS URL and a specific element ID. It acquires the initial bytes once and records their `source_revision`. The rendered evidence has its own revision and locations.

```python
from genesis_senses.web import compare_views

result = compare_views(
    html_bytes,
    selector={"id": "price"},
    browser=True,
    settings={"chromium": trusted_chromium_path},
)
```

A URL requires an explicit `allow_hosts` entry. A browser run requires `browser=True`. Subresources require `browser_assets=True` as well. The result preserves the `static` and `browser` observations. `status` is `different`, `same`, or `no_evidence` after a render. It is `incomplete` when the browser was disabled or could not produce a view. Review changed values against the two source locations before relying on either one.

## Compare a research claim

`genesis_senses.web.research(entries)` groups observations using the comparison key chosen by the caller. Each entry includes `claim`, `source`, `revision`, `location` and `value`. Optionally include the publisher's `canonical` HTTPS URL observed during discovery. The helper retains each value and source location, marks unequal JSON values as `conflicting_values`, and reports canonical addresses shared by multiple source IDs. The caller decides whether two values have comparable units, products and dates. A canonical address is publisher metadata and can be inaccurate.
