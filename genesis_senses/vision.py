"""Local PDF, image and SVG evidence with explicit visibility and coordinates."""

import csv
from contextlib import closing
from ctypes import c_int
from io import BytesIO, StringIO
from math import ceil, floor, isfinite
from pathlib import Path
import re
import subprocess
from xml.etree import ElementTree

from .errors import SensesError


IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF", ".webp": "WEBP",
                 ".gif": "GIF", ".bmp": "BMP"}
SUFFIXES = (".pdf", ".svg", *IMAGE_FORMATS)
MAX_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 12_000_000
OCR_CONFIDENCE = 70.0
OCR_DPI = 180


def _check(condition, message, code="invalid_request"):
    if not condition:
        raise SensesError(code, message)


def _observation(kind, location, value, method, version, limitations=(), **extra):
    return dict(kind=kind, location=location, value=value, method=method, method_version=str(version),
                limitations=list(limitations), **extra)


def _bbox(value):
    if value is None:
        return None
    _check(type(value) is list and len(value) == 4 and all(type(n) in (int, float) and abs(n) <= 1_000_000
                                                          for n in value), "Invalid bounding box")
    _check(0 <= value[0] < value[2] and 0 <= value[1] < value[3], "Invalid bounding box")
    return value


def _options(options):
    _check(options.keys() <= {"ocr", "languages"}, "Unknown vision option")
    mode = options.get("ocr", "auto")
    languages = options.get("languages", ["eng"])
    _check(type(mode) is str and mode in ("auto", "always", "never"), "Unknown OCR mode")
    _check(type(languages) is list and 1 <= len(languages) <= 4, "Invalid OCR languages")
    _languages(languages)
    return mode, tuple(languages)


def _languages(languages):
    _check(type(languages) in (list, tuple) and 1 <= len(languages) <= 4 and all(
        type(key) is str and re.fullmatch(r"[a-z][a-z0-9_]{1,15}", key) for key in languages
    ) and len(set(languages)) == len(languages), "Invalid OCR languages")


def _configuration(settings, languages):
    binary = settings.get("tesseract")
    data = settings.get("tessdata")
    _check(type(binary) is str and type(data) is str, "Configure a local Tesseract executable and language directory", "unavailable")
    executable, directory = Path(binary), Path(data)
    _check(executable.is_absolute() and directory.is_absolute() and executable.is_file() and directory.is_dir(),
           "The configured OCR executable or language directory is unavailable", "unavailable")
    _check(all((directory / f"{language}.traineddata").is_file() for language in languages),
           "Requested OCR language data is unavailable", "unavailable")
    return str(executable), str(directory)


def _execute(command, content=None):
    try:
        result = subprocess.run(command, input=content, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={"LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"}, timeout=25, check=False)
    except subprocess.TimeoutExpired:
        raise SensesError("limit", "OCR exceeded the per-image time limit") from None
    except OSError:
        raise SensesError("unavailable", "The configured OCR executable could not be started") from None
    _check(result.returncode == 0, "Tesseract could not process this image", "unavailable")
    _check(len(result.stdout) <= 4 * 1024 * 1024, "OCR output exceeds the size limit", "limit")
    try:
        return result.stdout.decode("utf-8")
    except UnicodeError:
        raise SensesError("invalid_source", "Tesseract returned invalid UTF-8") from None


