"""Structured slide content, its content-free profile, and how it is placed in a variant's slots.

Structured content (what `/template-fill` produces from the user's material), one slide:

    {"title": "…", "subtitle": "…",
     "points": ["first", ["nested"], "second"]          one text block as a list (or "text": "…")
     "blocks": [{"heading": "…", "points": […]}, …]     several parallel text blocks (columns)
     "numbers": [{"value": "42%", "label": "…"}],
     "images": [{"src": "path or URL", "aspect": 1.5}],
     "chart": {"type": "bar", "labels": […], "series": [{"name": "…", "values": […]}]},
     "table": [["header", …], ["cell", …]],
     "quote": "…", "caption": "…",
     "purpose": "comparison",   optional hint
     "variant": "…"}            optional: force a variant

A profile keeps only counts (PLAN section 8: no text):

    {"title": words, "subtitle": words, "quote": words, "caption": words,
     "blocks": [{"heading": words, "items": [[words, level], …]}],
     "numbers": [{"value": characters, "label": words}],
     "images": [aspect or 0], "charts": [series], "tables": [[rows, columns]]}
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from typing import Any

from pptt.fit.plan import Plan

FILLER = ("Clear goals, simple steps and measurable results make the plan easy to follow and to "
          "review together with the whole team every quarter").split()


def words(text: str | None) -> int:
    return len((text or "").split())


# ---------------------------------------------------------------- normalising

def _items(points: Any, level: int = 1) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    if points is None:
        return out
    if isinstance(points, str):
        return [(line, level) for line in points.split("\n") if line.strip()]
    for p in points:
        if isinstance(p, list):
            out += _items(p, level + 1)
        elif isinstance(p, dict):
            text = str(p.get("text", ""))
            lv = int(p.get("level", level))
            if text.strip():
                out.append((text, lv))
            if p.get("points"):
                out += _items(p["points"], lv + 1)
        elif str(p).strip():
            out.append((str(p), level))
    return out


def normalise(slide: dict) -> dict:
    """The content in one canonical shape (see the module docstring)."""
    out: dict[str, Any] = {}
    for k in ("title", "subtitle", "caption", "purpose", "variant"):
        if slide.get(k):
            out[k] = str(slide[k])
    q = slide.get("quote")
    if isinstance(q, dict):
        q = q.get("text", "") + (f" — {q['by']}" if q.get("by") else "")
    if q:
        out["quote"] = str(q)
    blocks = []
    for b in slide.get("blocks") or slide.get("columns") or []:
        if isinstance(b, str):
            b = {"text": b}
        items = _items(b.get("points")) + _items(b.get("text"))
        heading = str(b["heading"]) if b.get("heading") else None
        if items or heading:
            blocks.append({"heading": heading, "items": items})
    lone = _items(slide.get("points")) + _items(slide.get("text"))
    if lone:
        blocks.insert(0, {"heading": None, "items": lone})
    out["blocks"] = blocks
    out["numbers"] = [{"value": str(n.get("value", "")), "label": str(n.get("label", ""))} if isinstance(n, dict)
                      else {"value": str(n), "label": ""} for n in slide.get("numbers") or []]
    imgs = []
    for im in slide.get("images") or ([slide["image"]] if slide.get("image") else []):
        if isinstance(im, str):
            im = {"src": im}
        imgs.append({"src": im.get("src"), "aspect": float(im["aspect"]) if im.get("aspect") else None,
                     "alt": im.get("alt", "")})
    out["images"] = imgs
    charts = slide.get("charts") or ([slide["chart"]] if slide.get("chart") else [])
    out["charts"] = [c if isinstance(c, dict) else {} for c in charts]
    tables = slide.get("tables") or ([slide["table"]] if slide.get("table") else [])
    out["tables"] = [t.get("rows", []) if isinstance(t, dict) else t for t in tables]
    return out


# ---------------------------------------------------------------- profiles

def profile_of(content: dict) -> dict:
    c = content
    p: dict[str, Any] = {}
    for k in ("title", "subtitle", "quote", "caption"):
        if c.get(k):
            p[k] = words(c[k])
    blocks = []
    for b in c.get("blocks", []):
        e: dict[str, Any] = {"items": [[words(t), min(9, max(1, lv))] for t, lv in b["items"]]}
        if b.get("heading"):
            e["heading"] = words(b["heading"])
        blocks.append(e)
    if blocks:
        p["blocks"] = blocks
    if c.get("numbers"):
        p["numbers"] = [{"value": len(n["value"]), "label": words(n["label"])} for n in c["numbers"]]
    if c.get("images"):
        p["images"] = [round(im["aspect"], 3) if im.get("aspect") else 0 for im in c["images"]]
    if c.get("charts"):
        p["charts"] = [len(ch.get("series") or []) for ch in c["charts"]]
    if c.get("tables"):
        p["tables"] = [[len(t), max((len(r) for r in t), default=0)] for t in c["tables"]]
    return p


def profile_from_shapes(plan: Plan, shapes: dict[str, Any]) -> dict:
    """The profile of a source slide, from its resolved shapes keyed by the variant's slot ids."""
    def paras(sid: str | None) -> list:
        info = shapes.get(sid) if sid else None
        return [q for q in (info.paragraphs if info is not None else []) if q.text.strip()]

    def count(sid: str | None) -> int:
        return sum(words(q.text) for q in paras(sid))

    p: dict[str, Any] = {}
    for k in ("title", "subtitle", "quote", "caption"):
        n = count(getattr(plan, k))
        if n:
            p[k] = n
    blocks = []
    for b in plan.blocks:
        items = [[words(q.text), min(9, max(1, int(q.level)))] for q in paras(b.body)]
        h = count(b.heading)
        if items or h:
            e: dict[str, Any] = {"items": items}
            if h:
                e["heading"] = h
            blocks.append(e)
    if blocks:
        p["blocks"] = blocks
    nums = []
    for sid in plan.numbers:
        ps = paras(sid)
        if ps:
            nums.append({"value": len(ps[0].text.strip()), "label": sum(words(q.text) for q in ps[1:])})
    if nums:
        p["numbers"] = nums
    imgs = []
    for sid in plan.images:
        info = shapes.get(sid)
        if info is not None and info.image is not None:
            imgs.append(round(float(info.image.get("aspect") or 0), 3))
    if imgs:
        p["images"] = imgs
    charts = [int((shapes[s].chart or {}).get("series", 0)) for s in plan.charts if s in shapes and shapes[s].chart]
    if charts:
        p["charts"] = charts
    tables = [list(shapes[s].table) for s in plan.tables if s in shapes and shapes[s].table]
    if tables:
        p["tables"] = tables
    return p


