"""Static HTML for template variants, empty or filled.

A slide is a fixed-aspect container (`container-type: inline-size`) and every length is in `cqw`
(1 % of the slide width), so a slide scales cleanly at any width. Slots carry `data-slot` and
`data-role` for other tools to fill. Text that PowerPoint shrinks to fit is shrunk by a short
script (`FIT_JS`) down to the template's minimum size; without the script the text simply keeps
its nominal size.

Content passed to `render_slide` (all optional, keyed by slot id):
    {"text": "one paragraph\\nanother"}                       plain paragraphs at level 1
    {"items": ["first", ["nested", "nested"], "second"]}       a list; nested lists are level 2+
    {"paragraphs": [{"level": 1, "align": "left", "runs": [{"text": "…", "pt": 24, "bold": true,
                     "italic": false, "color": "#112233", "caps": "all", "baseline": 0.3}]}],
     "scale": 0.625}                                            exact runs (used for fidelity checks)
    {"image": "<url>", "crop": {"l": 0.1, "t": 0, "r": 0, "b": 0}}
"""

from __future__ import annotations

import html
import json
import math
from dataclasses import dataclass, field
from typing import Any

from pptt.render.geometry import outline

METRIC_FALLBACKS = {
    "calibri": ["Carlito"], "calibri light": ["Carlito"], "cambria": ["Caladea"],
    "arial": ["Liberation Sans", "Arimo"], "helvetica": ["Liberation Sans", "Arimo"],
    "times new roman": ["Liberation Serif", "Tinos"], "courier new": ["Liberation Mono", "Cousine"],
    "georgia": ["Gelasio"], "segoe ui": ["Selawik"],
}
ANCHOR = {"top": "flex-start", "middle": "center", "bottom": "flex-end"}
SINGLE_LINE = 1.2  # PowerPoint's single line spacing as a multiple of the font size

BASE_CSS = """
.pptt-slide{position:relative;width:100%;aspect-ratio:var(--aspect);container-type:inline-size;
  overflow:hidden;background:#fff;color:#000;font-kerning:normal;-webkit-font-smoothing:antialiased}
.pptt-slide *{box-sizing:border-box}
.pptt-slide .el{position:absolute;margin:0}
.pptt-slide .txt{display:flex;flex-direction:column;overflow:visible;white-space:normal}
.pptt-slide .txt .cols{min-width:0}
.pptt-slide .txt p{margin:0;overflow-wrap:break-word;white-space:pre-wrap}
.pptt-slide .txt .bu{display:inline-block;text-indent:0}
.pptt-slide .txt sup,.pptt-slide .txt sub{font-size:0.67em;line-height:0}
.pptt-slide svg.shape{position:absolute;overflow:visible}
.pptt-slide .img .frame{position:absolute;inset:0;overflow:hidden}
.pptt-slide .img img{position:absolute;display:block;max-width:none}
.pptt-slide .hint{outline:0.12cqw dashed rgba(60,90,160,.55);outline-offset:-0.12cqw}
.pptt-slide .hint-label{position:absolute;left:0.3cqw;top:0.2cqw;font:600 0.75cqw/1 system-ui,sans-serif;
  color:rgba(60,90,160,.85);text-transform:uppercase;letter-spacing:.04em;pointer-events:none}
.pptt-slide .ph-image{background:repeating-linear-gradient(45deg,#e9edf4 0 1cqw,#dfe5ef 1cqw 2cqw)}
@media print{.pptt-slide{break-after:page;width:100vw}}
"""

FIT_JS = """
(function(){
  function fit(el){
    var min=parseFloat(el.dataset.minScale||'0.25'),s=1,j=el.style.justifyContent;el.style.setProperty('--fs',1);
    el.style.justifyContent='flex-start';  /* text pushed above the box would not count in scrollHeight */
    while(el.scrollHeight>el.clientHeight+1&&s>min){s=Math.max(min,s-0.025);el.style.setProperty('--fs',s);}
    el.style.justifyContent=j;
  }
  function all(){document.querySelectorAll('[data-fit="shrink"]').forEach(fit);}
  if(document.fonts&&document.fonts.ready){document.fonts.ready.then(all);}else{window.addEventListener('load',all);}
  window.ppttFit=all;
})();
"""


