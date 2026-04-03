"""Imágenes para la pantalla TV en reposo (sin anuncio de compra)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent

SLIDESHOW_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


def slideshow_dirs() -> list[Path]:
    return [
        ROOT / "slideshow",
        ROOT / "assets" / "slideshow",
        ROOT / "imagenes_tv",
    ]


def list_slideshow_images() -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for d in slideshow_dirs():
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.is_file() and p.suffix.lower() in SLIDESHOW_EXTENSIONS:
                rp = p.resolve()
                if rp not in seen:
                    seen.add(rp)
                    out.append(p)
    return out


def load_slide_pil(path: Path, max_w: int, max_h: int) -> Image.Image | None:
    if max_w < 50 or max_h < 50:
        return None
    try:
        im = Image.open(path)
        try:
            from PIL import ImageOps

            im = ImageOps.exif_transpose(im)
        except Exception:
            pass
        im = im.convert("RGBA")
        im.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
    except OSError:
        return None
    bg = Image.new("RGB", im.size, (12, 12, 16))
    alpha = im.split()[3] if im.mode == "RGBA" else None
    bg.paste(im.convert("RGBA"), mask=alpha)
    return bg
