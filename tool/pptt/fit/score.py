"""Scoring how well content fits each variant of a template.

For every candidate variant the content is placed in the slots (`content.place`), each text slot is
laid out with real font metrics (`render.textlayout`) and the result is described by a few
features that mean the same thing in every template: content dropped, slots left empty, content
moved to another kind of slot, overflow, shrink, how far the content's shape is from what the
variant's own slides looked like (its envelope), and how often the variant was used.

A variant's utility is `weights · features` (+ a per-variant bias when the template has enough
examples). The weights start from `PRIOR`, a hand-set judgement of how bad each problem is, and
the shared ranking model (`fit.model`) adjusts them from every template's examples.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

from pptt.fit.content import Placement, place, profile_of
from pptt.fit.plan import Plan, by_id, plan as make_plan
from pptt.render.textlayout import Layouter, paragraphs_of

FEATURES = [
    "dropped", "empty_title", "empty_block", "empty_image", "empty_number", "empty_chart_table",
    "empty_heading", "empty_minor", "moved_heading", "moved_numbers", "merged_blocks", "moved_text",
    "overflow", "any_overflow", "shrink", "sparse", "envelope", "crop", "evidence", "unused", "purpose",
]
PRIOR = {
    "dropped": -4.0, "empty_title": -2.0, "empty_block": -1.5, "empty_image": -3.0, "empty_number": -1.5,
    "empty_chart_table": -3.0, "empty_heading": -0.6, "empty_minor": -0.4, "moved_heading": -0.4,
    "moved_numbers": -1.5, "merged_blocks": -2.0, "moved_text": -0.6, "overflow": -8.0, "any_overflow": -3.0,
    "shrink": -2.0, "sparse": -1.0, "envelope": -1.5, "crop": -0.5, "evidence": 0.4, "unused": -0.3,
    "purpose": 2.0,
}
STATIC = FEATURES[: FEATURES.index("envelope")] + ["crop", "purpose"]
TOL = 0.3          # envelopes widen by 30 % (and at least one item or two words) each way


# ---------------------------------------------------------------- envelopes

ENV_KEYS = ("blocks", "itemsPerBlock", "wordsPerItem", "headingWords", "titleWords", "numbers", "labelWords",
            "images", "charts", "tables")


def _shape(p: dict) -> dict[str, list[float]]:
    """The envelope dimensions of one profile, as lists of observed values."""
    blocks = p.get("blocks", [])
    return {
        "blocks": [len(blocks)],
        "itemsPerBlock": [len(b.get("items", [])) for b in blocks],
        "wordsPerItem": [w for b in blocks for w, _ in b.get("items", [])],
        "headingWords": [b["heading"] for b in blocks if b.get("heading")],
        "titleWords": [p["title"]] if p.get("title") else [],
        "numbers": [len(p.get("numbers", []))],
        "labelWords": [n.get("label", 0) for n in p.get("numbers", [])],
        "images": [len(p.get("images", []))],
        "charts": [len(p.get("charts", []))],
        "tables": [len(p.get("tables", []))],
    }


def envelope(profiles: list[dict]) -> dict[str, list[float]]:
    env: dict[str, list[float]] = {}
    for p in profiles:
        for k, vals in _shape(p).items():
            for v in vals:
                lo, hi = env.get(k, [v, v])
                env[k] = [min(lo, v), max(hi, v)]
    return env


def envelope_distance(env: dict | None, p: dict) -> float:
    """How far a profile lies outside an envelope: log-ratio distance beyond a 30 % tolerance."""
    if not env:
        return 0.0
    d = 0.0
    shape = _shape(p)
    for k in ("itemsPerBlock", "wordsPerItem", "headingWords", "titleWords", "labelWords"):
        if k not in env or not shape[k]:
            continue
        lo, hi = env[k]
        lo2, hi2 = lo / (1 + TOL), hi * (1 + TOL)
        weight = 0.5 if k in ("titleWords", "headingWords", "labelWords") else 1.0
        worst = 0.0
        for v in shape[k]:
            worst = max(worst, math.log((lo2 + 1) / (v + 1)), math.log((v + 1) / (hi2 + 1)))
        d += weight * worst
    return round(d, 4)


# ---------------------------------------------------------------- one template

def slot_signature(variant: dict) -> tuple:
    """Slot roles and boxes: variants with the same signature take content the same way and differ
    only in design (decorations, image styles), which content cannot choose between."""
    return tuple(sorted((e["role"], tuple(round(v, 2) for v in e["box"])) for e in variant["elements"]
                        if e["kind"] == "slot" and not e.get("optional")))


@dataclass
class Candidate:
    layout: dict
    variant: dict
    plan: Plan
    aspects: dict[str, float]

    @property
    def id(self) -> str:
        return self.variant["id"]


@dataclass
class Stats:
    """What a set of examples says about each variant: envelope and how often it was used."""
    envelopes: dict[str, dict] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    @classmethod
    def of(cls, examples: list[dict]) -> "Stats":
        by: dict[str, list[dict]] = {}
        for e in examples:
            by.setdefault(e["variant"], []).append(e["profile"])
        return cls({v: envelope(ps) for v, ps in by.items()}, {v: len(ps) for v, ps in by.items()})

    def without(self, examples: list[dict], i: int) -> "Stats":
        """These stats as if example i were not there (for its own training row)."""
        vid = examples[i]["variant"]
        rest = [e["profile"] for j, e in enumerate(examples) if j != i and e["variant"] == vid]
        env = dict(self.envelopes)
        counts = dict(self.counts)
        if rest:
            env[vid] = envelope(rest)
        else:
            env.pop(vid, None)
        counts[vid] = len(rest)
        return Stats(env, counts)


class TemplateFit:
    def __init__(self, ir: dict):
        self.ir = ir
        self.layouter = Layouter(ir)
        self.candidates: list[Candidate] = []
        for layout in ir["layouts"]:
            for v in layout["variants"]:
                if v.get("hidden"):
                    continue
                if not any(e["kind"] == "slot" and not e.get("optional") for e in v["elements"]):
                    continue
                slots = by_id(v)
                aspects = {}
                for sid, e in slots.items():
                    if e["role"] == "image":
                        x, y, w, h = e["box"]
                        aspects[sid] = (w * ir["canvas"]["baseWidthPx"]) / max(1e-6, h * ir["canvas"]["baseHeightPx"])
                self.candidates.append(Candidate(layout, v, make_plan(v), aspects))
        self._static: dict[tuple[str, str], tuple[list[float], Placement, dict]] = {}
        sigs = {c.id: slot_signature(c.variant) for c in self.candidates}
        # variants with the same slots take content the same way: they share what examples say
        self.twins = {c.id: [d.id for d in self.candidates if d.id != c.id and sigs[d.id] == sigs[c.id]]
                      for c in self.candidates}

    def index(self, vid: str) -> int | None:
        return next((i for i, c in enumerate(self.candidates) if c.id == vid), None)

    # ------------------------------------------------------------ features

    def static(self, cand: Candidate, content: dict) -> tuple[list[float], Placement, dict]:
        key = (cand.id, json.dumps(content, sort_keys=True, default=str))
        hit = self._static.get(key)
        if hit is not None:
            return hit
        pl = place(cand.plan, content, cand.aspects)
        slots = by_id(cand.variant)
        overflow = shrink = 0.0
        any_over = 0.0
        sparse: list[float] = []
        fit: dict[str, dict] = {}
        for sid, c in pl.slots.items():
            el = slots.get(sid)
            if el is None or "text" not in el or ("text" not in c and "items" not in c):
                continue
            blk = self.layouter.layout(el, el["text"], paragraphs_of(c))
            over = blk.overflow / max(1.0, blk.inner_h)
            fit[sid] = {"scale": round(blk.scale, 3), "overflow": round(over, 3)}
            if over > 0.02:
                any_over = 1.0
            overflow = max(overflow, over)
            shrink = max(shrink, 1 - blk.scale)
            if el["role"] == "body":
                fill = blk.content_height / max(1.0, blk.inner_h)
                sparse.append(max(0.0, 0.2 - fill) / 0.2)
        e = pl.empty
        m = pl.moved
        purpose = content.get("purpose")
        x = {
            "dropped": pl.dropped, "empty_title": e.get("title", 0), "empty_block": e.get("block", 0),
            "empty_image": e.get("image", 0), "empty_number": e.get("number", 0),
            "empty_chart_table": e.get("chart_table", 0), "empty_heading": e.get("heading", 0),
            "empty_minor": e.get("minor", 0), "moved_heading": m.get("heading", 0),
            "moved_numbers": m.get("numbers", 0), "merged_blocks": m.get("merged_blocks", 0),
            "moved_text": m.get("subtitle", 0) + m.get("quote", 0) + m.get("caption", 0),
            "overflow": round(min(overflow, 2.0), 4), "any_overflow": any_over, "shrink": round(shrink, 4),
            "sparse": round(sum(sparse) / len(sparse), 4) if sparse else 0.0,
            "crop": round(pl.aspect, 4),
            "purpose": 1.0 if purpose and cand.layout.get("purpose") == purpose else 0.0,
        }
        out = ([float(x[k]) for k in STATIC], pl, fit)
        self._static[key] = out
        return out

    def features(self, content: dict, profile: dict, stats: Stats) -> list[list[float]]:
        vals_all: list[dict] = []
        known: list[float] = []
        for cand in self.candidates:
            st, _, _ = self.static(cand, content)
            vals = dict(zip(STATIC, st))
            n = stats.counts.get(cand.id, 0)
            env, m = stats.envelopes.get(cand.id), n
            if env is None:          # unused: judge it by a used variant with the same slots, if any
                twin = next((t for t in self.twins[cand.id] if stats.envelopes.get(t)), None)
                env, m = (stats.envelopes[twin], stats.counts[twin]) if twin else (None, 0)
            if env is not None:
                # an envelope seen once is a weak guide: trust it in proportion m / (m + 1)
                vals["envelope"] = round(envelope_distance(env, profile) * m / (m + 1), 4)
                known.append(vals["envelope"])
            else:
                vals["envelope"] = None
            vals["evidence"] = math.log1p(n)
            vals["unused"] = 1.0 if n == 0 else 0.0
            vals_all.append(vals)
        # A variant nobody used has no envelope to fall outside of; count it as typical, not perfect.
        typical = round(sum(known) / len(known), 4) if known else 0.0
        rows = []
        for vals in vals_all:
            if vals["envelope"] is None:
                vals["envelope"] = typical
            rows.append([vals[k] for k in FEATURES])
        return rows


# ---------------------------------------------------------------- choosing

@dataclass
class Choice:
    variant: str
    layout: str
    utility: float
    features: dict[str, float]
    fit: dict[str, dict]
    placement: Placement
    alternatives: list[tuple[str, float]]

    def reasons(self, stats: Stats) -> list[str]:
        f = self.features
        out = []
        n = stats.counts.get(self.variant, 0)
        env = stats.envelopes.get(self.variant) or {}
        if n:
            shape = []
            if env.get("itemsPerBlock"):
                lo, hi = env["itemsPerBlock"]
                shape.append(f"{_r(lo, hi)} items per block")
            if env.get("wordsPerItem"):
                lo, hi = env["wordsPerItem"]
                shape.append(f"{_r(lo, hi)} words per item")
            out.append(f"matches {n} example slide{'s' if n != 1 else ''}" + (f" ({', '.join(shape)})" if shape else ""))
        else:
            out.append("no slide in the source decks used this variant")
        if f["dropped"]:
            out.append(f"{int(f['dropped'])} piece(s) of content have no slot")
        for k, label in (("empty_block", "text block"), ("empty_image", "image slot"), ("empty_number", "figure slot"),
                         ("empty_chart_table", "chart or table slot"), ("empty_title", "title")):
            if f[k]:
                out.append(f"{int(f[k])} {label}{'s' if f[k] > 1 else ''} left empty")
        if f["merged_blocks"]:
            out.append("some text blocks were combined into one")
        if f["any_overflow"]:
            out.append("text overflows its box")
        elif f["shrink"] > 0.001:
            out.append(f"text shrinks to {round((1 - f['shrink']) * 100)} %")
        return out


def _r(lo: float, hi: float) -> str:
    return f"{int(lo)}" if int(lo) == int(hi) else f"{int(lo)}–{int(hi)}"


def utilities(rows: list[list[float]], weights: dict[str, float], bias: dict[str, float] | None,
              ids: list[str]) -> list[float]:
    w = [weights.get(k, 0.0) for k in FEATURES]
    out = []
    for vid, row in zip(ids, rows):
        out.append(sum(a * b for a, b in zip(w, row)) + (bias or {}).get(vid, 0.0))
    return out


def choose(tf: TemplateFit, content: dict, stats: Stats, weights: dict[str, float] | None = None,
           bias: dict[str, float] | None = None) -> Choice:
    profile = profile_of(content)
    rows = tf.features(content, profile, stats)
    ids = [c.id for c in tf.candidates]
    u = utilities(rows, weights or PRIOR, bias, ids)
    forced = content.get("variant")
    order = sorted(range(len(ids)), key=lambda i: (-(u[i] + (1e6 if ids[i] == forced else 0)), i))
    best = order[0]
    cand = tf.candidates[best]
    _, pl, fit = tf.static(cand, content)
    return Choice(cand.id, cand.layout["id"], round(u[best], 4), dict(zip(FEATURES, rows[best])), fit, pl,
                  [(ids[i], round(u[i], 4)) for i in order[1:4]])


def display_envelope(stats: Stats, vid: str) -> dict[str, list[float]] | None:
    env = stats.envelopes.get(vid)
    if not env:
        return None
    return {k: [round(float(a), 1), round(float(b), 1)] for k, (a, b) in env.items()
            if k in ENV_KEYS and not (k in ("numbers", "images", "charts", "tables", "blocks") and b == 0)}
