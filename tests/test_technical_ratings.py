import unittest

from nexus.technical_ratings import (
    TV_INTERVAL_COLUMNS,
    classify_recommendation,
    tradingview_ticker_for_futures_symbol,
    _parse_rows,
)


class Scanner76TechnicalRatingTests(unittest.TestCase):
    def test_scanner_76_thresholds_are_preserved_exactly(self):
        self.assertEqual(classify_recommendation(0.10001), "BULLISH")
        self.assertEqual(classify_recommendation(-0.10001), "BEARISH")
        self.assertEqual(classify_recommendation(0.1), "NEUTRAL")
        self.assertEqual(classify_recommendation(-0.1), "NEUTRAL")
        self.assertEqual(classify_recommendation(0.0), "NEUTRAL")
        self.assertIsNone(classify_recommendation(None))

    def test_source_timeframes_match_scanner_76(self):
        self.assertEqual(tuple(TV_INTERVAL_COLUMNS), ("5m", "15m", "30m", "1h", "4h", "1d"))
        self.assertEqual(tuple(TV_INTERVAL_COLUMNS.values()), ("5", "15", "30", "60", "240", ""))

    def test_kraken_futures_contract_maps_to_source_style_spot_ticker(self):
        self.assertEqual(tradingview_ticker_for_futures_symbol("PF_XBTUSD"), "KRAKEN:XBTUSD")
        self.assertEqual(tradingview_ticker_for_futures_symbol("PF_ETHUSD"), "KRAKEN:ETHUSD")
        self.assertEqual(tradingview_ticker_for_futures_symbol("PI_SOLUSD"), "KRAKEN:SOLUSD")
        self.assertIsNone(tradingview_ticker_for_futures_symbol("UNKNOWN"))

    def test_tradingview_rows_are_mapped_back_to_futures_symbols(self):
        rows = [{"s": "KRAKEN:ETHUSD", "d": [0.2, 0.1, 0.15, -0.2, 0.0, 0.4]}]
        parsed = _parse_rows(rows, {"PF_ETHUSD": "KRAKEN:ETHUSD"})
        self.assertEqual(parsed["PF_ETHUSD"], [0.2, 0.1, 0.15, -0.2, 0.0, 0.4])


if __name__ == "__main__":
    unittest.main()
