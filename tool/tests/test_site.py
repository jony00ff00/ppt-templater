"""M3: `pptt site build`."""

from __future__ import annotations

import json
import re
import shutil
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from conftest import REPO_ROOT
from pptt import cli
from pptt.corpus import build as build_corpus
from pptt.site.build import build, markdown, tokens_json

CANARY = "CANARY-7f3c1d-site-must-not-read-this"

_opened: list[str] | None = None


def _audit(event, args):
    if _opened is not None and event == "open" and isinstance(args[0], (str, bytes, Path)):
        _opened.append(str(args[0]))


sys.addaudithook(_audit)


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    build_corpus(out, soffice=None, legacy=False)
    return out


@pytest.fixture
def site_repo(tmp_repo, corpus):
    shutil.copytree(REPO_ROOT / "site", tmp_repo / "site")
    retain = tmp_repo / "inbox" / "retain"
    retain.mkdir(parents=True)
    for deck in ("brand-1.pptx", "image-styles.pptx"):
        shutil.copy(corpus / deck, retain / deck)
        assert cli.main(["--llm-provider", "none", "extract", "--new", Path(deck).stem, "--deck", deck]) == 0
    # things the build must never read
    (tmp_repo / "inbox" / "reference").mkdir(parents=True, exist_ok=True)
    (tmp_repo / "inbox" / "reference" / "secret.txt").write_text(CANARY)
    (tmp_repo / "sources" / "canary.txt").write_text(CANARY)
    return tmp_repo


def _html_files(out: Path):
    return sorted(out.rglob("*.html"))


def test_site_build(site_repo):
    global _opened
    out = site_repo / "_site"
    _opened = []
    try:
        built = build(site_repo)
    finally:
        opened, _opened = _opened, None
    assert not built.errors
    assert sorted(built.templates) == ["brand-1", "image-styles"]

    # reads only templates/, site/ and schema/ inside the repo (and writes _site/)
    allowed = [site_repo / d for d in ("templates", "site", "schema", "_site")]
    root = site_repo.resolve()
    for p in opened:
        rp = Path(p).resolve()
        if rp == root or root not in rp.parents:
            continue
        assert any(rp == a.resolve() or a.resolve() in rp.parents for a in allowed), f"site build read {rp}"

    # nothing from elsewhere ends up in the output
    for f in out.rglob("*"):
        if f.is_file():
            assert CANARY.encode() not in f.read_bytes()
    assert not list(out.rglob("*.pptx"))

    # pages
    home = (out / "index.html").read_text()
    assert 'href="t/brand-1/index.html"' in home and 'data-filter="title"' in home
    tpl = (out / "t" / "brand-1" / "index.html").read_text()
    assert "#0B3D91" in tpl and "Cambria" in tpl and "changelog" in tpl.lower()
    var = out / "t" / "brand-1" / "layouts" / "title-slide" / "title-slide" / "index.html"
    assert var.exists()
    v = var.read_text()
    assert "Copy HTML" in v and "data-slot=&#34;title&#34;" in v   # the bare HTML, escaped in the textarea
    assert re.search(r"\d+ pt", v)


def test_links_resolve(site_repo):
    out = build(site_repo).out
    bad = []
    for f in _html_files(out):
        for url in re.findall(r'(?:href|src)="([^"]+)"', f.read_text()):
            if url.startswith(("data:", "http:", "https:", "#", "mailto:")):
                continue
            target = (f.parent / unquote(urlsplit(url).path)).resolve()
            if target.is_dir():
                target = target / "index.html"
            if not target.exists():
                bad.append(f"{f.relative_to(out)} → {url}")
    assert not bad, bad[:10]


def test_download_zip(site_repo):
    out = build(site_repo).out
    z1 = (out / "t" / "brand-1" / "download" / "brand-1-v1.zip").read_bytes()
    names = zipfile.ZipFile(out / "t" / "brand-1" / "download" / "brand-1-v1.zip").namelist()
    assert {"README.txt", "tokens.json", "tokens.css"} <= set(names)
    assert any(n.startswith("html/title-slide/") for n in names)
    assert any(n.startswith("assets/") for n in names)
    # assets referenced from html/<layout>/ resolve inside the zip
    page = zipfile.ZipFile(out / "t" / "brand-1" / "download" / "brand-1-v1.zip").read("html/title-and-content/title-and-content.html").decode()
    for ref in re.findall(r'src="(\.\./\.\./assets/[^"]+)"', page):
        assert ref[len("../../"):] in names
    # repeated builds give identical downloads
    z2 = (build(site_repo).out / "t" / "brand-1" / "download" / "brand-1-v1.zip").read_bytes()
    assert z1 == z2


def test_empty_repo(tmp_repo):
    shutil.copytree(REPO_ROOT / "site", tmp_repo / "site")
    assert cli.main(["site", "build"]) == 0
    assert "No templates yet" in (tmp_repo / "_site" / "index.html").read_text()


def test_markdown_and_tokens():
    html = markdown("# T\n\n## Version 1\n\n- made from `a.pptx`\n- **two**\n\ntext <b>")
    assert "<h3>T</h3>" in html and "<li>made from <code>a.pptx</code></li>" in html
    assert "<strong>two</strong>" in html and "&lt;b&gt;" in html and html.count("<ul>") == 1
    ir = {"tokens": {"color": {"accent1": "#112233"}, "font": {"body": {"family": "Calibri", "fallback": ["sans-serif"]}},
                     "type": {"title": {"pt": 44, "lineHeight": 0.9}}}}
    t = tokens_json(ir)
    assert t["color"]["accent1"] == {"$type": "color", "$value": "#112233"}
    assert t["font"]["body"]["$value"] == ["Calibri", "Carlito", "sans-serif"]
    assert t["type"]["title"]["$value"]["fontSize"] == {"value": 44, "unit": "pt"}
    json.dumps(t)
