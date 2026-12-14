"""Engine 1: complete-universe market context. No trade signals or gating."""
from __future__ import annotations

from datetime import datetime, timezone
from math import sqrt
from statistics import pstdev
from typing import Any
import json
import os

from .market_data import KrakenPublicClient

SCHEMA_VERSION = "nexus.engine1.context.v1"
BTC_SYMBOL = "PF_XBTUSD"


def _num(value: Any) -> float | None:
    try:
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _closed_candles(raw: list[dict], interval_seconds: int, now_ms: int) -> list[dict]:
    rows = []
    for candle in raw:
        ts = _num(candle.get("time"))
        if ts is None:
            continue
        if ts < 10_000_000_000:
            ts *= 1000
        if ts + interval_seconds * 1000 > now_ms:
            continue
        values = {key: _num(candle.get(key)) for key in ("open", "high", "low", "close", "volume")}
        if all(values[k] is not None for k in ("open", "high", "low", "close")):
            rows.append({"time": int(ts), **values})
    return sorted({row["time"]: row for row in rows}.values(), key=lambda row: row["time"])


def _ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = alpha * value + (1 - alpha) * result
    return result


def _returns(values: list[float]) -> list[float]:
    return [(values[i] / values[i - 1]) - 1 for i in range(1, len(values)) if values[i - 1] > 0]


def _correlation(a: list[float], b: list[float]) -> float | None:
    size = min(len(a), len(b), 48)
    if size < 12:
        return None
    x, y = a[-size:], b[-size:]
    mx, my = sum(x) / size, sum(y) / size
    vx = sum((v - mx) ** 2 for v in x)
    vy = sum((v - my) ** 2 for v in y)
    if vx <= 0 or vy <= 0:
        return None
    return sum((x[i] - mx) * (y[i] - my) for i in range(size)) / sqrt(vx * vy)


