import time
import unittest

from nexus.engine2 import TrendIntelligenceEngine, _asset_score


def candidate(symbol="PF_TESTUSD", direction="bullish", er=0.62, score=70):
    bullish = direction == "bullish"
    return {
        "symbol": symbol,
        "data_status": "ok",
        "last_price": 91.0 if bullish else 109.0,
        "last_closed_price": 91.0 if bullish else 109.0,
        "derivatives": {"quote_volume_24h": 1_000_000},
        "daily_trend": {
            "status": "ok", "direction": direction, "trend_stage": "persistent",
            "adx14": 29, "plus_di14": 27 if bullish else 12,
            "minus_di14": 12 if bullish else 27,
            "efficiency_ratio_7d": er, "efficiency_ratio_14d": er - 0.05,
            "directional_consistency_7d": 0.8, "atr_pct": 3.0,
            "return_3d_pct": 2 if bullish else -2,
            "return_5d_pct": 4 if bullish else -4,
            "return_7d_pct": 6 if bullish else -6,
            "late_or_extended": False, "range_like": False,
            "last_closed_candle_time": int(time.time() * 1000),
        },
        "timeframes": {
            "1h": {
                "status": "ok", "direction": direction, "trend_score": score,
                "rsi14": 50,
                "atr14": 2.0, "atr_pct": 1.2,
                "efficiency_ratio_14": er,
                "momentum_pct": {"1bar": 0.2 if bullish else -0.2,
                                 "6bar": 1.2 if bullish else -1.2},
                "dmi_adx14": {
                    "adx": 27, "plus_di": 26 if bullish else 11,
                    "minus_di": 11 if bullish else 26,
                },
                "macd_12_26_9": {
                    "line": 1.0 if bullish else -1.0,
                    "signal": 0.5 if bullish else -0.5,
                    "histogram": 1.0 if bullish else -1.0,
                    "histogram_previous": 0.5 if bullish else -0.5,
                },
                "structure": {
                    "range_low": 90, "range_high": 110,
                    "swing": {
                        "status": "ok",
                        "trend_state": "higher_highs_higher_lows" if bullish else "lower_highs_lower_lows",
                        "latest_swing_high": 110,
                        "latest_swing_low": 90,
                        "swing_high_age_bars": 4,
                        "swing_low_age_bars": 4,
                        "distance_to_swing_high_atr": 0.5,
                        "distance_to_swing_low_atr": 0.5,
                        "buy_swing_valid": bullish,
                        "sell_swing_valid": not bullish,
                    },
                },
            },
            "4h": {"status": "ok", "direction": direction, "trend_score": score},
            # Engine 2 must ignore these entirely; Engine 3 owns entry timing.
            "15m": {"status": "broken", "direction": "opposite"},
            "30m": {"status": "broken", "direction": "opposite"},
        },
        "technical_rating": {"ratings": {"1h": "BULLISH" if bullish else "BEARISH",
                                         "4h": "BULLISH" if bullish else "BEARISH"}},
    }


def context(assets, direction="bullish"):
    return {
        "schema_version": "test.engine1",
        "generated_at": "test",
        "btc": {"daily_trend": {
            "status": "ok", "direction": direction, "trend_stage": "developing",
            "last_closed_candle_time": int(time.time() * 1000),
            "range_like": False, "late_or_extended": False,
        }},
        "assets": assets,
    }


