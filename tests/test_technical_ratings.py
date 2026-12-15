import math
import unittest

from nexus.technical_ratings import calculate_technical_rating, _classify


class TechnicalRatingsTests(unittest.TestCase):
    def candles(self, count=260):
        rows = []
        price = 100.0
        for i in range(count):
            price *= 1.001
            rows.append({
                "time": i * 300000,
                "open": price * 0.999,
                "high": price * 1.002,
                "low": price * 0.998,
                "close": price,
                "volume": 1000 + i,
            })
        return rows

    def test_complete_rating_uses_15_ma_and_11_oscillator_components(self):
        result = calculate_technical_rating(self.candles())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["ma_components"], 15)
        self.assertEqual(result["osc_components"], 11)
        self.assertAlmostEqual(result["ma_votes"] / 15, result["ma_score"], places=4)
        self.assertAlmostEqual(result["osc_votes"] / 11, result["osc_score"], places=4)
        self.assertAlmostEqual((result["ma_score"] + result["osc_score"]) / 2, result["all_score"], places=3)
        self.assertIn(result["rating"], {"STRONG_BUY", "BUY", "NEUTRAL", "SELL", "STRONG_SELL"})
        self.assertTrue(math.isfinite(result["all_score"]))

    def test_rating_thresholds_are_consistent(self):
        self.assertEqual(_classify(0.51), "STRONG_BUY")
        self.assertEqual(_classify(0.10), "BUY")
        self.assertEqual(_classify(0.0), "NEUTRAL")
        self.assertEqual(_classify(-0.10), "NEUTRAL")
        self.assertEqual(_classify(-0.11), "SELL")
        self.assertEqual(_classify(-0.50), "SELL")
        self.assertEqual(_classify(-0.51), "STRONG_SELL")

    def test_insufficient_history_never_generates_a_direction(self):
        for count in (200, 219):
            result = calculate_technical_rating(self.candles(count))
            self.assertEqual(result["status"], "insufficient_data")
            self.assertEqual(result["direction"], "نامشخص")
            self.assertIsNone(result["all_score"])

    def test_scanner1_warmup_accepts_220_closed_candles(self):
        result = calculate_technical_rating(self.candles(220))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["closed_candles"], 220)


if __name__ == "__main__":
    unittest.main()
