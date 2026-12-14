"""Turning decks' resolved shapes into the template IR (layouts → variants → elements, plus tokens).

Several decks of one template are read with a shared registry; layouts that match across decks
(same name and structure) are merged, and slides group into variants by structure, with a small
tolerance on positions so that a shape nudged by a fraction of a millimetre is not a new variant.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from pptt.extract.deck import Deck
from pptt.extract.shapes import Context, ShapeInfo, placeholders, resolve_fill, walk
from pptt.ooxml import qn
from pptt.ooxml.imagestyle import style_name
from pptt.ooxml.text import ParagraphStyle
from pptt.ooxml.units import r

PH_ROLE = {
    "title": "title", "ctrTitle": "title", "subTitle": "subtitle", "body": "body", "obj": "body",
    "pic": "image", "chart": "chart", "tbl": "table", "dgm": "embedded", "media": "media",
    "clipArt": "image", "dt": "date", "ftr": "footer", "sldNum": "slide_number",
}
OPTIONAL_ROLES = {"date", "footer", "slide_number"}
TEXT_ROLES = {"title", "subtitle", "body", "quote", "caption", "number", "footer", "date", "slide_number", "other"}
TYPE_GROUP = {"date": "footer", "slide_number": "footer"}
SERIF_HINTS = ("serif", "times", "georgia", "garamond", "cambria", "palatino", "book", "baskerville")
BOX_ROUND = 3  # decimal places kept in element keys
BOX_TOL = 0.01  # boxes within 1% of the slide on every edge count as the same position


# ---------------------------------------------------------------- small helpers

def slugify(text: str, fallback: str = "item") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48].strip("-")
    return s or fallback


def unique(base: str, taken: set[str]) -> str:
    out, n = base, 2
    while out in taken:
        out = f"{base}-{n}"
        n += 1
    taken.add(out)
    return out


def percentiles(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    v = sorted(values)

    def at(q: float) -> float:
        k = (len(v) - 1) * q
        lo, hi = int(k), min(int(k) + 1, len(v) - 1)
        return r(v[lo] + (v[hi] - v[lo]) * (k - lo), 1)

    return {"p10": at(0.1), "p50": at(0.5), "p90": at(0.9)}


def _words(text: str) -> int:
    return len(text.split())


# ---------------------------------------------------------------- registries shared across the deck

@dataclass
class Registry:
    fonts: dict[str, str] = field(default_factory=dict)          # family -> token name
    image_styles: dict[str, str] = field(default_factory=dict)   # canonical json -> token name
    image_style_values: dict[str, dict] = field(default_factory=dict)
    assets: dict[str, dict] = field(default_factory=dict)        # id -> {"id","kind","uri","blob"}
    type_uses: list[tuple[str, dict, float]] = field(default_factory=list)  # (group, signature, displayed pt)

    def font_ref(self, family: str | None, deck: Deck, prefer: str = "body") -> str | None:
        if not family:
            return None
        th = deck.primary_theme
        if family == th.major and family == th.minor:
            name = prefer
        elif family == th.major:
            name = "heading"
        elif family == th.minor:
            name = "body"
        else:
            name = self.fonts.get(family) or unique(slugify(family, "font"), set(self.fonts.values()) | {"heading", "body"})
        self.fonts[family] = name
        return f"token:font.{name}"

    def image_style(self, style: dict) -> str | None:
        style = {k: v for k, v in style.items() if not (k == "fit" and v == "cover")}
        if not style:
            return None
        key = json.dumps(style, sort_keys=True)
        if key not in self.image_styles:
            name = unique(style_name(style), set(self.image_styles.values()))
            self.image_styles[key] = name
            self.image_style_values[name] = style
        return f"token:imageStyle.{self.image_styles[key]}"

    def asset(self, blob: bytes, ext: str) -> str:
        aid = "img-" + hashlib.sha256(blob).hexdigest()[:12]
        if aid not in self.assets:
            self.assets[aid] = {"id": aid, "kind": "svg" if ext == "svg" else "image",
                                "uri": f"assets/{aid}.{ext}", "blob": blob}
        return aid


# ---------------------------------------------------------------- text styles

def _dominant(paras: list[ParagraphStyle], levels: list[ParagraphStyle]):
    """The run that best represents a text box's styling: most characters, level-1 first."""
    runs = [(len(run.text.strip()), run) for p in paras if p.level == 1 for run in p.runs if run.text.strip()]
    if not runs:
        runs = [(len(run.text.strip()), run) for p in paras for run in p.runs if run.text.strip()]
    if not runs:
        return None
    weights: Counter = Counter()
    by_key: dict = {}
    for n, run in runs:
        k = (run.size_pt, run.bold, run.italic, run.caps, run.font, run.color)
        weights[k] += n
        by_key.setdefault(k, run)
    return by_key[weights.most_common(1)[0][0]]


