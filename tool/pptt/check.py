"""`pptt check`: is a template valid, does it render, and does it still look like its sources?

For each template:
  1. assemble and validate the IR;
  2. render every variant to HTML, empty (with slot hints) and filled with sample content;
  3. screenshot the sample renders and compare with the committed previews/ (regression);
  4. for retained decks present in sources/ (not just LFS pointers), compare with LibreOffice:
     - empty layouts: each layout's own background and graphics (gate: SSIM >= 0.90);
     - filled slides: each slide's variant filled with that slide's own content (reported).
Output goes to out/check/<slug>/ (git-ignored): HTML, PNGs, side-by-side images, report.md.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pptt import repo, schemas
from pptt.extract.writer import AssembleError, assemble_folder

EMPTY_LAYOUT_MIN = 0.90
FILLED_SLIDE_WARN = 0.85
PREVIEW_MIN = 0.98
PREVIEW_WIDTH = 640
CHECK_WIDTH = 960


@dataclass
class Result:
    template: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    variants: int = 0
    previews: dict[str, float | None] = field(default_factory=dict)       # path -> ssim (None = new)
    empty_layouts: dict[str, float] = field(default_factory=dict)
    slides: list[dict] = field(default_factory=list)
    fit: dict = field(default_factory=dict)
    out_dir: Path | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


def _is_lfs_pointer(path: Path) -> bool:
    with path.open("rb") as f:
        return f.read(40).startswith(b"version https://git-lfs")


def render_all(ir: dict, out: Path, assets: Path) -> list[tuple[str, str, Path, Path]]:
    """Write empty and sample HTML for every variant. Returns (layout, variant, empty, sample) paths."""
    from pptt.render.content import sample
    from pptt.render.html import render_variant_page
    url = assets.resolve().as_uri() + "/"
    done = []
    for layout in ir["layouts"]:
        for v in layout["variants"]:
            d = out / "variants" / layout["id"]
            d.mkdir(parents=True, exist_ok=True)
            empty = d / f"{v['id']}.html"
            empty.write_text(render_variant_page(ir, v, None, mode="preview", asset_url=url), encoding="utf-8")
            filled = d / f"{v['id']}.sample.html"
            filled.write_text(render_variant_page(ir, v, sample(v, ir), mode="bare", asset_url=url), encoding="utf-8")
            done.append((layout["id"], v["id"], empty, filled))
    return done


def _aspect(ir: dict) -> float:
    return ir["canvas"]["baseWidthPx"] / ir["canvas"]["baseHeightPx"]


def check_template(root: Path, slug: str, *, update_previews: bool = False, fidelity: bool = True,
                   browser=None) -> Result:
    folder = repo.templates_dir(root) / slug
    res = Result(slug)
    out = root / "out" / "check" / slug
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    res.out_dir = out
    try:
        ir = assemble_folder(folder)
    except AssembleError as e:
        res.errors.append(str(e))
        return res
    for err in schemas.errors(repo.schema_dir(root), "template-ir", ir):
        res.errors.append(f"template IR: {err}")
    if res.errors:
        return res
    for name, schema in (("sources.json", "sources"), ("suggestions.json", "suggestions")):
        p = folder / name
        if p.exists():
            for err in schemas.errors(repo.schema_dir(root), schema, json.loads(p.read_text())):
                res.errors.append(f"{name}: {err}")
    for name in ("examples.json", "overrides.json"):
        p = folder / "fit" / name
        if p.exists():
            for err in schemas.errors(repo.schema_dir(root), "fit-examples", json.loads(p.read_text())):
                res.errors.append(f"fit/{name}: {err}")
    if res.errors:
        return res
    _sources_integrity(root, folder, res)
    _fit(root, slug, res)

    try:
        rendered = render_all(ir, out, folder / "assets")
    except Exception as e:  # a renderer crash is a failed check, with the reason
        res.errors.append(f"rendering failed: {type(e).__name__}: {e}")
        return res
    res.variants = len(rendered)

    if browser is None:
        res.notes.append("Screenshots skipped: no browser (install Playwright and Chromium; see `pptt doctor`).")
        return res
    from pptt.render.shots import ssim
    aspect = _aspect(ir)
    prev_dir = folder / "previews"
    for lid, vid, empty, filled in rendered:
        shot = browser.shoot(filled, out / "previews" / lid / f"{vid}.png", PREVIEW_WIDTH, aspect)
        browser.shoot(empty, out / "previews" / lid / f"{vid}.empty.png", PREVIEW_WIDTH, aspect)
        committed = prev_dir / lid / f"{vid}.png"
        key = f"{lid}/{vid}"
        if committed.exists():
            score = ssim(committed, shot, color=True)
            res.previews[key] = round(score, 4)
            if score < PREVIEW_MIN:
                res.warnings.append(f"preview {key} changed (SSIM {score:.3f}); review it, then run "
                                    "`pptt check --update-previews`")
        else:
            res.previews[key] = None
        if update_previews:
            committed.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(shot, committed)
    if update_previews:
        keep = {f"{lid}/{vid}.png" for lid, vid, _, _ in rendered}
        for p in prev_dir.rglob("*.png") if prev_dir.exists() else []:
            if p.relative_to(prev_dir).as_posix() not in keep:
                p.unlink()
    if any(v is None for v in res.previews.values()) and not update_previews:
        res.notes.append("Some variants have no committed preview yet; `pptt check --update-previews` adds them.")

    if fidelity:
        _fidelity(root, folder, ir, res, out, browser)
    (out / "report.md").write_text(report_markdown(res), encoding="utf-8")
    return res


FIT_MIN = 0.80
NO_OVERFLOW_MIN = 0.95


def _fit(root: Path, slug: str, res: Result) -> None:
    """Held-out evaluation of variant choices (PLAN section 8); a warning below the targets."""
    from pptt.fit.run import evaluate
    rep = evaluate(root, slug)
    if not rep.total:
        return
    res.fit = {"examples": rep.total, "accuracy": round(rep.accuracy, 3), "matchRate": round(rep.match_rate, 3),
               "noOverflowRate": round(rep.no_overflow_rate, 3)}
    if rep.match_rate < FIT_MIN:
        res.warnings.append(f"content fit: only {rep.match_rate:.0%} of {rep.total} held-out slides got their own "
                            f"(or an interchangeable) variant; `pptt fit eval {slug}` lists them")
    if rep.no_overflow_rate < NO_OVERFLOW_MIN:
        res.warnings.append(f"content fit: {1 - rep.no_overflow_rate:.0%} of held-out slides overflow their slots")


def _sources_integrity(root: Path, folder: Path, res: Result) -> None:
    """Retained decks are present with the registered hash; nothing unregistered sits beside them;
    no file matches a reference-only deck's fingerprint; variants name only known sources."""
    from pptt.config import load
    from pptt.privacy import reference_hmac, sha256
    src_file = folder / "sources.json"
    if not src_file.exists():
        return
    sources = json.loads(src_file.read_text())["sources"]
    cfg = load(root)
    registered = set()
    hmacs = {s["hmac"] for s in sources if s["retention"] == "reference_only"}
    for s in sources:
        if s["retention"] != "retained":
            continue
        registered.add(s["path"])
        p = root / s["path"]
        if not p.exists():
            res.errors.append(f"{s['id']}: {s['path']} is registered but missing")
        elif _is_lfs_pointer(p):
            res.notes.append(f"{s['id']}: {s['path']} is not checked out (Git LFS pointer); hash not verified.")
        elif sha256(p.read_bytes()) != s["sha256"]:
            res.errors.append(f"{s['id']}: {s['path']} does not match the sha256 in sources.json")
    slug_dir = root / cfg.sources_path / folder.name
    for p in sorted(slug_dir.rglob("*")) if slug_dir.is_dir() else []:
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel not in registered:
            res.errors.append(f"{rel} is not registered as a retained deck in sources.json")
        if hmacs and not _is_lfs_pointer(p) and reference_hmac(p.read_bytes(), cfg.hmac_salt) in hmacs:
            res.errors.append(f"{rel} is a deck recorded as reference-only and purged: it must not be stored")
    ids = {s["id"] for s in sources}
    ir = assemble_folder(folder)
    unknown = sorted({sid for l in ir["layouts"] for v in l["variants"] for sid in v.get("sources", [])} - ids)
    if unknown:
        res.errors.append(f"variants refer to sources not in sources.json: {', '.join(unknown)}")


