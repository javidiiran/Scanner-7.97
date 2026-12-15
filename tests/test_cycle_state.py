import unittest

from nexus.cycle_state import previous_active_assets


class TechnicalCycleTests(unittest.TestCase):
    def test_previous_active_assets_uses_only_selected_list_not_full_scan_universe(self):
        state = {
            "previous_scan_symbols": ["PF_BTCUSD", "PF_ETHUSD", "PF_SOLUSD"],
        }
        self.assertEqual(previous_active_assets(state), {})

    def test_previous_active_assets_supports_current_and_legacy_selected_state(self):
        self.assertEqual(
            previous_active_assets({"active_selected_assets": {"PF_ETHUSD": "bullish"}}),
            {"PF_ETHUSD": "bullish"},
        )
        self.assertEqual(
            previous_active_assets({"previous_selected_symbols": ["PF_SOLUSD"]}),
            {"PF_SOLUSD": "unknown"},
        )



if __name__ == "__main__":
    unittest.main()
