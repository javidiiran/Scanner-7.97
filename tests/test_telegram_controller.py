import unittest
from unittest.mock import patch

from telegram_controller import handle_update, keyboard, main as poller_main
from main import build_engine1_report


class TelegramControllerTests(unittest.TestCase):
    def test_keyboard_has_three_real_callback_actions(self):
        rows = keyboard()["inline_keyboard"]
        self.assertEqual([row[0]["callback_data"] for row in rows],
                         ["show_top10", "full_scan", "entry_report"])

    @patch("telegram_controller.telegram")
    @patch("telegram_controller.trigger_full_scan")
    def test_full_scan_callback_dispatches_scan_and_confirms_start(self, dispatch, tg):
        update = {"callback_query": {"id": "q1", "data": "full_scan",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        dispatch.assert_called_once_with()
        sent = [call.args[1].get("text", "") for call in tg.call_args_list
                if call.args[0] == "sendMessage"]
        self.assertTrue(any("اسکن کامل شروع شد" in value for value in sent))

    @patch("telegram_controller.telegram")
    def test_start_command_sends_menu(self, tg):
        update = {"message": {"text": "/start", "chat": {"id": 123}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        tg.assert_called_once()
        self.assertEqual(tg.call_args.args[0], "sendMessage")
        self.assertEqual(tg.call_args.args[1]["reply_markup"], keyboard())

    @patch("telegram_controller.telegram")
    @patch("telegram_controller.send_report")
    @patch("telegram_controller.latest_top10_report", return_value="گزارش ده ارز")
    def test_top10_button_sends_engine2_report(self, latest, send, tg):
        update = {"callback_query": {"id": "q-top", "data": "show_top10",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        latest.assert_called_once_with()
        send.assert_called_once_with("گزارش ده ارز")


    @patch("telegram_controller.time.sleep")
    @patch("telegram_controller.telegram", side_effect=[
        __import__("requests").ConnectionError("temporary connection reset"),
        [],
    ])
    def test_poller_retries_transient_telegram_network_error(self, tg, sleep):
        with patch("telegram_controller.BOT_TOKEN", "token"), \
             patch("telegram_controller.CHAT_ID", "123"), \
             patch("telegram_controller.GITHUB_TOKEN", "gh"), \
             patch("telegram_controller.time.monotonic", side_effect=[0, 0, 1, 231]):
            poller_main()
        self.assertEqual(tg.call_count, 2)
        sleep.assert_called_once()

    def test_engine1_report_is_readable_multiline_summary(self):
        report = build_engine1_report({
            "generated_at": "2026-12-14T00:00:00Z",
            "market": {"perpetual_universe_count": 100, "regime": "mixed_or_range"},
            "btc": {"timeframes": {"1h": {"direction": "bullish", "trend_score": 50}},
                    "daily_trend": {"direction": "bullish", "trend_stage": "developing"}},
            "leaders": [{"symbol": "BTC", "relative_strength_vs_btc": {"momentum_24h_difference_pct": 0.0}}],
        })
        self.assertIn("موتور اول: گزارش", report)
        self.assertIn("\n", report)
        self.assertIn("BTC", report)

    @patch("telegram_controller.telegram")
    @patch("telegram_controller.latest_entry_report", return_value="گزارش آزمایشی موتور سوم")
    def test_entry_report_button_sends_saved_engine3_report(self, latest, tg):
        update = {"callback_query": {"id": "q2", "data": "entry_report",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        latest.assert_called_once_with()
        sent = [call.args[1].get("text", "") for call in tg.call_args_list
                if call.args[0] == "sendMessage"]
        self.assertTrue(any("گزارش آزمایشی موتور سوم" in value for value in sent))

    @patch("telegram_controller.telegram", side_effect=[
        [{"update_id": 10, "message": {"text": "/menu", "chat": {"id": 123}}}],
        [{"update_id": 11, "message": {"text": "/menu", "chat": {"id": 123}}}],
        [],
    ])
    @patch("telegram_controller.handle_update", return_value=True)
    def test_poller_drains_new_batches_without_discarding_updates(self, handle, tg):
        with patch("telegram_controller.BOT_TOKEN", "token"), \
             patch("telegram_controller.CHAT_ID", "123"), \
             patch("telegram_controller.GITHUB_TOKEN", "gh"), \
             patch("telegram_controller.time.monotonic", side_effect=[0, 0, 1, 2, 231]):
            poller_main()
        self.assertEqual(handle.call_count, 2)
        self.assertEqual([call.args[1]["offset"] for call in tg.call_args_list], [0, 11, 12])
        self.assertEqual([call.args[1]["timeout"] for call in tg.call_args_list], [25, 25, 25])


if __name__ == "__main__":
    unittest.main()
