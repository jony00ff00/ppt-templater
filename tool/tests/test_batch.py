"""M4: one template from several decks."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from pptt import cli
from pptt.corpus import build
from pptt.extract.build import describe_variant, keys_match
from pptt.extract.writer import assemble_folder


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    build(out, soffice=None, legacy=False)
    return out


def _add(root: Path, corpus: Path, name: str, as_name: str | None = None) -> Path:
    d = root / "inbox" / "retain"
    d.mkdir(parents=True, exist_ok=True)
    dest = d / (as_name or name)
    shutil.copy(corpus / name, dest)
    return dest


def _sig(v: dict) -> tuple:
    return tuple((e["kind"], e.get("role"), tuple(e["box"])) for e in v["elements"])


def test_five_brand_decks_make_one_template_without_duplicates(tmp_repo, corpus, capsys):
    """M4 done-when: 5 decks from one brand → one template with no duplicate variants."""
    for i in range(1, 6):
        _add(tmp_repo, corpus, f"brand-{i}.pptx")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Brand"]) == 0
    assert "from 5 decks" in capsys.readouterr().out
    folder = tmp_repo / "templates" / "brand"
    ir = assemble_folder(folder)

    # one set of layouts (the shared master's), not five
    assert len(ir["layouts"]) == 11
    assert len({l["id"] for l in ir["layouts"]}) == 11

    variants = [v for l in ir["layouts"] for v in l["variants"]]
    pairs = [(a["id"], b["id"]) for i, a in enumerate(variants) for b in variants[i + 1:] if keys_match(_sig(a), _sig(b))]
    assert not pairs, f"duplicate variants: {pairs}"

    sources = json.loads((folder / "sources.json").read_text())["sources"]
    assert [s["id"] for s in sources] == [f"src-{i}" for i in range(1, 6)]
    total = sum(s["slides"] for s in sources)
    assert sum(v.get("evidence", 0) for v in variants) == total           # every slide lands in one variant

    # shared variants record every deck they were seen in
    title = next(l for l in ir["layouts"] if l["id"] == "title-slide")["variants"][0]
    assert title["sources"] == [f"src-{i}" for i in range(1, 6)]
    # brand-5's picture is nudged by 2000 EMU: same variant as the others' pictures
    pic = [v for v in variants if any(e.get("role") == "image" for e in v["elements"] if e["kind"] == "slot")
           and v.get("evidence")]
    assert len(pic) == 1 and "src-5" in pic[0]["sources"]

    # variants of one layout get structural names and ids
    names = [v["name"] for l in ir["layouts"] for v in l["variants"] if len(l["variants"]) > 1]
    assert names and len(set(names)) == len(names) and all(": " in n for n in names)

    for i in range(1, 6):
        assert (tmp_repo / "sources" / "brand" / f"brand-{i}.pptx").exists()
        assert not (tmp_repo / "inbox" / "retain" / f"brand-{i}.pptx").exists()
    log = (folder / "CHANGELOG.md").read_text()
    assert "5 decks" in log and "`brand-5.pptx`" in log


def test_duplicate_deck_is_skipped(tmp_repo, corpus, capsys):
    _add(tmp_repo, corpus, "brand-1.pptx")
    _add(tmp_repo, corpus, "brand-1.pptx", "brand-1-copy.pptx")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Dup"]) == 0
    out = capsys.readouterr().out
    assert "duplicate" in out
    sources = json.loads((tmp_repo / "templates" / "dup" / "sources.json").read_text())["sources"]
    assert len(sources) == 1
    assert not list((tmp_repo / "inbox" / "retain").iterdir())   # both handled


def test_decks_must_share_a_slide_size(tmp_repo, corpus, capsys):
    a = _add(tmp_repo, corpus, "brand-1.pptx")
    b = _add(tmp_repo, corpus, "aspect-4x3.pptx")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Mixed"]) == 1
    assert "same slide size" in capsys.readouterr().err
    assert not (tmp_repo / "templates" / "mixed").exists()
    assert a.exists() and b.exists()


def test_keys_match_tolerance():
    a = ("slot", "image", (0.1, 0.2, 0.3, 0.4), None)
    assert keys_match(a, ("slot", "image", (0.105, 0.2, 0.3, 0.4), None))
    assert not keys_match(a, ("slot", "image", (0.13, 0.2, 0.3, 0.4), None))
    assert not keys_match(a, ("slot", "body", (0.1, 0.2, 0.3, 0.4), None))
    assert not keys_match((a,), (a, a))


def test_describe_variant():
    def slot(role, optional=False):
        return {"kind": "slot", "id": role, "role": role, "box": [0, 0, 1, 1], **({"optional": True} if optional else {})}
    v = {"elements": [slot("title"), slot("number"), slot("number"), slot("number"), slot("footer", True)]}
    assert describe_variant(v) == "3 figures"
    assert describe_variant({"elements": [slot("title")]}) == "title only"
    assert describe_variant({"elements": [slot("title"), slot("body"), slot("image")]}) == "text block, image"


def test_summary_for_the_pull_request(tmp_repo, corpus, capsys):
    for i in (1, 2):
        _add(tmp_repo, corpus, f"brand-{i}.pptx")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Brand"]) == 0
    capsys.readouterr()
    assert cli.main(["summary", "brand"]) == 0
    md = capsys.readouterr().out
    assert md.startswith("## New template: Brand")
    assert "| brand-2.pptx |" in md and "`title-slide`" in md and "#0B3D91" in md
    assert "For the reviewer" in md
    assert cli.main(["summary", "nope"]) == cli.EXIT_USAGE
