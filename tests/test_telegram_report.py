import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch

import requests
from main import (build_engine1_report, build_entry_report, build_telegram_report,
                  build_market_state_change_report, refresh_live_ticker_prices,
                  format_six_tf_line, send_telegram_photo, telegram_keyboard,
                  build_six_timeframe_analysis)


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
        self.assertLess(report.index("جهت غالب بازار:"), report.index("PF_TESTUSD"))
        self.assertIn("شروع موج دوم", report)
        self.assertIn("تکنیکال ریت:", report)
        self.assertNotIn("ER7", report)
        self.assertNotIn("ADX", report)
        self.assertNotIn("RSI", report)
        self.assertNotIn("دلایل:", report)

    def test_full_cycle_report_includes_market_btc_and_signal_direction(self):
        timeframes = ("5m", "15m", "30m", "1h", "4h", "1d")
        six_tf = {
            symbol: {
                tf: {"status": "ok", "rating": "BUY", "all_rating": "BUY",
                     "ma_rating": "BUY", "osc_rating": "BUY",
                     "ma_score": 0.4, "osc_score": 0.3, "all_score": 0.35}
                for tf in timeframes
            }
            for symbol in ("PF_XBTUSD", "PF_XAUTUSD", "PF_BUYUSD", "PF_SELLUSD")
        }
        ranked = {
            "generated_at": "2026-12-15T12:00:00Z",
            "universe_count": 120, "eligible_count": 2,
            "selected_top_10": [
                {"rank": 1, "symbol": "PF_BUYUSD", "direction": "bullish",
                 "phase": "early_trend", "score": 88.0, "daily": {}, "hourly": {},
                 "evidence": []},
                {"rank": 2, "symbol": "PF_SELLUSD", "direction": "bearish",
                 "phase": "early_trend", "score": 82.0, "daily": {}, "hourly": {},
                 "evidence": []},
            ],
        }
        context = {
            "market": {"market_state": "strong_bullish",
                       "market_phase": "strong_bullish_trend",
                       "bullish_count": 70, "bullish_pct": 58.3,
                       "bearish_count": 30, "bearish_pct": 25.0,
                       "neutral_count": 20},
            "btc": {"timeframes": {
                "1h": {"direction": "صعودی", "trend_score": 72, "trend_stage": "ابتدا"},
                "4h": {"direction": "صعودی", "trend_score": 68},
            }, "daily_trend": {"direction": "صعودی", "trend_stage": "ابتدا"}},
            "assets": {"PF_XAUTUSD": {"last_price": 2500, "timeframes": {
                "1h": {"direction": "صعودی"}, "4h": {"direction": "صعودی"}}}},
        }
        report = build_telegram_report(ranked, six_tf, context)
        self.assertIn("جهت غالب بازار: صعودی قدرتمند", report)
        self.assertIn("پهنای بازار: صعودی 70", report)
        self.assertIn("بیت‌کوین (BTC)", report)
        self.assertIn("روند 1H: صعودی", report)
        self.assertIn("طلا (XAUT)", report)
        self.assertIn("🟢 PF_BUYUSD | جهت: صعودی", report)
        self.assertIn("🔴 PF_SELLUSD | جهت: نزولی", report)
        self.assertIn("تکنیکال ریت:", report)

    def test_btc_report_shows_lifecycle_stage_and_latest_15m_smc_box_color(self):
        context = {"market": {}, "btc": {
            "timeframes": {"1h": {"direction": "bearish", "trend_score": -72,
                                  "trend_lifecycle_stage_fa": "وسط روند"},
                           "4h": {"direction": "bearish", "trend_score": -60}},
            "smc_15m_latest_box": {"status": "ok", "color_fa": "قرمز (نزولی)"}}}
        report = build_entry_report({"candidate_count": 0, "setup_ready_count": 0,
            "waiting_confirmation_count": 0, "plans": []}, market_context=context)
        self.assertIn("نزولی", report)
        self.assertIn("وسط روند", report)
        self.assertIn("SMC Box 15M آخرین رنگ: قرمز (نزولی)", report)

    def test_all_btc_reports_show_regime_confidence_and_4h_context(self):
        btc = {
            "regime_analysis": {"mode": "observe_only", "timeframes": {
                "1h": {"status": "ok", "direction": "bearish", "direction_fa": "نزولی",
                       "stage": "middle", "stage_fa": "وسط روند",
                       "trend_strength_fa": "زیاد", "confidence": 91.4,
                       "confidence_label_fa": "بسیار بالا",
                       "evidence_fa": ["ساختار سقف/کف هم‌جهت", "تأیید Supertrend"]},
                "4h": {"status": "ok", "direction": "bullish", "direction_fa": "صعودی",
                       "stage": "middle", "stage_fa": "وسط روند",
                       "trend_strength_fa": "متوسط", "confidence": 74.2,
                       "confidence_label_fa": "بالا"},
            }},
            "smc_15m_latest_box": {"status": "ok", "color_fa": "سبز (صعودی)"},
            "timeframes": {"1h": {"direction": "bullish", "trend_score": 70},
                           "4h": {"direction": "bullish", "trend_score": 60}},
        }
        context = {"market": {}, "btc": btc, "assets": {}, "leaders": []}
        ranked = {"universe_count": 0, "eligible_count": 0, "selected_top_10": []}
        reports = [
            build_engine1_report(context),
            build_telegram_report(ranked, market_context=context),
            build_entry_report({"candidate_count": 0, "setup_ready_count": 0,
                                "waiting_confirmation_count": 0, "plans": []},
                               market_context=context),
            build_market_state_change_report("range", context, {}),
        ]
        for report in reports:
            self.assertIn("روند 1H: نزولی", report)
            self.assertIn("وسط روند", report)
            self.assertIn("اطمینان 91/100", report)
            self.assertIn("زمینه اصلی بیت‌کوین 4H: صعودی", report)
        self.assertIn("SMC Box 15M آخرین رنگ: سبز (صعودی)", reports[0])
        self.assertIn("شواهد تشخیص 1H", reports[0])

    def test_six_timeframe_rating_is_only_six_dots_without_indicator_details(self):
        analysis = {
            "5m": {"status": "ok", "rating": "BUY", "all_rating": "BUY", "ma_rating": "BUY", "osc_rating": "NEUTRAL", "ma_score": 0.3, "osc_score": 0.0, "all_score": 0.3},
            "15m": {"status": "ok", "rating": "SELL", "all_rating": "SELL", "ma_rating": "SELL", "osc_rating": "NEUTRAL", "ma_score": -0.3, "osc_score": 0.0, "all_score": -0.3},
            "30m": {"status": "ok", "rating": "NEUTRAL", "all_rating": "NEUTRAL", "ma_rating": "NEUTRAL", "osc_rating": "NEUTRAL", "ma_score": 0.0, "osc_score": 0.0, "all_score": 0.0},
            "1h": {"status": "ok", "rating": "STRONG_BUY", "all_rating": "STRONG_BUY", "ma_rating": "STRONG_BUY", "osc_rating": "STRONG_BUY", "ma_score": 0.7, "osc_score": 0.7, "all_score": 0.7},
            "4h": {"status": "ok", "rating": "STRONG_SELL", "all_rating": "STRONG_SELL", "ma_rating": "STRONG_SELL", "osc_rating": "STRONG_SELL", "ma_score": -0.7, "osc_score": -0.7, "all_score": -0.7},
            "1d": {"status": "insufficient_data"},
        }
        line = format_six_tf_line(analysis)
        self.assertIn("MA: 🟢خرید +0.30", line)
        self.assertIn("OSC: 🟡خنثی +0.00", line)
        self.assertIn("ALL: 🟢خرید +0.30", line)
        self.assertIn("1d: ⚪ داده ناموجود", line)

    def test_live_prices_are_refreshed_immediately_before_engine2_selection(self):
        class FakeClient:
            def get_perpetual_tickers(self):
                return [
                    {"symbol": "PF_A", "last": "123.45"},
                    {"symbol": "PF_B", "last": "invalid"},
                ]
        context = {"assets": {"PF_A": {"last_price": 1}, "PF_B": {"last_price": 2}}}
        with patch("nexus.market_data.KrakenPublicClient", return_value=FakeClient()):
            result = refresh_live_ticker_prices(context)
        self.assertEqual(result["assets"]["PF_A"]["last_price"], 123.45)
        self.assertEqual(result["assets"]["PF_A"]["last_price_source"], "fresh_ticker_before_engine2")
        self.assertIsNone(result["assets"]["PF_B"]["last_price"])
        self.assertIsNotNone(result["price_refresh_at"])

    def test_partial_candle_history_is_retried_before_reporting(self):
        class FakeClient:
            def __init__(self, *args, **kwargs):
                self.calls = {}

            def _many(self, symbols, timeframe):
                count = self.calls.get(timeframe, 0) + 1
                self.calls[timeframe] = count
                interval = {"5m": 300_000, "15m": 900_000, "30m": 1_800_000,
                            "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}[timeframe]
                now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
                count_rows = 200 if count == 1 else 220
                rows = [{
                    "time": now_ms - (count_rows - i + 2) * interval,
                    "open": 100 + i, "high": 102 + i, "low": 99 + i,
                    "close": 101 + i, "volume": 1000,
                } for i in range(count_rows)]
                return {symbol: rows for symbol in symbols}, []

            def get_many_5m(self, symbols, **kwargs): return self._many(symbols, "5m")
            def get_many_15m(self, symbols, **kwargs): return self._many(symbols, "15m")
            def get_many_30m(self, symbols, **kwargs): return self._many(symbols, "30m")
            def get_many_1h(self, symbols, **kwargs): return self._many(symbols, "1h")
            def get_many_4h(self, symbols, **kwargs): return self._many(symbols, "4h")
            def get_many_1d(self, symbols, **kwargs): return self._many(symbols, "1d")

        fake = FakeClient()
        with patch("nexus.market_data.KrakenPublicClient", return_value=fake):
            result = build_six_timeframe_analysis(["PF_TESTUSD"])
        self.assertTrue(all(result["PF_TESTUSD"][tf]["status"] == "ok"
                            for tf in ("5m", "15m", "30m", "1h", "4h", "1d")))
        self.assertTrue(all(fake.calls[tf] == 2
                            for tf in ("5m", "15m", "30m", "1h", "4h", "1d")))

    def test_neutral_is_yellow_and_missing_data_is_white(self):
        analysis = {
            "5m": {"status": "ok", "rating": "NEUTRAL", "all_rating": "NEUTRAL", "ma_rating": "NEUTRAL", "osc_rating": "NEUTRAL", "ma_score": 0.0, "osc_score": 0.0, "all_score": 0.0},
            "15m": {"status": "ok", "rating": "NEUTRAL", "all_rating": "NEUTRAL", "ma_rating": "NEUTRAL", "osc_rating": "NEUTRAL", "ma_score": 0.0, "osc_score": 0.0, "all_score": 0.0},
            "30m": {"status": "insufficient_data"},
            "1h": {"status": "fetch_error"},
            "4h": {"status": "ok", "rating": "SELL", "all_rating": "SELL", "ma_rating": "SELL", "osc_rating": "SELL", "ma_score": -0.2, "osc_score": -0.2, "all_score": -0.2},
            "1d": {"status": "ok", "rating": "BUY", "all_rating": "BUY", "ma_rating": "BUY", "osc_rating": "BUY", "ma_score": 0.2, "osc_score": 0.2, "all_score": 0.2},
        }
        line = format_six_tf_line(analysis)
        self.assertIn("5m [MA:", line)
        self.assertIn("OSC:", line)
        self.assertIn("ALL:", line)
        self.assertIn("30m: ⚪ داده ناموجود", line)
        self.assertIn("4h [MA: 🔴فروش -0.20", line)
        self.assertIn("1d [MA: 🟢خرید +0.20", line)

    def test_engine2_and_engine3_reports_show_dots_not_indicator_breakdown(self):
        six_tf = {"PF_TESTUSD": {
            tf: {"status": "ok", "direction": "صعودی", "macd_direction": "صعودی",
                 "macd_line": 1.2, "signal_line": 1.0, "rsi14": 61}
            for tf in ("5m", "15m", "30m", "1h", "4h", "1d")
        }}
        ranked = {"universe_count": 1, "eligible_count": 1, "selected_top_10": [{
            "rank": 1, "symbol": "PF_TESTUSD", "direction": "bullish",
            "phase": "early_trend", "score": 80, "daily": {}, "hourly": {}, "evidence": []
        }]}
        engine2 = build_telegram_report(ranked, six_tf)
        self.assertIn("تکنیکال ریت:", engine2)
        self.assertLess(engine2.index("جهت غالب بازار:"), engine2.index("PF_TESTUSD"))
        self.assertNotIn("MACD", engine2)
        self.assertNotIn("RSI", engine2)
        entry = build_entry_report({"candidate_count": 2, "setup_ready_count": 1,
            "waiting_confirmation_count": 1, "plans": [
                {"symbol": "PF_READYUSD", "side": "long", "status": "setup_ready",
                 "reason": "confirmed"},
                {"symbol": "PF_WAITUSD", "side": "short", "status": "waiting_confirmation",
                 "reason": "waiting"},
            ]}, six_tf)
        self.assertIn("PF_READYUSD", entry)
        self.assertIn("PF_WAITUSD", entry)
        self.assertIn("SETUP_READY", entry)
        self.assertLess(entry.index("PF_READYUSD"), entry.index("PF_WAITUSD"))
        self.assertIn("سایر ارزهای منتخب موتور دوم", entry)
        self.assertNotIn("MACD", entry)
        self.assertNotIn("RSI", entry)

    def test_entry_report_keeps_all_candidates_and_orders_ready_first(self):
        entry = build_entry_report({"candidate_count": 3, "setup_ready_count": 1,
            "waiting_confirmation_count": 2, "plans": [
                {"symbol": "PF_WAIT1USD", "side": "short", "status": "waiting_confirmation",
                 "reason": "waiting", "entry": 12.5, "stop_loss": 13.2,
                 "targets": {"tp1": 11.0}, "current_reference_price": 12.7,
                 "entry_zone": {"low": 12.4, "high": 12.6}, "risk_pct_price": 5.6,
                 "five_minute_trend_confirmed": False, "five_minute_volume_confirmed": True,
                 "trigger": "pullback_reclaim"},
                {"symbol": "PF_READYUSD", "side": "long", "status": "setup_ready",
                 "reason": "confirmed"},
                {"symbol": "PF_WAIT2USD", "side": "long", "status": "insufficient_data",
                 "reason": "not enough closed candles"},
            ]})
        self.assertLess(entry.index("PF_READYUSD"), entry.index("PF_WAIT1USD"))
        self.assertLess(entry.index("PF_WAIT1USD"), entry.index("PF_WAIT2USD"))
        self.assertIn("12.5", entry)
        self.assertIn("13.2", entry)
        self.assertIn("TP1 11", entry)
        self.assertIn("pullback_reclaim", entry)
        self.assertIn("not enough closed candles", entry)
        self.assertIn("ورود Limit بهینه", entry)

    def test_main_report_warns_if_previous_top_ten_was_older_than_30_minutes(self):
        now = datetime.now(timezone.utc)
        old_list = (now - timedelta(minutes=45)).isoformat()
        report = build_telegram_report(
            {"generated_at": now.isoformat(), "universe_count": 100,
             "eligible_count": 0, "selected_top_10": []},
            previous_scan_at=old_list,
        )
        self.assertIn("فهرست قبلی 45 دقیقه عمر داشت", report)
        self.assertIn("از حد ۳۰ دقیقه عبور کرده بود", report)
        self.assertIn("از نو اسکن و جایگزین شد", report)

    def test_market_state_change_report_contains_old_new_state_btc_and_gold(self):
        context = {
            "generated_at": "2026-12-15T10:00:00+00:00",
            "btc": {"timeframes": {
                "1h": {"direction": "نزولی", "trend_score": -75},
                "4h": {"direction": "نزولی", "trend_score": -70},
            }},
            "assets": {"PF_XAUTUSD": {"last_price": 2500, "timeframes": {
                "1h": {"direction": "صعودی", "trend_score": 40},
                "4h": {"direction": "صعودی", "trend_score": 55},
            }}},
        }
        six_tf = {
            "PF_XBTUSD": {tf: {"status": "ok", "direction": "نزولی"}
                          for tf in ("5m", "15m", "30m", "1h", "4h", "1d")},
            "PF_XAUTUSD": {tf: {"status": "ok", "direction": "صعودی"}
                           for tf in ("5m", "15m", "30m", "1h", "4h", "1d")},
        }
        report = build_market_state_change_report("strong_bullish", context, six_tf)
        self.assertIn("وضعیت قبلی: صعودی قدرتمند", report)
        self.assertIn("وضعیت جدید: رنج / بدون جهت غالب", report)
        self.assertIn("بیت‌کوین (BTC)", report)
        self.assertIn("طلا (XAUT)", report)
        self.assertIn("2500", report)
        self.assertGreaterEqual(len(report.splitlines()), 10)

    def test_engine1_report_shows_market_assets_six_dots(self):
        six_tf = {"PF_XBTUSD": {tf: {"status": "ok", "direction": "صعودی"} for tf in ("5m", "15m", "30m", "1h", "4h", "1d")},
                  "PF_XAUTUSD": {tf: {"status": "ok", "direction": "نزولی"} for tf in ("5m", "15m", "30m", "1h", "4h", "1d")}}
        report = build_engine1_report({"market": {}, "btc": {}, "leaders": []}, six_tf)
        self.assertIn("BTC | تکنیکال ریت", report)
        self.assertIn("طلا XAUT | تکنیکال ریت", report)
        self.assertNotIn("MACD", report)
        self.assertNotIn("RSI", report)

    def test_automatic_report_keyboard_includes_final_signal_archive_action(self):
        actions = [row[0]["callback_data"] for row in telegram_keyboard()["inline_keyboard"]]
        self.assertIn("signal_archive", actions)
        self.assertNotIn("entry_report", actions)
        self.assertNotIn("manual_report", actions)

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
