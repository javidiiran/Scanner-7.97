"""NEXUS FUTURES Engine 2 — clean 1H swing-zone discovery and ranking.

Engine 2 discovers location and a modest directional turn confirmation only.
Engine 3 remains the sole owner of entry timing and final signal generation.
"""
from __future__ import annotations

import time
from math import log1p
from typing import Any

from .technical_ratings import TV_INTERVAL_COLUMNS
from .fatigue_guard import evaluate_hourly_fatigue

SCHEMA_VERSION = "nexus.engine2.soft-zone-discovery.v3"
MAX_CANDIDATES = 20
ONE_HOUR_MS = 3_600_000


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _directional(direction: Any) -> bool:
    return str(direction or "").lower() in ("bullish", "bearish")


def _hourly_candles(asset: dict[str, Any]) -> list[dict[str, Any]]:
    """Validated, deduplicated and contiguous closed 1H OHLCV supplied by Engine 1."""
    raw = asset.get("discovery_1h_candles")
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw[-240:]:
        if not isinstance(item, dict):
            continue
        row = {key: _number(item.get(key)) for key in
               ("time", "open", "high", "low", "close", "volume")}
        if any(row[key] is None for key in ("time", "open", "high", "low", "close")):
            continue
        if row["high"] < max(row["open"], row["close"], row["low"]):
            continue
        if row["low"] > min(row["open"], row["close"], row["high"]):
            continue
        row["time"] = int(row["time"])
        row["volume"] = max(0.0, row["volume"] or 0.0)
        rows.append(row)
    unique = {row["time"]: row for row in rows}
    ordered = [unique[key] for key in sorted(unique)][-240:]
    if not ordered:
        return []
    contiguous = [ordered[-1]]
    for row in reversed(ordered[:-1]):
        if contiguous[-1]["time"] - row["time"] != ONE_HOUR_MS:
            break
        contiguous.append(row)
    return list(reversed(contiguous))


def _true_ranges(candles: list[dict[str, Any]]) -> list[float]:
    out = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        out.append(max(c["high"] - c["low"],
                       abs(c["high"] - p["close"]),
                       abs(c["low"] - p["close"])))
    return out


def _e2_atr(candles: list[dict[str, Any]], period: int = 14) -> float | None:
    tr = _true_ranges(candles)
    return sum(tr[-period:]) / period if len(tr) >= period else None


def _e2_dmi_adx(candles: list[dict[str, Any]], period: int = 14) -> dict[str, float | None]:
    if len(candles) < period * 2 + 1:
        return {"plus_di": None, "minus_di": None, "adx": None}
    plus_dm, minus_dm, tr = [], [], []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        up, down = c["high"] - p["high"], p["low"] - c["low"]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
        tr.append(max(c["high"] - c["low"], abs(c["high"] - p["close"]),
                      abs(c["low"] - p["close"])))
    ps, ms, ts = sum(plus_dm[:period]), sum(minus_dm[:period]), sum(tr[:period])
    dx = []
    for i in range(period, len(tr)):
        ps += plus_dm[i] - ps / period
        ms += minus_dm[i] - ms / period
        ts += tr[i] - ts / period
        pdi, mdi = (100 * ps / ts, 100 * ms / ts) if ts else (0.0, 0.0)
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0)
    if len(dx) < period:
        return {"plus_di": None, "minus_di": None, "adx": None}
    adx = sum(dx[:period]) / period
    for value in dx[period:]:
        adx = (adx * (period - 1) + value) / period
    return {
        "plus_di": 100 * ps / ts if ts else 0.0,
        "minus_di": 100 * ms / ts if ts else 0.0,
        "adx": adx,
    }


