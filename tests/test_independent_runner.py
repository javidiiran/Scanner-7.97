import unittest
from unittest.mock import patch

from nexus.independent_runner import (
    _deliver_pending_signal_events,
    live_entry_confirmed,
    run_engine3_cycle,
)


class AutomaticSignalGateTests(unittest.TestCase):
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
            self.plan(entry_status="waiting_for_limit_entry"), 100.0
        ))

    def test_no_signal_when_structural_stop_or_target_is_invalid(self):
        self.assertFalse(live_entry_confirmed(self.plan(stop_loss=101.0), 100.0))
        self.assertFalse(live_entry_confirmed(self.plan(targets={"tp1": 99.0}), 100.0))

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
