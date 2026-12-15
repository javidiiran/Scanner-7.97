import unittest

from nexus.independent_runner import live_entry_confirmed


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


if __name__ == "__main__":
    unittest.main()