def _tsv(text, version):
    fields = {"level", "page_num", "block_num", "par_num", "line_num", "word_num", "left", "top", "width", "height", "conf", "text"}
    reader = csv.DictReader(StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)
    _check(reader.fieldnames and set(reader.fieldnames) == fields, "Invalid OCR output", "invalid_source")
    lines, observations = {}, []
    try:
        for row in reader:
            if row["level"] != "5" or not row["text"] or not row["text"].strip():
                continue
            left, top, width, height = (int(row[key]) for key in ("left", "top", "width", "height"))
            confidence = float(row["conf"])
            _check(left >= 0 and top >= 0 and width > 0 and height > 0 and 0 <= confidence <= 100,
                   "Invalid OCR token geometry or confidence", "invalid_source")
            group = tuple(int(row[key]) for key in ("page_num", "block_num", "par_num", "line_num"))
            word = int(row["word_num"])
            _check(all(number > 0 for number in (*group, word)), "Invalid OCR location", "invalid_source")
            line = lines.setdefault(group, len(lines) + 1)
            reliable = confidence >= OCR_CONFIDENCE
            observations.append(_observation(
                "extraction" if reliable else "uncertainty",
                {"bbox": [left, top, left + width, top + height], "unit": "px", "line": line, "word": word},
                row["text"].strip(), "tesseract.tsv", version,
                ("Recognition confidence is an engine score, not a probability.",)
                + (() if reliable else ("Low-confidence candidate. Check the source image.",)),
                uncertainty={"confidence": round(confidence, 2), "scale": [0, 100]}))
    except (TypeError, ValueError, csv.Error):
        raise SensesError("invalid_source", "Invalid OCR output") from None
    return observations


def ocr_image(content: bytes, *, settings: dict, languages=("eng",), psm=6):
    """Read image bytes with local Tesseract and return located token observations."""
    _check(type(content) is bytes and 0 < len(content) <= MAX_BYTES, "Image exceeds OCR input limits", "limit")
    _languages(languages)
    _check(type(psm) is int and psm in (3, 6, 7, 11, 13), "Unsupported OCR segmentation mode")
    executable, directory = _configuration(settings, languages)
    version_output = _execute([executable, "--version"])
    version = re.match(r"tesseract\s+([0-9][a-zA-Z0-9.+-]*)", version_output)
    _check(version, "The configured OCR executable did not identify itself as Tesseract", "unavailable")
    words = _execute([executable, "stdin", "stdout", "--tessdata-dir", directory, "-l", "+".join(languages),
                      "--psm", str(psm), "tsv"], content)
    return _tsv(words, version[1])


def _pillow():
    try:
        import PIL
        from PIL import Image
    except ImportError:
        raise SensesError("unavailable", "Pillow is required for raster evidence") from None
    return Image, PIL.__version__


def _geometry(width, height):
    _check(width > 0 and height > 0 and width * height <= MAX_PIXELS, "Raster exceeds the pixel limit", "limit")


def _crop(box, width, height, scale=(1.0, 1.0)):
    if box is None:
        return (0, 0, width, height)
    x, y = scale
    _check(box[2] * x <= width + 0.01 and box[3] * y <= height + 0.01, "Bounding box extends beyond the source")
    return (floor(box[0] * x), floor(box[1] * y), min(width, ceil(box[2] * x)), min(height, ceil(box[3] * y)))


def _ocr_raster(image, crop, languages, settings, *, page=None, scale=(1.0, 1.0)):
    buffer = BytesIO()
    image.crop(crop).convert("RGB").save(buffer, "PNG")
    rows = ocr_image(buffer.getvalue(), settings=settings, languages=languages, psm=6)
    for row in rows:
        left, top, right, bottom = row["location"]["bbox"]
        _check(0 <= left < right <= crop[2] - crop[0] and 0 <= top < bottom <= crop[3] - crop[1],
               "OCR location extends beyond the submitted image", "invalid_source")
        translated = [left + crop[0], top + crop[1], right + crop[0], bottom + crop[1]]
        row["location"]["bbox"] = translated
        if page is not None:
            row["location"].update(page=page, unit="pt", bbox=[round(pos / scale[i % 2], 3)
                                                                for i, pos in enumerate(translated)])
    return rows


def _ocr_unavailable(location):
    return _observation("uncertainty", location, "OCR unavailable", "vision.ocr-routing", "1",
                        ("Configure a Tesseract executable and matching local language data.",))


