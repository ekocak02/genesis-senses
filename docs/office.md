# Office document provider

The standard-library provider reads XLSX, DOCX, PPTX, ODS, ODT and ODP from the byte snapshot supplied by the engine. It starts no renderer and opens no referenced resources. The source digest in the response is the digest of the original package.

| Format | Discover | Inspect | Extract |
| --- | --- | --- | --- |
| XLSX, ODS | Sheet names and declared visibility | Sheet structure, or a cell's value type, formula, stored cache, display and visibility | Stored cell value, stored formula or display representation |
| DOCX, ODT | Main-body paragraph and table counts | A paragraph, table dimensions or a table cell | Main-body paragraph or table-cell text |
| PPTX, ODP | Slide count | Shape list size and slide visibility, or a shape's stored text, bounds and geometric clipping | Stored shape text |

## Selectors

All indexes are one-based. A spreadsheet cell uses its own native address. Use exact sheet names and the same source revision across calls.

```json
{"sheet": "Sales", "cell": "E42"}
```

An optional `view` selects `value` (default), `formula` or `display` for extraction. Cell inspection returns all available representations together. A missing saved value returns `null` with an uncertainty observation. A saved formula result can be stale. XLSX display text is a formatting estimate for a limited set of number formats, including common decimal and percent formats. ODS display text comes from the stored text runs. The provider cannot certify the appearance in an Office application. Hidden sheet, row or column flags describe the source's presentation and do not grant permission. Default extraction skips hidden spreadsheet records. Explicit native addresses can inspect an authorized hidden cell.

### Independent XLSX formula checks

Use `inspect` on one cell to get `formula_check` when an XLSX formula is present. The check accepts decimal literals, including scientific notation within numeric limits, and direct same-sheet A1 references to stored numeric literals. Absolute references, parentheses, unary signs and binary `+`, `-`, `*` and `/` are supported. `SUM(A1:B2)` accepts one rectangular range on the same sheet and requires a stored numeric literal in every cell. It visits cells in row order, regardless of the order of the two corners. There is a shared budget of 64 cell uses per formula, including repeats and direct references. A range beyond the remaining budget returns `uncertain` with `reason` set to `range_limit` before any cells in that range are read.

The parser accepts at most 256 characters, 64 tokens and eight nested groups. Arithmetic is exact within a 34-digit decimal context. Empty cells, nonnumeric values, formula or circular references, nonterminating divisions, out-of-range arithmetic, named or external references and other function or range syntax return `uncertain` with no computed value. The check does not skip missing or text cells as some spreadsheet functions do. ODS formulas retain their stored representation.

The check reports exact decimal strings in `computed` and `cached`, and the input addresses in `references`. Its status is `match`, `mismatch`, `missing_cache` or `uncertain`. A mismatch adds a separate `inference` observation and leaves the stored value and formatting estimate intact. Office engines may use different arithmetic or display rules. `extract` returns the requested stored representation without running this check.

In the synthetic example, B2 stores `17` and C2 stores `=B2*2` with a saved value of `9`. The independent check yields `34`. LibreOffice Calc 24.2.7.2 printed `9` from the same workbook snapshot, and OCR of the printed raster also found `9`. The `display` field remains a formatting estimate. The print and OCR evidence comes from the separate rendering test.

```json
{"paragraph": 1}
```

```json
{"table": 1, "row": 2, "column": 1}
```

Use just `table` to inspect its row lengths. Paragraphs and tables are individually numbered in the main body. Cell coordinates refer to physical table cells. Header, footer, nested section and full render layout are outside this text view. Explicitly hidden DOCX runs are marked in limitations when present in the selected paragraph or cell.

```json
{"slide": 1, "shape": 1}
```

Use just `slide` to inspect its shape count and available slide dimensions. Shape geometry outside the slide canvas is reported separately from stored shape text. Group transforms, inherited or rotated geometry, overlapping shapes and text overflowing inside a box require an independent render check. An empty `extract` selector samples up to twelve items from the first visible spreadsheet sheet, main document body or first slide.

## Boundaries

Encrypted Office, old binary DOC/XLS/PPT, unsupported XML variants and render-only claims require another provider or explicit host-side conversion. Conversions create a new representation and may recalculate formulas or omit structural locations. The native Office provider bounds ZIP entry count, declared payload size and XML member size, rejects duplicate members and XML document types, and does not run macros or visit external locations. The engine applies filesystem scope and response budgets separately.
