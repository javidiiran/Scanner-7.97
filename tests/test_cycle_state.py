import unittest

from nexus.cycle_state import resolve_cycle_mode, merge_technical_results, previous_active_assets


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

    def test_auto_always_rebuilds_market_and_selected_top_ten(self):
        self.assertEqual(resolve_cycle_mode("auto", {}), "scan")
        self.assertEqual(resolve_cycle_mode("auto", {"last_cycle_type": "scan"}), "scan")
        self.assertEqual(resolve_cycle_mode("auto", {"last_cycle_type": "complete"}), "scan")

    def test_explicit_mode_overrides_persisted_state(self):
        self.assertEqual(resolve_cycle_mode("scan", {"last_cycle_type": "scan"}), "scan")
        with self.assertRaises(ValueError):
            resolve_cycle_mode("complete", {"last_cycle_type": "complete"})

    def test_completion_prefers_fresh_valid_data_and_retains_old_valid_as_stale(self):
        previous = {
            "PF_TEST": {
                "5m": {"status": "ok", "direction": "صعودی", "updated_at": 100},
                "15m": {"status": "ok", "direction": "نزولی", "updated_at": 100},
            }
        }
        refreshed = {
            "PF_TEST": {
                "5m": {"status": "ok", "direction": "نزولی", "updated_at": 200},
                "15m": {"status": "fetch_error", "direction": "نامشخص", "updated_at": 200},
            }
        }
        result = merge_technical_results(previous, refreshed, ["PF_TEST"], ("5m", "15m"))
        self.assertEqual(result["PF_TEST"]["5m"]["direction"], "نزولی")
        self.assertEqual(result["PF_TEST"]["15m"]["status"], "stale")
        self.assertEqual(result["PF_TEST"]["15m"]["direction"], "نزولی")
        self.assertEqual(result["PF_TEST"]["15m"]["last_refresh_status"], "fetch_error")
        again = merge_technical_results(result, {"PF_TEST": {"15m": {"status": "fetch_error"}}},
                                        ["PF_TEST"], ("15m",))
        self.assertEqual(again["PF_TEST"]["15m"]["status"], "stale")
        self.assertEqual(again["PF_TEST"]["15m"]["direction"], "نزولی")

    def test_missing_data_does_not_become_neutral(self):
        result = merge_technical_results({}, {"PF_TEST": {"5m": {"status": "insufficient_data"}}},
                                         ["PF_TEST"], ("5m",))
        self.assertEqual(result["PF_TEST"]["5m"]["status"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
