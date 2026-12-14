"""`pptt purge` and `pptt suggestions`."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pptt import repo, schemas
from pptt.config import Config
from pptt.extract.build import bucket
from pptt.extract.writer import assemble, assemble_folder, dump, write_split
from pptt.privacy import reference_hmac
from pptt.retention import purge as P
from pptt.retention import suggestions as S


class RetentionError(RuntimeError):
    pass


# ---------------------------------------------------------------- purge

def purge_waiting(root: Path) -> int:
    """Destroy every reference-only deck waiting in the inbox, without extracting anything."""
    d = repo.reference_inbox(root)
    n = 0
    for p in sorted(d.iterdir()) if d.is_dir() else []:
        if p.is_file():
            P.destroy(p)
            n += 1
    return n


@dataclass
class RetentionChange:
    label: str
    removed_file: str
    variants_stripped: int = 0
    assets_removed: list[str] = field(default_factory=list)
    texts_removed: int = 0


def _bucketed(c: dict) -> dict:
    """Word/character percentiles → the upper bound of their length bucket."""
    out = {}
    for key, pct in c.items():
        if isinstance(pct, dict):
            out[key] = {k: _upper(v) for k, v in pct.items()}
        else:
            out[key] = pct
    return out


def _upper(v: float) -> float:
    b = bucket(int(v))
    return float(b.split("-")[-1].rstrip("+"))


def change_retention(cfg: Config, slug: str, source_id: str) -> RetentionChange:
    """A retained source becomes reference-only: its file and the content it alone contributed go."""
    root = cfg.root
    folder = repo.templates_dir(root) / slug
    src_file = folder / "sources.json"
    if not src_file.exists():
        raise RetentionError(f"templates/{slug}/sources.json not found")
    doc = json.loads(src_file.read_text())
    entry = next((s for s in doc["sources"] if s["id"] == source_id), None)
    if entry is None:
        raise RetentionError(f"{source_id} is not a source of {slug} (see templates/{slug}/sources.json)")
    if entry["retention"] != "retained":
        raise RetentionError(f"{source_id} is already reference-only")
    path = root / entry["path"]
    if not path.is_file():
        raise RetentionError(f"{entry['path']} is not in this checkout")
    data = path.read_bytes()
    if data.startswith(b"version https://git-lfs"):
        raise RetentionError(f"{entry['path']} is a Git LFS pointer: run `git lfs pull` first, so the deck "
                             "can be fingerprinted before it is removed")
    h = reference_hmac(data, cfg.hmac_salt)
    del data

    ir = assemble_folder(folder)
    others = [s["id"] for s in doc["sources"] if s["retention"] == "retained" and s["id"] != source_id]
    label = f"reference deck #{P.next_label(doc['sources'])}"
    change = RetentionChange(label, entry["path"])
    for layout in ir["layouts"]:
        for v in layout["variants"]:
            srcs = v.get("sources") or []
            if source_id in srcs:
                v["sources"] = [s for s in srcs if s != source_id]
                if not v["sources"]:
                    del v["sources"]
            only_this = source_id in srcs and not v.get("sources")
            if not (only_this or not others):
                continue
            change.variants_stripped += 1
            kept = []
            for e in v["elements"]:
                if e["kind"] == "asset":
                    continue                      # images from its masters go
                if e["kind"] == "shape" and "text" in e:
                    e.pop("text")
                    e.pop("textStyle", None)
                    change.texts_removed += 1
                if e["kind"] == "slot" and "constraints" in e:
                    e["constraints"] = _bucketed(e["constraints"])
                kept.append(e)
            v["elements"] = kept
    used = {e["asset"] for l in ir["layouts"] for v in l["variants"] for e in v["elements"] if e["kind"] == "asset"}
    for a in list(ir.get("assets", [])):
        if a["id"] not in used:
            ir["assets"].remove(a)
            (folder / a["uri"]).unlink(missing_ok=True)
            change.assets_removed.append(a["id"])
    errs = schemas.errors(repo.schema_dir(root), "template-ir", ir)
    if errs:
        raise RetentionError("the changed template does not validate (a pptt bug): " + "; ".join(errs[:3]))

    rec = P.record(source_id, label, h, entry.get("slides"), version=entry.get("addedInVersion", 1))
    doc["sources"] = [rec if s["id"] == source_id else s for s in doc["sources"]]
    errs = schemas.errors(repo.schema_dir(root), "sources", doc)
    if errs:
        raise RetentionError("sources.json would not validate (a pptt bug): " + "; ".join(errs[:3]))
    write_split(folder, ir)
    src_file.write_text(dump(doc), encoding="utf-8")
    P.destroy(path)
    try:
        path.parent.rmdir()
    except OSError:
        pass
    log = folder / "CHANGELOG.md"
    if log.exists():
        log.write_text(log.read_text().rstrip("\n") + f"\n\n## Retention change\n\n- `{source_id}` is now {label}: "
                       f"its file was removed from `{Path(entry['path']).parent.as_posix()}/` and the content it "
                       "alone contributed was stripped.\n", encoding="utf-8")
    return change


# ---------------------------------------------------------------- suggestions

def list_suggestions(root: Path, slug: str, include_decided: bool = False) -> list[dict]:
    folder = repo.templates_dir(root) / slug
    if not (folder / "template.json").exists():
        raise RetentionError(f"no template templates/{slug}/")
    doc = S.load(folder, slug)
    return [s for s in doc["suggestions"] if include_decided or s["status"] == "pending"]


def decide(root: Path, slug: str, sid: str, decision: str, *, to: str | None = None, name: str | None = None,
           by: str | None = None) -> tuple[dict, list[str]]:
    folder = repo.templates_dir(root) / slug
    doc = S.load(folder, slug)
    top = json.loads((folder / "template.json").read_text())
    try:
        s, changes = S.decide(top["tokens"], doc, sid, decision, to=to, name=name, by=by)
    except ValueError as e:
        raise RetentionError(str(e)) from e
    errs = schemas.errors(repo.schema_dir(root), "suggestions", doc)
    if errs:
        raise RetentionError("suggestions.json would not validate: " + "; ".join(errs[:3]))
    new_top = dump(top).encode("utf-8")

    def read(rel: str) -> bytes | None:
        if rel == "template.json":
            return new_top
        f = folder / rel
        return f.read_bytes() if f.is_file() else None
    errs = schemas.errors(repo.schema_dir(root), "template-ir", assemble(read))
    if errs:
        raise RetentionError("the template would not validate: " + "; ".join(errs[:3]))
    (folder / "template.json").write_bytes(new_top)
    (folder / "suggestions.json").write_text(dump(doc), encoding="utf-8")
    return s, changes
