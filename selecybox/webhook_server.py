"""Servidor HTTP local para recibir compras desde la web (Shopify u otro).

Escucha en el puerto configurado en `data/webhook.json`. La UI de CustomTkinter
solo se actualiza en el hilo principal vía callback programado con `.after()`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import urlparse

from selecybox.state import BoxType, get_state, persist_state
from selecybox.webhook_config import ensure_webhook_config_file, load_webhook_config

logger = logging.getLogger(__name__)

_announce_lock = threading.Lock()
# Evita doble anuncio si Shopify reintenta el mismo webhook (mismo order id).
_shopify_seen_ids: set[int] = set()
_shopify_id_order: deque[int] = deque(maxlen=400)

def _shopify_remember_order_id(oid: int) -> None:
    if oid in _shopify_seen_ids:
        return
    if len(_shopify_id_order) >= 400:
        old = _shopify_id_order.popleft()
        _shopify_seen_ids.discard(old)
    _shopify_id_order.append(oid)
    _shopify_seen_ids.add(oid)


def _shopify_already_seen(oid: int) -> bool:
    return oid in _shopify_seen_ids

NotifyFn = Callable[[bool, str], None]


def _verify_shopify_hmac(body: bytes, hmac_header: str | None, secret: str) -> bool:
    if not secret or not hmac_header:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(expected, hmac_header.strip())


def _customer_name_from_shopify_order(order: dict[str, Any]) -> str:
    c = order.get("customer") or {}
    if isinstance(c, dict):
        fn = str(c.get("first_name") or "").strip()
        ln = str(c.get("last_name") or "").strip()
        if fn or ln:
            return f"{fn} {ln}".strip()
    for key in ("shipping_address", "billing_address"):
        addr = order.get(key) or {}
        if isinstance(addr, dict):
            if addr.get("name"):
                return str(addr["name"]).strip()
            fn = str(addr.get("first_name") or "").strip()
            ln = str(addr.get("last_name") or "").strip()
            if fn or ln:
                return f"{fn} {ln}".strip()
    ce = order.get("contact_email") or order.get("email")
    if ce:
        return str(ce).split("@", 1)[0].strip() or "Cliente"
    if isinstance(c, dict) and c.get("email"):
        return str(c["email"]).split("@", 1)[0].strip() or "Cliente"
    return "Cliente"


def _box_from_shopify_line_items(order: dict[str, Any], product_map: dict[str, str]) -> BoxType | None:
    items = order.get("line_items") or []
    if not isinstance(items, list):
        return None
    for li in items:
        if not isinstance(li, dict):
            continue
        candidates = [
            str(li.get("product_id") or ""),
            str(li.get("variant_id") or ""),
            str(li.get("sku") or "").strip(),
        ]
        for key in candidates:
            if key and key in product_map:
                try:
                    return BoxType(product_map[key])
                except ValueError:
                    logger.warning("product_map valor no válido para clave %s: %s", key, product_map[key])
    return None


def _check_shared_secret(handler: BaseHTTPRequestHandler, body: dict[str, Any], shared: str) -> bool:
    if not shared:
        return False
    auth = handler.headers.get("Authorization") or ""
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if hmac.compare_digest(token, shared):
            return True
    sec = body.get("secret")
    if isinstance(sec, str) and hmac.compare_digest(sec.strip(), shared):
        return True
    return False


def _do_announce(name: str, box: BoxType) -> tuple[bool, str]:
    with _announce_lock:
        st = get_state()
        ok, err = st.announce_purchase(name, box, from_webhook=True)
        if ok:
            persist_state()
        return ok, err


def make_handler(
    config: dict[str, Any],
    notify: NotifyFn,
) -> type[BaseHTTPRequestHandler]:
    shared = str(config.get("shared_secret") or "")
    shopify_secret = str(config.get("shopify_webhook_secret") or "")
    product_map: dict[str, str] = config.get("product_map") or {}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            logger.debug("%s - %s", self.address_string(), fmt % args)

        def _send(self, code: int, body: dict[str, Any], cors: bool = False) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if cors:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS, GET")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Shopify-Hmac-Sha256")
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self) -> None:
            self._send(204, {}, cors=True)

        def do_GET(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path in ("/health", ""):
                self._send(200, {"ok": True, "service": "selecybox-webhook"}, cors=True)
                return
            self._send(404, {"ok": False, "error": "not found"}, cors=True)

        def do_POST(self) -> None:
            path = urlparse(self.path).path.rstrip("/")
            length = int(self.headers.get("Content-Length") or 0)
            body_bytes = self.rfile.read(length) if length > 0 else b"{}"

            if path == "/webhook/shopify":
                self._handle_shopify(body_bytes)
                return
            if path in ("/webhook", "/webhook/purchase"):
                self._handle_generic(body_bytes)
                return
            self._send(404, {"ok": False, "error": "unknown path"}, cors=True)

        def _handle_shopify(self, body_bytes: bytes) -> None:
            if not shopify_secret:
                self._send(503, {"ok": False, "error": "shopify_webhook_secret no configurado en webhook.json"}, cors=True)
                return
            sig = self.headers.get("X-Shopify-Hmac-Sha256")
            if not _verify_shopify_hmac(body_bytes, sig, shopify_secret):
                self._send(401, {"ok": False, "error": "hmac inválido"}, cors=True)
                return
            try:
                order = json.loads(body_bytes.decode("utf-8"))
            except json.JSONDecodeError:
                self._send(400, {"ok": False, "error": "json inválido"}, cors=True)
                return
            if not isinstance(order, dict):
                self._send(400, {"ok": False, "error": "payload inválido"}, cors=True)
                return

            oid = order.get("id")
            if isinstance(oid, int) and _shopify_already_seen(oid):
                logger.info("Shopify webhook duplicado (pedido %s), ignorado.", oid)
                self._send(200, {"ok": True, "duplicate": True, "order_id": oid}, cors=True)
                return

            box = _box_from_shopify_line_items(order, product_map)
            if box is None:
                msg = "ningún line_item coincide con product_map"
                logger.info("Shopify webhook ignorado: %s", msg)
                self._send(200, {"ok": True, "ignored": True, "reason": msg}, cors=True)
                return

            name = _customer_name_from_shopify_order(order)
            ok, err = _do_announce(name, box)
            if ok:
                if isinstance(oid, int):
                    _shopify_remember_order_id(oid)
                notify(True, f"Shopify: {name} — {box.display_name}")
                self._send(
                    200,
                    {"ok": True, "announced": True, "customer": name, "box": box.value, "order_id": oid},
                    cors=True,
                )
            else:
                notify(False, err)
                self._send(409, {"ok": False, "error": err}, cors=True)

        def _handle_generic(self, body_bytes: bytes) -> None:
            try:
                body = json.loads(body_bytes.decode("utf-8"))
            except json.JSONDecodeError:
                self._send(400, {"ok": False, "error": "json inválido"}, cors=True)
                return
            if not isinstance(body, dict):
                self._send(400, {"ok": False, "error": "objeto json requerido"}, cors=True)
                return
            if not _check_shared_secret(self, body, shared):
                self._send(401, {"ok": False, "error": "no autorizado"}, cors=True)
                return

            name = str(body.get("customer_name") or body.get("name") or "").strip()
            if not name:
                self._send(400, {"ok": False, "error": "falta customer_name"}, cors=True)
                return

            box: BoxType | None = None
            bt = body.get("box_type")
            if isinstance(bt, str) and bt.strip():
                try:
                    box = BoxType(bt.strip())
                except ValueError:
                    self._send(400, {"ok": False, "error": f"box_type no válido: {bt}"}, cors=True)
                    return
            pid = body.get("product_id") or body.get("variant_id") or body.get("sku")
            if box is None and pid is not None:
                key = str(pid).strip()
                if key in product_map:
                    try:
                        box = BoxType(product_map[key])
                    except ValueError:
                        self._send(400, {"ok": False, "error": "product_map apunta a box_type inválido"}, cors=True)
                        return
            if box is None:
                self._send(400, {"ok": False, "error": "indica box_type o product_id en product_map"}, cors=True)
                return

            ok, err = _do_announce(name, box)
            if ok:
                notify(True, f"Web: {name} — {box.display_name}")
                self._send(200, {"ok": True, "announced": True}, cors=True)
            else:
                notify(False, err)
                self._send(409, {"ok": False, "error": err}, cors=True)

    return Handler


class WebhookServer:
    def __init__(self) -> None:
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self, notify: NotifyFn) -> tuple[bool, str, int]:
        """Arranca el servidor. `notify(ok, message)` se llama desde hilos HTTP."""
        self.stop()
        ensure_webhook_config_file()
        cfg = load_webhook_config()
        if not cfg.get("enabled", True):
            return False, "Webhook desactivado en webhook.json (enabled: false).", 0
        port = int(cfg.get("port") or 8765)
        handler = make_handler(cfg, notify)
        try:
            self._httpd = ThreadingHTTPServer(("0.0.0.0", port), handler)
        except OSError as e:
            return False, f"No se pudo abrir el puerto {port}: {e}", port

        self._thread = threading.Thread(target=self._httpd.serve_forever, name="SelecyBox-Webhook", daemon=True)
        self._thread.start()
        logger.info("Webhook escuchando en 0.0.0.0:%s", port)
        return True, "", port

    def stop(self) -> None:
        if self._httpd is None:
            return
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