def text_style(info: ShapeInfo, role: str, deck: Deck, reg: Registry) -> tuple[dict, dict]:
    """(slot text style, type signature). Sizes in the signature are design sizes (before autofit)."""
    body = info.body
    scale = body.font_scale if body else 1.0
    base = info.levels[0] if info.levels else None
    run = _dominant(info.paragraphs, info.levels)
    if role == "number":
        # The figure, not its label, defines a number slot's style.
        sized = [x for p in info.paragraphs for x in p.runs if x.text.strip()]
        run = max(sized, key=lambda x: x.size_pt) if sized else run
    if run is not None:
        design_pt = r(run.size_pt / scale, 2)   # paragraph sizes include autofit's fontScale
    else:
        run = base.runs[0] if base else None  # empty box: the level-1 default (already unscaled)
        design_pt = run.size_pt if run else 18.0
    first = info.paragraphs[0] if info.paragraphs else base
    sig: dict[str, Any] = {"pt": design_pt}
    if run and run.bold:
        sig["weight"] = 700
    if run and run.italic:
        sig["italic"] = True
    if run and run.caps != "none":
        sig["caps"] = run.caps
    if run and run.letter_spacing_pt:
        sig["letterSpacing"] = run.letter_spacing_pt
    if first is not None and first.line_spacing:
        sig["lineHeight"] = r(first.line_spacing / (1 - body.line_reduction) if body and body.line_reduction < 1 else first.line_spacing, 3)
    if base is not None:
        if base.space_before_pt:
            sig["spaceBefore"] = base.space_before_pt
        if base.space_after_pt:
            sig["spaceAfter"] = base.space_after_pt
    if role in ("body", "other") and len(info.levels) > 1:
        lv = []
        for p in info.levels:
            item = {"pt": p.runs[0].size_pt, "indent": r(p.margin_left_emu / deck.canvas.w, 4)}
            if p.indent_emu < 0:
                item["hang"] = r(-p.indent_emu / deck.canvas.w, 4)
            if p.bullet:
                item["bullet"] = p.bullet
            if p.space_before_pt:
                item["spaceBefore"] = p.space_before_pt
            lv.append(item)
        if len({x["pt"] for x in lv}) > 1 or any("bullet" in x for x in lv):
            sig["levels"] = lv

    style: dict[str, Any] = {}
    font = reg.font_ref(run.font if run else None, deck, "heading" if role in ("title", "subtitle") else "body")
    if font:
        style["font"] = font
    if run and run.color:
        style["color"] = run.color.ref()
    if first is not None:
        style["align"] = first.align
    if body:
        style["anchor"] = body.anchor
        style["autofit"] = body.autofit
        style["insets"] = [deck.canvas.px(v) for v in body.insets_emu]
        if body.columns > 1:
            style["columns"] = body.columns
        if not body.wrap:
            style["wrap"] = False
    displayed = r(design_pt * scale, 2)
    return style, {"sig": sig, "displayed": displayed}


def _is_stat(p: ParagraphStyle) -> bool:
    t = p.text.strip()
    return (p.size_pt or 0) >= 36 and 0 < len(t) <= 8 and any(ch.isdigit() for ch in t)


def text_role(info: ShapeInfo) -> str:
    """Role of a text box that is not a placeholder. A big short figure (with or without a label
    under it) is a number; small text is a caption."""
    filled = [p for p in info.paragraphs if p.text.strip()]
    size = max((p.size_pt or 0 for p in filled), default=0)
    if filled and _is_stat(max(filled, key=lambda p: p.size_pt or 0)) and len(filled) <= 3:
        return "number"
    if size and size <= 12:
        return "caption"
    return "body"


# ---------------------------------------------------------------- elements

@dataclass
class Element:
    ir: dict                     # the IR element (without type ref resolution)
    key: tuple                   # identity for grouping slides into variants
    stats: dict = field(default_factory=dict)   # slot statistics for this one occurrence
    type_use: dict | None = None  # {"group", "sig", "displayed"} for text slots
    info: ShapeInfo | None = None  # the shape it came from (for filling the variant with this slide's content)


def _box_key(box: list[float]) -> tuple:
    return tuple(round(v, BOX_ROUND) for v in box)


def _is_box(t: Any) -> bool:
    return isinstance(t, tuple) and len(t) == 4 and all(isinstance(v, (int, float)) for v in t)


def keys_match(a: Any, b: Any, tol: float = BOX_TOL) -> bool:
    """Element keys (and tuples of them) equal, except that boxes may differ by up to `tol`."""
    if _is_box(a) and _is_box(b):
        return all(abs(x - y) <= tol + 1e-9 for x, y in zip(a, b))
    if isinstance(a, tuple) and isinstance(b, tuple):
        return len(a) == len(b) and all(keys_match(x, y, tol) for x, y in zip(a, b))
    return a == b


