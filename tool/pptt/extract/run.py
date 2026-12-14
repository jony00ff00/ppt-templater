"""`pptt extract --new`: retained and reference-only decks → a new template folder.

Several decks are read together: layouts that match across decks are merged and slides with the
same structure become one variant, so five decks from one brand give one template without
duplicate variants.

Retained decks give the template its layouts, decorations and tokens, and are stored (stripped)
under sources/. Reference-only decks pass through the allow-list serializer
(pptt.retention.features) in memory: they add structure only (new variants, or evidence for
existing ones), their colours, fonts and sizes become suggestions, and the files are destroyed.
They are processed only in a Claude Code cloud session unless pptt.toml says otherwise.

Order of work, so that a stop at any point leaves the repository unchanged:
  1. convert each retained deck to .pptx if needed and strip notes / comments / properties (into a
     temp folder); a deck identical to another (same stripped bytes) is skipped;
  2. read each reference-only deck into its content-free features; a deck seen before (same HMAC)
     is skipped. If this fails, every reference deck is destroyed and logged as failed_purged;
  3. extract from the stripped copies, which are exactly what will be stored, then merge in the
     reference features;
  4. if the LLM must still label a layout and answers asynchronously (host provider), stop
     with "pending" and write nothing (the decks stay for the re-run);
  5. validate, then write templates/<slug>/, store the stripped retained decks under sources/<slug>/,
     destroy the reference decks, and only then remove the retained originals from the inbox.
"""

from __future__ import annotations

import datetime as dt
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from pptt import repo, schemas
from pptt.config import Config
from pptt.env import ReferenceOnlyNotAllowedHere, require_cloud_for_reference
from pptt.extract.build import DeckMismatch, build_ir_many, label_layouts, name_variants, slugify, unique
from pptt.extract.deck import DeckError, open_deck, to_pptx
from pptt.extract.writer import dump, write_split
from pptt.ooxml.strip import strip
from pptt.privacy import Origin, reference_hmac, sha256


class ExtractError(RuntimeError):
    pass


class ReferenceNotAllowed(ExtractError):
    """Reference-only decks outside a cloud session (when pptt.toml requires one)."""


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
    fit: str = ""
    decks: list[str] = field(default_factory=list)          # retained deck file names
    references: list[str] = field(default_factory=list)     # "reference deck #n" labels
    reference_matched: int = 0       # reference slides that matched an existing variant
    reference_new: int = 0           # variants added from reference decks
    suggestions: int = 0
    duplicates: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)


def pick_decks(root: Path, names: list[str] | None) -> tuple[list[Path], list[Path]]:
    """(retained, reference-only) decks to extract: the named ones, or every deck waiting."""
    retain, reference = repo.retain_inbox(root), repo.reference_inbox(root)
    if names:
        kept, ref = [], []
        for name in names:
            if (reference / name).is_file():
                ref.append(reference / name)
            elif (retain / name).is_file():
                kept.append(retain / name)
            else:
                raise ExtractError(f"No deck named {name!r} is waiting. See `pptt inbox list`.")
        return list(dict.fromkeys(kept)), list(dict.fromkeys(ref))

    def waiting(d: Path) -> list[Path]:
        return sorted(p for p in d.iterdir() if p.is_file() and repo.is_office_file(p)) if d.is_dir() else []

    kept, ref = waiting(retain), waiting(reference)
    if not kept and not ref:
        raise ExtractError("No decks are waiting. Add one with `pptt inbox add <file> --retain` or `--reference`.")
    return kept, ref


def labeller(cfg: Config, provider=None, origin: Origin = Origin.RETAINED):
    from pptt.llm import run_task
    used: dict = {}

    def ask(payload: dict):
        res = run_task(cfg, "label_purpose", payload, origin, provider=provider)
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


def namer(cfg: Config, provider=None, origin: Origin = Origin.RETAINED):
    """Variant names from the LLM; ("", "") tells the extractor to use its structural names."""
    from pptt.llm import run_task

    def ask(payload: dict):
        if provider is None and cfg.llm_for("name_layout").provider == "none":
            return "", ""
        res = run_task(cfg, "name_layout", payload, origin, provider=provider)
        if res.status == "pending":
            return None
        if res.status == "ok" and res.data:
            return res.data["name"], res.data["id"]
        return "", ""

    return ask


def _read_references(cfg: Config, paths: list[Path], work: Path, first_id: int, known: set[str]):
    """Features of each reference deck, in memory. Returns [(source id, label, hmac, slides, features)], skipped."""
    from pptt.retention.features import reference_features
    out, skipped = [], []
    n = 0
    for path in paths:
        data = path.read_bytes()
        h = reference_hmac(data, cfg.hmac_salt)
        del data
        if h in known:
            skipped.append(h)
            continue
        known.add(h)
        n += 1
        sid = f"src-{first_id + n - 1}"
        label = f"reference deck #{n}"
        dwork = work / f"r{n}"
        dwork.mkdir()
        deck = open_deck(path, dwork, cfg.canvas_base_width_px)
        feats = reference_features(deck, sid, repo.schema_dir(cfg.root))
        out.append((sid, label, h, deck.slide_count, feats))
        del deck
        shutil.rmtree(dwork, ignore_errors=True)   # a converted .ppt copy, if any
    return out, skipped


