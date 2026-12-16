from io import BytesIO
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from genesis_senses import office, run
from genesis_senses.errors import SensesError


S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
O = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
T = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
X = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
D = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
ST = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"


def pack(entries):
    result = BytesIO()
    with ZipFile(result, "w", ZIP_DEFLATED) as output:
        for name, body in entries.items():
            output.writestr(name, body)
    return result.getvalue()


def xlsx_entries():
    return {
        "xl/workbook.xml": f'<workbook xmlns="{S}" xmlns:r="{R}"><sheets>'
                           '<sheet name="Sales" sheetId="1" r:id="r1"/>'
                           '<sheet name="Hidden" sheetId="2" state="veryHidden" r:id="r2"/></sheets>'
                           '<calcPr calcMode="manual" fullCalcOnLoad="1"/></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{PR}">'
                                     f'<Relationship Id="r1" Type="{R}/worksheet" Target="worksheets/sheet1.xml"/>'
                                     f'<Relationship Id="r2" Type="{R}/worksheet" Target="worksheets/sheet2.xml"/>'
                                     '</Relationships>',
        "xl/styles.xml": f'<styleSheet xmlns="{S}"><cellXfs count="2">'
                         '<xf numFmtId="0"/><xf numFmtId="9"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{S}"><cols><col min="5" max="6" hidden="1"/></cols>'
                                    '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Stock</t></is></c></row>'
                                    '<row r="2"><c r="B2"><v>17</v></c><c r="C2"><f>B2*2</f><v>9</v></c>'
                                    '<c r="D2" s="1"><v>0.25</v></c><c r="E2"><v>481</v></c></row>'
                                    '<row r="3" hidden="1"><c r="A3"><v>826</v></c><c r="B3"><f>B2+1</f></c></row>'
                                    '</sheetData><mergeCells count="1"><mergeCell ref="G1:H1"/></mergeCells>'
                                    '<dataValidations count="1"><dataValidation sqref="B2"/></dataValidations></worksheet>',
        "xl/worksheets/sheet2.xml": f'<worksheet xmlns="{S}"><sheetData>'
                                    '<row r="1"><c r="A1"><v>971</v></c></row></sheetData></worksheet>',
    }


def word_entries():
    p = '<w:p><w:r><w:t>First paragraph.</w:t></w:r></w:p>'
    table = '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Item</w:t></w:r></w:p></w:tc>' \
            '<w:tc><w:p><w:r><w:t>Amount</w:t></w:r></w:p></w:tc></w:tr>' \
            '<w:tr><w:tc><w:p><w:r><w:t>Mesh</w:t></w:r></w:p></w:tc>' \
            '<w:tc><w:p><w:r><w:t>24</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    return {"word/document.xml": f'<w:document xmlns:w="{W}"><w:body>{p}{table}</w:body></w:document>'}


def slides_entries():
    return {
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{P}" xmlns:r="{R}"><p:sldIdLst>'
                                '<p:sldId id="256" r:id="rs"/></p:sldIdLst><p:sldSz cx="100" cy="100"/>'
                                '</p:presentation>',
        "ppt/_rels/presentation.xml.rels": f'<Relationships xmlns="{PR}">'
                                          f'<Relationship Id="rs" Type="{R}/slide" Target="slides/slide1.xml"/>'
                                          '</Relationships>',
        "ppt/slides/slide1.xml": f'<p:sld xmlns:p="{P}" xmlns:a="{A}"><p:cSld><p:spTree><p:sp>'
                                 '<p:nvSpPr><p:cNvPr id="2" name="Delivery label"/></p:nvSpPr>'
                                 '<p:spPr><a:xfrm><a:off x="80" y="10"/><a:ext cx="40" cy="20"/>'
                                 '</a:xfrm></p:spPr><p:txBody><a:p><a:r><a:t>Delivery: 8 days</a:t></a:r></a:p>'
                                 '</p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
    }