def decoration(info: ShapeInfo, deck: Deck, reg: Registry) -> Element | None:
    """A master/layout shape, or a slide shape that is design rather than content."""
    box = deck.canvas.box(*info.box_emu)
    if info.image is not None:
        blob = info.image.get("blob")
        if not blob:
            return None
        aid = reg.asset(blob, info.image.get("ext", "png"))
        el = {"kind": "asset", "box": box, "asset": aid}
        st = reg.image_style(info.image["style"])
        if st:
            el["style"] = st
        return Element(el, ("asset", aid, _box_key(box)))
    if info.tag not in ("sp", "cxnSp"):
        return None
    if info.fill in (None, {"kind": "none"}) and info.line is None and not info.has_text:
        return None
    el: dict[str, Any] = {"kind": "shape", "box": box}
    if info.geom:
        el["geom"] = info.geom
    if info.fill is not None:
        el["fill"] = info.fill
    if info.line is not None:
        el["line"] = info.line
    if info.rotation:
        el["rotation"] = info.rotation
    if info.has_text:
        el["text"] = "\n".join(p.text for p in info.paragraphs).strip()
        style, use = text_style(info, "other", deck, reg)
        el["textStyle"] = style
        return Element(el, ("shape", info.geom, _box_key(box), "text"), type_use={"group": "decoration", **use})
    return Element(el, ("shape", info.geom, _box_key(box), json.dumps(info.fill, sort_keys=True)))


def slot(info: ShapeInfo, role: str, deck: Deck, reg: Registry, *, from_layout: bool = False) -> list[Element]:
    box = deck.canvas.box(*info.box_emu)
    out: list[Element] = []
    el: dict[str, Any] = {"kind": "slot", "id": "", "role": role, "box": box}
    stats: dict[str, Any] = {}
    type_use = None
    if role == "image" or (info.image is not None and role not in ("chart", "table")):
        el["role"] = "image"
        img: dict[str, Any] = {}
        if info.image is not None:
            st = reg.image_style(info.image["style"])
            if st:
                img["style"] = st
            img["fit"] = info.image["style"].get("fit", "cover")
            if info.image.get("aspect"):
                stats["aspect"] = info.image["aspect"]
        elif info.geom and info.geom != "rect":
            st = reg.image_style({"mask": {"preset": info.geom}})
            if st:
                img["style"] = st
        el["image"] = img
    elif role == "chart":
        el["chart"] = {"types": (info.chart or {}).get("types", [])}
        stats["series"] = (info.chart or {}).get("series", 0)
    elif role == "table":
        stats["table"] = info.table
    elif role in TEXT_ROLES:
        style, use = text_style(info, role, deck, reg)
        el["text"] = style
        type_use = {"group": TYPE_GROUP.get(role, role), **use}
        text = "\n".join(p.text for p in info.paragraphs).strip()
        stats["chars"] = 0 if from_layout else len(text)
        stats["words"] = 0 if from_layout else _words(text)
        filled = [p for p in info.paragraphs if p.text.strip()]
        stats["items"] = len(filled)
        stats["depth"] = max((p.level for p in filled), default=1)
    key_extra = el.get("image", {}).get("style") if "image" in el else None
    out.append(Element(el, ("slot", el["role"], _box_key(box), key_extra), stats, type_use, info))
    return out


def slide_elements(shapes: list[ShapeInfo], deck: Deck, reg: Registry) -> list[Element]:
    out: list[Element] = []
    for info in shapes:
        if info.hidden:
            continue
        if info.ph is not None:
            role = PH_ROLE.get(info.ph.type, "other")
            if info.chart is not None:
                role = "chart"
            elif info.table is not None:
                role = "table"
            elif info.image is not None:
                role = "image"
            elif info.graphic:
                role = "embedded"
            out.extend(slot(info, role, deck, reg))
        elif info.image is not None:
            out.extend(slot(info, "image", deck, reg))
        elif info.chart is not None:
            out.extend(slot(info, "chart", deck, reg))
        elif info.table is not None:
            out.extend(slot(info, "table", deck, reg))
        elif info.graphic:
            out.extend(slot(info, "embedded", deck, reg))
        elif info.has_text:
            deco = decoration(info, deck, reg) if (info.fill not in (None, {"kind": "none"}) or info.line) else None
            if deco is not None:
                deco.ir.pop("text", None)
                deco.ir.pop("textStyle", None)
                deco.type_use = None
                deco.key = ("shape", info.geom, _box_key(deco.ir["box"]), json.dumps(info.fill, sort_keys=True))
                out.append(deco)
            out.extend(slot(info, text_role(info), deck, reg))
        else:
            deco = decoration(info, deck, reg)
            if deco is not None:
                out.append(deco)
    return out


def layout_elements(phs_shapes: list[ShapeInfo], deck: Deck, reg: Registry) -> list[Element]:
    """Slots for a layout nobody used: its placeholders, with footer-type slots optional."""
    out: list[Element] = []
    for info in phs_shapes:
        role = PH_ROLE.get(info.ph.type, "other")
        for e in slot(info, role, deck, reg, from_layout=True):
            if role in OPTIONAL_ROLES:
                e.ir["optional"] = True
            out.append(e)
    return out


# ---------------------------------------------------------------- backgrounds

