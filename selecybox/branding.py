"""Logo y paleta de colores derivada del branding."""

from __future__ import annotations

import colorsys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def find_logo_path() -> Path | None:
    """Busca logo.png en la raíz del proyecto o en assets/."""
    candidates = [
        ROOT / "logo.png",
        ROOT / "Logo.png",
        ROOT / "assets" / "logo.png",
        ROOT / "assets" / "Logo.png",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def _hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(x))) for x in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(a[i] * (1 - t) + b[i] * t) for i in range(3))


def _brighten(rgb: tuple[int, int, int], f: float = 1.12) -> tuple[int, int, int]:
    r, g, b = rgb
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    v = min(1.0, v * f)
    s = min(1.0, s * 1.05)
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return int(r * 255), int(g * 255), int(b * 255)


def _hue_shift(rgb: tuple[int, int, int], degrees: float) -> tuple[int, int, int]:
    r, g, b = [x / 255.0 for x in rgb]
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    h = (h + degrees / 360.0) % 1.0
    r, g, b = colorsys.hsv_to_rgb(h, min(1.0, s * 0.95), min(1.0, v * 1.02))
    return int(r * 255), int(g * 255), int(b * 255)


def average_accent_from_image(path: Path) -> tuple[int, int, int] | None:
    try:
        im = Image.open(path).convert("RGB")
    except OSError:
        return None
    im = im.resize((72, 72), Image.Resampling.LANCZOS)
    r_acc, g_acc, b_acc, n = 0, 0, 0, 0
    for r, g, b in im.getdata():
        lum = (r + g + b) / 3
        if 22 < lum < 238:
            r_acc += r
            g_acc += g
            b_acc += b
            n += 1
    if n == 0:
        for r, g, b in im.getdata():
            r_acc += r
            g_acc += g
            b_acc += b
            n += 1
    if n == 0:
        return None
    return r_acc // n, g_acc // n, b_acc // n


def build_palette(logo_path: Path | None) -> dict[str, str]:
    """Colores para CustomTkinter (hex)."""
    default_accent = (212, 175, 55)
    base = average_accent_from_image(logo_path) if logo_path else None
    if base is None:
        base = default_accent

    accent = _brighten(base, 1.15)
    accent2 = _hue_shift(accent, 42)
    deep = (10, 10, 14)
    surface = _mix(deep, accent, 0.12)
    surface_elev = _mix(surface, accent, 0.08)
    border = _mix(accent, deep, 0.55)
    text_muted = _mix((220, 218, 210), deep, 0.35)

    return {
        "bg": _hex(deep),
        "surface": _hex(surface),
        "surface_elev": _hex(surface_elev),
        "accent": _hex(accent),
        "accent2": _hex(accent2),
        "border": _hex(border),
        "text": "#f2f0eb",
        "text_muted": _hex(text_muted),
        "success": "#4ade80",
        "danger": "#fb7185",
    }


def load_logo_pil(path: Path | None, max_height: int | None = 96) -> Image.Image | None:
    """Carga el logo en RGBA. Si max_height es None, solo limita altura excesiva (TV / alta calidad)."""
    if path is None or not path.is_file():
        return None
    try:
        im = Image.open(path).convert("RGBA")
    except OSError:
        return None
    w, h = im.size
    if h <= 0:
        return None
    cap = 2400 if max_height is None else max_height
    if h > cap:
        nw = max(1, int(w * cap / h))
        im = im.resize((nw, cap), Image.Resampling.LANCZOS)
    return im
