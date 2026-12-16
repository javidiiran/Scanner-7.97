import unittest
from datetime import datetime, timedelta, timezone
from nexus.engine2 import TrendIntelligenceEngine, _asset_score


def candidate(symbol="PF_TESTUSD", direction="bullish", score=None, volume=1_000_000):
    if score is None:
        score = 50 if direction == "bullish" else -50
    return {
        "symbol": symbol, "data_status": "ok", "last_price": 95.0 if direction == "bullish" else 105.0,
        "daily_trend": {
            "status": "ok", "direction": direction, "trend_stage": "persistent",
            "adx14": 30, "plus_di14": 28 if direction == "bullish" else 12,
            "minus_di14": 12 if direction == "bullish" else 28,
            "efficiency_ratio_7d": 0.55, "efficiency_ratio_14d": 0.48,
            "directional_consistency_7d": 0.85, "return_3d_pct": 3, "return_5d_pct": 5,
            "return_7d_pct": 7, "atr_pct": 2.5, "extension_from_ema20_atr": 0.8,
            "range_like": False, "late_or_extended": False,
        },
        "timeframes": {
            "1h": {
                "status": "ok", "direction": direction, "trend_score": score,
                "rsi14": 55 if direction == "bullish" else 45,
                "macd_12_26_9": {
                    "histogram": 2 if direction == "bullish" else -2,
                    "histogram_previous": 1 if direction == "bullish" else -1,
                },
                "structure": {
                    "range_low": 90, "range_high": 110,
                    "breakout": "up" if direction == "bullish" else "down",
                    "swing": {
                        "status": "ok",
                        "trend_state": "higher_highs_higher_lows" if direction == "bullish" else "lower_highs_lower_lows",
                        "latest_swing_high": 110, "latest_swing_low": 90,
                        "swing_high_age_bars": 4, "swing_low_age_bars": 4,
                        "distance_to_swing_high_atr": 0.5, "distance_to_swing_low_atr": 0.5,
                        "buy_swing_valid": direction == "bullish",
                        "sell_swing_valid": direction == "bearish",
                    },
                    "swing": {
                        "status": "ok",
                        "trend_state": "higher_highs_higher_lows" if direction == "bullish" else "lower_highs_lower_lows",
                        "latest_swing_high": 110, "latest_swing_low": 90,
                        "swing_high_age_bars": 4, "swing_low_age_bars": 4,
                        "distance_to_swing_high_atr": 1.0, "distance_to_swing_low_atr": 0.5,
                        "buy_swing_valid": direction == "bullish",
                        "sell_swing_valid": direction == "bearish",
                    },
                },
            },
            "4h": {"status": "ok", "direction": direction, "trend_score": 70},
            "15m": {
                "status": "ok", "atr14": 1.0,
                "macd_12_26_9": {"histogram": 1.0 if direction == "bullish" else -1.0,
                                  "histogram_previous": 0.5 if direction == "bullish" else -0.5},
                "sqzmom_20": {"histogram": 2.0 if direction == "bullish" else -2.0,
                              "histogram_previous": 1.0 if direction == "bullish" else -1.0},
                "volume": {"volume_ratio": 1.4, "obv_slope_20": 0.2 if direction == "bullish" else -0.2},
                "swing_trigger": {
                    "qualified": True, "ready": True,
                    "pivot_type": "low" if direction == "bullish" else "high",
                    "pivot_price": 94.5 if direction == "bullish" else 105.5,
                    "pivot_age_bars": 4, "pivot_age_minutes": 60,
                    "pivot_shape": "higher_low" if direction == "bullish" else "lower_high",
                    "distance_to_pivot_atr": 0.5,
                    "momentum_confirmation_count": 3,
                    "trigger_confirmation_count": 3,
                    "smc_break": {"confirmed": False, "side": direction},
                    "momentum_confirmations": {
                        "macd_histogram_turning_toward_trend": True,
                        "sqzmom_turning_toward_trend": True,
                        "volume_and_obv_confirming": True,
                    },
                },
            },
        },
        "derivatives": {"quote_volume_24h": volume},
        "relative_strength_vs_btc": {"momentum_24h_difference_pct": 1.0},
    }


