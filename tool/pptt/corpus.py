"""Synthetic test decks, generated so the public repo never needs real decks.

`pptt corpus build` writes (to tests/corpus/out/ by default, git-ignored):

- basic.pptx           every standard layout, 16:9
- typography.pptx      inheritance (master → layout → run), list levels, autofit modes, caps,
                       letter/line spacing, superscript
- image-styles.pptx    one picture per image effect (crop, masks, border, shadows, glow, soft
                       edge, reflection, transparency, recolour, brightness/contrast, rotation,
                       flip, tile fill, image as shape fill)
- aspect-4x3.pptx      the default 4:3 slide size
- canary-reference.pptx  unique canary strings in every place content can hide, for leak tests
- legacy.ppt           basic.pptx converted by LibreOffice (skipped if LibreOffice is missing)
- corpus.json          what was built, and the canary strings
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from lxml import etree
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

CANARIES = {
    "text": "CANARY-TEXT-a1f9",
    "title": "CANARY-TITLE-9e10",
    "notes": "CANARY-NOTES-b2e8",
    "alt_text": "CANARY-ALT-c3d7",
    "shape_name": "CANARY-SHAPENAME-71c2",
    "chart_category": "CANARY-CHARTCAT-d4c6",
    "chart_series": "CANARY-SERIES-e5b5",
    "table_cell": "CANARY-TABLE-5d3e",
    "prop_title": "CANARY-PROPTITLE-f6a4",
    "prop_author": "CANARY-AUTHOR-0793",
    "prop_keywords": "CANARY-KEYWORDS-6c2d",
    "prop_comments": "CANARY-PROPCOMMENTS-8b1a",
    "app_company": "CANARY-COMPANY-1882",
    "custom_prop": "CANARY-CUSTOM-9f04",
    "comment": "CANARY-COMMENT-2a77",
    "comment_author": "CANARY-COMMENTAUTHOR-3b88",
    "exif": "CANARY-EXIF-2971",
    "master_text": "CANARY-MASTER-3a60",
    "hidden_slide": "CANARY-HIDDEN-4b5f",
}

# Design values only the canary deck uses. From a reference-only deck they may appear in
# suggestions.json and nowhere else.
CANARY_DESIGN = {"colors": ["#7A3E9D", "#3E9D7A"], "font": "Canary Sans", "pt": 37}

FIXED_TIME = dt.datetime(2026, 1, 1, 12, 0, 0)
WIDE = (Emu(12192000), Emu(6858000))  # 13.333 x 7.5 in, exact 16:9

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


# ---------------------------------------------------------------- helpers

def _image(w: int = 800, h: int = 600, seed: int = 0, fmt: str = "PNG", exif_text: str | None = None) -> io.BytesIO:
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        d.line([(0, y), (w, y)], fill=(40 + (y * 150) // h, 90 + seed * 20 % 120, 200 - (y * 120) // h))
    d.ellipse([w * 0.3, h * 0.25, w * 0.7, h * 0.75], fill=(240, 200, 60))
    d.rectangle([w * 0.05, h * 0.05, w * 0.25, h * 0.2], fill=(250, 250, 250))
    buf = io.BytesIO()
    if exif_text:
        exif = Image.Exif()
        exif[0x010E] = exif_text  # ImageDescription
        img.save(buf, fmt, exif=exif.tobytes())
    else:
        img.save(buf, fmt)
    buf.seek(0)
    return buf


def _new(widescreen: bool = True) -> Presentation:
    prs = Presentation()
    if widescreen:
        k = WIDE[0] / prs.slide_width
        prs.slide_width, prs.slide_height = WIDE
        # Stretch master and layout shapes horizontally so they fit the wider slide. Only shapes
        # with their own xfrm: a layout placeholder without one inherits the (already stretched)
        # master position, and python-pptx reports that inherited value through shape.left.
        for holder in [prs.slide_master, *prs.slide_layouts]:
            for shape in holder.shapes:
                xfrm = shape._element.find(f".//{qn('a:xfrm')}")
                if xfrm is None or xfrm.find(qn("a:off")) is None or xfrm.find(qn("a:ext")) is None:
                    continue
                x, y, cx, cy = shape.left, shape.top, shape.width, shape.height
                shape.left, shape.top = Emu(int(x * k)), y
                shape.width, shape.height = Emu(int(cx * k)), cy
    cp = prs.core_properties
    cp.created = cp.modified = FIXED_TIME
    cp.last_printed = FIXED_TIME
    cp.author = "pptt corpus"
    cp.last_modified_by = "pptt corpus"
    cp.revision = 1
    return prs


def _layout(prs, name: str):
    for layout in prs.slide_layouts:
        if layout.name == name:
            return layout
    raise KeyError(name)


def _effect_lst(sppr, xml: str):
    """Append an <a:effectLst> to a shape's spPr (after any line, as the schema requires)."""
    el = etree.fromstring(f'<a:effectLst xmlns:a="{NS["a"]}">{xml}</a:effectLst>')
    sppr.append(el)
    return el


