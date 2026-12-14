"""The git-ignored inbox where decks wait to be extracted.

Only file names, sizes and modes are ever printed: never content. These commands are the
only way the Claude Code guard hook lets an agent touch inbox/reference/.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from pptt import repo
from pptt.config import Config
from pptt.env import require_cloud_for_reference

MODES = {"retain": "retained", "reference": "reference_only"}


@dataclass
class InboxItem:
    name: str
    mode: str  # retained | reference_only | undecided
    size: int


def ensure(root: Path) -> None:
    for d in (repo.retain_inbox(root), repo.reference_inbox(root)):
        d.mkdir(parents=True, exist_ok=True)


def list_items(root: Path) -> list[InboxItem]:
    items: list[InboxItem] = []
    inbox = repo.inbox_dir(root)
    if not inbox.is_dir():
        return items
    for p in sorted(inbox.iterdir()):
        if p.is_file() and repo.is_office_file(p):
            items.append(InboxItem(p.name, "undecided", p.stat().st_size))
    for sub, mode in MODES.items():
        d = inbox / sub
        if d.is_dir():
            for p in sorted(d.iterdir()):
                if p.is_file() and repo.is_office_file(p):
                    items.append(InboxItem(p.name, mode, p.stat().st_size))
    return items


def add(cfg: Config, src: Path, mode: str) -> Path:
    """Move a deck into the inbox. `mode` is 'retain' or 'reference'."""
    if mode not in MODES:
        raise ValueError("mode must be 'retain' or 'reference'")
    if not src.is_file():
        raise FileNotFoundError(src)
    if not repo.is_office_file(src):
        raise ValueError(f"{src.name} is not a PowerPoint file")
    if mode == "reference":
        require_cloud_for_reference(cfg.require_cloud_for_reference)
    ensure(cfg.root)
    dest = repo.inbox_dir(cfg.root) / mode / src.name
    if dest.exists():
        raise FileExistsError(f"{dest.name} is already in inbox/{mode}/")
    shutil.move(str(src), dest)
    return dest


def remove(root: Path, name: str) -> Path:
    """Delete a deck from the inbox by file name (e.g. when the user changes their mind)."""
    if "/" in name or "\\" in name or name in ("", ".", ".."):
        raise ValueError("give the file name only, as `pptt inbox list` shows it")
    folder_root = repo.inbox_dir(root)
    for folder in (folder_root, folder_root / "retain", folder_root / "reference"):
        p = folder / name
        if p.is_file():
            p.unlink()
            return p
    raise FileNotFoundError(f"{name} is not in the inbox")
