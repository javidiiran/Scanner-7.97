import unittest
from nexus.engine1 import _closed_candles, _correlation, _trend_snapshot, _structure, _asset_snapshot


class EngineOneTests(unittest.TestCase):
    def test_closed_candles_excludes_live_bar(self):
        now = 1_800_000_000_000
        raw = [
            {"time": now - 7_200_000, "open": "10", "high": "12", "low": "9", "close": "11", "volume": "5"},
            {"time": now - 1_800_000, "open": "11", "high": "13", "low": "10", "close": "12", "volume": "6"},
        ]
        rows = _closed_candles(raw, 3600, now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["close"], 11.0)

    def test_correlation(self):
        self.assertAlmostEqual(_correlation(list(range(1, 13)), [2 * x for x in range(1, 13)]), 1.0)

    def test_trend_snapshot_has_direction(self):
        candles = []
        for i in range(80):
            close = 100 + i * 0.5
            candles.append({"time": i * 3_600_000, "open": close - .2, "high": close + .5,
                            "low": close - .5, "close": close, "volume": 100})
        state = _trend_snapshot(candles)
        self.assertEqual(state["direction"], "bullish")
        self.assertGreater(state["strength"], 0)

    def test_structure_is_classified(self):
        candles = []
        for i in range(20):
            close = 100 + i
            candles.append({"time": i, "open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 1})
        self.assertEqual(_structure(candles), "higher_highs_higher_lows")

    def test_missing_candles_still_produce_symbol_message(self):
        result = _asset_snapshot("PF_TESTUSD", [], [], None, {"volumeQuote": "123"})
        self.assertEqual(result["symbol"], "PF_TESTUSD")
        self.assertEqual(result["data_status"], "candle_fetch_failed_or_empty")
        self.assertIsNone(result["direction"] if result["direction"] == "unknown" else None)


if __name__ == "__main__":
    unittest.main()
