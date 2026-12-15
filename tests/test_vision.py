import importlib.util
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import zlib

from genesis_senses.errors import SensesError
from genesis_senses import run, vision


PIL_AVAILABLE = importlib.util.find_spec("PIL") is not None
PDFIUM_AVAILABLE = importlib.util.find_spec("pypdfium2") is not None


def pdf_sample(*, mixed=False):
    stream = b"BT /F1 18 Tf 20 150 Td (Visible subtotal) Tj ET\nBT /F1 18 Tf 3 Tr 20 90 Td (Hidden total 1890) Tj ET"
    resources = b"/Font << /F1 4 0 R >>"
    if mixed:
        resources += b" /XObject << /Im1 6 0 R >>"
        stream += b"\nq 120 0 0 48 30 25 cm /Im1 Do Q"
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 240 180] /Resources << " + resources + b" >> /Contents 5 0 R >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"]
    if mixed:
        pixels = zlib.compress(b"\xFF\0\0\xFF")
        objects.append(b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray "
                       b"/BitsPerComponent 8 /Filter /FlateDecode /Length " + str(len(pixels)).encode() +
                       b" >>\nstream\n" + pixels + b"\nendstream")
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(str(index).encode() + b" 0 obj\n" + obj + b"\nendobj\n")
    start = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(output)


def read(content, suffix, mode="extract", selector=None, options=None, settings=None):
    return vision.read(content, suffix, mode=mode, selector=selector or {}, options=options or {}, settings=settings or {})


