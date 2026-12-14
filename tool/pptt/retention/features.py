"""The allow-list serializer: a reference-only deck → its content-free features.

This is the only route by which a reference-only deck contributes to a template. The deck is read
in memory; what comes out is built field by field from measurements (roles, boxes, counts, length
buckets, sizes, colours, font family names) and validated against
schema/reference-features.schema.json (`additionalProperties: false` throughout). Text, notes,
names, alt text, images, chart data and file properties have no field to go into.

Colours, font families and font sizes are *observations*: they never become template tokens
directly, only suggestions (pptt.retention.suggestions).
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from pptt import schemas
from pptt.extract.build import TYPE_GROUP, Registry, bucket, read_deck
from pptt.extract.deck import Deck

HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
FAMILY = re.compile(r"^[A-Za-z0-9 _.+-]{1,64}$")
PH_TYPES = {"title", "ctrTitle", "subTitle", "body", "obj", "pic", "chart", "tbl", "dgm", "media", "clipArt",
            "dt", "ftr", "sldNum"}


class FeaturesRejected(ValueError):
    """The serializer produced something outside the allow-list (a pptt bug); nothing is kept."""


def _hex(value: Any, deck: Deck) -> str | None:
    if isinstance(value, str) and value.startswith("token:color."):
        value = deck.primary_theme.scheme.get(value.split(".", 1)[1])
    if isinstance(value, str) and HEX.match(value):
        return value.upper()
    return None


def _colors_in(obj: Any) -> list[Any]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [c for v in obj.values() for c in _colors_in(v)]
    if isinstance(obj, list):
        return [c for v in obj for c in _colors_in(v)]
    return []


class _Observed:
    def __init__(self) -> None:
        self.colors: dict[str, dict] = {}
        self.fonts: dict[str, dict] = {}
        self.sizes: dict[tuple, int] = defaultdict(int)

    def color(self, value: Any, role: str, deck: Deck) -> None:
        h = _hex(value, deck)
        if h:
            c = self.colors.setdefault(h, {"value": h, "roles": set(), "count": 0})
            c["roles"].add(role)
            c["count"] += 1

    def font(self, family: str | None, role: str) -> None:
        if family and FAMILY.match(family):
            f = self.fonts.setdefault(family, {"family": family, "roles": set(), "count": 0})
            f["roles"].add(role)
            f["count"] += 1

    def size(self, step: str, pt: float) -> None:
        self.sizes[(step, round(float(pt), 1))] += 1

    def doc(self) -> dict:
        out: dict[str, list] = {}
        if self.colors:
            out["colors"] = [{**c, "roles": sorted(c["roles"])} for c in sorted(self.colors.values(), key=lambda c: -c["count"])]
        if self.fonts:
            out["fonts"] = [{**f, "roles": sorted(f["roles"])} for f in sorted(self.fonts.values(), key=lambda f: -f["count"])]
        if self.sizes:
            out["sizes"] = [{"step": s, "pt": pt, "count": n} for (s, pt), n in sorted(self.sizes.items())]
        return out


def _family(ref: str | None, deck: Deck, reg: Registry) -> str | None:
    if not ref or not ref.startswith("token:font."):
        return None
    name = ref.split(".", 1)[1]
    if name == "heading":
        return deck.primary_theme.major
    if name == "body":
        return deck.primary_theme.minor
    return next((fam for fam, n in reg.fonts.items() if n == name), None)


def reference_features(deck: Deck, source_id: str, schema_dir) -> dict:
    """Content-free features of one reference-only deck, validated against the allow-list."""
    reg = Registry()          # in memory only: its image blobs are dropped with it
    records = read_deck(deck, reg, source_id)
    seen = _Observed()
    styles: dict[str, dict] = {}
    for slot_name, hex_ in deck.primary_theme.scheme.items():
        seen.color(hex_, f"theme.{slot_name.lower()}", deck)
    fonts = {deck.primary_theme.major: "theme.heading", deck.primary_theme.minor: "theme.body"}
    for fam, role in fonts.items():
        seen.font(fam, role)

    slides = []
    for k, rec in enumerate(records, start=1):
        for srec in rec.slides:
            slots, decorations = [], 0
            for c in _colors_in(srec.background):
                seen.color(c, "background", deck)
            for e in srec.elements:
                el = e.ir
                if el["kind"] != "slot":
                    decorations += 1
                    for c in _colors_in({k2: v for k2, v in el.items() if k2 in ("fill", "line")}):
                        seen.color(c, "decoration", deck)
                    continue
                role = el["role"]
                s: dict[str, Any] = {"role": role if role != "other" else "other",
                                     "box": [round(float(v), 4) for v in el["box"]]}
                ph = e.info.ph.type if e.info is not None and e.info.ph is not None else "none"
                s["placeholder"] = ph if ph in PH_TYPES else "none"
                st = e.stats
                if "chars" in st:
                    s["chars"] = bucket(int(st["chars"]))
                    s["words"] = bucket(int(st["words"]))
                    s["paragraphs"] = int(st.get("items", 0))
                    s["listDepth"] = int(min(9, max(0, st.get("depth", 1))))
                if e.type_use:
                    sig = e.type_use["sig"]
                    s["fontSizePt"] = float(sig["pt"])
                    s["bold"] = sig.get("weight") == 700
                    seen.size(TYPE_GROUP.get(role, role), sig["pt"])
                text = el.get("text") or {}
                if text:
                    seen.font(_family(text.get("font"), deck, reg), f"{role}-text")
                    seen.color(text.get("color"), f"{role}-text", deck)
                if role == "image":
                    if st.get("aspect"):
                        s["imageAspect"] = round(float(st["aspect"]), 3)
                    ref = (el.get("image") or {}).get("style")
                    if ref:
                        name = ref.split(".", 1)[1]
                        s["imageStyle"] = name
                        styles[name] = reg.image_style_values[name]
                        for c in _colors_in(styles[name]):
                            seen.color(c, "image-style", deck)
                if role == "chart":
                    types = (el.get("chart") or {}).get("types") or []
                    if types and re.match(r"^[a-zA-Z0-9]{1,40}$", str(types[0])):
                        s["chartType"] = str(types[0])
                    if st.get("series"):
                        s["series"] = int(st["series"])
                if role == "table" and st.get("table"):
                    s["tableShape"] = [int(st["table"][0]), int(st["table"][1])]
                slots.append(s)
            slides.append({"index": srec.index, "layoutRef": f"layout-{k}", "hidden": bool(srec.hidden),
                           "slots": slots, "decorations": decorations})
    doc: dict[str, Any] = {"sourceId": source_id, "slideSize": {"aspect": deck.canvas.aspect},
                           "slides": sorted(slides, key=lambda s: s["index"]), "observed": seen.doc()}
    if styles:
        doc["imageStyles"] = styles
    errs = schemas.errors(schema_dir, "reference-features", doc)
    if errs:
        raise FeaturesRejected("reference features are outside the allow-list: " + "; ".join(errs[:3]))
    return doc
