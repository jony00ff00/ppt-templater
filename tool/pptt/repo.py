"""Locating the repository and its well-known folders."""

from __future__ import annotations

import os
from pathlib import Path

CONFIG_NAME = "pptt.toml"

OFFICE_EXTENSIONS = frozenset(
    {".ppt", ".pptx", ".pptm", ".pot", ".potx", ".potm", ".pps", ".ppsx", ".ppsm", ".odp"}
)


class RepoNotFound(RuntimeError):
    pass


def find_root(start: Path | None = None) -> Path:
    """Walk up from `start` (or $PPTT_ROOT, or cwd) to the folder holding pptt.toml."""
    env = os.environ.get("PPTT_ROOT")
    here = Path(env) if env and start is None else (start or Path.cwd())
    here = here.resolve()
    for candidate in (here, *here.parents):
        if (candidate / CONFIG_NAME).is_file():
            return candidate
    raise RepoNotFound(f"No {CONFIG_NAME} found in {here} or any parent folder.")


def inbox_dir(root: Path) -> Path:
    return root / "inbox"


def reference_inbox(root: Path) -> Path:
    return inbox_dir(root) / "reference"


def retain_inbox(root: Path) -> Path:
    return inbox_dir(root) / "retain"


def state_dir(root: Path) -> Path:
    """Git-ignored working state (LLM task queue for the host provider, caches)."""
    return root / ".pptt"


def schema_dir(root: Path) -> Path:
    return root / "schema"


def templates_dir(root: Path) -> Path:
    return root / "templates"


def is_office_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in OFFICE_EXTENSIONS