def background(owner, theme, deck: Deck, reg: Registry, part) -> Any:
    bg = owner._element.find(f"{qn('p:cSld')}/{qn('p:bg')}")
    if bg is None:
        return None
    pr = bg.find(qn("p:bgPr"))

    def asset_cb(blip_fill) -> str | None:
        blip = blip_fill.find(qn("a:blip"))
        rid = blip.get(qn("r:embed")) if blip is not None else None
        try:
            p = part.related_part(rid)
        except (KeyError, TypeError):
            return None
        return reg.asset(p.blob, p.partname.ext)

    if pr is not None:
        return resolve_fill(pr, None, theme, deck.canvas, asset_cb)
    ref = bg.find(qn("p:bgRef"))
    if ref is not None:
        c = theme.color(ref)
        return c.ref() if c else None
    return None


# ---------------------------------------------------------------- the deck

@dataclass
class SlideRecord:
    index: int
    layout: Any
    hidden: bool
    background: Any
    elements: list[Element]
    source: str = "src-1"


@dataclass
class LayoutRecord:
    layout: Any
    master: Any
    name: str
    phs: list[ShapeInfo]
    decorations: list[Element]
    background: Any
    slides: list[SlideRecord] = field(default_factory=list)
    deck: Any = None
    source: str = "src-1"
    also_in: list[str] = field(default_factory=list)   # other sources with the same layout

    def key(self) -> tuple:
        """Structure for matching layouts across decks: decorations and placeholder roles and boxes."""
        phs = tuple((PH_ROLE.get(s.ph.type, "other"), _box_key(self.deck.canvas.box(*s.box_emu))) for s in self.phs)
        return (tuple(d.key for d in self.decorations), phs)


def _show_master(el) -> bool:
    return el.get("showMasterSp", "1") not in ("0", "false")


def read_deck(deck: Deck, reg: Registry, source_id: str = "src-1") -> list[LayoutRecord]:
    prs = deck.prs
    layouts: dict[int, LayoutRecord] = {}
    master_cache: dict[int, tuple] = {}
    for master in prs.slide_masters:
        theme = deck.theme_for(master)
        mphs = placeholders(master)
        obj_defaults = deck.theme_el(master).find(qn("a:objectDefaults"))
        mctx = Context(deck.canvas, theme, deck.pres_default, master, [], [], obj_defaults, master.part)
        mshapes = walk(master, mctx)
        mdecos = [d for s in mshapes if s.ph is None and not s.hidden for d in [decoration(s, deck, reg)] if d]
        mbg = background(master, theme, deck, reg, master.part)
        master_cache[id(master)] = (mphs, obj_defaults, mdecos, mbg)
        for layout in master.slide_layouts:
            ltheme = deck.theme_for(master, layout._element)
            lctx = Context(deck.canvas, ltheme, deck.pres_default, master, [], mphs, obj_defaults, layout.part)
            lshapes = walk(layout, lctx)
            ldecos = [d for s in lshapes if s.ph is None and not s.hidden for d in [decoration(s, deck, reg)] if d]
            decos = (mdecos if _show_master(layout._element) else []) + ldecos
            lbg = background(layout, ltheme, deck, reg, layout.part) or mbg
            layouts[id(layout)] = LayoutRecord(layout, master, layout.name or "Layout",
                                               [s for s in lshapes if s.ph is not None and not s.hidden],
                                               decos, lbg, deck=deck, source=source_id)

    hidden_attr = ("0", "false")
    for n, slide in enumerate(prs.slides):
        layout = slide.slide_layout
        master = layout.slide_master
        rec = layouts[id(layout)]
        mphs, obj_defaults, _, _ = master_cache[id(master)]
        theme = deck.theme_for(master, layout._element, slide._element)
        ctx = Context(deck.canvas, theme, deck.pres_default, master, placeholders(layout), mphs,
                      obj_defaults, slide.part)
        shapes = walk(slide, ctx)
        own = slide_elements(shapes, deck, reg)
        decos = rec.decorations if _show_master(slide._element) else []
        bg = background(slide, theme, deck, reg, slide.part) or rec.background
        rec.slides.append(SlideRecord(n, layout, slide._element.get("show") in hidden_attr, bg, decos + own,
                                      source_id))
    return list(layouts.values())


# ---------------------------------------------------------------- variants

def _assign_ids(elements: list[dict]) -> None:
    slots = [e for e in elements if e["kind"] == "slot"]
    taken: set[str] = set()
    for e in sorted(slots, key=lambda e: (e["role"], round(e["box"][1], 1), e["box"][0])):
        e["id"] = unique(e["role"].replace("_", "-"), taken)


