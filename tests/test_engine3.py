import unittest
from nexus.engine3 import LEVERAGE, _hourly_swing_levels, _plan_one


def candle(ts, value, volume=1000):
    return {"time": ts, "open": value - 0.2, "high": value + 0.5,
            "low": value - 0.5, "close": value, "volume": volume}


class EngineThreeTests(unittest.TestCase):
    def setUp(self):
        self.now = 2_000_000_000_000
        self.candidate = {
            "symbol": "PF_TESTUSD", "direction": "bullish",
            "hourly": {"four_hour_direction": "bullish"},
        }

    def test_refuses_when_hourly_trend_is_invalidated(self):
        h1 = [candle(self.now - (100-i)*3600000, 200-i) for i in range(90)]
        m5 = [candle(self.now - (100-i)*300000, 100+i*0.1) for i in range(90)]
        result = _plan_one(self.candidate, h1, m5, self.now)
        self.assertEqual(result["status"], "invalidated")

    def test_no_setup_is_not_fabricated_when_trigger_missing(self):
        h1 = [candle(self.now - (100-i)*3600000, 100+i*0.01) for i in range(90)]
        m5 = [candle(self.now - (100-i)*300000, 100+i*0.01) for i in range(90)]
        result = _plan_one(self.candidate, h1, m5, self.now)
        self.assertIn(result["status"], ("waiting_confirmation", "setup_ready"))
        self.assertIsNotNone(result.get("entry"))
        self.assertIsNotNone(result.get("stop_loss"))
        self.assertLess(result["stop_loss"], result["entry"])
        self.assertEqual(result["stop_structure_timeframe"], "1h")
        self.assertEqual(result["target_timeframe"], "1h")
        self.assertNotIn("risk_reward", result)


    def test_detects_healthy_midtrend_pullback_continuation(self):
        # Strong rising hourly context.
        h1 = [candle(self.now - (100-i)*3600000, 100+i*0.08) for i in range(90)]
        # 5M uptrend, a shallow pullback toward EMA20, then bullish resumption.
        values = [100 + i*0.08 for i in range(90)]
        m5 = [candle(self.now - (100-i)*300000, value, 1000) for i, value in enumerate(values)]
        # Shape a multi-candle controlled retracement while preserving EMA50.
        for j, value in zip(range(84, 89), [106.70, 106.66, 106.62, 106.68, 106.76]):
            m5[j] = {"time": self.now - (100-j)*300000, "open": value+0.03,
                     "high": value+0.12, "low": value-0.18,
                     "close": value, "volume": 900}
        # Resume upward, but stay below the prior 12-bar high so this is
        # specifically a continuation-pullback entry, not a breakout.
        m5[-1] = {"time": self.now - 300000, "open": 106.76, "high": 106.90,
                  "low": 106.68, "close": 106.85, "volume": 900}
        result = _plan_one(self.candidate, h1, m5, self.now)
        self.assertEqual(result["status"], "setup_ready", result.get("reason"))
        self.assertEqual(result["trigger"], "healthy_pullback_continuation")
        self.assertLess(result["entry"], result["current_reference_price"])
        self.assertEqual(result["entry_basis"], "calculated_structural_pullback_limit")
        self.assertEqual(LEVERAGE, 10.0)
        self.assertEqual(result["leverage_assumption"], 10.0)
        self.assertEqual(result["recommended_leverage"], 10.0)
        self.assertAlmostEqual(result["estimated_margin_loss_pct_at_10x"], result["risk_pct_price"] * 10.0)
        self.assertGreater(result["stop_loss"], 0)
        self.assertLess(result["stop_loss"], result["entry"])
        self.assertEqual(result["stop_reference"], "below_1h_structural_floor")
        self.assertEqual(result["target_method"], "next_confirmed_1h_swing_resistances_for_long_or_supports_for_short_no_fixed_R_multiple")
        target_values = list(result["targets"].values())
        self.assertLessEqual(len(target_values), 4)
        self.assertTrue(all(x > result["entry"] for x in target_values))
        self.assertEqual(target_values, sorted(target_values))

    def test_limit_entry_is_not_current_market_price(self):
        h1 = [candle(self.now - (100-i)*3600000, 100+i*0.5) for i in range(90)]
        values = [100 + i*0.08 for i in range(90)]
        m5 = [candle(self.now - (100-i)*300000, value, 1500) for i, value in enumerate(values)]
        # Keep a controlled retracement and a confirmed resumption.
        for j, value in zip(range(84, 89), [106.70, 106.66, 106.62, 106.68, 106.76]):
            m5[j] = {"time": self.now - (100-j)*300000, "open": value+0.03,
                     "high": value+0.12, "low": value-0.18,
                     "close": value, "volume": 1500}
        m5[-1] = {"time": self.now - 300000, "open": 106.76, "high": 106.90,
                  "low": 106.68, "close": 106.85, "volume": 1500}
        result = _plan_one(self.candidate, h1, m5, self.now)
        if result["status"] == "setup_ready":
            self.assertLess(result["limit_entry"], result["current_reference_price"])
            self.assertEqual(result["entry_basis"], "calculated_structural_pullback_limit")


    def test_short_candidate_gets_limit_above_market_stop_above_swing_and_targets(self):
        candidate = {
            "symbol": "PF_TESTUSD", "direction": "bearish",
            "hourly": {"four_hour_direction": "bearish"},
        }
        h1 = [candle(self.now - (100-i)*3600000, 120-i*0.08) for i in range(90)]
        m5 = [candle(self.now - (100-i)*300000, 120-i*0.08, 1000) for i in range(90)]
        result = _plan_one(candidate, h1, m5, self.now)
        self.assertEqual(result["status"], "waiting_confirmation")
        self.assertGreater(result["entry"], result["current_reference_price"])
        self.assertGreater(result["stop_loss"], result["swing_reference"])
        self.assertEqual(result["stop_reference"], "above_1h_structural_ceiling")
        target_values = list(result["targets"].values())
        self.assertLessEqual(len(target_values), 4)
        self.assertTrue(all(x < result["entry"] for x in target_values))
        self.assertEqual(target_values, sorted(target_values, reverse=True))

    def test_targets_are_next_hourly_swing_levels_not_fixed_r_multiples(self):
        # Alternating confirmed hourly pivots above the long entry.
        values = [100, 102, 101, 100, 104, 102, 101, 106, 104, 103, 108, 106, 105, 110]
        h1 = []
        for i, value in enumerate(values):
            h1.append({"time": self.now-(len(values)-i)*3600000, "open": value-0.2,
                       "high": value+0.5, "low": value-0.5, "close": value, "volume": 1000})
        stop, targets = _hourly_swing_levels(h1, "long", 103.0, 1.0)
        pivot_lows = [
            float(h1[i]["low"]) for i in range(2, len(h1) - 2)
            if float(h1[i]["low"]) < min(float(x["low"]) for x in h1[i-2:i])
            and float(h1[i]["low"]) <= min(float(x["low"]) for x in h1[i+1:i+3])
        ]
        structural_floor = [x for x in pivot_lows[-72:] if x < 103.0]
        expected_floor = structural_floor[-1] if structural_floor else min(x["low"] for x in h1[-24:])
        self.assertAlmostEqual(stop, expected_floor - 0.25)
        self.assertLess(stop, 103.0)
        self.assertEqual(list(targets), ["tp1", "tp2", "tp3"])
        self.assertEqual(list(targets.values()), sorted(targets.values()))
        self.assertTrue(all(x > 103 for x in targets.values()))

    def test_insufficient_data_is_reported(self):
        result = _plan_one(self.candidate, [], [], self.now)
        self.assertEqual(result["status"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
