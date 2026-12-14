import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nexus.chart_reports import (
    INTERVAL_MS, VISIBLE_BARS, closed_candles, macd_lines, render_asset_chart, rsi_series, sma_series,
)


def candles(count, interval_ms, start_ms, base=100.0):
    rows = []
    for i in range(count):
        close = base + i * 0.12 + ((i % 7) - 3) * 0.08
        rows.append({
            "time": (start_ms + i * interval_ms) // 1000,
            "open": close - 0.05, "high": close + 0.25,
            "low": close - 0.25, "close": close, "volume": 1000 + i,
        })
    return rows


class ChartReportTests(unittest.TestCase):
    def test_macd_returns_two_full_length_lines(self):
        values = [100 + i * 0.1 for i in range(120)]
        line, signal = macd_lines(values)
        self.assertEqual(len(line), len(values))
        self.assertEqual(len(signal), len(values))
        self.assertIsNotNone(line[-1])
        self.assertIsNotNone(signal[-1])

    def test_rsi_returns_one_value_per_candle(self):
        values = [100 + ((i % 9) - 4) * 0.2 + i * 0.03 for i in range(100)]
        result = rsi_series(values)
        self.assertEqual(len(result), len(values))
        self.assertGreaterEqual(result[-1], 0)
        self.assertLessEqual(result[-1], 100)


    def test_rsi_signal_line_is_calculated(self):
        values = [None] * 14 + [40.0 + i * 0.4 for i in range(60)]
        signal = sma_series(values, 9)
        self.assertEqual(len(signal), len(values))
        self.assertIsNone(signal[21])
        self.assertAlmostEqual(signal[-1], sum(values[-9:]) / 9)

    def test_closed_candles_excludes_current_open_bar(self):
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        rows = candles(4, 3_600_000, now_ms - 4 * 3_600_000)
        result = closed_candles(rows, "1h", now_ms)
        self.assertLessEqual(len(result), 4)
        self.assertTrue(all(x["time"] + 3_600_000 <= now_ms for x in result))

    def test_closed_candles_support_all_six_analysis_timeframes(self):
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        self.assertEqual(
            set(INTERVAL_MS),
            {"5m", "15m", "30m", "1h", "4h", "1d"},
        )
        for timeframe, interval in INTERVAL_MS.items():
            rows = candles(3, interval, now_ms - 4 * interval)
            result = closed_candles(rows, timeframe, now_ms)
            self.assertEqual(len(result), 3, timeframe)
            self.assertTrue(
                all(x["time"] + interval <= now_ms for x in result),
                timeframe,
            )

    def test_chart_image_is_created_with_all_requested_panels(self):
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        data = {
            "1h": candles(120, 3_600_000, now_ms - 121 * 3_600_000),
            "30m": candles(120, 1_800_000, now_ms - 121 * 1_800_000),
            "15m": candles(120, 900_000, now_ms - 121 * 900_000),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "PF_TESTUSD.png"
            result = render_asset_chart("PF_TESTUSD", data, path)
            self.assertTrue(path.exists())
            self.assertGreater(path.stat().st_size, 10_000)
            self.assertEqual(result["visible_candles"], VISIBLE_BARS)
            self.assertEqual(result["status"], "ok")


if __name__ == "__main__":
    unittest.main()