def _fidelity(root: Path, folder: Path, ir: dict, res: Result, out: Path, browser) -> None:
    from pptt.doctor import find_soffice
    if not find_soffice():
        res.notes.append("Fidelity checks skipped: LibreOffice is not installed.")
        return
    src_file = folder / "sources.json"
    if not src_file.exists():
        return
    sources = [s for s in json.loads(src_file.read_text())["sources"] if s.get("retention") == "retained"]
    for src in sources:
        path = root / src["path"]
        if not path.exists() or _is_lfs_pointer(path):
            res.notes.append(f"Fidelity for {src['filename']} skipped: the deck is not checked out "
                             "(run `git lfs pull`).")
            continue
        _fidelity_one(path, src, ir, res, out / "fidelity" / src["id"], browser)


def _fidelity_one(deck_path: Path, src: dict, ir: dict, res: Result, out: Path, browser) -> None:
    from pptx import Presentation
    from pptt.extract.build import build_ir, match_variant
    from pptt.extract.deck import open_deck
    from pptt.render.content import from_slide
    from pptt.render.html import render_variant_page
    from pptt.render.shots import deck_to_pngs, side_by_side, ssim

    out.mkdir(parents=True, exist_ok=True)
    width = CHECK_WIDTH
    aspect = _aspect(ir)
    url = (out.parents[2] / "assets").resolve().as_uri() + "/"  # out = out/check/<slug>/fidelity/<id>
    with tempfile.TemporaryDirectory() as tmp:
        deck = open_deck(deck_path, Path(tmp), ir["canvas"]["baseWidthPx"])
        extras: dict = {}
        # The deck's own IR gives slide → variant and layout bases; the template's IR (which may
        # have been curated since) supplies tokens and the variants actually drawn.
        own, _, _ = build_ir(deck, ir["id"], ir.get("name", ir["id"]), src["id"],
                             lambda p: ("other", {"method": "rules"}), extras)
        own_assets = {a["id"] for a in own.get("assets", [])}
        missing = own_assets - {a["id"] for a in ir.get("assets", [])}
        if missing:
            res.notes.append(f"{src['filename']}: {len(missing)} master/layout image(s) are not template assets.")
        render_ir = {**ir, "tokens": ir["tokens"]}

        # Empty layouts: one empty slide per layout, through LibreOffice.
        prs = Presentation(str(deck.path))
        lst = prs.slides._sldIdLst
        for sid in list(lst):
            prs.part.drop_rel(sid.rId)
            lst.remove(sid)
        order = [l["id"] for l in own["layouts"]]
        for master in prs.slide_masters:
            for layout in master.slide_layouts:
                prs.slides.add_slide(layout)
        empty_deck = Path(tmp) / "empty-layouts.pptx"
        prs.save(empty_deck)
        lo_empty = deck_to_pngs(empty_deck, out / "lo-empty", width)
        for k, lid in enumerate(order):
            if k >= len(lo_empty):
                break
            base = extras["bases"][lid]
            f = out / f"empty-{lid}.html"
            f.write_text(render_variant_page(render_ir, base, None, mode="bare", asset_url=url), encoding="utf-8")
            png = browser.shoot(f, out / f"empty-{lid}.png", width, aspect)
            score = ssim(lo_empty[k], png)
            res.empty_layouts[lid] = round(score, 4)
            side_by_side(lo_empty[k], png, out / f"compare-empty-{lid}.png")
            if score < EMPTY_LAYOUT_MIN:
                res.errors.append(f"empty layout {lid} differs from LibreOffice's render (SSIM {score:.3f} "
                                  f"< {EMPTY_LAYOUT_MIN}); see {out.name}/compare-empty-{lid}.png")

        # Filled slides.
        # Slides map to template variants by structure: merging decks or curating may rename variants.
        own_variants = {(l["id"], v["id"]): v for l in own["layouts"] for v in l["variants"]}
        lo = deck_to_pngs(deck.path, out / "lo", width)
        visible = [s for s in sorted(extras.get("slides", []), key=lambda s: s[0]) if not s[3]]
        for k, (idx, lid, vid, _hidden, shapes) in enumerate(visible):
            if k >= len(lo):
                break
            ownv = own_variants.get((lid, vid))
            v = match_variant(ir, lid, ownv) if ownv else None
            if v is None:
                res.notes.append(f"{src['filename']} slide {idx + 1}: its variant {lid}/{vid} is no longer in the template.")
                continue
            content = from_slide(shapes)
            f = out / f"slide-{idx + 1}.html"
            f.write_text(render_variant_page(render_ir, v, content, mode="bare", asset_url=url), encoding="utf-8")
            png = browser.shoot(f, out / f"slide-{idx + 1}.png", width, aspect)
            score = ssim(lo[k], png)
            side_by_side(lo[k], png, out / f"compare-slide-{idx + 1}.png")
            roles = {e.get("role") for e in v["elements"] if e["kind"] == "slot"}
            tl = next(l["id"] for l in ir["layouts"] if any(x is v for x in l["variants"]))
            entry = {"source": src["id"], "slide": idx + 1, "variant": f"{tl}/{v['id']}", "ssim": round(score, 4)}
            if roles & {"chart", "table", "embedded", "media"}:
                entry["note"] = "contains a chart/table/embedded object, drawn as a placeholder"
            res.slides.append(entry)
            if score < FILLED_SLIDE_WARN and "note" not in entry:
                res.warnings.append(f"{src['filename']} slide {idx + 1} renders differently from LibreOffice "
                                    f"(SSIM {score:.3f}); see compare-slide-{idx + 1}.png")


