"""Effective text properties, resolved through PowerPoint's inheritance chain.

For a paragraph at list level N in a shape, PowerPoint looks for each property in order:

    run rPr → paragraph pPr (and its defRPr)
    → the shape's own lstStyle lvlN
    → the layout placeholder's lstStyle lvlN       (placeholders only)
    → the master placeholder's lstStyle lvlN       (placeholders only)
    → master txStyles: titleStyle | bodyStyle lvlN  (placeholders only)
    → shape style fontRef (colour, font)            (non-placeholders)
    → theme objectDefaults txDef/spDef lstStyle      (non-placeholders)
    → presentation defaultTextStyle lvlN, then defPPr
    → built-in defaults (18 pt, left, black)

Body properties (insets, anchor, columns, autofit) inherit slide → layout → master placeholder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from pptt.ooxml import qn
from pptt.ooxml.color import Color, Theme
from pptt.ooxml.units import hundredths_pt, pct

TITLE_TYPES = {"title", "ctrTitle"}
DEFAULT_PT = 18.0
DEFAULT_INSETS_EMU = (91440, 45720, 91440, 45720)  # l, t, r, b


@dataclass
class TextContext:
    """Where a shape's text inherits from."""
    theme: Theme
    level_sources: list            # lstStyle-like elements, highest priority first
    body_prs: list                 # bodyPr elements, highest priority first
    font_ref: object | None = None  # p:style/a:fontRef
    presentation_default: object | None = None


@dataclass
class RunStyle:
    text: str
    size_pt: float
    bold: bool = False
    italic: bool = False
    underline: bool = False
    caps: str = "none"
    letter_spacing_pt: float = 0.0
    baseline: float = 0.0
    font: str | None = None
    color: Color | None = None


@dataclass
class ParagraphStyle:
    level: int
    align: str = "left"
    indent_emu: int = 0
    margin_left_emu: int = 0
    line_spacing: float | None = None       # multiple of single spacing
    line_spacing_pt: float | None = None
    space_before_pt: float = 0.0
    space_after_pt: float = 0.0
    bullet: str | None = None
    runs: list[RunStyle] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)

    @property
    def size_pt(self) -> float | None:
        sized = [r for r in self.runs if r.text.strip()]
        return max((r.size_pt for r in sized), default=None)


@dataclass
class BodyStyle:
    autofit: str = "none"          # none | shrink | resize_shape
    font_scale: float = 1.0        # normAutofit fontScale
    line_reduction: float = 0.0    # normAutofit lnSpcReduction
    anchor: str = "top"
    insets_emu: tuple[int, int, int, int] = DEFAULT_INSETS_EMU
    columns: int = 1
    wrap: bool = True
    vertical: bool = False


ALIGN = {"l": "left", "ctr": "center", "r": "right", "just": "justify", "dist": "justify", "justLow": "justify"}
ANCHOR = {"t": "top", "ctr": "middle", "b": "bottom", "just": "middle", "dist": "middle"}


def _lvl(container, level: int):
    if container is None:
        return None
    return container.find(qn(f"a:lvl{level}pPr"))


def ppr_chain(p_el, level: int, ctx: TextContext) -> list:
    chain = []
    ppr = p_el.find(qn("a:pPr"))
    if ppr is not None:
        chain.append(ppr)
    for src in ctx.level_sources:
        el = _lvl(src, level)
        if el is not None:
            chain.append(el)
    if ctx.presentation_default is not None:
        el = _lvl(ctx.presentation_default, level)
        if el is not None:
            chain.append(el)
        d = ctx.presentation_default.find(qn("a:defPPr"))
        if d is not None:
            chain.append(d)
    return chain


def _first_attr(els: Iterable, attr: str):
    for el in els:
        if el is not None and el.get(attr) is not None:
            return el.get(attr)
    return None


def _first_child(els: Iterable, tag: str):
    for el in els:
        if el is None:
            continue
        c = el.find(qn(tag))
        if c is not None:
            return c
    return None


def _spacing(el) -> tuple[float | None, float | None]:
    """lnSpc/spcBef/spcAft: (multiple, points)."""
    if el is None:
        return None, None
    p = el.find(qn("a:spcPct"))
    if p is not None:
        return pct(p.get("val")), None
    p = el.find(qn("a:spcPts"))
    if p is not None:
        return None, int(p.get("val", "0")) / 100.0
    return None, None


def body_style(ctx: TextContext) -> BodyStyle:
    bs = BodyStyle()
    prs = ctx.body_prs
    for el in prs:
        if el is None:
            continue
        if el.find(qn("a:normAutofit")) is not None:
            n = el.find(qn("a:normAutofit"))
            bs.autofit = "shrink"
            bs.font_scale = pct(n.get("fontScale"), 1.0)
            bs.line_reduction = pct(n.get("lnSpcReduction"), 0.0)
            break
        if el.find(qn("a:spAutoFit")) is not None:
            bs.autofit = "resize_shape"
            break
        if el.find(qn("a:noAutofit")) is not None:
            break
    bs.anchor = ANCHOR.get(_first_attr(prs, "anchor") or "t", "top")
    bs.insets_emu = tuple(int(_first_attr(prs, k) or d) for k, d in
                          zip(("lIns", "tIns", "rIns", "bIns"), DEFAULT_INSETS_EMU))  # type: ignore[assignment]
    bs.columns = int(_first_attr(prs, "numCol") or 1)
    bs.wrap = (_first_attr(prs, "wrap") or "square") != "none"
    bs.vertical = (_first_attr(prs, "vert") or "horz") not in ("horz",)
    return bs


