"""`pptt extract --new`: one or more retained decks → a new template folder.

Several decks are read together: layouts that match across decks are merged and slides with the
same structure become one variant, so five decks from one brand give one template without
duplicate variants.

Order of work, so that a stop at any point leaves the repository unchanged:
  1. convert each deck to .pptx if needed and strip notes / comments / properties (into a temp folder);
     a deck identical to another (same stripped bytes) is skipped;
  2. extract from the stripped copies, which are exactly what will be stored;
  3. if the LLM must still label a layout and answers asynchronously (host provider), stop
     with "pending" and write nothing;
  4. validate the IR, then write templates/<slug>/, store the stripped decks under sources/<slug>/,
     and only then remove the originals from the inbox.
"""

from __future__ import annotations

import datetime as dt
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pptt import repo, schemas
from pptt.config import Config
from pptt.extract.build import DeckMismatch, build_ir_many, slugify, unique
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
    decks: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)


def pick_decks(root: Path, names: list[str] | None) -> list[Path]:
    """The decks to extract: the named ones, or every retained deck waiting."""
    retain, reference = repo.retain_inbox(root), repo.reference_inbox(root)
    if names:
        out = []
        for name in names:
            if (reference / name).exists():
                raise ReferenceNotYet(
                    f"{name} is reference-only. Extracting reference-only decks arrives in M5 "
                    "(PLAN.md section 15); it stays in the inbox untouched.")
            p = retain / name
            if not p.is_file():
                raise ExtractError(f"No deck named {name!r} waiting to be retained. See `pptt inbox list`.")
            out.append(p)
        return list(dict.fromkeys(out))
    decks = sorted(p for p in retain.iterdir() if p.is_file() and repo.is_office_file(p)) if retain.is_dir() else []
    if not decks:
        raise ExtractError("No retained decks are waiting. Add one with `pptt inbox add <file> --retain`.")
    return decks


def pick_deck(root: Path, name: str | None) -> Path:
    """One deck (for callers that handle a single deck)."""
    decks = pick_decks(root, [name] if name else None)
    if len(decks) > 1:
        raise ExtractError(f"Several retained decks are waiting ({', '.join(p.name for p in decks)}).")
    return decks[0]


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


def namer(cfg: Config, provider=None):
    """Variant names from the LLM; ("", "") tells the extractor to use its structural names."""
    from pptt.llm import run_task

    def ask(payload: dict):
        if provider is None and cfg.llm_for("name_layout").provider == "none":
            return "", ""
        res = run_task(cfg, "name_layout", payload, Origin.RETAINED, provider=provider)
        if res.status == "pending":
            return None
        if res.status == "ok" and res.data:
            return res.data["name"], res.data["id"]
        return "", ""

    return ask


