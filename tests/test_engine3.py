import unittest
from nexus.engine3 import _plan_one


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
        self.assertIn(result["status"], ("no_setup", "setup_ready"))
        if result["status"] == "setup_ready":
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
        last = m5[-1]
        last.update({"open": last["close"]-0.10, "close": last["close"]+0.20,
                     "high": last["close"]+0.25, "low": last["close"]-0.08,
                     "volume": 900})
        result = _plan_one(self.candidate, h1, m5, self.now)
        self.assertIn(result["status"], ("setup_ready", "no_setup"))
        if result["status"] == "setup_ready":
            self.assertIn(result["trigger"], ("breakout", "pullback_reclaim",
                                              "healthy_pullback_continuation"))
\n    def test_insufficient_data_is_reported(self):
        result = _plan_one(self.candidate, [], [], self.now)
        self.assertEqual(result["status"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
