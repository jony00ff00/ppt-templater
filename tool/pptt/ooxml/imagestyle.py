"""Capturing the styling applied to a picture (or to an image used as a shape fill).

Produces a dict matching the IR's `imageStyle` definition. Crop is recorded separately
because it belongs to the particular image, not to the style a slot applies to new images.
"""

from __future__ import annotations

from typing import Any

from pptt.ooxml import qn
from pptt.ooxml.color import Theme
from pptt.ooxml.units import Canvas, angle, pct, r

A14_IMGPROPS = "{http://schemas.microsoft.com/office/drawing/2010/main}imgProps"
A14_ARTISTIC = "{http://schemas.microsoft.com/office/drawing/2010/main}imgLayer"


def crop(blip_fill) -> dict[str, float] | None:
    src = blip_fill.find(qn("a:srcRect")) if blip_fill is not None else None
    if src is None:
        return None
    vals = {k: r(int(src.get(k, "0")) / 100000) for k in ("l", "t", "r", "b")}
    return vals if any(vals.values()) else None


def _color_ref(theme: Theme, el) -> str | None:
    c = theme.color(el)
    return c.ref() if c else None


def _alpha(theme: Theme, el) -> float:
    c = theme.color(el)
    return r(c.alpha, 3) if c else 1.0


