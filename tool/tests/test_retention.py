"""M5: reference-only decks, purge records, suggestions, retention changes."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from conftest import REPO_ROOT, git
from pptt import check, cli
from pptt.config import load
from pptt.corpus import CANARIES, CANARY_DESIGN, build
from pptt.extract.run import extract_new
from pptt.extract.writer import assemble_folder
from pptt.llm.base import TaskResult
from pptt.retention import suggestions as S


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    build(out, soffice=None, legacy=False)
    return out


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")


def _add(root: Path, corpus: Path, name: str, mode: str, as_name: str | None = None) -> Path:
    d = root / "inbox" / mode
    d.mkdir(parents=True, exist_ok=True)
    dest = d / (as_name or name)
    shutil.copy(corpus / name, dest)
    return dest


class Recorder:
    """Answers every LLM task and records exactly what it was sent."""

    def __init__(self):
        self.sent: list[tuple[str, str, str]] = []

    def run(self, request):
        self.sent.append((request.task.name, request.origin.value, request.user_text()))
        data = {"label_purpose": {"purpose": "content", "confidence": 0.5, "reason": "structure"},
                "name_layout": {"name": "Named variant", "id": "named"}}[request.task.name]
        return TaskResult("ok", data=data, provider="none")


def _numbers(obj, keys=("pt", "minPt", "rangePt")):
    """Every number stored under a size key, anywhere in a JSON document."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in keys:
                yield from (v if isinstance(v, list) else [v])
            yield from _numbers(v, keys)
    elif isinstance(obj, list):
        for v in obj:
            yield from _numbers(v, keys)


def _design_leaks(text: str) -> list[str]:
    low = text.lower()
    found = [c for c in CANARY_DESIGN["colors"] if c.lower() in low or c[1:].lower() in low]
    if CANARY_DESIGN["font"].lower() in low:
        found.append(CANARY_DESIGN["font"])
    return found


def test_canary_leak(tmp_repo, corpus, cloud, monkeypatch, capsys):
    """PLAN section 16: canaries from a reference-only deck appear nowhere; its colours, fonts and
    sizes appear only in suggestions.json; the inbox file is gone."""
    tmp_dir = tmp_repo.parent / "tmp"
    tmp_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_dir))
    _add(tmp_repo, corpus, "brand-1.pptx", "retain")
    ref = _add(tmp_repo, corpus, "canary-reference.pptx", "reference")
    rec = Recorder()
    out = extract_new(load(tmp_repo), "Canary Mix", provider=rec)
    assert out.status == "written" and out.references == ["reference deck #1"]
    printed = capsys.readouterr()
    assert not ref.exists()

    folder = tmp_repo / "templates" / "canary-mix"
    # content canaries: nowhere in the tree, git index, printed output, temp dirs or LLM requests
    git(tmp_repo, "add", "-A")
    staged = git(tmp_repo, "ls-files").split()
    places = {f"index:{p}": subprocess.run(["git", "-C", str(tmp_repo), "show", f":{p}"], capture_output=True).stdout
              for p in staged}
    for f in tmp_repo.rglob("*"):
        if f.is_file() and ".git" not in f.parts:
            places[str(f.relative_to(tmp_repo))] = f.read_bytes()
    for f in tmp_dir.rglob("*"):
        if f.is_file():
            places[f"tmp:{f.name}"] = f.read_bytes()
    places["stdout"] = printed.out.encode()
    places["stderr"] = printed.err.encode()
    for i, (task, origin, text) in enumerate(rec.sent):
        places[f"llm:{i}:{task}:{origin}"] = text.encode()
    assert any(o == "reference" for _, o, _ in rec.sent), "the reference deck's layouts were labelled"
    for where, blob in places.items():
        for kind, canary in CANARIES.items():
            assert canary.encode() not in blob, f"{kind} canary in {where}"

    # design canaries: only in suggestions.json
    for where, blob in places.items():
        if where.endswith("suggestions.json"):
            continue
        assert not _design_leaks(blob.decode("utf-8", "replace")), f"design value in {where}"
    for p in folder.rglob("*.json"):
        if p.name == "suggestions.json":
            continue
        assert CANARY_DESIGN["pt"] not in [round(float(n), 1) for n in _numbers(json.loads(p.read_text()))], p
    sugg = json.loads((folder / "suggestions.json").read_text())["suggestions"]
    values = {(s["kind"], str(s["value"]).lower()) for s in sugg}
    for c in CANARY_DESIGN["colors"]:
        assert ("color", c.lower()) in values
    assert ("fontFamily", CANARY_DESIGN["font"].lower()) in values
    assert ("fontSize", str(float(CANARY_DESIGN["pt"]))) in values
    assert all(s["source"] == "reference deck #1" and s["status"] == "pending" for s in sugg)

    # the purge record, and nothing of the deck in sources/
    sources = json.loads((folder / "sources.json").read_text())["sources"]
    refrec = next(s for s in sources if s["retention"] == "reference_only")
    assert refrec["status"] == "purged" and refrec["label"] == "reference deck #1" and len(refrec["hmac"]) == 64
    assert "slots.box" in refrec["fieldsKept"]
    assert sorted(p.name for p in (tmp_repo / "sources" / "canary-mix").iterdir()) == ["brand-1.pptx"]
    # the template is consistent and passes the checks that need no browser
    res = check.check_template(tmp_repo, "canary-mix", fidelity=False)
    assert not res.errors, res.errors


