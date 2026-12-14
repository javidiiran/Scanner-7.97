import unittest
from unittest.mock import patch

from telegram_controller import handle_update, keyboard, main as poller_main
from main import build_engine1_report
from telegram_controller import build_manual_recommendation_report


class TelegramControllerTests(unittest.TestCase):
    def test_keyboard_has_four_real_callback_actions(self):
        rows = keyboard()["inline_keyboard"]
        self.assertEqual([row[0]["callback_data"] for row in rows],
                         ["show_top10", "full_scan", "entry_report", "manual_report"])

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
    @patch("telegram_controller.send_report_bundle")
    def test_top10_button_sends_engine2_report_and_charts(self, bundle, tg):
        update = {"callback_query": {"id": "q-top", "data": "show_top10",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        bundle.assert_called_once_with(
            "engine2_telegram_report.txt",
            "هنوز گزارش موفقی از موتور دوم ذخیره نشده است. ابتدا «اسکن کامل بازار» را اجرا کنید.",
            "موتور دوم",
        )



    @patch("telegram_controller.telegram")
    @patch("telegram_controller.send_manual_recommendation_report")
    def test_manual_report_callback_sends_archived_recommendation_report(self, manual, tg):
        update = {"callback_query": {"id": "q-manual", "data": "manual_report",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        manual.assert_called_once_with()

    def test_manual_report_marks_directional_move_and_shows_both_prices(self):
        archive = {"events": [
            {"symbol": "PF_BUY", "direction": "bullish",
             "proposed_at": "2026-12-14T10:00:00+00:00", "proposal_price": 100},
            {"symbol": "PF_SELL", "direction": "bearish",
             "proposed_at": "2026-12-14T11:00:00+00:00", "proposal_price": 100},
        ]}
        report = build_manual_recommendation_report(
            archive, {"PF_BUY": 105, "PF_SELL": 105}
        )
        self.assertIn("🟢 PF_BUY | 🟩", report)
        self.assertIn("🔴 PF_SELL | 🟥", report)
        self.assertIn("قیمت پیشنهاد: 100", report)
        self.assertIn("قیمت فعلی: 105", report)
        self.assertIn("+5.00%", report)
        self.assertIn("جهت: صعودی", report)
        self.assertIn("تمام پیشنهادهای ثبت‌شده", report)

    @patch("telegram_controller.time.sleep")
    @patch("telegram_controller.telegram", side_effect=[
        True,
        __import__("requests").ConnectionError("temporary connection reset"),
        [],
        [],
    ])
    def test_poller_retries_transient_telegram_network_error(self, tg, sleep):
        with patch("telegram_controller.BOT_TOKEN", "token"), \
             patch("telegram_controller.CHAT_ID", "123"), \
             patch("telegram_controller.GITHUB_TOKEN", "gh"), \
             patch("telegram_controller.time.monotonic", side_effect=[0, 0, 1, 341]):
            poller_main()
        self.assertEqual(tg.call_count, 4)
        self.assertEqual(tg.call_args_list[0].args[0], "deleteWebhook")
        self.assertEqual(tg.call_args_list[-1].args[1]["timeout"], 0)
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
    @patch("telegram_controller.send_report_bundle")
    def test_entry_report_button_sends_saved_engine3_report_and_charts(self, bundle, tg):
        update = {"callback_query": {"id": "q2", "data": "entry_report",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        bundle.assert_called_once_with(
            "engine3_entry_report.txt",
            "هنوز گزارش موتور سوم در خروجی ذخیره نشده است. ابتدا «اسکن کامل بازار» را اجرا کنید.",
            "موتور سوم",
        )

    @patch("telegram_controller.telegram", side_effect=[
        True,
        [{"update_id": 10, "message": {"text": "/menu", "chat": {"id": 123}}}],
        [{"update_id": 11, "message": {"text": "/menu", "chat": {"id": 123}}}],
        [],
        [],
    ])
    @patch("telegram_controller.handle_update", return_value=True)
    def test_poller_drains_new_batches_without_discarding_updates(self, handle, tg):
        with patch("telegram_controller.BOT_TOKEN", "token"), \
             patch("telegram_controller.CHAT_ID", "123"), \
             patch("telegram_controller.GITHUB_TOKEN", "gh"), \
             patch("telegram_controller.time.monotonic", side_effect=[0, 0, 1, 2, 341]):
            poller_main()
        self.assertEqual(handle.call_count, 2)
        update_calls = [call for call in tg.call_args_list if call.args[0] == "getUpdates"]
        self.assertEqual([call.args[1]["offset"] for call in update_calls], [0, 11, 12, 12])
        self.assertEqual([call.args[1]["timeout"] for call in update_calls], [25, 25, 25, 0])
        self.assertEqual(tg.call_args_list[0].args[0], "deleteWebhook")


if __name__ == "__main__":
    unittest.main()