def _variant_from(records: list[list[Element]], hidden: list[bool], bgs: list[Any], slide_ids: list[int],
                  sources: list[str]) -> tuple[dict, list[dict]]:
    """Merge slides that share a structure. Returns the variant and its text-slot type uses."""
    base = records[0]
    elements = [json.loads(json.dumps(e.ir)) for e in base]
    uses: list[dict] = []
    for i, e in enumerate(elements):
        occurrences = [rec[i] for rec in records]
        # Most common text style among the slides for this slot.
        if e["kind"] == "slot" and "text" in e:
            styles = Counter(json.dumps(o.ir.get("text"), sort_keys=True) for o in occurrences)
            e["text"] = json.loads(styles.most_common(1)[0][0])
        for o in occurrences:
            if o.type_use:
                uses.append({**o.type_use, "element": e})
        st = [o.stats for o in occurrences]
        if e["kind"] == "slot" and st and "chars" in st[0] and any(s.get("chars") for s in st):
            e["constraints"] = {"chars": percentiles([s["chars"] for s in st]),
                                "words": percentiles([s["words"] for s in st])}
            if e["role"] == "body":
                e["list"] = {"maxDepth": max(s["depth"] for s in st),
                             "items": percentiles([s["items"] for s in st])}
        if e["kind"] == "slot" and e.get("role") == "image":
            aspects = [s["aspect"] for s in st if "aspect" in s]
            if aspects:
                e.setdefault("image", {})["aspect"] = [min(aspects), max(aspects)]
        if e["kind"] == "slot" and e.get("role") == "chart":
            series = [s.get("series", 0) for s in st]
            if any(series):
                e["chart"]["series"] = [min(series), max(series)]
    _assign_ids(elements)
    variant: dict[str, Any] = {"id": "", "elements": elements, "evidence": len(records)}
    if records and slide_ids and sources:
        variant["sources"] = list(dict.fromkeys(sources))
    bg = Counter(json.dumps(b, sort_keys=True) for b in bgs).most_common(1)[0][0] if bgs else "null"
    if json.loads(bg) is not None:
        variant["background"] = {"fill": json.loads(bg)}
    if hidden and all(hidden):
        variant["hidden"] = True
    return variant, uses


def merge_records(per_deck: list[list[LayoutRecord]]) -> list[LayoutRecord]:
    """Cluster layouts across decks: same name (ignoring case) and the same structure."""
    merged: list[LayoutRecord] = []
    for records in per_deck:
        for rec in records:
            name = rec.name.strip().lower()
            hit = next((m for m in merged if m.name.strip().lower() == name and keys_match(m.key(), rec.key())), None)
            if hit is None:
                merged.append(rec)
            else:
                hit.slides.extend(rec.slides)
                if rec.source != hit.source and rec.source not in hit.also_in:
                    hit.also_in.append(rec.source)
    return merged


def group_slides(slides: list[SlideRecord]) -> list[list[SlideRecord]]:
    """Slides with the same structure (positions within BOX_TOL) form one variant."""
    groups: list[tuple[tuple, list[SlideRecord]]] = []
    for srec in slides:
        key = tuple(e.key for e in srec.elements)
        for gkey, members in groups:
            if keys_match(gkey, key):
                members.append(srec)
                break
        else:
            groups.append((key, [srec]))
    return [members for _, members in groups]


def build_layouts(records: list[LayoutRecord], deck: Deck, reg: Registry, source_id: str = "src-1"
                  ) -> tuple[list[dict], list[dict]]:
    layouts: list[dict] = []
    uses: list[dict] = []
    taken_layout_ids: set[str] = set()
    names = Counter(rec.name.strip().lower() for rec in records)
    seen_names: Counter = Counter()
    for rec in records:
        rdeck = rec.deck or deck
        seen_names[rec.name.strip().lower()] += 1
        name = rec.name if names[rec.name.strip().lower()] == 1 or seen_names[rec.name.strip().lower()] == 1 \
            else f"{rec.name} ({seen_names[rec.name.strip().lower()]})"
        lid = unique(slugify(name, "layout"), taken_layout_ids)
        variants: list[dict] = []
        ordered = sorted(group_slides(rec.slides), key=lambda g: -len(g))   # stable: first seen first
        for slides in ordered:
            v, u = _variant_from([s.elements for s in slides], [s.hidden for s in slides],
                                 [s.background for s in slides], [s.index for s in slides],
                                 [s.source for s in slides])
            v["_slides"] = slides
            variants.append(v)
            uses.extend(u)
        if not variants:
            elements = rec.decorations + layout_elements(rec.phs, rdeck, reg)
            v, u = _variant_from([elements], [], [rec.background], [], [])
            v["evidence"] = 0
            variants.append(v)
            uses.extend(u)
        vids: set[str] = set()
        for n, v in enumerate(variants, start=1):
            v["id"] = unique(lid if n == 1 else f"{lid}-v{n}", vids)
            v["name"] = f"{name}" + ("" if n == 1 else f", variant {n}") + ("" if v["evidence"] else " (unused layout)")
        base, u = _variant_from([rec.decorations], [], [rec.background], [], [])
        base["id"] = f"{lid}-base"
        uses.extend(u)
        layouts.append({"id": lid, "name": name, "variants": variants, "_record": rec, "_base": base})
    return layouts, uses


