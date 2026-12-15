import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch

import requests
from main import (build_engine1_report, build_entry_report, build_telegram_report,
                  build_market_state_change_report, refresh_live_ticker_prices,
                  format_six_tf_line, format_six_alignment_line, send_telegram_photo, telegram_keyboard,
                  build_six_timeframe_analysis)


class TelegramReportTests(unittest.TestCase):
    def test_report_contains_selected_candidate_and_selection_evidence(self):
        ranked = {
            "universe_count": 120, "eligible_count": 14,
            "selected_top_20": [{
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
        six_tf = {"PF_TESTUSD": {
            tf: {"status": "ok", "all_rating": "BULLISH"}
            for tf in ("5m", "15m", "30m", "1h", "4h", "1d")
        }}
        report = build_telegram_report(
            ranked, six_tf, market_context={"btc": {"daily_trend": {"direction": "bullish"}}}
        )
        self.assertIn("🟢 PF_TESTUSD", report)
        self.assertLess(report.index("جهت غالب بازار:"), report.index("PF_TESTUSD"))
        self.assertNotIn("شروع موج دوم", report)
        self.assertIn("⚪⚪⚪⚪⚪⚪", report)
        self.assertIn("Technical Rating ALL [5m,15m,30m,1h,4h,1d]: 🟢🟢🟢🟢🟢🟢", report)
        self.assertNotIn("5m=صعودی", report)
        self.assertNotIn("ER7", report)
        self.assertNotIn("ADX", report)
        self.assertNotIn("RSI", report)
        self.assertNotIn("دلایل:", report)

    def test_full_cycle_report_includes_market_btc_and_signal_direction(self):
        timeframes = ("5m", "15m", "30m", "1h", "4h", "1d")
        six_tf = {
            symbol: {
                tf: {"status": "ok", "all_rating": "BULLISH"}
                for tf in timeframes
            }
            for symbol in ("PF_XBTUSD", "PF_XAUTUSD", "PF_BUYUSD", "PF_SELLUSD")
        }
        ranked = {
            "generated_at": "2026-12-15T12:00:00Z",
            "universe_count": 120, "eligible_count": 2,
            "selected_top_20": [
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
        self.assertIn("طلا (XAUT)", report)
        self.assertIn("🟢 PF_BUYUSD | رشد روزانه: ناموجود | رشد ساعتی: ناموجود", report)
        self.assertNotIn("PF_SELLUSD", report)
        self.assertIn("🟢🟢🟢🟢🟢🟢", report)
        self.assertIn("Technical Rating ALL", report)

    def test_btc_report_shows_lifecycle_stage_and_latest_15m_smc_box_color(self):
        context = {"market": {}, "btc": {
            "daily_trend": {"status": "ok", "direction": "bearish",
                            "trend_stage": "persistent"},
            "timeframes": {"1h": {"direction": "bearish", "trend_score": -72,
                                  "trend_lifecycle_stage_fa": "وسط روند"},
                           "4h": {"direction": "bearish", "trend_score": -60}},
            "smc_15m_latest_box": {"status": "ok", "color_fa": "قرمز (نزولی)"}}}
        report = build_entry_report({"candidate_count": 0, "setup_ready_count": 0,
            "waiting_confirmation_count": 0, "plans": []}, market_context=context)
        self.assertIn("نزولی", report)
        self.assertIn("روند روزانه BTC: نزولی | مرحله: میانه روند", report)
        self.assertNotIn("SMC", report)
        self.assertNotIn("RSI", report)
        self.assertNotIn("MACD", report)

    def test_all_btc_reports_show_1h_direction_and_4h_confirmation(self):
        btc = {
            "daily_trend": {"status": "ok", "direction": "bearish",
                            "trend_stage": "persistent"},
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
        ranked = {"universe_count": 0, "eligible_count": 0, "selected_top_20": []}
        reports = [
            build_engine1_report(context),
            build_telegram_report(ranked, market_context=context),
            build_entry_report({"candidate_count": 0, "setup_ready_count": 0,
                                "waiting_confirmation_count": 0, "plans": []},
                               market_context=context),
            build_market_state_change_report("range", context, {}),
        ]
        for report in reports:
            self.assertIn("روند روزانه BTC: نزولی | مرحله: میانه روند سالم", report)
            self.assertNotIn("روند 1H BTC", report)
            self.assertNotIn("تأیید 4H BTC", report)
            self.assertNotIn("اطمینان:", report)
            self.assertNotIn("SMC", report)
            self.assertNotIn("RSI", report)
            self.assertNotIn("MACD", report)

    def test_scanner_76_rating_displays_only_source_categories(self):
        analysis = {
            "5m": {"status": "ok", "all_rating": "BULLISH"},
            "15m": {"status": "ok", "all_rating": "BEARISH"},
            "30m": {"status": "ok", "all_rating": "NEUTRAL"},
            "1h": {"status": "ok", "all_rating": "NEUTRAL"},
            "4h": {"status": "ok", "all_rating": "BEARISH"},
            "1d": {"status": "unavailable", "all_rating": "UNAVAILABLE"},
        }
        line = format_six_tf_line(analysis)
        self.assertEqual(line, "🟢🔴🟡🟡🔴⚪")
        self.assertEqual(len(line), 6)
        self.assertNotIn("5m", line)
        self.assertNotIn("1d", line)
        self.assertNotIn("صعودی", line)
        self.assertNotIn("نزولی", line)
        self.assertNotIn("خنثی", line)
        self.assertNotIn("MA:", line)
        self.assertNotIn("OSC:", line)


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

    def test_technical_ratings_are_loaded_from_tradingview_source(self):
        source_ratings = {
            "status": "ok", "source": "TradingView Recommend.All",
            "ticker": "KRAKEN:TESTUSD",
            "ratings": {"5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
                        "1h": "NEUTRAL", "4h": "BULLISH", "1d": "BEARISH"},
        }
        with patch("nexus.technical_ratings.fetch_technical_ratings",
                   return_value={"PF_TESTUSD": source_ratings}) as fetch:
            result = build_six_timeframe_analysis(["PF_TESTUSD"])
        fetch.assert_called_once_with(["PF_TESTUSD"])
        self.assertTrue(all(result["PF_TESTUSD"][tf]["status"] == "ok"
                            for tf in ("5m", "15m", "30m", "1h", "4h", "1d")))
        self.assertEqual(result["PF_TESTUSD"]["4h"]["all_rating"], "BULLISH")


    def test_asset_technical_rating_dots_always_show_buy_green_and_sell_red(self):
        item = {"symbol": "PF_TESTUSD", "direction": "bearish", "technical_rating": {
            "5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
            "1h": "BEARISH", "4h": "BULLISH", "1d": "BEARISH",
        }}
        expected = "🟢🔴🟡🔴🟢🔴"
        self.assertEqual(format_six_alignment_line(item), expected)
        item["direction"] = "bullish"
        self.assertEqual(format_six_alignment_line(item), expected)

    def test_neutral_is_yellow_and_missing_data_is_white(self):
        analysis = {
            "5m": {"status": "ok", "all_rating": "NEUTRAL"},
            "15m": {"status": "ok", "all_rating": "NEUTRAL"},
            "30m": {"status": "ok", "all_rating": "BULLISH"},
            "1h": {"status": "unavailable", "all_rating": "UNAVAILABLE"},
            "4h": {"status": "ok", "all_rating": "BEARISH"},
            "1d": {"status": "ok", "all_rating": "BULLISH"},
        }
        line = format_six_tf_line(analysis)
        self.assertEqual(line, "🟡🟡🟢⚪🔴🟢")
        self.assertEqual(len(line), 6)
        self.assertNotIn("5m", line)
        self.assertNotIn("1d", line)


    def test_engine2_and_engine3_reports_show_dots_not_indicator_breakdown(self):
        six_tf = {"PF_TESTUSD": {
            tf: {"status": "ok", "direction": "صعودی", "macd_direction": "صعودی",
                 "macd_line": 1.2, "signal_line": 1.0, "rsi14": 61}
            for tf in ("5m", "15m", "30m", "1h", "4h", "1d")
        }}
        ranked = {"universe_count": 1, "eligible_count": 1, "selected_top_20": [{
            "rank": 1, "symbol": "PF_TESTUSD", "direction": "bullish",
            "phase": "early_trend", "score": 80, "daily": {}, "hourly": {}, "evidence": []
        }]}
        engine2 = build_telegram_report(ranked, six_tf, {"btc": {"daily_trend": {"direction": "bullish"}}})
        self.assertIn("⚪⚪⚪⚪⚪⚪", engine2)
        self.assertIn("Technical Rating ALL", engine2)
        self.assertIn("PF_TESTUSD", engine2)
        self.assertIn("PF_TESTUSD | امتیاز: 80.0", engine2)
        self.assertLess(engine2.index("جهت غالب بازار:"), engine2.index("PF_TESTUSD"))
        self.assertNotIn("MACD", engine2)
        self.assertNotIn("RSI", engine2)
        entry = build_entry_report({"candidate_count": 2, "setup_ready_count": 1,
            "waiting_confirmation_count": 1, "plans": [
                {"symbol": "PF_READYUSD", "side": "long", "direction": "bullish", "status": "setup_ready",
                 "reason": "confirmed"},
                {"symbol": "PF_WAITUSD", "side": "long", "direction": "bullish", "status": "waiting_confirmation",
                 "reason": "waiting"},
            ]}, six_tf, {"btc": {"daily_trend": {"direction": "bullish"}}})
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
                {"symbol": "PF_WAIT1USD", "side": "long", "direction": "bullish", "status": "waiting_confirmation",
                 "reason": "waiting", "entry": 12.5, "stop_loss": 13.2, "score": 77.0, "rank": 2,
                 "phase": "early_trend", "technical_rating": {"5m": "BULLISH", "15m": "BEARISH",
                     "30m": "NEUTRAL", "1h": "BULLISH", "4h": "BULLISH", "1d": "BEARISH"},
                 "live_price": 12.6, "distance_live_to_entry_pct": 0.8, "live_price_inside_entry_zone": True,
                 "targets": {"tp1": 11.0}, "current_reference_price": 12.7,
                 "entry_zone": {"low": 12.4, "high": 12.6}, "risk_pct_price": 5.6,
                 "five_minute_trend_confirmed": False, "five_minute_volume_confirmed": True,
                 "trigger": "pullback_reclaim"},
                {"symbol": "PF_READYUSD", "side": "long", "direction": "bullish", "status": "setup_ready",
                 "reason": "confirmed"},
                {"symbol": "PF_WAIT2USD", "side": "long", "direction": "bullish", "status": "insufficient_data",
                 "reason": "not enough closed candles"},
            ]}, market_context={"btc": {"daily_trend": {"direction": "bullish"}}})
        self.assertLess(entry.index("PF_READYUSD"), entry.index("PF_WAIT1USD"))
        self.assertLess(entry.index("PF_WAIT1USD"), entry.index("PF_WAIT2USD"))
        self.assertIn("12.5", entry)
        self.assertIn("13.2", entry)
        self.assertIn("TP1 11", entry)
        self.assertNotIn("pullback_reclaim", entry)
        self.assertIn("not enough closed candles", entry)
        self.assertIn("ورود Limit بهینه", entry)
        self.assertIn("🟢 PF_WAIT1USD | رشد روزانه: ناموجود | رشد ساعتی: ناموجود", entry)
        self.assertIn("Technical Rating ALL [5m,15m,30m,1h,4h,1d]: 🟢🔴🟡🟢🟢🔴", entry)
        self.assertNotIn("5m=صعودی", entry)
        self.assertIn("قیمت زنده فعلی: 12.6", entry)
        self.assertIn("فاصله قیمت زنده تا ورود: 0.800%", entry)
        self.assertIn("داخل محدوده ورود: بله", entry)

    def test_main_report_warns_if_previous_top_ten_was_older_than_30_minutes(self):
        now = datetime.now(timezone.utc)
        old_list = (now - timedelta(minutes=45)).isoformat()
        report = build_telegram_report(
            {"generated_at": now.isoformat(), "universe_count": 100,
             "eligible_count": 0, "selected_top_20": []},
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
        self.assertNotIn("2500", report)
        self.assertGreaterEqual(len(report.splitlines()), 10)

    def test_engine1_report_shows_market_assets_six_source_ratings(self):
        six_tf = {"PF_XBTUSD": {tf: {"status": "ok", "all_rating": "BULLISH"} for tf in ("5m", "15m", "30m", "1h", "4h", "1d")},
                  "PF_XAUTUSD": {tf: {"status": "ok", "all_rating": "BEARISH"} for tf in ("5m", "15m", "30m", "1h", "4h", "1d")}}
        context = {
            "market": {}, "leaders": [],
            "btc": {"daily_trend": {"direction": "bullish", "trend_stage": "developing", "return_24h_pct": 1.5},
                    "timeframes": {"1h": {"trend_score": 70, "momentum_pct": {"1bar": 0.4}}}},
            "assets": {"PF_XAUTUSD": {
                "daily_trend": {"direction": "bearish", "trend_stage": "persistent", "return_24h_pct": -0.8},
                "timeframes": {"1h": {"trend_score": -65, "momentum_pct": {"1bar": -0.2}}},
            }},
        }
        report = build_engine1_report(context, six_tf)
        self.assertIn("🟢 PF_XBTUSD | رشد روزانه: +1.50% | رشد ساعتی: +0.40%", report)
        self.assertIn("🔴 PF_XAUTUSD | رشد روزانه: -0.80% | رشد ساعتی: -0.20%", report)
        self.assertIn("Technical Rating ALL [5m,15m,30m,1h,4h,1d]:", report)
        self.assertIn("🟢🟢🟢🟢🟢🟢", report)
        self.assertNotIn("5m=صعودی", report)
        self.assertNotIn("RSI", report)
        self.assertNotIn("MACD", report)
        self.assertIn("روند روزانه: صعودی | مرحله: ابتدای روند", report)
        self.assertIn("روند روزانه BTC: صعودی", report)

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
                                        "selected_top_20": []})
        self.assertIn("ارزی واجد شرایط انتخاب نشد", report)


if __name__ == "__main__":
    unittest.main()
