import time
import unittest
from unittest.mock import patch

from nexus.engine2 import (TrendIntelligenceEngine, _asset_score, _e2_atr, _e2_dmi_adx,
                           _e2_efficiency_ratio, _e2_macd, _e2_rsi, _hourly_candles, _hourly_reversal,
                           _confirmed_correction_swing, PIVOT_ZONE_TOLERANCE_ATR)


def raw_hourly(direction):
    rows = [
        {"time": i * 3_600_000, "open": 100.0, "high": 100.2,
         "low": 99.8, "close": 100.0, "volume": 100.0}
        for i in range(240)
    ]

    def put(i, open_price, close, high, low):
        # Keep synthetic OHLCV bars internally valid so the production
        # validator does not discard the final correction/confirmation window.
        high = max(high, open_price, close)
        low = min(low, open_price, close)
        rows[i] = {"time": i * 3_600_000, "open": open_price,
                   "high": high, "low": low, "close": close, "volume": 120.0 + i}

    if direction == "bullish":
        # Demand base, bullish displacement, multi-hour pullback, then closed 1h reversal.
        put(220, 101.4, 101.0, 101.6, 100.5)
        sequence = [
            (100.9, 101.2, 101.4, 100.7),
            (101.2, 102.4, 102.6, 101.0),
            (102.4, 103.4, 103.6, 102.2),
            (103.4, 103.0, 103.5, 102.8),
            (103.0, 102.7, 103.2, 102.5),
            (102.7, 102.4, 102.9, 102.2),
            (102.4, 102.1, 102.6, 101.9),
            (102.1, 101.8, 102.3, 101.6),
            (101.8, 102.0, 102.2, 101.7),
            (102.0, 102.2, 102.3, 101.9),
            (102.2, 102.1, 102.3, 101.9),
            (102.1, 102.0, 102.2, 101.8),
            (102.0, 101.9, 102.1, 101.7),
            (101.9, 101.8, 102.0, 101.6),
            (101.8, 101.7, 101.9, 101.55),
            (101.7, 101.65, 101.8, 101.52),
            (101.65, 101.6, 101.75, 101.47),
            (101.6, 101.7, 102.3, 101.55),
            (101.7, 101.8, 102.4, 101.6),
        ]
    else:
        # Supply base, bearish displacement, multi-hour rally, then closed 1h reversal.
        put(220, 98.2, 98.6, 99.5, 98.0)
        sequence = [
            (98.6, 97.8, 98.8, 97.6),
            (97.8, 96.6, 98.0, 96.4),
            (96.6, 95.6, 96.8, 95.4),
            (95.6, 95.9, 96.0, 95.5),
            (95.9, 96.2, 96.3, 95.8),
            (96.2, 96.5, 96.6, 96.1),
            (96.5, 96.8, 96.9, 96.4),
            (96.8, 97.1, 97.2, 96.7),
            (97.1, 97.4, 97.5, 97.0),
            (97.4, 97.7, 97.8, 97.3),
            (97.7, 97.8, 98.0, 97.6),
            (97.8, 98.0, 98.1, 97.7),
            (98.0, 98.05, 98.05, 97.9),
            (98.05, 98.1, 98.1, 98.0),
            (98.1, 98.1, 98.15, 98.05),
            (98.1, 98.15, 98.18, 98.1),
            (98.15, 98.2, 98.2, 98.12),
            (98.1, 98.0, 98.1, 97.6),
            (98.1, 97.9, 98.1, 97.5),
        ]
    for index, values in enumerate(sequence, 221):
        put(index, *values)
    return rows


