import unittest
from unittest.mock import patch

from telegram_controller import handle_update, keyboard


class TelegramControllerTests(unittest.TestCase):
    def test_keyboard_has_three_real_callback_actions(self):
        rows = keyboard()["inline_keyboard"]
        self.assertEqual([row[0]["callback_data"] for row in rows],
                         ["show_top10", "full_scan", "entry_report"])

    @patch("telegram_controller.telegram")
    @patch("telegram_controller.trigger_full_scan")
    def test_full_scan_callback_dispatches_scan(self, dispatch, tg):
        update = {"callback_query": {"id": "q1", "data": "full_scan",
                  "message": {"chat": {"id": 123}}}}
        with patch.dict("os.environ", {"TELEGRAM_CHAT_ID": "123"}):
            # Module-level CHAT_ID is loaded at import; patch it explicitly.
            with patch("telegram_controller.CHAT_ID", "123"):
                self.assertTrue(handle_update(update))
        dispatch.assert_called_once_with()
        self.assertTrue(any(call.args[0] == "sendMessage" for call in tg.call_args_list))

    @patch("telegram_controller.telegram")
    def test_start_command_sends_menu(self, tg):
        update = {"message": {"text": "/start", "chat": {"id": 123}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        tg.assert_called_once()
        self.assertEqual(tg.call_args.args[0], "sendMessage")
        self.assertEqual(tg.call_args.args[1]["reply_markup"], keyboard())

    @patch("telegram_controller.telegram")
    def test_entry_report_does_not_invent_trade_setup(self, tg):
        update = {"callback_query": {"id": "q2", "data": "entry_report",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        sent = [call.args[1].get("text", "") for call in tg.call_args_list
                if call.args[0] == "sendMessage"]
        self.assertTrue(any("هنوز پیاده‌سازی" in text for text in sent))


if __name__ == "__main__":
    unittest.main()
