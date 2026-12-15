import copy
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from nexus.independent_runner import (
    CANDIDATE_TTL_SECONDS,
    MAX_ENGINE1_AGE_SECONDS,
    _rank_active_candidates,
    _btc_final_signal_gate,
    _btc_three_state,
    _btc_regime_transition_changed,
    _deliver_pending_signal_events,
    _signal_message,
    live_entry_confirmed,
    run_engine3_cycle,
)


class AutomaticSignalGateTests(unittest.TestCase):
    def test_engine2_snapshot_freshness_matches_fifteen_minute_agreement(self):
        self.assertEqual(MAX_ENGINE1_AGE_SECONDS, 15 * 60)

    def test_retained_candidates_are_reranked_after_score_refresh(self):
        candidates = [
            {"symbol": "PF_OLD_TOP", "score": 62.0, "quote_volume_24h": 100},
            {"symbol": "PF_NEW_TOP", "score": 78.0, "quote_volume_24h": 50},
            {"symbol": "PF_TIE", "score": 78.0, "quote_volume_24h": 200},
        ]
        ranked = _rank_active_candidates(candidates)
        self.assertEqual([x["symbol"] for x in ranked],
                         ["PF_TIE", "PF_NEW_TOP", "PF_OLD_TOP"])
        self.assertEqual([x["rank"] for x in ranked], [1, 2, 3])


    def plan(self, **updates):
        value = {
            "status": "setup_ready",
            "entry_status": "entry_zone_reached_waiting_live_confirmation",
            "side": "long",
            "entry": 100.0,
            "entry_zone": {"low": 99.5, "high": 100.5},
            "stop_loss": 98.0,
            "targets": {"tp1": 102.0, "tp2": 104.0},
        }
        value.update(updates)
        return value

    def test_long_signal_requires_live_price_inside_zone(self):
        self.assertTrue(live_entry_confirmed(self.plan(), 100.1))
        self.assertFalse(live_entry_confirmed(self.plan(), 101.0))
        self.assertFalse(live_entry_confirmed(self.plan(), 99.0))

    def test_short_signal_requires_live_price_inside_zone_and_correct_risk_order(self):
        plan = self.plan(
            side="short", entry=100.0,
            entry_zone={"low": 99.5, "high": 100.5},
            stop_loss=102.0, targets={"tp1": 98.0, "tp2": 96.0},
        )
        self.assertTrue(live_entry_confirmed(plan, 100.2))
        self.assertFalse(live_entry_confirmed(plan, 101.0))

    def test_no_signal_without_trigger_targets_or_live_confirmation(self):
        self.assertFalse(live_entry_confirmed(self.plan(status="waiting_confirmation"), 100.0))
        self.assertFalse(live_entry_confirmed(self.plan(targets={}), 100.0))
        self.assertFalse(live_entry_confirmed(self.plan(), None))
        self.assertFalse(live_entry_confirmed(
            self.plan(entry_status="waiting_for_limit_entry"), 101.0
        ))

    def test_live_price_touch_triggers_signal_even_if_last_closed_candle_did_not_close_in_zone(self):
        plan = self.plan(entry_status="waiting_for_limit_entry")
        self.assertTrue(live_entry_confirmed(plan, 100.0))

    def test_no_signal_when_structural_stop_or_target_is_invalid(self):
        self.assertFalse(live_entry_confirmed(self.plan(stop_loss=101.0), 100.0))
        self.assertFalse(live_entry_confirmed(self.plan(targets={"tp1": 99.0}), 100.0))


    def test_btc_market_state_uses_1h_direction_and_4h_confirmation(self):
        def context(direction, stage="middle", h4_direction=None, status="ok"):
            h4_direction = h4_direction or direction
            return {"btc": {
                "daily_trend": {"status": "ok", "direction": "bearish"},
                "regime_analysis": {"timeframes": {
                    "1h": {"status": status, "direction": direction, "stage": stage},
                    "4h": {"status": status, "direction": h4_direction, "stage": "middle"},
                }},
            }}
        self.assertEqual(_btc_three_state(context("bullish")), "bullish")
        self.assertEqual(_btc_three_state(context("bearish")), "bearish")
        self.assertEqual(_btc_three_state(context("bullish", stage="range")), "range")
        self.assertEqual(_btc_three_state(context("bearish", stage="late")), "range")
        self.assertEqual(_btc_three_state(context("bullish", stage="transition")), "range")
        self.assertEqual(_btc_three_state(context("bullish", h4_direction="bearish")), "range")
        self.assertEqual(_btc_three_state(context("unknown")), "unknown")
        self.assertEqual(_btc_three_state(context("bullish", status="unavailable")), "unknown")

    def test_btc_transition_notice_only_triggers_on_regime_nature_change(self):
        # Legacy tuple/list keys may contain stage and gate fields; those must be ignored.
        self.assertFalse(_btc_regime_transition_changed(
            ["bullish", "bullish", "bullish", "early", "middle", True], "bullish"
        ))
        self.assertTrue(_btc_regime_transition_changed("bullish", "bearish"))
        self.assertTrue(_btc_regime_transition_changed("bearish", "range"))
        self.assertTrue(_btc_regime_transition_changed("range", "bullish"))
        self.assertTrue(_btc_regime_transition_changed(None, "bearish"))
        self.assertFalse(_btc_regime_transition_changed("bullish", "unknown"))

    def test_signal_message_contains_btc_gold_and_asset_market_blocks(self):
        snapshot = {"data_status": "ok", "symbol": "PF_XBTUSD", "live_price_at_signal": 100.0,
                    "timeframes": {}, "daily_trend": {"direction": "bullish"}}
        event = {
            "symbol": "PF_TESTUSD", "direction": "bullish", "candidate_score": 81.5, "signal_at": "now",
            "live_price": 100.0, "entry_price": 99.0, "entry_zone": {"low": 98.8, "high": 99.2},
            "stop_loss": 97.0, "targets": {"tp1": 102.0}, "risk_pct_price": 2.0,
            "recommended_leverage": 10.0, "margin_loss_pct_at_recommended_leverage": 20.0,
            "trigger": "pullback", "entry_confluence_score": 4,
            "entry_confluence_checks": {"macd": True, "sqzmom": True},
            "macd_confirmation": "momentum_rising", "sqzmom_confirmation": "histogram_rising",
            "btc_final_check": {"allowed": True, "reason": "btc_direction_confirmed",
                                "btc_1h_direction": "bullish", "btc_1h_stage": "middle",
                                "btc_4h_direction": "bullish"},
            "technical_rating": {"5m": "BULLISH", "15m": "NEUTRAL", "30m": "BEARISH",
                                 "1h": "BULLISH", "4h": "BULLISH", "1d": "BEARISH"},
            "btc_market": snapshot,
            "gold_market": {**snapshot, "symbol": "PF_XAUTUSD"},
            "asset_market": {**snapshot, "symbol": "PF_TESTUSD"},
        }
        message = _signal_message(event)
        self.assertIn("PF_TESTUSD 🌟", message)
        self.assertIn("Technical Rating ALL: 5m 🟢صعودی | 15m 🟡خنثی | 30m 🔴نزولی", message)
        self.assertIn("بیت‌کوین", message)
        self.assertIn("طلا / XAUT", message)
        self.assertIn("ارز سیگنال", message)
        self.assertIn("فیلتر نهایی BTC 1H/4H", message)
        self.assertIn("تأیید 4H: bullish", message)
        self.assertIn("SQZMOM", message)

    def _run_btc_final_gate(self, h1=None, h4=None, direction="bullish", stale_hours=(0.5, 2.0)):
        from unittest.mock import Mock
        client = Mock()
        client.get_candles.side_effect = [[], []]
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        closed_1h = [{"time": now_ms - int(stale_hours[0] * 3600 * 1000), "close": 100.0} for _ in range(90)]
        closed_4h = [{"time": now_ms - int(stale_hours[1] * 3600 * 1000), "close": 100.0} for _ in range(90)]
        h1 = h1 or {"status": "ok", "direction": "bullish", "stage": "middle", "confidence": 58.0}
        h4 = h4 or {"status": "ok", "direction": "bullish", "stage": "middle"}
        regime = {"status": "ok", "timeframes": {"1h": h1, "4h": h4}}
        with patch("nexus.independent_runner._closed_candles", side_effect=[closed_1h, closed_4h]):
            with patch("nexus.independent_runner.analyze_btc_market_regime", return_value=regime):
                return _btc_final_signal_gate(client, direction)

    def test_btc_final_gate_uses_1h_direction_4h_confirmation_and_no_confidence_cutoff(self):
        result = self._run_btc_final_gate(direction="bullish")
        self.assertTrue(result["allowed"])
        self.assertEqual(result["btc_1h_direction"], "bullish")
        self.assertEqual(result["btc_1h_stage"], "middle")
        self.assertEqual(result["btc_1h_confidence"], 58.0)
        self.assertEqual(result["btc_4h_direction"], "bullish")

    def test_btc_final_gate_rejects_1h_direction_change(self):
        result = self._run_btc_final_gate(
            h1={"status": "ok", "direction": "bearish", "stage": "middle", "confidence": 58},
            h4={"status": "ok", "direction": "bearish", "stage": "middle"}, direction="bullish")
        self.assertFalse(result["allowed"])
        self.assertIn("btc_direction_changed_or_unconfirmed", result["rejection_reasons"])

    def test_btc_final_gate_rejects_4h_mismatch(self):
        result = self._run_btc_final_gate(
            h1={"status": "ok", "direction": "bullish", "stage": "middle", "confidence": 80},
            h4={"status": "ok", "direction": "bearish", "stage": "middle"})
        self.assertFalse(result["allowed"])
        self.assertIn("btc_4h_does_not_confirm_1h_direction", result["rejection_reasons"])

    def test_btc_final_gate_rejects_late_range_transition_and_unknown(self):
        for stage, reason in (("late", "btc_is_late_or_range"),
                              ("range", "btc_is_late_or_range"),
                              ("transition", "btc_regime_transition_not_confirmed"),
                              ("unknown", "btc_regime_stage_unavailable")):
            result = self._run_btc_final_gate(
                h1={"status": "ok", "direction": "bullish", "stage": stage, "confidence": 80})
            self.assertFalse(result["allowed"], stage)
            self.assertIn(reason, result["rejection_reasons"])

    def test_btc_final_gate_rejects_stale_1h_or_4h_data(self):
        result = self._run_btc_final_gate(stale_hours=(3.0, 9.0))
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "btc_regime_data_stale")

    @patch("nexus.independent_runner.EntryTradePlanner")
    @patch("nexus.independent_runner.save_json")
    @patch("nexus.independent_runner.send_telegram", return_value=True)
    def test_engine3_pauses_existing_candidates_when_btc_gate_is_closed(self, send, save, planner_class):
        candidate = {"candidate_id": "paused-1", "symbol": "PF_TESTUSD", "direction": "bearish"}
        with patch(
            "nexus.independent_runner.load_json",
            side_effect=[
                ({"active_candidates": [candidate],
                  "btc_gate": {"active": False, "direction": None, "stage": "range"}},
                 "engine2-sha"),
                ({"events": []}, "archive-sha"),
            ],
        ):
            run_engine3_cycle("token", "owner/repo")
        planner_class.assert_not_called()
        saved_status = [
            call.args[1] for call in save.call_args_list
            if call.args[0] == "data/engine3_status.json"
        ]
        self.assertEqual(len(saved_status), 1)
        self.assertEqual(saved_status[0]["reason"], "btc_gate_closed_monitoring_paused")
        self.assertEqual(saved_status[0]["paused_candidate_count"], 1)
        self.assertEqual(saved_status[0]["plans"], [])

    @patch("nexus.independent_runner.save_json")
    @patch("nexus.independent_runner.send_telegram", return_value=True)
    def test_pending_signal_is_delivered_even_when_engine2_has_no_candidates(self, send, save):
        pending = {
            "delivery_status": "pending",
            "symbol": "PF_TESTUSD",
            "direction": "bullish",
            "signal_at": "2026-12-15T12:00:00+00:00",
        }
        with patch(
            "nexus.independent_runner.load_json",
            side_effect=[
                ({"active_candidates": []}, "engine2-sha"),
                ({"events": [pending]}, "archive-sha"),
            ],
        ):
            run_engine3_cycle("token", "owner/repo")
        send.assert_called_once()
        self.assertEqual(pending["delivery_status"], "delivered")
        self.assertTrue(any(call.args[0] == "data/engine3_signal_archive.json" for call in save.call_args_list))

    @patch("nexus.independent_runner.save_json")
    @patch("nexus.independent_runner.send_telegram", return_value=True)
    @patch("nexus.independent_runner.live_entry_confirmed", return_value=True)
    @patch("nexus.independent_runner.EntryTradePlanner")
    def test_new_signal_is_sent_in_the_same_engine3_cycle(self, planner_class, confirmed, send, save):
        candidate = {
            "candidate_id": "candidate-1",
            "symbol": "PF_TESTUSD",
            "direction": "bullish",
            "technical_rating": {"5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
                                 "1h": "BULLISH", "4h": "BULLISH", "1d": "BEARISH"},
            "last_selected_at": (datetime.now(timezone.utc) - timedelta(minutes=25)).isoformat(),
        }
        planner = planner_class.return_value
        planner.run.return_value = {"plans": [{
            "symbol": "PF_TESTUSD",
            "direction": "bullish",
            "status": "setup_ready",
            "entry_status": "entry_zone_reached_waiting_live_confirmation",
            "side": "long",
            "entry": 100.0,
            "entry_zone": {"low": 99.5, "high": 100.5},
            "stop_loss": 98.0,
            "targets": {"tp1": 102.0},
            "risk_pct_price": 2.0,
            "recommended_leverage": 10.0,
            "margin_loss_pct_at_recommended_leverage": 20.0,
            "trigger": "breakout",
            "volume_ratio_5m": 1.2,
            "entry_basis": "test",
        }]}
        planner.client.get_perpetual_tickers.return_value = [
            {"symbol": "PF_TESTUSD", "last": 100.0}
        ]
        with patch("nexus.independent_runner._btc_final_signal_gate", return_value={"allowed": True}):
            with patch(
                "nexus.independent_runner.load_json",
                side_effect=[
                    ({"active_candidates": [candidate], "generated_at": "2026-12-15T12:00:00+00:00",
                      "btc_gate": {"active": True, "direction": "bullish", "stage": "middle"}}, "engine2-sha"),
                    ({"events": []}, "archive-sha"),
                    ({"resolved_candidates": {}}, "state-sha"),
                    ({"btc": {}, "assets": {}}, "engine1-sha"),
                ],
            ):
                snapshots = []
                def capture_save(path, document, *args, **kwargs):
                    snapshots.append((path, copy.deepcopy(document)))
                with patch("nexus.independent_runner.save_json", side_effect=capture_save):
                    run_engine3_cycle("token", "owner/repo")
        confirmed.assert_called_once()
        send.assert_called_once()
        initial_states = [doc for path, doc in snapshots if path == "data/engine3_state.json"]
        self.assertGreaterEqual(len(initial_states), 1)
        self.assertIn("candidate-1", initial_states[0]["candidate_windows"])
        self.assertIn("first_seen_at", initial_states[0]["candidate_windows"]["candidate-1"])
        first_seen = datetime.fromisoformat(initial_states[0]["candidate_windows"]["candidate-1"]["first_seen_at"])
        self.assertAlmostEqual(
            initial_states[0]["candidate_windows"]["candidate-1"]["expires_at"],
            first_seen.timestamp() + CANDIDATE_TTL_SECONDS,
            delta=1,
        )
        last_selected = datetime.fromisoformat(candidate["last_selected_at"])
        self.assertGreater(
            initial_states[0]["candidate_windows"]["candidate-1"]["expires_at"],
            last_selected.timestamp() + 29 * 60,
        )
        status_docs = [doc for path, doc in snapshots if path == "data/engine3_status.json"]
        self.assertEqual(status_docs[-1]["plans"][0]["technical_rating"], candidate["technical_rating"])
        self.assertTrue(status_docs[-1]["plans"][0]["live_price_inside_entry_zone"])
        archived_calls = [doc for path, doc in snapshots if path == "data/engine3_signal_archive.json"]
        self.assertEqual(len(archived_calls), 2)
        self.assertEqual(archived_calls[0]["events"][0]["delivery_status"], "pending")
        self.assertEqual(archived_calls[1]["events"][0]["delivery_status"], "delivered")

    @patch("nexus.independent_runner.send_telegram", return_value=True)
    @patch("nexus.independent_runner.live_entry_confirmed", return_value=True)
    @patch("nexus.independent_runner.EntryTradePlanner")
    def test_candidate_is_cancelled_when_final_btc_direction_does_not_match(self, planner_class, confirmed, send):
        candidate = {"candidate_id": "candidate-btc-mismatch", "symbol": "PF_TESTUSD", "direction": "bullish"}
        planner = planner_class.return_value
        planner.run.return_value = {"plans": [{
            "symbol": "PF_TESTUSD", "direction": "bullish", "status": "setup_ready",
            "entry_status": "entry_zone_reached_waiting_live_confirmation", "side": "long",
            "entry": 100.0, "entry_zone": {"low": 99.5, "high": 100.5},
            "stop_loss": 98.0, "targets": {"tp1": 102.0},
        }]}
        planner.client.get_perpetual_tickers.return_value = [{"symbol": "PF_TESTUSD", "last": 100.0}]
        snapshots = []
        def capture_save(path, document, *args, **kwargs):
            snapshots.append((path, copy.deepcopy(document)))
        with patch("nexus.independent_runner._btc_final_signal_gate", return_value={
            "allowed": False, "reason": "btc_direction_changed_or_unconfirmed",
        }):
            with patch("nexus.independent_runner.load_json", side_effect=[
                ({"active_candidates": [candidate], "generated_at": "2026-12-15T12:00:00+00:00",
                  "btc_gate": {"active": True, "direction": "bullish", "stage": "middle"}}, "engine2"),
                ({"events": []}, "archive"),
                ({"resolved_candidates": {}}, "state"),
                ({"btc": {}, "assets": {}}, "engine1"),
            ]):
                with patch("nexus.independent_runner.save_json", side_effect=capture_save):
                    run_engine3_cycle("token", "owner/repo")
        confirmed.assert_called_once()
        send.assert_not_called()
        final_states = [doc for path, doc in snapshots if path == "data/engine3_state.json"]
        self.assertEqual(final_states[-1]["resolved_candidates"]["candidate-btc-mismatch"]["reason"],
                         "btc_final_direction_mismatch")
        self.assertNotIn("candidate-btc-mismatch", final_states[-1]["candidate_windows"])

    @patch("nexus.independent_runner.save_json")
    @patch("nexus.independent_runner.send_telegram", return_value=True)
    def test_pending_signal_helper_persists_delivery_confirmation(self, send, save):
        events = [{
            "delivery_status": "pending",
            "symbol": "PF_TESTUSD",
            "direction": "bearish",
            "signal_at": "2026-12-15T12:00:00+00:00",
        }]
        delivered = _deliver_pending_signal_events(events, "token", "owner/repo")
        self.assertEqual(delivered, 1)
        self.assertEqual(events[0]["delivery_status"], "delivered")
        self.assertIsNotNone(events[0]["delivered_at"])
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
