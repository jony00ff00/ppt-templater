"""How a variant's slots take structured content.

A plan groups the slots of a variant by what content they take:

    title, subtitle, quote, caption     one slot each (or None)
    blocks                               text blocks in reading order: an optional heading slot over a body slot
    numbers, images, charts, tables      slots in reading order

A body slot is a block's heading when it is short (at most half the height of a body slot right
below it), overlaps it horizontally and sits just above it, as in PowerPoint's Comparison layout.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Block:
    body: str
    heading: str | None = None


@dataclass
class Plan:
    title: str | None = None
    subtitle: str | None = None
    quote: str | None = None
    caption: str | None = None
    blocks: list[Block] = field(default_factory=list)
    numbers: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    charts: list[str] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    extra_text: list[str] = field(default_factory=list)    # second title/subtitle/quote/caption slots

    def signature(self) -> dict:
        return {"blocks": len(self.blocks), "headings": sum(1 for b in self.blocks if b.heading),
                "numbers": len(self.numbers), "images": len(self.images), "charts": len(self.charts),
                "tables": len(self.tables), "title": self.title is not None, "subtitle": self.subtitle is not None,
                "quote": self.quote is not None, "caption": self.caption is not None}


def _reading(e: dict) -> tuple:
    x, y, w, h = e["box"]
    return (round(y / 0.05), x)


def _overlap(a: list[float], b: list[float]) -> float:
    lo, hi = max(a[0], b[0]), min(a[0] + a[2], b[0] + b[2])
    return max(0.0, hi - lo) / max(1e-6, min(a[2], b[2]))


def plan(variant: dict) -> Plan:
    slots = [e for e in variant["elements"] if e["kind"] == "slot" and not e.get("optional")]
    p = Plan()
    single = {"title": "title", "subtitle": "subtitle", "quote": "quote", "caption": "caption"}
    bodies: list[dict] = []
    for e in sorted(slots, key=_reading):
        role = e["role"]
        if role in single:
            if getattr(p, single[role]) is None:
                setattr(p, single[role], e["id"])
            else:
                p.extra_text.append(e["id"])
        elif role == "body":
            bodies.append(e)
        elif role == "number":
            p.numbers.append(e["id"])
        elif role == "image":
            p.images.append(e["id"])
        elif role == "chart":
            p.charts.append(e["id"])
        elif role == "table":
            p.tables.append(e["id"])
    headings: dict[str, str] = {}
    used: set[str] = set()
    for a in bodies:
        for b in bodies:
            if a is b or b["id"] in used or a["id"] in headings.values() or a["id"] in used:
                continue
            ax, ay, aw, ah = a["box"]
            bx, by, bw, bh = b["box"]
            gap = by - (ay + ah)
            if ah <= 0.5 * bh and -0.01 <= gap <= 0.05 and _overlap(a["box"], b["box"]) >= 0.7:
                headings[b["id"]] = a["id"]
                used.add(a["id"])
                break
    for e in bodies:
        if e["id"] in used:
            continue
        p.blocks.append(Block(e["id"], headings.get(e["id"])))
    return p


def by_id(variant: dict) -> dict[str, dict]:
    return {e["id"]: e for e in variant["elements"] if e["kind"] == "slot"}
