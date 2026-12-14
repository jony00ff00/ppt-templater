"""Text layout shared by fit scoring and the SVG exporter.

Mirrors what the HTML exporter asks the browser to do (`html.text_block`): the same font stack,
padding, line height, paragraph spacing, bullets, hanging indents, greedy line breaking and the
shrink-to-fit loop of `FIT_JS`. Widths come from the font files the browser would pick (found
through fontconfig, as Chromium does on Linux) and are measured with Pillow's FreeType bindings.
When no font file can be found, an average glyph width of half the font size is used.

All lengths are base pixels (the IR canvas, usually 1920 wide).
"""

from __future__ import annotations

import functools
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any

from PIL import ImageFont

SINGLE_LINE = 1.2
GENERIC = {"serif", "sans-serif", "monospace", "system-ui"}
REF_SIZE = 200          # fonts are loaded once at this size and widths scaled linearly


# ---------------------------------------------------------------- fonts

@functools.lru_cache(maxsize=1)
def _families() -> frozenset[str]:
    if not shutil.which("fc-list"):
        return frozenset()
    out = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True).stdout
    names = set()
    for line in out.splitlines():
        for n in line.split(","):
            if n.strip():
                names.add(n.strip().lower())
    return frozenset(names)


@functools.lru_cache(maxsize=256)
def _match(pattern: str) -> tuple[str, str] | None:
    """(file, family) fontconfig picks for a pattern."""
    if not shutil.which("fc-match"):
        return None
    res = subprocess.run(["fc-match", "-f", "%{file}\n%{family}", pattern], capture_output=True, text=True)
    lines = res.stdout.splitlines()
    if res.returncode or len(lines) < 2 or not lines[0]:
        return None
    return lines[0], lines[1].split(",")[0]


@functools.lru_cache(maxsize=256)
def resolve(stack: tuple[str, ...], bold: bool = False, italic: bool = False) -> str | None:
    """The font file the browser would use for this CSS font stack, or None."""
    have = _families()
    style = (":bold" if bold else "") + (":italic" if italic else "")
    for name in stack:
        low = name.lower()
        if low in GENERIC:
            hit = _match(f"{low}{style}")
            return hit[0] if hit else None
        if low in have:
            hit = _match(f"{name}{style}")
            if hit and hit[1].lower() == low:
                return hit[0]
            hit = _match(name)
            return hit[0] if hit else None
    hit = _match(f"sans-serif{style}")
    return hit[0] if hit else None


@functools.lru_cache(maxsize=64)
def _font(path: str):
    return ImageFont.truetype(path, REF_SIZE)


@dataclass(frozen=True)
class Face:
    path: str | None
    synthetic_bold: bool = False

    def width(self, text: str, size: float) -> float:
        if not text:
            return 0.0
        if self.path is None:
            return len(text) * size * 0.5
        return _width(self.path, text) * size / REF_SIZE

    def metrics(self, size: float) -> tuple[float, float]:
        """(ascent, descent) in px at this size."""
        if self.path is None:
            return size * 0.9, size * 0.25
        a, d = _metrics(self.path)
        return a * size / REF_SIZE, d * size / REF_SIZE


@functools.lru_cache(maxsize=200_000)
def _width(path: str, text: str) -> float:
    return _font(path).getlength(text)


@functools.lru_cache(maxsize=64)
def _metrics(path: str) -> tuple[float, float]:
    f = _font(path)
    try:
        face = f.font
        return float(face.ascent), float(face.descent)
    except AttributeError:      # pragma: no cover - older Pillow
        a, d = f.getmetrics()
        return float(a), float(d)


def face_for(stack: tuple[str, ...], bold: bool, italic: bool) -> Face:
    path = resolve(stack, bold, italic)
    synthetic = False
    if bold and path is not None and path == resolve(stack, False, italic):
        synthetic = True
    return Face(path, synthetic)


# ---------------------------------------------------------------- layout

@dataclass
class Piece:
    text: str
    x: float              # from the left of the text box's content area
    width: float
    style: dict           # run style: size, bold, italic, color, family stack, caps, underline, baseline


@dataclass
class Line:
    pieces: list[Piece]
    top: float            # from the top of the content area, before vertical anchoring
    height: float
    baseline: float       # from the top of the content area
    width: float
    align: str


@dataclass
class Block:
    lines: list[Line] = field(default_factory=list)
    content_height: float = 0.0
    inner_w: float = 0.0
    inner_h: float = 0.0
    scale: float = 1.0
    offset_y: float = 0.0          # vertical anchoring offset applied to every line
    insets: tuple[float, float, float, float] = (0, 0, 0, 0)   # left, top, right, bottom

    @property
    def overflow(self) -> float:
        """How far the text runs past the box, in px (0 when it fits)."""
        return max(0.0, self.content_height - self.inner_h)

    @property
    def fits(self) -> bool:
        return self.content_height <= self.inner_h + 1


