import unittest
from unittest.mock import patch
from datetime import datetime, timezone

from telegram_controller import handle_update, keyboard, main as poller_main, send_signal_archive_report, send_top20_candidates, send_entry_points_report, _load_matching_engine1_context
from main import build_engine1_report
from telegram_controller import build_manual_recommendation_report


class TelegramControllerTests(unittest.TestCase):
    def test_keyboard_exposes_watchlist_scan_and_final_signal_archive_only(self):
        rows = keyboard()["inline_keyboard"]
        self.assertEqual([row[0]["callback_data"] for row in rows],
                         ["show_top20", "entry_points", "full_scan", "signal_archive"])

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
        self.assertTrue(any("درخواست اسکن کامل" in value for value in sent))
        confirmation = next(value for value in sent if "درخواست اسکن کامل" in value)
        self.assertIn("ابتدای یا میانه", confirmation)
        self.assertIn("روند روزانه BTC", confirmation)

    @patch("telegram_controller.telegram")
    def test_start_command_sends_menu(self, tg):
        update = {"message": {"text": "/start", "chat": {"id": 123}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        tg.assert_called_once()
        self.assertEqual(tg.call_args.args[0], "sendMessage")
        self.assertEqual(tg.call_args.args[1]["reply_markup"], keyboard())

    @patch("telegram_controller.telegram")
    @patch("telegram_controller.send_top20_candidates")
    def test_top20_button_reads_current_engine2_candidate_handoff(self, latest, tg):
        update = {"callback_query": {"id": "q-top", "data": "show_top20",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        latest.assert_called_once_with()



    @patch("telegram_controller.github_get")
    def test_manual_report_loader_prefers_exact_embedded_engine1_context(self, github_get):
        stamp = datetime.now(timezone.utc).isoformat()
        context = {"btc": {"daily_trend": {"direction": "bearish"}},
                   "assets": {"PF_XAUTUSD": {"last_price": 2600}}}
        document = {"source_engine1_fresh": True, "source_engine1_generated_at": stamp,
                    "market_context": context}
        self.assertEqual(_load_matching_engine1_context(document), context)
        github_get.assert_not_called()

    @patch("telegram_controller.github_get")
    def test_manual_report_loader_decodes_compressed_engine1_snapshot(self, github_get):
        import base64
        import gzip
        import json
        stamp = datetime.now(timezone.utc).isoformat()
        context = {"generated_at": stamp, "btc": {"daily_trend": {"direction": "bullish"}}}
        compressed = base64.b64encode(gzip.compress(json.dumps(context).encode())).decode()
        stored = {"_nexus_storage_encoding": "gzip+base64", "data": compressed}
        github_get.return_value = {"content": base64.b64encode(json.dumps(stored).encode()).decode()}
        document = {"source_engine1_fresh": True, "source_engine1_generated_at": stamp}
        self.assertEqual(_load_matching_engine1_context(document), context)

    @patch("telegram_controller.send_report")
    @patch("telegram_controller.github_get")
    def test_top20_report_uses_latest_candidates_and_filters_opposite_direction(self, github_get, send):
        import base64
        import json
        candidates = [
            {"candidate_id": f"candidate-{i}", "symbol": f"PF_COIN{i}USD",
             "direction": "bullish", "score": float(100-i), "rank": i+1,
             "hourly": {"return_1h_pct": 1.25}, "daily_return_24h_pct": 4.5,
             "technical_rating": {"5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
                                  "1h": "BULLISH", "4h": "BULLISH", "1d": "BEARISH"}}
            for i in range(20)
        ]
        stamp = datetime.now(timezone.utc).isoformat()
        engine1 = {"generated_at": stamp,
                   "btc": {"symbol": "PF_XBTUSD", "last_price": 90000,
                           "daily_trend": {"direction": "bullish", "trend_stage": "developing", "return_24h_pct": 2.0},
                           "timeframes": {"1h": {"trend_score": 70, "momentum_pct": {"1bar": 0.5}}},
                           "technical_rating": {"ratings": {tf: "BULLISH" for tf in ("5m","15m","30m","1h","4h","1d")}}},
                   "assets": {"PF_XAUTUSD": {"symbol": "PF_XAUTUSD", "last_price": 2600,
                           "daily_trend": {"direction": "bearish", "trend_stage": "persistent", "return_24h_pct": -0.5},
                           "timeframes": {"1h": {"trend_score": -65, "momentum_pct": {"1bar": -0.2}}},
                           "technical_rating": {"ratings": {tf: "BEARISH" for tf in ("5m","15m","30m","1h","4h","1d")}}}}}
        engine2 = {"btc_gate": {"active": True, "direction": "bullish", "stage_fa": "ابتدای روند"},
                   "generated_at": stamp, "source_engine1_generated_at": stamp,
                   "source_engine1_fresh": True, "selected_count": 20,
                   "selected_top_20": candidates, "active_candidates": candidates}
        github_get.side_effect = [
            {"content": base64.b64encode(json.dumps(engine2).encode()).decode()},
            {"content": base64.b64encode(json.dumps(engine1).encode()).decode()},
        ]
        send_top20_candidates()
        report = send.call_args.args[0]
        self.assertEqual(sum("PF_COIN" in line for line in report.splitlines()), 20)
        self.assertNotIn("PF_OPPOSITEUSD", report)
        self.assertIn("🟢 PF_COIN0USD | رشد روزانه: +4.50% | رشد ساعتی: +1.25%", report)
        self.assertIn("🟢🔴🟡🟢🟢🔴", report)
        self.assertIn("رشد روزانه: +4.50% | رشد ساعتی: +1.25%", report)
        self.assertIn("روند روزانه BTC: صعودی | مرحله: ابتدای روند", report)
        self.assertIn("🟢 PF_XBTUSD | رشد روزانه: +2.00% | رشد ساعتی: +0.50%", report)
        self.assertIn("🔴 PF_XAUTUSD | رشد روزانه: -0.50% | رشد ساعتی: -0.20%", report)
        self.assertLess(report.index("روند روزانه BTC:"), report.index("🟢 PF_XBTUSD"))
        self.assertLess(report.index("🟢 PF_XBTUSD"), report.index("🔴 PF_XAUTUSD"))
        self.assertLess(report.index("🔴 PF_XAUTUSD"), report.index("🟢 PF_COIN0USD"))
        self.assertIn("Technical Rating ALL [5m,15m,30m,1h,4h,1d]: 🟢🔴🟡🟢🟢🔴", report)
        self.assertNotIn("5m=صعودی", report)
        coin_line = next(line for line in report.splitlines() if "🟢 PF_COIN11USD" in line)
        self.assertTrue(coin_line.index("🟢 PF_COIN11USD") < coin_line.index("Technical Rating ALL"))
        self.assertIn("\n", report)

    def test_six_dots_encode_alignment_not_raw_rating_direction(self):
        from telegram_controller import format_technical_rating_all
        ratings = {"5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
                   "1h": "BEARISH", "4h": "BULLISH", "1d": "BEARISH"}
        self.assertEqual(format_technical_rating_all(ratings, "bearish"), "🔴🟢🟡🟢🔴🟢")
        self.assertEqual(format_technical_rating_all(ratings, "bullish"), "🟢🔴🟡🔴🟢🔴")

    @patch("telegram_controller.telegram")
    @patch("telegram_controller.send_entry_points_report")
    def test_entry_points_button_reads_latest_engine3_snapshot(self, latest, tg):
        update = {"callback_query": {"id": "q-entry", "data": "entry_points",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        latest.assert_called_once_with()

    @patch("telegram_controller.send_report")
    @patch("main.build_entry_report", return_value="ENTRY REPORT")
    @patch("telegram_controller.github_get")
    def test_manual_entry_report_uses_the_latest_engine3_snapshot_without_recomputing(
        self, github_get, build_report, send
    ):
        import base64
        import json
        stamp = datetime.now(timezone.utc).isoformat()
        plans = [
            {"candidate_id": f"candidate-{i}", "symbol": f"PF_COIN{i}USD", "direction": "bullish", "side": "long",
             "score": 90-i, "rank": i+1, "status": "waiting_confirmation",
             "entry": 100.0, "entry_zone": {"low": 99.0, "high": 101.0},
             "stop_loss": 98.0, "targets": {"tp1": 102.0},
             "technical_rating": {"5m": "BULLISH", "15m": "BULLISH",
                 "30m": "NEUTRAL", "1h": "BULLISH", "4h": "BULLISH", "1d": "BULLISH"},
             "hourly": {"return_1h_pct": 1.0}, "daily_return_24h_pct": 5.0,
             "live_price": 101.0, "live_price_inside_entry_zone": True}
            for i in range(20)
        ]
        status = {
            "schema_version": "nexus.engine3.status.v1",
            "checked_at": stamp, "source_engine2_generated_at": stamp,
            "candidate_count": 20, "setup_ready_count": 0,
            "waiting_confirmation_count": 20, "btc_gate": {"active": True, "direction": "bullish"},
            "market_context": {
                "btc": {"daily_trend": {"direction": "bullish", "trend_stage": "developing"}},
                "assets": {"PF_XAUTUSD": {"daily_trend": {"direction": "bearish", "trend_stage": "persistent"}}},
            },
            "plans": plans,
        }
        engine2 = {
            "generated_at": stamp,
            "selected_top_20": [{"candidate_id": plan["candidate_id"], "symbol": plan["symbol"], "direction": plan["direction"]} for plan in plans],
        }
        github_get.side_effect = [
            {"content": base64.b64encode(json.dumps(status).encode()).decode()},
            {"content": base64.b64encode(json.dumps(engine2).encode()).decode()},
        ]
        send_entry_points_report()
        result = build_report.call_args.args[0]
        self.assertEqual(len(result["plans"]), 20)
        self.assertEqual(result["plans"][0]["symbol"], "PF_COIN0USD")
        self.assertEqual(build_report.call_args.kwargs["market_context"]["btc"]["daily_trend"]["direction"], "bullish")
        self.assertIn("همان خروجی ۲۰تایی موتور دوم", send.call_args.args[0])
        self.assertEqual(github_get.call_count, 2)

    @patch("telegram_controller.telegram")
    @patch("telegram_controller.send_signal_archive_report")
    def test_signal_archive_callback_sends_engine3_signal_history(self, manual, tg):
        update = {"callback_query": {"id": "q-manual", "data": "signal_archive",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        manual.assert_called_once_with()

    @patch("telegram_controller.send_report")
    @patch("telegram_controller.github_get")
    def test_manual_final_signal_archive_reports_every_saved_event(self, github_get, send):
        import base64
        import json
        events = [
            {"symbol": f"PF_SIGNAL{i}USD", "direction": "bullish",
             "signal_at": f"2026-12-15T{i % 24:02d}:00:00+00:00",
             "live_price": 100 + i, "entry_price": 99 + i, "stop_loss": 95 + i,
             "targets": {"tp1": 105 + i}, "delivery_status": "delivered",
             "technical_rating": {"5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
                                  "1h": "BULLISH", "4h": "BULLISH", "1d": "BEARISH"}}
            for i in range(45)
        ]
        github_get.return_value = {"content": base64.b64encode(
            json.dumps({"events": events}).encode()
        ).decode()}
        send_signal_archive_report()
        report = send.call_args.args[0]
        self.assertIn("تعداد سیگنال‌های ثبت‌شده: 45", report)
        for i in range(45):
            self.assertIn(f"PF_SIGNAL{i}USD", report)
        self.assertIn("🟢🔴🟡", report)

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
        self.assertIn("🟢 PF_BUY | رشد روزانه: ناموجود | رشد ساعتی: ناموجود", report)
        self.assertIn("🔴 PF_SELL | رشد روزانه: ناموجود | رشد ساعتی: ناموجود", report)
        self.assertIn("| 🟩 |", report)
        self.assertIn("| 🟥 |", report)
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
             patch("telegram_controller.time.monotonic", side_effect=[0, 0, 1, 351]):
            poller_main()
        self.assertEqual(tg.call_count, 4)
        self.assertEqual(tg.call_args_list[0].args[0], "deleteWebhook")
        self.assertEqual(tg.call_args_list[-1].args[1]["timeout"], 0)
        sleep.assert_called_once()

    def test_manual_report_places_market_and_bitcoin_context_before_archive(self):
        context = {
            "market": {"market_state": "strong_bullish", "bullish_count": 70,
                       "bullish_pct": 70.0, "bearish_count": 20, "bearish_pct": 20.0,
                       "neutral_count": 10},
            "btc": {"timeframes": {
                "1h": {"direction": "bullish", "trend_score": 75},
                "4h": {"direction": "bullish", "trend_score": 70},
            }, "daily_trend": {"direction": "bullish", "trend_stage": "persistent"}},
            "assets": {"PF_XAUTUSD": {"daily_trend": {
                "direction": "bearish", "trend_stage": "persistent", "return_24h_pct": -0.8
            }, "timeframes": {"1h": {"momentum_pct": {"1bar": -0.2}}}}},
        }
        six_tf = {
            "PF_XBTUSD": {tf: {"status": "ok", "all_rating": "BULLISH"}
                          for tf in ("5m", "15m", "30m", "1h", "4h", "1d")},
            "PF_XAUTUSD": {tf: {"status": "ok", "all_rating": "BEARISH"}
                           for tf in ("5m", "15m", "30m", "1h", "4h", "1d")},
        }
        report = build_manual_recommendation_report({"events": []}, {}, context, six_tf)
        self.assertIn("🟢 PF_XBTUSD", report)
        self.assertIn("🔴 PF_XAUTUSD", report)
        self.assertIn("Technical Rating ALL [5m,15m,30m,1h,4h,1d]:", report)
        self.assertIn("🟢🟢🟢🟢🟢🟢", report)
        self.assertNotIn("5m=صعودی", report)
        self.assertLess(report.index("وضعیت بازار و روند غالب"),
                        report.index("تمام پیشنهادهای ثبت‌شده"))
        self.assertLess(report.index("وضعیت بیت‌کوین (BTC)"),
                        report.index("تمام پیشنهادهای ثبت‌شده"))
        self.assertIn("صعودی قدرتمند", report)
        self.assertIn("روند روزانه BTC: صعودی | مرحله: میانه روند سالم", report)
        self.assertNotIn("روند 1H BTC", report)
        self.assertNotIn("تأیید 4H BTC", report)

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

    @patch("telegram_controller.requests.post")
    @patch("telegram_controller.send_report")
    @patch("telegram_controller.load_latest_chart", return_value=b"png")
    @patch("telegram_controller.load_latest_results")
    def test_latest_engine_reports_send_saved_text_and_chart_with_defined_label(
        self, latest, chart, send, post
    ):
        latest.return_value = {
            "engine2_report": "گزارش ده ارز",
            "engine3_report": "گزارش نقاط ورود",
            "engine2_chart_symbols": ["PF_BUYUSD"],
            "engine3_chart_symbols": ["PF_BUYUSD"],
        }
        post.return_value.raise_for_status.return_value = None
        post.return_value.json.return_value = {"ok": True}
        from telegram_controller import send_latest_engine_report
        with patch("telegram_controller.BOT_TOKEN", "token"), \
             patch("telegram_controller.CHAT_ID", "123"):
            send_latest_engine_report("engine2")
            send_latest_engine_report("engine3")
        self.assertEqual(send.call_args_list[0].args[0], "گزارش ده ارز")
        self.assertEqual(send.call_args_list[1].args[0], "گزارش نقاط ورود")
        captions = [call.kwargs["data"]["caption"] for call in post.call_args_list]
        self.assertIn("۲۰ ارز منتخب آخرین چرخه", captions[0])
        self.assertIn("نقاط ورود آخرین چرخه", captions[1])

    @patch("telegram_controller._load_latest_artifact_snapshot")
    @patch("telegram_controller.github_get")
    def test_missing_latest_pointer_recovers_from_latest_saved_cycle_artifact(
        self, github_get, artifact
    ):
        import requests
        error = requests.HTTPError("404")
        error.response = type("Response", (), {"status_code": 404})()
        github_get.side_effect = error
        artifact.return_value = {"schema_version": "nexus.latest-results.v2",
                                 "engine2_report": "آخرین گزارش ذخیره‌شده"}
        from telegram_controller import load_latest_results
        self.assertEqual(load_latest_results()["engine2_report"],
                         "آخرین گزارش ذخیره‌شده")
        artifact.assert_called_once_with()

    @patch("telegram_controller.telegram")
    @patch("telegram_controller.send_latest_engine_report")
    def test_manual_entry_report_callback_is_no_longer_exposed(self, latest, tg):
        update = {"callback_query": {"id": "q2", "data": "entry_report",
                  "message": {"chat": {"id": 123}}}}
        with patch("telegram_controller.CHAT_ID", "123"):
            self.assertTrue(handle_update(update))
        latest.assert_not_called()
        sent = [call.args[1].get("text", "") for call in tg.call_args_list
                if call.args[0] == "sendMessage"]
        self.assertTrue(any("فرمان ناشناخته" in value for value in sent))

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
             patch("telegram_controller.time.monotonic", side_effect=[0, 0, 1, 2, 351]):
            poller_main()
        self.assertEqual(handle.call_count, 2)
        update_calls = [call for call in tg.call_args_list if call.args[0] == "getUpdates"]
        self.assertEqual([call.args[1]["offset"] for call in update_calls], [0, 11, 12, 12])
        self.assertEqual([call.args[1]["timeout"] for call in update_calls], [25, 25, 25, 0])
        self.assertEqual(tg.call_args_list[0].args[0], "deleteWebhook")


if __name__ == "__main__":
    unittest.main()