class VisionTest(TestCase):
    def test_svg_separates_xml_text_and_visibility_and_never_fetches(self):
        svg = b'''<svg xmlns="http://www.w3.org/2000/svg" width="120" height="70" viewBox="0 0 120 70">
          <text id="shown" x="10" y="20">Blue panel</text>
          <g style="display:none"><text x="10" y="45">Hidden value</text></g>
          <image href="https://site.invalid/not-requested.png"/>
          <script>alert("script")</script></svg>'''
        found = read(svg, ".svg")
        self.assertEqual([r["value"] for r in found], ["Blue panel", "Hidden value"])
        self.assertEqual(found[0]["location"]["point"], [10.0, 20.0])
        self.assertEqual(found[1]["uncertainty"]["visibility"], "hidden_by_attribute")
        self.assertIn("xml", found[0]["method"])
        with self.assertRaises(SensesError) as seen:
            read(b'<!DOCTYPE svg [<!ENTITY x "boom">]><svg>&x;</svg>', ".svg")
        self.assertEqual(seen.exception.code, "invalid_source")

    @skipUnless(PDFIUM_AVAILABLE and PIL_AVAILABLE, "optional PDFium and Pillow unavailable")
    def test_pdf_reports_text_and_hidden_render_status_independently(self):
        observations = read(pdf_sample(), ".pdf")
        extracted = [x for x in observations if x["method"] == "pdfium.text"]
        self.assertEqual([x["value"] for x in extracted], ["Visible subtotal", "Hidden total 1890"])
        hidden = [x for x in observations if x["method"] == "pdfium.visibility" and x["value"]["status"] == "mismatch"]
        self.assertEqual(len(hidden), 1)
        self.assertEqual(hidden[0]["location"], extracted[1]["location"])
        self.assertTrue(hidden[0]["value"]["extracted_from_text"])
        self.assertIs(hidden[0]["value"]["visible_in_render"], False)
        self.assertEqual(hidden[0]["location"]["page"], 1)
        self.assertEqual(len(hidden[0]["location"]["bbox"]), 4)
        self.assertIs(extracted[1]["uncertainty"]["visible_in_render"], False)
        self.assertEqual(extracted[1]["uncertainty"]["visibility_status"], "mismatch")
        self.assertIsNone(extracted[0]["uncertainty"]["visible_in_render"])
        crop = read(pdf_sample(), ".pdf", selector={"page": 1, "bbox": [0, 65, 240, 180]}, options={"ocr": "never"})
        self.assertEqual([x["value"] for x in crop if x["method"] == "pdfium.text"], ["Hidden total 1890"])
        self.assertIs(type(read(pdf_sample(), ".pdf", mode="discover")[0]["method_version"]), str)

    @skipUnless(PDFIUM_AVAILABLE and PIL_AVAILABLE, "optional PDFium and Pillow unavailable")
    def test_hidden_text_keeps_visibility_when_budget_omits_followup_row(self):
        with TemporaryDirectory() as directory:
            (Path(directory) / "sample.pdf").write_bytes(pdf_sample())
            request = {"source": {"id": "sample", "path": "sample.pdf"},
                       "selector": {"page": 1, "bbox": [0, 65, 240, 180]}, "options": {"ocr": "never"}}
            complete = run("extract", request, root=directory)
            self.assertEqual(len(complete["observations"]), 2)
            first = complete["observations"][0]
            budget = len(json.dumps([first], ensure_ascii=False, separators=(",", ":")).encode())
            limited = run("extract", request | {"budget": budget}, root=directory)
        self.assertTrue(limited["ok"])
        self.assertTrue(limited["truncated"])
        self.assertEqual(len(limited["observations"]), 1)
        [extraction] = limited["observations"]
        self.assertEqual(extraction["value"], "Hidden total 1890")
        self.assertIs(extraction["uncertainty"]["visible_in_render"], False)
        self.assertEqual(extraction["uncertainty"]["basis"], "non_painting_text_mode")

    @skipUnless(PDFIUM_AVAILABLE and PIL_AVAILABLE, "optional PDFium and Pillow unavailable")
    def test_mixed_pdf_routes_ocr_to_image_with_or_without_selected_box(self):
        recognized = [{"kind": "extraction", "location": {"bbox": [3, 5, 19, 20], "unit": "px", "line": 1, "word": 1},
                       "method": "tesseract.tsv", "method_version": "5.3.4", "value": "REGION", "limitations": []}]
        with patch.object(vision, "ocr_image", side_effect=lambda *_args, **_options: [
                recognized[0] | {"location": dict(recognized[0]["location"])}]) as ocr:
            full = read(pdf_sample(mixed=True), ".pdf")
            selected = read(pdf_sample(mixed=True), ".pdf", selector={"bbox": [30, 107, 150, 155]})
        self.assertEqual(ocr.call_count, 2)
        self.assertTrue(any(r["method"] == "pdfium.text" and r["value"] == "Visible subtotal" for r in full))
        found = [r for r in full if r["method"] == "tesseract.tsv"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["value"], "REGION")
        self.assertEqual(selected[0]["location"], found[0]["location"])
        self.assertGreater(found[0]["location"]["bbox"][1], 107)

    @skipUnless(PIL_AVAILABLE, "optional Pillow unavailable")
    def test_image_ocr_crop_returns_original_pixel_coordinates(self):
        from PIL import Image

        picture = io.BytesIO()
        Image.new("RGB", (100, 80), "white").save(picture, "PNG")
        recognized = [{"kind": "extraction", "location": {"bbox": [1, 2, 9, 12], "unit": "px", "line": 1, "word": 1},
                       "method": "tesseract.tsv", "method_version": "5.3.4", "value": "EVIDENCE", "limitations": []}]
        with patch.object(vision, "ocr_image", return_value=recognized) as ocr:
            actual = read(picture.getvalue(), ".png", selector={"bbox": [10, 20, 60, 70]},
                          options={"ocr": "always", "languages": ["tur", "eng"]}, settings={"tesseract": "/usr/bin/true"})
        self.assertEqual(ocr.call_args.kwargs["languages"], ("tur", "eng"))
        self.assertEqual(actual[0]["location"]["bbox"], [11, 22, 19, 32])
        result = read(picture.getvalue(), ".png", mode="discover")
        self.assertEqual(result[0]["value"]["width"], 100)

    @skipUnless(PIL_AVAILABLE, "optional Pillow unavailable")
    def test_pixel_measures_stored_rgba_without_profile_or_orientation_transform(self):
        from PIL import Image

        picture = Image.new("RGBA", (3, 2), (0, 0, 0, 255))
        picture.putpixel((1, 0), (20, 110, 205, 17))
        exif = picture.getexif()
        exif[274] = 6
        stored = io.BytesIO()
        picture.save(stored, "PNG", exif=exif, icc_profile=b"synthetic ICC profile bytes")
        with patch.object(vision, "ocr_image") as ocr:
            [sample] = read(stored.getvalue(), ".png", selector={"pixel": [1, 0]})
        ocr.assert_not_called()
        self.assertEqual(sample["kind"], "measurement")
        self.assertEqual(sample["location"], {"xy": [1, 0], "bbox": [1, 0, 2, 1], "unit": "px"})
        self.assertEqual(sample["value"], {"pixel": "#146ecd", "rgb": [20, 110, 205], "alpha": 17})
        self.assertEqual(sample["uncertainty"]["color_profile"], "embedded_profile_not_applied")
        self.assertFalse(sample["uncertainty"]["orientation_applied"])

    @skipUnless(PIL_AVAILABLE, "optional Pillow unavailable")
    def test_pixel_supports_palette_transparency_and_rejects_invalid_coordinates(self):
        from PIL import Image

        picture = Image.new("P", (2, 2), 0)
        picture.putpalette([255, 128, 0, 2, 4, 8] + [0] * 762)
        stored = io.BytesIO()
        picture.save(stored, "PNG", transparency=0)
        content = stored.getvalue()
        [sample] = read(content, ".png", selector={"pixel": [0, 1]}, options={"ocr": "never"})
        self.assertEqual(sample["value"], {"pixel": "#ff8000", "rgb": [255, 128, 0], "alpha": 0})
        metadata = read(content, ".png", selector={"bbox": [0, 1, 1, 2]}, options={"ocr": "never"})
        self.assertEqual(metadata[0]["method"], "pillow.metadata")
        for selector, expected in (({"pixel": [True, 1]}, "invalid_request"),
                                   ({"pixel": [2, 0]}, "not_found"),
                                   ({"pixel": [0, 0], "bbox": [0, 0, 1, 1]}, "invalid_request")):
            with self.subTest(selector=selector), self.assertRaises(SensesError) as seen:
                read(content, ".png", selector=selector)
            self.assertEqual(seen.exception.code, expected)

    @skipUnless(PIL_AVAILABLE, "optional Pillow unavailable")
    def test_unsigned_16_bit_grayscale_pixel_is_scaled_and_bound_to_source_revision(self):
        from hashlib import sha256
        from PIL import Image

        stored = io.BytesIO()
        image = Image.new("I;16", (2, 1), 0)
        image.putpixel((1, 0), 32_768)
        image.save(stored, "PNG")
        data = stored.getvalue()
        with TemporaryDirectory() as directory:
            (Path(directory) / "sample.png").write_bytes(data)
            result = run("extract", {"source": {"id": "pixel", "path": "sample.png"},
                                     "selector": {"pixel": [1, 0]}}, root=directory)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["source"], {"id": "pixel", "revision": sha256(data).hexdigest()})
        [sample] = result["observations"]
        self.assertEqual(sample["value"], {"pixel": "#808080", "rgb": [128, 128, 128], "alpha": 255})
        self.assertEqual(sample["source"], result["source"])

        scientific = io.BytesIO()
        Image.new("I", (1, 1), 32_768).save(scientific, "TIFF")
        with self.assertRaises(SensesError) as seen:
            read(scientific.getvalue(), ".tiff", selector={"pixel": [0, 0]})
        self.assertEqual(seen.exception.code, "unsupported")

    def test_tsv_marks_uncertain_tokens_and_preserves_line_groups(self):
        tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
               "5\t1\t1\t1\t1\t1\t10\t20\t4\t6\t52.2\tI8\n"
               "5\t1\t1\t1\t2\t1\t20\t30\t4\t6\t93.0\tGREEN\n")
        rows = vision._tsv(tsv, "5.3.4")
        self.assertEqual([row["kind"] for row in rows], ["uncertainty", "extraction"])
        self.assertEqual(rows[0]["location"]["bbox"], [10, 20, 14, 26])
        self.assertEqual(rows[1]["location"]["line"], 2)

    def test_invalid_bbox_cannot_trigger_recognition(self):
        with patch.object(vision, "ocr_image") as ocr, self.assertRaises(SensesError) as seen:
            read(b"image", ".png", selector={"bbox": [0, 0, 0, 2]}, options={"ocr": "always"})
        self.assertEqual(seen.exception.code, "invalid_request")
        ocr.assert_not_called()

    def test_unconfigured_ocr_is_unavailable(self):
        with TemporaryDirectory() as directory, self.assertRaises(SensesError) as seen:
            vision.ocr_image(b"image", settings={"tessdata": str(Path(directory))}, languages=("nonexistent",))
        self.assertIn(seen.exception.code, {"invalid_request", "unavailable"})
