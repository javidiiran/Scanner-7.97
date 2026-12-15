import unittest
from datetime import datetime, timezone, timedelta

from nexus.asset_history import (
    merge_hourly_history, selected_list_age_minutes, build_asset_snapshot,
)
from main import build_technical_completion_report


class AssetHistoryTests(unittest.TestCase):
    def test_hourly_bucket_collects_each_asset_only_on_first_entry(self):
        hour = "2026-12-15T08:00:00+00:00"
        first = {"hour_utc": hour, "captured_at": "2026-12-15T08:05:00+00:00",
                 "selected_assets": [{"symbol": "PF_A", "price": 10}]}
        repeated = {"hour_utc": hour, "captured_at": "2026-12-15T08:15:00+00:00",
                    "selected_assets": [{"symbol": "PF_A", "price": 11}, {"symbol": "PF_B", "price": 20}]}
        later = {"hour_utc": "2026-12-15T09:00:00+00:00", "captured_at": "2026-12-15T09:02:00+00:00",
                 "selected_assets": [{"symbol": "PF_A", "price": 12}]}
        result = merge_hourly_history({"snapshots": [first]}, repeated)
        result = merge_hourly_history(result, later)
        self.assertEqual(len(result["snapshots"]), 2)
        old_hour = result["snapshots"][0]
        self.assertEqual(old_hour["captured_at"], first["captured_at"])
        self.assertEqual([x["symbol"] for x in old_hour["selected_assets"]], ["PF_A", "PF_B"])
        self.assertEqual(old_hour["selected_assets"][0]["price"], 10)

    def test_repeated_observation_without_new_assets_does_not_change_hourly_archive(self):
        snapshot = {
            "hour_utc": "2026-12-15T08:00:00+00:00",
            "captured_at": "2026-12-15T08:05:00+00:00",
            "selected_assets": [{"symbol": "PF_A", "price": 10}],
        }
        first = merge_hourly_history(None, snapshot)
        repeated = merge_hourly_history(first, dict(snapshot, captured_at="2026-12-15T08:10:00+00:00"))
        self.assertEqual(repeated, first)

    def test_age_warning_threshold_can_be_computed(self):
        now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(selected_list_age_minutes("2026-12-15T09:20:00+00:00", now), 40.0)
        self.assertEqual(selected_list_age_minutes("2026-12-15T09:45:00+00:00", now), 15.0)
        self.assertIsNone(selected_list_age_minutes("not-a-date", now))

    def test_completion_report_warns_when_selected_list_is_older_than_30_minutes(self):
        formed = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat()
        report = build_technical_completion_report({}, ["PF_TEST"], formed)
        self.assertIn("هشدار تازگی فهرست", report)
        self.assertIn("بیش از حد ۳۰ دقیقه", report)

    def test_completion_report_marks_recent_selected_list_fresh(self):
        formed = (datetime.now(timezone.utc) - timedelta(minutes=12)).isoformat()
        report = build_technical_completion_report({}, ["PF_TEST"], formed)
        self.assertIn("تازگی فهرست منتخب", report)
        self.assertNotIn("هشدار تازگی فهرست", report)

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
