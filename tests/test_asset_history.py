import unittest
from datetime import datetime, timezone

from nexus.asset_history import (
    merge_hourly_history, selected_list_age_minutes, build_asset_snapshot,
)


class AssetHistoryTests(unittest.TestCase):
    def test_one_snapshot_per_utc_hour_latest_replaces_previous(self):
        old = {"hour_utc": "2026-12-15T08:00:00+00:00", "captured_at": "2026-12-15T08:05:00+00:00"}
        new = {"hour_utc": "2026-12-15T08:00:00+00:00", "captured_at": "2026-12-15T08:55:00+00:00"}
        later = {"hour_utc": "2026-12-15T09:00:00+00:00", "captured_at": "2026-12-15T09:02:00+00:00"}
        result = merge_hourly_history({"snapshots": [old]}, new)
        result = merge_hourly_history(result, later)
        self.assertEqual(len(result["snapshots"]), 2)
        self.assertEqual(result["snapshots"][0]["captured_at"], new["captured_at"])

    def test_age_warning_threshold_can_be_computed(self):
        now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(selected_list_age_minutes("2026-12-15T09:20:00+00:00", now), 40.0)
        self.assertEqual(selected_list_age_minutes("2026-12-15T09:45:00+00:00", now), 15.0)
        self.assertIsNone(selected_list_age_minutes("not-a-date", now))

    def test_snapshot_contains_selected_assets_and_technical_context(self):
        ranked = {"generated_at": "2026-12-15T09:00:00+00:00", "universe_count": 100,
                  "eligible_count": 12, "selected_top_10": [
                      {"rank": 1, "symbol": "PF_TEST", "direction": "bullish",
                       "phase": "early_trend", "score": 88.5}]}
        context = {"market": {"market_state": "strong_bullish"}, "assets": {
            "PF_TEST": {"last_price": 12.5, "daily_trend": {"adx14": 25},
                        "relative_strength_vs_btc": {"return_24h_pct": 2},
                        "derivatives": {"quote_volume_24h": 1000}}}}
        technical = {"PF_TEST": {"1h": {"status": "ok", "direction": "صعودی"}}}
        snapshot = build_asset_snapshot(ranked, context, technical)
        asset = snapshot["selected_assets"][0]
        self.assertEqual(asset["price"], 12.5)
        self.assertEqual(asset["technical"]["1h"]["status"], "ok")
        self.assertEqual(snapshot["hour_utc"], "2026-12-15T09:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