def _blip(pic):
    return pic._element.find(".//" + qn("a:blip"))


def _blip_effect(pic, xml: str):
    el = etree.fromstring(f'<x xmlns:a="{NS["a"]}">{xml}</x>')[0]
    _blip(pic).insert(0, el)


def _set_geom(shape, prst: str, adj: dict[str, int] | None = None):
    geom = shape._element.spPr.find(qn("a:prstGeom"))
    geom.set("prst", prst)
    av = geom.find(qn("a:avLst"))
    if av is None:
        av = etree.SubElement(geom, qn("a:avLst"))
    for k, v in (adj or {}).items():
        gd = etree.SubElement(av, qn("a:gd"))
        gd.set("name", k)
        gd.set("fmla", f"val {v}")


def _title_only(prs, title: str):
    slide = prs.slides.add_slide(_layout(prs, "Title Only"))
    slide.shapes.title.text = title
    return slide


def _save(prs, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(path)
    return path


# ---------------------------------------------------------------- decks

def build_basic(out: Path) -> Path:
    prs = _new()
    s = prs.slides.add_slide(_layout(prs, "Title Slide"))
    s.shapes.title.text = "Quarterly review"
    s.placeholders[1].text = "Synthetic deck for parser tests"

    s = prs.slides.add_slide(_layout(prs, "Title and Content"))
    s.shapes.title.text = "Agenda"
    body = s.placeholders[1].text_frame
    body.text = "Where we are"
    for text, level in [("Revenue", 1), ("Costs", 1), ("What changed", 0), ("Next steps", 0)]:
        p = body.add_paragraph()
        p.text, p.level = text, level

    s = prs.slides.add_slide(_layout(prs, "Section Header"))
    s.shapes.title.text = "Results"
    s.placeholders[1].text = "Section two"

    s = prs.slides.add_slide(_layout(prs, "Two Content"))
    s.shapes.title.text = "Before and after"
    s.placeholders[1].text = "Manual process\nThree handovers"
    s.placeholders[2].text = "Automated\nOne handover"

    s = prs.slides.add_slide(_layout(prs, "Comparison"))
    s.shapes.title.text = "Option A vs option B"
    for idx, text in zip((1, 2, 3, 4), ("Option A", "Cheaper\nSlower", "Option B", "Faster\nDearer")):
        s.placeholders[idx].text = text

    s = prs.slides.add_slide(_layout(prs, "Picture with Caption"))
    s.shapes.title.text = "Our office"
    s.placeholders[1].insert_picture(_image(seed=1))
    s.placeholders[2].text = "Opened in 2025"

    s = _title_only(prs, "Key numbers")
    for i, (num, label) in enumerate([("42%", "growth"), ("3.1m", "users"), ("12", "markets")]):
        box = s.shapes.add_textbox(Inches(0.8 + i * 4.1), Inches(2.4), Inches(3.6), Inches(2.4))
        tf = box.text_frame
        tf.text = num
        tf.paragraphs[0].runs[0].font.size = Pt(60)
        tf.paragraphs[0].runs[0].font.bold = True
        p = tf.add_paragraph()
        p.text = label
        p.runs[0].font.size = Pt(18)

    s = prs.slides.add_slide(_layout(prs, "Blank"))
    bar = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, Inches(1))
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor(0x0B, 0x3D, 0x91)
    bar.line.fill.background()
    for i in range(4):
        step = s.shapes.add_shape(MSO_SHAPE.CHEVRON, Inches(0.6 + i * 3.1), Inches(3), Inches(2.9), Inches(1.2))
        step.text_frame.text = f"Step {i + 1}"

    s = _title_only(prs, "Trend")
    data = CategoryChartData()
    data.categories = ["Q1", "Q2", "Q3", "Q4"]
    data.add_series("Revenue", (10.0, 12.5, 14.0, 17.2))
    s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.6), Inches(11), Inches(5.4), data)

    s = _title_only(prs, "Table")
    table = s.shapes.add_table(4, 3, Inches(1), Inches(1.8), Inches(11), Inches(4)).table
    for r in range(4):
        for c in range(3):
            table.cell(r, c).text = f"r{r}c{c}"
    return _save(prs, out / "basic.pptx")