def capture(element, blip_fill, theme: Theme, canvas: Canvas, box_emu: tuple[int, int]) -> dict[str, Any]:
    """`element` is the p:pic or p:sp; `blip_fill` its a:blipFill / p:blipFill; box_emu = (cx, cy)."""
    style: dict[str, Any] = {}
    unsupported: list[str] = []
    sppr = element.find(qn("p:spPr"))

    # Fill mode
    if blip_fill is not None:
        style["fit"] = "tile" if blip_fill.find(qn("a:tile")) is not None else "cover"

    # Mask: the shape's geometry
    if sppr is not None:
        geom = sppr.find(qn("a:prstGeom"))
        if geom is not None and geom.get("prst", "rect") != "rect":
            prst = geom.get("prst")
            mask: dict[str, Any] = {"preset": prst}
            if prst == "roundRect":
                adj = 16667  # PowerPoint's default corner size
                for gd in geom.iter(qn("a:gd")):
                    if gd.get("name") == "adj":
                        adj = int(gd.get("fmla", "val 16667").split()[-1])
                # Radius as a fraction of the shorter side.
                mask["radius"] = r(adj / 100000)
            style["mask"] = mask
        elif sppr.find(qn("a:custGeom")) is not None:
            style["mask"] = {"preset": "custom"}
            unsupported.append("custom geometry mask (approximated by its bounding box)")

        # Border
        ln = sppr.find(qn("a:ln"))
        if ln is not None and ln.find(qn("a:noFill")) is None:
            fill = ln.find(qn("a:solidFill"))
            if fill is not None or ln.get("w"):
                border: dict[str, Any] = {"width": canvas.px(int(ln.get("w", "9525")))}
                if fill is not None:
                    border["color"] = _color_ref(theme, fill)
                dash = ln.find(qn("a:prstDash"))
                if dash is not None and dash.get("val", "solid") != "solid":
                    border["dash"] = dash.get("val")
                if ln.get("cmpd", "sng") != "sng":
                    border["compound"] = ln.get("cmpd")
                style["border"] = {k: v for k, v in border.items() if v is not None}

        # Effects
        eff = sppr.find(qn("a:effectLst"))
        if eff is not None:
            for e in eff:
                name = e.tag.split("}")[1]
                clr = next((c for c in e if c.tag.endswith("Clr")), None)
                if name in ("outerShdw", "innerShdw", "prstShdw"):
                    style["shadow"] = {
                        "kind": {"outerShdw": "outer", "innerShdw": "inner", "prstShdw": "perspective"}[name],
                        "blur": canvas.px(int(e.get("blurRad", "0"))),
                        "dist": canvas.px(int(e.get("dist", "0"))),
                        "angle": r(angle(e.get("dir")), 2),
                        "color": _color_ref(theme, clr) or "#000000",
                        "alpha": _alpha(theme, clr) if clr is not None else 1.0,
                    }
                    if name == "prstShdw":
                        unsupported.append("preset shadow (approximated as a drop shadow)")
                elif name == "glow":
                    style["glow"] = {"radius": canvas.px(int(e.get("rad", "0"))),
                                     "color": _color_ref(theme, clr) or "#000000",
                                     "alpha": _alpha(theme, clr) if clr is not None else 1.0}
                elif name == "softEdge":
                    style["softEdge"] = {"radius": canvas.px(int(e.get("rad", "0")))}
                elif name == "reflection":
                    style["reflection"] = {"dist": canvas.px(int(e.get("dist", "0"))),
                                           "size": r(pct(e.get("endPos"), 1.0), 3),
                                           "alpha": r(pct(e.get("stA"), 1.0), 3)}
                elif name == "blur":
                    style["artistic"] = {"effect": "blur", "params": {"radius": canvas.px(int(e.get("rad", "0")))}}
                else:
                    unsupported.append(f"effect {name}")
        if sppr.find(qn("a:scene3d")) is not None or sppr.find(qn("a:sp3d")) is not None:
            unsupported.append("3D effects")

        # Rotation and flips
        xfrm = sppr.find(qn("a:xfrm"))
        if xfrm is not None:
            if xfrm.get("rot"):
                style["rotation"] = r(angle(xfrm.get("rot")), 2)
            if xfrm.get("flipH") in ("1", "true"):
                style["flipH"] = True
            if xfrm.get("flipV") in ("1", "true"):
                style["flipV"] = True

    # Effects on the image itself (inside a:blip)
    blip = blip_fill.find(qn("a:blip")) if blip_fill is not None else None
    if blip is not None:
        for e in blip:
            name = e.tag.split("}")[1]
            if name == "alphaModFix":
                style["opacity"] = r(pct(e.get("amt"), 1.0), 3)
            elif name == "grayscl":
                style["recolor"] = {"kind": "grayscale"}
            elif name == "duotone":
                cols = [c for c in e if c.tag.endswith("Clr")]
                if len(cols) == 2:
                    style["recolor"] = {"kind": "duotone", "dark": _color_ref(theme, cols[0]),
                                        "light": _color_ref(theme, cols[1])}
            elif name == "clrChange":
                to = e.find(qn("a:clrTo"))
                style["recolor"] = {"kind": "colorChange",
                                    "color": _color_ref(theme, to) if to is not None else "#FFFFFF"}
                unsupported.append("colour change (approximated)")
            elif name == "lum":
                if e.get("bright"):
                    style["brightness"] = r(1 + pct(e.get("bright"), 0.0), 3)
                if e.get("contrast"):
                    style["contrast"] = r(1 + pct(e.get("contrast"), 0.0), 3)
            elif name == "biLevel":
                unsupported.append("black-and-white threshold")
            elif name == "extLst":
                for ext in e.iter(A14_IMGPROPS):
                    layer = ext.find(f".//{A14_ARTISTIC}")
                    effects = [c.tag.split("}")[1] for c in (layer.iter() if layer is not None else [])
                               if c.tag.split("}")[1].startswith("artistic")]
                    if effects:
                        style["artistic"] = {"effect": effects[0], "params": {}}
                        unsupported.append(f"artistic effect {effects[0]}")
            elif name in ("blur",):
                style["artistic"] = {"effect": "blur", "params": {"radius": canvas.px(int(e.get("rad", "0")))}}
    if unsupported:
        style["unsupported"] = sorted(set(unsupported))
    return style


def style_name(style: dict[str, Any]) -> str:
    """A readable token name built from the style's features."""
    parts: list[str] = []
    mask = style.get("mask", {}).get("preset")
    if mask:
        parts.append({"roundRect": "rounded", "ellipse": "circle"}.get(mask, mask.lower()))
    for key, word in (("border", "border"), ("shadow", "shadow"), ("glow", "glow"), ("softEdge", "soft"),
                      ("reflection", "reflection")):
        if key in style:
            parts.append(word)
    if "recolor" in style:
        parts.append({"grayscale": "grayscale", "duotone": "duotone", "colorChange": "recolor", "wash": "wash"}
                     [style["recolor"]["kind"]])
    if "opacity" in style:
        parts.append("faded")
    if "brightness" in style or "contrast" in style:
        parts.append("adjusted")
    if "rotation" in style or "flipH" in style or "flipV" in style:
        parts.append("rotated")
    if style.get("fit") == "tile":
        parts.append("tiled")
    if "artistic" in style:
        parts.append("artistic")
    return "-".join(parts) or "plain"
