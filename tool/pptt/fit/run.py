"""Training data, training, evaluation and choosing, over the templates of a repository.

    templates/<slug>/fit/examples.json    one profile per source slide (no text), with its variant
    templates/<slug>/fit/overrides.json   choices users corrected in /template-fill (profile only)
    templates/<slug>/fit/model.json       per-template biases, once there are enough examples
    fit/shared/model.json                 the shared weights, trained on every template
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from pptt import repo, schemas
from pptt.extract.build import keys_match
from pptt.extract.writer import assemble_folder, dump, write_split
from pptt.fit import model as M
from pptt.fit.content import content_from_profile, profile_from_reference, profile_from_shapes, profile_of
from pptt.fit.plan import plan as make_plan
from pptt.fit.score import FEATURES, PRIOR, Stats, TemplateFit, choose, display_envelope, slot_signature


class FitError(RuntimeError):
    pass


def shared_path(root: Path) -> Path:
    return root / "fit" / "shared" / "model.json"


def fit_dir(folder: Path) -> Path:
    return folder / "fit"


def _read(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("examples", [])


def examples(folder: Path, overrides: bool = True) -> list[dict]:
    out = _read(fit_dir(folder) / "examples.json")
    if overrides:
        out += _read(fit_dir(folder) / "overrides.json")
    return out


def write_examples(root: Path, folder: Path, items: list[dict], name: str = "examples.json") -> Path:
    doc = {"template": folder.name, "examples": items}
    errs = schemas.errors(repo.schema_dir(root), "fit-examples", doc)
    if errs:
        raise FitError(f"fit/{name} does not validate (this is a pptt bug): " + "; ".join(errs[:3]))
    p = fit_dir(folder) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dump(doc), encoding="utf-8")
    return p


# ---------------------------------------------------------------- examples from extraction

def source_examples(ir: dict, slides: list[tuple], ref_slides: list[tuple]) -> list[dict]:
    """Profiles for every non-hidden source slide.

    slides: [(source id, slide index, variant id, hidden, {slot id: ShapeInfo})] from retained decks;
    ref_slides: [(source id, variant dict, {slot id: slot features}, hidden)] from reference decks."""
    variants = {v["id"]: v for layout in ir["layouts"] for v in layout["variants"]}
    out = []
    for source, index, vid, hidden, shapes in slides:
        if hidden or vid not in variants:
            continue
        out.append({"variant": vid, "origin": "source", "source": source, "slide": index + 1,
                    "profile": profile_from_shapes(make_plan(variants[vid]), shapes)})
    for source, variant, slots, hidden in ref_slides:
        if hidden:
            continue
        out.append({"variant": variant["id"], "origin": "source", "source": source,
                    "profile": profile_from_reference(make_plan(variant), slots)})
    return out


# ---------------------------------------------------------------- rows for the models

def rows(tf: TemplateFit, items: list[dict], stats: Stats) -> list[M.Row]:
    ids = [c.id for c in tf.candidates]
    out: list[M.Row] = []
    for i, e in enumerate(items):
        y = tf.index(e["variant"])
        if y is None:
            continue
        content = content_from_profile(e["profile"])
        own = stats.without(items, i)      # an example must not vouch for itself
        out.append((np.array(tf.features(content, e["profile"], own), dtype=float), y, ids))
    return out


@dataclass
class Loaded:
    slug: str
    folder: Path
    ir: dict
    tf: TemplateFit
    items: list[dict]


def load_all(root: Path, slugs: list[str] | None = None) -> list[Loaded]:
    out = []
    tdir = repo.templates_dir(root)
    if not tdir.is_dir():
        return out
    for folder in sorted(p for p in tdir.iterdir() if (p / "template.json").is_file()):
        if slugs and folder.name not in slugs:
            continue
        ir = assemble_folder(folder)
        out.append(Loaded(folder.name, folder, ir, TemplateFit(ir), examples(folder)))
    return out


def load_model(root: Path, folder: Path | None) -> tuple[dict[str, float], dict[str, float]]:
    weights = dict(PRIOR)
    p = shared_path(root)
    if p.is_file():
        doc = json.loads(p.read_text(encoding="utf-8"))
        weights.update({k: float(v) for k, v in doc.get("weights", {}).items() if k in FEATURES})
    bias: dict[str, float] = {}
    if folder is not None and (fit_dir(folder) / "model.json").is_file():
        bias = json.loads((fit_dir(folder) / "model.json").read_text(encoding="utf-8")).get("bias", {})
    return weights, bias


# ---------------------------------------------------------------- training

@dataclass
class TrainReport:
    examples: int = 0
    templates: int = 0
    per_template: dict[str, str] = field(default_factory=dict)
    weights: dict[str, float] = field(default_factory=dict)
    files: list[Path] = field(default_factory=list)


def train(root: Path) -> TrainReport:
    """Retrain the shared model on every template, and per-template biases where there is enough data.
    Also writes each variant's envelope into its file."""
    loaded = load_all(root)
    rep = TrainReport()
    all_rows: list[M.Row] = []
    per: dict[str, list[M.Row]] = {}
    for t in loaded:
        stats = Stats.of(t.items)
        r = rows(t.tf, t.items, stats)
        per[t.slug] = r
        all_rows += r
        rep.examples += len(r)
        rep.templates += 1 if r else 0
    weights = M.train_shared(all_rows)
    rep.weights = weights
    sp = shared_path(root)
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(dump({"features": FEATURES, "prior": PRIOR, "weights": weights,
                        "trainedOn": {"examples": rep.examples, "templates": rep.templates}}), encoding="utf-8")
    rep.files.append(sp)
    for t in loaded:
        stats = Stats.of(t.items)
        doc: dict = {"template": t.slug, "examples": len(per[t.slug])}
        if M.eligible(stats.counts):
            doc["bias"] = M.train_bias(per[t.slug], weights)
            rep.per_template[t.slug] = f"trained on {len(per[t.slug])} examples"
        else:
            doc["bias"] = {}
            doc["note"] = (f"needs at least {M.MIN_EXAMPLES} examples and {M.MIN_PER_VARIANT} per used variant; "
                           "the shared model and envelopes are used alone")
            rep.per_template[t.slug] = "shared model only (too few examples)"
        mp = fit_dir(t.folder) / "model.json"
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(dump(doc), encoding="utf-8")
        rep.files.append(mp)
        if _write_envelopes(t.folder, t.ir, stats):
            rep.files.append(t.folder)
    return rep


