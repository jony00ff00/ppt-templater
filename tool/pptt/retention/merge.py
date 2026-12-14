"""Reference features → template variants.

Only structure is taken: slot roles and boxes, list depth, chart types, image styles (with their
colours mapped to the template's tokens). Every slot is styled with the template's *existing*
tokens for its role; colours, fonts and sizes seen in the reference deck go to suggestions instead.
A template made only from reference decks starts from neutral tokens.
"""

from __future__ import annotations

import copy
import json
from collections import Counter
from typing import Any

from pptt.extract.build import BOX_ROUND, TYPE_GROUP, _assign_ids, keys_match, slugify, unique

NEUTRAL_COLORS = {
    "dk1": "#000000", "lt1": "#FFFFFF", "dk2": "#404040", "lt2": "#F2F2F2",
    "accent1": "#595959", "accent2": "#7F7F7F", "accent3": "#A6A6A6", "accent4": "#BFBFBF",
    "accent5": "#D9D9D9", "accent6": "#262626", "hlink": "#0563C1", "folHlink": "#954F72",
}
NEUTRAL_FONT = {"family": "Arial", "fallback": ["sans-serif"], "webSafe": True}
DEFAULT_PT = {"title": 40.0, "subtitle": 24.0, "body": 20.0, "caption": 14.0, "quote": 24.0, "number": 40.0,
              "footer": 12.0, "other": 18.0}
INSETS = [14.4, 7.2, 14.4, 7.2]


def neutral_ir(slug: str, name: str, aspect: str, base_w: int) -> dict:
    a, b = (float(x) for x in aspect.split(":"))
    return {
        "id": slug, "name": name, "version": 1,
        "canvas": {"aspect": aspect, "baseWidthPx": base_w, "baseHeightPx": round(base_w * b / a),
                   "widthPt": 960.0 if abs(a / b - 16 / 9) < 0.01 else 720.0 if abs(a / b - 4 / 3) < 0.01 else 960.0},
        "tokens": {"color": dict(NEUTRAL_COLORS), "font": {"heading": dict(NEUTRAL_FONT), "body": dict(NEUTRAL_FONT)},
                   "type": {}, "imageStyle": {}},
        "assets": [], "layouts": [],
    }


def _rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def nearest_color_token(ir: dict, hex_: str) -> str:
    colors = ir["tokens"]["color"]
    r, g, b = _rgb(hex_)
    best = min(colors, key=lambda k: sum((x - y) ** 2 for x, y in zip(_rgb(colors[k]), (r, g, b))))
    return f"token:color.{best}"


def _neutralise(obj: Any, ir: dict) -> Any:
    """Every colour value in an image style → the nearest template colour token."""
    if isinstance(obj, dict):
        return {k: _neutralise(v, ir) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_neutralise(v, ir) for v in obj]
    if isinstance(obj, str) and len(obj) == 7 and obj.startswith("#"):
        return nearest_color_token(ir, obj)
    return obj


def _role_styles(ir: dict) -> dict[str, dict]:
    """The text style the template most often uses for each slot role."""
    by_role: dict[str, Counter] = {}
    for layout in ir["layouts"]:
        for v in layout["variants"]:
            for e in v["elements"]:
                if e["kind"] == "slot" and "text" in e:
                    by_role.setdefault(e["role"], Counter())[json.dumps(e["text"], sort_keys=True)] += 1
    return {role: json.loads(c.most_common(1)[0][0]) for role, c in by_role.items()}


def _style_for(ir: dict, role: str, styles: dict[str, dict]) -> dict:
    if role in styles:
        return copy.deepcopy(styles[role])
    group = TYPE_GROUP.get(role, role)
    types = ir["tokens"]["type"]
    if group not in types:
        types[group] = {"pt": DEFAULT_PT.get(group, 18.0)}
    colors = ir["tokens"]["color"]
    color = "token:color.dk1" if "dk1" in colors else f"token:color.{next(iter(colors))}"
    style = {"font": "token:font.heading" if role in ("title", "subtitle") else "token:font.body",
             "color": color, "align": "left", "anchor": "middle" if role == "title" else "top",
             "autofit": "shrink", "insets": list(INSETS), "type": f"token:type.{group}"}
    styles[role] = style
    return copy.deepcopy(style)


def _image_style(ir: dict, name: str, features: dict) -> str | None:
    raw = (features.get("imageStyles") or {}).get(name)
    if not raw:
        return None
    style = _neutralise(raw, ir)
    existing = ir["tokens"].setdefault("imageStyle", {})
    for k, v in existing.items():
        if v == style:
            return f"token:imageStyle.{k}"
    key = unique(slugify(name, "style"), set(existing))
    existing[key] = style
    return f"token:imageStyle.{key}"