def _pixel(image, point, version, content):
    x, y = point
    _check(x < image.width and y < image.height, "Pixel lies outside the raster", "not_found")
    box = [x, y, x + 1, y + 1]
    # Older Pillow decodes unsigned 16-bit grayscale PNG into the generic I mode.
    legacy_png16 = (image.mode == "I" and image.format == "PNG" and content[12:16] == b"IHDR"
                    and content[24:26] == b"\x10\x00")
    grayscale16 = legacy_png16 or image.mode in {"I;16", "I;16B", "I;16L", "I;16N"}
    _check(grayscale16 or image.mode not in {"I", "F"}, "Pixel color has no defined RGB range", "unsupported")
    try:
        if grayscale16:
            sample = image.getpixel((x, y))
            gray = round(sample * 255 / 65535)
            red = green = blue = gray
            alpha = 0 if image.info.get("transparency") == sample else 255
        else:
            red, green, blue, alpha = image.crop(tuple(box)).convert("RGBA").getpixel((0, 0))
    except (OSError, ValueError):
        raise SensesError("invalid_source", "Raster pixel could not be decoded") from None
    profile = "embedded_profile_not_applied" if image.info.get("icc_profile") else "no_embedded_profile"
    return _observation("measurement", {"xy": point, "bbox": box, "unit": "px"},
                        {"pixel": f"#{red:02x}{green:02x}{blue:02x}", "rgb": [red, green, blue], "alpha": alpha},
                        "pillow.pixel", version,
                        ("Decoded 8-bit channels in the stored orientation of the first frame.",
                         "Color management and alpha compositing are not applied."),
                        uncertainty={"color_profile": profile, "orientation_applied": False, "alpha_composited": False})


def _image(content, suffix, mode, selector, options, settings):
    _check(selector.keys() <= {"bbox", "pixel"} and len(selector) <= 1, "Choose one raster selector")
    box = _bbox(selector.get("bbox"))
    strategy, languages = _options(options)
    point = selector.get("pixel")
    if "pixel" in selector:
        _check(type(point) is list and len(point) == 2 and all(type(n) is int and n >= 0 for n in point),
               "Pixel coordinates must be nonnegative integers")
        _check(mode != "discover" and strategy != "always", "Pixel measurement requires inspect or extract without OCR")
    Image, version = _pillow()
    try:
        picture = Image.open(BytesIO(content))
    except (OSError, Image.DecompressionBombError):
        raise SensesError("invalid_source", "Invalid raster image") from None
    with picture:
        width, height = picture.size
        _geometry(width, height)
        _check(picture.format == IMAGE_FORMATS[suffix], "Image bytes do not match the source suffix", "invalid_source")
        if point is not None:
            return [_pixel(picture, point, version, content)]
        metadata = _observation("measurement", {}, {"width": width, "height": height, "format": picture.format,
                                                     "frames": getattr(picture, "n_frames", 1)},
                                "pillow.metadata", version, ("Coordinates use stored image orientation and the first frame.",))
        if mode == "discover" or strategy == "never":
            return [metadata]
        crop = _crop(box, width, height)
        prefix = [metadata] if mode == "inspect" else []
        try:
            rows = _ocr_raster(picture, crop, languages, settings)
        except SensesError as error:
            if strategy != "auto" or error.code != "unavailable":
                raise
            return prefix + [_ocr_unavailable({"bbox": list(crop), "unit": "px"})]
        except OSError:
            raise SensesError("invalid_source", "Raster pixels could not be decoded") from None
        return prefix + rows or [_observation("uncertainty", {"bbox": list(crop), "unit": "px"},
                                               "No text recognized", "vision.ocr-routing", "1")]


def _pdfium():
    try:
        import pypdfium2 as pdfium
    except ImportError:
        raise SensesError("unavailable", "PDFium is required for PDF evidence") from None
    _check(hasattr(pdfium.raw, "FPDFText_GetTextObject"), "A newer PDFium runtime is required", "unavailable")
    return pdfium