def _write_envelopes(folder: Path, ir: dict, stats: Stats) -> bool:
    changed = False
    for layout in ir["layouts"]:
        for v in layout["variants"]:
            env = display_envelope(stats, v["id"])
            if env and v.get("envelope") != env:
                v["envelope"] = env
                changed = True
            elif not env and "envelope" in v:
                del v["envelope"]
                changed = True
    if changed:
        write_split(folder, ir)
    return changed


# ---------------------------------------------------------------- evaluation

@dataclass
class EvalReport:
    slug: str
    total: int = 0
    correct: int = 0
    interchangeable: int = 0     # correct, or a variant with the same slots (roles and boxes)
    no_overflow: int = 0
    folds: int = 0
    misses: list[dict] = field(default_factory=list)

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    @property
    def match_rate(self) -> float:
        return self.interchangeable / self.total if self.total else 0.0

    @property
    def no_overflow_rate(self) -> float:
        return self.no_overflow / self.total if self.total else 0.0


def evaluate(root: Path, slug: str, max_loo: int = 60, k: int = 5) -> EvalReport:
    """Held-out evaluation: leave-one-out (or k folds above `max_loo` examples). For each held-out
    slide, the envelopes, evidence, shared model and biases come only from the other slides (and the
    other templates); its content is rebuilt from its profile with neutral words."""
    loaded = load_all(root)
    target = next((t for t in loaded if t.slug == slug), None)
    if target is None:
        raise FitError(f"No template '{slug}'.")
    items = [e for e in target.items if target.tf.index(e["variant"]) is not None]
    rep = EvalReport(slug)
    if not items:
        return rep
    others: list[M.Row] = []
    for t in loaded:
        if t.slug != slug:
            others += rows(t.tf, t.items, Stats.of(t.items))
    n = len(items)
    folds = [[i] for i in range(n)] if n <= max_loo else [list(range(j, n, k)) for j in range(k)]
    rep.folds = len(folds)
    sig = {c.id: slot_signature(c.variant) for c in target.tf.candidates}
    for held in folds:
        train_items = [e for i, e in enumerate(items) if i not in held]
        stats = Stats.of(train_items)
        weights = M.train_shared(others + rows(target.tf, train_items, stats))
        bias = M.train_bias(rows(target.tf, train_items, stats), weights) if M.eligible(stats.counts) else {}
        for i in held:
            e = items[i]
            content = content_from_profile(e["profile"])
            ch = choose(target.tf, content, stats, weights, bias)
            rep.total += 1
            ok = ch.variant == e["variant"]
            rep.correct += ok
            same = ok or keys_match(sig.get(ch.variant), sig.get(e["variant"]))
            rep.interchangeable += same
            rep.no_overflow += not ch.features["any_overflow"]
            if not ok:
                rep.misses.append({"slide": e.get("slide"), "source": e.get("source"), "expected": e["variant"],
                                   "chosen": ch.variant, "interchangeable": bool(same)})
    return rep


# ---------------------------------------------------------------- choosing for new content

def choose_for(root: Path, slug: str, slides: list[dict]) -> tuple[TemplateFit, Stats, list]:
    from pptt.fit.content import normalise
    folder = repo.templates_dir(root) / slug
    if not (folder / "template.json").is_file():
        raise FitError(f"No template '{slug}' in templates/.")
    ir = assemble_folder(folder)
    tf = TemplateFit(ir)
    stats = Stats.of(examples(folder))
    weights, bias = load_model(root, folder)
    out = []
    for slide in slides:
        content = normalise(slide)
        if content.get("variant") and tf.index(content["variant"]) is None:
            raise FitError(f"'{content['variant']}' is not a variant of {slug}.")
        out.append((content, choose(tf, content, stats, weights, bias)))
    return tf, stats, out


def add_override(root: Path, slug: str, slide: dict, variant: str) -> Path:
    """Record that the user preferred `variant` for this content: its profile only, no text."""
    from pptt.fit.content import normalise
    folder = repo.templates_dir(root) / slug
    ir = assemble_folder(folder)
    if TemplateFit(ir).index(variant) is None:
        raise FitError(f"'{variant}' is not a variant of {slug}.")
    items = _read(fit_dir(folder) / "overrides.json")
    items.append({"variant": variant, "origin": "override", "profile": profile_of(normalise(slide))})
    return write_examples(root, folder, items, "overrides.json")