def build_typography(out: Path) -> Path:
    prs = _new()
    # Master: title 40 pt; body level 1 = 24 pt, level 2 = 20 pt.
    master = prs.slide_master._element
    title_lvl1 = master.find(f".//{qn('p:titleStyle')}/{qn('a:lvl1pPr')}/{qn('a:defRPr')}")
    title_lvl1.set("sz", "4000")
    body_style = master.find(f".//{qn('p:bodyStyle')}")
    for lvl, size in (("a:lvl1pPr", "2400"), ("a:lvl2pPr", "2000"), ("a:lvl3pPr", "1800")):
        body_style.find(f"{qn(lvl)}/{qn('a:defRPr')}").set("sz", size)

    # Layout override: "Title Only" title at 32 pt through the placeholder's lstStyle.
    layout = _layout(prs, "Title Only")
    ph = layout.placeholders[0]._element
    txbody = ph.find(qn("p:txBody"))
    lst = txbody.find(qn("a:lstStyle"))
    lvl1 = etree.SubElement(lst, qn("a:lvl1pPr"))
    defrpr = etree.SubElement(lvl1, qn("a:defRPr"))
    defrpr.set("sz", "3200")
    defrpr.set("b", "1")

    s = prs.slides.add_slide(_layout(prs, "Title and Content"))
    s.shapes.title.text = "Inherited from master (40 pt)"
    tf = s.placeholders[1].text_frame
    tf.text = "Level 1 (24 pt)"
    for text, level in [("Level 2 (20 pt)", 1), ("Level 3 (18 pt)", 2), ("Back to level 1", 0)]:
        p = tf.add_paragraph()
        p.text, p.level = text, level

    s = _title_only(prs, "Inherited from layout (32 pt bold)")

    s = prs.slides.add_slide(_layout(prs, "Title and Content"))
    s.shapes.title.text = "Run override"
    s.shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(54)
    tf = s.placeholders[1].text_frame
    tf.text = "Shrunk by autofit: " + "long text " * 40
    tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    norm = tf._txBody.bodyPr.find(qn("a:normAutofit"))
    norm.set("fontScale", "62500")
    norm.set("lnSpcReduction", "20000")

    s = _title_only(prs, "Text box styles")
    box = s.shapes.add_textbox(Inches(0.8), Inches(1.8), Inches(6), Inches(1))
    box.text_frame.auto_size = MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT
    box.text_frame.word_wrap = True
    box.text_frame.text = "Shape grows to fit"
    p = box.text_frame.add_paragraph()
    p.text = "spaced caps"
    run = p.runs[0]
    run.font.size = Pt(14)
    rpr = run._r.get_or_add_rPr()
    rpr.set("cap", "all")
    rpr.set("spc", "300")
    p.line_spacing = 1.5
    p.space_before = Pt(12)
    p.space_after = Pt(6)
    p.alignment = PP_ALIGN.CENTER
    p = box.text_frame.add_paragraph()
    r1 = p.add_run()
    r1.text = "E = mc"
    r2 = p.add_run()
    r2.text = "2"
    r2._r.get_or_add_rPr().set("baseline", "30000")
    r3 = p.add_run()
    r3.text = " italic bold"
    r3.font.italic = True
    r3.font.bold = True

    box2 = s.shapes.add_textbox(Inches(7.2), Inches(1.8), Inches(5), Inches(4))
    box2.text_frame.word_wrap = True
    box2.text_frame.text = "Fixed box, no autofit, two columns of text " * 6
    body_pr = box2.text_frame._txBody.bodyPr
    body_pr.set("numCol", "2")
    body_pr.set("anchor", "ctr")
    for attr, v in (("lIns", "182880"), ("tIns", "91440"), ("rIns", "182880"), ("bIns", "91440")):
        body_pr.set(attr, v)
    return _save(prs, out / "typography.pptx")


