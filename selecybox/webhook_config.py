"""Configuración del webhook local (`data/webhook.json`)."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEBHOOK_CONFIG_PATH = ROOT / "data" / "webhook.json"
WEBHOOK_EXAMPLE_PATH = ROOT / "data" / "webhook.example.json"

DEFAULT_CONFIG: dict = {
    "enabled": True,
    "port": 8765,
    "shared_secret": "cambia-esto-por-un-secreto-largo-y-unico",
    # Copia aquí el «signing secret» que muestra Shopify al crear el webhook (no la API secret de la app).
    "shopify_webhook_secret": "",
    "product_map": {
        "_comentario": "Claves = product_id, variant_id o sku (como texto). Valores: textil_l, textil_xl, no_textil_l, new_l, zara_vintage_xl"
    },
}


def load_webhook_config() -> dict:
    """Fusiona archivo con valores por defecto."""
    cfg = deepcopy(DEFAULT_CONFIG)
    if WEBHOOK_CONFIG_PATH.is_file():
        try:
            data = json.loads(WEBHOOK_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
        except (json.JSONDecodeError, OSError):
            pass
    cfg["product_map"] = {
        str(k): str(v)
        for k, v in (cfg.get("product_map") or {}).items()
        if not str(k).startswith("_")
    }
    return cfg


def ensure_example_file() -> None:
    """Crea `webhook.example.json` si no existe (plantilla)."""
    if WEBHOOK_EXAMPLE_PATH.is_file():
        return
    WEBHOOK_EXAMPLE_PATH.parent.mkdir(parents=True, exist_ok=True)
    ex = deepcopy(DEFAULT_CONFIG)
    ex["product_map"] = {
        "1234567890123": "textil_l",
        "9876543210987": "textil_xl",
    }
    WEBHOOK_EXAMPLE_PATH.write_text(
        json.dumps(ex, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def ensure_webhook_config_file() -> None:
    """Si no existe `webhook.json`, lo crea copiando el ejemplo."""
    ensure_example_file()
    if WEBHOOK_CONFIG_PATH.is_file():
        return
    WEBHOOK_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    if WEBHOOK_EXAMPLE_PATH.is_file():
        WEBHOOK_CONFIG_PATH.write_text(WEBHOOK_EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        WEBHOOK_CONFIG_PATH.write_text(
            json.dumps(deepcopy(DEFAULT_CONFIG), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
