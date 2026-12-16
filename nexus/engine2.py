"""NEXUS FUTURES Engine 2: rank early and exceptionally healthy middle-stage trends aligned with BTC daily."""
from __future__ import annotations
from math import log1p
import time
from typing import Any

from .technical_ratings import TV_INTERVAL_COLUMNS

SCHEMA_VERSION = "nexus.engine2.trend-rank.v1"
MAX_CANDIDATES = 20


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _asset_score(asset: dict[str, Any], max_quote_volume: float, daily_leader: bool = False) -> dict[str, Any]:
    """Rank BTC-aligned 1h/4h trends at confirmed 15m/30m counter-swings."""
    symbol = asset.get("symbol", "unknown")
    daily = asset.get("daily_trend") or {}
    tfs = asset.get("timeframes") or {}
    h1, h4 = tfs.get("1h") or {}, tfs.get("4h") or {}
    quote_volume = (asset.get("derivatives") or {}).get("quote_volume_24h")
    live_price = asset.get("last_price")
    reasons: list[str] = []
    rejects: list[str] = []
    daily_direction = daily.get("direction", "unknown")
    daily_stage = daily.get("trend_stage", "unknown")
    h1dir, h4dir = h1.get("direction", "unknown"), h4.get("direction", "unknown")
    er7 = daily.get("efficiency_ratio_7d") or 0.0
    er14 = daily.get("efficiency_ratio_14d") or 0.0
    emerging = (
        daily_direction not in ("bullish", "bearish")
        and daily_stage in ("neutral", "developing")
        and h1dir in ("bullish", "bearish") and h4dir == h1dir and er7 >= 0.30
    )
    # Primary direction comes from 1h and must be confirmed by 4h.
    # Daily ADX/ER remains a ranking factor; it does not override intraday direction.
    direction = h1dir if h1dir in ("bullish", "bearish") and h4dir == h1dir else "unknown"
    direction_sign = 1.0 if direction == "bullish" else -1.0

    # Keep the existing directional/data protections. The old trend-stage,
    # breakout and RSI/MACD entry gates are deliberately not selection gates:
    # Engine 2 ranks a qualified swing location; Engine 3 owns entry timing.
    if asset.get("data_status") != "ok" or daily.get("status") != "ok":
        rejects.append("insufficient_daily_or_hourly_history")
    if direction not in ("bullish", "bearish"):
        rejects.append("no_matching_1h_and_4h_direction")
    if daily.get("late_or_extended") or daily_stage in ("late_or_extended", "late"):
        rejects.append("daily_trend_is_late_or_overextended")
    if h1.get("status") != "ok" or h4.get("status") != "ok":
        rejects.append("insufficient_1h_or_4h_confirmation")
    if h1dir != direction:
        rejects.append("1h_direction_does_not_match_btc_aligned_trend")
    if h4dir != direction:
        rejects.append("4h_confirmation_missing_or_conflicting")
    if quote_volume is None or quote_volume <= 0:
        rejects.append("quote_volume_unavailable_or_zero")
    if not isinstance(live_price, (int, float)) or isinstance(live_price, bool) or live_price <= 0:
        rejects.append("live_proposal_price_unavailable")

    structure = h1.get("structure") or {}
    swing = structure.get("swing") or {}
    # Use the stronger confirmed setup from 15m or 30m. A 30m pivot is
    # built from complete 15m candle pairs in Engine 1, so no partial bar leaks in.
    swing_options = []
    for timeframe, frame_data in (("15m", tfs.get("15m") or {}),
                                  ("30m", tfs.get("30m") or {})):
        trigger_data = frame_data.get("swing_trigger") or {}
        distance_value = trigger_data.get("distance_to_pivot_atr")
        age_minutes = trigger_data.get("pivot_age_minutes")
        swing_options.append((
            1 if trigger_data.get("qualified") is True else 0,
            1 if trigger_data.get("ready") is True else 0,
            int(trigger_data.get("trigger_confirmation_count") or 0),
            1 if (trigger_data.get("smc_break") or {}).get("confirmed") else 0,
            -(float(distance_value) if isinstance(distance_value, (int, float)) else 99.0),
            -(float(age_minutes) if isinstance(age_minutes, (int, float)) else 9999.0),
            1 if timeframe == "30m" else 0,
            timeframe, frame_data, trigger_data,
        ))
    _, _, _, _, _, _, _, swing_timeframe, m15, m15_trigger = max(
        swing_options, key=lambda row: row[:7]
    )
    swing_state = swing.get("trend_state")
    # 1H/4H define direction; 15m/30m defines the local counter-swing area.
    swing_level = m15_trigger.get("pivot_price")
    swing_age = m15_trigger.get("pivot_age_bars")
    swing_age_minutes = m15_trigger.get("pivot_age_minutes")
    swing_age_score_units = (
        float(swing_age_minutes) / 15.0
        if isinstance(swing_age_minutes, (int, float))
        else float(swing_age) if isinstance(swing_age, (int, float)) else None
    )
    intraday_atr = m15.get("atr14")
    live_swing_distance = m15_trigger.get("distance_to_pivot_atr")
    if not isinstance(live_swing_distance, (int, float)):
        live_swing_distance = None
    range_low, range_high = structure.get("range_low"), structure.get("range_high")
    price_position = None
    if (isinstance(live_price, (int, float)) and isinstance(range_low, (int, float))
            and isinstance(range_high, (int, float)) and range_high > range_low):
        price_position = (live_price - range_low) / (range_high - range_low)
    # The 15m detector already verifies pivot age, direction-side validity and
    # ATR proximity. The broader 1H range is a ranking feature, not a hard gate.
    favourable_zone = bool(m15_trigger.get("qualified"))
    swing_qualified = bool(
        m15.get("status") == "ok" and m15_trigger.get("qualified") is True
        and isinstance(swing_age_minutes, (int, float)) and 30 <= swing_age_minutes <= 180
        and isinstance(live_swing_distance, (int, float)) and 0.0 <= live_swing_distance <= 1.5
    )
    swing_box_low = swing_box_high = None
    if (isinstance(swing_level, (int, float)) and not isinstance(swing_level, bool)
            and isinstance(intraday_atr, (int, float)) and not isinstance(intraday_atr, bool)
            and intraday_atr > 0):
        if direction == "bullish":
            swing_box_low = float(swing_level)
            swing_box_high = float(swing_level) + 1.5 * float(intraday_atr)
        else:
            swing_box_low = float(swing_level) - 1.5 * float(intraday_atr)
            swing_box_high = float(swing_level)
    if not swing_qualified:
        rejects.append("15m_or_30m_confirmed_swing_pivot_not_found_or_out_of_zone")

    # Primary rank: directional daily ADX + ER + persistence + aligned
    # multi-day movement. Missing DI is neutral; opposing DI sharply reduces
    # the contribution instead of silently treating it as aligned.
    adx = daily.get("adx14") or 0.0
    consistency = daily.get("directional_consistency_7d") or 0.0
    plus_di, minus_di = daily.get("plus_di14"), daily.get("minus_di14")
    di_known = isinstance(plus_di, (int, float)) and isinstance(minus_di, (int, float))
    di_aligned = (plus_di > minus_di if direction == "bullish" else minus_di > plus_di)
    daily_direction_factor = 1.0 if di_aligned else (0.65 if not di_known else 0.0)
    if daily.get("range_like") or daily_stage in ("range_or_choppy", "range"):
        daily_direction_factor *= 0.50
    daily_adx_points = 12.0 * _clamp(adx / 35.0) * daily_direction_factor
    daily_er_points = 15.0 * _clamp((0.70 * er7 + 0.30 * er14) / 0.55) * daily_direction_factor
    daily_persistence_points = 4.0 * _clamp((consistency - 0.35) / 0.65) * daily_direction_factor
    aligned_returns = []
    for key in ("return_3d_pct", "return_5d_pct", "return_7d_pct"):
        value = daily.get(key)
        aligned_returns.append(direction_sign * float(value) if isinstance(value, (int, float)) else 0.0)
    daily_movement_points = (
        1.0 * _clamp(aligned_returns[0] / 6.0)
        + 1.5 * _clamp(aligned_returns[1] / 10.0)
        + 1.5 * _clamp(aligned_returns[2] / 15.0)
    ) * daily_direction_factor
    daily_directional_momentum_score = (
        daily_adx_points + daily_er_points + daily_persistence_points + daily_movement_points
    )

    # Swing quality is the mandatory qualification and second-largest score
    # block: structure, proximity in ATR units, and freshness of the pivot.
    swing_distance = live_swing_distance
    pivot_shape = m15_trigger.get("pivot_shape")
    swing_structure_points = 10.0 if pivot_shape in ("higher_low", "lower_high") else 7.0 if swing_qualified else 0.0
    swing_distance_points = 8.0 * _clamp(1.0 - float(swing_distance if swing_distance is not None else 99.0) / 1.5)
    swing_freshness_points = 7.0 * _clamp(
        1.0 - float(swing_age_score_units if swing_age_score_units is not None else 99) / 12.0
    )
    swing_quality_score = swing_structure_points + swing_distance_points + swing_freshness_points

    # Reward a clearly established 1H/4H trend in the same direction.
    # Neutral higher timeframes remain eligible, but receive no alignment points.
    htf_alignment_score = 0.0
    for timeframe_data in (h1, h4):
        if timeframe_data.get("direction") == direction:
            trend_strength = abs(float(timeframe_data.get("trend_score") or 0.0))
            htf_alignment_score += 2.5 * _clamp(trend_strength / 75.0)

    pullback_points = 7.0 if favourable_zone else 0.0
    rsi_1h = h1.get("rsi14")
    rsi_recovery_zone = (isinstance(rsi_1h, (int, float)) and
                         (35 <= rsi_1h <= 60 if direction == "bullish" else 40 <= rsi_1h <= 65))
    pullback_points += 3.0 if rsi_recovery_zone else 0.0
    macd = m15.get("macd_12_26_9") or {}
    hist, previous_hist = macd.get("histogram"), macd.get("histogram_previous")
    momentum_confirmation_count = int(m15_trigger.get("momentum_confirmation_count") or 0)
    trigger_confirmation_count = int(m15_trigger.get(
        "trigger_confirmation_count", momentum_confirmation_count
    ) or 0)
    smc_break = m15_trigger.get("smc_break") or {}
    momentum_score = 10.0 * trigger_confirmation_count / 4.0

    volume = m15.get("volume") or {}
    volume_ratio = volume.get("volume_ratio")
    volume_score = 3.0 * _clamp(float(volume_ratio or 0.0) / 2.0)
    liquidity_score = (
        2.0 * log1p(max(0.0, float(quote_volume or 0.0))) / log1p(max_quote_volume)
        if max_quote_volume > 0 else 0.0
    )
    rs = (asset.get("relative_strength_vs_btc") or {}).get("momentum_24h_difference_pct")
    aligned_rs = direction_sign * float(rs) if isinstance(rs, (int, float)) else 0.0
    relative_strength_score = 5.0 * _clamp(0.5 + aligned_rs / 4.0)

    rating_map = ((asset.get("technical_rating") or {}).get("ratings") or {})
    expected_rating = "BULLISH" if direction == "bullish" else "BEARISH"
    opposite_rating = "BEARISH" if direction == "bullish" else "BULLISH"
    rating_weights = {"1h": 2.0, "4h": 1.5, "1d": 1.5}
    technical_rating_score = 0.0
    for timeframe, weight in rating_weights.items():
        rating = str(rating_map.get(timeframe) or "").upper()
        technical_rating_score += weight if rating == expected_rating else (
            0.0 if rating == opposite_rating else weight / 2.0
        )

    total = max(0.0, min(100.0, daily_directional_momentum_score + swing_quality_score
                         + htf_alignment_score + pullback_points + momentum_score + volume_score
                         + liquidity_score + relative_strength_score + technical_rating_score))
    phase = "swing_low_pullback" if direction == "bullish" else "swing_high_pullback"
    if emerging:
        phase = "emerging_" + phase
        reasons.append("emerging_1h_4h_trend_allowed_before_daily_confirmation")
    if swing_qualified:
        reasons.append(f"confirmed_{swing_timeframe}_swing_location_qualified")
    if daily_leader:
        reasons.append("daily_leader_is_secondary_context_only")
    if daily_direction in ("bullish", "bearish") and not rejects:
        reasons.insert(0, "daily_directional_trend_is_eligible")

    return {
        "symbol": symbol, "direction": direction, "phase": phase, "score": round(total, 2),
        "eligible": not rejects, "rejection_reasons": rejects, "evidence": reasons,
        "components": {
            "daily_adx_er_and_directional_movement_35pct": round(daily_directional_momentum_score, 2),
            "daily_adx_er_and_directional_movement_25pct": round(daily_directional_momentum_score, 2),
            "daily_adx_points": round(daily_adx_points, 2),
            "daily_er_points": round(daily_er_points, 2),
            "daily_persistence_points": round(daily_persistence_points, 2),
            "daily_directional_movement_points": round(daily_movement_points, 2),
            "daily_direction_factor": daily_direction_factor,
            "daily_directional_momentum": round(daily_directional_momentum_score, 2),
            "swing_quality_25pct": round(swing_quality_score, 2),
            "swing_quality_30pct": round(swing_quality_score, 2),
            "1h_4h_trend_alignment_5pct": round(htf_alignment_score, 2),
            "swing_structure_points": round(swing_structure_points, 2),
            "swing_distance_points": round(swing_distance_points, 2),
            "swing_freshness_points": round(swing_freshness_points, 2),
            "early_wave_timing": 5.0 if daily_stage == "developing" else 2.0 if daily_stage == "persistent" else 0.0,
            "15m_pivot_shape_bonus": 3.0 if pivot_shape in ("higher_low", "lower_high") else 0.0,
            "15m_trigger_confirmation_bonus": float(trigger_confirmation_count),
            "15m_smc_break_confirmed": bool(smc_break.get("confirmed")),
            "15m_trigger_confirmation_count": trigger_confirmation_count,
            "hourly_entry_location_and_reversal_readiness": round(pullback_points, 2),
            "hourly_price_position_in_range": round(price_position, 3) if price_position is not None else None,
            "hourly_breakout_ready": False,
            "hourly_pullback_reversal_ready": bool(swing_qualified and m15_trigger.get("ready")),
            "15m_swing_trigger_ready": bool(swing_qualified and m15_trigger.get("ready")),
            "15m_momentum_confirmation_count": momentum_confirmation_count,
            "weekly_smoothness": round(8 * _clamp((0.60 * er7 + 0.40 * consistency) / 0.75), 2),
            "liquidity": round(liquidity_score, 2),
            "relative_strength": round(relative_strength_score, 2),
            "technical_rating_confluence": round(technical_rating_score, 2),
            "volatility_penalty": 0.0,
            "extension_penalty": 0.0,
            "daily_leader_next_wave_bonus": 0.0,
        },
        "daily": {k: daily.get(k) for k in (
            "adx14", "efficiency_ratio_7d", "efficiency_ratio_14d",
            "directional_consistency_7d", "directional_days_last_7", "return_3d_pct",
            "return_5d_pct", "return_7d_pct", "atr_pct", "extension_from_ema20_atr",
            "trend_stage", "rsi14")},
        "entry_setup": {
            "ready": bool(swing_qualified and m15_trigger.get("ready")),
            "watchlist_only_until_trigger": not bool(m15_trigger.get("ready")),
            "momentum_turning_toward_trend": bool(trigger_confirmation_count >= 2),
            "trigger_confirmation_count": trigger_confirmation_count,
            "smc_break_confirmed": bool(smc_break.get("confirmed")),
            "smc_break": smc_break,
            "15m_trigger": m15_trigger,
            "swing_trigger": m15_trigger,
            "swing_timeframe": swing_timeframe,
            "reversal_confirmation_required_for_final_entry": True,
            "type": "confirmed_swing_low_pullback" if direction == "bullish" else "confirmed_swing_high_pullback",
            "pivot_timeframe": swing_timeframe,
            "hourly_price_position": price_position, "hourly_rsi14": rsi_1h,
            "swing_macd_histogram": hist, "swing_macd_histogram_previous": previous_hist,
            "swing_sqzmom_histogram": (m15.get("sqzmom_20") or {}).get("histogram"),
            "swing_volume_ratio": volume_ratio,
            "15m_macd_histogram": hist, "15m_macd_histogram_previous": previous_hist,
            "15m_sqzmom_histogram": (m15.get("sqzmom_20") or {}).get("histogram"),
            "15m_volume_ratio": volume_ratio,
            "hourly_breakout": structure.get("breakout"),
        },
        "hourly": {
            "direction": h1dir, "trend_score": h1.get("trend_score") or 0,
            "return_1h_pct": (h1.get("momentum_pct") or {}).get("1bar"),
            "four_hour_direction": h4dir,
        },
        "quote_volume_24h": quote_volume,
        "daily_return_24h_pct": daily.get("return_24h_pct"),
        "technical_rating": {tf: rating_map.get(tf) for tf in TV_INTERVAL_COLUMNS},
        "daily_leader": daily_leader, "wave2_review": False,
        "swing_setup": {
            "qualified": swing_qualified,
            "favourable_range_zone": favourable_zone,
            "initial_admission_max_distance_atr": 1.5,
            "swing_timeframe": swing_timeframe,
            "pivot_timeframe": swing_timeframe,
            "swing_data_status": m15.get("status"),
            "15m_data_status": (tfs.get("15m") or {}).get("status"),
            "swing_trigger_ready": bool(m15_trigger.get("ready")),
            "15m_trigger_ready": bool(m15_trigger.get("ready")),
            "pivot_shape": pivot_shape,
            "pivot_age_minutes": m15_trigger.get("pivot_age_minutes"),
            "momentum_confirmation_count": momentum_confirmation_count,
            "momentum_confirmations": m15_trigger.get("momentum_confirmations") or {},
            "required_location": f"confirmed_{swing_timeframe}_swing_low" if direction == "bullish" else f"confirmed_{swing_timeframe}_swing_high",
            "price_box_rule": f"initial_admission_requires_confirmed_{swing_timeframe}_counter_swing_pivot_within_1_5_{swing_timeframe}_ATR; 1h_range_is_rank_only",
            "allowed_price_box_low": round(swing_box_low, 10) if swing_box_low is not None else None,
            "allowed_price_box_high": round(swing_box_high, 10) if swing_box_high is not None else None,
            "price_box_atr_timeframe": swing_timeframe,
            "current_price": live_price,
            "trend_state": swing_state, "swing_high": swing.get("latest_swing_high"),
            "swing_low": swing.get("latest_swing_low"),
            "intraday_pivot_price": swing_level, "intraday_pivot_type": m15_trigger.get("pivot_type"),
            "intraday_pivot_age_bars": swing_age, "intraday_pivot_distance_atr": live_swing_distance,
            "15m_pivot_price": swing_level, "15m_pivot_type": m15_trigger.get("pivot_type"),
            "15m_pivot_age_bars": swing_age, "15m_pivot_distance_atr": live_swing_distance,
            "distance_to_swing_high_atr": swing.get("distance_to_swing_high_atr"),
            "distance_to_swing_low_atr": swing.get("distance_to_swing_low_atr"),
            "live_distance_to_relevant_swing_atr": round(float(live_swing_distance), 4) if isinstance(live_swing_distance, (int, float)) else None,
            "swing_high_age_bars": swing.get("swing_high_age_bars"),
            "swing_low_age_bars": swing.get("swing_low_age_bars"),
        },
    }


