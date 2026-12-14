"""M6: content-fit learning — text layout, plans, placement, profiles, models, evaluation, fill."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from pptt import check, cli
from pptt.config import apply_overrides, load
from pptt.corpus import CANARIES, build
from pptt.extract.run import extract_new
from pptt.extract.writer import assemble_folder
from pptt.fit import model as M
from pptt.fit.content import content_from_profile, normalise, place, profile_of
from pptt.fit.plan import plan
from pptt.fit.run import evaluate, examples
from pptt.fit.score import FEATURES, PRIOR, Stats, TemplateFit, choose, envelope, envelope_distance


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    build(out, soffice=None, legacy=False)
    return out


def _extract(root: Path, corpus: Path, name: str, decks: list[str]) -> Path:
    d = root / "inbox" / "retain"
    d.mkdir(parents=True, exist_ok=True)
    for deck in decks:
        shutil.copy(corpus / deck, d / deck)
    out = extract_new(apply_overrides(load(root), "none"), name)
    assert out.status == "written"
    return out.folder


@pytest.fixture
def brand(tmp_repo, corpus) -> Path:
    return _extract(tmp_repo, corpus, "Brand", [f"brand-{i}.pptx" for i in range(1, 6)])


def _variant(ir: dict, vid: str) -> dict:
    return next(v for l in ir["layouts"] for v in l["variants"] if v["id"] == vid)


# ---------------------------------------------------------------- plans and placement

def test_plan_pairs_headings_with_bodies(brand):
    ir = assemble_folder(brand)
    p = plan(_variant(ir, "comparison"))
    assert p.title == "title" and len(p.blocks) == 2 and all(b.heading for b in p.blocks)
    p = plan(_variant(ir, "title-only-3-figures"))
    assert len(p.numbers) == 3 and not p.blocks


def test_placement_moves_merges_and_counts():
    variant = {"id": "v", "elements": [
        {"kind": "slot", "id": "title", "role": "title", "box": [0.05, 0.04, 0.9, 0.15], "text": {}},
        {"kind": "slot", "id": "body", "role": "body", "box": [0.05, 0.25, 0.9, 0.65], "text": {}},
        {"kind": "slot", "id": "image", "role": "image", "box": [0.6, 0.25, 0.3, 0.6], "image": {}}]}
    c = normalise({"title": "T", "blocks": [{"heading": "A", "points": ["a1"]}, {"heading": "B", "points": ["b1"]}],
                   "numbers": [{"value": "4", "label": "x"}]})
    pl = place(plan(variant), c)
    assert pl.slots["title"] == {"text": "T"}
    assert pl.slots["body"]["items"] == ["A", ["a1"], "B", ["b1"], "4 x"]   # merged, headings inlined, figure as text
    assert pl.moved == {"heading": 2, "merged_blocks": 1, "numbers": 1}
    assert pl.empty == {"image": 1} and pl.dropped == 0
    pl = place(plan(variant), normalise({"title": "T", "chart": {"series": []}}))
    assert pl.dropped == 1 and pl.empty["block"] == 1


def test_profiles_hold_counts_only_and_round_trip():
    c = normalise({"title": "Three word title", "points": ["one two", ["three four five"]],
                   "images": [{"src": "x.png", "aspect": 1.5}], "numbers": [{"value": "42%", "label": "a b"}]})
    p = profile_of(c)
    assert p == {"title": 3, "blocks": [{"items": [[2, 1], [3, 2]]}], "numbers": [{"value": 3, "label": 2}],
                 "images": [1.5]}
    assert profile_of(content_from_profile(p)) == p
    assert "two" not in json.dumps(p) and "42" not in json.dumps(p)


def test_envelope_distance():
    env = envelope([{"blocks": [{"items": [[2, 1]] * 3}]}, {"blocks": [{"items": [[3, 1]] * 4}]}])
    assert env["itemsPerBlock"] == [3, 4] and env["wordsPerItem"] == [2, 3]
    assert envelope_distance(env, {"blocks": [{"items": [[3, 1]] * 4}]}) == 0
    assert envelope_distance(env, {"blocks": [{"items": [[3, 1]] * 12}]}) > 0.5


# ---------------------------------------------------------------- models

def test_shared_model_stays_at_prior_without_data_and_keeps_signs():
    assert M.train_shared([]) == PRIOR
    import numpy as np
    # rows where the chosen candidate has an empty image slot: the weight may move but stays a penalty
    X = np.zeros((2, len(FEATURES)))
    X[0, FEATURES.index("empty_image")] = 1.0
    w = M.train_shared([(X, 0, ["a", "b"])] * 40)
    assert w["empty_image"] <= 0
    assert M.eligible({"a": 20, "b": 10}) and not M.eligible({"a": 28, "b": 2})


# ---------------------------------------------------------------- extraction, evaluation, choices

def test_extraction_writes_examples_and_models(brand, tmp_repo):
    items = examples(brand)
    assert len(items) == 25 and all(e["origin"] == "source" for e in items)
    blob = (brand / "fit" / "examples.json").read_text()
    assert "Brand Co." not in blob and not any(c in blob for c in CANARIES.values())
    assert (tmp_repo / "fit" / "shared" / "model.json").is_file()
    assert json.loads((brand / "fit" / "model.json").read_text())["bias"] == {}   # 25 < 30 examples
    ir = assemble_folder(brand)
    assert _variant(ir, "title-and-content")["envelope"]["itemsPerBlock"] == [3, 4]


def test_held_out_variant_choice_meets_the_bar(brand, tmp_repo, corpus):
    """PLAN M6: ≥ 80 % variant match on held-out slides, including a single-deck template; ≥ 95 % no overflow."""
    rep = evaluate(tmp_repo, "brand")
    assert rep.total == 25 and rep.accuracy >= 0.8 and rep.no_overflow_rate >= 0.95
    _extract(tmp_repo, corpus, "Basic", ["basic.pptx"])
    rep = evaluate(tmp_repo, "basic")
    assert rep.total >= 8 and rep.accuracy >= 0.8 and rep.no_overflow_rate >= 0.95


def test_choices_are_deterministic_and_sensible(brand):
    ir = assemble_folder(brand)
    tf = TemplateFit(ir)
    stats = Stats.of(examples(brand))
    cases = {
        "title-slide": {"title": "Quarterly review", "subtitle": "Operations, March 2026"},
        "title-and-content": {"title": "Delivered", "points": ["Billing migrated", "Support faster", "Two hires"]},
        "title-only-3-figures": {"title": "Numbers", "numbers": [{"value": "42%", "label": "growth"}] * 3},
        "title-only-4-figures": {"title": "Numbers", "numbers": [{"value": "42%", "label": "growth"}] * 4},
        "title-only-chart": {"title": "Revenue", "chart": {"labels": ["a"], "series": [{"values": [1]}]}},
        "comparison": {"title": "Options", "blocks": [{"heading": "Build", "points": ["Control"]},
                                                      {"heading": "Buy", "points": ["Fast"]}]},
    }
    for want, slide in cases.items():
        c = normalise(slide)
        first = choose(tf, c, stats).variant
        assert first == want, (want, first)
        assert choose(TemplateFit(ir), c, stats).variant == first
    forced = normalise({"title": "x", "variant": "title-only-chart"})
    assert choose(tf, forced, stats).variant == "title-only-chart"


def test_long_text_shrinks_but_does_not_overflow_when_it_can_fit(brand):
    ir = assemble_folder(brand)
    tf = TemplateFit(ir)
    c = normalise({"title": "Plan", "points": [" ".join(["word"] * 18)] * 7})
    ch = choose(tf, c, Stats.of(examples(brand)))
    assert ch.variant == "title-and-content"
    assert not ch.features["any_overflow"] and ch.features["shrink"] > 0


# ---------------------------------------------------------------- CLI: fill, choose, override, train, eval, check

def test_fill_and_override(brand, tmp_repo, capsys):
    from PIL import Image
    work = tmp_repo / "work"
    work.mkdir()
    Image.new("RGB", (1600, 1100), (90, 120, 160)).save(work / "photo.png")
    outline = {"slides": [
        {"title": "Quarterly review", "subtitle": "Operations"},
        {"title": "Office", "images": ["photo.png"], "text": "We moved in February to a larger space."},
        {"title": "Options", "blocks": [{"heading": "Build", "points": ["Control"]}, {"heading": "Buy", "points": ["Fast"]}]},
    ]}
    (work / "outline.json").write_text(json.dumps(outline))
    assert cli.main(["fill", "brand", str(work / "outline.json")]) == 0
    printed = capsys.readouterr().out
    assert "[title-slide]" in printed and "[title-only]" in printed and "[comparison]" in printed
    out = tmp_repo / "out" / "fill" / "brand"
    assert sorted(p.name for p in out.glob("slide-*.html")) == ["slide-01.html", "slide-02.html", "slide-03.html"]
    page = (out / "slide-02.html").read_text()
    assert 'src="media/01-photo.png"' in page and (out / "media" / "01-photo.png").is_file()
    assert "Quarterly review" in (out / "index.html").read_text()
    report = json.loads((out / "report.json").read_text())
    assert [s["variant"] for s in report["slides"]] == ["title-slide", "title-only", "comparison"]
    assert "Quarterly" not in json.dumps(report)                      # choices only, no content

    assert cli.main(["fit", "choose", "brand", str(work / "outline.json"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[2]["variant"] == "comparison"

    assert cli.main(["fit", "override", "brand", str(work / "outline.json"), "--slide", "3",
                     "--variant", "two-content"]) == 0
    over = json.loads((brand / "fit" / "overrides.json").read_text())["examples"]
    assert over == [{"variant": "two-content", "origin": "override",
                     "profile": {"title": 1, "blocks": [{"heading": 1, "items": [[1, 1]]}, {"heading": 1, "items": [[1, 1]]}]}}]
    assert cli.main(["fit", "override", "brand", str(work / "outline.json"), "--slide", "3", "--variant", "nope"]) == 1
    assert cli.main(["fit", "train"]) == 0
    assert "Shared model trained on 26 examples" in capsys.readouterr().out
    assert cli.main(["fit", "eval", "brand", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["examples"] == 26


def test_check_reports_content_fit(brand, tmp_repo):
    res = check.check_template(tmp_repo, "brand", fidelity=False)
    assert not res.errors and res.fit["examples"] == 25 and res.fit["accuracy"] >= 0.8
    (brand / "fit" / "examples.json").write_text(json.dumps({"template": "brand", "examples": [{"variant": "x"}]}))
    assert any("fit/examples.json" in e for e in check.check_template(tmp_repo, "brand", fidelity=False).errors)


# ---------------------------------------------------------------- text layout vs the browser

def _chromium():
    import importlib.util
    if importlib.util.find_spec("playwright") is None:
        return None
    from pptt.doctor import find_chromium
    return find_chromium()


@pytest.mark.skipif(not _chromium(), reason="needs Chromium")
def test_text_layout_matches_the_browser(brand):
    """The Python layout (used by fit scoring and the SVG exporter) agrees with Chromium on the
    height of the text and the shrink-to-fit scale."""
    from playwright.sync_api import sync_playwright
    from pptt.doctor import find_chromium
    from pptt.render import content as C
    from pptt.render import html as H
    from pptt.render.textlayout import Layouter, paragraphs_of
    ir = assemble_folder(brand)
    lay = Layouter(ir)
    checked = 0
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=find_chromium())
        page = b.new_page(viewport={"width": 1920, "height": 1200})
        for vid in ("title-and-content", "comparison", "title-only", "content-with-caption", "picture-with-caption"):
            v = _variant(ir, vid)
            content = C.sample(v, ir)
            for e in v["elements"]:
                if e["kind"] == "slot" and e["role"] == "body":
                    content[e["id"]] = {"items": [C._words(25), C._words(40), [C._words(12)], C._words(9)]}
            page.set_content(H.render_variant_page(ir, v, content, mode="bare"))
            page.wait_for_timeout(100)
            got = page.evaluate("""() => [...document.querySelectorAll('.txt[data-slot]')].map(e => {
                const k = [...e.children]; const h = k.length ? k[k.length-1].getBoundingClientRect().bottom
                - k[0].getBoundingClientRect().top : 0;
                return {id: e.dataset.slot, fs: parseFloat(e.style.getPropertyValue('--fs') || '1'), h: h,
                        w: document.querySelector('.pptt-slide').getBoundingClientRect().width}})""")
            for r in got:
                el = next(x for x in v["elements"] if x.get("id") == r["id"])
                blk = lay.layout(el, el["text"], paragraphs_of(content.get(r["id"])))
                k = 1920 / r["w"]
                assert abs(blk.scale - r["fs"]) < 0.03, (vid, r["id"], blk.scale, r["fs"])
                assert abs(blk.content_height - r["h"] * k) <= 3, (vid, r["id"], blk.content_height, r["h"] * k)
                checked += 1
        b.close()
    assert checked >= 15
