"""M2: HTML exporter and `pptt check`."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from pptt import check, cli
from pptt.corpus import build
from pptt.doctor import find_soffice
from pptt.extract.build import build_ir
from pptt.extract.deck import open_deck
from pptt.render.content import sample
from pptt.render.geometry import outline
from pptt.render.html import Ctx, render_slide, render_variant_page, tokens_css

SOFFICE = find_soffice()


def _browser_available() -> bool:
    try:
        from pptt.render.shots import Browser, RenderUnavailable
        try:
            Browser().close()
            return True
        except RenderUnavailable:
            return False
    except ImportError:
        return False


NEEDS_RENDER = pytest.mark.skipif(not (SOFFICE and _browser_available()),
                                  reason="needs LibreOffice and Chromium")


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    build(out, soffice=SOFFICE, legacy=False)
    return out


def _ir(corpus: Path, tmp_path: Path, name: str) -> dict:
    deck = open_deck(corpus / name, tmp_path, 1920)
    ir, _, _ = build_ir(deck, "t", "T", "src-1", lambda p: ("other", {"method": "rules"}))
    return ir


def _variants(ir):
    return [(l, v) for l in ir["layouts"] for v in l["variants"]]


def test_every_variant_renders_with_its_slots(corpus, tmp_path):
    for name in ("basic.pptx", "brand-1.pptx", "image-styles.pptx", "typography.pptx"):
        ir = _ir(corpus, tmp_path, name)
        for _, v in _variants(ir):
            page = render_variant_page(ir, v, sample(v, ir))
            for el in v["elements"]:
                if el["kind"] == "slot":
                    assert f'data-slot="{el["id"]}"' in page, (name, v["id"], el["id"])
            assert page.startswith("<!doctype html>") and page.rstrip().endswith("</html>")


def test_tokens_css(corpus, tmp_path):
    ir = _ir(corpus, tmp_path, "brand-1.pptx")
    css = tokens_css(ir)
    assert "--color-accent1:#0B3D91;" in css
    assert '--font-heading:"Cambria", "Caladea"' in css
    assert "--aspect:16/9;" in css


def test_sizes_are_relative_to_the_slide(corpus, tmp_path):
    ir = _ir(corpus, tmp_path, "typography.pptx")
    v = next(v for l, v in _variants(ir) if l["id"] == "title-and-content")
    html = render_slide(ir, v, {"title": {"text": "Hello"}})
    # 40 pt on a 960 pt wide slide = 4.1667 % of the width.
    assert "font-size:calc(4.1667cqw * var(--fs, 1))" in html


def test_image_style_css(corpus, tmp_path):
    ir = _ir(corpus, tmp_path, "image-styles.pptx")
    ctx = Ctx(ir, "bare")
    pages = "".join(render_slide(ir, v, sample(v, ir), mode="bare", ctx=ctx) for _, v in _variants(ir))
    assert "border-radius:50%" in pages                  # ellipse mask
    assert re.search(r"border-radius:[\d.]+cqw", pages)    # rounded rectangle
    assert "drop-shadow(" in pages                         # shadow and glow
    assert "mask-composite:intersect" in pages             # soft edges
    assert "-webkit-box-reflect:below" in pages            # reflection
    assert "opacity:0.5" in pages and "grayscale(1)" in pages
    assert "brightness(1.2)" in pages and "contrast(0.9)" in pages
    assert "rotate(15deg) scaleX(-1)" in pages
    assert "clip-path:polygon(" in pages                   # hexagon
    assert any(k.startswith("duo-") for k in ctx.filters)  # duotone SVG filter


def test_empty_preview_shows_hints_bare_keeps_empty_slots(corpus, tmp_path):
    ir = _ir(corpus, tmp_path, "basic.pptx")
    v = next(v for l, v in _variants(ir) if l["id"] == "title-and-content")
    assert "hint-label" in render_slide(ir, v, None, mode="preview")
    bare = render_slide(ir, v, None, mode="bare")
    assert "hint" not in bare and 'data-slot="title"' in bare
    assert re.search(r'data-slot="title"[^>]*></div>', bare)   # empty, ready to fill


def test_text_is_escaped(corpus, tmp_path):
    ir = _ir(corpus, tmp_path, "basic.pptx")
    v = next(v for l, v in _variants(ir) if l["id"] == "title-and-content")
    html = render_slide(ir, v, {"title": {"text": "<script>alert(1)</script>"}})
    assert "<script>alert" not in html and "&lt;script&gt;" in html


def test_geometry():
    assert outline("rect", 100, 50).kind == "rect"
    hexagon = outline("hexagon", 200, 100)
    assert hexagon.kind == "poly" and len(hexagon.points) == 6
    assert outline("cloud", 10, 10).exact is False
    assert hexagon.polygon_pct(200, 100).startswith("polygon(12.5% 0%")


# ---------------------------------------------------------------- pptt check (needs LibreOffice + Chromium)

def _template(root: Path, corpus: Path, deck: str) -> str:
    d = root / "inbox" / "retain"
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy(corpus / deck, d / deck)
    assert cli.main(["--llm-provider", "none", "extract", "--new", Path(deck).stem]) == 0
    return Path(deck).stem


@NEEDS_RENDER
def test_check_meets_fidelity_bar(tmp_repo, corpus):
    """M2 done-when: SSIM >= 0.90 on empty layouts; the image-style deck matches."""
    for deck in ("brand-1.pptx", "image-styles.pptx"):
        slug = _template(tmp_repo, corpus, deck)
        (res,) = check.run(tmp_repo, [slug])
        assert res.ok, res.errors
        assert res.empty_layouts and min(res.empty_layouts.values()) >= check.EMPTY_LAYOUT_MIN
        styled = [s["ssim"] for s in res.slides if "note" not in s]
        assert styled and min(styled) >= check.FILLED_SLIDE_WARN, res.slides
        assert (res.out_dir / "report.md").exists()


@NEEDS_RENDER
def test_check_previews_regression(tmp_repo, corpus):
    slug = _template(tmp_repo, corpus, "basic.pptx")
    (res,) = check.run(tmp_repo, [slug], update_previews=True, fidelity=False)
    previews = list((tmp_repo / "templates" / slug / "previews").rglob("*.png"))
    assert len(previews) == res.variants
    (res,) = check.run(tmp_repo, [slug], fidelity=False)
    assert res.ok and all(v is not None and v >= check.PREVIEW_MIN for v in res.previews.values())
    # A changed template shows up as a changed preview.
    tpl = tmp_repo / "templates" / slug / "template.json"
    doc = json.loads(tpl.read_text())
    doc["tokens"]["color"]["dk1"] = "#FF0000"
    tpl.write_text(json.dumps(doc))
    (res,) = check.run(tmp_repo, [slug], fidelity=False)
    assert any("changed" in w for w in res.warnings)


def test_check_reports_invalid_template(tmp_repo):
    folder = tmp_repo / "templates" / "broken"
    folder.mkdir(parents=True)
    (folder / "template.json").write_text('{"id": "broken", "layoutOrder": ["x"]}')
    (res,) = check.run(tmp_repo, ["broken"])
    assert not res.ok and "missing" in res.errors[0]
    assert cli.main(["check", "broken"]) == cli.EXIT_FAIL
