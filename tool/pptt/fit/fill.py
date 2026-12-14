"""`pptt fill`: structured content → a variant per slide → rendered slides in out/.

The outline is JSON: {"slides": [<slide content>, …]} (or just the list), in the shape described in
`fit.content`. Image paths are relative to the outline file. Output, in a git-ignored folder:

    out/fill/<slug>/index.html          every slide, one after another (print: one per page)
    out/fill/<slug>/slide-01.html …     one file per slide
    out/fill/<slug>/report.json         chosen variants, reasons and alternatives (no text)
    out/fill/<slug>/assets/, media/     template assets and the outline's images
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from pptt import repo
from pptt.fit.run import FitError, choose_for
from pptt.render import html as H

NAV_JS = """
document.addEventListener('keydown',function(e){var s=[...document.querySelectorAll('.pptt-slide')];
if(!s.length)return;var y=window.scrollY,i=s.findIndex(function(x){return x.offsetTop>y+5});
if(e.key==='ArrowDown'||e.key==='PageDown'||e.key===' '){e.preventDefault();(s[i<0?s.length-1:i]).scrollIntoView();}
if(e.key==='ArrowUp'||e.key==='PageUp'){e.preventDefault();var j=(i<0?s.length:i)-2;s[Math.max(0,j)].scrollIntoView();}});
"""


@dataclass
class Filled:
    folder: Path
    slides: list[dict] = field(default_factory=list)      # report rows
    files: list[Path] = field(default_factory=list)


def read_outline(path: Path) -> list[dict]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise FitError(f"{path.name}: not readable JSON ({e})") from e
    slides = doc.get("slides") if isinstance(doc, dict) else doc
    if not isinstance(slides, list) or not all(isinstance(s, dict) for s in slides):
        raise FitError(f"{path.name}: expected {{\"slides\": [{{…}}, …]}}")
    return slides


def _images(slides: list[dict], base: Path, media: Path) -> None:
    """Copy local images next to the output and note their aspect ratios."""
    n = 0
    for s in slides:
        imgs = s.get("images") or ([s.pop("image")] if s.get("image") else [])
        fixed = []
        for im in imgs:
            im = {"src": im} if isinstance(im, str) else dict(im)
            src = im.get("src") or ""
            if src and not src.startswith(("http://", "https://", "data:")):
                p = (base / src).resolve()
                if not p.is_file():
                    raise FitError(f"image not found: {src}")
                n += 1
                media.mkdir(parents=True, exist_ok=True)
                dest = media / f"{n:02d}-{p.name}"
                shutil.copyfile(p, dest)
                im["src"] = f"media/{dest.name}"
                if not im.get("aspect"):
                    try:
                        with Image.open(p) as img:
                            im["aspect"] = round(img.width / img.height, 3)
                    except OSError:
                        pass
            fixed.append(im)
        if fixed:
            s["images"] = fixed


def fill(root: Path, slug: str, outline: Path, out: Path | None = None) -> Filled:
    slides = read_outline(outline)
    folder = out or (root / "out" / "fill" / slug)
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    _images(slides, outline.parent, folder / "media")
    tf, stats, chosen = choose_for(root, slug, slides)
    tdir = repo.templates_dir(root) / slug
    if (tdir / "assets").is_dir():
        shutil.copytree(tdir / "assets", folder / "assets")
    ir = tf.ir
    res = Filled(folder)
    deck_ctx = H.Ctx(ir, "bare", "assets/")
    deck: list[str] = []
    for n, (content, ch) in enumerate(chosen, start=1):
        cand = tf.candidates[tf.index(ch.variant)]
        slide_ctx = H.Ctx(ir, "bare", "assets/")
        one = H.render_slide(ir, cand.variant, ch.placement.slots, mode="bare", ctx=slide_ctx)
        page = H.page(ir, [one], slide_ctx, title=f"{ir.get('name', slug)} — slide {n}")
        p = folder / f"slide-{n:02d}.html"
        p.write_text(page, encoding="utf-8")
        res.files.append(p)
        deck.append(H.render_slide(ir, cand.variant, ch.placement.slots, mode="bare", ctx=deck_ctx))
        res.slides.append({
            "slide": n, "variant": ch.variant, "layout": ch.layout, "variantName": cand.variant.get("name", ch.variant),
            "forced": bool(content.get("variant")), "reasons": ch.reasons(stats),
            "alternatives": [{"variant": v, "score": u} for v, u in ch.alternatives],
            "score": ch.utility, "fit": ch.fit,
        })
    index = H.page(ir, deck, deck_ctx, title=ir.get("name", slug),
                   extra_css=".pptt-slide{margin:0 auto 2vw;box-shadow:0 1px 6px rgba(0,0,0,.25)}"
                             "@media print{.pptt-slide{margin:0;box-shadow:none}}",
                   body_css="margin:0;padding:2vw;background:#e9ebef")
    index = index.replace("</body>", f"<script>{NAV_JS}</script></body>")
    (folder / "index.html").write_text(index, encoding="utf-8")
    (folder / "report.json").write_text(json.dumps({"template": slug, "slides": res.slides}, indent=2) + "\n",
                                        encoding="utf-8")
    res.files += [folder / "index.html", folder / "report.json"]
    return res