def report_markdown(res: Result) -> str:
    lines = [f"# pptt check: {res.template}", "",
             f"**{'OK' if res.ok else 'FAILED'}**: {res.variants} variants rendered.", ""]
    for title, items in (("Errors", res.errors), ("Warnings", res.warnings), ("Notes", res.notes)):
        if items:
            lines += [f"## {title}", ""] + [f"- {x}" for x in items] + [""]
    if res.fit:
        f = res.fit
        lines += ["## Content fit (held-out slides)", "",
                  f"- {f['examples']} slides: same variant {f['accuracy']:.0%}, same or interchangeable "
                  f"{f['matchRate']:.0%}, no overflow {f['noOverflowRate']:.0%}", ""]
    if res.empty_layouts:
        lines += ["## Empty layouts vs LibreOffice", "", "| Layout | SSIM |", "|---|---|"]
        lines += [f"| {k} | {v:.3f} |" for k, v in res.empty_layouts.items()] + [""]
    if res.slides:
        lines += ["## Slides vs LibreOffice", "", "| Slide | Variant | SSIM | Note |", "|---|---|---|---|"]
        lines += [f"| {s['slide']} | {s['variant']} | {s['ssim']:.3f} | {s.get('note', '')} |" for s in res.slides] + [""]
    return "\n".join(lines) + "\n"


def run(root: Path, slugs: list[str] | None = None, **kw) -> list[Result]:
    tdir = repo.templates_dir(root)
    all_slugs = sorted(p.name for p in tdir.iterdir() if (p / "template.json").exists()) if tdir.exists() else []
    targets = slugs or all_slugs
    browser = None
    results = []
    try:
        from pptt.render.shots import Browser, RenderUnavailable
        try:
            browser = Browser()
        except RenderUnavailable:
            browser = None
        for slug in targets:
            if slug not in all_slugs:
                r = Result(slug)
                r.errors.append(f"no template folder templates/{slug}/")
                results.append(r)
                continue
            results.append(check_template(root, slug, browser=browser, **kw))
    finally:
        if browser is not None:
            browser.close()
    return results