def odf(body):
    return pack({"content.xml": f'<office:document-content xmlns:office="{O}" xmlns:table="{T}" xmlns:text="{X}" '
                                f'xmlns:draw="{D}"><office:body>{body}</office:body></office:document-content>'})


def take(content, suffix, mode="extract", **selector):
    return office.read(content, suffix, mode=mode, selector=selector, options={}, settings={})


def formula_book(formula, cache="9", *, extra_rows=""):
    entries = xlsx_entries()
    name = "xl/worksheets/sheet1.xml"
    cached = f"<v>{escape(cache)}</v>" if cache is not None else ""
    entries[name] = entries[name].replace("<f>B2*2</f><v>9</v>", f"<f>{escape(formula)}</f>{cached}")
    entries[name] = entries[name].replace("</sheetData>", extra_rows + "</sheetData>")
    return pack(entries)


class OfficeTests(unittest.TestCase):
    def test_xlsx_saved_formula_and_display_are_distinct(self):
        book = pack(xlsx_entries())
        stored = take(book, ".xlsx", sheet="Sales", cell="C2")[0]
        info = take(book, ".xlsx", "inspect", sheet="Sales", cell="C2")[0]["value"]
        self.assertEqual(stored["location"], {"sheet": "Sales", "cell": "C2"})
        self.assertEqual((stored["value"], info["formula"], info["cache_status"]), (9, "=B2*2", "saved_unverified"))
        self.assertEqual(take(book, ".xlsx", sheet="Sales", cell="D2", view="display")[0]["value"], "25%")
        self.assertEqual(take(book, ".xlsx", sheet="Sales", cell="D2")[0]["value"], 0.25)
        self.assertEqual(take(book, ".xlsx", sheet="Sales", cell="B3")[0]["kind"], "uncertainty")

    def test_xlsx_inspect_warns_when_independent_arithmetic_disagrees_with_cache(self):
        book = formula_book("B2*2")
        observations = take(book, ".xlsx", "inspect", sheet="Sales", cell="C2")
        detail, warning = observations
        self.assertEqual(detail["value"]["value"], 9)
        self.assertEqual(detail["value"]["display"], "9")
        self.assertEqual(detail["value"]["display_status"], "format_estimate")
        check = {"status": "mismatch", "computed": "34", "cached": "9", "references": ["B2"]}
        self.assertEqual(detail["value"]["formula_check"], check)
        self.assertEqual((warning["kind"], warning["location"], warning["value"]),
                         ("inference", {"sheet": "Sales", "cell": "C2"}, check))
        self.assertEqual([row["value"] for row in take(book, ".xlsx", sheet="Sales", cell="C2")], [9])

    def test_xlsx_formula_check_uses_exact_decimal_and_normalized_absolute_references(self):
        for formula, cache, value, status, references in (
            ("0.1 + 0.2", "0.3", "0.3", "match", []),
            ("($b$2 + 1.5) / -0.5", "-37", "-37", "match", ["B2"]),
            ("B2 + B2*2", None, "51", "missing_cache", ["B2"]),
        ):
            with self.subTest(formula=formula):
                detail, = take(formula_book(formula, cache), ".xlsx", "inspect", sheet="Sales", cell="C2")
                self.assertEqual(detail["value"]["formula_check"],
                                 {"status": status, "computed": value, "cached": cache, "references": references})

    def test_xlsx_formula_checks_report_unsupported_cases_as_uncertainty(self):
        for formula in ("SUM(B2, 1)", "Other!B2*2", "[outside.xlsx]Sales!B2", "B2:D2", "C2-1",
                        "B3+1", "A1+1", "H43+1", "1/3", "1/0", "1^2", "1" + "+1" * 128,
                        "(" * 12 + "1" + ")" * 12):
            with self.subTest(formula=formula):
                detail, = take(formula_book(formula), ".xlsx", "inspect", sheet="Sales", cell="C2")
                check = detail["value"]["formula_check"]
                self.assertEqual(check["status"], "uncertain")
                self.assertIsNone(check["computed"])
                self.assertEqual(detail["value"]["value"], 9)
                self.assertTrue(check["reason"])
                self.assertTrue(any("unavailable" in item for item in detail["limitations"]))

    def test_xlsx_formula_check_sums_numeric_rectangles_without_changing_the_cache(self):
        rows = ('<row r="4"><c r="A4"><v>0.1</v></c><c r="B4"><v>0.2</v></c></row>'
                '<row r="5"><c r="A5"><v>-3</v></c><c r="B5"><v>7.5</v></c></row>')
        book = formula_book("SUM(A4:B5)", extra_rows=rows)
        stored, inference = take(book, ".xlsx", "inspect", sheet="Sales", cell="C2")
        self.assertEqual(stored["value"]["value"], 9)
        self.assertEqual(stored["value"]["formula_check"],
                         {"status": "mismatch", "computed": "4.8", "cached": "9", "references": ["A4", "B4", "A5", "B5"]})
        self.assertEqual((inference["kind"], inference["value"]), ("inference", stored["value"]["formula_check"]))
        detail, = take(formula_book("sUm ( $B$5 : $A$4 ) * 10", "48", extra_rows=rows), ".xlsx",
                       "inspect", sheet="Sales", cell="C2")
        self.assertEqual(detail["value"]["formula_check"]["status"], "match")

    def test_xlsx_sum_does_not_coerce_missing_or_nonliteral_range_members(self):
        rows = ('<row r="4"><c r="A4"><v>1</v></c><c r="B4" t="b"><v>1</v></c>'
                '<c r="C4"><f>C2</f><v>2</v></c><c r="D4"><v>NaN</v></c></row>')
        for expression, reason in (
            ("SUM(A4:A5)", "non_literal_reference"), ("SUM(A4:B4)", "non_literal_reference"),
            ("SUM(A1:A1)", "non_literal_reference"), ("SUM(C4:C4)", "non_literal_reference"),
            ("SUM(B2:C2)", "non_literal_reference"), ("SUM(D4:D4)", "non_numeric_value"),
            ("SUM(A2:A2)", "non_literal_reference"), ("SUM(Other!A1:A2)", "unsupported_syntax"),
            ("SUM(A4)", "unsupported_syntax"), ("SUM(A4:A5,B4:B5)", "unsupported_syntax"),
        ):
            with self.subTest(expression=expression):
                detail, = take(formula_book(expression, extra_rows=rows), ".xlsx", "inspect", sheet="Sales", cell="C2")
                check = detail["value"]["formula_check"]
                self.assertEqual((check["status"], check["computed"], check["reason"]), ("uncertain", None, reason))
                self.assertEqual(detail["value"]["value"], 9)

    def test_xlsx_sum_bounds_range_size_before_reading_cells(self):
        rows = "".join(f'<row r="{row}"><c r="A{row}"><v>1</v></c></row>' for row in range(4, 69))
        detail, = take(formula_book("SUM(A4:A67)", "64", extra_rows=rows), ".xlsx", "inspect", sheet="Sales", cell="C2")
        check = detail["value"]["formula_check"]
        self.assertEqual((check["status"], check["computed"], len(check["references"])), ("match", "64", 64))
        for expression, reads in (("SUM(A4:A68)", 0), ("SUM(A1:XFD1048576)", 0), ("SUM(A4:A67)+A4", 64)):
            with self.subTest(expression=expression):
                detail, = take(formula_book(expression, extra_rows=rows), ".xlsx", "inspect", sheet="Sales", cell="C2")
                check = detail["value"]["formula_check"]
                self.assertEqual((check["status"], check["computed"], check["reason"], len(check["references"])),
                                 ("uncertain", None, "range_limit", reads))

    def test_xlsx_hidden_structure_and_selection(self):
        book = pack(xlsx_entries())
        overview = take(book, ".xlsx", "discover")[0]["value"]
        self.assertEqual(overview["sheets"], [{"name": "Sales", "visibility": "visible"},
                                             {"name": "Hidden", "visibility": "veryHidden"}])
        sheet = take(book, ".xlsx", "inspect", sheet="Sales")[0]["value"]
        self.assertEqual(sheet["hidden_rows"], [3])
        self.assertEqual(sheet["hidden_columns"], ["E:F"])
        self.assertEqual(sheet["merged_ranges"], ["G1:H1"])
        self.assertEqual(sheet["validation_count"], 1)
        self.assertEqual(take(book, ".xlsx", "inspect", sheet="Sales", cell="E2")[0]["value"]["visibility"], "hidden")
        self.assertEqual(take(book, ".xlsx", sheet="Hidden", cell="A1")[0]["value"], 971)
        self.assertFalse(any(row["value"] in (481, 826, 971) for row in take(book, ".xlsx")))

    def test_docx_paragraph_and_table_coordinates(self):
        content = pack(word_entries())
        self.assertEqual(take(content, ".docx", paragraph=1)[0]["value"], "First paragraph.")
        self.assertEqual(take(content, ".docx", table=1, row=2, column=2)[0]["value"], "24")
        self.assertEqual(take(content, ".docx", "inspect", table=1)[0]["value"]["columns_per_row"], [2, 2])

    def test_pptx_shape_storage_and_geometric_clipping(self):
        content = pack(slides_entries())
        shape = take(content, ".pptx", slide=1, shape=1)[0]
        self.assertEqual(shape["value"], "Delivery: 8 days")
        detail = take(content, ".pptx", "inspect", slide=1, shape=1)[0]["value"]
        self.assertEqual(detail["geometry_status"], "partly_outside")
        self.assertEqual(detail["bounds"], {"x": 80, "y": 10, "width": 40, "height": 20, "unit": "emu"})
        self.assertTrue(any("outside" in item for item in shape["limitations"]))

    def test_odf_text_tables_spreadsheet_repeats_and_shapes(self):
        doc = odf('<office:text><text:p>Intro</text:p><table:table><table:table-row><table:table-cell>'
                  '<text:p>Mesh</text:p></table:table-cell></table:table-row></table:table></office:text>')
        self.assertEqual(take(doc, ".odt", paragraph=1)[0]["value"], "Intro")
        self.assertEqual(take(doc, ".odt", table=1, row=1, column=1)[0]["value"], "Mesh")
        book = odf('<office:spreadsheet><table:table table:name="Sales"><table:table-row table:number-rows-repeated="42">'
                   '<table:table-cell table:number-columns-repeated="4"/><table:table-cell office:value-type="float" '
                   'office:value="0.25"><text:p>25%</text:p></table:table-cell></table:table-row></table:table></office:spreadsheet>')
        self.assertEqual(take(book, ".ods", sheet="Sales", cell="E42")[0]["value"], 0.25)
        self.assertEqual(take(book, ".ods", sheet="Sales", cell="E42", view="display")[0]["value"], "25%")
        slides = odf('<office:presentation><draw:page draw:name="Summary"><draw:frame><draw:text-box>'
                     '<text:p>Delivery: 8 days</text:p></draw:text-box></draw:frame></draw:page></office:presentation>')
        self.assertEqual(take(slides, ".odp", slide=1, shape=1)[0]["value"], "Delivery: 8 days")

    def test_rejects_invalid_or_external_xml_and_bad_coordinates(self):
        entries = xlsx_entries()
        entries["xl/_rels/workbook.xml.rels"] = entries["xl/_rels/workbook.xml.rels"].replace(
            'Target="worksheets/sheet1.xml"', 'TargetMode="External" Target="https://example.invalid/sensitive"')
        for content in (b"bad zip", pack(entries), pack({**xlsx_entries(), "xl/workbook.xml": '<!DOCTYPE x><x/>'})):
            with self.subTest(size=len(content)), self.assertRaises(SensesError):
                take(content, ".xlsx", sheet="Sales", cell="A1")
        for cell in ("A0", "XFE1", "A1048577", "A1:B2"):
            with self.subTest(cell=cell), self.assertRaises(SensesError):
                take(pack(xlsx_entries()), ".xlsx", sheet="Sales", cell=cell)

    def test_open_document_text_repeat_is_bounded(self):
        repeated = '<text:s text:c="1024"/>' * 257
        doc = odf(f'<office:text><text:p>{repeated}</text:p></office:text>')
        with self.assertRaises(SensesError) as failure:
            take(doc, ".odt", paragraph=1)
        self.assertEqual(failure.exception.code, "limit")

    def test_ods_repeated_cell_crossing_hidden_columns_matches_direct_read(self):
        book = odf('<office:spreadsheet><table:table table:name="Sales">'
                   '<table:table-column table:visibility="collapse"/><table:table-column/>'
                   '<table:table-row><table:table-cell table:number-columns-repeated="2" '
                   'office:value-type="float" office:value="5"/></table:table-row>'
                   '</table:table></office:spreadsheet>')
        self.assertEqual(take(book, ".ods"), take(book, ".ods", cell="B1"))
        self.assertEqual(take(book, ".ods", "inspect", cell="A1")[0]["value"]["visibility"], "hidden")

    def test_ods_repeated_rows_and_columns_are_visible_in_row_order_up_to_limit(self):
        book = odf('<office:spreadsheet><table:table table:name="Sales">'
                   '<table:table-column/><table:table-column table:visibility="collapse" '
                   'table:number-columns-repeated="2"/><table:table-column/>'
                   '<table:table-row table:visibility="filter" table:number-rows-repeated="2">'
                   '<table:table-cell office:value-type="float" office:value="7"/></table:table-row>'
                   '<table:table-row table:number-rows-repeated="1048574">'
                   '<table:table-cell table:number-columns-repeated="4" office:value-type="float" office:value="5"/>'
                   '<table:table-cell office:value-type="float" office:value="9"/></table:table-row>'
                   '</table:table></office:spreadsheet>')
        values = [(item["location"]["cell"], item["value"]) for item in take(book, ".ods")]
        self.assertEqual(values, [(f"{col}{row}", value) for row in range(3, 7)
                                  for col, value in (("A", 5), ("D", 5), ("E", 9))])

    def test_ods_style_marks_worksheet_hidden(self):
        content = f'<office:document-content xmlns:office="{O}" xmlns:table="{T}" xmlns:style="{ST}">' \
                  '<office:automatic-styles><style:style style:family="table" style:name="Hidden">' \
                  '<style:table-properties table:display="false"/></style:style></office:automatic-styles>' \
                  '<office:body><office:spreadsheet><table:table table:name="Private" table:style-name="Hidden">' \
                  '<table:table-row><table:table-cell office:value-type="float" office:value="5"/></table:table-row>' \
                  '</table:table></office:spreadsheet></office:body></office:document-content>'
        package = pack({"content.xml": content})
        self.assertEqual(take(package, ".ods", "discover")[0]["value"]["sheets"],
                         [{"name": "Private", "visibility": "hidden"}])
        self.assertEqual(take(package, ".ods"), [])

    def test_engine_binds_stored_cell_to_source_revision(self):
        content = pack(xlsx_entries())
        request = {"source": {"id": "workbook", "path": "book.xlsx"}, "selector": {"sheet": "Sales", "cell": "C2"}}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "book.xlsx").write_bytes(content)
            result = run("extract", request, root=root)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["source"], {"id": "workbook", "revision": sha256(content).hexdigest()})
            self.assertEqual(result["observations"][0]["value"], 9)
            stale = run("extract", {**request, "revision": "0" * 64}, root=root)
            self.assertEqual(stale["error"]["code"], "stale")
            self.assertNotIn("observations", stale)


if __name__ == "__main__":
    unittest.main()
