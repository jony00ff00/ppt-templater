"""Removing speaker notes, comments and document properties from a deck, at the package level.

Works on the zip directly so nothing else in the file changes: parts are dropped together with
their content-type overrides and the relationships that point at them. Image metadata (EXIF,
XMP, PNG text chunks) counts as document properties and is removed losslessly.
"""

from __future__ import annotations

import io
import posixpath
import re
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CORE_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
APP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"

NOTES = re.compile(r"^ppt/notesSlides/")
COMMENTS = re.compile(r"^ppt/(comments/|commentAuthors\.xml$|authors\.xml$)")
CUSTOM_PROPS = re.compile(r"^docProps/custom\.xml$")
APP_PERSONAL = ("Company", "Manager", "HyperlinkBase", "Template")
APP_CONTENT_LISTS = ("TitlesOfParts", "HeadingPairs")

EMPTY_CORE = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    f'<cp:coreProperties xmlns:cp="{CORE_NS}" xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"/>'
).encode()


@dataclass
class StripResult:
    stripped: list[str] = field(default_factory=list)   # "notes", "comments", "properties"
    removed_parts: list[str] = field(default_factory=list)
    hidden_slides: list[int] = field(default_factory=list)  # 1-based


def _rels_path(part: str) -> str:
    d, f = posixpath.split(part)
    return posixpath.join(d, "_rels", f + ".rels")


def _source_of_rels(rels: str) -> str:
    d, f = posixpath.split(rels)
    return posixpath.join(posixpath.dirname(d), f[: -len(".rels")])


def _resolve(source_part: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target))


def strip_jpeg(data: bytes) -> bytes:
    """Drop APP1..APP15 (EXIF, XMP, …) and COM segments; keep APP0 (JFIF) and image data."""
    if data[:2] != b"\xff\xd8":
        return data
    out = bytearray(b"\xff\xd8")
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return data  # not a marker where one should be: leave untouched
        marker = data[i + 1]
        if marker == 0xDA:  # start of scan: copy the rest verbatim
            out += data[i:]
            return bytes(out)
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        seg = data[i:i + 2 + length]
        if not (0xE1 <= marker <= 0xEF or marker == 0xFE):
            out += seg
        i += 2 + length
    return data


def strip_png(data: bytes) -> bytes:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return data
    out = bytearray(data[:8])
    i = 8
    while i + 8 <= len(data):
        length = struct.unpack(">I", data[i:i + 4])[0]
        ctype = data[i + 4:i + 8]
        chunk = data[i:i + 12 + length]
        if ctype not in (b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"tIME"):
            out += chunk
        i += 12 + length
    return bytes(out)


def _clean_app(xml: bytes) -> bytes:
    root = etree.fromstring(xml)
    for name in APP_PERSONAL + APP_CONTENT_LISTS:
        for el in root.findall(f"{{{APP_NS}}}{name}"):
            root.remove(el)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def hidden_slides(src: Path | bytes) -> list[int]:
    with zipfile.ZipFile(io.BytesIO(src) if isinstance(src, bytes) else src) as z:
        return _hidden(z)


def _hidden(z: zipfile.ZipFile) -> list[int]:
    pres = etree.fromstring(z.read("ppt/presentation.xml"))
    rels = etree.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
    targets = {r.get("Id"): _resolve("ppt/presentation.xml", r.get("Target")) for r in rels}
    out = []
    ids = pres.findall(".//{http://schemas.openxmlformats.org/presentationml/2006/main}sldId")
    for n, sid in enumerate(ids, start=1):
        part = targets.get(sid.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"))
        if part and part in z.namelist():
            if etree.fromstring(z.read(part)).get("show") in ("0", "false"):
                out.append(n)
    return out


def strip(src: Path, dst: Path, *, notes: bool = True, comments: bool = True,
          properties: bool = True) -> StripResult:
    res = StripResult()
    with zipfile.ZipFile(src) as zin:
        names = zin.namelist()
        res.hidden_slides = _hidden(zin)
        drop: set[str] = set()
        for n in names:
            if notes and NOTES.match(n):
                drop.add(n)
            if comments and COMMENTS.match(n):
                drop.add(n)
            if properties and CUSTOM_PROPS.match(n):
                drop.add(n)
        # The .rels of a dropped part go with it.
        drop |= {_rels_path(p) for p in list(drop) if _rels_path(p) in names}
        if notes and any(NOTES.match(n) for n in drop):
            res.stripped.append("notes")
        if comments and any(COMMENTS.match(n) for n in drop):
            res.stripped.append("comments")
        if properties:
            res.stripped.append("properties")
        dropped_parts = {p for p in drop if not p.endswith(".rels")}

        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                n = info.filename
                if n in drop:
                    continue
                data = zin.read(n)
                if n == "[Content_Types].xml":
                    root = etree.fromstring(data)
                    for o in root.findall(f"{{{CT_NS}}}Override"):
                        if o.get("PartName", "").lstrip("/") in dropped_parts:
                            root.remove(o)
                    data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
                elif n.endswith(".rels"):
                    source = _source_of_rels(n) if n != "_rels/.rels" else ""
                    root = etree.fromstring(data)
                    changed = False
                    for rel in root.findall(f"{{{REL_NS}}}Relationship"):
                        if rel.get("TargetMode") == "External":
                            continue
                        if _resolve(source, rel.get("Target", "")) in dropped_parts:
                            root.remove(rel)
                            changed = True
                    if changed:
                        data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
                elif properties and n == "docProps/core.xml":
                    data = EMPTY_CORE
                elif properties and n == "docProps/app.xml":
                    data = _clean_app(data)
                elif properties and n.startswith("ppt/media/"):
                    low = n.lower()
                    if low.endswith((".jpg", ".jpeg")):
                        data = strip_jpeg(data)
                    elif low.endswith(".png"):
                        data = strip_png(data)
                zi = zipfile.ZipInfo(n, date_time=(2026, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(zi, data)
        res.removed_parts = sorted(dropped_parts)
    return res
