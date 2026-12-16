"""NEXUS FUTURES Engine 2 coin-discovery sub-engine.

This module selects and ranks candidates only. Engine 3 remains responsible for
15m/5m/1m entry timing and final signal confirmation.
"""
from __future__ import annotations

import time
from math import log1p
from typing import Any

from .technical_ratings import TV_INTERVAL_COLUMNS

SCHEMA_VERSION = "nexus.engine2.trend-rank.v1"
MAX_CANDIDATES = 20


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _directional(value: Any) -> bool:
    return value in ("bullish", "bearish")


def _aligned(direction: str, plus_di: Any, minus_di: Any) -> bool | None:
    plus, minus = _number(plus_di), _number(minus_di)
    if plus is None or minus is None:
        return None
    return plus > minus if direction == "bullish" else minus > plus


def _hourly_zone(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """Find a confirmed 1h demand/support or supply/resistance location."""
    tfs = asset.get("timeframes") or {}
    h1 = tfs.get("1h") or {}
    structure = h1.get("structure") or {}
    swing = structure.get("swing") or {}
    price = _number(asset.get("last_price")) or _number(asset.get("last_closed_price"))
    atr = _number(h1.get("atr14"))
    if atr is None or atr <= 0 or price is None or price <= 0:
        return {"qualified": False, "reason": "hourly_price_or_atr_unavailable"}

    if direction == "bearish":
        level = _number(swing.get("latest_swing_high"))
        age = _number(swing.get("swing_high_age_bars"))
        distance = _number(swing.get("distance_to_swing_high_atr"))
        valid = swing.get("sell_swing_valid") is True
        location = "1h_supply_resistance"
        near_edge = (level is not None and level >= price and 0 <= (level - price) / atr <= 1.5)
        shape_ok = swing.get("trend_state") == "lower_highs_lower_lows"
    else:
        level = _number(swing.get("latest_swing_low"))
        age = _number(swing.get("swing_low_age_bars"))
        distance = _number(swing.get("distance_to_swing_low_atr"))
        valid = swing.get("buy_swing_valid") is True
        location = "1h_demand_support"
        near_edge = (level is not None and level <= price and 0 <= (price - level) / atr <= 1.5)
        shape_ok = swing.get("trend_state") == "higher_highs_higher_lows"

    # Engine 1's swing_valid flag already requires a confirmed 1h pivot,
    # correct directional structure and proximity. Keep a defensive age/range
    # check here so malformed or stale pivots cannot enter the discovery list.
    age_ok = age is not None and 2 <= age <= 12
    distance_ok = distance is not None and 0 <= distance <= 1.5
    qualified = bool(valid and shape_ok and age_ok and distance_ok and near_edge)
    return {
        "qualified": qualified,
        "reason": None if qualified else "no_confirmed_1h_countertrend_zone",
        "location": location,
        "level": level,
        "age_bars": age,
        "distance_atr": distance,
        "atr": atr,
        "price": price,
        "near_edge": bool(near_edge),
        "structure_state": swing.get("trend_state"),
        "range_high": _number(structure.get("range_high")),
        "range_low": _number(structure.get("range_low")),
    }


def _hourly_reversal(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """Confirm that the multi-hour countertrend correction is turning back."""
    h1 = ((asset.get("timeframes") or {}).get("1h") or {})
    macd = h1.get("macd_12_26_9") or {}
    hist = _number(macd.get("histogram"))
    prev_hist = _number(macd.get("histogram_previous"))
    line = _number(macd.get("line"))
    prev_line = _number(macd.get("line_previous"))
    rsi = _number(h1.get("rsi14"))
    rsi_prev = _number(h1.get("rsi14_previous", h1.get("rsi_previous")))
    rsi_signal = _number(h1.get("rsi_signal", h1.get("rsi_signal_line", h1.get("rsi_ma"))))
    rsi_signal_prev = _number(h1.get("rsi_signal_previous", h1.get("rsi_signal_line_previous")))
    dmi = h1.get("dmi_adx14") or {}
    di_aligned = _aligned(direction, dmi.get("plus_di"), dmi.get("minus_di"))

    if direction == "bearish":
        macd_turn = hist is not None and prev_hist is not None and hist < prev_hist
        line_turn = line is not None and prev_line is not None and line < prev_line
        rsi_cross = (rsi is not None and rsi_prev is not None and rsi_signal is not None
                     and rsi_signal_prev is not None and rsi < rsi_signal and rsi_prev >= rsi_signal_prev)
        rsi_signal_turn = (rsi_signal is not None and rsi_signal_prev is not None
                           and rsi_signal < rsi_signal_prev)
        rsi_zone = rsi is not None and 40 <= rsi <= 68
    else:
        macd_turn = hist is not None and prev_hist is not None and hist > prev_hist
        line_turn = line is not None and prev_line is not None and line > prev_line
        rsi_cross = (rsi is not None and rsi_prev is not None and rsi_signal is not None
                     and rsi_signal_prev is not None and rsi > rsi_signal and rsi_prev <= rsi_signal_prev)
        rsi_signal_turn = (rsi_signal is not None and rsi_signal_prev is not None
                           and rsi_signal > rsi_signal_prev)
        rsi_zone = rsi is not None and 32 <= rsi <= 60

    # Prefer the RSI/signal-line turn or cross when that series is supplied;
    # MACD line/histogram turning is the compatible fallback in today's snapshot.
    # DI is corroboration, not a hard gate.
    momentum_turn = bool(macd_turn or line_turn or rsi_cross or rsi_signal_turn)
    qualified = momentum_turn and rsi_zone
    return {
        "qualified": qualified,
        "momentum_turn": momentum_turn,
        "macd_histogram_turn": bool(macd_turn),
        "macd_line_turn": bool(line_turn),
        "rsi_signal_cross": bool(rsi_cross),
        "rsi_signal_turn": bool(rsi_signal_turn),
        "rsi_in_correction_zone": bool(rsi_zone),
        "rsi14": rsi,
        "adx_di_aligned": di_aligned,
        "histogram": hist,
        "histogram_previous": prev_hist,
    }


def _timeframe_quality(asset: dict[str, Any], direction: str) -> dict[str, Any]:
    """Build ranking evidence only; never use quality metrics as admission gates."""
    daily = asset.get("daily_trend") or {}
    tfs = asset.get("timeframes") or {}
    h1 = tfs.get("1h") or {}
    h6 = tfs.get("6h") or {}

    daily_adx = _number(daily.get("adx14"))
    daily_er_values = [
        x for x in (_number(daily.get("efficiency_ratio_7d")),
                    _number(daily.get("efficiency_ratio_14d"))) if x is not None
    ]
    daily_er = sum(daily_er_values) / len(daily_er_values) if daily_er_values else None

    h1_dmi = h1.get("dmi_adx14") or {}
    h1_adx = _number(h1_dmi.get("adx"))
    h1_er = _number(h1.get("efficiency_ratio_14"))
    h1_atr_pct = _number(h1.get("atr_pct"))
    h1_six_bar_move = _number((h1.get("momentum_pct") or {}).get("6bar"))
    h1_er_source = "native_1h"
    if h1_er is None and h1_six_bar_move is not None and h1_atr_pct is not None and h1_atr_pct > 0:
        h1_er = _clamp(abs(h1_six_bar_move) / max(6.0 * h1_atr_pct, 1e-9))
        h1_er_source = "derived_from_1h_six_bar_return_and_atr"

    # Prefer actual 6h metrics when supplied. The current Engine 1 snapshot
    # does not carry raw 1h candles or a 6h frame, so its six-hour proxy uses
    # the 1h six-bar return and 1h ATR. It is explicitly marked as a proxy;
    # it is not misrepresented as independently calculated 6h ADX/ER.
    h6_adx = _number((h6.get("dmi_adx14") or {}).get("adx"))
    h6_er = _number(h6.get("efficiency_ratio_14"))
    h6_atr_pct = _number(h6.get("atr_pct"))
    h6_source = "native_6h"
    if h6_adx is None and h6_er is None:
        h6_source = "derived_1h_six_bar_proxy"
        h6_adx = h1_adx
        six_bar_move = _number((h1.get("momentum_pct") or {}).get("6bar"))
        if six_bar_move is not None and h1_atr_pct is not None and h1_atr_pct > 0:
            # Bounded directional efficiency proxy: larger net six-bar move
            # relative to the six-bar ATR envelope implies a cleaner move.
            h6_er = _clamp(abs(six_bar_move) / max(6.0 * h1_atr_pct, 1e-9))
        h6_atr_pct = h1_atr_pct

    def di_factor(adx: float | None, plus: Any, minus: Any) -> float:
        aligned = _aligned(direction, plus, minus)
        if aligned is False:
            return 0.35
        if aligned is None:
            return 0.70
        return 1.0

    def trend_quality(adx: float | None, er: float | None,
                      atr_pct: float | None, factor: float) -> float:
        adx_part = _clamp((adx or 0.0) / 35.0)
        er_part = _clamp(er or 0.0)
        # ATR% is a normalized noise penalty, not a preference for a flat asset.
        # It rewards efficient directional movement with controlled volatility.
        volatility_part = 1.0 - _clamp((atr_pct or 0.0) / 12.0)
        return factor * (0.35 * adx_part + 0.45 * er_part + 0.20 * volatility_part)

    daily_factor = di_factor(daily_adx, daily.get("plus_di14"), daily.get("minus_di14"))
    h1_factor = di_factor(h1_adx, h1_dmi.get("plus_di"), h1_dmi.get("minus_di"))
    h6_dmi = h6.get("dmi_adx14") or {}
    h6_factor = di_factor(h6_adx, h6_dmi.get("plus_di"), h6_dmi.get("minus_di")) if h6_dmi else h1_factor

    daily_quality = trend_quality(daily_adx, daily_er, _number(daily.get("atr_pct")), daily_factor)
    h6_quality = trend_quality(h6_adx, h6_er, h6_atr_pct, h6_factor)
    h1_quality = trend_quality(h1_adx, h1_er, h1_atr_pct, h1_factor)
    # Equal contribution across the three requested horizons.
    total = 100.0 * (daily_quality + h6_quality + h1_quality) / 3.0
    return {
        "score": round(total, 3),
        "daily": {"adx": daily_adx, "er": daily_er, "atr_pct": _number(daily.get("atr_pct")),
                  "quality": round(daily_quality, 4), "source": "daily_profile"},
        "6h": {"adx": h6_adx, "er": h6_er, "atr_pct": h6_atr_pct,
               "quality": round(h6_quality, 4), "source": h6_source},
        "1h": {"adx": h1_adx, "er": h1_er, "atr_pct": h1_atr_pct,
               "quality": round(h1_quality, 4), "source": h1_er_source},
        "policy": "ranking_only_after_all_discovery_conditions_pass",
    }


def _asset_score(asset: dict[str, Any], max_quote_volume: float,
                 daily_leader: bool = False) -> dict[str, Any]:
    """Discover a 1h countertrend correction ending at a directional zone."""
    symbol = asset.get("symbol", "unknown")
    daily = asset.get("daily_trend") or {}
    tfs = asset.get("timeframes") or {}
    h1, h4 = tfs.get("1h") or {}, tfs.get("4h") or {}
    direction = h1.get("direction", "unknown")
    price = _number(asset.get("last_price")) or _number(asset.get("last_closed_price"))
    quote_volume = _number((asset.get("derivatives") or {}).get("quote_volume_24h"))
    rejects: list[str] = []
    evidence: list[str] = []

    if asset.get("data_status") != "ok":
        rejects.append("asset_hourly_data_unavailable")
    if h1.get("status") != "ok" or h4.get("status") != "ok":
        rejects.append("insufficient_1h_or_4h_confirmation")
    if not _directional(direction):
        rejects.append("no_directional_1h_trend")
    if h4.get("direction") != direction:
        rejects.append("4h_does_not_confirm_1h_direction")
    if price is None or price <= 0:
        rejects.append("live_price_unavailable")

    zone = _hourly_zone(asset, direction) if _directional(direction) else {"qualified": False}
    trigger = _hourly_reversal(asset, direction) if _directional(direction) else {"qualified": False}
    if not zone.get("qualified"):
        rejects.append(zone.get("reason") or "no_confirmed_1h_countertrend_zone")
    if not trigger.get("qualified"):
        rejects.append("1h_correction_end_trigger_not_confirmed")

    # Daily profile is context for ranking, not a substitute for 1h direction.
    if daily.get("late_or_extended") or daily.get("trend_stage") in ("late", "late_or_extended"):
        rejects.append("daily_profile_late_or_overextended")

    quality = _timeframe_quality(asset, direction) if _directional(direction) else {
        "score": 0.0, "daily": {}, "6h": {}, "1h": {},
        "policy": "ranking_only_after_all_discovery_conditions_pass",
    }

    swing = ((h1.get("structure") or {}).get("swing") or {})
    dmi = h1.get("dmi_adx14") or {}
    di_aligned = _aligned(direction, dmi.get("plus_di"), dmi.get("minus_di")) if _directional(direction) else None
    trend_strength = abs(_number(h1.get("trend_score")) or 0.0)
    h4_strength = abs(_number(h4.get("trend_score")) or 0.0)
    zone_distance = _number(zone.get("distance_atr")) or 99.0
    zone_age = _number(zone.get("age_bars")) or 99.0

    # These are secondary tie-breakers after eligibility, not discovery gates.
    zone_quality = 12.0 * _clamp(1.0 - zone_distance / 1.5)
    freshness = 6.0 * _clamp(1.0 - max(0.0, zone_age - 2.0) / 10.0)
    trend_alignment = 6.0 * _clamp(trend_strength / 100.0) + 4.0 * _clamp(h4_strength / 100.0)
    di_points = 3.0 if di_aligned is True else 1.0 if di_aligned is None else 0.0
    liquidity_points = (
        2.0 * log1p(max(0.0, quote_volume)) / log1p(max_quote_volume)
        if quote_volume is not None and max_quote_volume > 0 else 0.0
    )
    rating_map = ((asset.get("technical_rating") or {}).get("ratings") or {})
    expected = "BULLISH" if direction == "bullish" else "BEARISH"
    opposite = "BEARISH" if direction == "bullish" else "BULLISH"
    rating_points = 0.0
    for tf, weight in (("1h", 1.5), ("4h", 1.0), ("1d", 0.5)):
        value = str(rating_map.get(tf) or "").upper()
        rating_points += weight if value == expected else 0.0 if value == opposite else weight / 2.0

    total = min(100.0, quality["score"] * 0.65 + zone_quality + freshness
                + trend_alignment + di_points + liquidity_points + rating_points)
    if zone.get("qualified"):
        evidence.append("confirmed_1h_supply_resistance" if direction == "bearish"
                        else "confirmed_1h_demand_support")
    if trigger.get("qualified"):
        evidence.append("1h_countertrend_correction_turning_back_to_main_trend")
    if di_aligned is True:
        evidence.append("1h_directional_DI_confirmation")
    if daily_leader:
        evidence.append("daily_mover_secondary_context")

    phase = "bearish_correction_near_resistance" if direction == "bearish" else "bullish_correction_near_support"
    return {
        "symbol": symbol,
        "direction": direction,
        "phase": phase,
        "score": round(total, 2),
        "eligible": not rejects,
        "rejection_reasons": list(dict.fromkeys(rejects)),
        "evidence": evidence,
        "components": {
            "multi_timeframe_adx_er_smoothness": quality["score"],
            "zone_quality": round(zone_quality, 3),
            "zone_freshness": round(freshness, 3),
            "1h_4h_trend_alignment": round(trend_alignment, 3),
            "1h_di_confirmation": di_points,
            "liquidity": round(liquidity_points, 3),
            "technical_rating_confluence": round(rating_points, 3),
        },
        "trend_quality": quality,
        "daily": {key: daily.get(key) for key in (
            "adx14", "efficiency_ratio_7d", "efficiency_ratio_14d",
            "directional_consistency_7d", "return_3d_pct", "return_5d_pct",
            "return_7d_pct", "atr_pct", "trend_stage", "rsi14")},
        "hourly": {
            "direction": direction,
            "trend_score": h1.get("trend_score") or 0,
            "return_1h_pct": (h1.get("momentum_pct") or {}).get("1bar"),
            "four_hour_direction": h4.get("direction", "unknown"),
            "four_hour_trend_score": h4.get("trend_score") or 0,
        },
        "discovery_setup": {
            "timeframe": "1h",
            "zone": zone,
            "correction_end_trigger": trigger,
            "requires_4h_confirmation": True,
            "entry_timeframe_owner": "engine3",
        },
        "entry_setup": {
            "ready": False,
            "watchlist_only_until_engine3_trigger": True,
            "type": "1h_supply_resistance_sell" if direction == "bearish" else "1h_demand_support_buy",
        },
        "quote_volume_24h": quote_volume,
        "daily_return_24h_pct": daily.get("return_24h_pct"),
        "technical_rating": {tf: rating_map.get(tf) for tf in TV_INTERVAL_COLUMNS},
        "daily_leader": daily_leader,
        "wave2_review": False,
        "swing_setup": {
            "qualified": bool(zone.get("qualified")),
            "timeframe": "1h",
            "pivot_timeframe": "1h",
            "price_box_atr_timeframe": "1h",
            "price_box_rule": "fixed_admission_1h_supply_demand_box_until_live_price_exit",
            "location": zone.get("location"),
            "pivot_price": zone.get("level"),
            "pivot_age_bars": zone.get("age_bars"),
            "distance_atr": zone.get("distance_atr"),
            "trend_state": swing.get("trend_state"),
            "allowed_price_box_low": (
                round(float(zone["level"]) - 1.5 * float(zone["atr"]), 10)
                if direction == "bearish" and _number(zone.get("level")) is not None
                and _number(zone.get("atr")) is not None else
                round(float(zone["level"]), 10)
                if direction == "bullish" and _number(zone.get("level")) is not None else None
            ),
            "allowed_price_box_high": (
                round(float(zone["level"]), 10)
                if direction == "bearish" and _number(zone.get("level")) is not None else
                round(float(zone["level"]) + 1.5 * float(zone["atr"]), 10)
                if direction == "bullish" and _number(zone.get("level")) is not None
                and _number(zone.get("atr")) is not None else None
            ),
            "current_price": price,
        },
    }


class TrendIntelligenceEngine:
    """Engine 2 discovery sub-engine: BTC-aligned 1h zone and correction-end ranking."""

    @staticmethod
    def _btc_gate(context: dict[str, Any]) -> dict[str, Any]:
        """Keep the existing BTC daily permission gate unchanged."""
        btc = context.get("btc") or {}
        daily = btc.get("daily_trend") or {}
        direction = daily.get("direction")
        raw_stage = daily.get("trend_stage")
        stage_map = {
            "developing": "early", "persistent": "middle",
            "late_or_extended": "late", "range_or_choppy": "range",
            "neutral": "range",
        }
        stage = stage_map.get(raw_stage, "unknown")
        reasons: list[str] = []
        if daily.get("status") != "ok":
            reasons.append("btc_daily_data_unavailable")
        last_closed = daily.get("last_closed_candle_time")
        try:
            age_ms = int(time.time() * 1000) - int(float(last_closed)) if last_closed is not None else None
        except (TypeError, ValueError, OverflowError):
            age_ms = None
        if age_ms is None or age_ms < 0 or age_ms > 48 * 3600 * 1000:
            reasons.append("btc_daily_data_stale")
        if direction not in ("bullish", "bearish"):
            reasons.append("btc_daily_has_no_directional_trend")
        if daily.get("range_like") or stage == "range":
            reasons.append("btc_daily_is_neutral_or_range")
        elif daily.get("late_or_extended") or stage == "late":
            reasons.append("btc_daily_trend_is_late")
        elif stage not in ("early", "middle"):
            reasons.append("btc_daily_trend_stage_unavailable")
        reasons = list(dict.fromkeys(reasons))
        return {
            "active": not reasons,
            "direction": direction if direction in ("bullish", "bearish") else None,
            "stage": stage,
            "stage_fa": "ابتدای روند" if stage == "early" else "میانه روند" if stage == "middle" else "انتهای روند" if stage == "late" else "رنج / نامشخص",
            "confidence": None,
            "timeframe": "1d",
            "last_closed_candle_time": last_closed,
            "rejection_reasons": reasons,
        }

    def run(self, engine1_context: dict[str, Any]) -> dict[str, Any]:
        assets = engine1_context.get("assets") or {}
        btc_gate = self._btc_gate(engine1_context)
        btc_direction = btc_gate.get("direction")
        gate_active = bool(btc_gate.get("active"))

        def preliminary_direction(asset: dict[str, Any]) -> str:
            tfs = asset.get("timeframes") or {}
            h1, h4 = tfs.get("1h") or {}, tfs.get("4h") or {}
            direction = h1.get("direction")
            return direction if _directional(direction) and h4.get("direction") == direction else "unknown"

        scoring_assets = {
            key: asset for key, asset in assets.items()
            if gate_active and preliminary_direction(asset) == btc_direction
        }
        skipped = []
        for key, asset in assets.items():
            if key in scoring_assets:
                continue
            skipped.append({
                "symbol": asset.get("symbol", key),
                "source_key": str(key),
                "direction": preliminary_direction(asset),
                "phase": "skipped_by_btc_regime_gate",
                "score": None,
                "eligible": False,
                "evaluation_status": "not_scored",
                "rejection_reasons": list(btc_gate.get("rejection_reasons") or ["asset_direction_does_not_match_btc"]),
                "evidence": [],
                "daily": {},
                "hourly": {},
                "quote_volume_24h": (asset.get("derivatives") or {}).get("quote_volume_24h"),
                "daily_leader": False,
                "wave2_review": False,
            })

        volumes = [
            _number((asset.get("derivatives") or {}).get("quote_volume_24h"))
            for asset in scoring_assets.values()
        ]
        max_volume = max((value for value in volumes if value is not None and value > 0), default=0.0)
        movers = [
            (key, _number((asset.get("daily_trend") or {}).get("return_24h_pct")))
            for key, asset in scoring_assets.items()
        ]
        valid_movers = [(key, value) for key, value in movers if value is not None]
        top_gainers = sorted((x for x in valid_movers if x[1] > 0), key=lambda x: x[1], reverse=True)[:10]
        top_losers = sorted((x for x in valid_movers if x[1] < 0), key=lambda x: x[1])[:10]
        daily_leaders = {key for key, _ in top_gainers + top_losers}

        evaluations = []
        for source_key, asset in scoring_assets.items():
            item = _asset_score(asset, max_volume, source_key in daily_leaders)
            item["source_key"] = str(source_key)
            item["evaluation_status"] = "scored"
            item["btc_direction"] = btc_direction
            evaluations.append(item)
        evaluations.extend(skipped)

        for item in evaluations:
            symbol = str(item.get("symbol") or "").strip().upper()
            if not symbol or symbol == "UNKNOWN":
                item["eligible"] = False
                item.setdefault("rejection_reasons", []).append("invalid_or_unknown_symbol")
            else:
                item["symbol"] = symbol

        eligible = [item for item in evaluations if item.get("eligible") is True]
        # All admission conditions have already passed. ADX/ER/smoothness are
        # ranking dimensions only and cannot admit an otherwise rejected asset.
        eligible.sort(key=lambda item: (
            (item.get("components") or {}).get("multi_timeframe_adx_er_smoothness", 0.0),
            item.get("score", 0.0),
            (item.get("components") or {}).get("zone_quality", 0.0),
            (item.get("components") or {}).get("zone_freshness", 0.0),
            item.get("quote_volume_24h") or 0.0,
        ), reverse=True)
        rejection_counts: dict[str, int] = {}
        for item in evaluations:
            for reason in item.get("rejection_reasons") or []:
                rejection_counts[reason] = rejection_counts.get(reason, 0) + 1

        selected = eligible[:MAX_CANDIDATES]
        for rank, item in enumerate(selected, 1):
            item["rank"] = rank
            item["btc_direction"] = btc_direction

        return {
            "schema_version": SCHEMA_VERSION,
            "engine": "btc_gated_1h_coin_discovery",
            "generated_at": engine1_context.get("generated_at"),
            "source_schema": engine1_context.get("schema_version"),
            "btc_gate": btc_gate,
            "market_direction_gate": {
                "active": gate_active,
                "market_state": "btc_bullish_directional" if btc_direction == "bullish" and gate_active else
                                "btc_bearish_directional" if btc_direction == "bearish" and gate_active else "btc_gate_closed",
                "dominant_direction": btc_direction if gate_active else None,
                "excluded_before_scoring_count": len(skipped),
                "policy": "The existing BTC daily permission gate is unchanged. Asset direction is defined by 1h and confirmed by matching 4h; both must match BTC direction. Asset daily, 6h and 1h ADX/ER/smoothness are ranking-only and never bypass discovery conditions.",
            },
            "selection_policy": {
                "max_selected": MAX_CANDIDATES,
                "discovery_timeframe": "1h",
                "confirmation_timeframe": "4h",
                "entry_timeframe_owner": "engine3",
                "ranking_priority": [
                    "BTC_daily_permission_and_asset_1h_direction_confirmed_by_4h",
                    "confirmed_1h_supply_or_demand_zone_and_countertrend_correction_end_trigger",
                    "daily_6h_1h_ADX_ER_and_normalized_smoothness_among_eligible_only",
                    "zone_quality_freshness_and_trend_strength",
                    "liquidity_and_technical_rating_tiebreakers",
                ],
                "excluded_conditions": [
                    "btc_gate_closed", "asset_direction_opposes_btc",
                    "asset_1h_4h_direction_mismatch", "missing_confirmed_1h_zone",
                    "missing_1h_correction_end_trigger", "late_or_overextended_daily_profile",
                    "insufficient_1h_or_4h_data", "missing_live_price",
                ],
                "timeframe_15m_policy": "not_read_by_engine2_discovery_or_ranking; reserved for engine3 entry timing",
                "score_weights": {
                    "multi_timeframe_adx_er_smoothness": 65,
                    "1h_zone_quality": 12,
                    "1h_zone_freshness": 6,
                    "1h_4h_trend_alignment": 10,
                    "directional_di_confirmation": 3,
                    "liquidity": 2,
                    "technical_rating_confluence": 3,
                },
                "note": "The candidate list is formed only after 1h/4h directional agreement, BTC alignment, a confirmed 1h supply/resistance zone for SELL or demand/support zone for BUY, and a 1h correction-end momentum turn. The 15m timeframe is not accessed in this module.",
            },
            "universe_count": len(assets),
            "scored_count": len(scoring_assets),
            "eligible_count": len(eligible),
            "selected_count": len(selected),
            "selection_diagnostics": {
                "scored_count": len(scoring_assets),
                "eligible_count": len(eligible),
                "rejection_counts": rejection_counts,
                "selection_cap": MAX_CANDIDATES,
                "selection_note": "Fewer than 20 means fewer assets passed all directional, 1h zone and 1h correction-end conditions. ADX/ER and smoothness only rank eligible assets.",
            },
            "selected_top_20": selected,
            "daily_leader_review": {
                "policy": "Daily movers are secondary context only and cannot bypass discovery conditions.",
                "gainers": [{"symbol": key, "return_24h_pct": value} for key, value in top_gainers],
                "losers": [{"symbol": key, "return_24h_pct": value} for key, value in top_losers],
                "wave2_watchlist": [],
            },
            "all_asset_evaluations": evaluations,
            "handoff_to_engine3": {
                "instruction": "Engine 3 owns all entry timing and final signal confirmation. Engine 2 supplies only the BTC-aligned 1h discovery list.",
                "candidate_symbols": [item["symbol"] for item in selected],
                "wave2_review_symbols": [],
            },
        }
