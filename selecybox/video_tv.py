"""Vídeo promocional en bucle para la pantalla TV (Selectybox.mp4)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent

VIDEO_NAMES = (
    "Selectybox.mp4",
    "selectybox.mp4",
    "SelectyBox.mp4",
    "SELECTYBOX.MP4",
)


def find_selectybox_video() -> Path | None:
    """Busca el MP4 en la raíz del proyecto, assets/ o slideshow/."""
    dirs = [ROOT, ROOT / "assets", ROOT / "slideshow"]
    for d in dirs:
        if not d.is_dir():
            continue
        for name in VIDEO_NAMES:
            p = d / name
            if p.is_file():
                return p
    return None


def letterbox_bgr(frame, out_w: int, out_h: int, cv2_mod) -> object | None:
    """Recorte BGR de OpenCV a out_w×out_h manteniendo proporción (rápido, sin PIL)."""
    import numpy as np

    if frame is None or frame.size == 0:
        return None
    h, w = frame.shape[:2]
    if w <= 0 or h <= 0:
        return None
    out_w = max(2, int(out_w))
    out_h = max(2, int(out_h))
    scale = min(out_w / w, out_h / h)
    nw = max(1, int(w * scale))
    nh = max(1, int(h * scale))
    # LINEAR es más rápido que AREA en downscale grande (TV en tiempo real).
    resized = cv2_mod.resize(frame, (nw, nh), interpolation=cv2_mod.INTER_LINEAR)
    canvas = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    y0 = (out_h - nh) // 2
    x0 = (out_w - nw) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = resized
    return canvas


def letterbox_rgb(pil: Image.Image, tw: int, th: int) -> Image.Image:
    """Escala manteniendo proporción y rellena con negro."""
    tw = max(2, tw)
    th = max(2, th)
    if pil.mode != "RGB":
        pil = pil.convert("RGB")
    sw, sh = pil.size
    if sw <= 0 or sh <= 0:
        return Image.new("RGB", (tw, th), (0, 0, 0))
    scale = min(tw / sw, th / sh)
    nw, nh = max(1, int(sw * scale)), max(1, int(sh * scale))
    resized = pil.resize((nw, nh), Image.Resampling.LANCZOS)
    out = Image.new("RGB", (tw, th), (0, 0, 0))
    out.paste(resized, ((tw - nw) // 2, (th - nh) // 2))
    return out


def try_import_cv2():
    try:
        import cv2  # type: ignore

        return cv2
    except ImportError:
        return None
