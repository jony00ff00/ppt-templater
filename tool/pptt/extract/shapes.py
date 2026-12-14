"""Walking a slide, layout or master shape tree into flat, fully resolved ShapeInfo records.

Groups are flattened (child coordinates mapped through each group's transform), placeholder
geometry and text styles are inherited from the layout and master, and picture styling is
captured. Nothing here decides what is a slot: see build.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lxml import etree

from pptt.ooxml import qn
from pptt.ooxml.color import Theme
from pptt.ooxml.imagestyle import capture as capture_image_style
from pptt.ooxml.imagestyle import crop as image_crop
from pptt.ooxml.text import BodyStyle, ParagraphStyle, TextContext, body_style, paragraphs
from pptt.ooxml.units import Canvas, angle, r

MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
TITLE_PH = {"title", "ctrTitle"}
OTHER_PH = {"dt", "ftr", "sldNum"}
CHART_URI = "http://schemas.openxmlformats.org/drawingml/2006/chart"
TABLE_URI = "http://schemas.openxmlformats.org/drawingml/2006/table"
DIAGRAM_URI = "http://schemas.openxmlformats.org/drawingml/2006/diagram"


@dataclass
class Ph:
    type: str
    idx: int
    el: Any  # the p:sp / p:pic / p:graphicFrame element


@dataclass
class ShapeInfo:
    tag: str                        # sp | pic | graphicFrame | cxnSp
    name: str
    box_emu: tuple[int, int, int, int]
    rotation: float = 0.0
    ph: Ph | None = None
    is_txbox: bool = False
    geom: str | None = None
    fill: Any = None
    line: dict | None = None
    paragraphs: list[ParagraphStyle] = field(default_factory=list)
    body: BodyStyle | None = None
    levels: list[ParagraphStyle] = field(default_factory=list)  # list levels 1..3 with no run overrides, unscaled
    image: dict | None = None       # {"style", "crop", "blob", "ext", "aspect"}
    chart: dict | None = None       # {"types": [...], "series": n}
    table: tuple[int, int] | None = None
    graphic: str | None = None      # diagram, ole, media…
    hidden: bool = False

    @property
    def has_text(self) -> bool:
        return any(p.text.strip() for p in self.paragraphs)


# ---------------------------------------------------------------- placeholders

def ph_info(el) -> Ph | None:
    nv = next((c for c in el if c.tag.startswith("{") and c.tag.endswith("Pr") and c.tag.split("}")[1].startswith("nv")), None)
    if nv is None:
        return None
    ph = nv.find(f"{qn('p:nvPr')}/{qn('p:ph')}")
    if ph is None:
        return None
    return Ph(ph.get("type", "obj"), int(ph.get("idx", "0")), el)


def master_type(ph_type: str) -> str:
    if ph_type in TITLE_PH:
        return "title"
    if ph_type in OTHER_PH:
        return ph_type
    return "body"


def placeholders(tree_owner) -> list[Ph]:
    tree = tree_owner._element.find(f"{qn('p:cSld')}/{qn('p:spTree')}")
    out = []
    for el in tree.iter(qn("p:sp"), qn("p:pic"), qn("p:graphicFrame")):
        info = ph_info(el)
        if info:
            out.append(info)
    return out


def match_layout_ph(ph: Ph, layout_phs: list[Ph]) -> Ph | None:
    # Title-like placeholders match by type first: their idx is often absent (0) on both sides.
    if ph.type in TITLE_PH:
        hit = next((p for p in layout_phs if p.type in TITLE_PH), None)
        if hit:
            return hit
    hit = next((p for p in layout_phs if p.idx == ph.idx and (ph.idx != 0 or p.type == ph.type)), None)
    if hit:
        return hit
    return next((p for p in layout_phs if master_type(p.type) == master_type(ph.type) and p.type == ph.type), None)


def match_master_ph(ph: Ph, master_phs: list[Ph]) -> Ph | None:
    want = master_type(ph.type)
    return next((p for p in master_phs if master_type(p.type) == want), None)


# ---------------------------------------------------------------- geometry

def _xfrm(el):
    if el.tag == qn("p:graphicFrame"):
        return el.find(qn("p:xfrm"))
    if el.tag == qn("p:grpSp"):
        return el.find(f"{qn('p:grpSpPr')}/{qn('a:xfrm')}")
    return el.find(f"{qn('p:spPr')}/{qn('a:xfrm')}")


def _off_ext(x):
    if x is None:
        return None
    off, ext = x.find(qn("a:off")), x.find(qn("a:ext"))
    if off is None or ext is None:
        return None
    return int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy"))


Transform = tuple[float, float, float, float]  # sx, sy, tx, ty
IDENTITY: Transform = (1.0, 1.0, 0.0, 0.0)


def _apply(t: Transform, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    sx, sy, tx, ty = t
    x, y, cx, cy = box
    return round(x * sx + tx), round(y * sy + ty), round(cx * sx), round(cy * sy)


def _group_transform(grp, parent: Transform) -> Transform:
    x = _xfrm(grp)
    if x is None:
        return parent
    oe = _off_ext(x)
    ch_off, ch_ext = x.find(qn("a:chOff")), x.find(qn("a:chExt"))
    if oe is None or ch_off is None or ch_ext is None:
        return parent
    ox, oy, cx, cy = oe
    chx, chy = int(ch_off.get("x")), int(ch_off.get("y"))
    chcx, chcy = int(ch_ext.get("cx")) or cx, int(ch_ext.get("cy")) or cy
    sx, sy = (cx / chcx if chcx else 1.0), (cy / chcy if chcy else 1.0)
    local = (sx, sy, ox - chx * sx, oy - chy * sy)
    psx, psy, ptx, pty = parent
    return (local[0] * psx, local[1] * psy, local[2] * psx + ptx, local[3] * psy + pty)


# ---------------------------------------------------------------- fills and lines

def resolve_fill(sppr, style_el, theme: Theme, canvas: Canvas, asset_cb=None):
    """IR fill for a shape: colour, gradient, image, none, or None when there is no fill."""
    if sppr is not None:
        for child in sppr:
            tag = child.tag.split("}")[1]
            if tag == "noFill":
                return {"kind": "none"}
            if tag == "solidFill":
                c = theme.color(child)
                return c.ref() if c else None
            if tag == "gradFill":
                return gradient(child, theme)
            if tag == "blipFill":
                return {"kind": "image", "asset": asset_cb(child)} if asset_cb else {"kind": "image"}
            if tag == "pattFill":
                return {"kind": "pattern"}
            if tag == "grpFill":
                return None
    if style_el is not None:
        ref = style_el.find(qn("a:fillRef"))
        if ref is not None and ref.get("idx", "0") != "0":
            c = theme.color(ref)
            return c.ref() if c else None
    return None


def gradient(grad, theme: Theme) -> dict:
    stops = []
    for gs in grad.iter(qn("a:gs")):
        c = theme.color(gs)
        if c:
            stops.append({"at": r(int(gs.get("pos", "0")) / 100000, 4), "color": c.ref()})
    lin = grad.find(qn("a:lin"))
    out = {"kind": "radial" if grad.find(qn("a:path")) is not None else "linear", "stops": stops}
    if lin is not None:
        out["angle"] = r(angle(lin.get("ang")), 2)
    return out


def resolve_line(sppr, style_el, theme: Theme, canvas: Canvas) -> dict | None:
    ln = sppr.find(qn("a:ln")) if sppr is not None else None
    color = None
    if ln is not None:
        if ln.find(qn("a:noFill")) is not None:
            return None
        f = ln.find(qn("a:solidFill"))
        if f is not None:
            c = theme.color(f)
            color = c.ref() if c else None
    if color is None and style_el is not None:
        ref = style_el.find(qn("a:lnRef"))
        if ref is not None and ref.get("idx", "0") != "0":
            c = theme.color(ref)
            color = c.ref() if c else None
    if color is None:
        return None
    out: dict[str, Any] = {"color": color, "width": canvas.px(int(ln.get("w", "12700")) if ln is not None else 12700)}
    dash = ln.find(qn("a:prstDash")) if ln is not None else None
    if dash is not None and dash.get("val", "solid") != "solid":
        out["dash"] = dash.get("val")
    return out


# ---------------------------------------------------------------- text

def _lst(el):
    tx = el.find(qn("p:txBody"))
    return tx.find(qn("a:lstStyle")) if tx is not None else None


def _bodypr(el):
    tx = el.find(qn("p:txBody"))
    return tx.find(qn("a:bodyPr")) if tx is not None else None


@dataclass
class Context:
    """What a shape tree inherits from."""
    canvas: Canvas
    theme: Theme
    pres_default: Any
    master: Any                      # pptx SlideMaster
    layout_phs: list[Ph]             # empty when walking a layout or master
    master_phs: list[Ph]             # empty when walking a master
    object_defaults: Any = None      # theme objectDefaults
    part: Any = None                 # the pptx part owning the tree (for relationships)


def text_context(el, ph: Ph | None, ctx: Context) -> TextContext:
    if ph is not None:
        lay = match_layout_ph(ph, ctx.layout_phs) if ctx.layout_phs else None
        mas_from = lay or ph
        mas = match_master_ph(mas_from, ctx.master_phs) if ctx.master_phs else None
        tx_styles = ctx.master._element.find(qn("p:txStyles"))
        which = {"title": "p:titleStyle", "dt": "p:otherStyle", "ftr": "p:otherStyle",
                 "sldNum": "p:otherStyle"}.get(master_type(ph.type), "p:bodyStyle")
        master_style = tx_styles.find(qn(which)) if tx_styles is not None else None
        levels = [_lst(el), _lst(lay.el) if lay else None, _lst(mas.el) if mas else None, master_style]
        bodies = [_bodypr(el), _bodypr(lay.el) if lay else None, _bodypr(mas.el) if mas else None]
        return TextContext(ctx.theme, [x for x in levels if x is not None], [x for x in bodies if x is not None],
                           None, ctx.pres_default)
    style = el.find(qn("p:style"))
    font_ref = style.find(qn("a:fontRef")) if style is not None else None
    defaults = None
    if ctx.object_defaults is not None:
        is_tx = _is_txbox(el)
        d = ctx.object_defaults.find(qn("a:txDef") if is_tx else qn("a:spDef"))
        if d is not None:
            defaults = d
    levels = [_lst(el)]
    bodies = [_bodypr(el)]
    if defaults is not None:
        levels.append(defaults.find(qn("a:lstStyle")))
        bodies.append(defaults.find(qn("a:bodyPr")))
    return TextContext(ctx.theme, [x for x in levels if x is not None], [x for x in bodies if x is not None],
                       font_ref, ctx.pres_default)


def _is_txbox(el) -> bool:
    c = el.find(f"{qn('p:nvSpPr')}/{qn('p:cNvSpPr')}")
    return c is not None and c.get("txBox") in ("1", "true")


def _levels(tctx: TextContext, body: BodyStyle, n: int = 3) -> list[ParagraphStyle]:
    """How each list level looks with no run overrides (sizes unscaled by autofit)."""
    tx = etree.Element(qn("p:txBody"))
    for lvl in range(n):
        p = etree.SubElement(tx, qn("a:p"))
        etree.SubElement(p, qn("a:pPr")).set("lvl", str(lvl))
    plain = BodyStyle(**{**body.__dict__, "font_scale": 1.0, "line_reduction": 0.0})
    return paragraphs(tx, tctx, plain)


# ---------------------------------------------------------------- the walk

def walk(owner, ctx: Context, asset_cb=None) -> list[ShapeInfo]:
    """All drawable shapes of a slide/layout/master, in z-order, groups flattened."""
    tree = owner._element.find(f"{qn('p:cSld')}/{qn('p:spTree')}")
    out: list[ShapeInfo] = []
    _walk(tree, IDENTITY, ctx, out, asset_cb)
    return out


def _children(tree):
    for el in tree:
        if el.tag == f"{{{MC}}}AlternateContent":
            fb = el.find(f"{{{MC}}}Fallback")
            choice = el.find(f"{{{MC}}}Choice")
            pick = fb if fb is not None and len(fb) else choice
            if pick is not None:
                yield from _children(pick)
            continue
        yield el


def _walk(tree, t: Transform, ctx: Context, out: list[ShapeInfo], asset_cb) -> None:
    for el in _children(tree):
        tag = el.tag.split("}")[1] if el.tag.startswith("{") else el.tag
        if tag == "grpSp":
            _walk(el, _group_transform(el, t), ctx, out, asset_cb)
        elif tag in ("sp", "pic", "graphicFrame", "cxnSp"):
            info = shape_info(el, tag, t, ctx, asset_cb)
            if info is not None:
                out.append(info)


def _inherited_box(el, ph: Ph | None, ctx: Context):
    box = _off_ext(_xfrm(el))
    if box is not None or ph is None:
        return box
    lay = match_layout_ph(ph, ctx.layout_phs) if ctx.layout_phs else None
    if lay is not None:
        box = _off_ext(_xfrm(lay.el))
        if box is not None:
            return box
    mas = match_master_ph(lay or ph, ctx.master_phs) if ctx.master_phs else None
    return _off_ext(_xfrm(mas.el)) if mas is not None else None


def shape_info(el, tag: str, t: Transform, ctx: Context, asset_cb=None) -> ShapeInfo | None:
    ph = ph_info(el)
    raw = _inherited_box(el, ph, ctx)
    if raw is None:
        return None
    nv = next((c for c in el if c.tag.split("}")[1].startswith("nv")), None)
    cnv = nv.find(qn("p:cNvPr")) if nv is not None else None
    info = ShapeInfo(tag=tag, name=cnv.get("name", "") if cnv is not None else "",
                     box_emu=_apply(t, raw), ph=ph, is_txbox=_is_txbox(el) if tag == "sp" else False,
                     hidden=cnv is not None and cnv.get("hidden") in ("1", "true"))
    x = _xfrm(el)
    if x is not None and x.get("rot"):
        info.rotation = r(angle(x.get("rot")), 2)
    sppr = el.find(qn("p:spPr"))
    style_el = el.find(qn("p:style"))
    if sppr is not None:
        g = sppr.find(qn("a:prstGeom"))
        info.geom = g.get("prst") if g is not None else ("custom" if sppr.find(qn("a:custGeom")) is not None else None)

    if tag == "pic":
        blip_fill = el.find(qn("p:blipFill"))
        info.image = _image(el, blip_fill, ctx, info)
    elif tag in ("sp", "cxnSp"):
        bf = sppr.find(qn("a:blipFill")) if sppr is not None else None
        if bf is not None:
            info.image = _image(el, bf, ctx, info)
        else:
            info.fill = resolve_fill(sppr, style_el, ctx.theme, ctx.canvas, asset_cb)
        info.line = resolve_line(sppr, style_el, ctx.theme, ctx.canvas)
    elif tag == "graphicFrame":
        gd = el.find(f"{qn('a:graphic')}/{qn('a:graphicData')}")
        uri = gd.get("uri") if gd is not None else ""
        if uri == CHART_URI:
            info.chart = _chart(gd, ctx)
        elif uri == TABLE_URI:
            tbl = gd.find(qn("a:tbl"))
            rows = tbl.findall(qn("a:tr")) if tbl is not None else []
            cols = tbl.find(qn("a:tblGrid")).findall(qn("a:gridCol")) if tbl is not None else []
            info.table = (len(rows), len(cols))
        elif uri == DIAGRAM_URI:
            info.graphic = "diagram"
        else:
            info.graphic = "embedded"

    tx = el.find(qn("p:txBody"))
    if tag == "sp":
        tctx = text_context(el, ph, ctx)
        info.body = body_style(tctx)
        if tx is None and ph is not None:
            # An empty placeholder: style comes from the layout's prompt text.
            lay = match_layout_ph(ph, ctx.layout_phs) if ctx.layout_phs else None
            tx = lay.el.find(qn("p:txBody")) if lay is not None else None
            info.paragraphs = [_blank(p) for p in paragraphs(tx, tctx, info.body)] if tx is not None else []
        elif tx is not None:
            info.paragraphs = paragraphs(tx, tctx, info.body)
            if ph is not None and not ctx.layout_phs:
                # Layout and master placeholders hold prompt text, never content.
                info.paragraphs = [_blank(p) for p in info.paragraphs]
        info.levels = _levels(tctx, info.body)
    return info


def _blank(p: ParagraphStyle) -> ParagraphStyle:
    for run in p.runs:
        run.text = ""
    return p


def _image(el, blip_fill, ctx: Context, info: ShapeInfo) -> dict:
    style = capture_image_style(el, blip_fill, ctx.theme, ctx.canvas, info.box_emu[2:])
    out: dict[str, Any] = {"style": style, "crop": image_crop(blip_fill)}
    blip = blip_fill.find(qn("a:blip")) if blip_fill is not None else None
    rid = blip.get(qn("r:embed")) if blip is not None else None
    if rid and ctx.part is not None:
        try:
            part = ctx.part.related_part(rid)
            out["blob"] = part.blob
            out["ext"] = part.partname.ext
            try:
                from PIL import Image
                import io
                with Image.open(io.BytesIO(part.blob)) as im:
                    out["pixels"] = im.size
            except Exception:
                pass
        except KeyError:
            pass
    cx, cy = info.box_emu[2:]
    if cy:
        out["aspect"] = r(cx / cy, 3)
    return out


def _chart(gd, ctx: Context) -> dict:
    c = gd.find(qn("c:chart"))
    rid = c.get(qn("r:id")) if c is not None else None
    out: dict[str, Any] = {"types": [], "series": 0}
    if not rid or ctx.part is None:
        return out
    try:
        part = ctx.part.related_part(rid)
    except KeyError:
        return out
    root = etree.fromstring(part.blob)
    plot = root.find(f".//{qn('c:plotArea')}")
    if plot is None:
        return out
    for child in plot:
        name = child.tag.split("}")[1]
        if name.endswith("Chart"):
            out["types"].append(name[: -len("Chart")])
            out["series"] += len(child.findall(qn("c:ser")))
    return out