class TrendIntelligenceEngine:
    """Select early or exceptionally healthy persistent mid-trends in BTC daily direction."""

    @staticmethod
    def _btc_gate(context: dict[str, Any]) -> dict[str, Any]:
        """Daily BTC lifecycle is the sole direction and permission gate for Engine 2."""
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
            daily = asset.get("daily_trend") or {}
            tfs = asset.get("timeframes") or {}
            h1, h4 = tfs.get("1h") or {}, tfs.get("4h") or {}
            h1_direction = h1.get("direction")
            h4_direction = h4.get("direction")
            return (
                h1_direction
                if h1_direction in ("bullish", "bearish") and h4_direction == h1_direction
                else "unknown"
            )

        scoring_assets = {
            sym: asset for sym, asset in assets.items()
            if gate_active and preliminary_direction(asset) == btc_direction
        }
        skipped = []
        for sym, asset in assets.items():
            if sym in scoring_assets:
                continue
            skipped.append({
                "symbol": asset.get("symbol", sym), "source_key": str(sym),
                "direction": preliminary_direction(asset),
                "phase": "skipped_by_btc_regime_gate" if not gate_active or preliminary_direction(asset) != btc_direction else "not_scored",
                "score": None, "eligible": False, "evaluation_status": "not_scored",
                "rejection_reasons": (
                    list(btc_gate.get("rejection_reasons") or ["btc_direction_alignment_required"])
                    if not gate_active else ["asset_direction_does_not_match_btc"]
                ),
                "evidence": [], "daily": {}, "hourly": {},
                "quote_volume_24h": (asset.get("derivatives") or {}).get("quote_volume_24h"),
                "daily_leader": False, "wave2_review": False,
            })

        volumes = [(a.get("derivatives") or {}).get("quote_volume_24h")
                   for a in scoring_assets.values()]
        max_volume = max((v for v in volumes if isinstance(v, (int, float)) and v > 0), default=0.0)
        movers = [(sym, (asset.get("daily_trend") or {}).get("return_24h_pct"))
                  for sym, asset in scoring_assets.items()]
        valid_movers = [(sym, float(ret)) for sym, ret in movers if isinstance(ret, (int, float))]
        top_gainers = sorted((x for x in valid_movers if x[1] > 0), key=lambda x: x[1], reverse=True)[:10]
        top_losers = sorted((x for x in valid_movers if x[1] < 0), key=lambda x: x[1])[:10]
        daily_leader_symbols = {sym for sym, _ in top_gainers + top_losers}

        evaluations = []
        if gate_active:
            evaluations = []
            for source_key, asset in scoring_assets.items():
                item = _asset_score(asset, max_volume, source_key in daily_leader_symbols)
                item["source_key"] = str(source_key)
                evaluations.append(item)
            for item in evaluations:
                item["evaluation_status"] = "scored"
                item["btc_direction"] = btc_direction
        evaluations.extend(skipped)

        # Source keys represent independent basket entries. Identical market
        # symbols intentionally remain separate rows and may occupy separate slots.
        for item in evaluations:
            symbol = str(item.get("symbol") or "").strip().upper()
            if not symbol or symbol == "UNKNOWN":
                item["eligible"] = False
                item.setdefault("rejection_reasons", []).append("invalid_or_unknown_symbol")
                continue
            item["symbol"] = symbol
        eligible = [x for x in evaluations if x["eligible"]]
        # A confirmed 15m/30m swing is mandatory. Rank swing trigger quality
        # first, then daily directional ADX/ER history, then total score.
        eligible.sort(key=lambda x: (
            1 if (x.get("entry_setup") or {}).get("ready") else 0,
            int((x.get("entry_setup") or {}).get("trigger_confirmation_count") or 0),
            1 if (x.get("entry_setup") or {}).get("smc_break_confirmed") else 0,
            (x.get("components") or {}).get(
                "swing_quality_25pct",
                (x.get("components") or {}).get("swing_quality_30pct", 0.0),
            ),
            (x.get("components") or {}).get(
                "daily_adx_er_and_directional_movement_35pct",
                (x.get("components") or {}).get("daily_adx_er_and_directional_movement_25pct", 0.0),
            ),
            (x.get("components") or {}).get("1h_4h_trend_alignment_5pct", 0.0),
            x.get("score", 0.0),
            x.get("quote_volume_24h") or 0.0,
        ), reverse=True)
        rejection_counts = {}
        stage_counts = {}
        swing_location_counts = {"qualified": 0, "rejected": 0}
        trigger_ready_count = 0
        trigger_waiting_count = 0
        momentum_confirmation_distribution = {"0": 0, "1": 0, "2": 0, "3": 0, "4": 0}
        fifteen_minute_status_counts = {}
        for item in evaluations:
            stage = (item.get("daily") or {}).get("trend_stage", "not_scored")
            stage_counts[stage] = stage_counts.get(stage, 0) + 1
            if item.get("evaluation_status") == "scored":
                setup = item.get("swing_setup") or {}
                entry = item.get("entry_setup") or {}
                status = str(setup.get("15m_data_status") or "unknown")
                fifteen_minute_status_counts[status] = fifteen_minute_status_counts.get(status, 0) + 1
                if setup.get("qualified"):
                    swing_location_counts["qualified"] += 1
                else:
                    swing_location_counts["rejected"] += 1
                if entry.get("ready"):
                    trigger_ready_count += 1
                elif setup.get("qualified"):
                    trigger_waiting_count += 1
                confirmations = int((item.get("components") or {}).get(
                    "15m_trigger_confirmation_count",
                    (item.get("components") or {}).get("15m_momentum_confirmation_count", 0)
                ) or 0)
                bucket = str(max(0, min(3, confirmations)))
                momentum_confirmation_distribution[bucket] += 1
            for reason in item.get("rejection_reasons") or []:
                rejection_counts[reason] = rejection_counts.get(reason, 0) + 1

        selected = eligible[:MAX_CANDIDATES]
        for index, item in enumerate(selected, 1):
            item["rank"] = index
            item["btc_direction"] = btc_direction

        return {
            "schema_version": SCHEMA_VERSION,
            "engine": "btc_gated_trend_intelligence_brain",
            "generated_at": engine1_context.get("generated_at"),
            "source_schema": engine1_context.get("schema_version"),
            "btc_gate": btc_gate,
            "market_direction_gate": {
                "active": gate_active,
                "market_state": "btc_bullish_directional" if btc_direction == "bullish" and gate_active else
                                "btc_bearish_directional" if btc_direction == "bearish" and gate_active else "btc_gate_closed",
                "dominant_direction": btc_direction if gate_active else None,
                "excluded_before_scoring_count": len(skipped),
                "policy": "The existing BTC daily regime gate remains unchanged and must be active. Each asset direction is taken from 1h and must be confirmed by the same 4h direction; both must match the BTC gate direction. Asset daily ADX/ER is ranking evidence, not the directional source. Daily late/overextended profiles are rejected; daily range/choppy profiles remain eligible with reduced ADX/ER weight if the intraday trend and swing are valid.",
            },
            "selection_policy": {
                "max_selected": MAX_CANDIDATES,
                "ranking_priority": [
                    "existing_BTC_daily_regime_gate_then_asset_1h_direction_confirmed_by_matching_4h",
                    "mandatory_confirmed_15m_or_30m_counter_swing_low_for_buy_or_high_for_sell",
                    "swing_trigger_readiness_confirmation_count_and_SMC_break",
                    "swing_structure_distance_and_normalized_freshness",
                    "daily_directional_ADX_ER_persistence_and_multi_day_movement",
                    "1h_4h_trend_strength",
                    "total_setup_score_liquidity_relative_strength_and_technical_rating",
                ],
                "excluded_conditions": [
                    "btc_gate_closed", "asset_direction_opposes_btc",
                    "asset_1h_4h_direction_mismatch", "no_qualified_15m_or_30m_swing_location",
                    "late_or_overextended", "insufficient_data",
                ],
                "score_weights": {"daily_directional_adx_er_and_movement": 35,
                                  "15m_30m_swing_structure_distance_freshness": 25,
                                  "1h_4h_trend_alignment": 5,
                                  "hourly_pullback_location_and_RSI_context": 10,
                                  "15m_30m_MACD_SQZMOM_volume_and_SMC_trigger": 10,
                                  "volume_and_liquidity": 5,
                                  "relative_strength_vs_btc": 5,
                                  "technical_rating_confluence": 5},
                "note": "Direction is defined by the asset 1h trend, confirmed by matching 4h direction and aligned with the existing BTC regime gate. Daily ADX/ER, persistence and directional multi-day movement rank the candidates. A confirmed 15m or 30m counter-swing pivot is required; MACD histogram, SQZMOM, directional volume/OBV and a closed-candle SMC break rank trigger readiness. Engine 3 retains final entry confirmation.",
            },
            "universe_count": len(assets),
            "scored_count": len(scoring_assets),
            "eligible_count": len(eligible),
            "selected_count": len(selected),
            "selection_diagnostics": {
                "scored_count": len(scoring_assets),
                "eligible_count": len(eligible),
                "rejection_counts": rejection_counts,
                "daily_stage_counts": stage_counts,
                "swing_location_counts": swing_location_counts,
                "15m_30m_trigger_ready_count": trigger_ready_count,
                "15m_trigger_ready_count": trigger_ready_count,
                "15m_30m_watchlist_waiting_trigger_count": trigger_waiting_count,
                "15m_watchlist_waiting_trigger_count": trigger_waiting_count,
                "15m_30m_trigger_confirmation_distribution": momentum_confirmation_distribution,
                "15m_trigger_confirmation_distribution": momentum_confirmation_distribution,
                "15m_smc_break_confirmed_count": sum(
                    1 for item in evaluations
                    if ((item.get("entry_setup") or {}).get("smc_break_confirmed") is True)
                ),
                "15m_data_status_counts": fifteen_minute_status_counts,
                "selection_cap": MAX_CANDIDATES,
                "selection_note": "Fewer than 20 means fewer assets passed the existing BTC regime gate, matching 1h/4h trend direction, data checks and confirmed 15m/30m counter-swing pivot/ATR-zone test. Daily ADX/ER and multi-day directional movement rank candidates; see rejection_counts.",
            },
            "selected_top_20": selected,
            "daily_leader_review": {
                "policy": "Daily leaders are secondary ranking context only; they cannot bypass the unchanged BTC direction gate or the mandatory confirmed 15m swing-pivot qualification.",
                "gainers": [{"symbol": sym, "return_24h_pct": ret} for sym, ret in top_gainers],
                "losers": [{"symbol": sym, "return_24h_pct": ret} for sym, ret in top_losers],
                "wave2_watchlist": [x for x in selected if x.get("phase") == "leader_wave2_early"],
            },
            "all_asset_evaluations": evaluations,
            "handoff_to_engine3": {
                "instruction": "Continuously monitor only active candidates. Engine 3 final signal requires the 15m trigger, 5m alignment, 1m MACD confirmation, and final BTC daily direction alignment; do not add target, reward/risk, live-price-touch or structural-risk gates.",
                "candidate_symbols": [x["symbol"] for x in selected],
                "wave2_review_symbols": [x["symbol"] for x in selected if x.get("wave2_review")],
            },
        }