def build_image_styles(out: Path) -> Path:
    prs = _new()
    pos = (Inches(3.6), Inches(1.6), Inches(6), Inches(4.5))

    def pic_slide(title: str, seed: int = 0):
        s = _title_only(prs, title)
        return s, s.shapes.add_picture(_image(seed=seed), *pos)

    _, p = pic_slide("Crop")
    p.crop_left, p.crop_right, p.crop_top, p.crop_bottom = 0.1, 0.05, 0.15, 0.0

    _, p = pic_slide("Rounded rectangle mask")
    _set_geom(p, "roundRect", {"adj": 12000})

    _, p = pic_slide("Ellipse mask")
    _set_geom(p, "ellipse")

    _, p = pic_slide("Border")
    p.line.width = Pt(6)
    p.line.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    _, p = pic_slide("Outer shadow")
    _effect_lst(p._element.spPr, '<a:outerShdw blurRad="190500" dist="76200" dir="5400000" algn="t" rotWithShape="0">'
                '<a:srgbClr val="000000"><a:alpha val="40000"/></a:srgbClr></a:outerShdw>')

    _, p = pic_slide("Glow")
    _effect_lst(p._element.spPr, '<a:glow rad="101600"><a:srgbClr val="FFC000"><a:alpha val="60000"/></a:srgbClr></a:glow>')

    _, p = pic_slide("Soft edges")
    _effect_lst(p._element.spPr, '<a:softEdge rad="127000"/>')

    _, p = pic_slide("Reflection")
    _effect_lst(p._element.spPr, '<a:reflection blurRad="6350" stA="50000" endA="300" endPos="55000" '
                'dir="5400000" sy="-100000" algn="bl" rotWithShape="0"/>')

    _, p = pic_slide("Transparency")
    _blip_effect(p, '<a:alphaModFix amt="50000"/>')

    _, p = pic_slide("Grayscale")
    _blip_effect(p, "<a:grayscl/>")

    _, p = pic_slide("Duotone")
    _blip_effect(p, '<a:duotone><a:schemeClr val="accent1"><a:shade val="45000"/><a:satMod val="135000"/>'
                 '</a:schemeClr><a:prstClr val="white"/></a:duotone>')

    _, p = pic_slide("Brightness and contrast")
    _blip_effect(p, '<a:lum bright="20000" contrast="-10000"/>')

    _, p = pic_slide("Rotation and flip")
    p.rotation = 15
    p._element.spPr.find(qn("a:xfrm")).set("flipH", "1")

    _, p = pic_slide("Tile fill")
    blipfill = p._element.find(qn("p:blipFill"))
    stretch = blipfill.find(qn("a:stretch"))
    blipfill.remove(stretch)
    tile = etree.SubElement(blipfill, qn("a:tile"))
    for k, v in (("tx", "0"), ("ty", "0"), ("sx", "50000"), ("sy", "50000"), ("flip", "none"), ("algn", "tl")):
        tile.set(k, v)

    _, p = pic_slide("Combined: rounded, border, shadow")
    _set_geom(p, "roundRect", {"adj": 8000})
    p.line.width = Pt(3)
    p.line.color.rgb = RGBColor(0x0B, 0x3D, 0x91)
    _effect_lst(p._element.spPr, '<a:outerShdw blurRad="152400" dist="38100" dir="2700000" algn="tl" rotWithShape="0">'
                '<a:srgbClr val="000000"><a:alpha val="35000"/></a:srgbClr></a:outerShdw>')

    # Picture as a shape fill (blipFill on an autoshape).
    s = _title_only(prs, "Image as shape fill")
    shape = s.shapes.add_shape(MSO_SHAPE.HEXAGON, *pos)
    _, rid = s.part.get_or_add_image_part(_image(seed=3))
    sppr = shape._element.spPr
    for child in list(sppr):
        if child.tag in (qn("a:solidFill"), qn("a:noFill"), qn("a:gradFill")):
            sppr.remove(child)
    blipfill = etree.fromstring(
        f'<a:blipFill xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" rotWithShape="1">'
        f'<a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></a:blipFill>')
    sppr.find(qn("a:prstGeom")).addnext(blipfill)
    return _save(prs, out / "image-styles.pptx")


def build_aspect_4x3(out: Path) -> Path:
    prs = _new(widescreen=False)
    s = prs.slides.add_slide(_layout(prs, "Title Slide"))
    s.shapes.title.text = "A 4:3 deck"
    s.placeholders[1].text = "Default slide size"
    s = prs.slides.add_slide(_layout(prs, "Two Content"))
    s.shapes.title.text = "Two columns"
    s.placeholders[1].text = "Left"
    s.placeholders[2].text = "Right"
    return _save(prs, out / "aspect-4x3.pptx")


