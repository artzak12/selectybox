"""Lectura en voz del anuncio (español). Se ejecuta en un hilo aparte."""

from __future__ import annotations

import logging
import re
import threading

logger = logging.getLogger(__name__)


def _pick_spanish_voice(engine) -> None:
    try:
        voices = engine.getProperty("voices") or []
    except Exception:
        return
    best = None
    for v in voices:
        vid = (getattr(v, "id", "") or "").lower()
        name = (getattr(v, "name", "") or "").lower()
        langs = getattr(v, "languages", None) or []
        lang_s = " ".join(str(x).lower() for x in langs)
        if "es" in vid or "spanish" in name or "español" in name or "es_" in vid:
            if best is None:
                best = v
            if "es-es" in vid or "helena" in name or "laura" in name or "sabina" in name:
                best = v
                break
    if best and getattr(best, "id", None):
        engine.setProperty("voice", best.id)


def _normalize_for_speech(text: str) -> str:
    t = text.replace("…", ".")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def speak_announcement_async(
    line1: str,
    line2: str,
    *,
    rate: int | None = None,
) -> None:
    """No bloquea la UI; usa SAPI/pyttsx3 en Windows."""

    full = _normalize_for_speech(f"{line1} {line2}")

    def _run() -> None:
        try:
            import pyttsx3
        except ImportError:
            logger.warning("pyttsx3 no instalado: pip install pyttsx3")
            return
        try:
            engine = pyttsx3.init()
            _pick_spanish_voice(engine)
            if rate is not None:
                engine.setProperty("rate", rate)
            else:
                try:
                    base = int(engine.getProperty("rate"))
                except Exception:
                    base = 200
                # Más lento que el defecto (pyttsx3 ~200; valores bajos = habla más pausada).
                engine.setProperty("rate", max(120, int(base * 0.68)))
            engine.say(full)
            engine.runAndWait()
        except Exception as e:
            logger.warning("TTS error: %s", e)

    threading.Thread(target=_run, name="SelecyBox-TTS", daemon=True).start()