# ---------------------------------------------------------------- type scale

def type_tokens(uses: list[dict]) -> dict[str, dict]:
    """Group text slots by role and style; name the steps; point every slot at its step."""
    by_group: dict[str, list[dict]] = defaultdict(list)
    for u in uses:
        by_group[u["group"]].append(u)
    tokens: dict[str, dict] = {}
    for group in sorted(by_group, key=lambda g: (g == "decoration", g)):
        items = by_group[group]
        sigs = Counter(json.dumps(u["sig"], sort_keys=True) for u in items)
        names: dict[str, str] = {}
        for n, (sig_json, _) in enumerate(sigs.most_common()):
            sig = json.loads(sig_json)
            base = group if n == 0 else f"{group}-{sig['pt']:g}".replace(".", "_")
            name = unique(base, set(tokens))
            names[sig_json] = name
            tokens[name] = dict(sig)
        per_element: dict[int, list[str]] = defaultdict(list)
        for u in items:
            name = names[json.dumps(u["sig"], sort_keys=True)]
            per_element[id(u["element"])].append(name)
            step = tokens[name]
            lo, hi = step.get("rangePt", [step["pt"], step["pt"]])
            step["rangePt"] = [min(lo, u["displayed"]), max(hi, u["displayed"])]
        for u in items:
            # A slot shared by several slides points at the step most of them use.
            name = Counter(per_element[id(u["element"])]).most_common(1)[0][0]
            target = u["element"].get("text") if u["element"]["kind"] == "slot" else u["element"].get("textStyle")
            if target is not None:
                target["type"] = f"token:type.{name}"
    for step in tokens.values():
        lo, hi = step["rangePt"]
        if lo < step["pt"]:
            step["minPt"] = lo
        if lo == hi == step["pt"]:
            del step["rangePt"]
    return tokens


def font_tokens(reg: Registry, deck: Deck) -> dict[str, dict]:
    out: dict[str, dict] = {}
    families = {"heading": deck.primary_theme.major, "body": deck.primary_theme.minor}
    families.update({name: fam for fam, name in reg.fonts.items()})
    for name, fam in families.items():
        generic = "serif" if any(h in fam.lower() for h in SERIF_HINTS) and "sans" not in fam.lower() else "sans-serif"
        out[name] = {"family": fam, "fallback": [generic], "webSafe": False}
    return out


def color_tokens(deck: Deck) -> dict[str, str]:
    return dict(deck.primary_theme.scheme)


# ---------------------------------------------------------------- purpose

NAME_RULES: list[tuple[str, str]] = [
    (r"\btitle slide\b|\bcover\b", "title"),
    (r"\bsection\b|\bdivider\b|\bchapter\b", "section"),
    (r"\bagenda\b|\bcontents\b|\btable of contents\b", "agenda"),
    (r"\bcomparison\b|\bversus\b|\bvs\b", "comparison"),
    (r"\bquote\b|\bquotation\b|\btestimonial\b", "quote"),
    (r"\bclosing\b|\bthank|\bend slide\b|\bq ?& ?a\b", "closing"),
    (r"\btimeline\b|\broadmap\b", "timeline"),
    (r"\bprocess\b|\bsteps\b", "process"),
    (r"\bteam\b|\bpeople\b", "team"),
    (r"\bkpi\b|\bmetrics?\b|\bnumbers?\b|\bstats?\b", "kpi"),
    (r"\bpicture\b|\bimage\b|\bphoto\b", "image_feature"),
    (r"\bchart\b|\bgraph\b", "chart"),
    (r"\btable\b", "table"),
    (r"\btwo content\b|\bthree content\b|\bcolumns?\b", "content"),
    (r"\btitle and content\b|\btitle only\b|\bcontent\b|\btext\b", "content"),
]


def rule_purpose(name: str, variant: dict) -> str | None:
    lname = name.lower()
    for pattern, purpose in NAME_RULES:
        if re.search(pattern, lname):
            return purpose
    slots = [e for e in variant["elements"] if e["kind"] == "slot" and not e.get("optional")]
    roles = Counter(e["role"] for e in slots)
    if roles.get("chart"):
        return "chart"
    if roles.get("table"):
        return "table"
    if roles.get("number", 0) >= 2:
        return "kpi"
    if roles.get("title") and roles.get("subtitle") and not roles.get("body"):
        return "title"
    if roles.get("image") and roles["image"] >= max(1, roles.get("body", 0)):
        return "image_feature"
    if roles.get("body", 0) == 2 and not roles.get("image"):
        return "comparison"
    if roles.get("title") and roles.get("body") == 1:
        return "content"
    return None


def bucket(n: int) -> str:
    for hi, label in ((0, "0"), (10, "1-10"), (30, "11-30"), (60, "31-60"), (120, "61-120"), (250, "121-250")):
        if n <= hi:
            return label
    return "251+"


