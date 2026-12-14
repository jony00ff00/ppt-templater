"""Content for filling a variant: from a retained slide (for fidelity checks) or invented samples."""

from __future__ import annotations

import base64
from typing import Any

from pptt.extract.shapes import ShapeInfo

MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
        "bmp": "image/bmp", "svg": "image/svg+xml", "tiff": "image/tiff", "webp": "image/webp"}


def from_shape(info: ShapeInfo) -> dict | None:
    """Exact content of one slot as it appears on the retained slide."""
    if info.image is not None:
        blob = info.image.get("blob")
        if not blob:
            return None
        ext = (info.image.get("ext") or "png").lower()
        uri = f"data:{MIME.get(ext, 'image/png')};base64,{base64.b64encode(blob).decode()}"
        out: dict[str, Any] = {"image": uri}
        if info.image.get("crop"):
            out["crop"] = info.image["crop"]
        return out
    if not info.paragraphs:
        return None
    scale = info.body.font_scale if info.body else 1.0
    paras = []
    for p in info.paragraphs:
        runs = []
        for r in p.runs:
            run: dict[str, Any] = {"text": r.text, "pt": r.size_pt, "bold": r.bold, "italic": r.italic}
            if r.color is not None:
                run["color"] = r.color.ref()
            if r.caps != "none":
                run["caps"] = r.caps
            if r.letter_spacing_pt:
                run["letterSpacing"] = r.letter_spacing_pt
            if r.baseline:
                run["baseline"] = r.baseline
            if r.underline:
                run["underline"] = True
            if r.font:
                run["font"] = r.font
            runs.append(run)
        para: dict[str, Any] = {"level": p.level, "align": p.align, "runs": runs,
                                "spaceBefore": p.space_before_pt, "spaceAfter": p.space_after_pt,
                                "bullet": p.bullet}
        if p.line_spacing:
            para["lineHeight"] = p.line_spacing
        paras.append(para)
    if not any(r["text"].strip() for p in paras for r in p["runs"]):
        return None
    return {"paragraphs": paras, "scale": scale}


def from_slide(shapes: dict[str, ShapeInfo]) -> dict[str, dict]:
    out = {}
    for sid, info in shapes.items():
        c = from_shape(info)
        if c is not None:
            out[sid] = c
    return out


# ---------------------------------------------------------------- samples for previews and the site

SAMPLE_IMAGE = (
    "data:image/svg+xml;base64,"
    + base64.b64encode(
        b'<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="1000" viewBox="0 0 1600 1000">'
        b'<defs><linearGradient id="s" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#8fb3d9"/>'
        b'<stop offset="1" stop-color="#e8eef6"/></linearGradient></defs><rect width="1600" height="1000" fill="url(#s)"/>'
        b'<circle cx="1180" cy="300" r="120" fill="#f6d27a"/><path d="M0 780 L420 430 L760 720 L1050 520 L1600 900 L1600 1000 L0 1000Z" '
        b'fill="#5d7f62"/><path d="M0 860 L520 620 L900 860 L1300 700 L1600 860 L1600 1000 L0 1000Z" fill="#3f5c46"/></svg>'
    ).decode()
)

WORDS = ("Clear goals, simple steps and measurable results make the plan easy to follow and to "
         "review together with the whole team every quarter").split()


def _words(n: int) -> str:
    n = max(1, int(n))
    out = [WORDS[i % len(WORDS)] for i in range(n)]
    s = " ".join(out)
    return s[0].upper() + s[1:]


def capacity(ir: dict | None, el: dict) -> tuple[int, int] | None:
    """(lines, characters per line) a text slot holds at its type size, or None if unknown."""
    if not ir or "text" not in el:
        return None
    ref = el["text"].get("type") or ""
    step = ir["tokens"].get("type", {}).get(ref.split(".", 1)[1], {}) if ref.startswith("token:type.") else {}
    if not step:
        return None
    c = ir["canvas"]
    width_pt = c.get("widthPt", 960.0)
    height_pt = width_pt * c["baseHeightPx"] / c["baseWidthPx"]
    ins = el["text"].get("insets") or [7.2, 3.6, 7.2, 3.6]
    w = el["box"][2] * width_pt - ins[0] - ins[2]
    h = el["box"][3] * height_pt - ins[1] - ins[3]
    pt = step["pt"]
    lines = max(1, int(h / (pt * step.get("lineHeight", 1.2))))
    return lines, max(8, int(w / (pt * 0.5)))


def sample(variant: dict, ir: dict | None = None) -> dict[str, dict]:
    """Plausible content sized from the variant's own statistics and, given the IR, what each slot holds."""
    out: dict[str, dict] = {}
    body_n = 0
    for el in variant["elements"]:
        if el["kind"] != "slot":
            continue
        role, sid = el["role"], el["id"]
        if el.get("optional"):
            continue  # date, footer and slide number appear only when a deck turns them on
        words = (el.get("constraints") or {}).get("words", {}).get("p50")
        cap = capacity(ir, el)
        if cap and role != "body":
            fit = max(1, cap[0] * cap[1] // 6)          # about six characters a word
            words = min(words, fit) if words else fit
        if role == "title":
            out[sid] = {"text": _words(min(words or 5, 9))}
        elif role == "subtitle":
            out[sid] = {"text": _words(min(words or 7, 14))}
        elif role == "body":
            body_n += 1
            lst = el.get("list") or {}
            items = int((lst.get("items") or {}).get("p50") or 3)
            per = max(3, int((words or items * 7) / max(items, 1)))
            depth = lst.get("maxDepth", 1)
            if cap:
                lines_cap, per_line = cap
                per = min(per, 16)
                if lines_cap <= 2:                      # a heading-sized box: one short line
                    out[sid] = {"text": _words(max(1, min(per, per_line // 6)))}
                    continue
                item_lines = -(-per * 6 // per_line)
                items = max(1, min(items, (lines_cap - (1 if depth > 1 else 0)) // item_lines))
            seq: list = []
            for i in range(max(items, 1)):
                seq.append(_words(min(per, 16)))
                if depth > 1 and i == 0:
                    seq.append([_words(4)])
            out[sid] = {"items": seq}
        elif role == "number":
            out[sid] = {"text": "42%"}
        elif role in ("caption", "quote"):
            out[sid] = {"text": _words(min(words or 8, 20))}
        elif role == "date":
            out[sid] = {"text": "1 March 2026"}
        elif role == "footer":
            out[sid] = {"text": "Company name"}
        elif role == "slide_number":
            out[sid] = {"text": "7"}
        elif role == "image":
            out[sid] = {"image": SAMPLE_IMAGE}
        elif role == "chart":
            bars = "".join(f'<rect x="{10 + i * 22}" y="{80 - h}" width="14" height="{h}" fill="var(--color-accent{1 + i % 6})"/>'
                           for i, h in enumerate((30, 52, 41, 66)))
            out[sid] = {"html": f'<svg viewBox="0 0 100 85" preserveAspectRatio="none" style="width:100%;height:100%">{bars}'
                                f'<line x1="4" y1="80" x2="98" y2="80" stroke="#888" stroke-width="0.6"/></svg>'}
        elif role == "table":
            rows = "".join("<tr>" + "".join(f'<td style="border:1px solid #bbb;padding:0.3cqw">{"Header" if r == 0 else "Cell"}</td>'
                                            for _ in range(3)) + "</tr>" for r in range(4))
            out[sid] = {"html": f'<table style="width:100%;border-collapse:collapse;font:1.2cqw sans-serif">{rows}</table>'}
    return out