def build_canary(out: Path) -> Path:
    c = CANARIES
    prs = _new()
    cp = prs.core_properties
    cp.title, cp.author, cp.keywords, cp.comments = c["prop_title"], c["prop_author"], c["prop_keywords"], c["prop_comments"]
    cp.last_modified_by = c["prop_author"]

    # Text on the slide master.
    sp_tree = prs.slide_master._element.find(f".//{qn('p:spTree')}")
    sp_tree.append(etree.fromstring(
        f'<p:sp xmlns:p="{NS["p"]}" xmlns:a="{NS["a"]}"><p:nvSpPr><p:cNvPr id="900" name="Footer note"/>'
        f'<p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="457200" y="6400800"/>'
        f'<a:ext cx="4572000" cy="304800"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en-US" sz="1000"/><a:t>{c["master_text"]}</a:t>'
        f'</a:r></a:p></p:txBody></p:sp>'))

    d = CANARY_DESIGN
    s = prs.slides.add_slide(_layout(prs, "Title and Content"))
    s.shapes.title.text = c["title"]
    s.shapes.title.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor.from_string(d["colors"][0][1:])
    s.placeholders[1].text = f"Body text {c['text']}"
    run = s.placeholders[1].text_frame.paragraphs[0].runs[0]
    run.font.name, run.font.size = d["font"], Pt(d["pt"])
    s.notes_slide.notes_text_frame.text = f"Speaker notes {c['notes']}"

    s = _title_only(prs, "Picture")
    pic = s.shapes.add_picture(_image(fmt="JPEG", exif_text=c["exif"]), Inches(3), Inches(1.6), Inches(6), Inches(4.5))
    pic._element.nvPicPr.cNvPr.set("descr", c["alt_text"])
    pic.name = c["shape_name"]
    band = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(7.1), Inches(13.333), Inches(0.4))
    band.fill.solid()
    band.fill.fore_color.rgb = RGBColor.from_string(d["colors"][1][1:])
    band.line.fill.background()

    s = _title_only(prs, "Chart")
    data = CategoryChartData()
    data.categories = [c["chart_category"], "Other"]
    data.add_series(c["chart_series"], (3.0, 5.0))
    s.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, Inches(1), Inches(1.6), Inches(11), Inches(5), data)

    s = _title_only(prs, "Table")
    table = s.shapes.add_table(2, 2, Inches(1), Inches(1.8), Inches(8), Inches(2)).table
    table.cell(0, 0).text = c["table_cell"]

    s = prs.slides.add_slide(_layout(prs, "Title and Content"))
    s.shapes.title.text = "Hidden slide"
    s.placeholders[1].text = c["hidden_slide"]
    s._element.set("show", "0")

    path = _save(prs, out / "canary-reference.pptx")
    _add_package_parts(path, c)
    return path


def _add_package_parts(path: Path, c: dict[str, str]) -> None:
    """Add parts python-pptx cannot write: app Company, a custom property and a legacy comment."""
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}

    app = re.sub(r"<Company\s*/>|<Company>.*?</Company>", "", files["docProps/app.xml"].decode(), flags=re.S)
    app = app.replace("</Properties>", f"<Company>{c['app_company']}</Company></Properties>")
    files["docProps/app.xml"] = app.encode()

    files["docProps/custom.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="Client">'
        f'<vt:lpwstr>{c["custom_prop"]}</vt:lpwstr></property></Properties>').encode()

    files["ppt/commentAuthors.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:cmAuthorLst xmlns:p="{NS["p"]}"><p:cmAuthor id="1" name="{c["comment_author"]}" initials="CA" '
        'lastIdx="1" clrIdx="0"/></p:cmAuthorLst>').encode()
    files["ppt/comments/comment1.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:cmLst xmlns:p="{NS["p"]}"><p:cm authorId="1" dt="2026-01-01T12:00:00.000" idx="1">'
        f'<p:pos x="10" y="10"/><p:text>{c["comment"]}</p:text></p:cm></p:cmLst>').encode()

    ct = files["[Content_Types].xml"].decode()
    ct = ct.replace("</Types>",
                    '<Override PartName="/docProps/custom.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.custom-properties+xml"/>'
                    '<Override PartName="/ppt/commentAuthors.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.presentationml.commentAuthors+xml"/>'
                    '<Override PartName="/ppt/comments/comment1.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.presentationml.comments+xml"/>'
                    "</Types>")
    files["[Content_Types].xml"] = ct.encode()

    rels = files["_rels/.rels"].decode()
    rels = rels.replace("</Relationships>",
                        '<Relationship Id="rIdCustom1" '
                        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties" '
                        'Target="docProps/custom.xml"/></Relationships>')
    files["_rels/.rels"] = rels.encode()

    prels = files["ppt/_rels/presentation.xml.rels"].decode()
    prels = prels.replace("</Relationships>",
                          '<Relationship Id="rIdCmAuthors1" '
                          'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/commentAuthors" '
                          'Target="commentAuthors.xml"/></Relationships>')
    files["ppt/_rels/presentation.xml.rels"] = prels.encode()

    srels = files["ppt/slides/_rels/slide1.xml.rels"].decode()
    srels = srels.replace("</Relationships>",
                          '<Relationship Id="rIdComments1" '
                          'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" '
                          'Target="../comments/comment1.xml"/></Relationships>')
    files["ppt/slides/_rels/slide1.xml.rels"] = srels.encode()

    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ["[Content_Types].xml", *[n for n in files if n != "[Content_Types].xml"]]:
            z.writestr(name, files[name])
    tmp.replace(path)