def context(assets, direction="bullish", stage="early", confidence=82, h4_direction=None):
    h4_direction = h4_direction or direction
    now = datetime.now(timezone.utc)
    h1_time = int((now - timedelta(minutes=30)).timestamp() * 1000)
    h4_time = int((now - timedelta(hours=2)).timestamp() * 1000)
    return {
        "schema_version": "test", "generated_at": "2026-12-15T00:00:00+00:00",
        "assets": assets,
        "market": {"market_state": "range", "bullish_pct": 2, "bearish_pct": 98},
        "btc": {
            "daily_trend": {
                "status": "ok", "direction": direction,
                "last_closed_candle_time": int(__import__("time").time() * 1000) - 24 * 3600 * 1000,
                "trend_stage": {"early": "developing", "middle": "persistent",
                                "late": "late_or_extended", "range": "range_or_choppy",
                                "transition": "unknown", "unknown": "unknown"}.get(stage, stage),
                "range_like": stage == "range",
                "late_or_extended": stage == "late",
            },
            "regime_analysis": {
            "status": "ok", "mode": "directional_scan_gate",
            "timeframes": {
                "1h": {"status": "ok", "direction": direction, "stage": stage,
                       "stage_fa": "ابتدای روند" if stage == "early" else stage,
                       "confidence": confidence, "last_closed_candle_time": h1_time},
                "4h": {"status": "ok", "direction": h4_direction, "stage": "middle",
                       "last_closed_candle_time": h4_time},
            },
        }},
    }


