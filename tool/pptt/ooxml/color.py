"""Resolving DrawingML colours: scheme colours through the master's colour map, plus transforms."""

from __future__ import annotations

import colorsys
from dataclasses import dataclass

from pptt.ooxml import qn

SCHEME_SLOTS = ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4",
                "accent5", "accent6", "hlink", "folHlink")
DEFAULT_MAP = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}
PRESET = {  # the few preset colours that appear in practice
    "black": "000000", "white": "FFFFFF", "red": "FF0000", "green": "008000", "blue": "0000FF",
    "yellow": "FFFF00", "gray": "808080", "grey": "808080", "orange": "FFA500",
}
SYS = {"windowText": "000000", "window": "FFFFFF"}


@dataclass(frozen=True)
class Color:
    hex: str                  # "#RRGGBB"
    alpha: float = 1.0
    scheme: str | None = None  # theme slot when the colour is an unmodified scheme colour

    def ref(self) -> str:
        """A token reference for plain scheme colours, else the hex value."""
        return f"token:color.{self.scheme}" if self.scheme else self.hex


class Theme:
    def __init__(self, theme_el, clr_map: dict[str, str] | None):
        self.scheme: dict[str, str] = {}
        cs = theme_el.find(f".//{qn('a:clrScheme')}") if theme_el is not None else None
        for slot in SCHEME_SLOTS:
            el = cs.find(qn(f"a:{slot}")) if cs is not None else None
            self.scheme[slot] = _base_hex(el[0]) if el is not None and len(el) else "#000000"
        self.clr_map = {**DEFAULT_MAP, **(clr_map or {})}
        fs = theme_el.find(f".//{qn('a:fontScheme')}") if theme_el is not None else None
        self.major = _latin(fs, "a:majorFont") or "Calibri"
        self.minor = _latin(fs, "a:minorFont") or "Calibri"
        # False for a theme other than the template's primary one: its scheme colours are not the
        # template's colour tokens, so they are written as hex values.
        self.tokens = True

    def font(self, typeface: str | None) -> str | None:
        if typeface in ("+mj-lt", "+mj-ea", "+mj-cs"):
            return self.major
        if typeface in ("+mn-lt", "+mn-ea", "+mn-cs"):
            return self.minor
        return typeface or None

    def slot(self, name: str) -> str:
        return self.clr_map.get(name, name)

    def color(self, el) -> Color | None:
        """Resolve a colour choice element (srgbClr, schemeClr, …) or a container holding one."""
        if el is None:
            return None
        if el.tag in (qn("a:solidFill"), qn("a:fgClr"), qn("a:bgClr")) or not el.tag.endswith("Clr"):
            el = next((c for c in el if c.tag.endswith("Clr")), None)
            if el is None:
                return None
        tag = el.tag.split("}")[1]
        scheme = None
        if tag == "srgbClr":
            base = "#" + el.get("val", "000000").upper()
        elif tag == "schemeClr":
            val = el.get("val", "tx1")
            if val == "phClr":
                return None  # placeholder colour: filled in by the caller's style context
            scheme = self.slot(val)
            base = self.scheme.get(scheme, "#000000")
        elif tag == "sysClr":
            base = "#" + (el.get("lastClr") or SYS.get(el.get("val", ""), "000000")).upper()
        elif tag == "prstClr":
            base = "#" + PRESET.get(el.get("val", "black"), "000000")
        elif tag == "scrgbClr":
            rgb = [int(el.get(k, "0")) / 100000 for k in ("r", "g", "b")]
            base = "#" + "".join(f"{round(max(0, min(1, c)) * 255):02X}" for c in rgb)
        elif tag == "hslClr":
            h = int(el.get("hue", "0")) / 60000 / 360
            s = int(el.get("sat", "0")) / 100000
            lum = int(el.get("lum", "0")) / 100000
            rr, gg, bb = colorsys.hls_to_rgb(h, lum, s)
            base = "#" + "".join(f"{round(c * 255):02X}" for c in (rr, gg, bb))
        else:
            return None
        hex_, alpha, modified = apply_transforms(base, el)
        return Color(hex_, alpha, scheme if (scheme and not modified and self.tokens) else None)


def _base_hex(el) -> str:
    tag = el.tag.split("}")[1]
    if tag == "srgbClr":
        return "#" + el.get("val", "000000").upper()
    if tag == "sysClr":
        return "#" + (el.get("lastClr") or SYS.get(el.get("val", ""), "000000")).upper()
    return "#000000"


def _latin(fs, which: str) -> str | None:
    if fs is None:
        return None
    el = fs.find(f"{qn(which)}/{qn('a:latin')}")
    return el.get("typeface") if el is not None else None


def apply_transforms(hex_: str, el) -> tuple[str, float, bool]:
    """Apply lumMod/lumOff/tint/shade/satMod/alpha children. Returns (hex, alpha, modified?)."""
    r_, g_, b_ = (int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5))
    alpha = 1.0
    modified = False
    for t in el:
        name = t.tag.split("}")[1]
        v = int(t.get("val", "100000")) / 100000
        if name == "alpha":
            alpha = v
            continue
        modified = True
        if name in ("lumMod", "lumOff", "satMod"):
            h, lum, s = colorsys.rgb_to_hls(r_, g_, b_)
            if name == "lumMod":
                lum *= v
            elif name == "lumOff":
                lum += v
            else:
                s *= v
            r_, g_, b_ = colorsys.hls_to_rgb(h, max(0, min(1, lum)), max(0, min(1, s)))
        elif name == "tint":   # towards white
            r_, g_, b_ = (c + (1 - c) * (1 - v) for c in (r_, g_, b_))
        elif name == "shade":  # towards black
            r_, g_, b_ = (c * v for c in (r_, g_, b_))
        else:
            modified = modified  # other transforms (hueMod, comp, inv, gray…) are rare; keep base colour
    out = "#" + "".join(f"{round(max(0, min(1, c)) * 255):02X}" for c in (r_, g_, b_))
    return out, alpha, modified
