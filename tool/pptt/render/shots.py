"""Turning slides into pixels: LibreOffice for decks, Chromium (Playwright) for HTML, SSIM to compare."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image


class RenderUnavailable(RuntimeError):
    pass


# ---------------------------------------------------------------- LibreOffice

def deck_to_pngs(deck: Path, out_dir: Path, width: int) -> list[Path]:
    """Render every visible slide of a deck to PNG (hidden slides are not exported)."""
    from pptt.doctor import find_soffice
    soffice = find_soffice()
    if not soffice:
        raise RenderUnavailable("LibreOffice is not installed (run `pptt doctor`).")
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as profile, tempfile.TemporaryDirectory() as pdf_dir:
        proc = subprocess.run(
            [soffice, f"-env:UserInstallation=file://{profile}", "--headless", "--convert-to", "pdf",
             "--outdir", pdf_dir, str(deck)], capture_output=True, text=True, timeout=600)
        pdf = Path(pdf_dir) / (deck.stem + ".pdf")
        if proc.returncode != 0 or not pdf.exists():
            raise RenderUnavailable(f"LibreOffice could not render {deck.name}: {proc.stderr.strip()[:300]}")
        prefix = out_dir / deck.stem
        proc = subprocess.run(["pdftoppm", "-png", "-scale-to-x", str(width), "-scale-to-y", "-1",
                               str(pdf), str(prefix)], capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            raise RenderUnavailable(f"pdftoppm failed: {proc.stderr.strip()[:300]}")
    return sorted(out_dir.glob(f"{deck.stem}-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))


# ---------------------------------------------------------------- Chromium

class Browser:
    """One Chromium for many screenshots."""

    def __init__(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise RenderUnavailable("Python Playwright is missing: pip install -e \"tool[render]\"") from e
        from pptt.doctor import find_chromium
        self._pw = sync_playwright().start()
        exe = find_chromium()
        try:
            self._browser = self._pw.chromium.launch(executable_path=exe) if exe else self._pw.chromium.launch()
        except Exception as e:
            self._pw.stop()
            raise RenderUnavailable(f"Chromium could not start: {e}") from e

    def shoot(self, html_file: Path, png: Path, width: int, aspect: float) -> Path:
        height = round(width / aspect)
        page = self._browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        try:
            page.goto(html_file.resolve().as_uri())
            page.evaluate("document.fonts.ready.then(() => window.ppttFit && window.ppttFit())")
            page.wait_for_timeout(50)
            png.parent.mkdir(parents=True, exist_ok=True)
            page.locator(".pptt-slide").first.screenshot(path=str(png))
        finally:
            page.close()
        return png

    def close(self):
        self._browser.close()
        self._pw.stop()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# ---------------------------------------------------------------- comparison

def _load(path: Path, mode: str, size: tuple[int, int] | None = None) -> np.ndarray:
    im = Image.open(path).convert(mode)
    if size and im.size != size:
        im = im.resize(size, Image.BILINEAR)
    return np.asarray(im, dtype=np.float64)


def _box(a: np.ndarray, k: int) -> np.ndarray:
    """Mean over k x k windows (valid region), via integral images."""
    c = np.pad(a, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return s / (k * k)


def ssim(a_path: Path, b_path: Path, window: int = 8, color: bool = False) -> float:
    """Mean structural similarity of two images (b is resized to a's size). Grayscale by default;
    with color=True, the lowest of the R, G and B channel scores (so a colour change counts)."""
    if color:
        a = _load(a_path, "RGB")
        b = _load(b_path, "RGB", (a.shape[1], a.shape[0]))
        return min(_ssim(a[..., i], b[..., i], window) for i in range(3))
    a = _load(a_path, "L")
    return _ssim(a, _load(b_path, "L", (a.shape[1], a.shape[0])), window)


def _ssim(a: np.ndarray, b: np.ndarray, window: int) -> float:
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu_a, mu_b = _box(a, window), _box(b, window)
    va = _box(a * a, window) - mu_a ** 2
    vb = _box(b * b, window) - mu_b ** 2
    cov = _box(a * b, window) - mu_a * mu_b
    s = ((2 * mu_a * mu_b + c1) * (2 * cov + c2)) / ((mu_a ** 2 + mu_b ** 2 + c1) * (va + vb + c2))
    return float(s.mean())


def side_by_side(a: Path, b: Path, out: Path, label_h: int = 0) -> Path:
    ia, ib = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
    ib = ib.resize(ia.size)
    canvas = Image.new("RGB", (ia.width * 2 + 8, ia.height), "white")
    canvas.paste(ia, (0, 0))
    canvas.paste(ib, (ia.width + 8, 0))
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)
    return out
