from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def tmp_repo(tmp_path: Path, monkeypatch) -> Path:
    """A throwaway git repo with this repo's pptt.toml and schemas."""
    root = tmp_path / "repo"
    root.mkdir()
    shutil.copy(REPO_ROOT / "pptt.toml", root / "pptt.toml")
    shutil.copytree(REPO_ROOT / "schema", root / "schema")
    git(root, "init", "-q")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "user.name", "test")
    git(root, "config", "commit.gpgsign", "false")
    monkeypatch.setenv("PPTT_ROOT", str(root))
    for var in ("PPTT_LLM_PROVIDER", "PPTT_LLM_MODEL", "PPTT_LLM_BASE_URL", "PPTT_LLM_API_KEY_ENV",
                "CLAUDE_CODE_REMOTE"):   # tests that need a cloud session set it themselves
        monkeypatch.delenv(var, raising=False)
    return root
