import unittest

from nexus.fatigue_guard import evaluate_hourly_fatigue


def candles_from_closes(closes):
    rows = []
    for i, close in enumerate(closes):
        previous = closes[i - 1] if i else close
        rows.append({
            "time": i * 3_600_000,
            "open": previous,
            "high": max(previous, close) + 0.25,
            "low": min(previous, close) - 0.25,
            "close": close,
            "volume": 1000.0,
        })
    return rows


class HourlyFatigueGuardTests(unittest.TestCase):
    def test_healthy_directional_trend_is_not_blocked(self):
        closes = [100 + i * 0.15 for i in range(100)]
        result = evaluate_hourly_fatigue(candles_from_closes(closes), "bullish")
        self.assertIn(result["status"], ("healthy", "caution"))
        self.assertFalse(result["blocked"])
        self.assertLess(result["score"], 60)

    def test_missing_history_fails_open_with_unknown_status(self):
        result = evaluate_hourly_fatigue(candles_from_closes([100 + i for i in range(20)]), "bullish")
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["score"])
        self.assertFalse(result["blocked"])

    def test_guard_is_directional_not_a_generic_rsi_overbought_filter(self):
        closes = [100 + i * 0.2 for i in range(90)]
        bullish = evaluate_hourly_fatigue(candles_from_closes(closes), "bullish")
        bearish = evaluate_hourly_fatigue(candles_from_closes(closes), "bearish")
        self.assertFalse(bullish["blocked"])
        self.assertNotEqual(bullish.get("score"), bearish.get("score"))

    def test_invalid_direction_is_unknown_and_non_blocking(self):
        result = evaluate_hourly_fatigue(candles_from_closes([100 + i * 0.1 for i in range(80)]), "neutral")
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["blocked"])


if __name__ == "__main__":
    unittest.main()
