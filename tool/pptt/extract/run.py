"""`pptt extract --new`: one retained deck → a new template folder.

Order of work, so that a stop at any point leaves the repository unchanged:
  1. convert to .pptx if needed and strip notes / comments / properties (into a temp folder);
  2. extract from the stripped copy, which is exactly what will be stored;
  3. if the LLM must still label a layout and answers asynchronously (host provider), stop
     with "pending" and write nothing;
  4. validate the IR, then write templates/<slug>/, store the stripped deck under sources/<slug>/,
     and only then remove the original from the inbox.
"""

from __future__ import annotations

import datetime as dt
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pptt import repo, schemas
from pptt.config import Config
from pptt.extract.build import build_ir, slugify
from pptt.extract.deck import DeckError, open_deck, to_pptx
from pptt.extract.writer import dump, write_split
from pptt.ooxml.strip import strip
from pptt.privacy import Origin, sha256


class ExtractError(RuntimeError):
    pass


class ReferenceNotYet(ExtractError):
    pass


@dataclass
class Outcome:
    status: str                      # "written" | "pending"
    template: str = ""
    folder: Path | None = None
    layouts: int = 0
    variants: int = 0
    slides: int = 0
    pending_layouts: list[str] = field(default_factory=list)
    stripped: list[str] = field(default_factory=list)
    llm_used: dict | None = None
    files: list[Path] = field(default_factory=list)


def pick_deck(root: Path, name: str | None) -> Path:
    """The deck to extract, by file name; only retained decks are handled before M5."""
    retain, reference = repo.retain_inbox(root), repo.reference_inbox(root)
    if name:
        if (reference / name).exists():
            raise ReferenceNotYet(
                f"{name} is reference-only. Extracting reference-only decks arrives in M5 "
                "(PLAN.md section 15); it stays in the inbox untouched.")
        p = retain / name
        if not p.is_file():
            raise ExtractError(f"No deck named {name!r} waiting to be retained. See `pptt inbox list`.")
        return p
    decks = sorted(p for p in retain.iterdir() if p.is_file() and repo.is_office_file(p)) if retain.is_dir() else []
    if len(decks) == 1:
        return decks[0]
    if not decks:
        raise ExtractError("No retained decks are waiting. Add one with `pptt inbox add <file> --retain`.")
    raise ExtractError("Several retained decks are waiting; choose one with --deck "
                       f"({', '.join(p.name for p in decks)}). Building one template from several decks arrives in M4.")


def labeller(cfg: Config, provider=None):
    from pptt.llm import run_task
    used: dict = {}

    def ask(payload: dict):
        res = run_task(cfg, "label_purpose", payload, Origin.RETAINED, provider=provider)
        if res.status == "pending":
            return None
        if res.status == "ok" and res.data:
            rec = {"method": "llm", "provider": res.provider}
            if res.model:
                rec["model"] = res.model
            used.update({"provider": res.provider, **({"model": res.model} if res.model else {})})
            return res.data["purpose"], rec
        return "other", {"method": "rules"}

    return ask, used


def extract_new(cfg: Config, name: str, deck_name: str | None = None, provider=None) -> Outcome:
    root = cfg.root
    slug = slugify(name, "template")
    folder = repo.templates_dir(root) / slug
    if folder.exists():
        raise ExtractError(f"templates/{slug} already exists. Adding decks to a template arrives in M7 (/template-add).")
    original = pick_deck(root, deck_name)

    with tempfile.TemporaryDirectory(prefix="pptt-extract-") as tmp:
        work = Path(tmp)
        try:
            pptx = to_pptx(original, work)
        except DeckError as e:
            raise ExtractError(str(e)) from e
        stored_name = Path(original.name).stem + ".pptx"
        stripped_path = work / "stripped" / stored_name
        stripped_path.parent.mkdir()
        res = strip(pptx, stripped_path, notes=cfg.strip_notes, comments=cfg.strip_comments,
                    properties=cfg.strip_properties)
        try:
            deck = open_deck(stripped_path, work, cfg.canvas_base_width_px)
        except DeckError as e:
            raise ExtractError(str(e)) from e

        ask, used = labeller(cfg, provider)
        ir, blobs, waiting = build_ir(deck, slug, name, "src-1", ask)
        out = Outcome("pending" if waiting else "written", template=slug, slides=deck.slide_count,
                      layouts=len(ir["layouts"]), variants=sum(len(l["variants"]) for l in ir["layouts"]),
                      pending_layouts=waiting, stripped=res.stripped, llm_used=used or None)
        if waiting:
            return out
        errs = schemas.errors(repo.schema_dir(root), "template-ir", ir)
        if errs:
            raise ExtractError("The extracted template does not validate (this is a pptt bug): " + "; ".join(errs[:5]))

        data = stripped_path.read_bytes()
        src_rel = f"{cfg.sources_path.rstrip('/')}/{slug}/{stored_name}"
        source = {
            "id": "src-1", "retention": "retained", "filename": stored_name, "path": src_rel,
            "sha256": sha256(data), "slides": deck.slide_count, "addedInVersion": 1,
            "stripped": res.stripped, "hiddenSlides": res.hidden_slides,
        }
        if used:
            source["llm"] = dict(used)
        sources_doc = {"template": slug, "sources": [source]}
        errs = schemas.errors(repo.schema_dir(root), "sources", sources_doc)
        if errs:
            raise ExtractError("sources.json does not validate (this is a pptt bug): " + "; ".join(errs[:5]))

        try:
            out.files = write_split(folder, ir)
            for aid, (blob, uri) in blobs.items():
                p = folder / uri
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(blob)
                out.files.append(p)
            (folder / "sources.json").write_text(dump(sources_doc), encoding="utf-8")
            (folder / "CHANGELOG.md").write_text(changelog(ir, source, res.stripped, out), encoding="utf-8")
            out.files += [folder / "sources.json", folder / "CHANGELOG.md"]
            dest = root / src_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(stripped_path, dest)
            out.files.append(dest)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            shutil.rmtree(root / cfg.sources_path / slug, ignore_errors=True)
            raise
    original.unlink()
    out.folder = folder
    return out


def changelog(ir: dict, source: dict, stripped: list[str], out: Outcome) -> str:
    today = dt.date.today().isoformat()
    used = sum(1 for l in ir["layouts"] if any(v.get("evidence") for v in l["variants"]))
    lines = [
        f"# {ir['name']} — changelog", "",
        f"## Version 1 — {today}", "",
        f"- Created from `{source['filename']}` ({source['slides']} slides, retained).",
        f"- {len(ir['layouts'])} layouts ({used} used by slides), {out.variants} variants.",
        f"- Tokens: {len(ir['tokens']['color'])} colours, {len(ir['tokens']['font'])} fonts, "
        f"{len(ir['tokens']['type'])} type steps, {len(ir['tokens']['imageStyle'])} image styles.",
    ]
    if stripped:
        lines.append(f"- Removed from the stored copy: {', '.join(stripped)}.")
    if source.get("hiddenSlides"):
        lines.append(f"- Hidden slides: {', '.join(map(str, source['hiddenSlides']))}.")
    llm = [l["id"] for l in ir["layouts"] if l.get("labelledBy", {}).get("method") == "llm"]
    if llm:
        lines.append(f"- Purposes chosen by the LLM for: {', '.join(llm)}.")
    return "\n".join(lines) + "\n"
