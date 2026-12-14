"""`pptt guard`: nothing with deck content may be committed to the public repo."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from conftest import git
from pptt.guards import check
from pptt.privacy import reference_hmac

DECK = b"PK\x03\x04 pretend this is a pptx " * 10


def pointer(data: bytes) -> bytes:
    return (f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(data).hexdigest()}\n"
            f"size {len(data)}\n").encode()


def write(root: Path, rel: str, data: bytes | str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data.encode() if isinstance(data, str) else data)


def sources_json(root: Path, slug: str, entries: list[dict]) -> None:
    write(root, f"templates/{slug}/sources.json", json.dumps({"template": slug, "sources": entries}))


def retained_entry(path: str, data: bytes) -> dict:
    return {"id": "src-1", "retention": "retained", "filename": Path(path).name, "path": path,
            "sha256": hashlib.sha256(data).hexdigest(), "addedInVersion": 1, "stripped": ["notes", "comments", "properties"]}


def stage(root: Path, *paths: str) -> None:
    git(root, "add", "-f", *paths)


def messages(findings) -> str:
    return "\n".join(str(f) for f in findings)


def test_clean_repo_passes(tmp_repo):
    write(tmp_repo, "README.md", "hello")
    stage(tmp_repo, "README.md", "pptt.toml")
    assert check(tmp_repo, "precommit") == []


def test_office_file_outside_sources(tmp_repo):
    write(tmp_repo, "decks/client.pptx", DECK)
    stage(tmp_repo, "decks/client.pptx")
    assert "may only be committed" in messages(check(tmp_repo, "precommit"))


def test_inbox_never_committed(tmp_repo):
    write(tmp_repo, "inbox/reference/client.pptx", DECK)
    stage(tmp_repo, "inbox/reference/client.pptx")
    assert "never be committed" in messages(check(tmp_repo, "precommit"))


def test_state_and_out_never_committed(tmp_repo):
    write(tmp_repo, ".pptt/llm/answers/x.json", "{}")
    write(tmp_repo, "out/slide.html", "<p>content</p>")
    stage(tmp_repo, ".pptt/llm/answers/x.json", "out/slide.html")
    assert len(check(tmp_repo, "precommit")) == 2


def test_sources_deck_must_be_lfs(tmp_repo):
    write(tmp_repo, "sources/brand/deck.pptx", DECK)
    sources_json(tmp_repo, "brand", [retained_entry("sources/brand/deck.pptx", DECK)])
    stage(tmp_repo, "sources/brand/deck.pptx", "templates/brand/sources.json")
    assert "Git LFS" in messages(check(tmp_repo, "precommit"))


def test_registered_lfs_deck_passes(tmp_repo):
    write(tmp_repo, "sources/brand/deck.pptx", pointer(DECK))
    sources_json(tmp_repo, "brand", [retained_entry("sources/brand/deck.pptx", DECK)])
    stage(tmp_repo, "sources/brand/deck.pptx", "templates/brand/sources.json")
    assert check(tmp_repo, "precommit") == []
    git(tmp_repo, "commit", "-q", "-m", "x", "--no-verify")
    assert check(tmp_repo, "ci") == []


def test_unregistered_lfs_deck(tmp_repo):
    write(tmp_repo, "sources/brand/deck.pptx", pointer(DECK))
    stage(tmp_repo, "sources/brand/deck.pptx")
    assert "not registered" in messages(check(tmp_repo, "precommit"))


def test_hash_mismatch(tmp_repo):
    write(tmp_repo, "sources/brand/deck.pptx", pointer(DECK + b"changed"))
    sources_json(tmp_repo, "brand", [retained_entry("sources/brand/deck.pptx", DECK)])
    stage(tmp_repo, "sources/brand/deck.pptx", "templates/brand/sources.json")
    assert "does not match" in messages(check(tmp_repo, "precommit"))


def test_reference_deck_recognised(tmp_repo):
    """A deck registered as reference-only is refused even if someone registers it as retained too."""
    salt = "ppt-templater/reference/v1"
    ref = {"id": "src-2", "retention": "reference_only", "label": "reference deck #1",
           "hmac": reference_hmac(DECK, salt), "addedInVersion": 1, "status": "purged",
           "purgedAt": "2026-12-14T10:00:00Z", "fieldsKept": ["slides", "observed.colors"]}
    write(tmp_repo, "sources/brand/deck.pptx", pointer(DECK))
    sources_json(tmp_repo, "brand", [retained_entry("sources/brand/deck.pptx", DECK), ref])
    stage(tmp_repo, "sources/brand/deck.pptx", "templates/brand/sources.json")
    # The working copy is the real file (as after an LFS checkout).
    write(tmp_repo, "sources/brand/deck.pptx", DECK)
    assert "REFERENCE-ONLY" in messages(check(tmp_repo, "precommit"))


def test_invalid_sources_json(tmp_repo):
    sources_json(tmp_repo, "brand", [{"id": "x", "retention": "reference_only", "label": "client X deck"}])
    stage(tmp_repo, "templates/brand/sources.json")
    assert "schema sources" in messages(check(tmp_repo, "precommit"))


def test_reference_entry_cannot_carry_extra_fields(tmp_repo):
    ref = {"id": "src-2", "retention": "reference_only", "label": "reference deck #1", "hmac": "0" * 64,
           "addedInVersion": 1, "status": "purged", "purgedAt": "2026-12-14T10:00:00Z", "fieldsKept": [],
           "filename": "Client X strategy.pptx"}
    sources_json(tmp_repo, "brand", [ref])
    stage(tmp_repo, "templates/brand/sources.json")
    assert "schema sources" in messages(check(tmp_repo, "precommit"))


def test_secret_in_config(tmp_repo):
    (tmp_repo / "pptt.toml").write_text('[llm]\napi_key = "sk-ant-abcdefghijklmnopqrst"\n')
    stage(tmp_repo, "pptt.toml")
    assert "secrets" in messages(check(tmp_repo, "precommit"))


def test_ci_mode_checks_everything(tmp_repo):
    write(tmp_repo, "old/deck.pptx", DECK)
    stage(tmp_repo, "old/deck.pptx")
    git(tmp_repo, "commit", "-q", "-m", "x", "--no-verify")
    assert check(tmp_repo, "precommit") == []  # nothing staged now
    assert "may only be committed" in messages(check(tmp_repo, "ci"))


def test_this_repo_passes_ci_guard(repo_root):
    assert check(repo_root, "ci") == []
