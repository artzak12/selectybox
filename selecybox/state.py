"""Estado compartido en memoria (luego se puede persistir o enlazar con Shopify)."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

PERSIST_PATH = Path(__file__).resolve().parent.parent / "data" / "session_state.json"


class BoxType(str, Enum):
    TEXTIL_L = "textil_l"
    TEXTIL_XL = "textil_xl"
    NO_TEXTIL_L = "no_textil_l"
    NEW_L = "new_l"
    ZARA_VINTAGE_XL = "zara_vintage_xl"

    @property
    def display_name(self) -> str:
        return BOX_TYPE_LABELS[self]

    @property
    def description(self) -> str:
        return BOX_TYPE_DESCRIPTIONS[self]

    @property
    def price_eur(self) -> int:
        return BOX_TYPE_PRICES_EUR[self]


BOX_TYPE_LABELS: dict[BoxType, str] = {
    BoxType.TEXTIL_L: "Box Textil L",
    BoxType.TEXTIL_XL: "Box Textil XL",
    BoxType.NO_TEXTIL_L: "Box No Textil L",
    BoxType.NEW_L: "Box New L",
    BoxType.ZARA_VINTAGE_XL: "Box Zara Vintage XL",
}

BOX_TYPE_PRICES_EUR: dict[BoxType, int] = {
    BoxType.TEXTIL_L: 84,
    BoxType.TEXTIL_XL: 159,
    BoxType.NO_TEXTIL_L: 89,
    BoxType.NEW_L: 79,
    BoxType.ZARA_VINTAGE_XL: 149,
}

BOX_TYPE_DESCRIPTIONS: dict[BoxType, str] = {
    BoxType.TEXTIL_L: "caja textil talla L",
    BoxType.TEXTIL_XL: "caja textil talla XL",
    BoxType.NO_TEXTIL_L: "caja sin textil talla L",
    BoxType.NEW_L: "caja New talla L",
    BoxType.ZARA_VINTAGE_XL: "caja Zara Vintage talla XL",
}

# Compras guardadas con claves antiguas (sesiones previas)
LEGACY_BOX_LABELS: dict[str, str] = {
    "textil_s": "Caja TEXTIL S (hist.)",
    "textil_l": "Caja TEXTIL L (hist.)",
    "textil_mix_l": "Caja TEXTIL MIX L (hist.)",
    "zara_vintage_mix_l": "Caja Zara Vintage MIX L (hist.)",
    "no_textil": "Caja NO TEXTIL (hist.)",
}

LEGACY_BOX_PRICES_EUR: dict[str, int] = {
    "textil_s": 0,
    "textil_l": 84,
    "textil_mix_l": 0,
    "zara_vintage_mix_l": 149,
    "no_textil": 89,
}


def box_display_name(value: str) -> str:
    try:
        return BoxType(value).display_name
    except ValueError:
        return LEGACY_BOX_LABELS.get(value, value)


def price_for_box_type(value: str) -> int:
    try:
        return BoxType(value).price_eur
    except ValueError:
        return int(LEGACY_BOX_PRICES_EUR.get(value, 0))


@dataclass
class PurchaseEvent:
    name: str
    box_type: str
    at: str
    number_chosen: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AppState:
    """Estado de la sesión del LIVE."""

    live_box_count: int = 0  # legacy (sesiones antiguas); la TV usa el stock de la caja anunciada
    available_numbers: list[int] = field(default_factory=list)
    current_customer_name: str | None = None
    current_box_type: str | None = None
    purchases: list[PurchaseEvent] = field(default_factory=list)
    chat_log: list[dict[str, str]] = field(default_factory=list)
    box_stock: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._ensure_box_stock_keys()

    def _ensure_box_stock_keys(self) -> None:
        for bt in BoxType:
            self.box_stock.setdefault(bt.value, 0)

    def rebuild_numbers(self) -> None:
        """Regenera 1…N según el stock de la caja en pantalla (o el mayor stock si no hay anuncio)."""
        if self.current_box_type:
            try:
                n = self.stock_for(BoxType(self.current_box_type).value)
            except ValueError:
                n = 0
        else:
            n = max((self.stock_for(b.value) for b in BoxType), default=0)
        if n < 1:
            self.available_numbers = []
            return
        self.available_numbers = list(range(1, min(n, 500) + 1))

    def stock_for(self, box_value: str) -> int:
        return int(self.box_stock.get(box_value, 0))

    def announce_purchase(self, name: str, box_type: BoxType, *, from_webhook: bool = False) -> tuple[bool, str]:
        if self.stock_for(box_type.value) < 1:
            return False, f"Sin unidades de {box_type.display_name}. Ajusta el stock o elige otra caja."
        n = self.stock_for(box_type.value)
        self.available_numbers = list(range(1, min(n, 500) + 1))
        self.current_customer_name = name.strip()
        self.current_box_type = box_type.value
        ev = PurchaseEvent(
            name=self.current_customer_name,
            box_type=box_type.value,
            at=_now_iso(),
        )
        self.purchases.append(ev)
        tag = "[COMPRA · web]" if from_webhook else "[COMPRA]"
        self.chat_log.append(
            {
                "at": ev.at,
                "text": f"{tag} {name} — {box_type.display_name}",
            }
        )
        return True, ""

    def clear_announcement(self) -> None:
        self.current_customer_name = None
        self.current_box_type = None
        self.available_numbers = []

    def try_claim_number_from_chat(self, raw_message: str, chatter_name: str = "TikTok") -> tuple[bool, str]:
        """
        Extrae el primer entero del mensaje. Si está en available_numbers, lo quita.
        Descuenta una unidad del stock de la caja de esa compra al cerrar el número.
        """
        text = raw_message.strip()
        m = re.search(r"\b(\d{1,3})\b", text)
        if not m:
            self.chat_log.append({"at": _now_iso(), "text": f"{chatter_name}: {text} (sin número válido)"})
            return False, "No se detectó un número en el mensaje."

        num = int(m.group(1))
        if num not in self.available_numbers:
            self.chat_log.append({"at": _now_iso(), "text": f"{chatter_name}: {text} (nº {num} no disponible)"})
            return False, f"El número {num} no está disponible."

        self.available_numbers = [n for n in self.available_numbers if n != num]
        self.chat_log.append({"at": _now_iso(), "text": f"{chatter_name}: eligió {num} ✓"})

        for ev in reversed(self.purchases):
            if ev.number_chosen is None:
                ev.number_chosen = num
                bt = ev.box_type
                cur = int(self.box_stock.get(bt, 0))
                self.box_stock[bt] = max(0, cur - 1)
                break

        return True, f"Número {num} asignado."

    def sold_count_by_box(self) -> dict[str, int]:
        out = {bt.value: 0 for bt in BoxType}
        for p in self.purchases:
            if p.number_chosen is None:
                continue
            if p.box_type in out:
                out[p.box_type] += 1
        return out

    def revenue_by_box_eur(self) -> dict[str, float]:
        out = {bt.value: 0.0 for bt in BoxType}
        legacy = 0.0
        for p in self.purchases:
            if p.number_chosen is None:
                continue
            pr = float(price_for_box_type(p.box_type))
            if p.box_type in out:
                out[p.box_type] += pr
            else:
                legacy += pr
        if legacy > 0:
            out["_legacy"] = legacy
        return out

    def total_revenue_eur(self) -> float:
        return sum(self.revenue_by_box_eur().values())

    def legacy_completed_sales_count(self) -> int:
        keys = {bt.value for bt in BoxType}
        return sum(1 for p in self.purchases if p.number_chosen is not None and p.box_type not in keys)

    def stats_by_box(self) -> dict[str, int]:
        """Compras cerradas (con número) por tipo de caja."""
        return self.sold_count_by_box()

    def snapshot(self) -> dict[str, Any]:
        bt = self.current_box_type
        label = None
        desc = None
        if bt:
            try:
                e = BoxType(bt)
                label = e.display_name
                desc = e.description
            except ValueError:
                label = box_display_name(bt)
                desc = ""

        rev = self.revenue_by_box_eur()
        return {
            "available_numbers": list(self.available_numbers),
            "current_customer_name": self.current_customer_name,
            "current_box_type": bt,
            "current_box_label": label,
            "current_box_description": desc,
            "purchases": [p.to_dict() for p in self.purchases],
            "stats_by_box": self.stats_by_box(),
            "sold_by_box": self.sold_count_by_box(),
            "revenue_by_box_eur": rev,
            "total_revenue_eur": self.total_revenue_eur(),
            "legacy_completed_sales": self.legacy_completed_sales_count(),
            "box_stock": {bt.value: int(self.box_stock.get(bt.value, 0)) for bt in BoxType},
            "chat_log_tail": self.chat_log[-30:],
        }

    def to_persist(self) -> dict[str, Any]:
        self._ensure_box_stock_keys()
        return {
            "available_numbers": self.available_numbers,
            "purchases": [p.to_dict() for p in self.purchases],
            "chat_log": self.chat_log[-200:],
            "box_stock": dict(self.box_stock),
        }

    @classmethod
    def from_persist(cls, data: dict[str, Any]) -> AppState:
        purchases = [
            PurchaseEvent(
                name=p["name"],
                box_type=p["box_type"],
                at=p["at"],
                number_chosen=p.get("number_chosen"),
            )
            for p in data.get("purchases", [])
        ]
        raw_stock = data.get("box_stock", {})
        st = cls(
            live_box_count=int(data.get("live_box_count", 0)),
            available_numbers=list(data.get("available_numbers", [])),
            current_customer_name=None,
            current_box_type=None,
            purchases=purchases,
            chat_log=list(data.get("chat_log", [])),
            box_stock={str(k): int(v) for k, v in raw_stock.items()} if raw_stock else {},
        )
        st._ensure_box_stock_keys()
        return st


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


_state: AppState | None = None


def get_state() -> AppState:
    global _state
    if _state is None:
        PERSIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        if PERSIST_PATH.exists():
            try:
                _state = AppState.from_persist(json.loads(PERSIST_PATH.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, KeyError, TypeError):
                _state = AppState()
        else:
            _state = AppState()
        persist_state()
    return _state


def persist_state() -> None:
    st = get_state()
    PERSIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    PERSIST_PATH.write_text(json.dumps(st.to_persist(), ensure_ascii=False, indent=2), encoding="utf-8")