def _e2_efficiency_ratio(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    w = closes[-period-1:]
    path = sum(abs(w[i] - w[i-1]) for i in range(1, len(w)))
    return abs(w[-1] - w[0]) / path if path else 0.0


def _e2_rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    changes = [closes[i] - closes[i-1] for i in range(1, len(closes))]
    gains, losses = [max(x, 0.0) for x in changes], [max(-x, 0.0) for x in changes]
    ag, al = sum(gains[:period]) / period, sum(losses[:period]) / period
    for i in range(period, len(gains)):
        ag = (ag * (period-1) + gains[i]) / period
        al = (al * (period-1) + losses[i]) / period
    return 100.0 if al == 0 and ag > 0 else 50.0 if al == 0 else 100 - 100/(1 + ag/al)


def _ema(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    result = [value]
    for x in values[period:]:
        value = alpha*x + (1-alpha)*value
        result.append(value)
    return result


def _e2_macd(closes: list[float]) -> dict[str, float | None]:
    if len(closes) < 35:
        return {"line": None, "signal": None, "histogram": None, "histogram_previous": None}
    fast, slow = _ema(closes, 12), _ema(closes, 26)
    line = [a-b for a, b in zip(fast[-len(slow):], slow)]
    sig = _ema(line, 9)
    if not sig:
        return {"line": None, "signal": None, "histogram": None, "histogram_previous": None}
    return {"line": line[-1], "signal": sig[-1], "histogram": line[-1]-sig[-1],
            "histogram_previous": line[-2]-sig[-2] if len(sig) > 1 else None}


def _e2_cmf(candles: list[dict[str, Any]], period: int = 20) -> float | None:
    rows = candles[-period:]
    if len(rows) < period:
        return None
    volume_sum = sum(row.get("volume") or 0.0 for row in rows)
    if volume_sum <= 0:
        return None
    flow = 0.0
    for row in rows:
        span = row["high"] - row["low"]
        multiplier = ((2*row["close"] - row["high"] - row["low"]) / span) if span > 0 else 0.0
        flow += multiplier * (row.get("volume") or 0.0)
    return flow / volume_sum


def _aligned(direction: str, plus: Any, minus: Any) -> bool | None:
    p, m = _number(plus), _number(minus)
    if p is None or m is None:
        return None
    return p > m if direction == "bullish" else m > p


def _approx_volume_profile(candles: list[dict[str, Any]], bins_count: int = 48) -> dict[str, Any]:
    """OHLCV-distributed volume-at-price approximation; not trade-level VP."""
    low = min(row["low"] for row in candles)
    high = max(row["high"] for row in candles)
    if high <= low:
        return {"poc": None, "hvn": [], "bin_size": None}
    size = (high-low)/bins_count
    bins = [0.0]*bins_count
    for row in candles:
        first = max(0, min(bins_count-1, int((row["low"]-low)/size)))
        last = max(0, min(bins_count-1, int((row["high"]-low)/size)))
        count = last-first+1
        for index in range(first, last+1):
            bins[index] += (row.get("volume") or 0.0)/count
    peak = max(bins)
    if peak <= 0:
        return {"poc": None, "hvn": [], "bin_size": size}
    poc_index = bins.index(peak)
    hvn = [low+(i+0.5)*size for i, value in enumerate(bins) if value >= peak*0.70]
    return {"poc": low+(poc_index+0.5)*size, "hvn": hvn, "bin_size": size}


def _hourly_swing_zone(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """Discover 1H supply/demand areas from repeated price interaction, without pivot confirmation.

    Engine 2 owns location discovery only. Pivot confirmation and entry timing
    are deliberately deferred to Engine 3. Price proximity is a continuous
    score: candidates up to 2 ATR from the box remain eligible for ranking.
    """
    if direction not in ("bullish", "bearish"):
        return {"qualified": False, "reason": "btc_1h_direction_unavailable"}
    candles = _hourly_candles(asset)
    price = _number(asset.get("last_price")) or _number(asset.get("last_closed_price"))
    if len(candles) < 80 or price is None or price <= 0:
        return {"qualified": False, "reason": "insufficient_closed_1h_ohlcv"}
    atr = _e2_atr(candles, 14)
    if atr is None or atr <= 0:
        return {"qualified": False, "reason": "hourly_atr_unavailable"}

    window = candles[-168:]
    side = "low" if direction == "bullish" else "high"
    profile = _approx_volume_profile(window)
    # Collect repeated tests of price areas. This is deliberately not a pivot
    # detector: no left/right-bar confirmation or delayed pivot admission.
    observations = []
    for i, bar in enumerate(window):
        level = bar["low"] if side == "low" else bar["high"]
        observations.append({"index": i, "price": level})
    observations.sort(key=lambda x: x["price"])

    clusters = []
    for point in observations:
        target = next((item for item in clusters
                       if abs(item["mean"] - point["price"]) <= 0.45 * atr), None)
        if target is None:
            target = {"points": [], "mean": point["price"]}
            clusters.append(target)
        target["points"].append(point)
    for cluster in clusters:
        chronological = sorted(cluster["points"], key=lambda x: x["index"])
        independent = []
        for point in chronological:
            if independent and point["index"] - independent[-1]["index"] < 4:
                # Keep the most extreme price from one continuous visit.
                old = independent[-1]
                if ((side == "low" and point["price"] < old["price"]) or
                        (side == "high" and point["price"] > old["price"])):
                    independent[-1] = point
            else:
                independent.append(point)
        cluster["points"] = independent
        cluster["mean"] = (sum(x["price"] for x in independent) / len(independent)
                           if independent else 0.0)

    candidates = []
    nearby_outside_box = False
    for cluster in clusters:
        points = sorted(cluster["points"], key=lambda x: x["index"])
        if not points:
            continue
        level = cluster["mean"]
        age = len(window) - 1 - points[-1]["index"]
        if age > 120:
            continue
        inward_width = max(0.45 * atr, min(0.85 * atr, 0.0075 * price))
        outward_buffer = 0.12 * atr
        if side == "low":
            low_box, high_box = level - outward_buffer, level + inward_width
            invalidated = any(x["close"] < low_box - 0.20 * atr
                              for x in window[points[-1]["index"] + 1:])
            location = "1h_support"
        else:
            low_box, high_box = level - inward_width, level + outward_buffer
            invalidated = any(x["close"] > high_box + 0.20 * atr
                              for x in window[points[-1]["index"] + 1:])
            location = "1h_resistance"
        if invalidated:
            continue

        reactions = []
        for point in points:
            future = window[point["index"] + 1:min(len(window), point["index"] + 9)]
            if not future:
                continue
            reaction = ((max(x["high"] for x in future) - point["price"]) / atr
                        if side == "low" else
                        (point["price"] - min(x["low"] for x in future)) / atr)
            reactions.append(max(0.0, reaction))
        avg_reaction = sum(reactions) / len(reactions) if reactions else 0.0
        touch_score = 18.0 * _clamp(len(points) / 4.0)
        reaction_score = 14.0 * _clamp(avg_reaction / 1.8)
        freshness_score = 10.0 * _clamp(1.0 - age / 120.0)
        profile_prices = ([profile["poc"]] if profile.get("poc") is not None else []) + profile.get("hvn", [])
        profile_distance = min((abs(level - value) / atr for value in profile_prices), default=None)
        volume_score = 14.0 * _clamp(1.0 - profile_distance / 0.9) if profile_distance is not None else 0.0

        displacement = 0.0
        for j in range(max(0, points[-1]["index"] - 16), min(len(window) - 2, points[-1]["index"] + 1)):
            base = window[j]
            follow = window[j + 1:j + 4]
            if not follow:
                continue
            impulse = ((max(x["close"] for x in follow) - base["high"]) / atr
                       if side == "low" else
                       (base["low"] - min(x["close"] for x in follow)) / atr)
            displacement = max(displacement, impulse)
        displacement_score = 12.0 * _clamp(displacement / 1.5)

        anchor_rows = window[points[-1]["index"]:]
        v_sum = sum(x.get("volume") or 0.0 for x in anchor_rows)
        avwap = (sum(((x["high"] + x["low"] + x["close"]) / 3) * (x.get("volume") or 0.0)
                     for x in anchor_rows) / v_sum) if v_sum > 0 else None
        avwap_dist = abs(level - avwap) / atr if avwap is not None else None
        vwap_score = 7.0 * _clamp(1.0 - avwap_dist) if avwap_dist is not None else 0.0
        fib_segment = window[max(0, points[-1]["index"] - 72):points[-1]["index"] + 1]
        fib = None
        if fib_segment:
            if side == "low":
                hi = max(x["high"] for x in fib_segment)
                fib = hi - 0.618 * (hi - level)
            else:
                lo = min(x["low"] for x in fib_segment)
                fib = lo + 0.618 * (level - lo)
        fib_dist = abs(level - fib) / atr if fib is not None else None
        fib_score = 7.0 * _clamp(1.0 - fib_dist / 0.9) if fib_dist is not None else 0.0

        # Engine 2 admits a coin only while its live price is actually inside
        # the 1H support/resistance box. Near-zone prices remain unselected;
        # otherwise Engine 3 would immediately invalidate them on the same rule.
        distance = max(0.0, (low_box - price) / atr if price < low_box
                       else (price - high_box) / atr if price > high_box else 0.0)
        if distance > 0.0:
            if distance <= 2.0:
                nearby_outside_box = True
            continue
        proximity_score = 18.0
        structural_score = (touch_score + reaction_score + freshness_score +
                            volume_score + displacement_score + vwap_score + fib_score)
        score = min(100.0, structural_score + proximity_score)
        if score < 18.0:
            continue

        candidates.append({
            "qualified": True, "timeframe": "1h", "location": location,
            "zone_low": low_box, "zone_high": high_box, "level": level,
            "pivot_price": None, "pivot_type": None, "pivot_shape": "price_interaction_cluster",
            "age_bars": age, "age_minutes": age * 60, "distance_atr": distance,
            "atr": atr, "price": price, "touch_count": len(points),
            "average_rejection_atr": avg_reaction, "zone_score": round(score, 2),
            "zone_strength": round(structural_score, 2),
            "selection_score": round(score + 5 * _clamp(1 - age / 120), 3),
            "last_pivot_index": None, "supply_demand_zone": None,
            "market_indicators": {
                "approx_volume_profile_poc": profile.get("poc"),
                "approx_volume_profile_hvn": profile.get("hvn", []),
                "zone_to_volume_profile_atr": profile_distance,
                "anchored_vwap": avwap, "zone_to_anchored_vwap_atr": avwap_dist,
                "fibonacci_0_618": fib, "zone_to_fibonacci_atr": fib_dist,
                "displacement_atr": displacement,
                "independent_price_tests": len(points), "lookback_hours": len(window),
                "pivot_confirmation": "deferred_to_engine3",
            },
            "price_position": "inside_box" if distance == 0 else
                              "above_box" if price > high_box else "below_box",
            "reason": None if distance == 0 else "near_1h_support_box" if side == "low"
                      else "near_1h_resistance_box",
        })
    if not candidates:
        return {"qualified": False, "reason": (
            "price_not_inside_1h_zone" if nearby_outside_box else "no_structural_1h_price_area"
        )}
    return max(candidates, key=lambda x: x["selection_score"])


def _hourly_reversal(asset: dict[str, Any], direction: str,
                     zone: dict[str, Any] | None = None) -> dict[str, Any]:
    """Moderate 1H directional-turn confirmation; at least 2 of 4 clues."""
    candles = _hourly_candles(asset)
    if len(candles) < 40:
        return {"qualified": False, "continuation_confirmed": False, "reason": "insufficient_confirmation_history"}
    closes = [x["close"] for x in candles]
    last, prev = candles[-1], candles[-2]
    rsi_now, rsi_prev = _e2_rsi(closes, 14), _e2_rsi(closes[:-1], 14)
    macd_now, macd_prev = _e2_macd(closes), _e2_macd(closes[:-1])
    cmf = _e2_cmf(candles, 20)
    # Candle must show directional response, but a small body is not disqualifying.
    candle_ok = last["close"] > prev["close"] if direction == "bullish" else last["close"] < prev["close"]
    rsi_ok = (rsi_now is not None and rsi_prev is not None and
              (rsi_now > rsi_prev and rsi_now >= 35 if direction == "bullish"
               else rsi_now < rsi_prev and rsi_now <= 65))
    hist, old_hist = macd_now.get("histogram"), macd_now.get("histogram_previous")
    macd_ok = (hist is not None and old_hist is not None and
               (hist > old_hist if direction == "bullish" else hist < old_hist))
    cmf_ok = cmf is not None and (cmf > -0.05 if direction == "bullish" else cmf < 0.05)
    checks = {"price_action": bool(candle_ok), "rsi_turn": bool(rsi_ok),
              "macd_histogram_turn": bool(macd_ok), "cmf_pressure": bool(cmf_ok)}
    momentum_count = int(checks["rsi_turn"])+int(checks["macd_histogram_turn"])
    count = sum(checks.values())
    confirmed = count >= 2 and momentum_count >= 1
    return {
        "qualified": confirmed, "continuation_confirmed": confirmed,
        "confirmation_count": count, "confirmations": checks,
        "rsi14": rsi_now, "cmf20": cmf,
        "macd_histogram": hist, "macd_histogram_previous": old_hist,
        "reason": None if confirmed else "waiting_for_two_moderate_turn_confirmations",
    }


def _intraday_swing_zone(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """15m/30m swings are optional confluence, never a discovery gate."""
    tfs = asset.get("timeframes") or {}
    expected = "low" if direction == "bullish" else "high"
    found = []
    for tf in ("15m", "30m"):
        frame = tfs.get(tf) or {}
        swing = frame.get("swing_trigger") or {}
        if frame.get("status") == "ok" and swing.get("qualified") is True and swing.get("pivot_type") == expected:
            found.append({"timeframe": tf, "qualified": True, "pivot_price": swing.get("pivot_price")})
    return found[0] if found else {"qualified": False}


def _timeframe_quality(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    daily = asset.get("daily_trend") or {}
    h1 = (asset.get("timeframes") or {}).get("1h") or {}
    h4 = (asset.get("timeframes") or {}).get("4h") or {}
    daily_adx = _number(daily.get("adx14") or (daily.get("dmi_adx14") or {}).get("adx"))
    daily_er = _number(daily.get("efficiency_ratio_14d") or daily.get("efficiency_ratio_7d"))
    h1_dmi = h1.get("dmi_adx14") or {}
    h1_adx = _number(h1_dmi.get("adx"))
    h1_er = _number(h1.get("efficiency_ratio_14"))
    d_align = _aligned(direction, daily.get("plus_di14", (daily.get("dmi_adx14") or {}).get("plus_di")),
                       daily.get("minus_di14", (daily.get("dmi_adx14") or {}).get("minus_di")))
    h_align = _aligned(direction, h1_dmi.get("plus_di"), h1_dmi.get("minus_di"))
    daily_strength = 0.5*_clamp((daily_adx or 0)/40)+0.5*(daily_er or 0)
    hourly_strength = 0.5*_clamp((h1_adx or 0)/40)+0.5*(h1_er or 0)
    daily_strength *= 1.0 if d_align is True else 0.55 if d_align is None else 0.25
    hourly_strength *= 1.0 if h_align is True else 0.55 if h_align is None else 0.25
    return {
        "score": round(100*(0.55*daily_strength+0.45*hourly_strength), 2),
        "daily": {"adx": daily_adx, "er": daily_er, "di_aligned": d_align},
        "1h": {"adx": h1_adx, "er": h1_er, "di_aligned": h_align},
        "4h": {"direction": h4.get("direction"), "trend_score": h4.get("trend_score")},
    }


def _asset_score(asset: dict[str, Any], max_quote_volume: float,
                 daily_leader: bool = False, btc_timing: dict[str, Any] | None = None,
                 direction_override: str | None = None) -> dict[str, Any]:
    """Rank BTC-aligned 1H support/resistance zones with live price inside the box."""
    symbol = str(asset.get("symbol") or "UNKNOWN").upper()
    direction = direction_override if _directional(direction_override) else "unknown"
    price = _number(asset.get("last_price")) or _number(asset.get("last_closed_price"))
    candles = _hourly_candles(asset)
    quote_volume = _number((asset.get("derivatives") or {}).get("quote_volume_24h"))
    zone = _hourly_swing_zone(asset, direction) if _directional(direction) else {"qualified": False, "reason": "btc_1h_direction_unavailable"}
    # Engine 2 admits only an in-box location. Pivot/reversal confirmation
    # belongs to Engine 3 and must not veto an otherwise valid in-box candidate.
    reversal = {
        "qualified": False, "continuation_confirmed": False,
        "confirmation_count": 0, "reason": "pivot_and_reversal_deferred_to_engine3",
    }
    fatigue = evaluate_hourly_fatigue(candles, direction) if _directional(direction) else {"status": "unknown", "score": None, "blocked": False, "reversal_confirmed": False}
    tfs = asset.get("timeframes") or {}
    h1, h4 = tfs.get("1h") or {}, tfs.get("4h") or {}
    rejects = []
    if asset.get("data_status") != "ok":
        rejects.append("asset_data_unavailable")
    if fatigue.get("status") == "unknown":
        rejects.append("hourly_fatigue_data_unavailable")
    elif fatigue.get("blocked"):
        rejects.append("hourly_fatigue_guard_blocked")
    if len(candles) < 80:
        rejects.append("insufficient_closed_1h_ohlcv")
    if price is None or price <= 0:
        rejects.append("live_price_unavailable")
    # In the 1D scanner, BTC daily direction is the market permission.
    # Each candidate must independently confirm that same direction on BOTH
    # its own closed 1H and 4H trend frames; neutral/unknown is not alignment.
    if _directional(direction):
        if str(h1.get("direction") or "").lower() != direction:
            rejects.append("asset_1h_trend_not_aligned_with_permitted_direction")
        if str(h4.get("direction") or "").lower() != direction:
            rejects.append("asset_4h_trend_not_aligned_with_permitted_direction")
    if not zone.get("qualified"):
        rejects.append(zone.get("reason") or "no_1h_price_area")


    # Score the opportunity only after both location and early-turn evidence.
    quality = _timeframe_quality(asset, direction) if _directional(direction) else {
        "score": 0.0, "daily": {}, "1h": {}, "4h": {},
    }
    daily = asset.get("daily_trend") or {}
    daily_return = _number(daily.get("return_24h_pct"))
    aligned_return = (daily_return or 0.0) * (1 if direction == "bullish" else -1)
    # Daily ADX/ER and hourly ADX/ER are major ranking features, not gates.
    daily_adx_er = 0.5*_clamp((quality["daily"].get("adx") or 0)/40)+0.5*(quality["daily"].get("er") or 0)
    hourly_adx_er = 0.5*_clamp((quality["1h"].get("adx") or 0)/40)+0.5*(quality["1h"].get("er") or 0)
    mover_score = 10.0*_clamp(max(0.0, aligned_return)/12.0)
    adx_er_score = 18.0*daily_adx_er+12.0*hourly_adx_er
    zone_score = 25.0*_clamp((zone.get("zone_score") or 0)/100.0)
    confirmation_score = 20.0*_clamp((reversal.get("confirmation_count") or 0)/4.0)
    h1_confluence = 4.0 if h1.get("direction") == direction else 2.0 if not _directional(h1.get("direction")) else 0.0
    h4_confluence = 4.0 if h4.get("direction") == direction else 2.0 if not _directional(h4.get("direction")) else 0.0
    trend_confluence = h1_confluence + h4_confluence
    liquidity_score = 5.0*(_clamp(log1p(max(0.0, quote_volume))/log1p(max_quote_volume)) if quote_volume and max_quote_volume > 0 else 0.0)
    ratings = (asset.get("technical_rating") or {}).get("ratings") or {}
    expected = "BULLISH" if direction == "bullish" else "BEARISH"
    rating_score = 0.0
    for tf, weight in (("1h", 1.5), ("4h", 1.0), ("1d", 0.5)):
        value = str(ratings.get(tf) or "").upper()
        rating_score += weight if value == expected else weight*0.5 if value not in ("BULLISH", "BEARISH") else 0.0
    rating_score = min(3.0, rating_score)
    total = min(100.0, mover_score+adx_er_score+zone_score+confirmation_score+trend_confluence+liquidity_score+rating_score)
    components = {
        "aligned_daily_return_24h": round(mover_score, 3),
        "daily_adx_er": round(18*daily_adx_er, 3),
        "hourly_adx_er": round(12*hourly_adx_er, 3),
        "daily_adx_er_priority": round(100.0*daily_adx_er + 50.0*hourly_adx_er, 3),
        "zone_quality": round(zone_score, 3),
        "turn_confirmation": round(confirmation_score, 3),
        "1h_trend_confluence": h1_confluence,
        "4h_trend_confluence": h4_confluence,
        "liquidity": round(liquidity_score, 3),
        "technical_rating": round(rating_score, 3),
        "daily_adx": quality["daily"].get("adx"),
        "daily_er": quality["daily"].get("er"),
        "hourly_adx": quality["1h"].get("adx"),
        "hourly_er": quality["1h"].get("er"),
        "aligned_24h_return_pct": round(aligned_return, 4),
    }
    micro = _intraday_swing_zone(asset, direction) if _directional(direction) else {"qualified": False}
    if micro.get("qualified"):
        components["15m_30m_swing_bonus"] = 1.0
        total = min(100.0, total+1.0)
    else:
        components["15m_30m_swing_bonus"] = 0.0

    box = {
        "qualified": bool(zone.get("qualified")), "timeframe": "1h",
        "pivot_timeframe": "engine3", "price_box_atr_timeframe": "1h",
        "location": zone.get("location"), "pivot_price": None,
        "pivot_age_bars": None, "pivot_age_minutes": None,
        "allowed_price_box_low": zone.get("zone_low"), "allowed_price_box_high": zone.get("zone_high"),
        "supply_demand_zone_low": zone.get("zone_low"), "supply_demand_zone_high": zone.get("zone_high"),
        "current_price": price, "distance_atr": zone.get("distance_atr"),
        "zone_score": zone.get("zone_score"), "pivot_shape": "deferred_to_engine3",
        "price_box_rule": "live_price_must_be_inside_fixed_1h_support_resistance_box; pivot_confirmation_deferred_to_engine3",
    }
    return {
        "symbol": symbol, "direction": direction,
        "phase": "bullish_support_turn" if direction == "bullish" else "bearish_resistance_turn",
        "score": round(total, 2), "eligible": not rejects,
        "rejection_reasons": list(dict.fromkeys(rejects)),
        "evaluation_status": "scored", "evidence": [
            key for key, ok in (reversal.get("confirmations") or {}).items() if ok
        ],
        "components": components, "trend_quality": quality,
        "hourly_fatigue_guard": fatigue,
        "daily": {
            "adx14": quality["daily"].get("adx"), "efficiency_ratio_7d": daily.get("efficiency_ratio_7d"),
            "efficiency_ratio_14d": quality["daily"].get("er"),
            "return_24h_pct": daily_return, "trend_stage": daily.get("trend_stage"),
            "atr_pct": daily.get("atr_pct"),
        },
        "hourly": {
            "direction": direction, "asset_1h_trend_direction": h1.get("direction"),
            "trend_score": h1.get("trend_score") or 0,
            "return_1h_pct": (h1.get("momentum_pct") or {}).get("1bar"),
            "four_hour_direction": h4.get("direction"),
            "four_hour_trend_score": h4.get("trend_score") or 0,
        },
        "discovery_setup": {
            "timeframe": "1h" if zone.get("qualified") else None, "zone": zone,
            "swing_trigger": {"qualified": bool(reversal.get("qualified")),
                              "timeframe": "1h", "reversal_confirmation": reversal,
                              "confirmation_count": reversal.get("confirmation_count")},
            "micro_timeframe_confirmation": micro, "entry_timeframe_owner": "engine3",
        },
        "entry_setup": {"ready": False, "watchlist_only_until_engine3_trigger": True,
                        "type": "1h_support_buy" if direction == "bullish" else "1h_resistance_sell"},
        "quote_volume_24h": quote_volume, "daily_return_24h_pct": daily_return,
        "technical_rating": {tf: ratings.get(tf) for tf in TV_INTERVAL_COLUMNS},
        "daily_leader": bool(daily_leader),
        "swing_setup": box,
        "btc_timing_context": btc_timing or {},
    }


class TrendIntelligenceEngine:
    """Engine 2: BTC 1D permission -> in-zone 1H discovery -> top-20 ranking."""

    @staticmethod
    def _btc_gate(context: dict[str, Any]) -> dict[str, Any]:
        """Use BTC daily direction alone as the market permission; stage is informational."""
        btc = context.get("btc") or {}
        daily = btc.get("daily_trend") or {}
        direction = str(daily.get("direction") or "unknown").lower()
        stage = str(daily.get("trend_stage") or "unknown").lower()
        reasons: list[str] = []

        if daily.get("status") != "ok":
            reasons.append("btc_daily_data_unavailable")
        if direction not in ("bullish", "bearish"):
            reasons.append("btc_daily_has_no_directional_trend")

        last_closed = daily.get("last_closed_candle_time")
        try:
            stamp = float(last_closed)
            if stamp < 10_000_000_000:
                stamp *= 1000
            age_ms = int(time.time() * 1000) - int(stamp)
        except (TypeError, ValueError, OverflowError):
            age_ms = None
        if age_ms is None or age_ms < -5 * 60 * 1000 or age_ms > 48 * 3600 * 1000:
            reasons.append("btc_daily_data_stale")

        # BTC permission is direction-only. Keep lifecycle stage for reporting,
        # but never use it to block discovery when the daily direction is bullish/bearish.

        reasons = list(dict.fromkeys(reasons))
        stage_fa = {
            "developing": "ابتدای روند",
            "persistent": "وسط روند",
            "late_or_extended": "انتهای روند",
            "range_or_choppy": "رنج",
            "neutral": "خنثی",
        }.get(stage, "نامشخص")
        consistency = _number(daily.get("directional_consistency_7d"))
        return {
            "active": not reasons,
            "direction": direction if direction in ("bullish", "bearish") else None,
            "stage": stage,
            "stage_fa": stage_fa,
            "confidence": round(consistency * 100.0, 1) if consistency is not None else None,
            "timeframe": "1d",
            "last_closed_candle_time": last_closed,
            "rejection_reasons": reasons,
        }

    def run(self, engine1_context: dict[str, Any]) -> dict[str, Any]:
        assets = engine1_context.get("assets") or {}
        btc_gate = self._btc_gate(engine1_context)
        direction = btc_gate.get("direction")
        gate_active = bool(btc_gate.get("active"))
        scoring_assets = {
            key: value for key, value in assets.items()
            if isinstance(value, dict) and value.get("data_status") == "ok"
        } if gate_active else {}
        volumes = [_number((x.get("derivatives") or {}).get("quote_volume_24h"))
                   for x in scoring_assets.values()]
        max_volume = max((x for x in volumes if x is not None and x > 0), default=0.0)

        movers = [(key, _number(((x.get("daily_trend") or {}).get("return_24h_pct"))))
                  for key, x in scoring_assets.items()]
        aligned = [(k, v) for k, v in movers if v is not None and
                   ((direction == "bullish" and v > 0) or (direction == "bearish" and v < 0))]
        daily_leaders = {k for k, _ in sorted(
            aligned, key=lambda item: abs(item[1]), reverse=True)[:10]}

        evaluations = []
        for key, asset in scoring_assets.items():
            item = _asset_score(asset, max_volume, key in daily_leaders, direction_override=direction)
            item["source_key"] = str(key)
            item["btc_direction"] = direction
            evaluations.append(item)
        for key, asset in assets.items():
            if key not in scoring_assets:
                evaluations.append({
                    "symbol": str((asset or {}).get("symbol") or key).upper(),
                    "source_key": str(key), "direction": direction or "unknown",
                    "phase": "skipped_by_btc_1h_gate", "score": None, "eligible": False,
                    "evaluation_status": "not_scored",
                    "rejection_reasons": list(btc_gate.get("rejection_reasons") or ["asset_data_unavailable"]),
                    "evidence": [], "daily": {}, "hourly": {}, "quote_volume_24h": None,
                })
        eligible = [x for x in evaluations if x.get("eligible") is True]
        daily_top = set(id(x) for x in sorted(
            eligible, key=lambda x: float((x.get("components") or {}).get("daily_adx_er", 0.0)), reverse=True)[:10])
        for item in eligible:
            item["daily_mover_top10_aligned"] = bool(item.get("daily_leader"))
            item["daily_adx_er_top10"] = id(item) in daily_top
            item["priority_bonus"] = (5.0 if item["daily_mover_top10_aligned"] else 0.0) + (
                3.0 if item["daily_adx_er_top10"] else 0.0)
            item["score_before_priority_bonus"] = item["score"]
            item["score"] = round(min(100.0, item["score"]+item["priority_bonus"]), 2)
        eligible.sort(key=lambda x: (
            bool(x.get("daily_mover_top10_aligned")),
            (x.get("components") or {}).get("daily_adx_er", 0.0),
            x.get("score", 0.0),
            (x.get("components") or {}).get("zone_quality", 0.0),
            x.get("quote_volume_24h") or 0.0,
        ), reverse=True)
        selected = eligible[:MAX_CANDIDATES]
        for rank, item in enumerate(selected, 1):
            item["rank"] = rank
            item["btc_direction"] = direction

        rejection_counts = {}
        zone_rejections = {}
        for item in evaluations:
            for reason in item.get("rejection_reasons") or []:
                rejection_counts[reason] = rejection_counts.get(reason, 0)+1
            zone = (item.get("discovery_setup") or {}).get("zone") or {}
            if item.get("evaluation_status") == "scored" and not zone.get("qualified"):
                reason = zone.get("reason") or "zone_not_qualified"
                zone_rejections[reason] = zone_rejections.get(reason, 0)+1

        return {
            "schema_version": SCHEMA_VERSION, "engine": "btc_1h_soft_zone_discovery_ranker",
            "generated_at": engine1_context.get("generated_at"),
            "source_schema": engine1_context.get("schema_version"),
            "btc_gate": btc_gate,
            "btc_timing_alarm": {"role": "informational_only", "near_level": False,
                                 "trigger_confirmed": False, "direction": direction},
            "market_direction_gate": {
                "active": gate_active,
                "market_state": f"btc_bullish_{btc_gate.get('timeframe', '1h')}" if direction == "bullish" and gate_active else
                                f"btc_bearish_{btc_gate.get('timeframe', '1h')}" if direction == "bearish" and gate_active else f"btc_{btc_gate.get('timeframe', '1h')}_gate_closed",
                "dominant_direction": direction if gate_active else None,
                "excluded_before_scoring_count": len(assets)-len(scoring_assets),
                "policy": f"BTC {str(btc_gate.get('timeframe') or '1h').upper()} direction is the sole permitted direction. Engine 2 discovers 1H support/resistance price-interaction areas and scores proximity smoothly up to 2 ATR; no confirmed pivot or reversal is required. Engine 3 owns pivot, reversal and entry confirmation. Daily/1H ADX-ER, 24h aligned change, zone quality and liquidity rank candidates.",
            },
            "selection_policy": {
                "max_selected": MAX_CANDIDATES, "discovery_timeframe": "1h",
                "entry_timeframe_owner": "engine3",
                "ranking_priority": [f"BTC_{str(btc_gate.get('timeframe') or '1h').upper()}_direction", "1h_price_interaction_area", "soft_price_proximity_up_to_2_ATR",
                                     "aligned_24h_return",
                                     "daily_and_hourly_ADX_ER", "zone_quality", "liquidity"],
                "score_weights": {"aligned_24h_return": 10, "daily_adx_er": 18,
                                  "hourly_adx_er": 12, "zone_quality": 25,
                                  "turn_confirmation": 20, "4h_confluence": 8,
                                  "liquidity": 5, "technical_rating": 3},
                "note": "The box is rebuilt each Engine 1 cycle from repeated 1H price interactions, ATR, approximate OHLCV volume profile, displacement, anchored VWAP and Fibonacci confluence. Price may be inside or up to 2 ATR away, with distance scored continuously. Pivot/reversal confirmation is deferred to Engine 3.",
            },
            "universe_count": len(assets), "scored_count": len(scoring_assets),
            "eligible_count": len(eligible), "selected_count": len(selected),
            "selection_diagnostics": {
                "scored_count": len(scoring_assets), "eligible_count": len(eligible),
                "rejection_counts": rejection_counts, "zone_rejection_counts": zone_rejections,
                "selection_cap": MAX_CANDIDATES,
                "selection_note": "Fewer than 20 is valid; no weak candidates are added to fill the list.",
            },
            "selected_top_20": selected, "all_asset_evaluations": evaluations,
            "daily_leader_review": {
                "policy": "Top 10 same-direction 24h movers and top 10 daily ADX/ER are ranking bonuses only.",
                "gainers": [{"symbol": k, "return_24h_pct": v} for k, v in sorted(
                    [(k,v) for k,v in movers if v is not None and v>0], key=lambda x:x[1], reverse=True)[:10]],
                "losers": [{"symbol": k, "return_24h_pct": v} for k,v in sorted(
                    [(k,v) for k,v in movers if v is not None and v<0], key=lambda x:x[1])[:10]],
                "wave2_watchlist": [],
            },
            "handoff_to_engine3": {
                "instruction": f"Engine 2 hands off BTC-{str(btc_gate.get('timeframe') or '1h').upper()}-direction candidates with a valid 1H price-interaction area and soft proximity score. Engine 3 confirms pivots, reversal, entry timing and final signal.",
                "candidate_symbols": [x["symbol"] for x in selected],
                "wave2_review_symbols": [],
            },
        }
