"""Unit conversions. OOXML lengths are EMU (914400 per inch, 12700 per point)."""

from __future__ import annotations

EMU_PER_INCH = 914400
EMU_PER_PT = 12700


def emu_to_pt(emu: int | float) -> float:
    return emu / EMU_PER_PT


def pct(val: str | int | None, default: float | None = None) -> float | None:
    """ST_Percentage / ST_PositiveFixedPercentage: 100000 = 100%. Returns a fraction (1.0 = 100%)."""
    if val is None:
        return default
    s = str(val)
    if s.endswith("%"):
        return float(s[:-1]) / 100.0
    return int(s) / 100000.0


def angle(val: str | int | None) -> float:
    """ST_Angle: 60000ths of a degree."""
    return 0.0 if val is None else int(val) / 60000.0


def hundredths_pt(val: str | int | None) -> float | None:
    """Font sizes (sz) are in hundredths of a point."""
    return None if val is None else int(val) / 100.0


def r(x: float, digits: int = 4) -> float:
    """Round for stable JSON output."""
    v = round(float(x), digits)
    return 0.0 if v == 0 else v


class Canvas:
    """Converts EMU to the template's units: fractions of the slide, and base pixels."""

    def __init__(self, width_emu: int, height_emu: int, base_width_px: int):
        self.w = width_emu
        self.h = height_emu
        self.base_w = base_width_px
        self.base_h = round(base_width_px * height_emu / width_emu)
        self.px_per_emu = base_width_px / width_emu

    def box(self, x: int, y: int, cx: int, cy: int) -> list[float]:
        return [r(x / self.w), r(y / self.h), r(cx / self.w), r(cy / self.h)]

    def px(self, emu: int | float) -> float:
        return r(emu * self.px_per_emu, 2)

    def pt_to_px(self, pt: float) -> float:
        return self.px(pt * EMU_PER_PT)

    @property
    def aspect(self) -> str:
        from math import gcd
        a, b = self.w, self.h
        for nice in ((16, 9), (4, 3), (16, 10), (1, 1), (3, 2), (21, 9)):
            if abs(a / b - nice[0] / nice[1]) < 0.005:
                return f"{nice[0]}:{nice[1]}"
        g = gcd(a, b)
        return f"{a // g}:{b // g}"
