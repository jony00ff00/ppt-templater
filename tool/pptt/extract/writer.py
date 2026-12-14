"""Writing a template folder in its split form, and assembling it back into one IR document.

    templates/<slug>/template.json                  everything except layouts, plus layoutOrder
    templates/<slug>/layouts/<layout>/layout.json   the layout without variants, plus variantOrder
    templates/<slug>/layouts/<layout>/<variant>.json
    templates/<slug>/assets/…                       images used by the design (not slide content)
    templates/<slug>/sources.json, CHANGELOG.md
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable


def dump(doc) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def write_split(folder: Path, ir: dict) -> list[Path]:
    written: list[Path] = []
    folder.mkdir(parents=True, exist_ok=True)
    top = {k: v for k, v in ir.items() if k != "layouts"}
    top["layoutOrder"] = [layout["id"] for layout in ir["layouts"]]
    (folder / "template.json").write_text(dump(top), encoding="utf-8")
    written.append(folder / "template.json")
    for layout in ir["layouts"]:
        ld = folder / "layouts" / layout["id"]
        ld.mkdir(parents=True, exist_ok=True)
        meta = {k: v for k, v in layout.items() if k != "variants"}
        meta["variantOrder"] = [v["id"] for v in layout["variants"]]
        (ld / "layout.json").write_text(dump(meta), encoding="utf-8")
        written.append(ld / "layout.json")
        for v in layout["variants"]:
            (ld / f"{v['id']}.json").write_text(dump(v), encoding="utf-8")
            written.append(ld / f"{v['id']}.json")
    return written


class AssembleError(ValueError):
    pass


def assemble(read: Callable[[str], bytes | None], prefix: str = "") -> dict:
    """Rebuild the IR. `read(relative_path)` returns a file's bytes or None when it is missing."""
    def load(rel: str) -> dict:
        data = read(prefix + rel)
        if data is None:
            raise AssembleError(f"missing {prefix + rel}")
        try:
            return json.loads(data)
        except ValueError as e:
            raise AssembleError(f"{prefix + rel}: not valid JSON ({e})") from e

    top = load("template.json")
    order = top.pop("layoutOrder", None)
    if not isinstance(order, list):
        raise AssembleError(f"{prefix}template.json: layoutOrder must list the layout folders")
    layouts = []
    for lid in order:
        meta = load(f"layouts/{lid}/layout.json")
        vorder = meta.pop("variantOrder", None)
        if not isinstance(vorder, list):
            raise AssembleError(f"{prefix}layouts/{lid}/layout.json: variantOrder must list the variant files")
        meta["variants"] = [load(f"layouts/{lid}/{vid}.json") for vid in vorder]
        layouts.append(meta)
    top["layouts"] = layouts
    return top


def assemble_folder(folder: Path) -> dict:
    def read(rel: str) -> bytes | None:
        p = folder / rel
        return p.read_bytes() if p.is_file() else None
    return assemble(read)