def build_legacy(out: Path, basic: Path, soffice: str | None) -> Path | None:
    if not soffice:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        # A private profile dir keeps parallel or repeated runs from clashing.
        profile = Path(tmp) / "profile"
        cmd = [soffice, f"-env:UserInstallation=file://{profile}", "--headless", "--convert-to", "ppt",
               "--outdir", tmp, str(basic)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        produced = Path(tmp) / "basic.ppt"
        if r.returncode != 0 or not produced.exists():
            raise RuntimeError(f"LibreOffice conversion failed: {r.stderr or r.stdout}")
        dest = out / "legacy.ppt"
        shutil.copyfile(produced, dest)
        return dest


# ---------------------------------------------------------------- a branded family of decks

BRAND_COLORS = {"dk1": "222222", "lt1": "FFFFFF", "dk2": "0B3D91", "lt2": "EEF2F8", "accent1": "0B3D91",
                "accent2": "2E8B57", "accent3": "F2A900", "accent4": "C8102E", "accent5": "5B6770",
                "accent6": "00A3AD", "hlink": "0B3D91", "folHlink": "5B6770"}
BRAND_FONTS = ("Cambria", "Calibri")
A_NS = NS["a"]


def _logo_png() -> io.BytesIO:
    img = Image.new("RGBA", (400, 200), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([10, 20, 170, 180], fill=(11, 61, 145, 255))
    d.rectangle([200, 70, 390, 130], fill=(242, 169, 0, 255))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


def _brand_theme(prs) -> None:
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    part = prs.slide_master.part.part_related_by(RT.THEME)
    root = etree.fromstring(part.blob)
    cs = root.find(f".//{{{A_NS}}}clrScheme")
    cs.set("name", "Brand")
    for slot, hex_ in BRAND_COLORS.items():
        el = cs.find(f"{{{A_NS}}}{slot}")
        for c in list(el):
            el.remove(c)
        etree.SubElement(el, f"{{{A_NS}}}srgbClr").set("val", hex_)
    fs = root.find(f".//{{{A_NS}}}fontScheme")
    fs.find(f"{{{A_NS}}}majorFont/{{{A_NS}}}latin").set("typeface", BRAND_FONTS[0])
    fs.find(f"{{{A_NS}}}minorFont/{{{A_NS}}}latin").set("typeface", BRAND_FONTS[1])
    part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _sp_xml(sid: int, name: str, x, y, cx, cy, fill: str, prst: str = "rect", text: str = "",
            text_rpr: str = "") -> str:
    tx = ""
    if text:
        tx = (f'<p:txBody><a:bodyPr wrap="none" lIns="0" tIns="0" rIns="0" bIns="0" anchor="ctr"/><a:lstStyle/>'
              f'<a:p><a:r><a:rPr lang="en-US" {text_rpr}/><a:t>{text}</a:t></a:r></a:p></p:txBody>')
    return (f'<p:sp xmlns:p="{NS["p"]}" xmlns:a="{A_NS}"><p:nvSpPr><p:cNvPr id="{sid}" name="{name}"/>'
            f'<p:cNvSpPr/><p:nvPr userDrawn="1"/></p:nvSpPr><p:spPr><a:xfrm><a:off x="{int(x)}" y="{int(y)}"/>'
            f'<a:ext cx="{int(cx)}" cy="{int(cy)}"/></a:xfrm><a:prstGeom prst="{prst}"><a:avLst/></a:prstGeom>'
            f'{fill}<a:ln><a:noFill/></a:ln></p:spPr>{tx}</p:sp>')


def _bg(owner_el, fill_xml: str) -> None:
    csld = owner_el.find(qn("p:cSld"))
    old = csld.find(qn("p:bg"))
    if old is not None:
        csld.remove(old)
    bg = etree.fromstring(f'<p:bg xmlns:p="{NS["p"]}" xmlns:a="{A_NS}"><p:bgPr>{fill_xml}<a:effectLst/></p:bgPr></p:bg>')
    csld.insert(0, bg)


def _title_color(layout, scheme: str) -> None:
    """Colour the layout's title placeholder text through its lstStyle."""
    ph = next(p for p in layout.placeholders if p.placeholder_format.type in (1, 3))  # TITLE, CENTER_TITLE
    tx = ph._element.find(qn("p:txBody"))
    lst = tx.find(qn("a:lstStyle"))
    lvl = lst.find(qn("a:lvl1pPr"))
    if lvl is None:
        lvl = etree.SubElement(lst, qn("a:lvl1pPr"))
    d = lvl.find(qn("a:defRPr"))
    if d is None:
        d = etree.SubElement(lvl, qn("a:defRPr"))
    for old in d.findall(qn("a:solidFill")):
        d.remove(old)
    f = etree.Element(qn("a:solidFill"))
    d.insert(0, f)
    etree.SubElement(f, qn("a:schemeClr")).set("val", scheme)


def _brand_base() -> Presentation:
    prs = _new()
    _brand_theme(prs)
    master = prs.slide_master
    tree = master._element.find(f".//{qn('p:spTree')}")
    w, h = WIDE
    # Bottom accent bar, footer brand text and a logo on the master.
    tree.append(etree.fromstring(_sp_xml(901, "Accent bar", 0, h - Inches(0.12), w, Inches(0.12),
                                         '<a:solidFill><a:schemeClr val="accent1"/></a:solidFill>')))
    tree.append(etree.fromstring(_sp_xml(902, "Brand mark", Inches(0.5), h - Inches(0.5), Inches(1.6), Inches(0.25),
                                         "<a:noFill/>", text="Brand Co.",
                                         text_rpr='sz="1000" b="1"><a:solidFill><a:schemeClr val="tx2"/></a:solidFill></a:rPr><a:rPr lang="en-US"')))
    _, rid = master.part.get_or_add_image_part(_logo_png())
    tree.append(etree.fromstring(
        f'<p:pic xmlns:p="{NS["p"]}" xmlns:a="{A_NS}" xmlns:r="{NS["r"]}"><p:nvPicPr><p:cNvPr id="903" name="Logo"/>'
        f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr userDrawn="1"/></p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm><a:off x="{int(w - Inches(1.3))}" y="{int(Inches(0.25))}"/><a:ext cx="{int(Inches(0.8))}" '
        f'cy="{int(Inches(0.4))}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'))
    # Master title colour: the brand's dark blue.
    t = master._element.find(f".//{qn('p:titleStyle')}/{qn('a:lvl1pPr')}/{qn('a:defRPr')}")
    for c in t.findall(qn("a:solidFill")):
        t.remove(c)
    f = etree.Element(qn("a:solidFill"))
    etree.SubElement(f, qn("a:schemeClr")).set("val", "tx2")
    t.insert(0, f)
    # Title Slide: full-bleed brand colour, white title, no master graphics.
    title_layout = _layout(prs, "Title Slide")
    _bg(title_layout._element, '<a:solidFill><a:schemeClr val="accent1"/></a:solidFill>')
    title_layout._element.set("showMasterSp", "0")
    _title_color(title_layout, "bg1")
    lt = title_layout._element.find(f".//{qn('p:spTree')}")
    lt.append(etree.fromstring(_sp_xml(904, "Rule", Inches(1.5), Inches(4.0), Inches(3), Inches(0.06),
                                       '<a:solidFill><a:schemeClr val="accent3"/></a:solidFill>')))
    # Section Header: a gradient.
    _bg(_layout(prs, "Section Header")._element,
        '<a:gradFill rotWithShape="1"><a:gsLst><a:gs pos="0"><a:schemeClr val="accent1"/></a:gs>'
        '<a:gs pos="100000"><a:schemeClr val="accent6"/></a:gs></a:gsLst><a:lin ang="0" scaled="0"/></a:gradFill>')
    _title_color(_layout(prs, "Section Header"), "bg1")
    return prs


def _brand_title(prs, title: str, sub: str):
    s = prs.slides.add_slide(_layout(prs, "Title Slide"))
    s.shapes.title.text = title
    s.placeholders[1].text = sub


def _brand_bullets(prs, title: str, items: list):
    s = prs.slides.add_slide(_layout(prs, "Title and Content"))
    s.shapes.title.text = title
    tf = s.placeholders[1].text_frame
    first = True
    for it in items:
        level = 1 if it.startswith("- ") else 0
        text = it[2:] if level else it
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        p.text, p.level = text, level
        first = False


def _brand_kpis(prs, title: str, kpis: list[tuple[str, str]]):
    s = _title_only(prs, title)
    n = len(kpis)
    gap, left = Inches(0.4), Inches(0.8)
    width = (WIDE[0] - 2 * left - gap * (n - 1)) / n
    for i, (num, label) in enumerate(kpis):
        box = s.shapes.add_textbox(int(left + i * (width + gap)), Inches(2.3), int(width), Inches(2))
        tf = box.text_frame
        tf.text = num
        tf.paragraphs[0].runs[0].font.size = Pt(54)
        tf.paragraphs[0].runs[0].font.bold = True
        tf.paragraphs[0].alignment = PP_ALIGN.CENTER
        p = tf.add_paragraph()
        p.text = label
        p.alignment = PP_ALIGN.CENTER
        p.runs[0].font.size = Pt(16)


def _brand_grid(prs, title: str, cards: list[str]):
    s = _title_only(prs, title)
    n = len(cards)
    gap, left = Inches(0.35), Inches(0.8)
    width = (WIDE[0] - 2 * left - gap * (n - 1)) / n
    for i, text in enumerate(cards):
        card = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, int(left + i * (width + gap)), Inches(2.0),
                                  int(width), Inches(3.8))
        card.fill.solid()
        card.fill.fore_color.rgb = RGBColor(0xEE, 0xF2, 0xF8)
        card.line.fill.background()
        card.text_frame.text = text
        card.text_frame.paragraphs[0].runs[0].font.size = Pt(18)
        card.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor(0x22, 0x22, 0x22)


def _brand_picture(prs, title: str, shift: int = 0):
    s = _title_only(prs, title)
    pic = s.shapes.add_picture(_image(1200, 800, seed=3), Inches(0.8) + shift, Inches(1.8), Inches(6.2), Inches(4.4))
    _set_geom(pic, "roundRect", {"adj": 6000})
    _effect_lst(pic._element.spPr, '<a:outerShdw blurRad="152400" dist="38100" dir="5400000" algn="t" rotWithShape="0">'
                                   '<a:srgbClr val="000000"><a:alpha val="35000"/></a:srgbClr></a:outerShdw>')
    box = s.shapes.add_textbox(Inches(7.4), Inches(1.8), Inches(5.1), Inches(4.4))
    box.text_frame.word_wrap = True
    box.text_frame.text = "A short description sits next to the photograph and explains what it shows."
    box.text_frame.paragraphs[0].runs[0].font.size = Pt(20)


def _brand_chart(prs, title: str):
    s = _title_only(prs, title)
    data = CategoryChartData()
    data.categories = ["Q1", "Q2", "Q3", "Q4"]
    data.add_series("Revenue", (3.1, 3.8, 4.2, 5.0))
    s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.8), Inches(1.7), Inches(11.7), Inches(4.8), data)