def test_reference_only_template(tmp_repo, corpus, cloud, capsys):
    _add(tmp_repo, corpus, "canary-reference.pptx", "reference")
    _add(tmp_repo, corpus, "image-styles.pptx", "reference")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Learned"]) == 0
    out = capsys.readouterr().out
    assert "reference deck #1, reference deck #2" in out and "public once pushed" not in out
    folder = tmp_repo / "templates" / "learned"
    ir = assemble_folder(folder)
    from pptt.retention.merge import NEUTRAL_COLORS
    assert ir["tokens"]["color"] == NEUTRAL_COLORS                     # neutral until suggestions are accepted
    assert {f["family"] for f in ir["tokens"]["font"].values()} == {"Arial"}
    variants = [v for l in ir["layouts"] for v in l["variants"]]
    styled = {(e.get("image") or {}).get("style") for v in variants for e in v["elements"] if e.get("role") == "image"}
    assert len(styled - {None}) >= 10                                  # image styles learned, one variant each
    for name, st in ir["tokens"]["imageStyle"].items():                # their colours mapped to the template's
        assert "#" not in json.dumps(st), name
    assert not (tmp_repo / "sources" / "learned").exists()
    assert not list((tmp_repo / "inbox" / "reference").iterdir())
    assert not check.check_template(tmp_repo, "learned", fidelity=False).errors
    assert "neutral colours" in (folder / "CHANGELOG.md").read_text()


def test_failed_reference_is_purged_anyway(tmp_repo, corpus, cloud, monkeypatch, capsys):
    import pptt.retention.features as F

    def boom(*a, **k):
        raise RuntimeError("simulated")
    monkeypatch.setattr(F, "reference_features", boom)
    ref = _add(tmp_repo, corpus, "canary-reference.pptx", "reference")
    kept = _add(tmp_repo, corpus, "brand-1.pptx", "retain")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Broken"]) == 1
    assert "deleted" in capsys.readouterr().err
    assert not ref.exists() and kept.exists()                          # retained deck untouched
    assert not (tmp_repo / "templates" / "broken").exists()
    log = json.loads((tmp_repo / ".pptt" / "purge-log.json").read_text())
    assert log[0]["status"] == "failed_purged" and log[0]["retention"] == "reference_only"


def test_reference_duplicate_is_skipped(tmp_repo, corpus, cloud, capsys):
    _add(tmp_repo, corpus, "brand-1.pptx", "retain")
    _add(tmp_repo, corpus, "canary-reference.pptx", "reference")
    _add(tmp_repo, corpus, "canary-reference.pptx", "reference", "again.pptx")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Dups"]) == 0
    sources = json.loads((tmp_repo / "templates" / "dups" / "sources.json").read_text())["sources"]
    assert [s["retention"] for s in sources] == ["retained", "reference_only"]
    assert not list((tmp_repo / "inbox" / "reference").iterdir())     # both deleted
    assert "duplicate" in capsys.readouterr().out


def test_purge_waiting_needs_no_extraction(tmp_repo, corpus, capsys):
    _add(tmp_repo, corpus, "canary-reference.pptx", "reference")
    assert cli.main(["purge"]) == 0
    assert "Deleted 1" in capsys.readouterr().out
    assert not list((tmp_repo / "inbox" / "reference").iterdir())


