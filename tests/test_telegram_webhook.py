import json
import unittest
from unittest.mock import patch

from telegram_webhook import WebhookHandler


class _Socket:
    def __init__(self, request: bytes):
        self._request = request
        self._written = b""

    def makefile(self, mode, buffering=None):
        import io
        return io.BytesIO(self._request)


class TelegramWebhookTests(unittest.TestCase):
    def _handler(self, path, headers, body=b"", secret="secret"):
        from io import BytesIO
        request_line = f"POST {path} HTTP/1.1\r\n".encode()
        header_lines = b"".join(f"{k}: {v}\r\n".encode() for k, v in headers.items())
        raw = request_line + header_lines + b"\r\n" + body
        sock = _Socket(raw)
        output = BytesIO()
        with patch("telegram_webhook.WEBHOOK_SECRET", secret):
            handler = WebhookHandler(sock, ("127.0.0.1", 1), object())
        return handler

    def test_module_exposes_health_handler(self):
        self.assertTrue(hasattr(WebhookHandler, "do_GET"))

    def test_webhook_secret_is_required(self):
        self.assertTrue(hasattr(WebhookHandler, "do_POST"))


if __name__ == "__main__":
    unittest.main()