def _brand_section(prs, title: str):
    s = prs.slides.add_slide(_layout(prs, "Section Header"))
    s.shapes.title.text = title
    s.placeholders[1].text = "Part of the annual review"


def build_brand(out: Path) -> list[Path]:
    """Five decks sharing one branded master, with overlapping slide structures (for merging)."""
    plans = [
        [("title", "Annual review", "Brand Co. 2026"), ("bullets", "Agenda", ["Where we are", "What we learned", "- Two surprises", "Next steps"]),
         ("section", "Results"), ("picture", "Our new office", 0), ("kpis", "Key numbers", [("42%", "Growth"), ("3.1m", "Users"), ("97", "NPS")]),
         ("title", "Thank you", "Questions welcome")],
        [("title", "Product update", "Spring release"), ("bullets", "What shipped", ["Faster search", "- Twice as fast", "New reports", "Mobile app"]),
         ("chart", "Revenue by quarter"), ("section", "Roadmap"), ("grid", "Three priorities", ["Reliability", "Speed", "Design"])],
        [("title", "Hiring plan", "Engineering"), ("grid", "Three pillars", ["People", "Process", "Platform"]),
         ("kpis", "Headcount", [("120", "Today"), ("150", "Target"), ("8", "Teams")]), ("bullets", "Open roles", ["Backend", "Frontend", "Design", "Data"])],
        [("title", "Customer stories", "Three examples"), ("picture", "A happy customer", 0),
         ("kpis", "Impact", [("2x", "Speed"), ("-30%", "Cost"), ("4.8", "Rating"), ("12", "Countries")]), ("section", "Case studies"),
         ("bullets", "Lessons", ["Start small", "- Pilot first", "Measure everything"])],
        [("title", "Board update", "Q4"), ("bullets", "Summary", ["On track", "Risks", "- Hiring", "- Supply"]),
         ("picture", "Site visit", 2000), ("chart", "Costs by quarter"), ("grid", "Focus areas", ["Growth", "Margin", "Team"])],
    ]
    paths = []
    for n, plan in enumerate(plans, start=1):
        prs = _brand_base()
        for item in plan:
            kind = item[0]
            if kind == "title":
                _brand_title(prs, item[1], item[2])
            elif kind == "bullets":
                _brand_bullets(prs, item[1], item[2])
            elif kind == "section":
                _brand_section(prs, item[1])
            elif kind == "picture":
                _brand_picture(prs, item[1], item[2])
            elif kind == "kpis":
                _brand_kpis(prs, item[1], item[2])
            elif kind == "grid":
                _brand_grid(prs, item[1], item[2])
            elif kind == "chart":
                _brand_chart(prs, item[1])
        paths.append(_save(prs, out / f"brand-{n}.pptx"))
    return paths


def build(out: Path, soffice: str | None = None, legacy: bool = True) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    built = {
        "basic": build_basic(out),
        "typography": build_typography(out),
        "image-styles": build_image_styles(out),
        "aspect-4x3": build_aspect_4x3(out),
        "canary-reference": build_canary(out),
    }
    for p in build_brand(out):
        built[p.stem] = p
    legacy_path = build_legacy(out, built["basic"], soffice) if legacy else None
    if legacy_path:
        built["legacy"] = legacy_path
    manifest = {
        "decks": {k: v.name for k, v in built.items()},
        "canaries": CANARIES,
        "legacy": "built" if legacy_path else ("skipped: LibreOffice not found" if legacy else "skipped"),
    }
    (out / "corpus.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