def _transform(text: str, caps: str | None) -> str:
    return text.upper() if caps == "all" else text


def _split(text: str) -> list[str]:
    """Words with their trailing spaces kept, as the browser breaks them."""
    out: list[str] = []
    cur = ""
    for ch in text:
        if ch == " " and cur and not cur.endswith(" "):
            cur += ch
        elif ch == " ":
            cur += ch
        else:
            if cur.endswith(" "):
                out.append(cur)
                cur = ""
            cur += ch
    if cur:
        out.append(cur)
    return out


class Layouter:
    """Lays out text slots the way `html.text_block` renders them."""

    def __init__(self, ir: dict):
        self.ir = ir
        c = ir["canvas"]
        self.base_w = c["baseWidthPx"]
        self.width_pt = c.get("widthPt") or (960.0 if c.get("aspect") == "16:9" else 720.0)

    def px(self, pt: float) -> float:
        return pt * self.base_w / self.width_pt

    def token(self, ref: str | None, kind: str) -> dict:
        if not ref or not ref.startswith(f"token:{kind}."):
            return {}
        return self.ir["tokens"].get(kind, {}).get(ref.split(".", 1)[1], {})

    def stack(self, font_ref: str | None) -> tuple[str, ...]:
        from pptt.render.html import METRIC_FALLBACKS
        tok = self.token(font_ref, "font")
        if not tok:
            return ("sans-serif",)
        fam = tok.get("family", "sans-serif")
        return tuple(dict.fromkeys([fam, *METRIC_FALLBACKS.get(fam.lower(), []), *tok.get("fallback", ["sans-serif"])]))

    # ------------------------------------------------------------ one slot

    def layout(self, el: dict, style: dict, paragraphs: list[dict], scale: float | None = None) -> Block:
        """Lay out paragraphs in a text element. With autofit shrink (and no fixed scale) the font
        scale steps down by 0.025, as FIT_JS does, until the text fits or the minimum is reached."""
        from pptt.render.html import _level
        step = self.token(style.get("type"), "type")
        x, y, w, h = el["box"]
        bw, bh = w * self.base_w, h * self.ir["canvas"]["baseHeightPx"]
        insets = style.get("insets", [14.4 * self.base_w / 1920, 7.2 * self.base_w / 1920] * 2)
        inner_w = max(1.0, bw - insets[0] - insets[2])
        inner_h = bh - insets[1] - insets[3]
        nowrap = style.get("wrap") is False
        cols = int(style.get("columns", 1) or 1)
        if cols > 1:
            gap = 28.8 * self.base_w / 1920
            inner_w = max(1.0, (inner_w - gap * (cols - 1)) / cols)
        if scale is None and style.get("autofit") == "shrink":
            min_pt = step.get("minPt")
            min_scale = min(1.0, (min_pt / step["pt"]) if min_pt and step.get("pt") else 0.5)
            s = 1.0
            block = self._paras(paragraphs, step, style, inner_w, s, nowrap, _level)
            pad = insets[1] + insets[3]
            # FIT_JS compares scrollHeight with clientHeight, both whole pixels
            while round(block.content_height + pad) > round(bh) + 1 and s > min_scale:
                s = max(min_scale, s - 0.025)
                block = self._paras(paragraphs, step, style, inner_w, s, nowrap, _level)
        else:
            s = scale or 1.0
            block = self._paras(paragraphs, step, style, inner_w, s, nowrap, _level)
        if cols > 1:
            block.content_height /= cols
        block.inner_w, block.inner_h, block.scale = inner_w, inner_h, s
        block.insets = (insets[0], insets[1], insets[2], insets[3])
        anchor = style.get("anchor", "top")
        free = inner_h - block.content_height
        block.offset_y = {"top": 0.0, "middle": free / 2, "bottom": free}.get(anchor, 0.0)
        return block

    def _paras(self, paragraphs, step, style, inner_w, s, nowrap, level_of) -> Block:
        block = Block()
        y = 0.0
        stack = self.stack(style.get("font"))
        for i, p in enumerate(paragraphs):
            level = int(p.get("level", 1))
            lv = level_of(step, level)
            base_pt = lv.get("pt", step.get("pt", 18))
            lh = (p.get("lineHeight", step.get("lineHeight")) or 1.0) * SINGLE_LINE
            before = lv.get("spaceBefore", step.get("spaceBefore", 0)) if level > 1 else step.get("spaceBefore", 0)
            if p.get("spaceBefore") is not None:
                before = p["spaceBefore"]
            after = p.get("spaceAfter", step.get("spaceAfter", 0))
            if before and i > 0:
                y += self.px(before) * s
            size = self.px(base_pt) * s
            align = p.get("align") or style.get("align", "left")
            indent = lv.get("indent", 0) * self.base_w
            hang = lv.get("hang", 0) * self.base_w
            bullet = p.get("bullet", lv.get("bullet"))
            runs = p.get("runs", [])
            text = "".join(r.get("text", "") for r in runs)
            bold = bool(step.get("weight", 400) >= 600)
            italic = bool(step.get("italic"))
            caps = step.get("caps")
            letter = self.px(step["letterSpacing"]) * s if step.get("letterSpacing") else 0.0
            base_style = {"size": size, "bold": bold, "italic": italic, "stack": stack, "caps": caps,
                          "letter": letter, "color": style.get("color")}
            first_x = indent - hang
            pieces_in: list[tuple[str, dict]] = []
            for r in runs:
                st = dict(base_style)
                if r.get("pt"):
                    st["size"] = self.px(r["pt"] * (0.67 if r.get("baseline") else 1))
                if r.get("bold") is not None:
                    st["bold"] = bool(r["bold"])
                if r.get("italic") is not None:
                    st["italic"] = bool(r["italic"])
                if r.get("caps") == "all":
                    st["caps"] = "all"
                if r.get("font"):
                    from pptt.render.html import METRIC_FALLBACKS
                    st["stack"] = tuple(dict.fromkeys([r["font"], *METRIC_FALLBACKS.get(r["font"].lower(), []), "sans-serif"]))
                if r.get("letterSpacing"):
                    st["letter"] = self.px(r["letterSpacing"])
                for k in ("color", "underline", "baseline"):
                    if r.get(k) is not None:
                        st[k] = r[k]
                pieces_in.append((r.get("text", ""), st))
            lead: Piece | None = None
            start_x = first_x
            if bullet and text.strip() and not bullet.startswith("#"):
                bw = hang if hang else size
                face = face_for(stack, bold, italic)
                lead = Piece(bullet, first_x, face.width(bullet, size), dict(base_style))
                start_x = first_x + bw
            lines = self._wrap(pieces_in, start_x, indent, inner_w, nowrap)
            line_h = max([size] + [st["size"] for _, st in pieces_in if _.strip()]) * lh
            if not lines:
                lines = [[]]
            for k, pieces in enumerate(lines):
                if k == 0 and lead is not None:
                    pieces = [lead] + pieces
                width = (pieces[-1].x + pieces[-1].width - (pieces[0].x if pieces else 0)) if pieces else 0.0
                face = face_for(stack, bold, italic)
                asc, desc = face.metrics(size)
                baseline = y + (line_h - (asc + desc)) / 2 + asc
                block.lines.append(Line(pieces, y, line_h, baseline, width, align))
                y += line_h
            if after:
                y += self.px(after) * s
        block.content_height = y
        return block

    def _wrap(self, runs: list[tuple[str, dict]], start_x: float, indent: float, inner_w: float,
              nowrap: bool) -> list[list[Piece]]:
        lines: list[list[Piece]] = [[]]
        x = start_x
        for text, st in runs:
            face = face_for(st["stack"], st["bold"], st["italic"])
            shown = _transform(text, st.get("caps"))
            for word in _split(shown):
                core = word.rstrip(" ")
                wcore = face.width(core, st["size"]) + st["letter"] * len(core)
                wfull = face.width(word, st["size"]) + st["letter"] * len(word)
                if not nowrap and x + wcore > inner_w + 0.02 and lines[-1]:
                    lines.append([])
                    x = indent
                if not nowrap and wcore > inner_w - x + 0.02 and x <= indent + 0.5:
                    # a word longer than the line: break it anywhere (overflow-wrap: break-word)
                    chunk = ""
                    for ch in word:
                        cw = face.width(chunk + ch, st["size"]) + st["letter"] * len(chunk + ch)
                        if chunk and x + cw > inner_w + 0.02:
                            lines[-1].append(Piece(chunk, x, face.width(chunk, st["size"]), st))
                            lines.append([])
                            x = indent
                            chunk = ch
                        else:
                            chunk += ch
                    if chunk:
                        cw = face.width(chunk, st["size"]) + st["letter"] * len(chunk)
                        lines[-1].append(Piece(chunk, x, cw, st))
                        x += cw
                    continue
                lines[-1].append(Piece(word, x, wfull, st))
                x += wfull
        # trailing spaces hang past the line end and take no width for alignment
        for line in lines:
            if line:
                last = line[-1]
                trimmed = last.text.rstrip(" ")
                if trimmed != last.text:
                    face = face_for(last.style["stack"], last.style["bold"], last.style["italic"])
                    last.width = face.width(trimmed, last.style["size"]) + last.style["letter"] * len(trimmed)
        return [ln for ln in lines] if any(lines) else []


def paragraphs_of(content: Any) -> list[dict]:
    from pptt.render.html import _paragraphs_from
    return _paragraphs_from(content)
