"""Directional 1H exhaustion and reversal guard shared by NEXUS Engines 2 and 3."""
from __future__ import annotations

from typing import Any


def _num(value: Any) -> float | None:
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError, OverflowError):
        return None


def _ema(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    current = sum(values[:period]) / period
    out = [current]
    for value in values[period:]:
        current = alpha * value + (1.0 - alpha) * current
        out.append(current)
    return out


def _rsi(values: list[float], period: int = 14) -> list[float]:
    if len(values) <= period:
        return []
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out = [100.0 if avg_loss == 0 and avg_gain else 50.0 if avg_loss == 0
           else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)]
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out.append(100.0 if avg_loss == 0 and avg_gain else 50.0 if avg_loss == 0
                   else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss))
    return out


def _atr(candles: list[dict[str, Any]], period: int = 14) -> float | None:
    tr = []
    for i in range(1, len(candles)):
        row, prev = candles[i], candles[i - 1]
        tr.append(max(row["high"] - row["low"],
                      abs(row["high"] - prev["close"]),
                      abs(row["low"] - prev["close"])))
    return sum(tr[-period:]) / period if len(tr) >= period else None


def _macd_histogram(values: list[float]) -> list[float]:
    fast, slow = _ema(values, 12), _ema(values, 26)
    if not fast or not slow:
        return []
    line = [a - b for a, b in zip(fast[-len(slow):], slow)]
    signal = _ema(line, 9)
    return [line[-len(signal) + i] - signal[i] for i in range(len(signal))] if signal else []


def evaluate_hourly_fatigue(candles: list[dict[str, Any]], direction: str) -> dict[str, Any]:
    """Score directional exhaustion; >=40 is held out of the final list pending review."""
    direction = str(direction or "").lower()
    if direction not in ("bullish", "bearish"):
        return {"status": "unknown", "score": None, "blocked": False,
                "reversal_confirmed": False, "reason": "direction_unavailable"}
    rows = []
    for item in (candles or [])[-240:]:
        if not isinstance(item, dict):
            continue
        row = {key: _num(item.get(key)) for key in ("open", "high", "low", "close", "volume")}
        if any(row[key] is None for key in ("open", "high", "low", "close")):
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]) or row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        row["volume"] = max(0.0, row["volume"] or 0.0)
        rows.append(row)
    if len(rows) < 55:
        return {"status": "unknown", "score": None, "blocked": False,
                "reversal_confirmed": False, "reason": "insufficient_closed_1h_history"}

    closes = [x["close"] for x in rows]
    e20_series = _ema(closes, 20)
    atr = _atr(rows, 14)
    rsi_series = _rsi(closes, 14)
    hist = _macd_histogram(closes)
    if not e20_series or atr is None or atr <= 0 or len(rsi_series) < 4 or len(hist) < 4:
        return {"status": "unknown", "score": None, "blocked": False,
                "reversal_confirmed": False, "reason": "fatigue_indicators_unavailable"}

    last, prev = rows[-1], rows[-2]
    rsi_now, rsi_prev = rsi_series[-1], rsi_series[-2]
    ema20 = e20_series[-1]
    histogram = hist[-1]
    prior_hist = hist[-2]
    components = {}

    # RSI contributes only when an extreme is losing momentum in the trade direction.
    rsi_fade = (rsi_now >= 68 and rsi_now < rsi_prev) if direction == "bullish" else (
        rsi_now <= 32 and rsi_now > rsi_prev)
    rsi_near_fade = (rsi_now >= 62 and rsi_now < rsi_prev) if direction == "bullish" else (
        rsi_now <= 38 and rsi_now > rsi_prev)
    components["rsi_exhaustion"] = 20 if rsi_fade else 10 if rsi_near_fade else 0

    recent_hist = hist[-4:]
    fading = (recent_hist[-1] < recent_hist[-2] < recent_hist[-3]) if direction == "bullish" else (
        recent_hist[-1] > recent_hist[-2] > recent_hist[-3])
    adverse_hist = histogram < 0 if direction == "bullish" else histogram > 0
    components["macd_momentum_fade"] = 20 if fading and histogram * (1 if direction == "bullish" else -1) > 0 else (
        16 if adverse_hist else 10 if fading else 0)

    extension = ((last["close"] - ema20) / atr if direction == "bullish"
                 else (ema20 - last["close"]) / atr)
    components["ema20_atr_extension"] = (20 if extension >= 2.5 else 15 if extension >= 2.0
                                          else 10 if extension >= 1.5 else 0)

    recent = rows[-3:]
    counter_bars = sum(1 for x in recent if (
        x["close"] < x["open"] if direction == "bullish" else x["close"] > x["open"]))
    span = max(1e-12, last["high"] - last["low"])
    adverse_wick = ((min(last["open"], last["close"]) - last["low"]) / span
                     if direction == "bullish" else
                     (last["high"] - max(last["open"], last["close"])) / span)
    components["candle_weakness"] = min(20, counter_bars * 5 + (8 if adverse_wick >= 0.45 else 0))

    # A declining directional push plus opposing money flow adds evidence, not a standalone veto.
    move_now = closes[-1] - closes[-5]
    move_prev = closes[-5] - closes[-9]
    slowing = (move_now < move_prev and move_now > 0) if direction == "bullish" else (
        move_now > move_prev and move_now < 0)
    volume_sum = sum(x["volume"] for x in rows[-20:])
    cmf = (sum((((2*x["close"] - x["high"] - x["low"]) / (x["high"] - x["low"]))
                if x["high"] > x["low"] else 0.0) * x["volume"] for x in rows[-20:]) / volume_sum
           if volume_sum > 0 else None)
    opposing_flow = cmf is not None and (cmf < -0.10 if direction == "bullish" else cmf > 0.10)
    components["trend_pressure_fade"] = min(20, (10 if slowing else 0) + (10 if opposing_flow else 0))

    score = int(min(100, sum(components.values())))
    adverse_momentum = (move_now < 0) if direction == "bullish" else (move_now > 0)
    below_ema = last["close"] < ema20 if direction == "bullish" else last["close"] > ema20
    rsi_turn = rsi_now < rsi_prev if direction == "bullish" else rsi_now > rsi_prev
    macd_cross = (histogram < 0 <= prior_hist) if direction == "bullish" else (
        histogram > 0 >= prior_hist)
    reversal_votes = sum((below_ema, adverse_momentum, rsi_turn, macd_cross))
    reversal = bool(below_ema and reversal_votes >= 3)
    # Scores 40-59 are not admitted to the final 20 until separately reviewed;
    # >=60 is a hard fatigue rejection. A confirmed structural turn always blocks.
    blocked = score >= 40 or reversal
    return {
        "status": "blocked" if score >= 60 or reversal else "caution" if score >= 40 else "healthy",
        "score": score, "blocked": blocked, "reversal_confirmed": reversal,
        "threshold": 40, "hard_block_threshold": 60, "components": components, "rsi14": round(rsi_now, 2),
        "macd_histogram": histogram, "macd_histogram_previous": prior_hist,
        "ema20": ema20, "atr14": atr, "extension_atr": round(extension, 3),
        "cmf20": round(cmf, 4) if cmf is not None else None,
        "reversal_votes": reversal_votes,
        "reason": "hourly_reversal_confirmed" if reversal else
                  "hourly_fatigue_score_at_or_above_60" if score >= 60 else
                  "hourly_fatigue_score_requires_review" if score >= 40 else None,
        "method": "directional_rsi_macd_ema20_atr_candles_and_money_flow_v1",
    }
