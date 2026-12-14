from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from pptx import Presentation

from pptt import cli, schemas
from pptt.corpus import CANARIES, CANARY_DESIGN, build
from pptt.doctor import find_soffice


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    manifest = build(out, soffice=find_soffice(), legacy=True)
    return out, manifest


def all_bytes(path: Path) -> bytes:
    with zipfile.ZipFile(path) as z:
        return b"\n".join(z.read(n) for n in z.namelist())


def test_corpus_decks_open(corpus):
    out, manifest = corpus
    for name, file in manifest["decks"].items():
        if file.endswith(".pptx"):
            assert len(Presentation(out / file).slides) > 0, name


def test_corpus_sizes(corpus):
    out, _ = corpus
    wide = Presentation(out / "basic.pptx")
    assert (wide.slide_width, wide.slide_height) == (12192000, 6858000)
    narrow = Presentation(out / "aspect-4x3.pptx")
    assert (narrow.slide_width, narrow.slide_height) == (9144000, 6858000)


def test_every_canary_is_planted(corpus):
    """The leak tests are only meaningful if each canary really is in the deck."""
    out, _ = corpus
    blob = all_bytes(out / "canary-reference.pptx")
    for kind, canary in CANARIES.items():
        assert canary.encode() in blob, kind
    for colour in CANARY_DESIGN["colors"]:
        assert colour[1:].upper().encode() in blob.upper(), colour
    assert CANARY_DESIGN["font"].encode() in blob
    assert f'sz="{CANARY_DESIGN["pt"] * 100}"'.encode() in blob


def test_image_effects_present(corpus):
    out, _ = corpus
    blob = all_bytes(out / "image-styles.pptx")
    for tag in (b"srcRect", b'prst="roundRect"', b'prst="ellipse"', b"outerShdw", b"glow", b"softEdge",
                b"reflection", b"alphaModFix", b"grayscl", b"duotone", b"lum ", b'flipH="1"', b"a:tile"):
        assert tag in blob, tag


def test_typography_features_present(corpus):
    out, _ = corpus
    blob = all_bytes(out / "typography.pptx")
    for tag in (b'fontScale="62500"', b"spAutoFit", b'cap="all"', b'spc="300"', b'baseline="30000"', b'numCol="2"'):
        assert tag in blob, tag


def test_legacy_ppt(corpus):
    out, manifest = corpus
    if not find_soffice():
        pytest.skip("LibreOffice not installed")
    assert (out / "legacy.ppt").stat().st_size > 10_000
    assert manifest["legacy"] == "built"


def test_schemas_valid(repo_root):
    assert schemas.all_schemas_valid(repo_root / "schema") == []


def test_ir_example_validates(repo_root):
    ir = json.loads((Path(__file__).parent / "fixtures" / "example-template.json").read_text())
    assert schemas.errors(repo_root / "schema", "template-ir", ir) == []


def test_ir_rejects_unknown_fields(repo_root):
    ir = json.loads((Path(__file__).parent / "fixtures" / "example-template.json").read_text())
    ir["layouts"][0]["variants"][0]["elements"][1]["sampleText"] = "Q3 board update"
    assert schemas.errors(repo_root / "schema", "template-ir", ir)


# ---------------------------------------------------------------- CLI

def test_cli_doctor_ci(repo_root, monkeypatch, capsys):
    monkeypatch.chdir(repo_root)
    monkeypatch.delenv("PPTT_ROOT", raising=False)
    assert cli.main(["doctor", "--ci"]) == 0


def test_cli_llm_show(tmp_repo, capsys):
    assert cli.main(["llm", "show"]) == 0
    assert "host" in capsys.readouterr().out


def test_cli_llm_test_none(tmp_repo, capsys):
    assert cli.main(["--llm-provider", "none", "llm", "test"]) == 0
    assert "unavailable" in capsys.readouterr().out


def test_cli_llm_test_host_roundtrip(tmp_repo, capsys):
    assert cli.main(["llm", "test"]) == cli.EXIT_PENDING
    pending = list((tmp_repo / ".pptt" / "llm" / "pending").iterdir())
    task_id = pending[0].name
    answer = json.dumps({"purpose": "comparison", "confidence": 0.8, "reason": "two columns"})
    assert cli.main(["llm", "answer", task_id, answer]) == 0
    assert cli.main(["llm", "test"]) == 0


def test_cli_inbox_reference_requires_cloud(tmp_repo, tmp_path, monkeypatch, capsys):
    deck = tmp_path / "upload.pptx"
    deck.write_bytes(b"x")
    monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)
    assert cli.main(["inbox", "add", str(deck), "--reference"]) == 1
    assert "cloud session" in capsys.readouterr().err
    assert deck.exists()  # not moved

    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    assert cli.main(["inbox", "add", str(deck), "--reference"]) == 0
    assert (tmp_repo / "inbox" / "reference" / "upload.pptx").exists()
    assert cli.main(["inbox", "list"]) == 0
    assert "reference_only" in capsys.readouterr().out


def test_cli_inbox_remove(tmp_repo, tmp_path):
    deck = tmp_path / "gone.pptx"
    deck.write_bytes(b"x")
    assert cli.main(["inbox", "add", str(deck), "--retain"]) == 0
    assert cli.main(["inbox", "remove", "../pptt.toml"]) == 1
    assert cli.main(["inbox", "remove", "gone.pptx"]) == 0
    assert not (tmp_repo / "inbox" / "retain" / "gone.pptx").exists()
    assert cli.main(["inbox", "remove", "gone.pptx"]) == 1


def test_cli_inbox_retain_allowed_anywhere(tmp_repo, tmp_path, monkeypatch):
    deck = tmp_path / "keep.pptx"
    deck.write_bytes(b"x")
    monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)
    assert cli.main(["inbox", "add", str(deck), "--retain"]) == 0


def test_cli_inbox_rejects_non_pptx(tmp_repo, tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("x")
    assert cli.main(["inbox", "add", str(f), "--retain"]) == 1


def test_cli_purge_with_nothing_waiting(tmp_repo, capsys):
    assert cli.main(["purge"]) == 0
    assert "No reference-only decks" in capsys.readouterr().out
    assert cli.main(["purge", "--source", "src-1"]) == cli.EXIT_USAGE   # needs --template too


def test_cli_guard_ci_on_this_repo(repo_root, monkeypatch):
    monkeypatch.chdir(repo_root)
    monkeypatch.delenv("PPTT_ROOT", raising=False)
    assert cli.main(["guard", "ci"]) == 0
