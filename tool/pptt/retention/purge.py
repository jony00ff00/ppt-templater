"""Deleting reference-only decks and recording that they were (PLAN 9.4).

A purge record holds no content: source id, a label ("reference deck #n"), a salted HMAC of the
file (so a re-added deck is recognised without a reversible fingerprint), the date, the slide count
and the list of fields kept. When extraction fails, the deck is deleted anyway and the record says
`failed_purged`; with no template to hold it, the record goes to git-ignored .pptt/purge-log.json.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

from pptt import repo

FIELDS_KEPT = [
    "slots.role", "slots.box", "slots.listDepth", "slots.chartType", "slots.imageStyle",
    "observed.colors", "observed.fonts", "observed.sizes",
]


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def destroy(path: Path) -> None:
    """Overwrite, then delete. (The cloud container is discarded afterwards anyway.)"""
    try:
        size = path.stat().st_size
        with open(path, "r+b") as f:
            f.write(b"\0" * size)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    path.unlink(missing_ok=True)


def record(source_id: str, label: str, hmac_hex: str, slides: int | None, status: str = "purged",
           version: int = 1) -> dict:
    rec = {"id": source_id, "retention": "reference_only", "label": label, "hmac": hmac_hex,
           "addedInVersion": version, "status": status, "purgedAt": now(), "fieldsKept": list(FIELDS_KEPT)}
    if slides is not None:
        rec["slides"] = slides
    return rec


def log_failure(root: Path, records: list[dict]) -> Path:
    p = repo.state_dir(root) / "purge-log.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(p.read_text()) if p.exists() else []
    existing.extend(records)
    p.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return p


def next_label(sources: list[dict]) -> int:
    nums = [int(s["label"].rsplit("#", 1)[1]) for s in sources if s.get("retention") == "reference_only"]
    return max(nums, default=0) + 1
