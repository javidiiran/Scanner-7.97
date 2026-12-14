import unittest
from nexus.engine2 import TrendIntelligenceEngine, _asset_score


def candidate(symbol="PF_TESTUSD", direction="bullish", score=50, volume=1_000_000):
    return {
        "symbol": symbol, "data_status": "ok",
        "daily_trend": {
            "status":"ok","direction":direction,"trend_stage":"persistent",
            "adx14":30,"efficiency_ratio_7d":0.55,"efficiency_ratio_14d":0.48,
            "directional_consistency_7d":0.85,"return_3d_pct":3,"return_5d_pct":5,
            "return_7d_pct":7,"atr_pct":2.5,"extension_from_ema20_atr":0.8,
            "range_like":False,"late_or_extended":False,
        },
        "timeframes": {
            "1h":{"status":"ok","direction":direction,"trend_score":score},
            "4h":{"status":"ok","direction":direction,"trend_score":70},
        },
        "derivatives":{"quote_volume_24h":volume},
        "relative_strength_vs_btc":{"momentum_24h_difference_pct":1.0},
    }


class EngineTwoTests(unittest.TestCase):
    def test_selects_at_most_ten_and_ranks_all_assets(self):
        context={"schema_version":"test","generated_at":"now",
                 "assets":{f"PF_{i}USD":candidate(f"PF_{i}USD") for i in range(14)}}
        result=TrendIntelligenceEngine().run(context)
        self.assertEqual(result["universe_count"],14)
        self.assertEqual(result["selected_count"],10)
        self.assertEqual(len(result["all_asset_evaluations"]),14)

    def test_rejects_range_and_late_trend(self):
        a=candidate()
        a["daily_trend"]["range_like"]=True
        self.assertFalse(_asset_score(a,1_000_000)["eligible"])
        b=candidate()
        b["daily_trend"]["late_or_extended"]=True
        self.assertFalse(_asset_score(b,1_000_000)["eligible"])

    def test_daily_direction_must_not_be_opposed_by_hourly(self):
        a=candidate()
        a["timeframes"]["1h"]["direction"]="bearish"
        self.assertFalse(_asset_score(a,1_000_000)["eligible"])

    def test_allows_new_aligned_1h_4h_trend_before_daily_direction_confirms(self):
        a=candidate(score=45)
        a["daily_trend"]["direction"]="neutral"
        a["daily_trend"]["efficiency_ratio_7d"]=0.42
        result=_asset_score(a,1_000_000)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["direction"],"bullish")
        self.assertEqual(result["phase"],"emerging_trend")

    def test_daily_leader_pause_is_marked_for_wave2_review(self):
        a = candidate(score=20)
        a["daily_trend"]["return_24h_pct"] = 12.5
        a["timeframes"]["1h"]["direction"] = "neutral"
        a["timeframes"]["1h"]["trend_score"] = 0
        result = _asset_score(a, 1_000_000, daily_leader=True)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["phase"], "leader_wave2_watch")
        self.assertTrue(result["wave2_review"])

    def test_daily_leader_can_remain_on_wave2_watch_after_cooling(self):
        a = candidate(score=0)
        a["daily_trend"]["late_or_extended"] = True
        a["daily_trend"]["extension_from_ema20_atr"] = 3.4
        a["timeframes"]["1h"]["direction"] = "neutral"
        a["timeframes"]["1h"]["trend_score"] = 0
        result = _asset_score(a, 1_000_000, daily_leader=True)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["phase"], "leader_wave2_watch")
        self.assertIn("daily_leader_extended_but_1h_has_cooled_and_4h_trend_remains_intact",
                      result["evidence"])

    def test_allows_early_and_healthy_midtrend(self):
        early=_asset_score(candidate(score=45),1_000_000)
        mid=_asset_score(candidate(score=75),1_000_000)
        self.assertTrue(early["eligible"])
        self.assertEqual(early["phase"],"early_trend")
        self.assertTrue(mid["eligible"])
        self.assertEqual(mid["phase"],"healthy_mid_trend")


if __name__ == "__main__":
    unittest.main()