class EngineTwoTests(unittest.TestCase):
    def test_duplicate_source_keys_are_preserved_as_independent_rows(self):
        assets = {}
        for index in range(15):
            symbol = f"PF_COIN{index:02d}USD"
            rank_strength = 100 - index if index < 5 else 30 + index
            assets[f"daily_basket_{index}"] = candidate(symbol, "bullish", rank_strength)
        for index in range(5):
            assets[f"weekly_basket_alias_{index}"] = candidate(
                f"PF_COIN{index:02d}USD", "bullish", 100 - index, volume=2_000_000
            )
        result = TrendIntelligenceEngine().run(context(assets, "bullish"))
        selected_symbols = [x["symbol"] for x in result["selected_top_20"]]
        self.assertEqual(len(selected_symbols), 20)
        self.assertEqual(result["eligible_count"], 20)
        self.assertLess(len(set(selected_symbols)), len(selected_symbols))
        duplicate_rows = [x for x in result["selected_top_20"]
                          if x["symbol"] == "PF_COIN00USD"]
        self.assertEqual(len(duplicate_rows), 2)
        self.assertEqual(
            {x["source_key"] for x in duplicate_rows},
            {"daily_basket_0", "weekly_basket_alias_0"},
        )
        self.assertTrue(all(x["eligible"] for x in result["selected_top_20"]))

    def test_btc_early_bullish_opens_only_buy_direction_scan(self):
        assets = {
            "PF_BULLUSD": candidate("PF_BULLUSD", "bullish", 45),
            "PF_BEARUSD": candidate("PF_BEARUSD", "bearish", -45),
        }
        result = TrendIntelligenceEngine().run(context(assets, "bullish"))
        self.assertTrue(result["btc_gate"]["active"])
        self.assertEqual(result["btc_gate"]["direction"], "bullish")
        self.assertEqual([x["symbol"] for x in result["selected_top_20"]], ["PF_BULLUSD"])
        by_symbol = {x["symbol"]: x for x in result["all_asset_evaluations"]}
        self.assertEqual(by_symbol["PF_BEARUSD"]["evaluation_status"], "not_scored")
        self.assertIn("asset_direction_does_not_match_btc", by_symbol["PF_BEARUSD"]["rejection_reasons"])

    def test_btc_early_bearish_opens_only_sell_direction_scan(self):
        assets = {
            "PF_BEARUSD": candidate("PF_BEARUSD", "bearish", -45),
            "PF_BULLUSD": candidate("PF_BULLUSD", "bullish", 45),
        }
        result = TrendIntelligenceEngine().run(context(assets, "bearish"))
        self.assertTrue(result["btc_gate"]["active"])
        self.assertEqual(result["btc_gate"]["direction"], "bearish")
        self.assertEqual([x["symbol"] for x in result["selected_top_20"]], ["PF_BEARUSD"])

    def test_btc_middle_phase_opens_scan_in_its_direction(self):
        assets = {
            "PF_BULLUSD": candidate("PF_BULLUSD", "bullish", 45),
            "PF_BEARUSD": candidate("PF_BEARUSD", "bearish", -45),
        }
        result = TrendIntelligenceEngine().run(context(assets, "bullish", "middle", 82))
        self.assertTrue(result["btc_gate"]["active"])
        self.assertEqual(result["btc_gate"]["direction"], "bullish")
        self.assertEqual([x["symbol"] for x in result["selected_top_20"]], ["PF_BULLUSD"])

    def test_btc_range_and_late_close_initial_scan(self):
        assets = {"PF_BULLUSD": candidate("PF_BULLUSD", "bullish", 45)}
        for stage in ("late", "range"):
            result = TrendIntelligenceEngine().run(context(assets, "bullish", stage))
            self.assertFalse(result["btc_gate"]["active"], stage)
            self.assertEqual(result["selected_top_20"], [], stage)
            self.assertTrue(any(x in result["btc_gate"]["rejection_reasons"] for x in ("btc_daily_trend_is_late", "btc_daily_is_neutral_or_range")))

    def test_daily_neutral_closes_gate_even_if_intraday_frames_are_directional(self):
        ctx = context({"PF_BULLUSD": candidate()}, "bullish", "early")
        ctx["btc"]["daily_trend"]["direction"] = "neutral"
        ctx["btc"]["daily_trend"]["trend_stage"] = "neutral"
        result = TrendIntelligenceEngine().run(ctx)
        self.assertFalse(result["btc_gate"]["active"])
        self.assertEqual(result["selected_top_20"], [])

    def test_intraday_late_or_range_does_not_override_valid_daily_btc_gate(self):
        ctx = context({"PF_BULLUSD": candidate()}, "bullish", "early")
        ctx["btc"]["regime_analysis"]["timeframes"]["1h"]["stage"] = "late"
        ctx["btc"]["regime_analysis"]["timeframes"]["4h"]["direction"] = "bearish"
        result = TrendIntelligenceEngine().run(ctx)
        self.assertTrue(result["btc_gate"]["active"])
        self.assertEqual(result["btc_gate"]["direction"], "bullish")
        self.assertEqual(result["selected_top_20"][0]["direction"], "bullish")

    def test_btc_transition_phase_closes_directional_scan_gate(self):
        result = TrendIntelligenceEngine().run(
            context({"PF_BULLUSD": candidate()}, "bullish", "transition", 42.0)
        )
        self.assertFalse(result["btc_gate"]["active"])
        self.assertIn("btc_daily_trend_stage_unavailable", result["btc_gate"]["rejection_reasons"])
        self.assertEqual(result["selected_top_20"], [])

    def test_unknown_btc_phase_is_treated_as_unavailable(self):
        result = TrendIntelligenceEngine().run(
            context({"PF_BULLUSD": candidate()}, "bullish", "unknown", 80.0)
        )
        self.assertFalse(result["btc_gate"]["active"])
        self.assertIn("btc_daily_trend_stage_unavailable", result["btc_gate"]["rejection_reasons"])

    def test_btc_4h_direction_is_not_a_scan_permission_gate(self):
        result = TrendIntelligenceEngine().run(
            context({"PF_BULLUSD": candidate()}, "bullish", "early", 90, "bearish")
        )
        self.assertTrue(result["btc_gate"]["active"])
        self.assertEqual(result["btc_gate"]["direction"], "bullish")
        self.assertEqual(result["selected_top_20"][0]["direction"], "bullish")

    def test_stale_btc_regime_data_closes_gate(self):
        ctx = context({"PF_BULLUSD": candidate()}, "bullish", "early")
        old = int((datetime.now(timezone.utc) - timedelta(hours=72)).timestamp() * 1000)
        ctx["btc"]["daily_trend"]["last_closed_candle_time"] = old
        result = TrendIntelligenceEngine().run(ctx)
        self.assertFalse(result["btc_gate"]["active"])
        self.assertIn("btc_daily_data_stale", result["btc_gate"]["rejection_reasons"])

    def test_btc_low_confidence_does_not_close_a_valid_directional_gate(self):
        result = TrendIntelligenceEngine().run(
            context({"PF_BULLUSD": candidate()}, "bullish", "middle", 58.0)
        )
        self.assertTrue(result["btc_gate"]["active"])
        self.assertEqual(result["btc_gate"]["direction"], "bullish")

    def test_selects_at_most_twenty_and_ranks_only_aligned_eligible_assets(self):
        assets = {f"PF_{i}USD": candidate(f"PF_{i}USD", "bullish", 40 + (i % 20))
                  for i in range(24)}
        result = TrendIntelligenceEngine().run(context(assets, "bullish"))
        self.assertEqual(result["universe_count"], 24)
        self.assertEqual(result["selected_count"], 20)
        self.assertEqual(len(result["selected_top_20"]), 20)
        self.assertTrue(all(x["direction"] == "bullish" for x in result["selected_top_20"]))

    def test_asset_daily_direction_must_not_conflict_with_hourly(self):
        asset = candidate()
        asset["timeframes"]["1h"]["direction"] = "bearish"
        result = _asset_score(asset, 1_000_000)
        self.assertFalse(result["eligible"])

    def test_daily_range_reduces_ranking_but_late_extension_is_rejected(self):
        baseline = _asset_score(candidate(), 1_000_000)
        ranged = candidate()
        ranged["daily_trend"]["range_like"] = True
        ranged_result = _asset_score(ranged, 1_000_000)
        self.assertTrue(ranged_result["eligible"])
        self.assertLess(ranged_result["components"]["daily_adx_er_and_directional_movement_35pct"],
                        baseline["components"]["daily_adx_er_and_directional_movement_35pct"])
        exhausted = candidate()
        exhausted["daily_trend"]["late_or_extended"] = True
        self.assertFalse(_asset_score(exhausted, 1_000_000)["eligible"])

    def test_asset_allows_early_or_exceptionally_healthy_persistent_mid_trend(self):
        early = _asset_score(candidate(score=45), 1_000_000)
        healthy_mid = _asset_score(candidate(score=75), 1_000_000)
        weak = _asset_score(candidate(score=15), 1_000_000)
        self.assertTrue(early["eligible"])
        self.assertEqual(early["phase"], "swing_low_pullback")
        self.assertTrue(healthy_mid["eligible"])
        self.assertEqual(healthy_mid["phase"], "swing_low_pullback")
        self.assertIn("confirmed_15m_swing_location_qualified", healthy_mid["evidence"])
        self.assertTrue(weak["eligible"])
        self.assertTrue(weak["swing_setup"]["qualified"])

    def test_1h_direction_requires_matching_4h_confirmation(self):
        aligned = _asset_score(candidate(), 1_000_000)
        neutral = candidate()
        neutral["timeframes"]["4h"]["direction"] = "neutral"
        neutral_result = _asset_score(neutral, 1_000_000)
        self.assertTrue(aligned["eligible"])
        self.assertEqual(aligned["components"]["1h_4h_trend_alignment_5pct"], 4.0)
        self.assertFalse(neutral_result["eligible"])
        self.assertIn("4h_confirmation_missing_or_conflicting", neutral_result["rejection_reasons"])

    def test_30m_swing_can_qualify_when_15m_is_weaker(self):
        asset = candidate()
        asset["timeframes"]["15m"]["swing_trigger"]["ready"] = False
        asset["timeframes"]["15m"]["swing_trigger"]["trigger_confirmation_count"] = 1
        asset["timeframes"]["30m"] = {
            "status": "ok", "atr14": 2.0,
            "macd_12_26_9": {"histogram": 1.0, "histogram_previous": 0.5},
            "sqzmom_20": {"histogram": 0.8},
            "volume": {"volume_ratio": 1.4},
            "swing_trigger": {
                "qualified": True, "ready": True, "pivot_type": "low",
                "pivot_price": 93.0, "pivot_age_bars": 2, "pivot_age_minutes": 60,
                "pivot_shape": "higher_low", "distance_to_pivot_atr": 0.3,
                "momentum_confirmation_count": 3, "trigger_confirmation_count": 4,
                "smc_break": {"confirmed": True, "side": "bullish"},
                "momentum_confirmations": {"macd_histogram_turning_toward_trend": True},
            },
        }
        result = _asset_score(asset, 1_000_000)
        self.assertTrue(result["eligible"], result["rejection_reasons"])
        self.assertEqual(result["entry_setup"]["pivot_timeframe"], "30m")
        self.assertEqual(result["swing_setup"]["pivot_timeframe"], "30m")
        self.assertAlmostEqual(result["swing_setup"]["allowed_price_box_low"], 93.0)
        self.assertAlmostEqual(result["swing_setup"]["allowed_price_box_high"], 96.0)

    def test_hourly_direction_is_primary_and_four_hour_must_confirm(self):
        asset = candidate()
        asset["daily_trend"]["direction"] = "bearish"
        result = _asset_score(asset, 1_000_000)
        self.assertEqual(result["direction"], "bullish")
        self.assertTrue(result["eligible"], result["rejection_reasons"])
        asset["timeframes"]["4h"]["direction"] = "neutral"
        blocked = _asset_score(asset, 1_000_000)
        self.assertFalse(blocked["eligible"])
        self.assertIn("4h_confirmation_missing_or_conflicting", blocked["rejection_reasons"])

    def test_smc_break_adds_trigger_score_without_becoming_a_hard_gate(self):
        plain = candidate()
        with_smc = candidate()
        with_smc["timeframes"]["15m"]["swing_trigger"]["smc_break"] = {
            "confirmed": True, "side": "bullish", "break_level": 110.0,
            "displacement_atr": 0.6,
        }
        with_smc["timeframes"]["15m"]["swing_trigger"]["trigger_confirmation_count"] = 4
        plain_result = _asset_score(plain, 1_000_000)
        smc_result = _asset_score(with_smc, 1_000_000)
        self.assertTrue(plain_result["eligible"])
        self.assertTrue(smc_result["eligible"])
        self.assertTrue(smc_result["entry_setup"]["smc_break_confirmed"])
        self.assertGreater(smc_result["score"], plain_result["score"])

    def test_hourly_pullback_reversal_near_favourable_range_edge_is_eligible(self):
        asset = candidate(score=45)
        asset["last_price"] = 92.0
        asset["timeframes"]["1h"]["structure"]["breakout"] = "none"
        result = _asset_score(asset, 1_000_000)
        self.assertTrue(result["eligible"], result["rejection_reasons"])
        self.assertEqual(result["entry_setup"]["type"],
                         "confirmed_swing_low_pullback")
        self.assertTrue(result["components"]["hourly_pullback_reversal_ready"])

    def test_swing_setup_exposes_directional_1_5_atr_price_box(self):
        buy = candidate(direction="bullish")
        buy["last_price"] = 92.0
        buy["timeframes"]["1h"]["atr14"] = 2.0
        buy_result = _asset_score(buy, 1_000_000)
        self.assertTrue(buy_result["eligible"], buy_result["rejection_reasons"])
        self.assertEqual(buy_result["swing_setup"]["allowed_price_box_low"], 94.5)
        self.assertEqual(buy_result["swing_setup"]["allowed_price_box_high"], 96.0)
        self.assertEqual(buy_result["swing_setup"]["price_box_atr_timeframe"], "15m")

        sell = candidate(direction="bearish")
        sell["last_price"] = 108.0
        sell["timeframes"]["1h"]["atr14"] = 2.0
        sell_result = _asset_score(sell, 1_000_000)
        self.assertTrue(sell_result["eligible"], sell_result["rejection_reasons"])
        self.assertEqual(sell_result["swing_setup"]["allowed_price_box_low"], 104.0)
        self.assertEqual(sell_result["swing_setup"]["allowed_price_box_high"], 105.5)
        self.assertEqual(sell_result["swing_setup"]["price_box_atr_timeframe"], "15m")

    def test_early_fresh_reversal_can_qualify_with_low_seven_day_persistence(self):
        asset = candidate(score=45)
        asset["last_price"] = 92.0
        asset["daily_trend"]["directional_consistency_7d"] = 0.35
        asset["timeframes"]["1h"]["structure"]["breakout"] = "none"
        result = _asset_score(asset, 1_000_000)
        self.assertTrue(result["eligible"], result["rejection_reasons"])
        self.assertEqual(result["entry_setup"]["type"],
                         "confirmed_swing_low_pullback")
        self.assertLess(result["components"]["daily_persistence_points"], 1.0)

    def test_daily_adx_er_twenty_five_point_block_is_zero_when_di_opposes_signal(self):
        asset = candidate(direction="bullish")
        asset["daily_trend"]["plus_di14"] = 10
        asset["daily_trend"]["minus_di14"] = 30
        result = _asset_score(asset, 1_000_000)
        self.assertEqual(result["components"]["daily_adx_er_and_directional_movement_25pct"], 0)
        self.assertEqual(result["components"]["daily_direction_factor"], 0)

    def test_daily_directional_momentum_is_capped_at_thirty_five_points(self):
        asset = candidate()
        asset["daily_trend"].update({
            "adx14": 100, "efficiency_ratio_7d": 1.0, "efficiency_ratio_14d": 1.0,
            "directional_consistency_7d": 1.0,
            "return_3d_pct": 100, "return_5d_pct": 100, "return_7d_pct": 100,
        })
        result = _asset_score(asset, 1_000_000)
        self.assertEqual(result["components"]["daily_adx_er_and_directional_movement_35pct"], 35.0)

    def test_persistence_and_extension_are_scored_not_hard_gates(self):
        weak_persistence = candidate(score=75)
        weak_persistence["daily_trend"]["directional_consistency_7d"] = 0.50
        self.assertTrue(_asset_score(weak_persistence, 1_000_000)["eligible"])
        extended = candidate(score=88)
        extended["daily_trend"]["extension_from_ema20_atr"] = 2.5
        result = _asset_score(extended, 1_000_000)
        self.assertTrue(result["eligible"])

    def test_daily_momentum_bonus_only_rewards_returns_aligned_with_candidate_direction(self):
        bullish = candidate(direction="bullish")
        bearish = candidate(direction="bearish")
        bearish["daily_trend"].update({
            "return_3d_pct": -3, "return_5d_pct": -5, "return_7d_pct": -7,
        })
        bullish_result = _asset_score(bullish, 1_000_000)
        bearish_result = _asset_score(bearish, 1_000_000)
        self.assertGreater(bullish_result["components"]["daily_directional_momentum"], 0)
        self.assertGreater(bearish_result["components"]["daily_directional_momentum"], 0)

        bullish["daily_trend"].update({
            "return_3d_pct": -8, "return_5d_pct": -14, "return_7d_pct": -20,
        })
        countertrend_result = _asset_score(bullish, 1_000_000)
        self.assertEqual(countertrend_result["components"]["daily_directional_movement_points"], 0)
        self.assertEqual(countertrend_result["components"]["daily_directional_momentum"],
                         countertrend_result["components"]["daily_adx_er_and_directional_movement_25pct"])

    def test_tradingview_ratings_add_weighted_confluence_without_becoming_a_gate(self):
        aligned = candidate()
        aligned["technical_rating"] = {
            "status": "ok",
            "ratings": {"1h": "BULLISH", "4h": "BULLISH", "1d": "BULLISH"},
        }
        opposed = candidate()
        opposed["technical_rating"] = {
            "status": "ok",
            "ratings": {"1h": "BEARISH", "4h": "BEARISH", "1d": "BEARISH"},
        }
        aligned_result = _asset_score(aligned, 1_000_000)
        opposed_result = _asset_score(opposed, 1_000_000)
        self.assertTrue(aligned_result["eligible"])
        self.assertTrue(opposed_result["eligible"])
        self.assertEqual(aligned_result["components"]["technical_rating_confluence"], 5.0)
        self.assertEqual(opposed_result["components"]["technical_rating_confluence"], 0.0)
        self.assertAlmostEqual(aligned_result["score"] - opposed_result["score"], 5.0)

    def test_missing_tradingview_ratings_receive_neutral_credit(self):
        result = _asset_score(candidate(), 1_000_000)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["components"]["technical_rating_confluence"], 2.5)

    def test_all_six_recommend_all_values_are_carried_without_changing_score_weights(self):
        asset = candidate()
        asset["technical_rating"] = {"ratings": {
            "5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
            "1h": "BULLISH", "4h": "BULLISH", "1d": "BEARISH",
        }}
        result = _asset_score(asset, 1_000_000)
        self.assertEqual(result["technical_rating"], {
            "5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
            "1h": "BULLISH", "4h": "BULLISH", "1d": "BEARISH",
        })
        self.assertEqual(result["components"]["technical_rating_confluence"], 3.5)

    def test_sell_candidate_below_swing_range_is_rejected_even_if_within_old_1_5_atr_box(self):
        asset = candidate(direction="bearish")
        asset["last_price"] = 177.30
        asset["timeframes"]["1h"]["structure"]["range_low"] = 176.0
        asset["timeframes"]["1h"]["structure"]["range_high"] = 184.0
        asset["timeframes"]["1h"]["structure"]["swing"]["latest_swing_high"] = 179.36
        asset["timeframes"]["1h"]["structure"]["swing"]["latest_swing_low"] = 178.11
        asset["timeframes"]["1h"]["structure"]["swing"]["swing_high_age_bars"] = 4
        asset["timeframes"]["1h"]["structure"]["swing"]["distance_to_swing_high_atr"] = 1.24
        asset["timeframes"]["15m"]["swing_trigger"]["qualified"] = False
        result = _asset_score(asset, 1_000_000)
        self.assertFalse(result["eligible"])
        self.assertIn("15m_or_30m_confirmed_swing_pivot_not_found_or_out_of_zone", result["rejection_reasons"])

    def test_buy_candidate_in_upper_half_of_range_is_rejected(self):
        asset = candidate(direction="bullish")
        asset["last_price"] = 106.0
        asset["timeframes"]["15m"]["swing_trigger"]["qualified"] = False
        result = _asset_score(asset, 1_000_000)
        self.assertFalse(result["eligible"])
        self.assertIn("15m_or_30m_confirmed_swing_pivot_not_found_or_out_of_zone", result["rejection_reasons"])

    def test_sell_candidate_in_lower_half_of_range_is_rejected(self):
        asset = candidate(direction="bearish")
        asset["last_price"] = 94.0
        asset["timeframes"]["15m"]["swing_trigger"]["qualified"] = False
        result = _asset_score(asset, 1_000_000)
        self.assertFalse(result["eligible"])
        self.assertIn("15m_or_30m_confirmed_swing_pivot_not_found_or_out_of_zone", result["rejection_reasons"])

    def test_missing_15m_swing_trigger_is_not_silently_replaced_by_hourly_pivot(self):
        asset = candidate()
        asset["timeframes"]["15m"]["swing_trigger"]["qualified"] = False
        result = _asset_score(asset, 1_000_000)
        self.assertFalse(result["eligible"])
        self.assertIn("15m_or_30m_confirmed_swing_pivot_not_found_or_out_of_zone", result["rejection_reasons"])

    def test_15m_trigger_ready_is_ranked_separately_from_candidate_discovery(self):
        asset = candidate()
        asset["timeframes"]["15m"]["swing_trigger"]["ready"] = False
        asset["timeframes"]["15m"]["swing_trigger"]["momentum_confirmation_count"] = 1
        result = _asset_score(asset, 1_000_000)
        self.assertTrue(result["eligible"], result["rejection_reasons"])
        self.assertFalse(result["entry_setup"]["ready"])
        self.assertTrue(result["entry_setup"]["watchlist_only_until_trigger"])

    def test_candidate_without_price_is_rejected(self):
        asset = candidate()
        asset["last_price"] = None
        result = _asset_score(asset, 1_000_000)
        self.assertFalse(result["eligible"])
        self.assertIn("live_proposal_price_unavailable", result["rejection_reasons"])


if __name__ == "__main__":
    unittest.main()