def _slot_sig(elements: list[dict]) -> tuple:
    return tuple((e["role"], tuple(round(v, BOX_ROUND) for v in e["box"]))
                 for e in elements if e["kind"] == "slot" and not e.get("optional"))


def _slot_map(variant: dict, slide: dict) -> dict[str, dict]:
    """The reference slide's slot features keyed by the variant's slot ids (matched by role and box)."""
    out: dict[str, dict] = {}
    for s in slide["slots"]:
        for e in variant["elements"]:
            if e["kind"] == "slot" and e["id"] not in out and e["role"] == s["role"] \
                    and keys_match(tuple(round(v, BOX_ROUND) for v in e["box"]), tuple(round(v, BOX_ROUND) for v in s["box"])):
                out[e["id"]] = s
                break
    return out


def add_reference(ir: dict, features: dict, label: str, examples: list | None = None) -> tuple[list[dict], int, int]:
    """Merge one reference deck's features into `ir`. Returns (new layouts, matched slides, new variants).

    With `examples` (a list), appends (variant, {slot id: slot features}, hidden) for each slide, so
    content-fit profiles can be made once the variants have their final ids."""
    sid = features["sourceId"]
    styles = _role_styles(ir)
    groups: list[tuple[str, tuple, list[dict]]] = []      # (layoutRef, slot signature, slides)
    for slide in features["slides"]:
        # Within the deck, an image slot's style is part of its identity (as for retained decks).
        gsig_new = tuple((s["role"], tuple(round(v, BOX_ROUND) for v in s["box"]), s.get("imageStyle"))
                         for s in slide["slots"] if s["role"] not in ("date", "footer", "slide_number"))
        for ref, gsig, members in groups:
            if ref == slide.get("layoutRef") and keys_match(gsig, gsig_new):
                members.append(slide)
                break
        else:
            groups.append((slide.get("layoutRef", "layout-0"), gsig_new, [slide]))

    matched, created = 0, 0
    new_layouts: dict[str, dict] = {}
    made: set[int] = set()        # variants created from this deck: its own groups stay separate
    for ref, gsig, slides in groups:
        sig = tuple(x[:2] for x in gsig)      # against the template: roles and boxes
        hit = None
        for layout in ir["layouts"]:
            for v in layout["variants"]:
                if id(v) not in made and keys_match(_slot_sig(v["elements"]), sig):
                    hit = v
                    break
            if hit:
                break
        if hit is not None:
            hit["evidence"] = hit.get("evidence", 0) + len(slides)
            hit["sources"] = list(dict.fromkeys([*hit.get("sources", []), sid]))
            matched += len(slides)
            if examples is not None:
                examples += [(hit, _slot_map(hit, sl), bool(sl.get("hidden"))) for sl in slides]
            continue
        first = slides[0]
        elements = []
        for s in first["slots"]:
            el: dict[str, Any] = {"kind": "slot", "id": "", "role": s["role"], "box": s["box"]}
            if s["role"] in ("date", "footer", "slide_number"):
                el["optional"] = True
            if s["role"] == "image":
                img: dict[str, Any] = {"fit": "cover"}
                st = _image_style(ir, s["imageStyle"], features) if s.get("imageStyle") else None
                if st:
                    img["style"] = st
                el["image"] = img
            elif s["role"] == "chart":
                el["chart"] = {"types": [s["chartType"]] if s.get("chartType") else []}
            elif s["role"] not in ("table", "embedded", "media"):
                el["text"] = _style_for(ir, s["role"], styles)
                depth = max((x.get("listDepth", 1) for sl in slides for x in sl["slots"]
                             if x["role"] == s["role"] and x["box"] == s["box"]), default=1)
                if s["role"] == "body" and depth > 1:
                    el["list"] = {"maxDepth": int(depth)}
            elements.append(el)
        _assign_ids(elements)
        variant = {"id": "", "name": "", "elements": elements, "evidence": len(slides), "sources": [sid]}
        if all(s.get("hidden") for s in slides):
            variant["hidden"] = True
        layout = new_layouts.get(ref)
        if layout is None:
            n = ref.rsplit("-", 1)[-1]
            lname = f"{label.capitalize()}, layout {n}"
            lid = unique(slugify(lname, "layout"), {l["id"] for l in ir["layouts"]})
            layout = {"id": lid, "name": lname, "variants": []}
            new_layouts[ref] = layout
            ir["layouts"].append(layout)
        vid = layout["id"] if not layout["variants"] else f"{layout['id']}-v{len(layout['variants']) + 1}"
        variant["id"] = vid
        variant["name"] = layout["name"] if not layout["variants"] else f"{layout['name']}, variant {len(layout['variants']) + 1}"
        layout["variants"].append(variant)
        made.add(id(variant))
        created += 1
        if examples is not None:
            examples += [(variant, _slot_map(variant, sl), bool(sl.get("hidden"))) for sl in slides]
    return list(new_layouts.values()), matched, created