def _pdf_box(raw, page, width, height, boxes):
    l = min(box[0] for box in boxes)
    b = min(box[1] for box in boxes)
    r = max(box[2] for box in boxes)
    t = max(box[3] for box in boxes)
    pixels = []
    for x, y in ((l, b), (l, t), (r, b), (r, t)):
        px, py = c_int(), c_int()
        _check(raw.FPDF_PageToDevice(page, 0, 0, round(width * 1000), round(height * 1000), 0, x, y, px, py),
               "PDF coordinates could not be mapped", "invalid_source")
        pixels.append((px.value, py.value))
    xs, ys = zip(*pixels, strict=True)
    return [min(xs) / 1000, min(ys) / 1000, max(xs) / 1000, max(ys) / 1000]


def _native(page, pdfium, width, height):
    """Group native characters by text line and whether the paint mode is invisible."""
    raw = pdfium.raw
    non_painting = {raw.FPDF_TEXTRENDERMODE_INVISIBLE, raw.FPDF_TEXTRENDERMODE_CLIP}
    with closing(page.get_textpage()) as text:
        size = text.count_chars()
        _check(0 <= size <= 60_000, "PDF page has too many text characters", "limit")
        letters, boxes, hidden = [], [], False

        def entry():
            if boxes and (value := "".join(letters).strip()):
                return value, _pdf_box(raw, page, width, height, boxes), hidden
            return None

        for i in range(size):
            point = raw.FPDFText_GetUnicode(text, i)
            if point in (10, 13):
                if item := entry():
                    yield item
                letters, boxes = [], []
                continue
            if not 32 <= point <= 0x10FFFF or 0xD800 <= point <= 0xDFFF:
                continue
            char = chr(point)
            if char.isspace():
                letters.append(char)
                continue
            obj = raw.FPDFText_GetTextObject(text, i)
            concealed = bool(obj) and raw.FPDFTextObj_GetTextRenderMode(obj) in non_painting
            if boxes and concealed != hidden:
                if item := entry():
                    yield item
                letters, boxes = [], []
            hidden = concealed
            letters.append(char)
            try:
                coordinates = text.get_charbox(i)
            except pdfium.PdfiumError:
                continue
            if all(isfinite(value) for value in coordinates):
                boxes.append(coordinates)
        if item := entry():
            yield item


def _intersects(first, second):
    return (min(first[2], second[2]) > max(first[0], second[0])
            and min(first[3], second[3]) > max(first[1], second[1]))


def _pixel_bounds(box, size, scale):
    max_x, max_y = size
    x, y = scale
    return (max(0, floor(box[0] * x)), max(0, floor(box[1] * y)), min(max_x, ceil(box[2] * x)),
            min(max_y, ceil(box[3] * y)))


def _ink(image, bounds):
    return bounds[0] < bounds[2] and bounds[1] < bounds[3] and any(
        lo != hi for lo, hi in image.crop(bounds).getextrema())


def _normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def _corroborated(text, box, ocr):
    lines = {}
    for item in ocr:
        if item["kind"] == "extraction" and _intersects(box, item["location"]["bbox"]):
            lines.setdefault(item["location"]["line"], []).append(item["value"])
    value = _normalized(text)
    return bool(value) and any(value == _normalized(" ".join(line)) for line in lines.values())


def _auto_crop(page, pdfium, image, crop, width, height, scale, native, drawn):
    if not _ink(image, crop):
        return None
    if not native or not any(drawn) or all(hidden for _, _, hidden in native):
        return crop

    def clipped(box):
        x0, y0, x1, y1 = _pixel_bounds(box, image.size, scale)
        return max(x0, crop[0]), max(y0, crop[1]), min(x1, crop[2]), min(y1, crop[3])

    candidates = [clipped(coords) for (_, coords, hidden), ink in zip(native, drawn, strict=True) if hidden and ink]
    for index, obj in enumerate(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])):
        if index == 400:
            return crop
        native_box = obj.get_bounds()
        _check(all(isfinite(coord) for coord in native_box), "Invalid PDF image geometry", "invalid_source")
        candidates.append(clipped(_pdf_box(pdfium.raw, page, width, height, [native_box])))
    visible = [bounds for bounds in candidates if _ink(image, bounds)]
    if not visible:
        return None
    columns = list(zip(*visible, strict=True))
    return (min(columns[0]), min(columns[1]), max(columns[2]), max(columns[3]))