def test_suggestions_workflow(tmp_repo, corpus, cloud, capsys):
    _add(tmp_repo, corpus, "brand-1.pptx", "retain")
    _add(tmp_repo, corpus, "canary-reference.pptx", "reference")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Sug"]) == 0
    capsys.readouterr()
    assert cli.main(["suggestions", "list", "sug", "--json"]) == 0
    items = json.loads(capsys.readouterr().out)
    by = {(s["kind"], str(s["value"])): s["id"] for s in items}
    purple, green = CANARY_DESIGN["colors"]
    folder = tmp_repo / "templates" / "sug"

    assert cli.main(["suggestions", "decide", "sug", by[("color", purple)], "add", "--name", "brand-purple"]) == 0
    assert assemble_folder(folder)["tokens"]["color"]["brand-purple"] == purple
    assert cli.main(["suggestions", "decide", "sug", by[("color", green)], "map", "--to", "token:color.accent2"]) == 0
    assert cli.main(["suggestions", "decide", "sug", by[("color", green)], "map", "--to", "token:color.nope"]) == 1
    size = by[("fontSize", str(float(CANARY_DESIGN["pt"])))]
    assert cli.main(["suggestions", "decide", "sug", size, "step"]) == 0
    ir = assemble_folder(folder)
    step = next(s for s in items if s["id"] == size)["step"]
    assert ir["tokens"]["type"][step]["rangePt"][1] == CANARY_DESIGN["pt"]
    assert cli.main(["suggestions", "decide", "sug", by[("fontFamily", CANARY_DESIGN["font"])], "dismiss"]) == 0

    doc = json.loads((folder / "suggestions.json").read_text())
    status = {s["id"]: s["status"] for s in doc["suggestions"]}
    assert status[by[("color", purple)]] == "added" and status[size] == "step_updated"
    assert next(s for s in doc["suggestions"] if s["id"] == by[("color", green)])["mappedTo"] == "token:color.accent2"
    # decided values are not raised again by another reference deck
    feats = {"observed": {"fonts": [{"family": CANARY_DESIGN["font"], "roles": ["body-text"], "count": 2}]}}
    assert S.collect(assemble_folder(folder), feats, "reference deck #2", doc) == 0
    assert not check.check_template(tmp_repo, "sug", fidelity=False).errors


def test_retention_change(tmp_repo, corpus, capsys):
    _add(tmp_repo, corpus, "brand-1.pptx", "retain")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Ret"]) == 0
    folder = tmp_repo / "templates" / "ret"
    before = assemble_folder(folder)
    assert before["assets"] and "Brand Co." in json.dumps(before)
    deck = tmp_repo / "sources" / "ret" / "brand-1.pptx"
    data = deck.read_bytes()

    assert cli.main(["purge", "--template", "ret", "--source", "src-1"]) == 0
    assert "reference deck #1" in capsys.readouterr().out
    assert not deck.exists()
    after = assemble_folder(folder)
    assert not after["assets"] and not list((folder / "assets").glob("*"))
    assert "Brand Co." not in json.dumps(after)                       # decorative text it contributed
    src = json.loads((folder / "sources.json").read_text())["sources"][0]
    assert src["retention"] == "reference_only" and src["status"] == "purged"
    assert not check.check_template(tmp_repo, "ret", fidelity=False).errors

    # putting the deck back is caught: it matches the purge record's fingerprint
    deck.parent.mkdir(parents=True, exist_ok=True)
    deck.write_bytes(data)
    errs = check.check_template(tmp_repo, "ret", fidelity=False).errors
    assert any("reference-only" in e for e in errs)
    assert cli.main(["purge", "--template", "ret", "--source", "src-1"]) == 1   # already reference-only


def test_site_shows_reference_layouts_without_content(tmp_repo, corpus, cloud):
    from pptt.site.build import build as build_site
    shutil.copytree(REPO_ROOT / "site", tmp_repo / "site")
    _add(tmp_repo, corpus, "canary-reference.pptx", "reference")
    assert cli.main(["--llm-provider", "none", "extract", "--new", "Site Ref"]) == 0
    out = build_site(tmp_repo).out
    for f in out.rglob("*"):
        if f.is_file():
            blob = f.read_bytes()
            for kind, canary in CANARIES.items():
                assert canary.encode() not in blob, (kind, f)
            assert not _design_leaks(blob.decode("utf-8", "replace")), f