def paragraphs(txbody, ctx: TextContext, body: BodyStyle | None = None) -> list[ParagraphStyle]:
    """Resolve every paragraph and run of a txBody. Sizes include autofit's fontScale."""
    body = body or body_style(ctx)
    out: list[ParagraphStyle] = []
    for p in txbody.findall(qn("a:p")):
        ppr = p.find(qn("a:pPr"))
        level = int(ppr.get("lvl", "0")) + 1 if ppr is not None else 1
        chain = ppr_chain(p, level, ctx)
        ps = ParagraphStyle(level=level)
        ps.align = ALIGN.get(_first_attr(chain, "algn") or "l", "left")
        ps.indent_emu = int(_first_attr(chain, "indent") or 0)
        ps.margin_left_emu = int(_first_attr(chain, "marL") or 0)
        mult, pts = _spacing(_first_child(chain, "a:lnSpc"))
        ps.line_spacing = None if mult is None else mult * (1 - body.line_reduction)
        ps.line_spacing_pt = pts
        bef_mult, bef_pt = _spacing(_first_child(chain, "a:spcBef"))
        aft_mult, aft_pt = _spacing(_first_child(chain, "a:spcAft"))
        bu_none = _first_child(chain, "a:buNone")
        bu_char = _first_child(chain, "a:buChar")
        bu_auto = _first_child(chain, "a:buAutoNum")
        # The nearest bullet definition wins: find which element in the chain defines one first.
        for el in chain:
            if el.find(qn("a:buNone")) is not None:
                ps.bullet = None
                break
            if el.find(qn("a:buChar")) is not None:
                ps.bullet = el.find(qn("a:buChar")).get("char")
                break
            if el.find(qn("a:buAutoNum")) is not None:
                ps.bullet = "#" + el.find(qn("a:buAutoNum")).get("type", "arabicPeriod")
                break
        del bu_none, bu_char, bu_auto

        defrprs = [el.find(qn("a:defRPr")) for el in chain]
        for child in p:
            if child.tag not in (qn("a:r"), qn("a:fld"), qn("a:br")):
                continue
            if child.tag == qn("a:br"):
                text = "\n"
            else:
                t = child.find(qn("a:t"))
                text = t.text if t is not None and t.text else ""
            rpr = child.find(qn("a:rPr"))
            out_chain = [rpr, *defrprs]
            out_run = _run(text, out_chain, ctx, body)
            ps.runs.append(out_run)
        if not ps.runs:
            # Empty paragraph: still record its size from endParaRPr / defaults (affects line height).
            end = p.find(qn("a:endParaRPr"))
            ps.runs.append(_run("", [end, *defrprs], ctx, body))
        # Percent spacing is a fraction of one line (PowerPoint's single line is 1.2 x the font size).
        line = 1.2 * (ps.size_pt or ps.runs[0].size_pt)
        ps.space_before_pt = round(bef_pt if bef_pt is not None else (bef_mult or 0.0) * line, 2)
        ps.space_after_pt = round(aft_pt if aft_pt is not None else (aft_mult or 0.0) * line, 2)
        out.append(ps)
    return out


def _run(text: str, chain: list, ctx: TextContext, body: BodyStyle) -> RunStyle:
    sz = hundredths_pt(_first_attr(chain, "sz"))
    size = (sz if sz is not None else DEFAULT_PT) * body.font_scale
    caps = _first_attr(chain, "cap") or "none"
    spc = _first_attr(chain, "spc")
    baseline = _first_attr(chain, "baseline")
    latin = _first_child(chain, "a:latin")
    font = ctx.theme.font(latin.get("typeface")) if latin is not None else None
    if font is None and ctx.font_ref is not None:
        font = ctx.theme.major if ctx.font_ref.get("idx") == "major" else ctx.theme.minor
    fill = _first_child(chain, "a:solidFill")
    color = ctx.theme.color(fill) if fill is not None else None
    if color is None and ctx.font_ref is not None:
        color = ctx.theme.color(ctx.font_ref)
    if color is None:
        color = ctx.theme.color(_scheme("tx1"))
    return RunStyle(
        text=text,
        size_pt=round(size, 2),
        bold=_first_attr(chain, "b") in ("1", "true"),
        italic=_first_attr(chain, "i") in ("1", "true"),
        underline=(_first_attr(chain, "u") or "none") != "none",
        caps={"all": "all", "small": "small"}.get(caps, "none"),
        letter_spacing_pt=int(spc) / 100.0 if spc else 0.0,
        baseline=pct(baseline, 0.0),
        font=font,
        color=color,
    )


def _scheme(val: str):
    from lxml import etree
    el = etree.Element(qn("a:schemeClr"))
    el.set("val", val)
    return el