def llm_payload(variant: dict, aspect: str) -> dict:
    """A content-free description of one variant, in the reference-payload shape."""
    slots = []
    for e in variant["elements"]:
        if e["kind"] != "slot":
            continue
        s: dict[str, Any] = {"role": e["role"], "box": e["box"]}
        c = e.get("constraints")
        if c:
            s["words"] = bucket(int(c["words"].get("p50", 0)))
            s["chars"] = bucket(int(c["chars"].get("p50", 0)))
        if "list" in e:
            s["listDepth"] = e["list"]["maxDepth"]
        slots.append(s)
    decorations = sum(1 for e in variant["elements"] if e["kind"] != "slot")
    return {"kind": "slide", "slideAspect": aspect,
            "slide": {"index": 0, "slots": slots, "decorations": decorations}}


Labeller = Callable[[dict], "tuple[str, dict] | None"]


def label_layouts(layouts: list[dict], deck: Deck, ask_llm: Labeller) -> list[str]:
    """Set purpose and labelledBy on every layout. Returns ids still waiting for an LLM answer."""
    waiting = []
    for layout in layouts:
        purpose = rule_purpose(layout["name"], layout["variants"][0])
        if purpose:
            layout["purpose"] = purpose
            layout["labelledBy"] = {"method": "rules"}
            continue
        answer = ask_llm(llm_payload(layout["variants"][0], deck.canvas.aspect))
        if answer is None:
            waiting.append(layout["id"])
            continue
        purpose, labelled_by = answer
        layout["purpose"] = purpose
        layout["labelledBy"] = labelled_by
    return waiting


# ---------------------------------------------------------------- variant names

ROLE_WORDS = {"body": ("text block", "text blocks"), "image": ("image", "images"), "number": ("figure", "figures"),
              "chart": ("chart", "charts"), "table": ("table", "tables"), "caption": ("caption", "captions"),
              "quote": ("quote", "quotes"), "subtitle": ("subtitle", "subtitles"), "embedded": ("diagram", "diagrams"),
              "media": ("video", "videos"), "other": ("text", "texts")}


def describe_variant(variant: dict) -> str:
    """A content-free description of a variant's structure, e.g. '2 text blocks, image'."""
    roles = Counter(e["role"] for e in variant["elements"]
                    if e["kind"] == "slot" and not e.get("optional") and e["role"] != "title")
    parts = []
    for role in ("subtitle", "number", "body", "caption", "quote", "image", "chart", "table", "embedded", "media", "other"):
        n = roles.get(role, 0)
        if n:
            one, many = ROLE_WORDS[role]
            parts.append(one if n == 1 else f"{n} {many}")
    if not parts:
        return "title only" if any(e["kind"] == "slot" and e["role"] == "title" for e in variant["elements"]) else "no text"
    styles = {(e.get("image") or {}).get("style") for e in variant["elements"]
              if e["kind"] == "slot" and e["role"] == "image" and not e.get("optional")}
    if len(styles) == 1 and None not in styles:
        style = next(iter(styles)).rsplit(".", 1)[-1].replace("-", " ")
        parts = [f"{p} ({style})" if p.endswith(("image", "images")) else p for p in parts]
    return ", ".join(parts)


Namer = Callable[[dict], "tuple[str, str] | None"]   # None: pending; ("", ""): use the rules


def name_variants(layouts: list[dict], deck: Deck, ask_llm: Namer | None = None) -> list[str]:
    """Name the variants of layouts that have more than one. Returns variant ids waiting for an LLM answer."""
    waiting: list[str] = []
    for layout in layouts:
        variants = layout["variants"]
        if len(variants) < 2:
            continue
        taken: set[str] = set()
        names: set[str] = set()
        for n, v in enumerate(variants, start=1):
            answer = ask_llm(llm_payload(v, deck.canvas.aspect)) if ask_llm else ("", "")
            if answer is None:                       # asked; the answer comes later (host provider)
                waiting.append(v["id"])
            answer = answer if answer and answer[0] and answer[1] else None   # ("", "") = use the rules
            if answer:
                vname, vid = answer
                vid = slugify(vid, "variant")[:40]
                if not vid.startswith(layout["id"]):
                    vid = f"{layout['id']}-{vid}"
            else:
                desc = describe_variant(v)
                vname = f"{layout['name']}: {desc}"
                vid = layout["id"] if n == 1 else f"{layout['id']}-{slugify(desc, 'variant')}"
            if vname in names:
                vname = f"{vname} ({n})"
            names.add(vname)
            v["id"] = unique(vid if n > 1 or answer else layout["id"], taken)
            v["name"] = vname
    return waiting


# ---------------------------------------------------------------- the whole IR

class DeckMismatch(ValueError):
    pass


def build_ir(deck: Deck, template_id: str, name: str, source_id: str, ask_llm: Labeller,
             extras: dict | None = None, namer: Namer | None = None) -> tuple[dict, dict, list[str]]:
    """One deck. See build_ir_many."""
    return build_ir_many([(deck, source_id)], template_id, name, ask_llm, extras, namer)


