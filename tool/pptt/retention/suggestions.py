"""Suggestions: colours, font families and font sizes seen in reference-only decks (PLAN 9.3).

Values that match the template's tokens are evidence and are not recorded. New values become
`pending` suggestions in templates/<slug>/suggestions.json, the only file where they are written.
A value that already has a suggestion (pending or decided, including dismissed) is not raised again;
a pending one gains the new count.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from pptt.extract.build import unique

DECISIONS = {"add": "added", "alternate": "alternate", "map": "mapped", "step": "step_updated", "dismiss": "dismissed"}


def load(folder: Path, slug: str) -> dict:
    p = folder / "suggestions.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"template": slug, "suggestions": []}


def _norm(kind: str, value) -> str:
    if kind == "color":
        return str(value).upper()
    if kind == "fontFamily":
        return str(value).strip().lower()
    return f"{float(value):g}"


def collect(ir: dict, features: dict, label: str, doc: dict) -> int:
    """Add suggestions from one deck's observations. Returns how many are new."""
    tokens = ir["tokens"]
    colors = {v.upper() for v in tokens.get("color", {}).values()}
    families = {f.get("family", "").lower() for f in tokens.get("font", {}).values()}
    existing = {(s["kind"], _norm(s["kind"], s["value"]), s.get("step")): s for s in doc["suggestions"]}
    ids = {s["id"] for s in doc["suggestions"]}
    obs = features.get("observed") or {}
    added = 0

    def add(kind: str, value, count: int, roles: list[str], step: str | None = None, current=None) -> None:
        nonlocal added
        key = (kind, _norm(kind, value), step)
        if key in existing:
            s = existing[key]
            if s["status"] == "pending":
                s["count"] += count
                s["roles"] = sorted(set(s.get("roles", [])) | set(roles))
            return
        prefix = {"color": "color", "fontFamily": "font", "fontSize": "size"}[kind]
        n = 1
        while f"{prefix}-{n}" in ids:
            n += 1
        s = {"id": f"{prefix}-{n}", "kind": kind, "value": value, "source": label,
             "count": count, "status": "pending"}
        if roles:
            s["roles"] = sorted(roles)
        if step:
            s["step"] = step
        if current:
            s["current"] = current
        ids.add(s["id"])
        doc["suggestions"].append(s)
        existing[key] = s
        added += 1

    for c in obs.get("colors", []):
        if c["value"].upper() not in colors:
            add("color", c["value"].upper(), c["count"], c["roles"])
    for f in obs.get("fonts", []):
        if f["family"].lower() not in families:
            add("fontFamily", f["family"], f["count"], f["roles"])
    types = tokens.get("type", {})
    for s in obs.get("sizes", []):
        steps = [(k, v) for k, v in types.items() if k == s["step"] or k.startswith(s["step"] + "-")]
        within = any(lo <= s["pt"] <= hi for _, v in steps
                     for lo, hi in [v.get("rangePt", [v.get("minPt", v["pt"]), v["pt"]])])
        if within:
            continue
        step = next((k for k, _ in steps if k == s["step"]), steps[0][0] if steps else None)
        current = None
        if step:
            v = types[step]
            current = v.get("rangePt", [v.get("minPt", v["pt"]), v["pt"]])
        add("fontSize", s["pt"], s["count"], [f"{s['step']}-text"], step, current)
    return added


def decide(ir_tokens: dict, doc: dict, sid: str, decision: str, *, to: str | None = None,
           name: str | None = None, by: str | None = None) -> tuple[dict, list[str]]:
    """Record a decision; returns (the suggestion, token changes made). Raises ValueError."""
    s = next((x for x in doc["suggestions"] if x["id"] == sid), None)
    if s is None:
        raise ValueError(f"no suggestion {sid!r}")
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {', '.join(DECISIONS)}")
    changes: list[str] = []
    kind, value = s["kind"], s["value"]
    if decision == "add":
        if kind == "color":
            key = unique(name or f"ref-{sid}", set(ir_tokens["color"]))
            ir_tokens["color"][key] = value
            changes.append(f"colour token {key} = {value}")
        elif kind == "fontFamily":
            key = unique(name or str(value).lower().replace(" ", "-"), set(ir_tokens["font"]))
            ir_tokens["font"][key] = {"family": value, "fallback": ["sans-serif"], "webSafe": False}
            changes.append(f"font token {key} = {value}")
        else:
            base = s.get("step") or "size"
            key = unique(name or f"{base}-{value:g}".replace(".", "_"), set(ir_tokens["type"]))
            ir_tokens["type"][key] = {"pt": float(value)}
            changes.append(f"type step {key} = {value:g} pt")
    elif decision == "map":
        if not to or not to.startswith("token:"):
            raise ValueError("map needs --to token:<kind>.<name>")
        kind_name = to[len("token:"):].split(".", 1)
        if len(kind_name) != 2 or kind_name[1] not in ir_tokens.get(kind_name[0], {}):
            raise ValueError(f"{to} is not a token of this template")
        s["mappedTo"] = to
    elif decision == "step":
        if kind != "fontSize" or not s.get("step") or s["step"] not in ir_tokens["type"]:
            raise ValueError("step applies to a font size suggestion that names an existing step")
        step = ir_tokens["type"][s["step"]]
        lo, hi = step.get("rangePt", [step.get("minPt", step["pt"]), step["pt"]])
        step["rangePt"] = [min(lo, float(value)), max(hi, float(value))]
        changes.append(f"type step {s['step']} range {step['rangePt'][0]:g}–{step['rangePt'][1]:g} pt")
    s["status"] = DECISIONS[decision]
    s["decidedAt"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    if by:
        s["decidedBy"] = by
    return s, changes