class Engine2DiscoveryTests(unittest.TestCase):
    def test_bullish_discovery_requires_hourly_demand_zone_and_turn_up(self):
        item = _asset_score(candidate(direction="bullish"), 1_000_000)
        self.assertTrue(item["eligible"], item["rejection_reasons"])
        self.assertEqual(item["discovery_setup"]["zone"]["location"], "1h_demand_support")
        self.assertTrue(item["discovery_setup"]["correction_end_trigger"]["qualified"])

    def test_bearish_discovery_requires_hourly_supply_zone_and_turn_down(self):
        item = _asset_score(candidate(direction="bearish"), 1_000_000)
        self.assertTrue(item["eligible"], item["rejection_reasons"])
        self.assertEqual(item["discovery_setup"]["zone"]["location"], "1h_supply_resistance")
        self.assertTrue(item["discovery_setup"]["correction_end_trigger"]["qualified"])

    def test_fifteen_and_thirty_minute_data_do_not_affect_discovery(self):
        asset = candidate()
        first = _asset_score(asset, 1_000_000)
        asset["timeframes"].pop("15m")
        asset["timeframes"].pop("30m")
        second = _asset_score(asset, 1_000_000)
        self.assertEqual(first["eligible"], second["eligible"])
        self.assertEqual(first["score"], second["score"])

    def test_adx_er_quality_cannot_admit_asset_without_hourly_zone(self):
        asset = candidate(er=0.99)
        asset["timeframes"]["1h"]["structure"]["swing"]["buy_swing_valid"] = False
        item = _asset_score(asset, 1_000_000)
        self.assertFalse(item["eligible"])
        self.assertIn("no_confirmed_1h_countertrend_zone", item["rejection_reasons"])

    def test_adx_er_and_smoothness_rank_only_already_eligible_assets(self):
        good = candidate("PF_GOODUSD", er=0.85)
        noisy = candidate("PF_NOISYUSD", er=0.25)
        good_item = _asset_score(good, 1_000_000)
        noisy_item = _asset_score(noisy, 1_000_000)
        self.assertTrue(good_item["eligible"])
        self.assertTrue(noisy_item["eligible"])
        self.assertGreater(good_item["trend_quality"]["score"], noisy_item["trend_quality"]["score"])

    def test_four_hour_mismatch_rejects_candidate(self):
        asset = candidate()
        asset["timeframes"]["4h"]["direction"] = "bearish"
        item = _asset_score(asset, 1_000_000)
        self.assertFalse(item["eligible"])
        self.assertIn("4h_does_not_confirm_1h_direction", item["rejection_reasons"])

    def test_missing_hourly_reversal_rejects_candidate(self):
        asset = candidate()
        asset["timeframes"]["1h"]["macd_12_26_9"]["histogram_previous"] = 2.0
        item = _asset_score(asset, 1_000_000)
        self.assertFalse(item["eligible"])
        self.assertIn("1h_correction_end_trigger_not_confirmed", item["rejection_reasons"])

    def test_rsi_signal_line_cross_can_confirm_hourly_correction_turn(self):
        asset = candidate()
        h1 = asset["timeframes"]["1h"]
        h1["macd_12_26_9"]["histogram_previous"] = 2.0
        h1.update({"rsi14": 54, "rsi14_previous": 48,
                   "rsi_signal": 51, "rsi_signal_previous": 50})
        item = _asset_score(asset, 1_000_000)
        self.assertTrue(item["eligible"], item["rejection_reasons"])
        self.assertTrue(item["discovery_setup"]["correction_end_trigger"]["rsi_signal_cross"])

    def test_btc_permission_gate_controls_direction(self):
        assets = {"PF_BUYUSD": candidate("PF_BUYUSD", "bullish"),
                  "PF_SELLUSD": candidate("PF_SELLUSD", "bearish")}
        result = TrendIntelligenceEngine().run(context(assets, "bearish"))
        self.assertEqual(result["handoff_to_engine3"]["candidate_symbols"], ["PF_SELLUSD"])

    def test_output_is_capped_at_twenty_and_preserves_engine3_handoff(self):
        assets = {f"PF_{i:02d}USD": candidate(f"PF_{i:02d}USD") for i in range(25)}
        result = TrendIntelligenceEngine().run(context(assets))
        self.assertEqual(result["selected_count"], 20)
        self.assertEqual(len(result["selected_top_20"]), 20)
        self.assertEqual(result["handoff_to_engine3"]["candidate_symbols"],
                         [x["symbol"] for x in result["selected_top_20"]])
        self.assertEqual(result["selected_top_20"][0]["rank"], 1)

    def test_6h_quality_source_is_explicit_about_hourly_proxy(self):
        asset = candidate()
        asset["timeframes"]["1h"].pop("efficiency_ratio_14")
        item = _asset_score(asset, 1_000_000)
        self.assertEqual(item["trend_quality"]["6h"]["source"], "derived_1h_six_bar_proxy")
        self.assertEqual(item["trend_quality"]["1h"]["source"],
                         "derived_from_1h_six_bar_return_and_atr")

    def test_engine2_policy_reserves_fifteen_minute_for_engine3(self):
        result = TrendIntelligenceEngine().run(context({"PF_TESTUSD": candidate()}))
        self.assertEqual(result["selection_policy"]["timeframe_15m_policy"],
                         "not_read_by_engine2_discovery_or_ranking; reserved for engine3 entry timing")


if __name__ == "__main__":
    unittest.main()