def build_ir_many(decks: list[tuple[Deck, str]], template_id: str, name: str, ask_llm: Labeller,
                  extras: dict | None = None, namer: Namer | None = None) -> tuple[dict, dict, list[str]]:
    """Returns (ir, assets {id: (blob, uri)}, layout/variant ids waiting for the LLM).

    The first deck sets the canvas, colours and theme fonts; the others must have the same aspect ratio.

    With `extras` (a dict), also fills in what checks need and the IR does not keep:
    extras["bases"][layout id] = the layout's own background and decorations as a variant;
    extras["slides"] = [(slide index, layout id, variant id, hidden, {slot id: ShapeInfo})] (first deck);
    extras["examples"] = [(source id, slide index, variant id, hidden, {slot id: ShapeInfo})] (every deck);
    extras["warnings"] = differences between decks worth telling the user about.
    """
    first = decks[0][0]
    warnings: list[str] = []
    for d, sid in decks[1:]:
        if d.canvas.aspect != first.canvas.aspect:
            raise DeckMismatch(f"{d.path.name} is {d.canvas.aspect} but {first.path.name} is {first.canvas.aspect}; "
                               "decks of one template need the same slide size. Make separate templates.")
        if d.primary_theme.scheme != first.primary_theme.scheme:
            warnings.append(f"{d.path.name} uses different theme colours from {first.path.name}; "
                            f"the template keeps {first.path.name}'s.")
        if (d.primary_theme.major, d.primary_theme.minor) != (first.primary_theme.major, first.primary_theme.minor):
            warnings.append(f"{d.path.name} uses different theme fonts from {first.path.name}; "
                            f"the template keeps {first.path.name}'s.")
    reg = Registry()
    per_deck = [read_deck(d, reg, sid) for d, sid in decks]
    records = merge_records(per_deck)
    layouts, uses = build_layouts(records, first, reg)
    waiting = label_layouts(layouts, first, ask_llm)
    waiting += name_variants(layouts, first, namer)
    types = type_tokens(uses)
    first_source = decks[0][1]
    for layout in layouts:
        layout.pop("_record", None)
        base = layout.pop("_base")
        for v in layout["variants"]:
            slides = v.pop("_slides", [])
            if extras is None:
                continue
            for srec in slides:
                shapes = {v["elements"][i]["id"]: e.info for i, e in enumerate(srec.elements)
                          if v["elements"][i]["kind"] == "slot" and e.info is not None}
                extras.setdefault("examples", []).append((srec.source, srec.index, v["id"], srec.hidden, shapes))
                if srec.source != first_source:
                    continue
                extras.setdefault("slides", []).append((srec.index, layout["id"], v["id"], srec.hidden, shapes))
        if extras is not None:
            extras.setdefault("bases", {})[layout["id"]] = base
    if extras is not None:
        extras["warnings"] = warnings
    ordered = [{"id": l["id"], "name": l["name"], "purpose": l.get("purpose", "other"),
                "labelledBy": l.get("labelledBy", {"method": "rules"}), "variants": l["variants"]} for l in layouts]
    ir = {
        "id": template_id,
        "name": name,
        "version": 1,
        "canvas": {"aspect": first.canvas.aspect, "baseWidthPx": first.canvas.base_w,
                   "baseHeightPx": first.canvas.base_h, "widthPt": r(first.canvas.w / 12700, 2)},
        "tokens": {
            "color": color_tokens(first),
            "font": font_tokens(reg, first),
            "type": types,
            "imageStyle": reg.image_style_values,
        },
        "assets": [{k: v for k, v in a.items() if k != "blob"} for a in reg.assets.values()],
        "layouts": ordered,
    }
    blobs = {a["id"]: (a["blob"], a["uri"]) for a in reg.assets.values()}
    return ir, blobs, waiting


def match_variant(ir: dict, layout_id: str, variant: dict) -> dict | None:
    """The template variant with the same structure as `variant` (from a deck's own IR), preferring its layout."""
    def sig(v: dict) -> tuple:
        return tuple((e["kind"], e.get("role"), tuple(e["box"])) for e in v["elements"])
    want = sig(variant)
    layouts = sorted(ir["layouts"], key=lambda l: l["id"] != layout_id)
    for layout in layouts:
        for v in layout["variants"]:
            if keys_match(sig(v), want):
                return v
    return None


def slide_shapes(deck: Deck, index: int) -> list[ShapeInfo]:
    """The resolved shapes of one slide (0-based), as the extractor sees them."""
    slide = deck.prs.slides[index]
    layout = slide.slide_layout
    master = layout.slide_master
    theme = deck.theme_for(master, layout._element, slide._element)
    ctx = Context(deck.canvas, theme, deck.pres_default, master, placeholders(layout), placeholders(master),
                  deck.theme_el(master).find(qn("a:objectDefaults")), slide.part)
    return walk(slide, ctx)


def slide_count_hidden(deck: Deck) -> list[int]:
    return [n + 1 for n, s in enumerate(deck.prs.slides) if s._element.get("show") in ("0", "false")]
