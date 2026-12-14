"""`pptt site build`: the GitHub Pages site, from templates/ and site/ only.

Output (all links relative, so the site works under a project path such as /ppt-templater/):

    index.html                              gallery, filter by purpose
    static/                                 site.css, site.js (copied from site/static/)
    t/<slug>/index.html                     template page: tokens, type scale, image styles, layouts, changelog
    t/<slug>/layouts/<layout>/<variant>/    variant page (index.html): live previews, slot spec, copy HTML
    t/<slug>/html/<layout>/<variant>.html            the empty template (bare: data-slot boxes only)
    t/<slug>/html/<layout>/<variant>.preview.html    empty, with slot hints
    t/<slug>/html/<layout>/<variant>.sample.html     filled with sample content
    t/<slug>/html/image-styles.html                  every image style on one slide
    t/<slug>/assets/, previews/, tokens.json, tokens.css
    t/<slug>/download/<slug>-v<n>.zip       html/, assets/, tokens.json, tokens.css, README.txt

The build never reads the inbox or sources/: the only inputs are templates/, site/ and schema/
(to validate). Retained decks are not linked or shown.
"""
from __future__ import annotations

import html as _html
import io
import json
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from pptt import repo, schemas
from pptt.extract.writer import AssembleError, assemble_folder
from pptt.render import content as samples
from pptt.render.html import METRIC_FALLBACKS, BASE_CSS, Ctx, render_slide, page, render_variant_page, tokens_css

ZIP_TIME = (2020, 1, 1, 0, 0, 0)   # fixed, so repeated builds give identical downloads


class SiteError(RuntimeError):
    pass


@dataclass
class Built:
    out: Path
    templates: list[str] = field(default_factory=list)
    pages: int = 0
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- small helpers

def _rel(depth: int) -> str:
    return "../" * depth


