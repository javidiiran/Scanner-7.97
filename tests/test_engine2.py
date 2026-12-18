import time
import unittest

from nexus.engine2 import (
    TrendIntelligenceEngine, _asset_score, _e2_atr, _e2_cmf,
    _e2_dmi_adx, _e2_efficiency_ratio, _e2_macd, _e2_rsi,
    _hourly_candles, _hourly_swing_zone,
)


def make_asset(direction="bullish", symbol="PF_TESTUSD"):
    rows = []
    # Multi-day, liquid, oscillating 1h market with a confirmed support/resistance
    # pivot near the final price. All timestamps are closed hourly bars.
    for i in range(120):
        center = 100.0 + 0.012*i
        wave = 0.75 * __import__("math").sin(i * 0.31)
        close = center + wave
        open_price = close - (0.12 if i % 2 else -0.10)
        rows.append({
            "time": (int(time.time()//3600)-120+i)*3_600_000,
            "open": open_price, "high": max(open_price, close)+0.28,
            "low": min(open_price, close)-0.28, "close": close,
            "volume": 1000.0 + (i % 9)*70,
        })
    # Force a confirmed recent pivot and a directional response into its box.
    if direction == "bullish":
        rows[-5].update({"open":100.20,"high":100.35,"low":99.30,"close":99.55})
        rows[-4].update({"open":99.55,"high":99.95,"low":99.48,"close":99.88})
        rows[-3].update({"open":99.88,"high":100.05,"low":99.72,"close":99.80})
        rows[-2].update({"open":99.80,"high":100.02,"low":99.70,"close":99.91})
        rows[-1].update({"open":99.91,"high":100.18,"low":99.82,"close":100.12})
    else:
        rows[-5].update({"open":99.30,"high":100.35,"low":99.20,"close":100.15})
        rows[-4].update({"open":100.15,"high":100.22,"low":99.78,"close":99.88})
        rows[-3].update({"open":99.88,"high":100.12,"low":99.72,"close":100.02})
        rows[-2].update({"open":100.02,"high":100.18,"low":99.80,"close":99.91})
        rows[-1].update({"open":99.91,"high":100.02,"low":99.62,"close":99.68})
    for row in rows:
        row["high"] = max(row["high"], row["open"], row["close"], row["low"])
        row["low"] = min(row["low"], row["open"], row["close"], row["high"])
    return {
        "symbol": symbol, "data_status": "ok",
        "last_price": rows[-1]["close"], "last_closed_price": rows[-1]["close"],
        "discovery_1h_candles": rows,
        "derivatives": {"quote_volume_24h": 2_000_000},
        "daily_trend": {
            "return_24h_pct": 4.2 if direction == "bullish" else -4.2,
            "adx14": 28.0, "plus_di14": 26.0 if direction == "bullish" else 12.0,
            "minus_di14": 12.0 if direction == "bullish" else 26.0,
            "efficiency_ratio_7d": 0.55, "efficiency_ratio_14d": 0.52,
            "trend_stage": "persistent",
        },
        "timeframes": {
            "1h": {"status":"ok","direction":direction,"trend_score":65,
                   "efficiency_ratio_14":0.55,
                   "dmi_adx14":{"adx":27.0,"plus_di":26.0 if direction=="bullish" else 12.0,
                                "minus_di":12.0 if direction=="bullish" else 26.0},
                   "momentum_pct":{"1bar":0.2 if direction=="bullish" else -0.2}},
            "4h":{"status":"ok","direction":direction,"trend_score":60},
        },
        "technical_rating":{"ratings":{"1h":"BULLISH" if direction=="bullish" else "BEARISH"}},
    }


def make_context(assets, direction="bullish", stage="early"):
    stamp = int(time.time()*1000)-60_000
    daily_stage = {"early": "developing", "middle": "persistent", "mid": "persistent",
                   "late": "late_or_extended", "range": "range_or_choppy"}.get(stage, stage)
    return {
        "generated_at":"test", "schema_version":"test.engine1",
        "btc":{
            "daily_trend": {
                "status": "ok", "direction": direction, "trend_stage": daily_stage,
                "last_closed_candle_time": stamp, "directional_consistency_7d": 0.8,
                "late_or_extended": daily_stage == "late_or_extended",
                "range_like": daily_stage == "range_or_choppy",
            },
            "last_closed_1h_candle_ms":stamp,
            "timeframes":{"1h":{"status":"ok","direction":direction,"trend_lifecycle_stage":stage}},
            "regime_analysis":{"status":"ok","timeframes":{"1h":{
                "status":"ok","direction":direction,"stage":stage,
                "last_closed_candle_time":stamp,"confidence":80,
            }}},
        },
        "assets":assets,
    }


class Engine2RewriteTests(unittest.TestCase):
    def test_indicator_calculations(self):
        candles=[]
        closes=[]
        for i in range(60):
            close=100.0+i*0.2
            closes.append(close)
            candles.append({"time":i*3_600_000,"open":close-0.1,
                            "high":close+0.2,"low":close-0.2,
                            "close":close,"volume":100.0})
        self.assertGreater(_e2_atr(candles),0)
        dmi=_e2_dmi_adx(candles)
        self.assertGreater(dmi["plus_di"],dmi["minus_di"])
        self.assertAlmostEqual(_e2_efficiency_ratio(closes),1.0,places=8)
        self.assertGreater(_e2_rsi(closes),90)
        self.assertIsNotNone(_e2_macd(closes)["histogram"])
        self.assertIsNotNone(_e2_cmf(candles))

    def test_btc_daily_is_the_only_direction_permission(self):
        gate=TrendIntelligenceEngine._btc_gate(make_context({}, "bearish"))
        self.assertEqual(gate["timeframe"],"1d")
        self.assertEqual(gate["direction"],"bearish")
        self.assertTrue(gate["active"])

    def test_btc_daily_direction_sets_the_permitted_side(self):
        context=make_context({"PF_TESTUSD":make_asset("bullish")}, "bullish")
        context["btc"]["daily_trend"]["direction"]="bearish"
        result=TrendIntelligenceEngine().run(context)
        self.assertEqual(result["btc_gate"]["direction"],"bearish")
        self.assertEqual(result["market_direction_gate"]["dominant_direction"],"bearish")

    def test_engine2_discovers_near_zone_without_pivot_confirmation(self):
        asset = make_asset("bullish")
        zone = _hourly_swing_zone(asset, "bullish")
        self.assertTrue(zone.get("qualified"), zone)
        self.assertIsNone(zone.get("pivot_price"))
        self.assertEqual(zone.get("market_indicators", {}).get("pivot_confirmation"),
                         "deferred_to_engine3")
        atr = zone["atr"]
        asset["last_price"] = zone["zone_high"] + 1.5 * atr
        near_zone = _hourly_swing_zone(asset, "bullish")
        self.assertTrue(near_zone.get("qualified"), near_zone)
        self.assertGreater(near_zone["distance_atr"], 0)
        self.assertLessEqual(near_zone["distance_atr"], 2.0)

    def test_candidate_output_has_box_confirmation_and_rank_fields(self):
        asset=make_asset("bullish")
        item=_asset_score(asset, 2_000_000, direction_override="bullish")
        self.assertIn("swing_setup",item)
        self.assertIn("allowed_price_box_low",item["swing_setup"])
        self.assertIn("reversal_confirmation",
                      item["discovery_setup"]["swing_trigger"])
        self.assertIn("components",item)
        self.assertIsInstance(item["eligible"],bool)

    def test_asset_requires_both_1h_and_4h_trends_to_match_daily_permission(self):
        for timeframe in ("1h", "4h"):
            asset=make_asset("bullish")
            asset["timeframes"][timeframe]["direction"]="bearish"
            item=_asset_score(asset, 2_000_000, direction_override="bullish")
            self.assertFalse(item["eligible"])
            self.assertIn(
                f"asset_{timeframe}_trend_not_aligned_with_permitted_direction",
                item["rejection_reasons"],
            )

    def test_unknown_or_neutral_asset_trend_does_not_pass_alignment_gate(self):
        for timeframe, trend in (("1h", "neutral"), ("4h", None)):
            asset=make_asset("bullish")
            asset["timeframes"][timeframe]["direction"]=trend
            item=_asset_score(asset, 2_000_000, direction_override="bullish")
            self.assertFalse(item["eligible"])
            self.assertIn(
                f"asset_{timeframe}_trend_not_aligned_with_permitted_direction",
                item["rejection_reasons"],
            )

    def test_neutral_or_late_btc_does_not_admit_new_candidates(self):
        for stage in ("late","range","transition"):
            result=TrendIntelligenceEngine().run(
                make_context({"PF_TESTUSD":make_asset("bullish")},"bullish",stage)
            )
            self.assertFalse(result["btc_gate"]["active"])
            self.assertEqual(result["selected_count"],0)


if __name__ == "__main__":
    unittest.main()
