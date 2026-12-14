from __future__ import annotations

import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import requests

from telegram_controller import handle_update

LOG = logging.getLogger("nexus.telegram_webhook")
WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
PORT = int(os.environ.get("PORT", "10000"))
MAX_BODY_BYTES = 1_000_000

_seen_lock = threading.Lock()
_seen_updates: set[int] = set()


def register_webhook() -> None:
    if not BOT_TOKEN or not WEBHOOK_SECRET:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_WEBHOOK_SECRET are required")
    base_url = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    if not base_url:
        raise RuntimeError("RENDER_EXTERNAL_URL is missing; deploy this service on Render")
    response = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/setWebhook",
        json={
            "url": f"{base_url}/telegram/webhook",
            "secret_token": WEBHOOK_SECRET,
            "allowed_updates": ["callback_query", "message"],
            "drop_pending_updates": False,
        },
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram setWebhook failed: {payload}")
    LOG.info("Telegram webhook registered at %s/telegram/webhook", base_url)


def _process_update(update: dict[str, Any]) -> None:
    update_id = update.get("update_id")
    if isinstance(update_id, int):
        with _seen_lock:
            if update_id in _seen_updates:
                LOG.info("Ignoring duplicate Telegram update %s", update_id)
                return
            _seen_updates.add(update_id)
            if len(_seen_updates) > 5000:
                _seen_updates.clear()
                _seen_updates.add(update_id)
    try:
        handle_update(update)
        LOG.info("Telegram update %s handled", update_id)
    except Exception:
        LOG.exception("Telegram update %s failed", update_id)


class WebhookHandler(BaseHTTPRequestHandler):
    server_version = "NEXUS-Telegram-Webhook/1.0"

    def _reply(self, status: int, body: dict[str, Any]) -> None:
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._reply(200, {"status": "ok", "service": "nexus-telegram-webhook"})
        else:
            self._reply(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if self.path != "/telegram/webhook":
            self._reply(404, {"error": "not_found"})
            return
        supplied_secret = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not WEBHOOK_SECRET or not __import__("hmac").compare_digest(supplied_secret, WEBHOOK_SECRET):
            self._reply(403, {"error": "forbidden"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._reply(400, {"error": "invalid_content_length"})
            return
        if length <= 0 or length > MAX_BODY_BYTES:
            self._reply(413, {"error": "invalid_body_size"})
            return
        try:
            update = json.loads(self.rfile.read(length))
            if not isinstance(update, dict):
                raise ValueError("update must be a JSON object")
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            self._reply(400, {"error": "invalid_json"})
            return
        threading.Thread(target=_process_update, args=(update,), daemon=True).start()
        self._reply(200, {"ok": True})

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.info("%s - %s", self.address_string(), fmt % args)


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    register_webhook()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), WebhookHandler)
    LOG.info("NEXUS Telegram webhook listening on port %s", PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