BUCKET_MID = {"0": 0, "1-10": 5, "11-30": 20, "31-60": 45, "61-120": 90, "121-250": 180, "251+": 300}


def profile_from_reference(plan: Plan, slots: dict[str, dict]) -> dict:
    """An approximate profile from a reference deck's allow-listed slot features (buckets only)."""
    def total(sid: str | None) -> int:
        s = slots.get(sid) if sid else None
        return BUCKET_MID.get((s or {}).get("words", "0"), 0)

    p: dict[str, Any] = {}
    for k in ("title", "subtitle", "quote", "caption"):
        n = total(getattr(plan, k))
        if n:
            p[k] = n
    blocks = []
    for b in plan.blocks:
        s = slots.get(b.body) or {}
        n_items = int(s.get("paragraphs", 0))
        w = total(b.body)
        items = [[max(1, round(w / n_items)), 1] for _ in range(n_items)] if n_items and w else []
        h = total(b.heading)
        if items or h:
            e: dict[str, Any] = {"items": items}
            if h:
                e["heading"] = h
            blocks.append(e)
    if blocks:
        p["blocks"] = blocks
    nums = [{"value": 3, "label": max(0, total(s) - 1)} for s in plan.numbers if total(s)]
    if nums:
        p["numbers"] = nums
    imgs = [float(slots[s].get("imageAspect", 0)) for s in plan.images if s in slots]
    if imgs:
        p["images"] = imgs
    charts = [int(slots[s].get("series", 0)) for s in plan.charts if s in slots]
    if charts:
        p["charts"] = charts
    tables = [slots[s]["tableShape"] for s in plan.tables if s in slots and slots[s].get("tableShape")]
    if tables:
        p["tables"] = tables
    return p


def _filler(n: int, offset: int = 0) -> str:
    n = max(1, int(n))
    s = " ".join(FILLER[(offset + i) % len(FILLER)] for i in range(n))
    return s[0].upper() + s[1:]


