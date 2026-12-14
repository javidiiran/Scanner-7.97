import tempfile
import unittest
from unittest.mock import Mock, patch

import requests
from main import build_telegram_report, send_telegram_photo, telegram_keyboard


class TelegramReportTests(unittest.TestCase):
    def test_report_contains_selected_candidate_and_selection_evidence(self):
        ranked = {
            "universe_count": 120, "eligible_count": 14,
            "selected_top_10": [{
                "rank": 1, "symbol": "PF_TESTUSD", "direction": "bullish",
                "phase": "leader_wave2_early", "score": 91.2,
                "daily_leader": True,
                "daily": {"adx14": 31.0, "efficiency_ratio_7d": 0.62,
                          "efficiency_ratio_14d": 0.55,
                          "directional_consistency_7d": 0.86,
                          "return_7d_pct": 12.4, "atr_pct": 2.1},
                "hourly": {"direction": "bullish", "four_hour_direction": "bullish"},
                "evidence": [
                    "multi_day_adx_er_persistence_confirmed",
                    "daily_leader_recovered_from_exhaustion_and_new_wave_is_early",
                    "1h_trend_is_developing_in_daily_direction",
                ],
            }],
        }
        report = build_telegram_report(ranked)
        self.assertIn("🟢 PF_TESTUSD", report)
        self.assertIn("شروع موج دوم", report)
        self.assertIn("ER7", report)
        self.assertIn("دلایل:", report)
        self.assertIn("۱ساعته", report)

    def test_automatic_report_keyboard_includes_manual_archive_action(self):
        actions = [row[0]["callback_data"] for row in telegram_keyboard()["inline_keyboard"]]
        self.assertIn("manual_report", actions)

    @patch("main.time.sleep")
    @patch("main.requests.post")
    def test_send_photo_retries_transient_network_reset(self, post, sleep):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"ok": True}
        response.raise_for_status.return_value = None
        post.side_effect = [requests.ConnectionError("temporary reset"), response]
        with tempfile.NamedTemporaryFile() as image:
            image.write(b"fake-png")
            image.flush()
            send_telegram_photo(image.name, "caption", "token", "123")
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_empty_selection_is_reported_without_filling_with_bad_assets(self):
        report = build_telegram_report({"universe_count": 80, "eligible_count": 0,
                                        "selected_top_10": []})
        self.assertIn("ارزی واجد شرایط انتخاب نشد", report)


if __name__ == "__main__":
    unittest.main()
