"""M1: single-deck extraction."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest

from pptt import cli, guards, schemas
from pptt.config import load
from pptt.corpus import CANARIES, build
from pptt.doctor import find_soffice
from pptt.extract.build import build_ir, rule_purpose, slide_shapes
from pptt.extract.deck import open_deck
from pptt.extract.writer import assemble_folder, write_split
from pptt.llm.providers.none import NoneProvider
from pptt.ooxml.strip import strip, strip_jpeg, strip_png

from conftest import REPO_ROOT, git

SOFFICE = find_soffice()


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    build(out, soffice=SOFFICE, legacy=bool(SOFFICE))
    return out


@pytest.fixture
def work(tmp_path):
    d = tmp_path / "work"
    d.mkdir()
    return d


def _deck(corpus: Path, work: Path, name: str):
    return open_deck(corpus / name, work, 1920)


def _rules_only(payload):
    return "other", {"method": "rules"}


# ---------------------------------------------------------------- effective font sizes

def _sizes(shape) -> list[float]:
    return [p.size_pt for p in shape.paragraphs]


def test_font_sizes_through_inheritance(corpus, work):
    """Hand-checked against the values the corpus deck sets at each level of the chain."""
    deck = _deck(corpus, work, "typography.pptx")

    s = slide_shapes(deck, 0)  # Title and Content: master title 40, body levels 24/20/18
    title, body = s[0], s[1]
    assert _sizes(title) == [40.0]
    assert _sizes(body) == [24.0, 20.0, 18.0, 24.0]

    s = slide_shapes(deck, 1)  # Title Only: the layout's lstStyle says 32 pt bold
    assert _sizes(s[0]) == [32.0]
    assert s[0].paragraphs[0].runs[0].bold is True

    s = slide_shapes(deck, 2)  # a run override and a shrunk body
    assert _sizes(s[0]) == [54.0]
    assert s[1].body.autofit == "shrink"
    assert s[1].body.font_scale == 0.625
    assert _sizes(s[1]) == [15.0]                       # 24 pt x 62.5 %
    assert s[1].levels[0].runs[0].size_pt == 24.0       # nominal size kept

    s = slide_shapes(deck, 3)  # text boxes: presentation default 18 pt, one 14 pt run
    box, box2 = s[1], s[2]
    assert box.body.autofit == "resize_shape"
    p1, p2, p3 = box.paragraphs
    assert p1.size_pt == 18.0
    assert p2.runs[0].size_pt == 14.0 and p2.runs[0].caps == "all" and p2.runs[0].letter_spacing_pt == 3.0
    assert p2.line_spacing == 1.5 and p2.space_before_pt == 12.0 and p2.space_after_pt == 6.0
    assert p2.align == "center"
    assert p3.runs[1].baseline == 0.3
    assert p3.runs[2].italic and p3.runs[2].bold
    assert box2.body.columns == 2 and box2.body.anchor == "middle"
    assert box2.body.insets_emu == (182880, 91440, 182880, 91440)


def test_default_office_sizes(corpus, work):
    deck = _deck(corpus, work, "basic.pptx")
    s = slide_shapes(deck, 1)  # Title and Content in the default template
    assert _sizes(s[0]) == [44.0]
    assert [lv.runs[0].size_pt for lv in s[1].levels] == [32.0, 28.0, 24.0]


def test_type_tokens(corpus, work):
    ir, _, _ = build_ir(_deck(corpus, work, "typography.pptx"), "t", "T", "src-1", _rules_only)
    types = ir["tokens"]["type"]
    assert types["title"]["pt"] == 40.0
    body = types["body"]
    assert body["pt"] == 24.0 and body["minPt"] == 15.0          # nominal 24, shrinks to 15
    assert [lv["pt"] for lv in body["levels"]] == [24.0, 20.0, 18.0]
    assert any(t["pt"] == 32.0 and t.get("weight") == 700 for t in types.values())
    slots = [e for l in ir["layouts"] for v in l["variants"] for e in v["elements"] if e["kind"] == "slot"]
    for e in slots:
        if "text" in e:
            assert e["text"]["type"].removeprefix("token:type.") in types


# ---------------------------------------------------------------- image styles

def test_image_styles(corpus, work):
    ir, _, _ = build_ir(_deck(corpus, work, "image-styles.pptx"), "i", "I", "src-1", _rules_only)
    styles = ir["tokens"]["imageStyle"]
    assert styles["rounded"]["mask"] == {"preset": "roundRect", "radius": 0.12}
    assert styles["circle"]["mask"] == {"preset": "ellipse"}
    assert styles["border"]["border"] == {"width": 12.0, "color": "#FFFFFF"}   # 6 pt at 1920 px wide
    assert styles["shadow"]["shadow"]["kind"] == "outer" and styles["shadow"]["shadow"]["alpha"] == 0.4
    assert styles["glow"]["glow"]["radius"] == 16.0
    assert styles["soft"]["softEdge"]["radius"] == 20.0
    assert styles["reflection"]["reflection"]["size"] == 0.55
    assert styles["faded"]["opacity"] == 0.5
    assert styles["grayscale"]["recolor"] == {"kind": "grayscale"}
    assert styles["duotone"]["recolor"]["kind"] == "duotone"
    assert styles["adjusted"] == {"brightness": 1.2, "contrast": 0.9}
    assert styles["rotated"] == {"rotation": 15.0, "flipH": True}
    assert styles["tiled"] == {"fit": "tile"}
    combo = styles["rounded-border-shadow"]
    assert set(combo) == {"mask", "border", "shadow"}
    assert styles["hexagon"]["mask"]["preset"] == "hexagon"
    used = {e["image"].get("style") for l in ir["layouts"] for v in l["variants"] for e in v["elements"]
            if e.get("role") == "image"}
    assert {f"token:imageStyle.{k}" for k in styles} <= used


def test_crop_captured(corpus, work):
    deck = _deck(corpus, work, "image-styles.pptx")
    crops = [s.image["crop"] for n in range(deck.slide_count) for s in slide_shapes(deck, n)
             if s.image and s.image.get("crop")]
    assert crops and all(0 < max(c.values()) < 1 for c in crops)


# ---------------------------------------------------------------- the whole IR

@pytest.mark.parametrize("name", ["basic.pptx", "typography.pptx", "image-styles.pptx", "aspect-4x3.pptx",
                                  "canary-reference.pptx", "legacy.ppt"])
def test_ir_validates_for_corpus(corpus, work, name):
    if name.endswith(".ppt") and not SOFFICE:
        pytest.skip("LibreOffice not installed")
    ir, _, waiting = build_ir(_deck(corpus, work, name), "t", "T", "src-1", _rules_only)
    assert waiting == []
    assert schemas.errors(REPO_ROOT / "schema", "template-ir", ir) == []
    assert all(l["variants"] for l in ir["layouts"])
    used = [v for l in ir["layouts"] for v in l["variants"] if v["evidence"]]
    assert sum(v["evidence"] for v in used) == len(open_deck(corpus / name, work, 1920).prs.slides)


def test_canvas_and_boxes(corpus, work):
    ir, _, _ = build_ir(_deck(corpus, work, "aspect-4x3.pptx"), "t", "T", "src-1", _rules_only)
    assert ir["canvas"] == {"aspect": "4:3", "baseWidthPx": 1920, "baseHeightPx": 1440, "widthPt": 720.0}
    for l in ir["layouts"]:
        for v in l["variants"]:
            for e in v["elements"]:
                x, y, w, h = e["box"]
                assert w > 0 and h > 0, (l["id"], e)


def test_split_and_assemble_roundtrip(corpus, work, tmp_path):
    ir, _, _ = build_ir(_deck(corpus, work, "basic.pptx"), "t", "T", "src-1", _rules_only)
    write_split(tmp_path / "t", ir)
    assert assemble_folder(tmp_path / "t") == json.loads(json.dumps(ir))


def test_purpose_rules():
    v = {"elements": [{"kind": "slot", "role": "title"}, {"kind": "slot", "role": "chart"}]}
    assert rule_purpose("Title Slide", v) == "title"
    assert rule_purpose("Comparison", v) == "comparison"
    assert rule_purpose("Custom 7", v) == "chart"
    assert rule_purpose("Custom 7", {"elements": [{"kind": "slot", "role": "body"}] * 4}) is None


# ---------------------------------------------------------------- stripping

def _blob(path: Path) -> bytes:
    with zipfile.ZipFile(path) as z:
        return b"\n".join(z.read(n) for n in z.namelist())


def test_strip_removes_notes_comments_properties(corpus, tmp_path):
    out = tmp_path / "s.pptx"
    res = strip(corpus / "canary-reference.pptx", out)
    assert set(res.stripped) == {"notes", "comments", "properties"}
    assert res.hidden_slides == [5]
    blob = _blob(out)
    for kind in ("notes", "prop_title", "prop_author", "prop_keywords", "prop_comments", "app_company",
                 "custom_prop", "comment", "comment_author", "exif"):
        assert CANARIES[kind].encode() not in blob, kind
    assert CANARIES["text"].encode() in blob  # slide content stays: the deck is retained
    from pptx import Presentation
    prs = Presentation(out)
    assert not any(s.has_notes_slide for s in prs.slides)


def test_strip_can_keep_things(corpus, tmp_path):
    out = tmp_path / "s.pptx"
    res = strip(corpus / "canary-reference.pptx", out, notes=False, comments=False, properties=False)
    assert res.stripped == []
    assert CANARIES["notes"].encode() in _blob(out)


def test_image_metadata_stripping_is_lossless():
    from io import BytesIO
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
    im = Image.new("RGB", (8, 8), (10, 20, 30))
    exif = Image.Exif()
    exif[0x010E] = "secret description"
    buf = BytesIO()
    im.save(buf, "JPEG", exif=exif.tobytes())
    jpg = buf.getvalue()
    clean = strip_jpeg(jpg)
    assert b"secret description" in jpg and b"secret description" not in clean
    assert Image.open(BytesIO(clean)).tobytes() == Image.open(BytesIO(jpg)).tobytes()
    info = PngInfo()
    info.add_text("Comment", "secret note")
    buf = BytesIO()
    im.save(buf, "PNG", pnginfo=info)
    png = buf.getvalue()
    assert b"secret note" not in strip_png(png)
    assert Image.open(BytesIO(strip_png(png))).tobytes() == im.tobytes()


# ---------------------------------------------------------------- `pptt extract`

def _waiting(root: Path, name: str, corpus: Path, mode: str = "retain") -> None:
    d = root / "inbox" / mode
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy(corpus / name, d / name)


def test_extract_cli_writes_template(tmp_repo, corpus, capsys):
    _waiting(tmp_repo, "canary-reference.pptx", corpus)
    rc = cli.main(["--llm-provider", "none", "extract", "--new", "Canary Brand"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    folder = tmp_repo / "templates" / "canary-brand"
    ir = assemble_folder(folder)
    assert schemas.errors(tmp_repo / "schema", "template-ir", ir) == []
    sources = json.loads((folder / "sources.json").read_text())
    assert schemas.errors(tmp_repo / "schema", "sources", sources) == []
    src = sources["sources"][0]
    stored = tmp_repo / src["path"]
    assert stored.is_file() and src["hiddenSlides"] == [5]
    assert set(src["stripped"]) == {"notes", "comments", "properties"}
    from pptt.privacy import sha256
    assert sha256(stored.read_bytes()) == src["sha256"]
    assert CANARIES["notes"].encode() not in _blob(stored)
    assert not (tmp_repo / "inbox" / "retain" / "canary-reference.pptx").exists()
    assert (folder / "CHANGELOG.md").read_text().startswith("# Canary Brand")
    # Nothing from notes or properties reached the template files either.
    text = "\n".join(p.read_text() for p in folder.rglob("*.json"))
    for kind in ("notes", "prop_title", "prop_author", "comment", "custom_prop", "app_company"):
        assert CANARIES[kind] not in text, kind


def test_extract_refuses_existing_and_reference(tmp_repo, corpus, capsys):
    (tmp_repo / "templates" / "taken").mkdir(parents=True)
    _waiting(tmp_repo, "basic.pptx", corpus)
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Taken"]) == 1
    _waiting(tmp_repo, "typography.pptx", corpus, mode="reference")
    # reference-only decks need a cloud session (CLAUDE_CODE_REMOTE is cleared by the fixture)
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Ref", "--deck", "typography.pptx"]) == 2
    assert "cloud session" in capsys.readouterr().err
    assert (tmp_repo / "inbox" / "reference" / "typography.pptx").exists()


def test_extract_chooses_decks(tmp_repo, corpus, capsys):
    _waiting(tmp_repo, "basic.pptx", corpus)
    _waiting(tmp_repo, "typography.pptx", corpus)
    assert cli.main(["--llm-provider", "none", "extract", "--new", "X", "--deck", "typography.pptx"]) == 0
    assert (tmp_repo / "inbox" / "retain" / "basic.pptx").exists()          # not chosen: still waiting
    assert not (tmp_repo / "inbox" / "retain" / "typography.pptx").exists()
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Y", "--deck", "nope.pptx"]) == 1


def test_extract_host_llm_pending_then_answered(tmp_repo, corpus, capsys):
    """basic.pptx has a Blank-layout slide no rule can label: the host LLM is asked."""
    _waiting(tmp_repo, "basic.pptx", corpus)
    assert cli.main(["extract", "--new", "Basic"]) == 3
    assert not (tmp_repo / "templates" / "basic").exists()
    assert (tmp_repo / "inbox" / "retain" / "basic.pptx").exists()
    capsys.readouterr()
    assert cli.main(["llm", "pending", "--json"]) == 0
    pending = json.loads(capsys.readouterr().out)
    tasks = sorted(t["task"] for t in pending)
    # one layout to label; variants of layouts with several get names
    assert tasks.count("label_purpose") == 1 and set(tasks) == {"label_purpose", "name_layout"}
    payload = json.dumps(pending)
    for word in ("Step 1", "Quarterly review"):  # content never reaches the LLM tasks
        assert word not in payload
    for n, t in enumerate(pending):
        if t["task"] == "label_purpose":
            answer = {"purpose": "process", "confidence": 0.8, "reason": "four boxes in a row"}
        else:
            answer = {"name": f"Named by LLM {n}", "id": f"llm-{n}"}
        assert cli.main(["llm", "answer", t["id"], json.dumps(answer)]) == 0
    assert cli.main(["extract", "--new", "Basic"]) == 0
    ir = assemble_folder(tmp_repo / "templates" / "basic")
    blank = next(l for l in ir["layouts"] if l["id"] == "blank")
    assert blank["purpose"] == "process" and blank["labelledBy"]["method"] == "llm"
    named = [v for l in ir["layouts"] for v in l["variants"] if v["name"].startswith("Named by LLM")]
    assert named and all(v["id"].startswith(l["id"]) for l in ir["layouts"] for v in l["variants"] if v in named)
    sources = json.loads((tmp_repo / "templates" / "basic" / "sources.json").read_text())
    assert sources["sources"][0]["llm"]["provider"] == "host"


def test_extract_legacy_ppt(tmp_repo, corpus):
    if not SOFFICE:
        pytest.skip("LibreOffice not installed")
    _waiting(tmp_repo, "legacy.ppt", corpus)
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Legacy"]) == 0
    src = json.loads((tmp_repo / "templates" / "legacy" / "sources.json").read_text())["sources"][0]
    assert src["filename"] == "legacy.pptx"


# ---------------------------------------------------------------- guard

def test_guard_validates_assembled_template(tmp_repo, corpus):
    _waiting(tmp_repo, "typography.pptx", corpus)
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Typo"]) == 0
    folder = tmp_repo / "templates" / "typo"
    git(tmp_repo, "add", "templates")
    assert [f for f in guards.check(tmp_repo, "precommit") if f.path.startswith("templates/")] == []
    # Break one variant file: the template as a whole no longer validates.
    variant = next(folder.glob("layouts/title-only/title-only.json"))
    doc = json.loads(variant.read_text())
    doc["elements"][0]["box"] = [0, 0, 1]
    variant.write_text(json.dumps(doc))
    git(tmp_repo, "add", "templates")
    found = [str(f) for f in guards.check(tmp_repo, "precommit")]
    assert any("assembled template" in f for f in found), found
    # And a missing variant file is reported rather than crashing.
    variant.unlink()
    git(tmp_repo, "add", "-A", "templates")
    found = [str(f) for f in guards.check(tmp_repo, "ci")]
    assert any("missing" in f for f in found), found


def test_config_still_loads(tmp_repo):
    assert load(tmp_repo).strip_notes is True
    assert NoneProvider  # imported for the CLI path
