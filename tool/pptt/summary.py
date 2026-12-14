"""`pptt summary <slug>`: a Markdown summary of a template, for its pull request description."""

from __future__ import annotations

import json
from pathlib import Path

from pptt import repo
from pptt.extract.writer import assemble_folder


def summary(root: Path, slug: str) -> str:
    folder = repo.templates_dir(root) / slug
    ir = assemble_folder(folder)
    t = ir["tokens"]
    lines = [f"## New template: {ir.get('name', slug)}", "",
             f"`templates/{slug}/`: version {ir['version']}, {ir['canvas']['aspect']}.", ""]

    src_file = folder / "sources.json"
    if src_file.exists():
        sources = json.loads(src_file.read_text())["sources"]
        lines += ["### Sources", "", "| Deck | Slides | Retention | Removed from the stored copy |", "|---|---|---|---|"]
        for s in sources:
            name = s.get("filename", s["id"]) if s.get("retention") == "retained" else f"{s['id']} (reference-only)"
            lines.append(f"| {name} | {s.get('slides', '')} | {s.get('retention', '')} | "
                         f"{', '.join(s.get('stripped', [])) or 'nothing'} |")
        lines.append("")

    lines += ["### Layouts and variants", "", "| Layout | Purpose | Labelled by | Variants |", "|---|---|---|---|"]
    for l in ir["layouts"]:
        by = l.get("labelledBy", {}).get("method", "rules")
        vs = "; ".join(f"{v.get('name', v['id'])}" + (f" ({v['evidence']} slide{'s' if v['evidence'] != 1 else ''})" if v.get("evidence") else "")
                       for v in l["variants"])
        lines.append(f"| `{l['id']}` | {l.get('purpose', '')} | {by} | {vs} |")
    total = sum(len(l["variants"]) for l in ir["layouts"])
    used = sum(1 for l in ir["layouts"] if any(v.get("evidence") for v in l["variants"]))
    lines += ["", f"{len(ir['layouts'])} layouts ({used} used by slides), {total} variants.", ""]

    lines += ["### Tokens", ""]
    lines.append("Colours: " + ", ".join(f"`{k}` {v}" for k, v in t.get("color", {}).items()))
    lines.append("")
    lines.append("Fonts: " + ", ".join(f"`{k}` {v.get('family', '')}" for k, v in t.get("font", {}).items()))
    lines.append("")
    steps = sorted(t.get("type", {}).items(), key=lambda kv: -kv[1]["pt"])
    lines.append("Type scale: " + ", ".join(f"`{k}` {v['pt']:g} pt" for k, v in steps))
    if t.get("imageStyle"):
        lines += ["", "Image styles: " + ", ".join(f"`{k}`" for k in t["imageStyle"])]
    lines.append("")

    report = root / "out" / "check" / slug / "report.md"
    lines += ["### Checks", ""]
    if report.exists():
        body = report.read_text(encoding="utf-8").splitlines()
        lines += ["<details><summary>pptt check report</summary>", "", *body[1:], "", "</details>"]
    else:
        lines.append("`pptt check` has not been run in this checkout; CI runs it on this pull request.")
    lines += ["", "### For the reviewer", "",
              "- [ ] Layout purposes and variant names make sense",
              "- [ ] Retained decks are fine to publish (this repository is public)",
              "- [ ] Previews on the site look like the originals"]
    return "\n".join(lines) + "\n"
