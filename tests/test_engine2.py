import unittest
from nexus.engine2 import TrendIntelligenceEngine, _asset_score


def candidate(symbol="PF_TESTUSD", direction="bullish", score=None, volume=1_000_000):
    if score is None:
        score = 50 if direction == "bullish" else -50
    return {
        "symbol": symbol, "data_status": "ok", "last_price": 100.0,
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


    def test_strong_market_skips_opposite_direction_before_scoring(self):
        assets = {"PF_BULLUSD": candidate("PF_BULLUSD", "bullish"),
                  "PF_BEARUSD": candidate("PF_BEARUSD", "bearish")}
        context = {"schema_version":"test","generated_at":"now","assets":assets,
                   "market":{"market_state":"strong_bullish"},
                   "btc":{"timeframes":{
                       "1h":{"status":"ok","direction":"bullish","trend_score":75,
                             "dmi_adx14":{"adx":30}},
                       "4h":{"status":"ok","direction":"bullish","trend_score":70}}}}
        result = TrendIntelligenceEngine().run(context)
        by_symbol = {x["symbol"]: x for x in result["all_asset_evaluations"]}
        self.assertEqual(by_symbol["PF_BEARUSD"]["evaluation_status"], "not_scored")
        self.assertIsNone(by_symbol["PF_BEARUSD"]["score"])
        self.assertEqual(by_symbol["PF_BULLUSD"]["evaluation_status"], "scored")

    def test_strong_bull_market_excludes_emerging_bearish_and_unknown_candidates(self):
        bearish_emerging = candidate("PF_EMERGING_BEARUSD", "neutral", score=-40)
        bearish_emerging["daily_trend"]["direction"] = "neutral"
        bearish_emerging["daily_trend"]["efficiency_ratio_7d"] = 0.40
        bearish_emerging["timeframes"]["1h"]["direction"] = "bearish"
        bearish_emerging["timeframes"]["4h"]["direction"] = "bearish"
        unknown = candidate("PF_UNKNOWNUSD", "neutral", score=0)
        unknown["daily_trend"]["direction"] = "neutral"
        unknown["daily_trend"]["efficiency_ratio_7d"] = 0.10
        unknown["timeframes"]["1h"]["direction"] = "neutral"
        unknown["timeframes"]["4h"]["direction"] = "neutral"
        bullish = candidate("PF_BULLUSD", "bullish", score=45)
        context = {
            "schema_version": "test", "generated_at": "now",
            "assets": {
                "PF_EMERGING_BEARUSD": bearish_emerging,
                "PF_UNKNOWNUSD": unknown,
                "PF_BULLUSD": bullish,
            },
            "market": {"market_state": "strong_bullish"},
        }
        result = TrendIntelligenceEngine().run(context)
        by_symbol = {x["symbol"]: x for x in result["all_asset_evaluations"]}
        for symbol in ("PF_EMERGING_BEARUSD", "PF_UNKNOWNUSD"):
            self.assertEqual(by_symbol[symbol]["evaluation_status"], "not_scored")
            self.assertFalse(by_symbol[symbol]["eligible"])
            self.assertIn("does_not_confirm_strong_market_direction",
                          by_symbol[symbol]["rejection_reasons"])
        self.assertTrue(by_symbol["PF_BULLUSD"]["eligible"])

    def test_strong_bear_market_selects_only_early_bearish_assets(self):
        assets = {
            "PF_BEARUSD": candidate("PF_BEARUSD", "bearish", score=-45),
            "PF_BULLUSD": candidate("PF_BULLUSD", "bullish", score=45),
            "PF_MATUREBEARUSD": candidate("PF_MATUREBEARUSD", "bearish", score=-80),
        }
        context = {
            "schema_version": "test", "generated_at": "now", "assets": assets,
            "market": {"market_state": "strong_bearish"},
        }
        result = TrendIntelligenceEngine().run(context)
        selected = {x["symbol"] for x in result["selected_top_10"]}
        self.assertEqual(selected, {"PF_BEARUSD"})
        by_symbol = {x["symbol"]: x for x in result["all_asset_evaluations"]}
        self.assertEqual(by_symbol["PF_BULLUSD"]["evaluation_status"], "not_scored")
        self.assertFalse(by_symbol["PF_MATUREBEARUSD"]["eligible"])

    def test_strong_btc_led_bull_market_rejects_opposite_direction(self):
        assets = {"PF_BULLUSD": candidate("PF_BULLUSD", "bullish"),
                  "PF_BEARUSD": candidate("PF_BEARUSD", "bearish")}
        context = {"schema_version":"test","generated_at":"now","assets":assets,
                   "market":{"market_state":"strong_bullish","bullish_pct":70},
                   "btc":{"timeframes":{
                       "1h":{"status":"ok","direction":"bullish","trend_score":75,
                             "dmi_adx14":{"adx":30}},
                       "4h":{"status":"ok","direction":"bullish","trend_score":70}}}}
        result = TrendIntelligenceEngine().run(context)
        self.assertTrue(result["market_direction_gate"]["active"])
        by_symbol = {x["symbol"]: x for x in result["all_asset_evaluations"]}
        self.assertTrue(by_symbol["PF_BULLUSD"]["eligible"])
        self.assertFalse(by_symbol["PF_BEARUSD"]["eligible"])
        self.assertIn("does_not_confirm_strong_market_direction",
                      by_symbol["PF_BEARUSD"]["rejection_reasons"])

    def test_range_market_keeps_both_directions(self):
        assets = {"PF_BULLUSD": candidate("PF_BULLUSD", "bullish"),
                  "PF_BEARUSD": candidate("PF_BEARUSD", "bearish")}
        context = {"schema_version":"test","generated_at":"now","assets":assets,
                   "market":{"regime":"mixed_or_range"},
                   "btc":{"timeframes":{
                       "1h":{"status":"ok","direction":"bullish","trend_score":80,
                             "dmi_adx14":{"adx":35}},
                       "4h":{"status":"ok","direction":"bullish","trend_score":75}}}}
        result = TrendIntelligenceEngine().run(context)
        self.assertFalse(result["market_direction_gate"]["active"])
        self.assertTrue(all(x["eligible"] for x in result["all_asset_evaluations"]))

    def test_btc_strength_confirmation_required_for_directional_gate(self):
        assets = {"PF_BULLUSD": candidate("PF_BULLUSD", "bullish"),
                  "PF_BEARUSD": candidate("PF_BEARUSD", "bearish")}
        context = {"schema_version":"test","generated_at":"now","assets":assets,
                   "market":{"market_state":"range"},
                   "btc":{"timeframes":{
                       "1h":{"status":"ok","direction":"bullish","trend_score":55,
                             "dmi_adx14":{"adx":30}},
                       "4h":{"status":"ok","direction":"bullish","trend_score":70}}}}
        result = TrendIntelligenceEngine().run(context)
        self.assertFalse(result["market_direction_gate"]["active"])
        self.assertTrue(all(x["eligible"] for x in result["all_asset_evaluations"]))

    def test_selects_at_most_ten_and_ranks_all_assets(self):
        context={"schema_version":"test","generated_at":"now",
                 "assets":{f"PF_{i}USD":candidate(f"PF_{i}USD") for i in range(14)}}
        result=TrendIntelligenceEngine().run(context)
        self.assertEqual(result["universe_count"],14)
        self.assertEqual(result["selected_count"],10)
        self.assertEqual(len(result["all_asset_evaluations"]),14)

    def test_rejects_candidates_without_a_live_price_for_first_entry_archive(self):
        asset = candidate()
        asset["last_price"] = None
        result = _asset_score(asset, 1_000_000)
        self.assertFalse(result["eligible"])
        self.assertIn("live_proposal_price_unavailable", result["rejection_reasons"])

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

    def test_daily_leader_must_recover_and_start_early_next_wave(self):
        a = candidate(score=20)
        a["daily_trend"]["return_24h_pct"] = 12.5
        a["timeframes"]["1h"]["direction"] = "bullish"
        a["timeframes"]["1h"]["trend_score"] = 40
        a["timeframes"]["4h"]["direction"] = "bullish"
        a["daily_trend"]["direction"] = "bullish"
        a["daily_trend"]["late_or_extended"] = False
        result = _asset_score(a, 1_000_000, daily_leader=True)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["phase"], "leader_wave2_early")
        self.assertTrue(result["wave2_review"])

    def test_daily_leader_pause_is_not_selected_before_next_wave_starts(self):
        a = candidate(score=20)
        a["timeframes"]["1h"]["direction"] = "neutral"
        a["timeframes"]["1h"]["trend_score"] = 0
        result = _asset_score(a, 1_000_000, daily_leader=True)
        self.assertFalse(result["eligible"])
        self.assertIn("daily_leader_next_wave_not_at_early_stage",
                      result["rejection_reasons"])

    def test_daily_leader_cannot_qualify_while_exhausted(self):
        a = candidate(score=20)
        a["daily_trend"]["late_or_extended"] = True
        a["timeframes"]["1h"]["direction"] = "bullish"
        a["timeframes"]["1h"]["trend_score"] = 40
        a["timeframes"]["4h"]["direction"] = "bullish"
        a["daily_trend"]["direction"] = "bullish"
        result = _asset_score(a, 1_000_000, daily_leader=True)
        self.assertFalse(result["eligible"])
        self.assertIn("daily_trend_is_late_or_overextended", result["rejection_reasons"])

    def test_only_beginning_of_trend_is_eligible(self):
        early = _asset_score(candidate(score=45), 1_000_000)
        mature = _asset_score(candidate(score=75), 1_000_000)
        weak = _asset_score(candidate(score=15), 1_000_000)
        self.assertTrue(early["eligible"])
        self.assertEqual(early["phase"], "early_trend")
        self.assertFalse(mature["eligible"])
        self.assertIn("trend_is_already_established_not_at_beginning", mature["rejection_reasons"])
        self.assertFalse(weak["eligible"])
        self.assertIn("1h_trend_has_not_reached_directional_start_threshold", weak["rejection_reasons"])

    def test_range_allows_both_directions_but_only_early_phase(self):
        assets = {
            "PF_BULLUSD": candidate("PF_BULLUSD", "bullish", score=45),
            "PF_BEARUSD": candidate("PF_BEARUSD", "bearish", score=-45),
            "PF_MATUREUSD": candidate("PF_MATUREUSD", "bullish", score=80),
        }
        context = {"schema_version":"test","generated_at":"now","assets":assets,
                   "market":{"market_state":"range"}}
        result = TrendIntelligenceEngine().run(context)
        selected = {x["symbol"] for x in result["selected_top_10"]}
        self.assertEqual(selected, {"PF_BULLUSD", "PF_BEARUSD"})
        self.assertNotIn("PF_MATUREUSD", selected)

    def test_legacy_market_state_never_activates_directional_gate(self):
        context = {"schema_version":"test","generated_at":"now",
                   "assets":{"PF_BULLUSD":candidate("PF_BULLUSD","bullish"),
                             "PF_BEARUSD":candidate("PF_BEARUSD","bearish")},
                   "market":{"market_state":"broad_risk_off"}}
        result = TrendIntelligenceEngine().run(context)
        self.assertEqual(result["market_direction_gate"]["market_state"], "range")
        self.assertFalse(result["market_direction_gate"]["active"])


if __name__ == "__main__":
    unittest.main()
