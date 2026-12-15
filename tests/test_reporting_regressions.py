import unittest

from main import build_market_state_change_report, build_telegram_report


class ReportingRegressionTests(unittest.TestCase):
    def test_high_score_warning_is_embedded_once_in_engine2_report(self):
        ranked = {
            "generated_at": "2026-12-15T11:00:00Z",
            "universe_count": 100,
            "eligible_count": 2,
            "selected_top_10": [{
                "rank": 1, "symbol": "PF_TESTUSD", "direction": "bullish",
                "phase": "early_trend", "score": 84.5,
                "daily": {}, "hourly": {}, "evidence": [],
            }],
        }
        report = build_telegram_report(ranked, {}, {"market": {}, "btc": {}, "assets": {}})
        self.assertEqual(report.count("هشدار امتیاز بسیار بالا"), 1)
        self.assertIn("PF_TESTUSD (84.5)", report)
        self.assertNotIn("گزارش تکراری جداگانه ارسال نمی‌شود", report)

    def test_market_transition_includes_numeric_breadth_and_btc_strength(self):
        context = {
            "generated_at": "2026-12-15T11:00:00Z",
            "market": {
                "market_state": "strong_bullish",
                "perpetual_universe_count": 100,
                "bullish_count": 65, "bullish_pct": 65.0,
                "bearish_count": 20, "bearish_pct": 20.0,
                "neutral_count": 15,
            },
            "btc": {"daily_trend": {
                "status": "ok", "direction": "bullish", "trend_stage": "persistent",
            }, "timeframes": {
                "1h": {"direction": "bullish", "trend_score": 72},
                "4h": {"direction": "bullish", "trend_score": 68},
            }},
            "assets": {},
        }
        report = build_market_state_change_report("range", context, {})
        self.assertIn("شاخص خالص پهنای بازار", report)
        self.assertIn("+45.0", report)
        self.assertIn("65.0%", report)
        self.assertIn("روند روزانه BTC: صعودی | مرحله: میانه روند", report)


if __name__ == "__main__":
    unittest.main()
