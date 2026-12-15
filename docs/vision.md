# PDF and vision evidence

The `vision` extra installs Pillow and PDFium. Tesseract and its language data are optional local runtime dependencies. Senses loads these dependencies only for the selected provider and does not fetch them during observation.

The provider accepts PDF, PNG, JPEG, TIFF, WebP, GIF, BMP and SVG. `discover` returns technical metadata. PDF `inspect` adds page size and rotation to positioned observations. Image `inspect` adds stored dimensions and frame count. `extract` returns positioned content for the selected page, image region or SVG element.

## PDF and raster coordinates

```json
{
  "source": {"id": "sample", "path": "sample.pdf"},
  "selector": {"page": 1, "bbox": [18, 24, 340, 240]},
  "options": {"ocr": "auto", "languages": ["tur", "eng"]}
}
```

The page selector defaults to page 1 and uses one-based numbering. `bbox` is optional and uses `[left, top, right, bottom]` in top-left page coordinates. PDF positions use displayed points and follow page rotation. OCR image positions use stored pixels and the first frame. Raster images take the same optional box in pixels and omit `page`. A crop still returns positions in the original coordinate system.

| OCR mode | Behavior |
|---|---|
| `auto` | Runs OCR on scans, on embedded images in hybrid pages, and where native invisible text overlaps ink. It restricts recognition to candidate regions inside the selected box. Missing OCR produces an uncertainty observation when recognition is needed. |
| `always` | Runs OCR in the selected region and reports a missing executable or language pack as unavailable. |
| `never` | Collects native PDF text and visibility observations or raster metadata. |

Set trusted `tesseract` and `tessdata` settings to absolute paths to the executable and directory containing `.traineddata` files. The default language is `eng`. Explicit lists, such as `['tur', 'eng']`, determine Tesseract language order. Use Tesseract 5 with matching local language data. OCR observations preserve line and word groups and carry the engine's confidence score. Tokens below 70 are uncertainty observations. A higher engine score alone cannot verify a value.

`pdfium.text` reports the native text layer. Its `uncertainty` includes `visibility_status`, `visible_in_render` and `basis` when an extraction is invisible or unconfirmed, so a response budget can retain the warning with the value. A separate `pdfium.visibility` observation describes the rendering. Non-painting text or a uniform or off-page region returns `mismatch`. Agreement with positioned OCR can return `corroborated`. Ink without corroboration remains `unconfirmed`, because another mark can occupy that region. Visibility refers to the selected PDFium render at 180 DPI. Other viewers may differ. Native text and the visual observation can be inspected at the same coordinates.

## Pixel color

For a raster source, use `inspect` or `extract` with `selector: {"pixel": [3, 5]}`. Coordinates are zero-based from the upper-left corner of the stored first frame. The measurement returns `location.xy`, a one-pixel bounding box and decoded 8-bit `value.rgb` channels, `value.alpha` and `value.pixel` as lowercase `#rrggbb`. Opaque pixels have alpha 255. Unsigned 16-bit grayscale samples are scaled to this range. Scientific integer and floating samples without a defined display range are unsupported.

Pixel measurement uses no OCR. It preserves EXIF orientation as stored, leaves any ICC profile unapplied and reports alpha without compositing. The uncertainty fields surface these viewing limits. A color-managed viewer may show different values.

## SVG

`discover` reports XML dimensions and the view box. `extract` returns SVG text nodes with their element index and local `x` and `y`, when available. `selector: {"element": "label"}` selects an XML ID. Explicit `display`, `visibility`, or zero opacity attributes and inline styles can mark text hidden. External resources are not resolved. SVG XML observation does not evaluate stylesheet rules, transforms, or the final pixels.