def markdown(text: str) -> str:
    """The small part of Markdown that changelogs use: headings, bullets, paragraphs, `code`, **bold**."""
    out: list[str] = []
    in_list = False

    def inline(s: str) -> str:
        s = _html.escape(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)

    for line in text.splitlines():
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m or not line.strip() or not re.match(r"^\s*[-*]\s+", line):
            if in_list and not re.match(r"^\s*[-*]\s+", line):
                out.append("</ul>")
                in_list = False
        if m:
            level = min(6, len(m.group(1)) + 2)   # page already has h1/h2
            out.append(f"<h{level}>{inline(m.group(2))}</h{level}>")
        elif re.match(r"^\s*[-*]\s+", line):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(re.sub(r'^\s*[-*]\s+', '', line))}</li>")
        elif line.strip():
            out.append(f"<p>{inline(line.strip())}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def tokens_json(ir: dict) -> dict:
    """W3C Design Tokens format."""
    t = ir["tokens"]
    doc: dict = {"color": {}, "font": {}, "type": {}}
    for k, v in t.get("color", {}).items():
        doc["color"][k] = {"$type": "color", "$value": v}
    for k, v in t.get("font", {}).items():
        fam = v.get("family", "sans-serif")
        stack = [fam, *METRIC_FALLBACKS.get(fam.lower(), []), *v.get("fallback", [])]
        doc["font"][k] = {"$type": "fontFamily", "$value": list(dict.fromkeys(stack))}
    for k, v in t.get("type", {}).items():
        val: dict = {"fontSize": {"value": v["pt"], "unit": "pt"}}
        if "lineHeight" in v:
            val["lineHeight"] = v["lineHeight"]
        if "weight" in v:
            val["fontWeight"] = v["weight"]
        doc["type"][k] = {"$type": "typography", "$value": val}
    if t.get("imageStyle"):
        doc["$extensions"] = {"pptt.imageStyle": t["imageStyle"]}
    return {k: v for k, v in doc.items() if v}


def _type_ref(ir: dict, ref: str | None) -> tuple[str, dict]:
    if not ref or not ref.startswith("token:type."):
        return "", {}
    name = ref.split(".", 1)[1]
    return name, ir["tokens"].get("type", {}).get(name, {})


def slot_spec(ir: dict, variant: dict) -> list[dict]:
    rows = []
    for el in variant["elements"]:
        if el["kind"] != "slot":
            continue
        row = {"id": el["id"], "role": el["role"], "optional": bool(el.get("optional")),
               "box": " × ".join(f"{v * 100:.1f}%" for v in el["box"][2:]),
               "kind": "image" if (el["role"] == "image" or "image" in el) else
                       "text" if "text" in el else el["role"]}
        text = el.get("text") or {}
        name, step = _type_ref(ir, text.get("type"))
        if step:
            size = f"{step['pt']:g} pt"
            if step.get("minPt"):
                size += f" (min {step['minPt']:g} pt)"
            row["size"] = size
            row["type"] = name
            levels = step.get("levels") or []
            if len(levels) > 1:
                row["levels"] = ", ".join(f"{lv['pt']:g}" for lv in levels)
        if text.get("font", "").startswith("token:font."):
            row["font"] = text["font"].split(".", 1)[1]
        if text.get("autofit"):
            row["fit"] = text["autofit"]
        style = (el.get("image") or {}).get("style")
        if style:
            row["style"] = style.rsplit(".", 1)[-1]
        cons = el.get("constraints") or {}
        parts = []
        if "maxLines" in cons:
            parts.append(f"≤ {cons['maxLines']} lines")
        for key in ("chars", "words"):
            if key in cons:
                lo, hi = cons[key] if isinstance(cons[key], list) else (None, cons[key])
                parts.append(f"{lo or 0}–{hi} {key}" if hi else f"≥ {lo} {key}")
        row["constraints"] = ", ".join(parts)
        rows.append(row)
    return rows


def envelope_text(variant: dict) -> str:
    """What a variant holds: its slots, and (from its own slides) how much text they carried."""
    env = variant.get("envelope") or {}
    slots = [e for e in variant["elements"] if e["kind"] == "slot" and not e.get("optional")]
    text = [e for e in slots if "text" in e and e["role"] != "image"]
    images = [e for e in slots if e["role"] == "image" or "image" in e]
    other = [e for e in slots if e not in text and e not in images]

    def rng(key: str) -> str | None:
        v = env.get(key)
        if not v or not v[1]:
            return None
        lo, hi = int(round(v[0])), int(round(v[1]))
        return f"{lo}" if lo == hi else f"{lo}–{hi}"

    bits = []
    if text:
        bits.append(f"{len(text)} text slot{'s' * (len(text) != 1)}")
    if images:
        bits.append(f"{len(images)} image{'s' * (len(images) != 1)}")
    for e in other:
        bits.append(f"1 {e['role']}")
    seen = []
    if rng("itemsPerBlock"):
        words = rng("wordsPerItem")
        seen.append(f"{rng('itemsPerBlock')} items per text block" + (f" of {words} words" if words else ""))
    if rng("numbers"):
        seen.append(f"{rng('numbers')} figures")
    out = ", ".join(bits) or "no content slots"
    return out + (f"; its slides held {', '.join(seen)}" if seen else "")


def _image_styles_variant(ir: dict) -> dict | None:
    names = list(ir["tokens"].get("imageStyle", {}))
    if not names:
        return None
    cols = 4
    rows = (len(names) + cols - 1) // cols
    gap = 0.04
    w = (1 - gap * (cols + 1)) / cols
    aspect = ir["canvas"]["baseWidthPx"] / ir["canvas"]["baseHeightPx"]
    h = min((1 - gap * (rows + 1)) / rows, w * aspect * 0.75)   # 4:3 cells where there is room
    used = min(cols, len(names))
    x0 = (1 - used * w - (used - 1) * gap) / 2            # centre a short row
    y0 = (1 - rows * h - (rows - 1) * gap) / 2
    els = []
    for i, n in enumerate(names):
        r, c = divmod(i, cols)
        els.append({"kind": "slot", "id": n, "role": "image",
                    "box": [x0 + c * (w + gap), y0 + r * (h + gap), w, h],
                    "image": {"style": f"token:imageStyle.{n}"}})
    return {"id": "image-styles", "name": "Image styles", "elements": els,
            "background": {"fill": "#ffffff"}}


def _copytree(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)


def _zip_add(z: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name, ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    z.writestr(info, data)


def download_readme(ir: dict) -> str:
    lines = [f"{ir.get('name', ir['id'])}: version {ir['version']}", "",
             "html/<layout>/<variant>.html         the empty template; fill the elements marked data-slot",
             "html/<layout>/<variant>.sample.html  the same, filled with sample content",
             "tokens.json                          design tokens (W3C Design Tokens format)",
             "tokens.css                           the tokens as CSS custom properties", "", "Fonts", "-----"]
    for k, v in ir["tokens"].get("font", {}).items():
        fam = v.get("family", "")
        fb = METRIC_FALLBACKS.get(fam.lower(), [])
        note = f"; falls back to {', '.join(fb)} (same metrics)" if fb else ""
        lines.append(f"{k}: {fam}{note}")
    lines += ["", "Brand fonts are not included. Install them for an exact match."]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- per template

def _template(env, ir: dict, folder: Path, out: Path, built: Built) -> dict:
    slug = ir["id"]
    tdir = out / "t" / slug
    if tdir.exists():
        shutil.rmtree(tdir)
    tdir.mkdir(parents=True)
    _copytree(folder / "assets", tdir / "assets")
    _copytree(folder / "previews", tdir / "previews")

    (tdir / "tokens.json").write_text(json.dumps(tokens_json(ir), indent=2) + "\n", encoding="utf-8")
    (tdir / "tokens.css").write_text(tokens_css(ir, ":root, .pptt-slide"), encoding="utf-8")

    zbuf = io.BytesIO()
    z = zipfile.ZipFile(zbuf, "w")
    _zip_add(z, "README.txt", download_readme(ir).encode())
    _zip_add(z, "tokens.json", (tdir / "tokens.json").read_bytes())
    _zip_add(z, "tokens.css", (tdir / "tokens.css").read_bytes())
    for p in sorted((tdir / "assets").rglob("*")) if (tdir / "assets").is_dir() else []:
        if p.is_file():
            _zip_add(z, "assets/" + p.relative_to(tdir / "assets").as_posix(), p.read_bytes())

    purposes: list[str] = []
    layouts = []
    first_preview = None
    for layout in ir["layouts"]:
        if layout.get("purpose") and layout["purpose"] not in purposes:
            purposes.append(layout["purpose"])
        lv = []
        for v in layout["variants"]:
            hdir = tdir / "html" / layout["id"]
            hdir.mkdir(parents=True, exist_ok=True)
            asset_url = "../../assets/"
            bare = render_variant_page(ir, v, None, mode="bare", asset_url=asset_url)
            sample = render_variant_page(ir, v, samples.sample(v, ir), mode="bare", asset_url=asset_url)
            (hdir / f"{v['id']}.html").write_text(bare, encoding="utf-8")
            (hdir / f"{v['id']}.preview.html").write_text(
                render_variant_page(ir, v, None, mode="preview", asset_url=asset_url), encoding="utf-8")
            (hdir / f"{v['id']}.sample.html").write_text(sample, encoding="utf-8")
            # in the zip, html/ sits next to assets/ one level up from html/<layout>/
            _zip_add(z, f"html/{layout['id']}/{v['id']}.html", bare.encode())
            _zip_add(z, f"html/{layout['id']}/{v['id']}.sample.html", sample.encode())
            png = folder / "previews" / layout["id"] / f"{v['id']}.png"
            info = {"id": v["id"], "name": v.get("name", v["id"]), "hidden": bool(v.get("hidden")),
                    "evidence": v.get("evidence", 0), "envelope": envelope_text(v),
                    "preview_png": f"previews/{layout['id']}/{v['id']}.png" if png.exists() else None,
                    "html": f"html/{layout['id']}/{v['id']}.html",
                    "preview_html": f"html/{layout['id']}/{v['id']}.preview.html",
                    "sample_html": f"html/{layout['id']}/{v['id']}.sample.html",
                    "url": f"layouts/{layout['id']}/{v['id']}/"}
            lv.append(info)
            if first_preview is None:
                first_preview = info
        layouts.append({"id": layout["id"], "name": layout.get("name", layout["id"]),
                        "purpose": layout.get("purpose", ""), "variants": lv})
    z.close()
    (tdir / "download").mkdir()
    zip_name = f"{slug}-v{ir['version']}.zip"
    (tdir / "download" / zip_name).write_bytes(zbuf.getvalue())

    styles_v = _image_styles_variant(ir)
    if styles_v:
        ctx = Ctx(ir, "bare", "../assets/")
        demo = {s["id"]: {"image": samples.SAMPLE_IMAGE} for s in styles_v["elements"]}
        slide = render_slide(ir, styles_v, demo, mode="bare", asset_url="../assets/", ctx=ctx)
        (tdir / "html" / "image-styles.html").write_text(
            page(ir, [slide], ctx, title=f"{ir.get('name', slug)}: image styles"), encoding="utf-8")

    changelog = folder / "CHANGELOG.md"
    a, b = ir["canvas"]["aspect"].split(":")
    width_pt = ir["canvas"].get("widthPt", 960.0)
    type_scale = [{"name": k, "pt": v["pt"], "min": v.get("minPt"), "line": v.get("lineHeight"),
                   "weight": v.get("weight", 400), "cqw": v["pt"] * 100 / width_pt}
                  for k, v in sorted(ir["tokens"].get("type", {}).items(), key=lambda kv: -kv[1]["pt"])]
    fonts = [{"name": k, "family": v.get("family", ""), "fallback": METRIC_FALLBACKS.get(v.get("family", "").lower(), []),
              "webSafe": v.get("webSafe", False)} for k, v in ir["tokens"].get("font", {}).items()]
    tinfo = {"slug": slug, "name": ir.get("name", slug), "version": ir["version"], "aspect": f"{a} / {b}",
             "aspect_label": ir["canvas"]["aspect"], "purposes": purposes, "layouts": layouts,
             "variant_count": sum(len(lv["variants"]) for lv in layouts),
             "colors": ir["tokens"].get("color", {}), "fonts": fonts, "type_scale": type_scale,
             "image_styles": list(ir["tokens"].get("imageStyle", {})), "has_styles_page": bool(styles_v),
             "changelog": markdown(changelog.read_text(encoding="utf-8")) if changelog.exists() else "",
             "zip": f"download/{zip_name}", "cover": first_preview,
             "font_css": tokens_css(ir, ".type-sample")}
    _write(tdir / "index.html", env.get_template("template.html").render(t=tinfo, base=_rel(2)), built)

    for layout_ir, layout in zip(ir["layouts"], layouts):
        for v_ir, v in zip(layout_ir["variants"], layout["variants"]):
            vdir = tdir / "layouts" / layout["id"] / v["id"]
            vdir.mkdir(parents=True, exist_ok=True)
            bare_html = (tdir / v["html"]).read_text(encoding="utf-8")
            _write(vdir / "index.html", env.get_template("variant.html").render(
                t=tinfo, layout=layout, v=v, spec=slot_spec(ir, v_ir), base=_rel(5), tbase=_rel(3),
                bare_html=bare_html), built)
    return tinfo


def _write(path: Path, text: str, built: Built) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    built.pages += 1


# ---------------------------------------------------------------- the site

def environment(site_dir: Path):
    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(site_dir / "templates")),
                             autoescape=jinja2.select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True)
    env.globals["slide_css"] = BASE_CSS
    return env


def build(root: Path, out: Path | None = None, slugs: list[str] | None = None) -> Built:
    out = (out or root / "_site").resolve()
    site_dir = root / "site"
    if not (site_dir / "templates").is_dir():
        raise SiteError(f"{site_dir / 'templates'} not found")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    built = Built(out)
    env = environment(site_dir)
    _copytree(site_dir / "static", out / "static")

    tdir = repo.templates_dir(root)
    found = sorted(p.parent for p in tdir.glob("*/template.json")) if tdir.is_dir() else []
    templates = []
    for folder in found:
        if slugs and folder.name not in slugs:
            continue
        try:
            ir = assemble_folder(folder)
        except AssembleError as e:
            built.errors.append(f"{folder.name}: {e}")
            continue
        errs = schemas.errors(repo.schema_dir(root), "template-ir", ir)
        if errs:
            built.errors += [f"{folder.name}: {e}" for e in errs]
            continue
        templates.append(_template(env, ir, folder, out, built))
        built.templates.append(ir["id"])

    purposes = sorted({p for t in templates for p in t["purposes"]})
    _write(out / "index.html", env.get_template("home.html").render(templates=templates, purposes=purposes,
                                                                     base=""), built)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return built