def extract_new(cfg: Config, name: str, deck_names: list[str] | str | None = None, provider=None) -> Outcome:
    root = cfg.root
    slug = slugify(name, "template")
    folder = repo.templates_dir(root) / slug
    if folder.exists():
        raise ExtractError(f"templates/{slug} already exists. Adding decks to a template arrives in M7 (/template-add).")
    if isinstance(deck_names, str):
        deck_names = [deck_names]
    originals = pick_decks(root, deck_names)

    with tempfile.TemporaryDirectory(prefix="pptt-extract-") as tmp:
        work = Path(tmp)
        loaded = []      # (original, deck, stripped path, stored name, strip result, data)
        seen: dict[str, str] = {}
        stored_stems: set[str] = set()
        duplicates: list[str] = []
        for n, original in enumerate(originals, start=1):
            dwork = work / f"d{n}"
            dwork.mkdir()
            try:
                pptx = to_pptx(original, dwork)
            except DeckError as e:
                raise ExtractError(f"{original.name}: {e}") from e
            stem = unique(Path(original.name).stem, stored_stems)
            stored = stem + ".pptx"
            stripped_path = dwork / "stripped" / stored
            stripped_path.parent.mkdir()
            res = strip(pptx, stripped_path, notes=cfg.strip_notes, comments=cfg.strip_comments,
                        properties=cfg.strip_properties)
            data = stripped_path.read_bytes()
            digest = sha256(data)
            if digest in seen:
                duplicates.append(f"{original.name} (same as {seen[digest]})")
                continue
            seen[digest] = original.name
            stored_stems.add(stem)
            try:
                deck = open_deck(stripped_path, dwork, cfg.canvas_base_width_px)
            except DeckError as e:
                raise ExtractError(f"{original.name}: {e}") from e
            loaded.append((original, deck, stripped_path, stored, res, data))

        ask, used = labeller(cfg, provider)
        decks = [(item[1], f"src-{i}") for i, item in enumerate(loaded, start=1)]
        extras: dict = {}
        try:
            ir, blobs, waiting = build_ir_many(decks, slug, name, ask, extras, namer(cfg, provider))
        except DeckMismatch as e:
            raise ExtractError(str(e)) from e
        stripped_all = sorted({x for item in loaded for x in item[4].stripped})
        out = Outcome("pending" if waiting else "written", template=slug,
                      slides=sum(item[1].slide_count for item in loaded),
                      layouts=len(ir["layouts"]), variants=sum(len(l["variants"]) for l in ir["layouts"]),
                      pending_layouts=waiting, stripped=stripped_all, llm_used=used or None,
                      decks=[item[0].name for item in loaded], duplicates=duplicates,
                      warnings=extras.get("warnings", []))
        if waiting:
            return out
        errs = schemas.errors(repo.schema_dir(root), "template-ir", ir)
        if errs:
            raise ExtractError("The extracted template does not validate (this is a pptt bug): " + "; ".join(errs[:5]))

        sources = []
        for i, (original, deck, stripped_path, stored, res, data) in enumerate(loaded, start=1):
            src = {
                "id": f"src-{i}", "retention": "retained", "filename": stored,
                "path": f"{cfg.sources_path.rstrip('/')}/{slug}/{stored}",
                "sha256": sha256(data), "slides": deck.slide_count, "addedInVersion": 1,
                "stripped": res.stripped, "hiddenSlides": res.hidden_slides,
            }
            if used:
                src["llm"] = dict(used)
            sources.append(src)
        sources_doc = {"template": slug, "sources": sources}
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
            (folder / "CHANGELOG.md").write_text(changelog(ir, sources, out), encoding="utf-8")
            out.files += [folder / "sources.json", folder / "CHANGELOG.md"]
            for src, item in zip(sources, loaded):
                dest = root / src["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(item[2], dest)
                out.files.append(dest)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            shutil.rmtree(root / cfg.sources_path / slug, ignore_errors=True)
            raise
    for original in originals:
        original.unlink()
    out.folder = folder
    return out


def changelog(ir: dict, sources: list[dict], out: Outcome) -> str:
    today = dt.date.today().isoformat()
    used = sum(1 for l in ir["layouts"] if any(v.get("evidence") for v in l["variants"]))
    lines = [f"# {ir['name']} — changelog", "", f"## Version 1 — {today}", ""]
    if len(sources) == 1:
        lines.append(f"- Created from `{sources[0]['filename']}` ({sources[0]['slides']} slides, retained).")
    else:
        total = sum(s["slides"] for s in sources)
        lines.append(f"- Created from {len(sources)} decks ({total} slides, retained): "
                     + ", ".join(f"`{s['filename']}` ({s['slides']})" for s in sources) + ".")
    lines += [
        f"- {len(ir['layouts'])} layouts ({used} used by slides), {out.variants} variants.",
        f"- Tokens: {len(ir['tokens']['color'])} colours, {len(ir['tokens']['font'])} fonts, "
        f"{len(ir['tokens']['type'])} type steps, {len(ir['tokens']['imageStyle'])} image styles.",
    ]
    if out.stripped:
        lines.append(f"- Removed from the stored copies: {', '.join(out.stripped)}.")
    for s in sources:
        if s.get("hiddenSlides"):
            lines.append(f"- Hidden slides in `{s['filename']}`: {', '.join(map(str, s['hiddenSlides']))}.")
    if out.duplicates:
        lines.append(f"- Skipped as duplicates: {', '.join(out.duplicates)}.")
    for w in out.warnings:
        lines.append(f"- Note: {w}")
    llm = [l["id"] for l in ir["layouts"] if l.get("labelledBy", {}).get("method") == "llm"]
    if llm:
        lines.append(f"- Purposes chosen by the LLM for: {', '.join(llm)}.")
    return "\n".join(lines) + "\n"