def candidate(symbol="PF_TESTUSD", direction="bullish", er=0.62, score=70):
    bullish = direction == "bullish"
    candles = raw_hourly(direction)
    live_price = candles[-1]["close"]
    return {
        "symbol": symbol,
        "data_status": "ok",
        "last_price": live_price,
        "last_closed_price": live_price,
        "discovery_1h_candles": candles,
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
                "atr14": 1.0, "atr_pct": 1.2,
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
            "15m": {
                "status": "ok", "direction": direction, "atr14": 1.0,
                "swing_trigger": {
                    "qualified": True, "pivot_type": "low" if bullish else "high",
                    "pivot_price": live_price - 0.4 if bullish else live_price + 0.4,
                    "pivot_age_bars": 3, "pivot_age_minutes": 45,
                    "distance_to_pivot_atr": 0.4,
                    "pivot_shape": "higher_low" if bullish else "lower_high",
                    "trigger_confirmation_count": 2, "momentum_confirmations": {},
                    "smc_break": {"confirmed": False},
                },
            },
            "30m": {
                "status": "ok", "direction": direction, "atr14": 1.0,
                "swing_trigger": {
                    "qualified": True, "pivot_type": "low" if bullish else "high",
                    "pivot_price": live_price - 0.5 if bullish else live_price + 0.5,
                    "pivot_age_bars": 2, "pivot_age_minutes": 60,
                    "distance_to_pivot_atr": 0.5,
                    "pivot_shape": "higher_low" if bullish else "lower_high",
                    "trigger_confirmation_count": 2, "momentum_confirmations": {},
                    "smc_break": {"confirmed": False},
                },
            },
        },
        "technical_rating": {"ratings": {"1h": "BULLISH" if bullish else "BEARISH",
                                         "4h": "BULLISH" if bullish else "BEARISH"}},
    }


def test_hourly_zone(asset, direction):
    """Deterministic active 1h zone around the fixture's confirmed correction pivot."""
    candles = asset.get("discovery_1h_candles") or []
    correction = _confirmed_correction_swing(candles, direction)
    if not correction.get("qualified"):
        return {"qualified": False, "reason": correction.get("reason") or "fixture_correction_not_qualified"}
    level = float(correction["pivot_price"])
    atr = 1.0
    price = float(asset.get("last_price") or asset.get("last_closed_price"))
    bearish = direction == "bearish"
    return {
        "qualified": True, "timeframe": "1h",
        "location": "1h_clustered_resistance" if bearish else "1h_clustered_support",
        "zone_low": level - (0.85 if bearish else 0.10) * atr,
        "zone_high": level + (0.10 if bearish else 0.85) * atr,
        "level": level, "pivot_price": level,
        "pivot_type": "high" if bearish else "low",
        "pivot_shape": correction["type"],
        "age_bars": 4, "age_minutes": 240,
        "distance_atr": (level - price) / atr if bearish else (price - level) / atr,
        "atr": atr, "price": price, "touch_count": 2,
        "average_rejection_atr": 1.2, "zone_strength": 4.2,
        "selection_score": 5.0, "last_pivot_index": len(candles) - 8,
        "reason": None,
        "market_indicators": {
            "donchian_24_position": 0.8 if bearish else 0.2,
            "bollinger_20_2_position": 0.8 if bearish else 0.2,
            "relative_volume_3_vs_previous_20": 1.2,
            "anchored_vwap": level,
            "price_vs_anchored_vwap_atr": 0.2 if bearish else -0.2,
            "volume_profile_poc": level,
            "zone_vs_volume_poc_atr": 0.0,
            "rsi_pivot_divergence": False,
        },
    }


def context(assets, direction="bullish"):
    return {
        "schema_version": "test.engine1",
        "generated_at": "test",
        "as_of_closed_1h_candle_ms": int(time.time() * 1000) - 60_000,
        "btc": {
            "last_closed_1h_candle_ms": int(time.time() * 1000) - 60_000,
            "timeframes": {
                "1h": {"status": "ok", "direction": direction, "trend_score": 70 if direction == "bullish" else -70,
                       "trend_lifecycle_stage": "early", "trend_lifecycle_stage_fa": "ابتدای روند"},
                "4h": {"status": "ok", "direction": direction},
            },
             "daily_trend": {
                "status": "ok", "direction": direction, "trend_stage": "persistent",
                "last_closed_candle_time": int(time.time() * 1000) - 24 * 3600 * 1000,
                "directional_consistency_7d": 0.8, "adx14": 28.0,
                "late_or_extended": False, "range_like": False,
            },
        },
        "assets": assets,
    }