def _page_evidence(page, number, mode, box, strategy, languages, settings, pdfium):
    width, height = page.get_size()
    _check(isfinite(width) and isfinite(height), "Invalid PDF page dimensions", "invalid_source")
    _geometry(ceil(width * OCR_DPI / 72), ceil(height * OCR_DPI / 72))
    bounds = [0, 0, width, height]
    selected = bounds if box is None else box
    _check(selected[2] <= width and selected[3] <= height, "Bounding box extends beyond the page")
    version = str(pdfium.PDFIUM_INFO)
    native = [(text, coords, hidden) for text, coords, hidden in _native(page, pdfium, width, height)
              if box is None or _intersects(coords, selected)]
    rows = []
    if mode == "inspect":
        rows.append(_observation("measurement", {"page": number}, {"width": width, "height": height,
                                                                     "rotation": page.get_rotation()},
                                 "pdfium.page", version, unit="pt"))
    _pillow()
    with closing(page.render(scale=OCR_DPI / 72)) as bitmap:
        image = bitmap.to_pil().convert("RGB")
        scale = image.width / width, image.height / height
        crop = _crop(selected, *image.size, scale)
        drawn = [_ink(image, _pixel_bounds(coords, image.size, scale)) for _, coords, _ in native]
        ocr = []
        ocr_crop = None
        if strategy == "always":
            ocr_crop = crop
        elif strategy == "auto":
            ocr_crop = _auto_crop(page, pdfium, image, crop, width, height, scale, native, drawn)
        if ocr_crop is not None:
            try:
                ocr = _ocr_raster(image, ocr_crop, languages, settings, page=number, scale=scale)
            except SensesError as error:
                if strategy != "auto" or error.code != "unavailable":
                    raise
                ocr = [_ocr_unavailable({"page": number, "bbox": selected, "unit": "pt"})]

        for (text, coords, hidden), ink in zip(native, drawn, strict=True):
            location = {"page": number, "bbox": coords, "unit": "pt"}
            if hidden or not ink:
                status, visible = "mismatch", False
                reason = "non_painting_text_mode" if hidden else "uniform_or_outside_render"
            elif _corroborated(text, coords, ocr):
                status, visible, reason = "corroborated", True, "located_ocr_agreement"
            else:
                status, visible, reason = "unconfirmed", None, "ink_without_text_confirmation"
            visibility = ({} if visible is True else {"uncertainty": {"visibility_status": status,
                                                                       "visible_in_render": visible, "basis": reason}})
            rows.append(_observation("extraction", location, text, "pdfium.text", version,
                                     ("Native PDF text layer. Visibility concerns the selected rendering.",), **visibility))
            rows.append(_observation("measurement", location, {"status": status, "visible_in_render": visible,
                                                                  "extracted_from_text": True, "basis": reason},
                                     "pdfium.visibility", version,
                                     ("Visibility concerns this rendering and does not establish factual accuracy.",)))
    return rows + ocr


def _pdf(content, mode, selector, options, settings):
    _check(selector.keys() <= {"page", "bbox"}, "Unknown PDF selector")
    page_number = selector.get("page", 1)
    _check(type(page_number) is int and page_number >= 1, "Invalid PDF page number")
    box = _bbox(selector.get("bbox"))
    strategy, languages = _options(options)
    pdfium = _pdfium()
    try:
        with closing(pdfium.PdfDocument(content)) as doc:
            page_count = len(doc)
            _check(page_number <= page_count, "PDF page was not found", "not_found")
            if mode == "discover":
                return [_observation("measurement", {}, {"pages": page_count}, "pdfium.document", pdfium.PDFIUM_INFO,
                                     ("Inspect a selected page for positioned evidence.",))]
            with closing(doc[page_number - 1]) as page:
                return _page_evidence(page, page_number, mode, box, strategy, languages, settings, pdfium)
    except pdfium.PdfiumError:
        raise SensesError("invalid_source", "PDF could not be decoded") from None


