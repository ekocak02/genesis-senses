"""Build the Glassbox text, PDF, workbook, slide and packaging fixtures."""

import argparse
from pathlib import Path
from shutil import copyfile
from zipfile import ZIP_DEFLATED, ZipFile


HTML = """<!doctype html>
<html lang="en"><head><title>Glassbox price board</title></head>
<body><h1>Glassbox</h1><p id="web-price">Price: $20</p></body></html>
"""
HTML_REVISED = HTML.replace("Price: $20", "Price: $18")
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XML = "http://schemas.openxmlformats.org"


def _relationships(*entries):
    rows = "".join(f'<Relationship Id="{key}" Type="{_DOC_REL}/{kind}" Target="{path}"/>'
                   for key, kind, path in entries)
    return f'<Relationships xmlns="{_REL}">{rows}</Relationships>'


def _office(path, prefix, root_path, main_type, members, overrides):
    types = "".join(f'<Override PartName="/{name}" ContentType="application/vnd.openxmlformats-officedocument.'
                    f'{prefix}.{content_type}+xml"/>' for name, content_type in [(root_path, main_type), *overrides])
    schema = ("<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>"
              "<Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/>"
              "<Default Extension='xml' ContentType='application/xml'/>" + types + "</Types>")
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", schema)
        archive.writestr("_rels/.rels", _relationships(("doc", "officeDocument", root_path)))
        for name, content in members.items():
            archive.writestr(name, content)


def workbook(path):
    ns = f"{_XML}/spreadsheetml/2006/main"
    files = {
        "xl/workbook.xml": (f'<workbook xmlns="{ns}" xmlns:r="{_DOC_REL}"><sheets>'
                            '<sheet name="Sales" sheetId="1" r:id="sales"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": _relationships(("sales", "worksheet", "worksheets/sales.xml")),
        "xl/worksheets/sales.xml": (f'<worksheet xmlns="{ns}"><sheetData><row r="41">'
                                   '<c r="D41" t="inlineStr"><is><t>Quantity (units)</t></is></c>'
                                   '<c r="E41" t="inlineStr"><is><t>Price (USD)</t></is></c></row><row r="42">'
                                   '<c r="C42"><v>20</v></c><c r="D42"><v>100</v></c>'
                                   '<c r="E42"><f>C42+4</f><v>24</v></c></row></sheetData></worksheet>'),
    }
    _office(path, "spreadsheetml", "xl/workbook.xml", "sheet.main", files,
            [("xl/worksheets/sales.xml", "worksheet")])


def slides(path):
    p, a = f"{_XML}/presentationml/2006/main", f"{_XML}/drawingml/2006/main"
    files = {
        "ppt/presentation.xml": (f'<p:presentation xmlns:p="{p}" xmlns:r="{_DOC_REL}">'
                                 '<p:sldIdLst><p:sldId id="256" r:id="first"/></p:sldIdLst>'
                                 '<p:sldSz cx="9144000" cy="5143500"/></p:presentation>'),
        "ppt/_rels/presentation.xml.rels": _relationships(("first", "slide", "slides/slide1.xml")),
        "ppt/slides/slide1.xml": (
            f'<p:sld xmlns:p="{p}" xmlns:a="{a}"><p:cSld><p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr/><p:sp><p:nvSpPr><p:cNvPr id="2" name="Campaign delivery"/><p:cNvSpPr/>'
            '<p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="914400" y="914400"/>'
            '<a:ext cx="7315200" cy="1371600"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/>'
            '</a:prstGeom></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r>'
            '<a:t>Delivery: 8 days</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>'
        ),
    }
    _office(path, "presentationml", "ppt/presentation.xml", "presentation.main", files,
            [("ppt/slides/slide1.xml", "slide")])


def offer(path):
    stream = b"BT /F1 18 Tf 60 730 Td (Offer price: USD 22) Tj 0 -38 Td (Delivery: 5 days) Tj ET\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    raw, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, entry in enumerate(objects, 1):
        offsets.append(len(raw))
        raw.extend(f"{number} 0 obj\n".encode() + entry + b"\nendobj\n")
    xref = len(raw)
    raw.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    raw.extend("".join(f"{offset:010} 00000 n \n" for offset in offsets).encode())
    raw.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(raw)


def label(path):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1120, 500), "#e7eceb")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((70, 60, 1050, 440), radius=42, fill="#fafcfb", outline="#192b28", width=8)
    font = ImageFont.truetype("DejaVuSans.ttf", 84)
    draw.text((155, 175), "CAPACITY 500 ML", fill="#192b28", font=font)
    image.save(path, format="JPEG", quality=93)


def build(root, *, meeting=None, video=None):
    root.mkdir(parents=True, exist_ok=False)
    workbook(root / "sales.xlsx")
    slides(root / "campaign.pptx")
    offer(root / "offer.pdf")
    label(root / "packaging.jpg")
    (root / "prices.html").write_bytes(HTML.encode("utf-8"))
    if meeting:
        copyfile(meeting, root / "meeting.mp3")
    if video:
        copyfile(video, root / "demo.mp4")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--meeting", type=Path, help="synthetic local MP3")
    parser.add_argument("--video", type=Path, help="synthetic local MP4")
    args = parser.parse_args()
    build(args.root, meeting=args.meeting, video=args.video)


if __name__ == "__main__":
    main()
