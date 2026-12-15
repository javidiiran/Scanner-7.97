import math
import unittest

from nexus.btc_regime import analyze_btc_market_regime


def candles(direction=1, count=260, amplitude=0.9, slope=0.28):
    rows = []
    previous = 100.0
    for i in range(count):
        close = 100.0 + direction * slope * i + amplitude * math.sin(i * 0.37)
        open_price = previous
        high = max(open_price, close) + 0.45
        low = min(open_price, close) - 0.45
        rows.append({
            "time": i * 3600000,
            "open": open_price,
            "high": high,
            "low": low,
            "close": close,
            "volume": 1000.0 + 100.0 * (1.0 + math.sin(i * 0.19)),
        })
        previous = close
    return rows


class BTCRegimeTests(unittest.TestCase):
    def test_strong_rising_market_is_classified_bullish(self):
        result = analyze_btc_market_regime(candles(1), candles(1))
        self.assertEqual(result["mode"], "directional_scan_gate")
        self.assertEqual(result["timeframes"]["1h"]["direction"], "bullish")
        self.assertEqual(result["timeframes"]["4h"]["direction"], "bullish")
        self.assertGreaterEqual(result["timeframes"]["1h"]["confidence"], 50)

    def test_strong_falling_market_is_classified_bearish(self):
        result = analyze_btc_market_regime(candles(-1), candles(-1))
        self.assertEqual(result["timeframes"]["1h"]["direction"], "bearish")
        self.assertEqual(result["timeframes"]["4h"]["direction"], "bearish")

    def test_insufficient_history_never_claims_a_direction(self):
        short = analyze_btc_market_regime(candles(1, count=40), candles(1, count=40))
        self.assertNotEqual(short["timeframes"]["1h"]["status"], "ok")
        self.assertEqual(short["timeframes"]["1h"]["direction"], "unknown")

    def test_directional_gate_mode_is_explicit(self):
        result = analyze_btc_market_regime(candles(1), candles(1))
        self.assertEqual(result["mode"], "directional_scan_gate")
        self.assertIn("timeframes", result)
        self.assertIn("method", result)


if __name__ == "__main__":
    unittest.main()
