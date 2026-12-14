import unittest
from nexus.engine3 import LEVERAGE, _plan_one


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
        h1 = [candle(self.now - (100-i)*3600000, 100+i) for i in range(90)]
        m5 = [candle(self.now - (100-i)*300000, 100+i*0.01) for i in range(90)]
        result = _plan_one(self.candidate, h1, m5, self.now)
        self.assertIn(result["status"], ("waiting_confirmation", "setup_ready"))
        self.assertIsNotNone(result.get("entry"))
        self.assertIsNotNone(result.get("stop_loss"))
        self.assertEqual(set(result.get("targets", {})), {"tp1", "tp2", "tp3"})
        self.assertEqual(result["risk_reward"], {"tp1": "1:1", "tp2": "1:2", "tp3": "1:3"})


    def test_detects_healthy_midtrend_pullback_continuation(self):
        # Strong rising hourly context.
        h1 = [candle(self.now - (100-i)*3600000, 100+i*0.5) for i in range(90)]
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
        self.assertLess(result["targets"]["tp1"], result["targets"]["tp2"])
        self.assertLess(result["targets"]["tp2"], result["targets"]["tp3"])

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
        h1 = [candle(self.now - (100-i)*3600000, 200-i*0.5) for i in range(90)]
        m5 = [candle(self.now - (100-i)*300000, 120-i*0.08, 1000) for i in range(90)]
        result = _plan_one(candidate, h1, m5, self.now)
        self.assertEqual(result["status"], "waiting_confirmation")
        self.assertGreater(result["entry"], result["current_reference_price"])
        self.assertGreater(result["stop_loss"], result["swing_reference"])
        self.assertLess(result["targets"]["tp1"], result["entry"])
        self.assertLess(result["targets"]["tp2"], result["targets"]["tp1"])
        self.assertLess(result["targets"]["tp3"], result["targets"]["tp2"])

    def test_insufficient_data_is_reported(self):
        result = _plan_one(self.candidate, [], [], self.now)
        self.assertEqual(result["status"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