def content_from_profile(p: dict) -> dict:
    """Content with exactly the profile's shape, filled with neutral words (for evaluation)."""
    c: dict[str, Any] = {}
    for k in ("title", "subtitle", "quote", "caption"):
        if p.get(k):
            c[k] = _filler(p[k])
    c["blocks"] = []
    for j, b in enumerate(p.get("blocks", [])):
        c["blocks"].append({"heading": _filler(b["heading"], j) if b.get("heading") else None,
                            "items": [(_filler(w, i + j), lv) for i, (w, lv) in enumerate(b.get("items", []))]})
    c["numbers"] = [{"value": ("4" * max(1, n["value"] - 1) + "%")[: max(1, n["value"])],
                     "label": _filler(n["label"]) if n.get("label") else ""} for n in p.get("numbers", [])]
    c["images"] = [{"src": None, "aspect": a or None} for a in p.get("images", [])]
    c["charts"] = [{"type": "bar", "labels": ["A", "B", "C", "D"],
                    "series": [{"name": f"S{i + 1}", "values": [3, 5, 4, 6]} for i in range(max(1, s))]}
                   for s in p.get("charts", [])]
    c["tables"] = [[["Cell"] * cols for _ in range(rows)] for rows, cols in p.get("tables", [])]
    return c


# ---------------------------------------------------------------- placing content in slots

@dataclass
class Placement:
    slots: dict[str, dict] = field(default_factory=dict)      # slot id -> render content
    dropped: int = 0              # pieces of content with nowhere to go
    empty: dict[str, int] = field(default_factory=dict)        # kind -> slots left empty
    moved: dict[str, int] = field(default_factory=dict)        # kind -> content placed in another kind of slot
    aspect: float = 0.0           # how much images would be cropped (sum of |log aspect ratio|)

    def bump(self, d: dict, k: str, n: int = 1) -> None:
        if n:
            d[k] = d.get(k, 0) + n


def _nested(items: list[tuple[str, int]]) -> list:
    """[(text, level)] → the nested list form the renderers take."""
    root: list = []
    stack = [(1, root)]
    for text, lv in items:
        lv = max(1, lv)
        while stack and lv < stack[-1][0]:
            stack.pop()
        while lv > stack[-1][0]:
            sub: list = []
            stack[-1][1].append(sub)
            stack.append((stack[-1][0] + 1, sub))
        stack[-1][1].append(text)
    return root


def chart_svg(chart: dict) -> str:
    labels = chart.get("labels") or []
    series = chart.get("series") or []
    vals = [v for s in series for v in (s.get("values") or []) if isinstance(v, (int, float))]
    top = max(vals + [1])
    n = max(len(labels), max((len(s.get("values") or []) for s in series), default=0), 1)
    k = max(1, len(series))
    group = 92 / n
    bar = group * 0.7 / k
    parts = []
    for si, s in enumerate(series):
        for i, v in enumerate(s.get("values") or []):
            if not isinstance(v, (int, float)):
                continue
            h = 72 * max(0, v) / top
            x = 6 + i * group + group * 0.15 + si * bar
            parts.append(f'<rect x="{x:.2f}" y="{80 - h:.2f}" width="{bar:.2f}" height="{h:.2f}" '
                         f'fill="var(--color-accent{1 + si % 6}, #4472c4)"/>')
    return ('<svg viewBox="0 0 100 85" preserveAspectRatio="none" style="width:100%;height:100%">'
            + "".join(parts) + '<line x1="4" y1="80" x2="98" y2="80" stroke="#888" stroke-width="0.6"/></svg>')


def table_html(rows: list) -> str:
    cells = "".join("<tr>" + "".join(f'<td style="border:1px solid #bbb;padding:0.3cqw">{html.escape(str(c))}</td>'
                                     for c in r) + "</tr>" for r in rows)
    return f'<table style="width:100%;border-collapse:collapse;font:1.2cqw sans-serif">{cells}</table>'