def _n(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def esc(s: str) -> str:
    return html.escape(s, quote=True)


@dataclass
class Ctx:
    ir: dict
    mode: str = "preview"            # preview: hints for empty slots; bare: nothing for empty slots
    asset_url: str = "assets/"       # prefix for template assets
    filters: dict = field(default_factory=dict)   # svg filter id -> markup

    @property
    def base_w(self) -> float:
        return self.ir["canvas"]["baseWidthPx"]

    @property
    def base_h(self) -> float:
        return self.ir["canvas"]["baseHeightPx"]

    @property
    def width_pt(self) -> float:
        c = self.ir["canvas"]
        if "widthPt" in c:
            return c["widthPt"]
        return 960.0 if c.get("aspect") == "16:9" else 720.0

    def cq(self, px: float) -> str:
        """Base pixels → cqw."""
        return f"{_n(px * 100 / self.base_w)}cqw"

    def pt(self, pt: float, scaled: bool = True) -> str:
        """Points → cqw (optionally times the fit scale --fs)."""
        v = _n(pt * 100 / self.width_pt)
        return f"calc({v}cqw * var(--fs, 1))" if scaled else f"{v}cqw"

    def color(self, value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        if value.startswith("token:color."):
            return f"var(--color-{value.split('.', 1)[1]})"
        return value

    def hex(self, value: Any) -> str:
        if isinstance(value, str) and value.startswith("token:color."):
            return self.ir["tokens"]["color"].get(value.split(".", 1)[1], "#000000")
        return value if isinstance(value, str) else "#000000"

    def token(self, ref: str | None, kind: str) -> dict:
        if not ref or not ref.startswith(f"token:{kind}."):
            return {}
        return self.ir["tokens"].get(kind, {}).get(ref.split(".", 1)[1], {})

    def box_css(self, box: list[float]) -> str:
        x, y, w, h = box
        return f"left:{_n(x * 100)}%;top:{_n(y * 100)}%;width:{_n(w * 100)}%;height:{_n(h * 100)}%"

    def box_px(self, box: list[float]) -> tuple[float, float]:
        return box[2] * self.base_w, box[3] * self.base_h


# ---------------------------------------------------------------- tokens

def font_stack(token: dict) -> str:
    fam = token.get("family", "sans-serif")
    names = [fam, *METRIC_FALLBACKS.get(fam.lower(), []), *token.get("fallback", ["sans-serif"])]
    out = []
    for n in names:
        if n in ("serif", "sans-serif", "monospace", "system-ui"):
            out.append(n)
        else:
            out.append(json.dumps(n))
    return ", ".join(dict.fromkeys(out))


def tokens_css(ir: dict, selector: str = ".pptt-slide") -> str:
    t = ir["tokens"]
    c = ir["canvas"]
    a, b = c["aspect"].split(":")
    lines = [f"{selector}{{", f"  --aspect:{a}/{b};"]
    for k, v in t.get("color", {}).items():
        lines.append(f"  --color-{k}:{v};")
    for k, v in t.get("font", {}).items():
        lines.append(f"  --font-{k}:{font_stack(v)};")
    width_pt = c.get("widthPt", 960.0)
    for k, v in t.get("type", {}).items():
        lines.append(f"  --type-{k}-size:{_n(v['pt'] * 100 / width_pt)}cqw; /* {_n(v['pt'])} pt */")
    lines.append("}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- text

def _type_for(ctx: Ctx, text_style: dict) -> dict:
    return ctx.token(text_style.get("type"), "type")


def _level(step: dict, level: int) -> dict:
    levels = step.get("levels") or []
    if levels and level - 1 < len(levels):
        return levels[level - 1]
    if levels:
        last = levels[-1]
        return {**last, "indent": last.get("indent", 0) + 0.025 * (level - len(levels))}
    return {"pt": step.get("pt", 18)}


def _paragraphs_from(content: dict | None) -> list[dict]:
    if not content:
        return []
    if "paragraphs" in content:
        return content["paragraphs"]
    if "items" in content:
        out: list[dict] = []

        def add(items, level):
            for it in items:
                if isinstance(it, list):
                    add(it, level + 1)
                else:
                    out.append({"level": level, "runs": [{"text": str(it)}]})
        add(content["items"], 1)
        return out
    if "text" in content:
        return [{"level": 1, "runs": [{"text": line}]} for line in str(content["text"]).split("\n")]
    return []


def text_block(ctx: Ctx, el: dict, style: dict, content: dict | None, *, role: str = "", extra_cls: str = "",
               attrs: str = "") -> str:
    step = _type_for(ctx, style)
    paras = _paragraphs_from(content)
    font = style.get("font")
    family = f"var(--font-{font.split('.', 1)[1]})" if font and font.startswith("token:font.") else "sans-serif"
    color = ctx.color(style.get("color")) or "#000"
    insets = style.get("insets", [14.4 * ctx.base_w / 1920, 7.2 * ctx.base_w / 1920] * 2)
    anchor = ANCHOR.get(style.get("anchor", "top"), "flex-start")
    css = [ctx.box_css(el["box"]), f"padding:{' '.join(ctx.cq(v) for v in (insets[1], insets[2], insets[3], insets[0]))}",
           f"justify-content:{anchor}", f"font-family:{family}", f"color:{color}"]
    if el.get("rotation"):
        css.append(f"transform:rotate({_n(el['rotation'])}deg)")
    if style.get("wrap") is False:
        css.append("white-space:nowrap")
    fit = style.get("autofit") == "shrink"
    scale = content.get("scale") if content else None
    if scale:
        css.append(f"--fs:{_n(scale)}")
    data = ""
    if fit and not scale:
        min_pt = step.get("minPt")
        min_scale = (min_pt / step["pt"]) if min_pt and step.get("pt") else 0.5
        data = f' data-fit="shrink" data-min-scale="{_n(min(min_scale, 1))}"'
        css.append("overflow:hidden")
    inner = []
    for i, p in enumerate(paras):
        inner.append(_paragraph(ctx, p, step, style, first=i == 0))
    body = "".join(inner)
    if style.get("columns", 1) > 1:
        body = f'<div class="cols" style="column-count:{style["columns"]};column-gap:{ctx.cq(28.8)}">{body}</div>'
    cls = f"el txt {extra_cls}".strip()
    return f'<div class="{cls}"{attrs}{data} style="{";".join(css)}">{body}</div>'


def _paragraph(ctx: Ctx, p: dict, step: dict, style: dict, first: bool) -> str:
    level = int(p.get("level", 1))
    lv = _level(step, level)
    base_pt = lv.get("pt", step.get("pt", 18))
    align = p.get("align") or style.get("align", "left")
    css = [f"text-align:{align}", f"font-size:{ctx.pt(base_pt)}"]
    lh = p.get("lineHeight", step.get("lineHeight"))
    css.append(f"line-height:{_n((lh or 1.0) * SINGLE_LINE)}")
    before = lv.get("spaceBefore", step.get("spaceBefore", 0)) if level > 1 else step.get("spaceBefore", 0)
    if p.get("spaceBefore") is not None:
        before = p["spaceBefore"]
    if before and not first:
        css.append(f"margin-top:{ctx.pt(before)}")
    after = p.get("spaceAfter", step.get("spaceAfter", 0))
    if after:
        css.append(f"margin-bottom:{ctx.pt(after)}")
    if step.get("weight"):
        css.append(f"font-weight:{step['weight']}")
    if step.get("italic"):
        css.append("font-style:italic")
    if step.get("caps") == "all":
        css.append("text-transform:uppercase")
    elif step.get("caps") == "small":
        css.append("font-variant:small-caps")
    if step.get("letterSpacing"):
        css.append(f"letter-spacing:{ctx.pt(step['letterSpacing'])}")
    indent = lv.get("indent", 0) * ctx.base_w
    hang = lv.get("hang", 0) * ctx.base_w
    bullet = p.get("bullet", lv.get("bullet"))
    if indent or hang:
        css.append(f"padding-left:{ctx.cq(indent)}")
    if hang:
        css.append(f"text-indent:-{ctx.cq(hang)}")
    runs_html = "".join(_run(ctx, r) for r in p.get("runs", []))
    bu = ""
    text = "".join(r.get("text", "") for r in p.get("runs", []))
    if bullet and text.strip() and not bullet.startswith("#"):
        width = ctx.cq(hang) if hang else "1em"
        bu = f'<span class="bu" style="width:{width}">{esc(bullet)}</span>'
    if not text:
        runs_html = "&#8203;"
    return f'<p style="{";".join(css)}">{bu}{runs_html}</p>'


def _run(ctx: Ctx, r: dict) -> str:
    text = esc(r.get("text", ""))
    css = []
    if r.get("pt"):
        size = r["pt"] * (0.67 if r.get("baseline") else 1)  # PowerPoint draws super/subscript at 2/3 size
        css.append(f"font-size:{ctx.pt(size, scaled=False)}")
    if r.get("bold") is not None:
        css.append(f"font-weight:{700 if r['bold'] else 400}")
    if r.get("italic") is not None:
        css.append(f"font-style:{'italic' if r['italic'] else 'normal'}")
    if r.get("underline"):
        css.append("text-decoration:underline")
    if r.get("color"):
        css.append(f"color:{ctx.color(r['color'])}")
    if r.get("caps") == "all":
        css.append("text-transform:uppercase")
    if r.get("letterSpacing"):
        css.append(f"letter-spacing:{ctx.pt(r['letterSpacing'], scaled=False)}")
    if r.get("font"):
        css.append(f"font-family:{font_stack({'family': r['font']})}")
    tag = "span"
    if r.get("baseline", 0) > 0:
        tag = "sup"
    elif r.get("baseline", 0) < 0:
        tag = "sub"
    if not css and tag == "span":
        return text
    return f'<{tag} style="{";".join(css)}">{text}</{tag}>'


# ---------------------------------------------------------------- fills, shapes

def _gradient_svg(ctx: Ctx, fill: dict, gid: str) -> str:
    ang = math.radians(fill.get("angle", 0))
    x2, y2 = 0.5 + 0.5 * math.cos(ang), 0.5 + 0.5 * math.sin(ang)
    x1, y1 = 1 - x2, 1 - y2
    stops = "".join(f'<stop offset="{_n(s["at"])}" stop-color="{ctx.hex(s["color"])}"/>' for s in fill.get("stops", []))
    if fill.get("kind") == "radial":
        return f'<radialGradient id="{gid}">{stops}</radialGradient>'
    return (f'<linearGradient id="{gid}" x1="{_n(x1)}" y1="{_n(y1)}" x2="{_n(x2)}" y2="{_n(y2)}">'
            f'{stops}</linearGradient>')


def css_background(ctx: Ctx, fill: Any) -> str:
    if fill is None:
        return ""
    if isinstance(fill, str):
        return f"background:{ctx.color(fill)}"
    kind = fill.get("kind")
    if kind in ("linear", "radial"):
        stops = ", ".join(f"{ctx.color(s['color'])} {_n(s['at'] * 100)}%" for s in fill.get("stops", []))
        if kind == "radial":
            return f"background:radial-gradient({stops})"
        return f"background:linear-gradient({_n(fill.get('angle', 0) + 90)}deg, {stops})"
    if kind == "image" and fill.get("asset"):
        uri = _asset_uri(ctx, fill["asset"])
        return f"background:url('{uri}') center/cover no-repeat" if uri else ""
    return ""


def _asset_uri(ctx: Ctx, aid: str) -> str | None:
    for a in ctx.ir.get("assets", []):
        if a["id"] == aid:
            uri = a["uri"]
            return ctx.asset_url + uri[len("assets/"):] if uri.startswith("assets/") else uri
    return None


def shape(ctx: Ctx, el: dict, idx: int) -> str:
    w, h = ctx.box_px(el["box"])
    geom = el.get("geom") or "rect"
    o = outline(geom, w, h)
    fill = el.get("fill")
    defs = ""
    if fill is None or (isinstance(fill, dict) and fill.get("kind") in ("none", "pattern")):
        fill_attr = "none"
    elif isinstance(fill, str):
        fill_attr = ctx.color(fill)
    elif fill.get("kind") in ("linear", "radial"):
        gid = f"g{idx}"
        defs = f"<defs>{_gradient_svg(ctx, fill, gid)}</defs>"
        fill_attr = f"url(#{gid})"
    elif fill.get("kind") == "image" and fill.get("asset"):
        pid = f"p{idx}"
        uri = esc(_asset_uri(ctx, fill["asset"]) or "")
        defs = (f'<defs><pattern id="{pid}" patternUnits="objectBoundingBox" width="1" height="1">'
                f'<image href="{uri}" width="{_n(w)}" height="{_n(h)}" preserveAspectRatio="xMidYMid slice"/>'
                f'</pattern></defs>')
        fill_attr = f"url(#{pid})"
    else:
        fill_attr = "none"
    line = el.get("line") or {}
    stroke = ""
    if line.get("color"):
        dash = {"dash": "4 3", "sysDash": "3 1", "dot": "1 1", "sysDot": "1 1", "lgDash": "8 3"}.get(line.get("dash", ""), "")
        width = line.get("width", 1)
        stroke = f";stroke:{ctx.color(line['color'])};stroke-width:{_n(width)}"
        if dash:
            stroke += f";stroke-dasharray:{' '.join(_n(float(d) * width) for d in dash.split())}"
    if o.kind == "line" and not stroke:
        return ""
    style = f"fill:{fill_attr}{stroke}"
    rot = f";transform:rotate({_n(el['rotation'])}deg)" if el.get("rotation") else ""
    svg = (f'<svg class="shape" style="{ctx.box_css(el["box"])}{rot}" viewBox="0 0 {_n(w)} {_n(h)}" '
           f'preserveAspectRatio="none" aria-hidden="true">{defs}{o.svg(w, h, f" style={json.dumps(style)}")}</svg>')
    out = svg
    if el.get("text") and el.get("textStyle"):
        out += text_block(ctx, el, el["textStyle"], {"text": el["text"]}, extra_cls="shape-text")
    return out


# ---------------------------------------------------------------- images

def duotone_filter(ctx: Ctx, fid: str, dark: str, light: str) -> str:
    d = [int(ctx.hex(dark)[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lt = [int(ctx.hex(light)[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    funcs = "".join(f'<feFunc{c} type="table" tableValues="{_n(a)} {_n(b)}"/>' for c, a, b in zip("RGB", d, lt))
    return (f'<filter id="{fid}" color-interpolation-filters="sRGB">'
            f'<feColorMatrix type="matrix" values="0.2126 0.7152 0.0722 0 0 0.2126 0.7152 0.0722 0 0 '
            f'0.2126 0.7152 0.0722 0 0 0 0 0 1 0"/><feComponentTransfer>{funcs}</feComponentTransfer></filter>')


def _rgba(ctx: Ctx, color: Any, alpha: float) -> str:
    h = ctx.hex(color)
    r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r},{g},{b},{_n(alpha)})"


def image(ctx: Ctx, el: dict, content: dict | None, style_ref: str | None, fit: str = "cover",
          attrs: str = "", hint: str = "") -> str:
    st = dict(ctx.token(style_ref, "imageStyle"))
    w, h = ctx.box_px(el["box"])
    outer = [ctx.box_css(el["box"])]
    frame: list[str] = []
    img: list[str] = []
    filters_outer: list[str] = []
    filters_img: list[str] = []
    overlay = ""
    mask = st.get("mask", {})
    preset = mask.get("preset")
    if preset in ("roundRect",):
        frame.append(f"border-radius:{ctx.cq(mask.get('radius', 0.16667) * min(w, h))}")
    elif preset == "ellipse":
        frame.append("border-radius:50%")
    elif preset and preset != "rect":
        o = outline(preset, w, h)
        if o.kind == "poly":
            frame.append(f"clip-path:{o.polygon_pct(w, h)}")
    border = st.get("border")
    if border and border.get("color"):
        bw = border.get("width", 1)
        if preset and preset not in ("rect", "roundRect", "ellipse"):
            o = outline(preset, w, h)
            overlay = (f'<svg class="shape" style="left:0;top:0;width:100%;height:100%" viewBox="0 0 {_n(w)} {_n(h)}" '
                       f'preserveAspectRatio="none">{o.svg(w, h, f" style=\"fill:none;stroke:{ctx.hex(border["color"])};stroke-width:{_n(bw)}\"")}</svg>')
        else:
            # PowerPoint centres the line on the edge: half inside, half outside.
            outer.append(f"--bw:{ctx.cq(bw)}")
            frame.append(f"outline:{ctx.cq(bw)} solid {ctx.color(border['color'])};outline-offset:calc(var(--bw) / -2)")
    sh = st.get("shadow")
    if sh:
        ang = math.radians(sh.get("angle", 0))
        dx, dy = sh.get("dist", 0) * math.cos(ang), sh.get("dist", 0) * math.sin(ang)
        col = _rgba(ctx, sh.get("color", "#000000"), sh.get("alpha", 1))
        if sh.get("kind") == "inner":
            frame.append(f"box-shadow:inset {ctx.cq(dx)} {ctx.cq(dy)} {ctx.cq(sh.get('blur', 0))} {col}")
        else:
            filters_outer.append(f"drop-shadow({ctx.cq(dx)} {ctx.cq(dy)} {ctx.cq(sh.get('blur', 0) / 2)} {col})")
    gl = st.get("glow")
    if gl:
        col = _rgba(ctx, gl.get("color", "#000000"), gl.get("alpha", 1))
        r = gl.get("radius", 0)
        filters_outer.append(f"drop-shadow(0 0 {ctx.cq(r / 2)} {col}) drop-shadow(0 0 {ctx.cq(r / 4)} {col})")
    se = st.get("softEdge")
    if se:
        r = ctx.cq(se.get("radius", 0))
        g = f"transparent, #000 {r}, #000 calc(100% - {r}), transparent"
        frame.append(f"-webkit-mask-image:linear-gradient(to right, {g}), linear-gradient(to bottom, {g});"
                     f"mask-image:linear-gradient(to right, {g}), linear-gradient(to bottom, {g});"
                     f"-webkit-mask-composite:source-in;mask-composite:intersect")
    rf = st.get("reflection")
    if rf:
        size = rf.get("size", 0.5)
        frame.append(f"-webkit-box-reflect:below {ctx.cq(rf.get('dist', 0))} linear-gradient(transparent "
                     f"{_n((1 - size) * 100)}%, rgba(255,255,255,{_n(rf.get('alpha', 0.5))}))")
    if "opacity" in st:
        img.append(f"opacity:{_n(st['opacity'])}")
    rc = st.get("recolor")
    if rc:
        if rc["kind"] == "grayscale":
            filters_img.append("grayscale(1)")
        elif rc["kind"] == "duotone" and rc.get("dark") and rc.get("light"):
            fid = "duo-" + (style_ref or "x").split(".", 1)[-1]
            ctx.filters[fid] = duotone_filter(ctx, fid, rc["dark"], rc["light"])
            filters_img.append(f"url(#{fid})")
        elif rc["kind"] == "wash":
            filters_img.append("grayscale(1) brightness(1.4) contrast(0.6)")
    if "brightness" in st:
        filters_img.append(f"brightness({_n(st['brightness'])})")
    if "contrast" in st:
        filters_img.append(f"contrast({_n(st['contrast'])})")
    transforms = []
    if st.get("rotation"):
        transforms.append(f"rotate({_n(st['rotation'])}deg)")
    if el.get("rotation"):
        transforms.append(f"rotate({_n(el['rotation'])}deg)")
    if st.get("flipH"):
        transforms.append("scaleX(-1)")
    if st.get("flipV"):
        transforms.append("scaleY(-1)")
    if transforms:
        outer.append(f"transform:{' '.join(transforms)}")
    if filters_outer:
        outer.append(f"filter:{' '.join(filters_outer)}")
    if filters_img:
        img.append(f"filter:{' '.join(filters_img)}")

    src = content.get("image") if content else None
    fit = st.get("fit", fit)
    if src and fit == "tile":
        frame.append(f"background:url('{esc(src)}') repeat;background-size:{ctx.cq(256)}")
        inner = ""
    elif src:
        crop = (content or {}).get("crop") or {}
        if crop:
            l, t, r_, b = (crop.get(k, 0) for k in ("l", "t", "r", "b"))
            cw, ch = max(1 - l - r_, 0.01), max(1 - t - b, 0.01)
            img.append(f"left:{_n(-l / cw * 100)}%;top:{_n(-t / ch * 100)}%;width:{_n(100 / cw)}%;height:{_n(100 / ch)}%")
        else:
            of = {"cover": "cover", "contain": "contain", "stretch": "fill"}.get(fit, "cover")
            img.append(f"left:0;top:0;width:100%;height:100%;object-fit:{of}")
        inner = f'<img alt="" src="{esc(src)}" style="{";".join(img)}">'
    elif ctx.mode == "preview":
        frame.append("background:repeating-linear-gradient(45deg,#e9edf4 0 1cqw,#dfe5ef 1cqw 2cqw)")
        inner = ""
    else:
        return ""
    return (f'<div class="el img {hint}"{attrs} style="{";".join(outer)}"><div class="frame" style="{";".join(frame)}">'
            f'{inner}</div>{overlay}</div>')


# ---------------------------------------------------------------- slots and the slide

def _placeholder_box(ctx: Ctx, el: dict, attrs: str, label: str, inner: str = "") -> str:
    if ctx.mode != "preview":
        return ""
    return (f'<div class="el hint"{attrs} style="{ctx.box_css(el["box"])}">'
            f'<span class="hint-label">{esc(label)}</span>{inner}</div>')


def slot(ctx: Ctx, el: dict, content: dict | None) -> str:
    role = el["role"]
    attrs = f' data-slot="{esc(el["id"])}" data-role="{esc(role)}"'
    if role == "image" or "image" in el:
        img = el.get("image", {})
        out = image(ctx, el, content, img.get("style"), img.get("fit", "cover"), attrs,
                    hint="hint" if ctx.mode == "preview" and not content else "")
        if ctx.mode == "preview" and not content and out:
            out = out.replace("</div></div>", f'</div><span class="hint-label">{esc(el["id"])}</span></div>', 1)
        if not out and ctx.mode != "preview":   # bare: keep an empty, invisible box to fill
            out = f'<div class="el img"{attrs} style="{ctx.box_css(el["box"])}"></div>'
        return out
    if "text" in el:
        if not content:
            if ctx.mode != "preview":           # bare: an empty, styled box ready to fill
                return text_block(ctx, el, el["text"], None, attrs=attrs)
            body = text_block(ctx, el, el["text"], None, attrs=attrs, extra_cls="hint")
            return body.replace("</div>", f'<span class="hint-label">{esc(el["id"])}</span></div>', 1) \
                if body.endswith("</div>") else body
        return text_block(ctx, el, el["text"], content, attrs=attrs)
    if content and content.get("html"):
        return f'<div class="el"{attrs} style="{ctx.box_css(el["box"])}">{content["html"]}</div>'
    if ctx.mode != "preview":
        return f'<div class="el"{attrs} style="{ctx.box_css(el["box"])}"></div>'
    return _placeholder_box(ctx, el, attrs, f"{el['id']} ({role})")


def render_slide(ir: dict, variant: dict, content: dict | None = None, *, mode: str = "preview",
                 asset_url: str = "assets/", ctx: Ctx | None = None) -> str:
    """One slide as an HTML fragment. Image-style filters it needs are collected in ctx.filters."""
    ctx = ctx or Ctx(ir, mode, asset_url)
    ctx.mode, ctx.asset_url = mode, asset_url
    content = content or {}
    parts: list[str] = []
    bg = (variant.get("background") or {}).get("fill")
    bg_css = css_background(ctx, bg)
    for i, el in enumerate(variant["elements"]):
        kind = el["kind"]
        if kind == "shape":
            parts.append(shape(ctx, el, i))
        elif kind == "asset":
            uri = _asset_uri(ctx, el["asset"])
            if uri:
                parts.append(image(ctx, el, {"image": uri}, el.get("style"), "stretch"))
        elif kind == "slot":
            parts.append(slot(ctx, el, content.get(el["id"])))
    return (f'<div class="pptt-slide" data-variant="{esc(variant["id"])}" style="{bg_css}">'
            + "".join(p for p in parts if p) + "</div>")


def svg_defs(ctx: Ctx) -> str:
    if not ctx.filters:
        return ""
    return ('<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>'
            + "".join(ctx.filters.values()) + "</defs></svg>")


def page(ir: dict, slides_html: list[str], ctx: Ctx, *, title: str = "", extra_css: str = "",
         body_css: str = "margin:0") -> str:
    return (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{esc(title or ir.get('name', ir['id']))}</title>"
        f"<style>{BASE_CSS}{tokens_css(ir)}{extra_css}</style></head>"
        f"<body style=\"{body_css}\">{svg_defs(ctx)}{''.join(slides_html)}"
        f"<script>{FIT_JS}</script></body></html>\n"
    )


def render_variant_page(ir: dict, variant: dict, content: dict | None = None, *, mode: str = "preview",
                        asset_url: str = "assets/") -> str:
    ctx = Ctx(ir, mode, asset_url)
    slide = render_slide(ir, variant, content, mode=mode, asset_url=asset_url, ctx=ctx)
    return page(ir, [slide], ctx, title=f"{ir.get('name', ir['id'])}: {variant.get('name', variant['id'])}")
