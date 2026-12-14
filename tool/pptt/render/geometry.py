"""Preset shape geometry as outlines in a w x h box (base pixels).

Covers the presets that appear in real templates; anything else falls back to its bounding
rectangle and is reported as approximated. Adjust values use PowerPoint's defaults, since the
IR keeps only the preset name (and the corner radius for rounded rectangles).
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class Outline:
    kind: str                     # rect | ellipse | roundRect | poly | line
    points: list[tuple[float, float]] | None = None   # poly / line, in px
    radius: float = 0.0           # roundRect corner radius, px
    exact: bool = True

    def polygon_pct(self, w: float, h: float) -> str:
        """CSS polygon() for clip-path, in percentages of the box."""
        pts = self.points or [(0, 0), (w, 0), (w, h), (0, h)]
        return "polygon(" + ", ".join(f"{_p(x / w * 100)}% {_p(y / h * 100)}%" for x, y in pts) + ")"

    def svg(self, w: float, h: float, attrs: str = "") -> str:
        if self.kind == "rect":
            return f'<rect x="0" y="0" width="{_p(w)}" height="{_p(h)}"{attrs}/>'
        if self.kind == "ellipse":
            return f'<ellipse cx="{_p(w / 2)}" cy="{_p(h / 2)}" rx="{_p(w / 2)}" ry="{_p(h / 2)}"{attrs}/>'
        if self.kind == "roundRect":
            return (f'<rect x="0" y="0" width="{_p(w)}" height="{_p(h)}" rx="{_p(self.radius)}" '
                    f'ry="{_p(self.radius)}"{attrs}/>')
        if self.kind == "line":
            (x1, y1), (x2, y2) = self.points
            return f'<line x1="{_p(x1)}" y1="{_p(y1)}" x2="{_p(x2)}" y2="{_p(y2)}"{attrs}/>'
        pts = " ".join(f"{_p(x)},{_p(y)}" for x, y in self.points)
        return f'<polygon points="{pts}"{attrs}/>'


def _p(v: float) -> str:
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def outline(preset: str | None, w: float, h: float, radius_fraction: float | None = None) -> Outline:
    p = preset or "rect"
    ss = min(w, h)
    if p == "rect":
        return Outline("rect")
    if p in ("ellipse", "flowChartConnector"):
        return Outline("ellipse")
    if p in ("roundRect", "flowChartAlternateProcess"):
        frac = 0.16667 if radius_fraction is None else radius_fraction
        return Outline("roundRect", radius=frac * ss)
    if p in ("line", "straightConnector1", "bentConnector3", "curvedConnector3"):
        return Outline("line", [(0, 0), (w, h)], exact=p in ("line", "straightConnector1"))
    poly = _POLY.get(p)
    if poly:
        return Outline("poly", poly(w, h, ss))
    if p in ("star4", "star5", "star6", "star8"):
        n = int(p[4:])
        inner = {4: 0.25, 5: 0.381966, 6: 0.5, 8: 0.62}[n]  # PowerPoint default adj ratios
        pts = []
        for i in range(n * 2):
            a = -math.pi / 2 + i * math.pi / n
            rr = 1 if i % 2 == 0 else inner
            pts.append((w / 2 + w / 2 * rr * math.cos(a), h / 2 + h / 2 * rr * math.sin(a)))
        return Outline("poly", pts)
    return Outline("rect", exact=False)


_POLY = {
    "triangle": lambda w, h, ss: [(w / 2, 0), (w, h), (0, h)],
    "rtTriangle": lambda w, h, ss: [(0, 0), (w, h), (0, h)],
    "diamond": lambda w, h, ss: [(w / 2, 0), (w, h / 2), (w / 2, h), (0, h / 2)],
    "flowChartDecision": lambda w, h, ss: [(w / 2, 0), (w, h / 2), (w / 2, h), (0, h / 2)],
    "parallelogram": lambda w, h, ss: [(0.25 * ss, 0), (w, 0), (w - 0.25 * ss, h), (0, h)],
    "trapezoid": lambda w, h, ss: [(0.25 * ss, 0), (w - 0.25 * ss, 0), (w, h), (0, h)],
    "pentagon": lambda w, h, ss: [(w / 2, 0), (w, 0.38 * h), (0.81 * w, h), (0.19 * w, h), (0, 0.38 * h)],
    "hexagon": lambda w, h, ss: [(0.25 * ss, 0), (w - 0.25 * ss, 0), (w, h / 2), (w - 0.25 * ss, h),
                                 (0.25 * ss, h), (0, h / 2)],
    "octagon": lambda w, h, ss: [(0.29289 * ss, 0), (w - 0.29289 * ss, 0), (w, 0.29289 * ss),
                                 (w, h - 0.29289 * ss), (w - 0.29289 * ss, h), (0.29289 * ss, h),
                                 (0, h - 0.29289 * ss), (0, 0.29289 * ss)],
    "homePlate": lambda w, h, ss: [(0, 0), (w - 0.5 * ss, 0), (w, h / 2), (w - 0.5 * ss, h), (0, h)],
    "chevron": lambda w, h, ss: [(0, 0), (w - 0.5 * ss, 0), (w, h / 2), (w - 0.5 * ss, h), (0, h),
                                 (0.5 * ss, h / 2)],
    "rightArrow": lambda w, h, ss: [(0, h * 0.25), (w - 0.5 * ss, h * 0.25), (w - 0.5 * ss, 0), (w, h / 2),
                                    (w - 0.5 * ss, h), (w - 0.5 * ss, h * 0.75), (0, h * 0.75)],
    "leftArrow": lambda w, h, ss: [(w, h * 0.25), (0.5 * ss, h * 0.25), (0.5 * ss, 0), (0, h / 2),
                                   (0.5 * ss, h), (0.5 * ss, h * 0.75), (w, h * 0.75)],
    "upArrow": lambda w, h, ss: [(w * 0.25, h), (w * 0.25, 0.5 * ss), (0, 0.5 * ss), (w / 2, 0),
                                 (w, 0.5 * ss), (w * 0.75, 0.5 * ss), (w * 0.75, h)],
    "downArrow": lambda w, h, ss: [(w * 0.25, 0), (w * 0.25, h - 0.5 * ss), (0, h - 0.5 * ss), (w / 2, h),
                                   (w, h - 0.5 * ss), (w * 0.75, h - 0.5 * ss), (w * 0.75, 0)],
    "plus": lambda w, h, ss: [(0.25 * ss, 0), (w - 0.25 * ss, 0), (w - 0.25 * ss, 0.25 * ss), (w, 0.25 * ss),
                              (w, h - 0.25 * ss), (w - 0.25 * ss, h - 0.25 * ss), (w - 0.25 * ss, h),
                              (0.25 * ss, h), (0.25 * ss, h - 0.25 * ss), (0, h - 0.25 * ss), (0, 0.25 * ss),
                              (0.25 * ss, 0.25 * ss)],
    "snip1Rect": lambda w, h, ss: [(0, 0), (w - 0.16667 * ss, 0), (w, 0.16667 * ss), (w, h), (0, h)],
    "flowChartProcess": lambda w, h, ss: [(0, 0), (w, 0), (w, h), (0, h)],
}
