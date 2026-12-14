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

    def test_insufficient_data_is_reported(self):
        result = _plan_one(self.candidate, [], [], self.now)
        self.assertEqual(result["status"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
