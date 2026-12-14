import unittest
from unittest.mock import patch

from telegram_webhook import WebhookHandler


class TelegramWebhookTests(unittest.TestCase):
    def _bare_handler(self, path="/health", headers=None):
        handler = WebhookHandler.__new__(WebhookHandler)
        handler.path = path
        handler.headers = headers or {}
        return handler

    @patch.object(WebhookHandler, "_reply")
    def test_health_endpoint_returns_ok(self, reply):
        handler = self._bare_handler()
        handler.do_GET()
        reply.assert_called_once_with(200, {
            "status": "ok", "service": "nexus-telegram-webhook"
        })

    @patch.object(WebhookHandler, "_reply")
    def test_unknown_get_path_returns_404(self, reply):
        handler = self._bare_handler("/wrong")
        handler.do_GET()
        reply.assert_called_once_with(404, {"error": "not_found"})

    @patch.object(WebhookHandler, "_reply")
    def test_webhook_rejects_invalid_secret(self, reply):
        handler = self._bare_handler(
            "/telegram/webhook",
            {"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        )
        with patch("telegram_webhook.WEBHOOK_SECRET", "expected"):
            handler.do_POST()
        reply.assert_called_once_with(403, {"error": "forbidden"})


if __name__ == "__main__":
    unittest.main()