def _element_name(element):
    return element.tag.rsplit("}", 1)[-1]


def _number(value):
    if value is None or not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", value):
        return None
    value = float(value)
    return value if isfinite(value) else None


def _svg(content, mode, selector, options):
    _check(selector.keys() <= {"element"} and not options, "Unknown SVG selector or option")
    element_id = selector.get("element")
    _check(element_id is None or type(element_id) is str and 0 < len(element_id) <= 128, "Invalid SVG element selector")
    _check(b"\0" not in content and not re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", content, re.IGNORECASE),
           "DTD and entity declarations are not supported", "invalid_source")
    try:
        root = ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError):
        raise SensesError("invalid_source", "Invalid SVG XML") from None
    _check(root.tag in {"svg", "{http://www.w3.org/2000/svg}svg"}, "Invalid SVG root", "invalid_source")
    elements = list(root.iter())
    _check(len(elements) <= 20_000, "SVG has too many elements", "limit")
    metadata = _observation("measurement", {}, {"elements": len(elements), "width": root.get("width"),
                                                  "height": root.get("height"), "view_box": root.get("viewBox")},
                            "svg.xml", "1", ("XML structure only. Rendered layout and CSS are not evaluated.",))
    if mode == "discover":
        return [metadata]

    positions = {element: index for index, element in enumerate(elements, 1)}
    rows = [metadata] if mode == "inspect" and element_id is None else []
    pending = [(root, False, None)]
    found = False
    while pending:
        node, ancestor_hidden, parent_id = pending.pop()
        tag = _element_name(node)
        if tag in {"script", "style", "foreignObject"}:
            continue
        style = dict((key.strip().lower(), value.strip().lower()) for part in node.get("style", "").split(";")
                     if ":" in part for key, value in (part.split(":", 1),))
        hidden = (ancestor_hidden or tag in {"defs", "symbol", "clipPath", "mask"}
                  or style.get("display", node.get("display")) == "none"
                  or style.get("visibility", node.get("visibility")) in {"hidden", "collapse"}
                  or _number(style.get("opacity", node.get("opacity"))) == 0)
        own_id = node.get("id", parent_id)
        found |= element_id is not None and own_id == element_id
        if tag in {"text", "tspan", "textPath"} and (element_id is None or own_id == element_id):
            value = " ".join("".join([node.text or "", *(child.tail or "" for child in node)]).split())
            if value:
                point = [_number(node.get(axis)) for axis in ("x", "y")]
                location = {"element_index": positions[node], "point": point, "unit": "svg_user"}
                if own_id is not None:
                    location["element"] = own_id
                rows.append(_observation("extraction", location, value, "svg.xml.text", "1",
                                         ("XML text and local coordinates; CSS, transforms and pixels are not evaluated.",),
                                         uncertainty={"visibility": "hidden_by_attribute" if hidden else "render_not_checked"}))
        pending.extend((child, hidden, own_id) for child in reversed(node))
    _check(element_id is None or found, "SVG element was not found", "not_found")
    return rows


def read(content: bytes, suffix: str, *, mode: str, selector: dict, options: dict, settings: dict) -> list[dict]:
    """Expose located evidence without resolving paths referenced by the source."""
    _check(type(content) is bytes and 0 < len(content) <= MAX_BYTES, "Vision input exceeds the byte limit", "limit")
    _check(suffix in SUFFIXES, "Unsupported vision source", "unsupported")
    _check(mode in ("discover", "inspect", "extract"), "Unsupported vision mode")
    if suffix == ".svg":
        return _svg(content, mode, selector, options)
    if suffix == ".pdf":
        return _pdf(content, mode, selector, options, settings)
    return _image(content, suffix, mode, selector, options, settings)
