"""Opening a deck and reaching its masters, layouts and themes."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree
from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT

from pptt.ooxml import qn
from pptt.ooxml.color import Theme
from pptt.ooxml.units import Canvas

CONVERT = {".ppt", ".pps", ".pot", ".odp", ".pptm", ".potx", ".potm", ".ppsx", ".ppsm"}


class DeckError(RuntimeError):
    pass


def to_pptx(path: Path, workdir: Path) -> Path:
    """Return a .pptx for any supported format. Macro-enabled and template packages are
    re-saved by LibreOffice too, which drops macros and gives a plain presentation part."""
    if path.suffix.lower() == ".pptx":
        return path
    if path.suffix.lower() in (".potx", ".ppsx"):
        # Same package with a different main content type: patching it avoids a lossy round trip.
        out = workdir / (path.stem + ".pptx")
        _retype(path, out)
        return out
    if path.suffix.lower() not in CONVERT:
        raise DeckError(f"Unsupported file type: {path.suffix}")
    from pptt.doctor import find_soffice
    soffice = find_soffice()
    if not soffice:
        raise DeckError(f"{path.suffix} files need LibreOffice to convert them; run `pptt doctor`.")
    with tempfile.TemporaryDirectory() as profile:
        proc = subprocess.run(
            [soffice, f"-env:UserInstallation=file://{profile}", "--headless", "--convert-to", "pptx",
             "--outdir", str(workdir), str(path)],
            capture_output=True, text=True, timeout=300)
    out = workdir / (path.stem + ".pptx")
    if proc.returncode != 0 or not out.exists():
        raise DeckError(f"LibreOffice could not convert {path.name}: {proc.stderr.strip()[:300]}")
    return out


def _retype(src: Path, dst: Path) -> None:
    import zipfile
    main = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "[Content_Types].xml":
                text = data.decode("utf-8")
                for kind in ("template.main+xml", "slideshow.main+xml"):
                    text = text.replace(f"application/vnd.openxmlformats-officedocument.presentationml.{kind}", main)
                data = text.encode("utf-8")
            zout.writestr(info, data)


@dataclass
class Deck:
    path: Path              # the .pptx actually read
    prs: object             # pptx.Presentation
    canvas: Canvas
    pres_default: object | None
    primary_theme: Theme
    _themes: dict = field(default_factory=dict)

    @property
    def slide_count(self) -> int:
        return len(self.prs.slides)

    def theme_el(self, master):
        part = master.part.part_related_by(RT.THEME)
        return etree.fromstring(part.blob)

    def theme_for(self, master, *overrides) -> Theme:
        """The theme seen by a master, layout or slide, with any colour-map overrides applied."""
        clr_map = dict(master._element.find(qn("p:clrMap")).attrib) if master._element.find(qn("p:clrMap")) is not None else {}
        for el in overrides:
            ovr = el.find(f"{qn('p:clrMapOvr')}/{qn('a:overrideClrMapping')}") if el is not None else None
            if ovr is not None:
                clr_map = dict(ovr.attrib)
        key = (id(master), tuple(sorted(clr_map.items())))
        if key not in self._themes:
            th = Theme(self.theme_el(master), clr_map)
            th.tokens = th.scheme == self.primary_theme.scheme
            self._themes[key] = th
        return self._themes[key]


def open_deck(path: Path, workdir: Path, base_width_px: int) -> Deck:
    pptx_path = to_pptx(path, workdir)
    try:
        prs = Presentation(str(pptx_path))
    except Exception as e:  # python-pptx raises several types for broken packages
        raise DeckError(f"Cannot open {path.name}: {e}") from e
    canvas = Canvas(int(prs.slide_width), int(prs.slide_height), base_width_px)
    pres_el = prs.part._element
    pres_default = pres_el.find(qn("p:defaultTextStyle"))
    master = prs.slide_masters[0]
    clr = master._element.find(qn("p:clrMap"))
    primary = Theme(etree.fromstring(master.part.part_related_by(RT.THEME).blob),
                    dict(clr.attrib) if clr is not None else {})
    return Deck(pptx_path, prs, canvas, pres_default, primary)


def copy_original(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