def _atr_percent(candles: list[dict], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    tr = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        tr.append(max(c["high"] - c["low"], abs(c["high"] - p["close"]), abs(c["low"] - p["close"])))
    close = candles[-1]["close"]
    return (sum(tr[-period:]) / period / close * 100) if close > 0 else None


def _structure(candles: list[dict], window: int = 20) -> str:
    sample = candles[-window:]
    if len(sample) < max(8, window // 2):
        return "insufficient_data"
    highs, lows = [c["high"] for c in sample], [c["low"] for c in sample]
    mid = max(3, len(sample) // 2)
    h1, h2, l1, l2 = max(highs[:mid]), max(highs[mid:]), min(lows[:mid]), min(lows[mid:])
    if h2 > h1 and l2 > l1:
        return "higher_highs_higher_lows"
    if h2 < h1 and l2 < l1:
        return "lower_highs_lower_lows"
    return "mixed_or_range"


def _trend_snapshot(candles: list[dict]) -> dict[str, Any]:
    closes = [c["close"] for c in candles]
    base = {"direction": "unknown", "strength": None, "momentum_24h_pct": None,
            "ema20": None, "ema50": None, "atr_pct": _atr_percent(candles),
            "structure": _structure(candles),
            "last_closed_candle_ms": candles[-1]["time"] if candles else None,
            "history_status": "sufficient" if len(closes) >= 55 else "insufficient"}
    if len(closes) < 55:
        return base
    e20, e50 = _ema(closes, 20), _ema(closes, 50)
    momentum = (closes[-1] / closes[-25] - 1) * 100 if closes[-25] else None
    spread = ((e20 / e50) - 1) * 100 if e50 else 0
    direction = "bullish" if e20 > e50 and (momentum or 0) > 0 else (
        "bearish" if e20 < e50 and (momentum or 0) < 0 else "neutral")
    base.update({"direction": direction,
                 "strength": round(min(100.0, abs(spread) * 12 + abs(momentum or 0) * 2.5), 2),
                 "momentum_24h_pct": round(momentum, 3) if momentum is not None else None,
                 "ema20": round(e20, 10), "ema50": round(e50, 10),
                 "ema_spread_pct": round(spread, 4),
                 "atr_pct": round(_atr_percent(candles), 4) if _atr_percent(candles) is not None else None})
    return base


def _asset_snapshot(symbol: str, candles: list[dict], btc_returns: list[float],
                    btc_momentum: float | None, ticker: dict[str, Any]) -> dict[str, Any]:
    vol, oi, funding = (_num(ticker.get(k)) for k in ("volumeQuote", "openInterest", "fundingRate"))
    base = {"symbol": symbol, "data_status": "insufficient_history",
            "direction": "unknown", "momentum_24h_pct": None,
            "relative_strength_vs_btc_pct": None, "correlation_to_btc_1h": None,
            "trend_strength": None, "atr_pct": None, "structure": _structure(candles),
            "closed_1h_candles": len(candles), "last_closed_candle_ms": candles[-1]["time"] if candles else None,
            "quote_volume_24h": vol, "open_interest": oi, "funding_rate": funding,
            "funding_context": "positive" if funding is not None and funding > 0 else
                               ("negative" if funding is not None and funding < 0 else "unavailable"),
            "btc_alignment": "unclear"}
    if len(candles) < 55:
        if not candles:
            base["data_status"] = "candle_fetch_failed_or_empty"
        return base
    closes = [c["close"] for c in candles]
    momentum = (closes[-1] / closes[-25] - 1) * 100 if closes[-25] else None
    e20, e50 = _ema(closes, 20), _ema(closes, 50)
    direction = "bullish" if e20 > e50 and (momentum or 0) > 0 else (
        "bearish" if e20 < e50 and (momentum or 0) < 0 else "neutral")
    relative = momentum - btc_momentum if momentum is not None and btc_momentum is not None else None
    corr = _correlation(_returns(closes), btc_returns)
    strength = min(100.0, abs(((e20 / e50) - 1) * 100) * 12 + abs(momentum or 0) * 2.5)
    base.update({"data_status": "ok", "direction": direction,
                 "momentum_24h_pct": round(momentum, 3) if momentum is not None else None,
                 "relative_strength_vs_btc_pct": round(relative, 3) if relative is not None else None,
                 "correlation_to_btc_1h": round(corr, 3) if corr is not None else None,
                 "trend_strength": round(strength, 2),
                 "atr_pct": round(_atr_percent(candles), 4) if _atr_percent(candles) is not None else None,
                 "btc_alignment": "with_btc" if (direction == "bullish" and (btc_momentum or 0) > 0) or
                                  (direction == "bearish" and (btc_momentum or 0) < 0) else
                                  ("against_btc" if direction in ("bullish", "bearish") and btc_momentum not in (None, 0) else "unclear")})
    return base


class MarketIntelligenceEngine:
    def __init__(self, client: KrakenPublicClient | None = None):
        self.client = client or KrakenPublicClient()

    def run(self) -> dict[str, Any]:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        tickers = self.client.get_perpetual_tickers()
        ticker_map = {str(t["symbol"]).upper(): t for t in tickers if t.get("symbol")}
        # The complete active perpetual universe is always processed. No volume-ranked truncation.
        universe = sorted(ticker_map)
        symbols = sorted(set(universe) | {BTC_SYMBOL})
        candles_by_symbol, failures = self.client.get_many_1h(symbols, lookback_hours=80)
        btc_1h = _closed_candles(candles_by_symbol.get(BTC_SYMBOL, []), 3600, now_ms)
        btc_4h = _closed_candles(self.client.get_candles(BTC_SYMBOL, "4h", 240), 4 * 3600, now_ms)
        if len(btc_1h) < 55:
            raise RuntimeError("BTC 1h closed-candle history is insufficient; market context cannot be trusted.")
        btc_1h_state, btc_4h_state = _trend_snapshot(btc_1h), _trend_snapshot(btc_4h)
        btc_returns = _returns([c["close"] for c in btc_1h])
        btc_momentum = btc_1h_state["momentum_24h_pct"]
        # Every perpetual in the universe receives an explicit message, even if its candle data is missing.
        assets = {}
        for symbol in universe:
            rows = _closed_candles(candles_by_symbol.get(symbol, []), 3600, now_ms)
            assets[symbol] = _asset_snapshot(symbol, rows, btc_returns, btc_momentum, ticker_map[symbol])
        analyzed = [x for x in assets.values() if x["data_status"] == "ok"]
        bullish = sum(x["direction"] == "bullish" for x in analyzed)
        bearish = sum(x["direction"] == "bearish" for x in analyzed)
        neutral = sum(x["direction"] == "neutral" for x in analyzed)
        total = len(analyzed)
        dispersion_values = [x["momentum_24h_pct"] for x in analyzed if x["momentum_24h_pct"] is not None]
        dispersion = pstdev(dispersion_values) if len(dispersion_values) > 1 else 0.0
        bull_pct = bullish / total * 100 if total else 0.0
        bear_pct = bearish / total * 100 if total else 0.0
        regime = "broad_risk_on" if bull_pct >= 60 else "broad_risk_off" if bear_pct >= 60 else (
            "mixed_or_range" if max(bull_pct, bear_pct) < 40 else "divergent")
        ranked = sorted(analyzed, key=lambda x: x["relative_strength_vs_btc_pct"]
                        if x["relative_strength_vs_btc_pct"] is not None else -1e9, reverse=True)
        return {"schema_version": SCHEMA_VERSION, "engine": "market_intelligence",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "as_of_closed_1h_candle_ms": max((x["last_closed_candle_ms"] for x in analyzed), default=None),
                "btc": {"symbol": BTC_SYMBOL, "1h": btc_1h_state, "4h": btc_4h_state},
                "market": {"regime": regime, "perpetual_universe_count": len(universe),
                           "contracts_with_sufficient_data": total,
                           "contracts_without_sufficient_data": len(universe) - total,
                           "bullish_count": bullish, "bearish_count": bearish, "neutral_count": neutral,
                           "bullish_pct": round(bull_pct, 2), "bearish_pct": round(bear_pct, 2),
                           "momentum_dispersion_24h_pct_stddev": round(dispersion, 3),
                           "relative_to_btc": "alts_outperforming" if
                           sum(x.get("relative_strength_vs_btc_pct") or 0 for x in analyzed) / max(total, 1) > 0.5 else
                           ("alts_underperforming" if
                            sum(x.get("relative_strength_vs_btc_pct") or 0 for x in analyzed) / max(total, 1) < -0.5 else "near_parity")},
                "leaders": ranked[:10], "laggards": list(reversed(ranked[-10:])),
                "assets": assets,
                "engine2_handoff": {"scope": "every_active_kraken_futures_perpetual",
                                    "instruction": "Evaluate each symbol independently; market context modifies scoring but is never a hard directional gate.",
                                    "per_symbol_messages": len(assets),
                                    "message_status": "one_record_per_universe_symbol"},
                "data_quality": {"perpetual_universe_count": len(universe),
                                 "requested_candle_symbols": len(symbols),
                                 "successful_asset_records": len(assets),
                                 "candle_fetch_failures": failures,
                                 "btc_4h_candles": len(btc_4h), "btc_1h_candles": len(btc_1h),
                                 "funding_available_count": sum(x["funding_rate"] is not None for x in assets.values()),
                                 "open_interest_available_count": sum(x["open_interest"] is not None for x in assets.values())}}


def write_report(report: dict[str, Any], path: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