class Engine2DiscoveryTests(unittest.TestCase):
    def test_engine2_indicator_formulas_are_self_contained_and_directionally_consistent(self):
        candles = []
        closes = []
        for index in range(50):
            close = 100.0 + index
            open_price = close - 0.5
            candles.append({
                "time": index * 3_600_000, "open": open_price,
                "high": close + 1.0, "low": open_price - 1.0,
                "close": close, "volume": 100.0,
            })
            closes.append(close)
        self.assertAlmostEqual(_e2_atr(candles, 14), 2.5, places=8)
        dmi = _e2_dmi_adx(candles, 14)
        self.assertGreater(dmi["plus_di"], dmi["minus_di"])
        self.assertGreater(dmi["adx"], 99.0)
        self.assertAlmostEqual(_e2_efficiency_ratio(closes, 14), 1.0, places=8)
        self.assertAlmostEqual(_e2_rsi(closes, 14), 100.0, places=8)
        macd = _e2_macd(closes)
        self.assertGreater(macd["line"], 0.0)
        self.assertLess(abs(macd["histogram"]), 1e-10)

    def test_bullish_discovery_requires_multi_day_1h_support_zone(self):
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            item = _asset_score(candidate(direction="bullish"), 1_000_000)
        self.assertTrue(item["eligible"], item["rejection_reasons"])
        zone = item["discovery_setup"]["zone"]
        self.assertEqual(zone["location"], "1h_clustered_support")
        self.assertEqual(zone["timeframe"], "1h")
        self.assertLess(zone["zone_low"], zone["zone_high"])
        self.assertTrue(item["discovery_setup"]["swing_trigger"]["qualified"])

    def test_bearish_discovery_requires_multi_day_1h_resistance_zone(self):
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            item = _asset_score(candidate(direction="bearish"), 1_000_000)
        self.assertTrue(item["eligible"], item["rejection_reasons"])
        zone = item["discovery_setup"]["zone"]
        self.assertEqual(zone["location"], "1h_clustered_resistance")
        self.assertEqual(zone["timeframe"], "1h")
        self.assertLess(zone["zone_low"], zone["zone_high"])
        self.assertTrue(item["discovery_setup"]["swing_trigger"]["qualified"])

    def test_hourly_continuation_trigger_accepts_two_of_four_confirmations(self):
        for direction in ("bullish", "bearish"):
            asset = candidate(direction=direction)
            bullish = direction == "bullish"
            macd_now = {"histogram": 1.0 if bullish else -1.0}
            macd_prev = {"histogram": 0.0}
            rsi_values = [52.0, 51.0] if bullish else [48.0, 49.0]
            dmi = {"plus_di": 25.0 if bullish else 10.0,
                   "minus_di": 10.0 if bullish else 25.0}
            with patch("nexus.engine2._e2_macd", side_effect=[macd_now, macd_prev]), \
                 patch("nexus.engine2._e2_rsi", side_effect=rsi_values), \
                 patch("nexus.engine2._e2_dmi_adx", return_value=dmi):
                result = _hourly_reversal(asset, direction)
            self.assertTrue(result["qualified"], result)
            self.assertGreaterEqual(result["confirmation_count"], 2)
            self.assertEqual(result["required_confirmation_count"], 2)
            self.assertIn("closed_1h_price_continuation", result["confirmations"])
            self.assertIn("hourly_di_alignment", result["confirmations"])

    def test_zero_continuation_confirmations_do_not_reject_a_valid_zone(self):
        # S/R validity is the Engine 2 gate; momentum evidence is ranking-only.
        asset = candidate(direction="bullish")
        last = asset["discovery_1h_candles"][-1]
        last["open"] = last["close"]  # no directional candle body
        macd_now, macd_prev = {"histogram": 0.0}, {"histogram": 1.0}
        with patch("nexus.engine2._e2_macd", side_effect=[macd_now, macd_prev]), \
             patch("nexus.engine2._e2_rsi", side_effect=[50.0, 50.0]), \
             patch("nexus.engine2._e2_dmi_adx",
                   return_value={"plus_di": 10.0, "minus_di": 20.0}):
            result = _hourly_reversal(asset, "bullish")
        self.assertTrue(result["qualified"], result)
        self.assertFalse(result["continuation_confirmed"])
        self.assertLess(result["confirmation_count"], 2)
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone), \
             patch("nexus.engine2._hourly_reversal", return_value=result):
            item = _asset_score(candidate(direction="bullish"), 1_000_000)
        self.assertTrue(item["eligible"], item["rejection_reasons"])
        self.assertTrue(item["swing_setup"]["qualified"])
        self.assertFalse(item["discovery_setup"]["swing_trigger"]["continuation_confirmed"])

    def test_unconfirmed_or_wrong_side_correction_swing_is_rejected(self):
        asset = candidate(direction="bearish")
        candles = asset["discovery_1h_candles"]
        # Flatten the correction highs: no strict confirmed pivot remains.
        for row in candles[-9:-1]:
            row["high"] = 98.8
        result = _confirmed_correction_swing(candles, "bearish")
        self.assertFalse(result["qualified"])

    def test_hourly_discovery_uses_only_the_latest_contiguous_closed_bar_sequence(self):
        asset = candidate()
        asset["discovery_1h_candles"][-1]["time"] += 2 * 3_600_000
        candles = _hourly_candles(asset)
        self.assertEqual(len(candles), 1)
        self.assertEqual(candles[-1]["time"], asset["discovery_1h_candles"][-1]["time"])

    def test_15m_and_30m_swings_are_secondary_not_primary_admission_gates(self):
        asset = candidate()
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            first = _asset_score(asset, 1_000_000)
            self.assertTrue(first["eligible"], first["rejection_reasons"])
            asset["timeframes"].pop("15m")
            asset["timeframes"].pop("30m")
            second = _asset_score(asset, 1_000_000)
        self.assertTrue(second["eligible"], second["rejection_reasons"])
        self.assertEqual(second["discovery_setup"]["zone"]["timeframe"], "1h")
        self.assertFalse(second["discovery_setup"]["swing_trigger"]["micro_timeframe_confirmation"])

    def test_intraday_swing_gate_does_not_duplicate_engine3_trigger_confirmations(self):
        asset = candidate(direction="bearish")
        asset["timeframes"]["15m"]["swing_trigger"]["pivot_shape"] = "higher_high"
        asset["timeframes"]["30m"]["swing_trigger"]["pivot_shape"] = "higher_high"
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            item = _asset_score(asset, 1_000_000)
            self.assertTrue(item["eligible"], item["rejection_reasons"])

            asset = candidate(direction="bullish")
            asset["timeframes"]["15m"]["swing_trigger"]["trigger_confirmation_count"] = 1
            asset["timeframes"]["30m"]["swing_trigger"]["trigger_confirmation_count"] = 1
            item = _asset_score(asset, 1_000_000)
            self.assertTrue(item["eligible"], item["rejection_reasons"])

    def test_high_adx_er_cannot_admit_asset_without_multi_day_1h_swing_zone(self):
        asset = candidate(er=0.99)
        asset["discovery_1h_candles"] = []
        item = _asset_score(asset, 1_000_000)
        self.assertFalse(item["eligible"])
        self.assertIn("insufficient_multi_day_1h_ohlcv_or_atr",
                      item["discovery_setup"]["zone"]["reason"])

    def test_wrong_pivot_sequence_is_rejected_even_when_zone_is_qualified(self):
        asset = candidate(direction="bearish")
        def wrong_shape(_asset, _direction):
            zone = test_hourly_zone(_asset, _direction)
            zone["pivot_shape"] = "higher_high"
            return zone
        with patch("nexus.engine2._hourly_swing_zone", side_effect=wrong_shape):
            item = _asset_score(asset, 1_000_000)
        self.assertFalse(item["eligible"])
        self.assertIn(
            "hourly_pivot_sequence_not_lower_high_for_sell_or_higher_low_for_buy",
            item["rejection_reasons"],
        )

    def test_pivot_zone_tolerance_is_calibrated(self):
        self.assertEqual(PIVOT_ZONE_TOLERANCE_ATR, 0.20)

    def test_pivot_sequence_at_a_different_price_zone_is_rejected(self):
        asset = candidate(direction="bearish")
        def detached_shape(_asset, _direction):
            zone = test_hourly_zone(_asset, _direction)
            zone["pivot_shape"] = "lower_high"
            zone["pivot_sequence_in_selected_zone"] = False
            return zone
        with patch("nexus.engine2._hourly_swing_zone", side_effect=detached_shape):
            item = _asset_score(asset, 1_000_000)
        self.assertFalse(item["eligible"])
        self.assertFalse(item["discovery_setup"]["zone"]["pivot_sequence_in_selected_zone"])
        self.assertIn(
            "hourly_pivot_sequence_not_lower_high_for_sell_or_higher_low_for_buy",
            item["rejection_reasons"],
        )

    def test_daily_adx_er_is_the_primary_rank_key_after_hard_gates(self):
        strong_daily = candidate("PF_DAILYUSD", "bullish", er=0.85, score=25)
        weak_daily = candidate("PF_SCOREUSD", "bullish", er=0.20, score=99)
        strong_daily["daily_trend"]["adx14"] = 36
        weak_daily["daily_trend"]["adx14"] = 18
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            result = TrendIntelligenceEngine().run(
                context({"PF_DAILYUSD": strong_daily, "PF_SCOREUSD": weak_daily}, "bullish")
            )
        selected = result["selected_top_20"]
        self.assertEqual(selected[0]["symbol"], "PF_DAILYUSD")
        self.assertGreater(
            selected[0]["components"]["daily_adx_er_priority"],
            selected[1]["components"]["daily_adx_er_priority"],
        )

    def test_adx_er_and_smoothness_rank_only_already_eligible_assets(self):
        good = candidate("PF_GOODUSD", er=0.85)
        noisy = candidate("PF_NOISYUSD", er=0.25)
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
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
        self.assertIn("4h_does_not_confirm_btc_daily_direction", item["rejection_reasons"])

    def test_hourly_reversal_is_not_an_engine2_admission_gate(self):
        asset = candidate()
        last = asset["discovery_1h_candles"][-1]
        last.update({"open": last["close"], "high": last["close"] + 0.1,
                     "low": last["close"] - 0.1})
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            item = _asset_score(asset, 1_000_000)
        self.assertTrue(item["eligible"], item["rejection_reasons"])
        self.assertEqual(item["swing_setup"]["timeframe"], "1h")

    def test_early_bearish_rejection_does_not_need_three_bar_low_break(self):
        asset = candidate(direction="bearish")
        # Keep the last red candle and its lower close, but place the previous
        # three lows below it so a late three-bar breakdown is impossible.
        for candle in asset["discovery_1h_candles"][-4:-1]:
            candle["low"] = 97.0
        trigger = _hourly_reversal(asset, "bearish")
        self.assertTrue(trigger["confirmations"]["closed_1h_price_continuation"])
        self.assertGreaterEqual(trigger["confirmation_count"], 2)
        self.assertTrue(trigger["qualified"], trigger)

    def test_btc_permission_uses_daily_direction_and_asset_hourly_confirmation(self):
        assets = {"PF_BUYUSD": candidate("PF_BUYUSD", "bullish"),
                  "PF_SELLUSD": candidate("PF_SELLUSD", "bearish")}
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            result = TrendIntelligenceEngine().run(context(assets, "bearish"))
        self.assertEqual(result["handoff_to_engine3"]["candidate_symbols"], ["PF_SELLUSD"])
        self.assertEqual(result["btc_gate"]["timeframe"], "1d")

    def test_btc_daily_gate_is_not_overridden_by_opposite_hourly_regime(self):
        data = context({"PF_TESTUSD": candidate(direction="bearish")}, "bearish")
        data["btc"]["timeframes"]["1h"]["direction"] = "bullish"
        data["btc"]["timeframes"]["4h"]["direction"] = "bullish"
        data["btc"]["regime_analysis"] = {"timeframes": {
            "1h": {"status": "ok", "direction": "bullish", "stage": "middle"},
            "4h": {"status": "ok", "direction": "bullish"},
        }}
        gate = TrendIntelligenceEngine._btc_gate(data)
        self.assertTrue(gate["active"], gate["rejection_reasons"])
        self.assertEqual(gate["direction"], "bearish")
        self.assertEqual(gate["timeframe"], "1d")

    def test_btc_daily_late_or_range_stage_closes_new_selection_gate(self):
        data = context({"PF_TESTUSD": candidate(direction="bullish")}, "bullish")
        data["btc"]["daily_trend"]["trend_stage"] = "late_or_extended"
        data["btc"]["daily_trend"]["late_or_extended"] = True
        gate = TrendIntelligenceEngine._btc_gate(data)
        self.assertFalse(gate["active"])
        self.assertIn("btc_daily_trend_is_late", gate["rejection_reasons"])

    def test_output_is_capped_at_twenty_and_preserves_engine3_handoff(self):
        assets = {f"PF_{i:02d}USD": candidate(f"PF_{i:02d}USD") for i in range(25)}
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            result = TrendIntelligenceEngine().run(context(assets))
        self.assertEqual(result["selected_count"], 20)
        self.assertEqual(len(result["selected_top_20"]), 20)
        self.assertEqual(result["handoff_to_engine3"]["candidate_symbols"],
                         [x["symbol"] for x in result["selected_top_20"]])
        self.assertEqual(result["selected_top_20"][0]["rank"], 1)

    def test_6h_quality_uses_real_aggregated_hourly_ohlcv(self):
        item = _asset_score(candidate(), 1_000_000)
        quality = item["trend_quality"]["6h"]
        self.assertEqual(quality["source"], "aggregated_from_six_consecutive_closed_1h_ohlcv_bars")
        self.assertEqual(quality["aggregated_bar_count"], 40)
        self.assertIsNotNone(quality["adx"])
        self.assertIsNotNone(quality["er"])

    def test_daily_late_flag_is_not_an_admission_gate(self):
        asset = candidate()
        asset["daily_trend"]["late_or_extended"] = True
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            item = _asset_score(asset, 1_000_000)
        self.assertTrue(item["eligible"], item["rejection_reasons"])

    def test_countertrend_1h_correction_is_scanned_when_4h_confirms_btc_daily_side(self):
        asset = candidate(direction="bearish")
        # A bullish 1h correction must remain discoverable for a bearish setup
        # when the 4h structure still confirms the BTC daily bearish regime.
        asset["timeframes"]["1h"]["direction"] = "bullish"
        reversal = {
            "qualified": True,
            "correction_swing": {"qualified": True, "type": "lower_high"},
            "reason": None,
        }
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone), \
             patch("nexus.engine2._hourly_reversal", return_value=reversal):
            result = TrendIntelligenceEngine().run(context({"PF_TESTUSD": asset}, "bearish"))
        self.assertEqual(result["scored_count"], 1)
        self.assertEqual(result["selected_count"], 1)
        selected = result["selected_top_20"][0]
        self.assertEqual(selected["direction"], "bearish")
        self.assertEqual(selected["hourly"]["asset_1h_trend_direction"], "bullish")

    def test_btc_timing_is_soft_score_only_and_never_changes_asset_eligibility(self):
        asset = candidate(direction="bearish")
        reversal = {
            "qualified": True,
            "correction_swing": {"qualified": True, "type": "lower_high"},
            "reason": None,
        }
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone), \
             patch("nexus.engine2._hourly_reversal", return_value=reversal):
            without_btc = _asset_score(asset, 1_000_000)
            with_btc = _asset_score(
                asset, 1_000_000,
                btc_timing={"near_level": True, "trigger_confirmed": True,
                            "direction": "bearish", "level": 100.0,
                            "distance_atr": 0.1},
            )
        self.assertEqual(without_btc["eligible"], with_btc["eligible"])
        self.assertEqual(without_btc["rejection_reasons"], with_btc["rejection_reasons"])
        self.assertAlmostEqual(
            with_btc["components"]["btc_1h_timing_alarm"]
            - without_btc["components"]["btc_1h_timing_alarm"], 5.0
        )
        self.assertIn("btc_1h_reversal_timing_confirmation", with_btc["evidence"])

    def test_engine2_uses_15m_30m_for_swing_and_reserves_final_entry_for_engine3(self):
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            result = TrendIntelligenceEngine().run(context({"PF_TESTUSD": candidate()}))
        self.assertEqual(result["selection_policy"]["discovery_timeframe"], "multi_day_1h_clustered_swing_zone")
        self.assertIn("secondary ranking confluence only",
                      result["selection_policy"]["timeframe_15m_policy"])

    def test_selection_diagnostics_expose_swing_gate_counts(self):
        with patch("nexus.engine2._hourly_swing_zone", side_effect=test_hourly_zone):
            result = TrendIntelligenceEngine().run(context({"PF_TESTUSD": candidate()}))
        diagnostics = result["selection_diagnostics"]
        self.assertIn("zone_rejection_counts", diagnostics)
        self.assertEqual(diagnostics["zone_qualified_count"], 1)
        self.assertEqual(result["selected_top_20"][0]["swing_setup"]["timeframe"], "1h")


if __name__ == "__main__":
    unittest.main()