def place(plan: Plan, content: dict, image_aspects: dict[str, float] | None = None) -> Placement:
    """Put content into a variant's slots. Content that has no slot of its kind goes to the nearest
    sensible slot (and counts as moved) or is dropped; slots without content count as empty."""
    pl = Placement()
    s = pl.slots
    blocks = [dict(b) for b in content.get("blocks", [])]
    free_blocks = list(plan.blocks)

    if content.get("title"):
        if plan.title:
            s[plan.title] = {"text": content["title"]}
        else:
            pl.dropped += 1
    elif plan.title:
        pl.bump(pl.empty, "title")

    # Text blocks: one per block slot; extra blocks merge into the last slot.
    n_slots = len(free_blocks)
    if blocks and not n_slots:
        pl.dropped += len(blocks)
        blocks = []
    if len(blocks) > n_slots:
        keep, extra = blocks[: n_slots - 1], blocks[n_slots - 1:]
        merged: list[tuple[str, int]] = []
        for b in extra:
            if b.get("heading"):
                pl.bump(pl.moved, "heading")
                merged.append((b["heading"], 1))
                merged += [(t, lv + 1) for t, lv in b["items"]]
            else:
                merged += b["items"]
        pl.bump(pl.moved, "merged_blocks", len(extra) - 1)   # parallel groups become one list
        blocks = keep + [{"heading": None, "items": merged}]
    used_blocks = 0
    for slot, b in zip(free_blocks, blocks):
        used_blocks += 1
        items = list(b["items"])
        if b.get("heading"):
            if slot.heading:
                s[slot.heading] = {"text": b["heading"]}
            else:
                items = [(b["heading"], 1)] + [(t, lv + 1) for t, lv in items]
                pl.bump(pl.moved, "heading")
        elif slot.heading:
            pl.bump(pl.empty, "heading")
        if items:
            s[slot.body] = {"items": _nested(items)}
    spare = free_blocks[used_blocks:]

    def to_spare(kind: str, items: list[tuple[str, int]]) -> bool:
        if spare:
            slot = spare.pop(0)
            s[slot.body] = {"items": _nested(items)}
            pl.bump(pl.moved, kind)
            return True
        return False

    def to_last_block(kind: str, items: list[tuple[str, int]]) -> bool:
        if used_blocks and free_blocks:
            slot = free_blocks[used_blocks - 1]
            cur = s.get(slot.body, {"items": []})["items"]
            s[slot.body] = {"items": cur + _nested(items)}
            pl.bump(pl.moved, kind)
            return True
        return False

    for kind in ("subtitle", "quote", "caption"):
        text = content.get(kind)
        sid = getattr(plan, kind)
        if text:
            if sid:
                s[sid] = {"text": text}
            elif not (to_spare(kind, [(text, 1)]) or (kind != "subtitle" and to_last_block(kind, [(text, 1)]))):
                pl.dropped += 1
        elif sid:
            pl.bump(pl.empty, "minor")

    nums = content.get("numbers", [])
    for sid, n in zip(plan.numbers, nums):
        s[sid] = {"text": n["value"] + (f"\n{n['label']}" if n.get("label") else "")}
    if len(nums) > len(plan.numbers):
        rest = [(f"{n['value']} {n['label']}".strip(), 1) for n in nums[len(plan.numbers):]]
        if not (to_spare("numbers", rest) or to_last_block("numbers", rest)):
            pl.dropped += len(rest)
    pl.bump(pl.empty, "number", max(0, len(plan.numbers) - len(nums)))

    imgs = content.get("images", [])
    for sid, im in zip(plan.images, imgs):
        s[sid] = {"image": im.get("src") or "", "alt": im.get("alt", "")}
        want = (image_aspects or {}).get(sid)
        if want and im.get("aspect"):
            import math
            pl.aspect += abs(math.log(im["aspect"] / want))
    pl.dropped += max(0, len(imgs) - len(plan.images))
    pl.bump(pl.empty, "image", max(0, len(plan.images) - len(imgs)))

    for kind, sids, items, render in (("chart", plan.charts, content.get("charts", []), lambda c: {"html": chart_svg(c)}),
                                      ("table", plan.tables, content.get("tables", []), lambda t: {"html": table_html(t)})):
        for sid, it in zip(sids, items):
            s[sid] = render(it)
        pl.dropped += max(0, len(items) - len(sids))
        pl.bump(pl.empty, "chart_table", max(0, len(sids) - len(items)))

    pl.bump(pl.empty, "block", len(spare))
    return pl
