"""The `pptt` command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pptt import __version__, corpus, doctor, guards, inbox, initcmd, repo
from pptt.config import ConfigError, apply_overrides, load
from pptt.env import ReferenceOnlyNotAllowedHere

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_PENDING = 0, 1, 2, 3


def _config(args):
    root = repo.find_root()
    cfg = load(root)
    return apply_overrides(cfg, args.llm_provider, args.llm_model, args.llm_base_url, args.llm_api_key_env)


# ---------------------------------------------------------------- commands

def cmd_init(args) -> int:
    root = repo.find_root()
    for line in initcmd.run(root):
        print(f"- {line}")
    return EXIT_OK


def cmd_doctor(args) -> int:
    root = repo.find_root()
    checks = doctor.run(root, ci=args.ci)
    width = max(len(c.name) for c in checks)
    for c in checks:
        print(f"[{c.status:>4}] {c.name:<{width}}  {c.detail}")
    failed = [c for c in checks if c.status == doctor.FAIL]
    print(f"\n{len(failed)} problem(s)." if failed else "\nAll required checks passed.")
    return EXIT_FAIL if failed else EXIT_OK


def cmd_guard(args) -> int:
    root = repo.find_root()
    findings = guards.check(root, args.mode)
    if not findings:
        print(f"guard {args.mode}: ok")
        return EXIT_OK
    print(f"guard {args.mode}: {len(findings)} problem(s) — nothing with content may reach this public repo:")
    for f in findings:
        print(f"  {f}")
    return EXIT_FAIL


def cmd_inbox_list(args) -> int:
    root = repo.find_root()
    items = inbox.list_items(root)
    if not items:
        print("Inbox is empty.")
        return EXIT_OK
    for it in items:
        print(f"{it.mode:<15} {it.size:>12,} bytes  {it.name}")
    return EXIT_OK


def cmd_inbox_add(args) -> int:
    cfg = _config(args)
    mode = "reference" if args.reference else "retain"
    try:
        dest = inbox.add(cfg, Path(args.path), mode)
    except ReferenceOnlyNotAllowedHere as e:
        print(e, file=sys.stderr)
        return EXIT_FAIL
    except (FileNotFoundError, FileExistsError, ValueError) as e:
        print(f"Cannot add: {e}", file=sys.stderr)
        return EXIT_FAIL
    print(f"Added {dest.name} to inbox/{mode}/")
    return EXIT_OK


def cmd_inbox_remove(args) -> int:
    root = repo.find_root()
    try:
        p = inbox.remove(root, args.name)
    except (FileNotFoundError, ValueError) as e:
        print(f"Cannot remove: {e}", file=sys.stderr)
        return EXIT_FAIL
    print(f"Removed {p.name} from {p.parent.relative_to(root)}/")
    return EXIT_OK


def cmd_extract(args) -> int:
    from pptt.extract.run import ExtractError, ReferenceNotAllowed, extract_new
    from pptt.privacy import PrivacyViolation
    cfg = _config(args)
    try:
        out = extract_new(cfg, args.new, args.deck)
    except ReferenceNotAllowed as e:
        print(e, file=sys.stderr)
        return EXIT_USAGE
    except (ExtractError, PrivacyViolation) as e:
        print(f"Cannot extract: {e}", file=sys.stderr)
        return EXIT_FAIL
    if out.status == "pending":
        print(f"Waiting for the LLM on {len(out.pending_layouts)} layout(s) or variant(s): {', '.join(out.pending_layouts)}.")
        print("Nothing was written. Answer the tasks listed by `pptt llm pending`, then run this command again.")
        return EXIT_PENDING
    rel = out.folder.relative_to(cfg.root)
    n = len(out.decks) + len(out.references)
    if n == 1:
        print(f"Created {rel}/ from a {out.slides}-slide deck: {out.layouts} layouts, {out.variants} variants.")
    else:
        print(f"Created {rel}/ from {n} decks ({out.slides} slides): "
              f"{out.layouts} layouts, {out.variants} variants.")
    if out.references:
        print(f"Reference-only: {', '.join(out.references)} read for structure and deleted "
              f"({out.reference_new} new variants, {out.reference_matched} slides matched existing ones).")
        if out.suggestions:
            print(f"{out.suggestions} colour, font or size suggestions are waiting in {rel}/suggestions.json "
                  "(review them with /template-suggestions or `pptt suggestions`).")
    if out.decks:
        print("These retained decks will be public once pushed: " + ", ".join(out.decks) + ".")
    for d in out.duplicates:
        print(f"Skipped a duplicate: {d}.")
    for w in out.warnings:
        print(f"Note: {w}")
    if out.stripped:
        print(f"Removed from the stored copies: {', '.join(out.stripped)}.")
    print("Review the folder, then commit it on a template/ branch (the pre-commit guard checks it).")
    return EXIT_OK


def cmd_summary(args) -> int:
    from pptt.extract.writer import AssembleError
    from pptt.summary import summary
    root = repo.find_root()
    if not (repo.templates_dir(root) / args.slug / "template.json").exists():
        print(f"No template templates/{args.slug}/.", file=sys.stderr)
        return EXIT_USAGE
    try:
        text = summary(root, args.slug)
    except AssembleError as e:
        print(f"templates/{args.slug} is not a valid template: {e}", file=sys.stderr)
        return EXIT_FAIL
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return EXIT_OK


def cmd_purge(args) -> int:
    from pptt.retention.commands import RetentionError, change_retention, purge_waiting
    cfg = _config(args)
    if args.source or args.template:
        if not (args.source and args.template):
            print("Changing a deck's retention needs both --template and --source.", file=sys.stderr)
            return EXIT_USAGE
        try:
            ch = change_retention(cfg, args.template, args.source)
        except RetentionError as e:
            print(f"Cannot change retention: {e}", file=sys.stderr)
            return EXIT_FAIL
        print(f"{args.source} is now {ch.label}: removed {ch.removed_file}.")
        print(f"Stripped content it alone contributed from {ch.variants_stripped} variant(s): "
              f"{ch.texts_removed} decorative text(s), {len(ch.assets_removed)} image asset(s).")
        print("Commit the change (`git add -A templates/ sources/`). The file stays in git history, and in "
              "copies anyone already downloaded, until history is rewritten (PLAN.md section 9.2).")
        return EXIT_OK
    n = purge_waiting(cfg.root)
    print(f"Deleted {n} reference-only deck(s) waiting in the inbox." if n else "No reference-only decks are waiting.")
    return EXIT_OK


def cmd_suggestions(args) -> int:
    from pptt.retention.commands import RetentionError, decide, list_suggestions
    root = repo.find_root()
    try:
        if args.sug_cmd == "decide":
            s, changes = decide(root, args.slug, args.id, args.decision, to=args.to, name=args.name)
            print(f"{s['id']} ({s['kind']} {s['value']}): {s['status']}"
                  + (f" → {s['mappedTo']}" if s.get("mappedTo") else ""))
            for c in changes:
                print(f"  {c}")
            return EXIT_OK
        items = list_suggestions(root, args.slug, include_decided=args.all)
    except RetentionError as e:
        print(e, file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(items, indent=2))
        return EXIT_OK
    if not items:
        print("No pending suggestions." if not args.all else "No suggestions.")
        return EXIT_OK
    for s in items:
        extra = ""
        if s["kind"] == "fontSize" and s.get("step"):
            lo, hi = s.get("current", [None, None])
            extra = f" (step {s['step']}" + (f", now {lo:g}–{hi:g} pt" if lo is not None else "") + ")"
        roles = f" [{', '.join(s.get('roles', []))}]" if s.get("roles") else ""
        unit = " pt" if s["kind"] == "fontSize" else ""
        print(f"{s['id']:10} {s['status']:12} {s['kind']:10} {s['value']}{unit}{extra}  ×{s['count']} "
              f"from {s['source']}{roles}")
    return EXIT_OK


def cmd_site_build(args) -> int:
    from pptt.site.build import SiteError, build
    root = repo.find_root()
    try:
        built = build(root, Path(args.out) if args.out else None, args.slugs or None)
    except SiteError as e:
        print(e, file=sys.stderr)
        return EXIT_FAIL
    for e in built.errors:
        print(f"error: {e}", file=sys.stderr)
    print(f"Built {len(built.templates)} template(s), {built.pages} pages into {built.out}.")
    return EXIT_FAIL if built.errors else EXIT_OK


def cmd_check(args) -> int:
    from pptt import check
    root = repo.find_root()
    results = check.run(root, args.slugs or None, update_previews=args.update_previews,
                        fidelity=not args.no_fidelity)
    if not results:
        print("No templates to check.")
        return EXIT_OK
    for r in results:
        print(f"{'ok  ' if r.ok else 'FAIL'} {r.template}: {r.variants} variants rendered")
        if r.empty_layouts:
            worst = min(r.empty_layouts.values())
            print(f"     empty layouts vs LibreOffice: {len(r.empty_layouts)}, lowest SSIM {worst:.3f}")
        if r.slides:
            scores = [s["ssim"] for s in r.slides if "note" not in s]
            if scores:
                print(f"     slides vs LibreOffice: {len(r.slides)}, median SSIM {sorted(scores)[len(scores) // 2]:.3f}, "
                      f"lowest {min(scores):.3f}")
        if r.fit:
            f = r.fit
            print(f"     content fit on {f['examples']} held-out slides: same variant {f['accuracy']:.0%}, "
                  f"same or interchangeable {f['matchRate']:.0%}, no overflow {f['noOverflowRate']:.0%}")
        for e in r.errors:
            print(f"     error: {e}")
        for w in r.warnings:
            print(f"     warning: {w}")
        for n in r.notes:
            print(f"     note: {n}")
        if r.out_dir:
            print(f"     report: {r.out_dir.relative_to(root)}/report.md")
    return EXIT_OK if all(r.ok for r in results) else EXIT_FAIL


def cmd_llm_show(args) -> int:
    cfg = _config(args)
    print(f"default: {cfg.llm.describe()}")
    print(f"  reads retained content: {cfg.llm.reads_retained_content}; vision: {cfg.llm.vision}")
    if cfg.llm.api_key_env:
        print(f"  key from environment variable: {cfg.llm.api_key_env}")
    from pptt.llm import TASKS
    for name in TASKS:
        s = cfg.llm_for(name)
        if s is not cfg.llm:
            print(f"{name}: {s.describe()}")
    print("reference-only material: content-free summaries only, for every provider")
    return EXIT_OK


def cmd_llm_test(args) -> int:
    from pptt.llm import Origin, run_task
    from pptt.llm.tasks import SMOKE_TEST_PAYLOAD
    cfg = _config(args)
    settings = cfg.llm_for("label_purpose")
    print(f"Testing label_purpose on {settings.describe()} …")
    result = run_task(cfg, "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    if result.status == "ok":
        print(f"ok ({result.attempts} attempt(s), model {result.model}): {json.dumps(result.data)}")
        return EXIT_OK
    if result.status == "pending":
        print(f"pending: {result.detail}\n  task file: {result.pending_file}\n"
              "  Answer it with `pptt llm answer <id> '<json>'`, then run `pptt llm test` again.")
        return EXIT_PENDING
    print(f"unavailable: {result.detail}")
    return EXIT_OK if settings.provider == "none" else EXIT_FAIL


def _host(cfg):
    from pptt.llm.providers.host import HostProvider
    return HostProvider(cfg.llm, repo.state_dir(cfg.root))


def cmd_llm_pending(args) -> int:
    cfg = _config(args)
    pending = _host(cfg).list_pending()
    if not pending:
        print("No pending LLM tasks.")
        return EXIT_OK
    if args.json:
        print(json.dumps(pending, indent=2))
        return EXIT_OK
    for t in pending:
        print(f"{t['id']}: {t['summary']}")
        print(f"  file: {repo.state_dir(cfg.root) / 'llm' / 'pending' / t['id'] / 'task.json'}")
    return EXIT_OK


def cmd_llm_answer(args) -> int:
    from pptt.llm import TASKS
    from pptt.llm.base import schema_errors
    cfg = _config(args)
    host = _host(cfg)
    task_name = args.id.rsplit("-", 1)[0]
    if task_name not in TASKS:
        print(f"Unknown task id {args.id}", file=sys.stderr)
        return EXIT_USAGE
    raw = Path(args.file).read_text(encoding="utf-8") if args.file else (args.answer or sys.stdin.read())
    try:
        data = json.loads(raw)
    except ValueError as e:
        print(f"Answer is not valid JSON: {e}", file=sys.stderr)
        return EXIT_FAIL
    errs = host.answer(args.id, data, lambda d: schema_errors(TASKS[task_name], d))
    if errs:
        print("Answer does not match the task's schema:\n  " + "\n  ".join(errs), file=sys.stderr)
        return EXIT_FAIL
    print(f"Stored answer for {args.id}.")
    return EXIT_OK


def cmd_fit(args) -> int:
    from pptt.fit.fill import read_outline
    from pptt.fit.run import FitError, add_override, choose_for, evaluate, train
    root = repo.find_root()
    try:
        if args.fit_cmd == "train":
            rep = train(root)
            print(f"Shared model trained on {rep.examples} examples from {rep.templates} template(s).")
            for slug, note in sorted(rep.per_template.items()):
                print(f"  {slug}: {note}")
            changed = {k: v for k, v in rep.weights.items() if abs(v - _prior(k)) >= 0.05}
            if changed:
                print("Weights that moved from the prior: "
                      + ", ".join(f"{k} {_prior(k):+.2f} → {v:+.2f}" for k, v in sorted(changed.items())))
            return EXIT_OK
        if args.fit_cmd == "eval":
            rep = evaluate(root, args.slug)
            if args.json:
                print(json.dumps({"template": rep.slug, "examples": rep.total, "folds": rep.folds,
                                  "accuracy": round(rep.accuracy, 4), "matchRate": round(rep.match_rate, 4),
                                  "noOverflowRate": round(rep.no_overflow_rate, 4), "misses": rep.misses}, indent=2))
                return EXIT_OK
            if not rep.total:
                print(f"{args.slug}: no examples to evaluate.")
                return EXIT_OK
            print(f"{args.slug}: {rep.total} held-out slides ({'leave-one-out' if rep.folds == rep.total else f'{rep.folds} folds'}).")
            print(f"  same variant:                {rep.correct}/{rep.total} ({rep.accuracy:.0%})")
            print(f"  same or interchangeable:     {rep.interchangeable}/{rep.total} ({rep.match_rate:.0%})"
                  "   (interchangeable = same slots, differs only in design)")
            print(f"  no overflow:                 {rep.no_overflow}/{rep.total} ({rep.no_overflow_rate:.0%})")
            for m in rep.misses:
                if not m["interchangeable"]:
                    print(f"  {m['source']} slide {m['slide']}: chose {m['chosen']}, the deck used {m['expected']}")
            return EXIT_OK
        if args.fit_cmd == "choose":
            tf, stats, chosen = choose_for(root, args.slug, read_outline(Path(args.outline)))
            rows = []
            for n, (content, ch) in enumerate(chosen, start=1):
                rows.append({"slide": n, "variant": ch.variant, "score": ch.utility, "reasons": ch.reasons(stats),
                             "alternatives": [{"variant": v, "score": u} for v, u in ch.alternatives]})
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for r in rows:
                    alts = ", ".join(a["variant"] for a in r["alternatives"])
                    print(f"{r['slide']:>3}  {r['variant']}  ({'; '.join(r['reasons'])})" + (f"\n     next: {alts}" if alts else ""))
            return EXIT_OK
        if args.fit_cmd == "override":
            slides = read_outline(Path(args.outline))
            if not 1 <= args.slide <= len(slides):
                print(f"--slide must be between 1 and {len(slides)}.", file=sys.stderr)
                return EXIT_USAGE
            p = add_override(root, args.slug, slides[args.slide - 1], args.variant)
            print(f"Recorded in {p.relative_to(root)} (the slide's profile only, no text). "
                  "Run `pptt fit train` and commit both on a branch so the next choices learn from it.")
            return EXIT_OK
    except FitError as e:
        print(e, file=sys.stderr)
        return EXIT_FAIL
    return EXIT_USAGE


def _prior(k: str) -> float:
    from pptt.fit.score import PRIOR
    return PRIOR[k]


def cmd_fill(args) -> int:
    from pptt.fit.fill import fill
    from pptt.fit.run import FitError
    root = repo.find_root()
    try:
        res = fill(root, args.slug, Path(args.outline), Path(args.out) if args.out else None)
    except FitError as e:
        print(e, file=sys.stderr)
        return EXIT_FAIL
    for r in res.slides:
        alt = r["alternatives"][0]["variant"] if r["alternatives"] else None
        print(f"{r['slide']:>3}  {r['variantName']}  [{r['variant']}]" + ("  (forced)" if r["forced"] else ""))
        print(f"     {'; '.join(r['reasons'])}" + (f"; next best: {alt}" if alt else ""))
    rel = res.folder.relative_to(root) if res.folder.is_relative_to(root) else res.folder
    print(f"Wrote {len(res.slides)} slide(s) to {rel}/ (index.html shows them all; report.json has the choices).")
    return EXIT_OK


def cmd_corpus_build(args) -> int:
    root = repo.find_root()
    out = Path(args.out) if args.out else root / "tests" / "corpus" / "out"
    manifest = corpus.build(out, soffice=doctor.find_soffice(), legacy=not args.no_legacy)
    for name, file in manifest["decks"].items():
        print(f"- {name}: {out / file}")
    print(f"legacy .ppt: {manifest['legacy']}")
    return EXIT_OK


# ---------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pptt", description="Turn PowerPoint decks into HTML/SVG templates.")
    p.add_argument("--version", action="version", version=f"pptt {__version__}")
    g = p.add_argument_group("one-run LLM override (also PPTT_LLM_* environment variables)")
    g.add_argument("--llm-provider", choices=["host", "anthropic", "openai_compatible", "none"])
    g.add_argument("--llm-model")
    g.add_argument("--llm-base-url")
    g.add_argument("--llm-api-key-env", help="NAME of the environment variable holding the key")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="set up git hooks, Git LFS and the inbox in this checkout")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("doctor", help="check this machine and repo are ready")
    s.add_argument("--ci", action="store_true", help="relax checks that only matter on a working machine")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("guard", help="stop content reaching the public repo")
    s.add_argument("mode", choices=["precommit", "ci"])
    s.set_defaults(func=cmd_guard)

    s = sub.add_parser("inbox", help="decks waiting to be extracted")
    isub = s.add_subparsers(dest="inbox_command", required=True)
    x = isub.add_parser("list", help="names and sizes only")
    x.set_defaults(func=cmd_inbox_list)
    x = isub.add_parser("add", help="move a deck into the inbox")
    x.add_argument("path")
    mode = x.add_mutually_exclusive_group(required=True)
    mode.add_argument("--retain", action="store_true", help="keep the deck (it will be public)")
    mode.add_argument("--reference", action="store_true", help="learn structure only, then delete")
    x.set_defaults(func=cmd_inbox_add)
    x = isub.add_parser("remove", help="delete a deck from the inbox by file name")
    x.add_argument("name")
    x.set_defaults(func=cmd_inbox_remove)

    s = sub.add_parser("llm", help="the configured LLM")
    lsub = s.add_subparsers(dest="llm_command", required=True)
    x = lsub.add_parser("show", help="print the effective provider and model")
    x.set_defaults(func=cmd_llm_show)
    x = lsub.add_parser("test", help="send a small content-free task and validate the answer")
    x.set_defaults(func=cmd_llm_test)
    x = lsub.add_parser("pending", help="host provider: tasks waiting for the agent")
    x.add_argument("--json", action="store_true")
    x.set_defaults(func=cmd_llm_pending)
    x = lsub.add_parser("answer", help="host provider: answer a pending task")
    x.add_argument("id")
    x.add_argument("answer", nargs="?", help="the JSON answer (or use --file, or stdin)")
    x.add_argument("--file")
    x.set_defaults(func=cmd_llm_answer)

    s = sub.add_parser("corpus", help="synthetic test decks")
    csub = s.add_subparsers(dest="corpus_command", required=True)
    x = csub.add_parser("build", help="generate the synthetic corpus")
    x.add_argument("--out")
    x.add_argument("--no-legacy", action="store_true", help="skip the LibreOffice .ppt conversion")
    x.set_defaults(func=cmd_corpus_build)

    s = sub.add_parser("extract", help="turn a retained deck from the inbox into a new template")
    s.add_argument("--new", required=True, metavar="NAME", help="name of the new template")
    s.add_argument("--deck", action="append", metavar="FILE",
                   help="a waiting deck's file name; repeat for several (default: every retained deck waiting)")
    s.set_defaults(func=cmd_extract)

    s = sub.add_parser("check", help="validate, render and compare templates with their sources")
    s.add_argument("slugs", nargs="*", help="templates to check (default: all)")
    s.add_argument("--update-previews", action="store_true", help="write the current renders to previews/")
    s.add_argument("--no-fidelity", action="store_true", help="skip the comparison with LibreOffice renders")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("summary", help="Markdown summary of a template, for its pull request")
    s.add_argument("slug")
    s.add_argument("--out", help="write to this file instead of standard output")
    s.set_defaults(func=cmd_summary)

    s = sub.add_parser("site", help="the GitHub Pages site")
    ssub = s.add_subparsers(dest="site_cmd", required=True)
    x = ssub.add_parser("build", help="build the site from templates/ and site/ into _site/")
    x.add_argument("slugs", nargs="*", help="templates to include (default: all)")
    x.add_argument("--out", help="output folder (default: _site)")
    x.set_defaults(func=cmd_site_build)

    s = sub.add_parser("purge", help="delete reference-only decks waiting, or make a retained source reference-only")
    s.add_argument("--template", metavar="SLUG", help="with --source: the template whose source changes")
    s.add_argument("--source", metavar="ID", help="with --template: the retained source (e.g. src-2) to purge")
    s.set_defaults(func=cmd_purge)

    s = sub.add_parser("suggestions", help="colours, fonts and sizes noted from reference-only decks")
    ssub = s.add_subparsers(dest="sug_cmd", required=True)
    x = ssub.add_parser("list", help="list pending suggestions")
    x.add_argument("slug")
    x.add_argument("--all", action="store_true", help="include decided ones")
    x.add_argument("--json", action="store_true")
    x.set_defaults(func=cmd_suggestions)
    x = ssub.add_parser("decide", help="record a decision on one suggestion")
    x.add_argument("slug")
    x.add_argument("id")
    x.add_argument("decision", choices=["add", "alternate", "map", "step", "dismiss"])
    x.add_argument("--to", metavar="TOKEN", help="for map: the token, e.g. token:color.accent1")
    x.add_argument("--name", help="for add: the new token's name")
    x.set_defaults(func=cmd_suggestions)

    s = sub.add_parser("fit", help="content-fit models: train, evaluate, choose variants, record overrides")
    fsub = s.add_subparsers(dest="fit_cmd", required=True)
    x = fsub.add_parser("train", help="retrain the shared model and per-template biases; update envelopes")
    x.set_defaults(func=cmd_fit)
    x = fsub.add_parser("eval", help="held-out evaluation of a template's variant choices")
    x.add_argument("slug")
    x.add_argument("--json", action="store_true")
    x.set_defaults(func=cmd_fit)
    x = fsub.add_parser("choose", help="the variant each slide of an outline would get, with reasons")
    x.add_argument("slug")
    x.add_argument("outline", help="JSON outline: {\"slides\": [...]}")
    x.add_argument("--json", action="store_true")
    x.set_defaults(func=cmd_fit)
    x = fsub.add_parser("override", help="record that a slide should use another variant (profile only)")
    x.add_argument("slug")
    x.add_argument("outline")
    x.add_argument("--slide", type=int, required=True, help="1-based slide number in the outline")
    x.add_argument("--variant", required=True)
    x.set_defaults(func=cmd_fit)

    s = sub.add_parser("fill", help="fill a template with an outline and render the slides to out/")
    s.add_argument("slug")
    s.add_argument("outline", help="JSON outline: {\"slides\": [...]}")
    s.add_argument("--out", help="output folder (default out/fill/<slug>)")
    s.set_defaults(func=cmd_fill)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except repo.RepoNotFound as e:
        print(e, file=sys.stderr)
        return EXIT_USAGE
    except ConfigError as e:
        print(f"Configuration problem: {e}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