def _destroy_references(cfg: Config, paths: list[Path], status: str, hmacs: dict[Path, str] | None = None) -> None:
    from pptt.retention.purge import destroy, log_failure, record
    recs = []
    for i, p in enumerate(paths, start=1):
        if status == "failed_purged" and p.exists():
            h = (hmacs or {}).get(p) or reference_hmac(p.read_bytes(), cfg.hmac_salt)
            recs.append(record(f"src-{i}", f"reference deck #{i}", h, None, "failed_purged"))
        destroy(p)
    if recs:
        log_failure(cfg.root, recs)


def extract_new(cfg: Config, name: str, deck_names: list[str] | str | None = None, provider=None) -> Outcome:
    root = cfg.root
    slug = slugify(name, "template")
    folder = repo.templates_dir(root) / slug
    if folder.exists():
        raise ExtractError(f"templates/{slug} already exists. Adding decks to a template arrives in M7 (/template-add).")
    if isinstance(deck_names, str):
        deck_names = [deck_names]
    originals, ref_paths = pick_decks(root, deck_names)
    if ref_paths:
        try:
            require_cloud_for_reference(cfg.require_cloud_for_reference)
        except ReferenceOnlyNotAllowedHere as e:
            raise ReferenceNotAllowed(str(e)) from e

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

        # Reference-only decks: features in memory; on any failure every one is destroyed.
        refs: list = []
        skipped: list = []
        try:
            if ref_paths:
                (work / "ref").mkdir()
                refs, skipped = _read_references(cfg, ref_paths, work / "ref", len(loaded) + 1, set())
        except Exception as e:
            _destroy_references(cfg, ref_paths, "failed_purged")
            raise ExtractError(f"A reference-only deck could not be read ({type(e).__name__}); every reference "
                               "deck in this run was deleted and logged in .pptt/purge-log.json. Nothing was written.") from e
        duplicates += ["a reference deck (same as another)" for _ in skipped]

        try:
            ir, blobs, waiting, out, fit_slides = _build(cfg, slug, name, loaded, refs, provider)
        except DeckMismatch as e:
            if ref_paths:
                _destroy_references(cfg, ref_paths, "failed_purged")
            raise ExtractError(str(e)) from e
        out.duplicates = duplicates
        if waiting:
            return out
        errs = schemas.errors(repo.schema_dir(root), "template-ir", ir)
        if errs:
            if ref_paths:
                _destroy_references(cfg, ref_paths, "failed_purged")
            raise ExtractError("The extracted template does not validate (this is a pptt bug): " + "; ".join(errs[:5]))

        from pptt.retention.purge import record
        from pptt.retention.suggestions import collect
        suggestions = {"template": slug, "suggestions": []}
        for sid, label, h, slides, feats in refs:
            out.suggestions += collect(ir, feats, label, suggestions)

        sources = []
        for i, (original, deck, stripped_path, stored, res, data) in enumerate(loaded, start=1):
            src = {
                "id": f"src-{i}", "retention": "retained", "filename": stored,
                "path": f"{cfg.sources_path.rstrip('/')}/{slug}/{stored}",
                "sha256": sha256(data), "slides": deck.slide_count, "addedInVersion": 1,
                "stripped": res.stripped, "hiddenSlides": res.hidden_slides,
            }
            if out.llm_used:
                src["llm"] = dict(out.llm_used)
            sources.append(src)
        for sid, label, h, slides, feats in refs:
            sources.append(record(sid, label, h, slides))
        sources_doc = {"template": slug, "sources": sources}
        for doc, schema in ((sources_doc, "sources"), (suggestions, "suggestions")):
            errs = schemas.errors(repo.schema_dir(root), schema, doc)
            if errs:
                if ref_paths:
                    _destroy_references(cfg, ref_paths, "failed_purged")
                raise ExtractError(f"{schema}.json does not validate (this is a pptt bug): " + "; ".join(errs[:5]))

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
            if refs:
                (folder / "suggestions.json").write_text(dump(suggestions), encoding="utf-8")
                out.files.append(folder / "suggestions.json")
            for src, item in zip(sources, loaded):
                dest = root / src["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(item[2], dest)
                out.files.append(dest)
            from pptt.fit.run import source_examples, train, write_examples
            out.files.append(write_examples(root, folder, source_examples(ir, *fit_slides)))
            rep = train(root)
            out.files += [p for p in rep.files if p.is_file()]
            out.fit = rep.per_template.get(slug, "")
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            shutil.rmtree(root / cfg.sources_path / slug, ignore_errors=True)
            if ref_paths:
                _destroy_references(cfg, ref_paths, "failed_purged")
            raise
        if ref_paths:
            _destroy_references(cfg, ref_paths, "purged")
    for original in originals:
        original.unlink()
    out.folder = folder
    return out


def _build(cfg: Config, slug: str, name: str, loaded: list, refs: list, provider):
    """The IR from retained decks (or neutral tokens), with reference features merged in."""
    from pptt.retention.merge import add_reference, neutral_ir
    ask, used = labeller(cfg, provider)
    extras: dict = {}
    if loaded:
        decks = [(item[1], f"src-{i}") for i, item in enumerate(loaded, start=1)]
        ir, blobs, waiting = build_ir_many(decks, slug, name, ask, extras, namer(cfg, provider))
    else:
        aspect = refs[0][4]["slideSize"]["aspect"]
        ir, blobs, waiting = neutral_ir(slug, name, aspect, cfg.canvas_base_width_px), {}, []
    matched = created = 0
    ref_examples: list = []
    if refs:
        for sid, label, h, slides, feats in refs:
            if feats["slideSize"]["aspect"] != ir["canvas"]["aspect"]:
                raise DeckMismatch(f"{label} is {feats['slideSize']['aspect']} but the template is "
                                   f"{ir['canvas']['aspect']}; decks of one template need the same slide size.")
        ref_ask, ref_used = labeller(cfg, provider, Origin.REFERENCE)
        shim = SimpleNamespace(canvas=SimpleNamespace(aspect=ir["canvas"]["aspect"]))
        for sid, label, h, slides, feats in refs:
            got: list = []
            new_layouts, m, c = add_reference(ir, feats, label, got)
            ref_examples += [(sid, v, slots, hidden) for v, slots, hidden in got]
            matched, created = matched + m, created + c
            waiting += label_layouts(new_layouts, shim, ref_ask)
            waiting += name_variants(new_layouts, shim, namer(cfg, provider, Origin.REFERENCE))
            for layout in new_layouts:
                layout.setdefault("purpose", "other")
                layout.setdefault("labelledBy", {"method": "rules"})
        used.update(ref_used)
        # layouts in IR key order (the writer keeps layoutOrder from this list)
        ir["layouts"] = [{"id": l["id"], "name": l["name"], "purpose": l.get("purpose", "other"),
                          "labelledBy": l.get("labelledBy", {"method": "rules"}), "variants": l["variants"]}
                         for l in ir["layouts"]]
    out = Outcome("pending" if waiting else "written", template=slug,
                  slides=sum(item[1].slide_count for item in loaded) + sum(r[3] for r in refs),
                  layouts=len(ir["layouts"]), variants=sum(len(l["variants"]) for l in ir["layouts"]),
                  pending_layouts=waiting, stripped=sorted({x for item in loaded for x in item[4].stripped}),
                  llm_used=used or None, decks=[item[0].name for item in loaded],
                  references=[r[1] for r in refs], reference_matched=matched, reference_new=created,
                  warnings=extras.get("warnings", []))
    return ir, blobs, waiting, out, (extras.get("examples", []), ref_examples)


def changelog(ir: dict, sources: list[dict], out: Outcome) -> str:
    today = dt.date.today().isoformat()
    used = sum(1 for l in ir["layouts"] if any(v.get("evidence") for v in l["variants"]))
    kept = [s for s in sources if s["retention"] == "retained"]
    refs = [s for s in sources if s["retention"] == "reference_only"]
    lines = [f"# {ir['name']} — changelog", "", f"## Version 1 — {today}", ""]
    if len(kept) == 1:
        lines.append(f"- Created from `{kept[0]['filename']}` ({kept[0]['slides']} slides, retained).")
    elif kept:
        total = sum(s["slides"] for s in kept)
        lines.append(f"- Created from {len(kept)} decks ({total} slides, retained): "
                     + ", ".join(f"`{s['filename']}` ({s['slides']})" for s in kept) + ".")
    if refs:
        lines.append(f"- Structure learned from {len(refs)} reference-only deck{'s' if len(refs) != 1 else ''} "
                     f"({', '.join(s['label'] for s in refs)}), then deleted: {out.reference_new} new variants, "
                     f"{out.reference_matched} slides matched existing ones.")
        if not kept:
            lines.append("- No retained deck: the template starts from neutral colours and fonts.")
        if out.suggestions:
            lines.append(f"- {out.suggestions} colour, font or size suggestions to review (`/template-suggestions`).")
    lines += [
        f"- {len(ir['layouts'])} layouts ({used} used by slides), {out.variants} variants.",
        f"- Tokens: {len(ir['tokens']['color'])} colours, {len(ir['tokens']['font'])} fonts, "
        f"{len(ir['tokens']['type'])} type steps, {len(ir['tokens']['imageStyle'])} image styles.",
    ]
    if out.stripped:
        lines.append(f"- Removed from the stored copies: {', '.join(out.stripped)}.")
    for s in kept:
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
