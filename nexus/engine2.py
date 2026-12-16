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
    symbol = asset.get("symbol", "unknown")
    daily = asset.get("daily_trend") or {}
    h1 = (asset.get("timeframes") or {}).get("1h") or {}
    h4 = (asset.get("timeframes") or {}).get("4h") or {}
    quote_volume = (asset.get("derivatives") or {}).get("quote_volume_24h")
    live_price = asset.get("last_price")
    reasons, rejects = [], []
    daily_return_24h = daily.get("return_24h_pct")
    daily_direction = daily.get("direction", "unknown")
    daily_stage = daily.get("trend_stage", "unknown")
    h1dir = h1.get("direction", "unknown")
    h4dir = h4.get("direction", "unknown")
    er7 = daily.get("efficiency_ratio_7d") or 0.0
    emerging = (daily_direction not in ("bullish", "bearish")
                and daily_stage in ("neutral", "developing")
                and h1dir in ("bullish", "bearish") and h4dir == h1dir and er7 >= 0.30)
    direction = daily_direction if daily_direction in ("bullish", "bearish") else (
        h1dir if emerging else "unknown")
    if asset.get("data_status") != "ok" or daily.get("status") != "ok":
        rejects.append("insufficient_daily_or_hourly_history")
    if direction not in ("bullish", "bearish"):
        rejects.append("no_daily_or_emerging_aligned_direction")
    if daily.get("range_like"):
        rejects.append("daily_market_is_range_or_choppy")
    if daily.get("late_or_extended") or daily_stage in ("late_or_extended", "late"):
        rejects.append("daily_trend_is_late_or_overextended")
    if daily_stage in ("range_or_choppy", "range") or (daily_stage == "neutral" and not emerging):
        rejects.append("daily_trend_is_range_or_neutral")
    if daily_direction in ("bullish", "bearish") and daily_stage not in ("developing", "persistent"):
        rejects.append("daily_directional_trend_stage_is_not_early_or_middle")
    if daily_leader and daily.get("late_or_extended"):
        reasons.append("daily_leader_is_not_yet_recovered_from_first_wave_exhaustion")
    if h1.get("status") != "ok" or h4.get("status") != "ok":
        rejects.append("insufficient_1h_or_4h_confirmation")
    if emerging:
        reasons.append("emerging_1h_4h_trend_allowed_before_daily_confirmation")
    if h1dir not in (direction, "neutral"):
        rejects.append("1h_direction_conflicts_with_daily_trend")
    if h4dir not in (direction, "neutral"):
        rejects.append("4h_structure_conflicts_with_daily_trend")
    adx = daily.get("adx14") or 0.0
    er7 = daily.get("efficiency_ratio_7d") or 0.0
    er14 = daily.get("efficiency_ratio_14d") or 0.0
    consistency = daily.get("directional_consistency_7d") or 0.0
    if adx < 16 and er14 < 0.22 and er7 < 0.28:
        rejects.append("daily_trend_strength_and_efficiency_too_low")
    # Low 7D persistence reduces the 25-point daily score, but is not a
    # hard veto: a fresh 1H/4H reversal after a pullback can restart a trend.
    if quote_volume is None or quote_volume <= 0:
        rejects.append("quote_volume_unavailable_or_zero")
    if not isinstance(live_price, (int, float)) or isinstance(live_price, bool) or live_price <= 0:
        rejects.append("live_proposal_price_unavailable")

    # Exactly 25/100 points reward daily directional trend quality and
    # multi-day movement. Counter-direction returns contribute zero.
    plus_di = daily.get("plus_di14")
    minus_di = daily.get("minus_di14")
    di_known = isinstance(plus_di, (int, float)) and isinstance(minus_di, (int, float))
    di_aligned = (plus_di > minus_di if direction == "bullish" else minus_di > plus_di)
    daily_direction_factor = 1.0 if not di_known or di_aligned else 0.0
    daily_adx_points = 8.0 * _clamp(adx / 35.0) * daily_direction_factor
    daily_er_points = 10.0 * _clamp((0.70 * er7 + 0.30 * er14) / 0.55) * daily_direction_factor
    daily_persistence_points = 3.0 * _clamp((consistency - 0.40) / 0.60) * daily_direction_factor
    direction_sign = 1.0 if direction == "bullish" else -1.0
    return_3d = daily.get("return_3d_pct")
    return_5d = daily.get("return_5d_pct")
    return_7d = daily.get("return_7d_pct")
    aligned_3d = direction_sign * float(return_3d) if isinstance(return_3d, (int, float)) else 0.0
    aligned_5d = direction_sign * float(return_5d) if isinstance(return_5d, (int, float)) else 0.0
    aligned_7d = direction_sign * float(return_7d) if isinstance(return_7d, (int, float)) else 0.0
    daily_movement_points = (
        1.0 * _clamp(aligned_3d / 6.0)
        + 1.5 * _clamp(aligned_5d / 10.0)
        + 1.5 * _clamp(aligned_7d / 15.0)
    ) * daily_direction_factor
    daily_directional_momentum_score = (
        daily_adx_points + daily_er_points + daily_persistence_points + daily_movement_points
    )  # /25; ADX/ER credit is zero if daily +DI/-DI contradicts the signal direction

    aligned_1h = h1dir == direction
    aligned_4h = h4dir == direction
    extension = daily.get("extension_from_ema20_atr")
    h1_score = h1.get("trend_score") or 0
    directional_h1 = h1_score if direction == "bullish" else -h1_score
    beginning_of_trend = aligned_1h and aligned_4h and 25 <= directional_h1 < 65

    # Entry location must be either an aligned hourly breakout or a fresh
    # reversal from the favourable edge of the hourly range after a pullback.
    structure = h1.get("structure") or {}
    swing = structure.get("swing") or {}
    swing_qualified = (
        swing.get("buy_swing_valid") is True if direction == "bullish"
        else swing.get("sell_swing_valid") is True
    )
    if not swing_qualified:
        rejects.append("hourly_trend_swing_low_or_high_condition_not_met")
    breakout_aligned = structure.get("breakout") == ("up" if direction == "bullish" else "down")
    range_low, range_high = structure.get("range_low"), structure.get("range_high")
    price_position = None
    if (isinstance(live_price, (int, float)) and isinstance(range_low, (int, float))
            and isinstance(range_high, (int, float)) and range_high > range_low):
        price_position = (live_price - range_low) / (range_high - range_low)
    favourable_zone = (price_position is not None and
                       (price_position <= 0.35 if direction == "bullish" else price_position >= 0.65))
    rsi_1h = h1.get("rsi14")
    macd_1h = h1.get("macd_12_26_9") or {}
    hist = macd_1h.get("histogram")
    previous_hist = macd_1h.get("histogram_previous")
    macd_aligned = isinstance(hist, (int, float)) and hist * direction_sign > 0
    macd_turning = (isinstance(hist, (int, float)) and isinstance(previous_hist, (int, float))
                    and (hist - previous_hist) * direction_sign > 0)
    rsi_recovery_zone = (isinstance(rsi_1h, (int, float)) and
                         (38 <= rsi_1h <= 58 if direction == "bullish" else 42 <= rsi_1h <= 62))
    pullback_reversal_ready = favourable_zone and rsi_recovery_zone and macd_turning
    breakout_ready = breakout_aligned and directional_h1 >= 25 and (macd_aligned or rsi_recovery_zone)
    entry_location_ready = breakout_ready or pullback_reversal_ready
    entry_readiness_score = (
        (10.0 if breakout_aligned else 0.0)
        + (8.0 if favourable_zone else 0.0)
        + (4.0 if rsi_recovery_zone else 0.0)
        + (6.0 if macd_turning else 0.0)
        + (2.0 if macd_aligned else 0.0)
    )
    entry_readiness_score = min(20.0, entry_readiness_score)
    # A mature candidate is admitted only when the daily lifecycle itself says
    # persistent and objective quality/extension checks still support continuation.
    healthy_mid_trend = (
        aligned_1h and aligned_4h and 65 <= directional_h1 < 85
        and daily.get("trend_stage") == "persistent"
        and adx >= 23 and er14 >= 0.30 and er7 >= 0.35
        and consistency >= 0.65
        and (extension is None or extension <= 2.0)
    )
    if beginning_of_trend and entry_location_ready:
        timing = 20.0 if not emerging else 17.0
        phase = "emerging_trend" if emerging else "early_trend"
        reasons.append("fresh_1h_trend_at_beginning_with_4h_confirmation")
    elif healthy_mid_trend and entry_location_ready:
        timing = 16.0
        phase = "healthy_mid_trend"
        reasons.append("exceptionally_healthy_persistent_mid_trend_with_1h_4h_alignment")
    else:
        timing = 0.0
        phase = "not_qualified"
        if not aligned_1h or not aligned_4h:
            rejects.append("1h_and_4h_must_confirm_same_direction")
        elif directional_h1 >= 85:
            rejects.append("trend_is_too_extended_for_safe_continuation_entry")
        elif directional_h1 >= 65 and daily.get("trend_stage") != "persistent":
            rejects.append("mid_trend_requires_persistent_daily_lifecycle")
        elif directional_h1 >= 65:
            rejects.append("mid_trend_quality_or_extension_checks_failed")
        elif (beginning_of_trend or healthy_mid_trend) and not entry_location_ready:
            rejects.append("hourly_price_not_at_favourable_edge_or_aligned_breakout_not_ready")
        else:
            rejects.append("1h_trend_has_not_reached_directional_start_threshold")
    if daily_leader:
        if beginning_of_trend and not daily.get("late_or_extended"):
            phase = "leader_wave2_early"
            timing = max(timing, 22.0)
            reasons.append("daily_leader_recovered_and_a_fresh_early_wave_has_started")
        elif not healthy_mid_trend:
            rejects.append("daily_leader_next_wave_not_at_early_or_healthy_mid_stage")

    smoothness = 8 * _clamp((0.60 * er7 + 0.40 * consistency) / 0.75)
    atr_pct = daily.get("atr_pct")
    volatility_penalty = 0.0
    if atr_pct is not None:
        volatility_penalty = 8 * _clamp((atr_pct - 3.0) / 9.0)
    extension = daily.get("extension_from_ema20_atr")
    extension_penalty = 8 * _clamp(((extension or 0.0) - 1.4) / 2.2)
    if extension is not None and extension > 2.0:
        reasons.append("daily_price_is_extended_from_ema20")
    liquidity = 7 * (log1p(max(0.0, quote_volume or 0.0)) / log1p(max_quote_volume)) if max_quote_volume > 0 else 0.0
    rs = (asset.get("relative_strength_vs_btc") or {}).get("momentum_24h_difference_pct")
    rs_score = 5 * _clamp(0.5 + (rs or 0.0) / 4.0)

    # Reward multi-day movement only when it agrees with the candidate signal.
    # Returns are signed by the proposed direction: bearish declines become
    # positive evidence, while any counter-direction move earns zero credit.
    direction_sign = 1.0 if direction == "bullish" else -1.0
    return_3d = daily.get("return_3d_pct")
    return_5d = daily.get("return_5d_pct")
    return_7d = daily.get("return_7d_pct")
    aligned_3d = direction_sign * float(return_3d) if isinstance(return_3d, (int, float)) else 0.0
    aligned_5d = direction_sign * float(return_5d) if isinstance(return_5d, (int, float)) else 0.0
    aligned_7d = direction_sign * float(return_7d) if isinstance(return_7d, (int, float)) else 0.0
    # Scanner 7.6 / TradingView Recommend.All is an additional multi-timeframe
    # ranking input, not a hard gate. Missing or neutral ratings receive neutral
    # midpoint credit so an external-source outage cannot reject a valid setup.
    rating_map = ((asset.get("technical_rating") or {}).get("ratings") or {})
    expected_rating = "BULLISH" if direction == "bullish" else "BEARISH"
    opposite_rating = "BEARISH" if direction == "bullish" else "BULLISH"
    rating_weights = {"1h": 5.0, "4h": 5.0, "1d": 5.0}
    technical_rating_score = 0.0
    for timeframe, weight in rating_weights.items():
        rating = str(rating_map.get(timeframe) or "").upper()
        if rating == expected_rating:
            technical_rating_score += weight
        elif rating == opposite_rating:
            technical_rating_score += 0.0
        else:
            technical_rating_score += weight / 2.0

    wave2_bonus = 5.0 if daily_leader and phase == "leader_wave2_early" else 0.0
    # Weighted ranking: daily ADX/ER/multi-day alignment 25%, setup timing 20%,
    # entry location/reversal readiness 20%, smoothness 8%, liquidity 7%,
    # relative strength 5%, and multi-timeframe rating 15%.
    total = max(0.0, min(100.0, daily_directional_momentum_score + timing
                         + entry_readiness_score + smoothness + liquidity + rs_score
                         + technical_rating_score + wave2_bonus
                         - volatility_penalty - extension_penalty))
    if direction in ("bullish", "bearish") and not rejects:
        reasons.insert(0, "daily_directional_trend_is_eligible")
        if daily.get("trend_stage") == "persistent":
            reasons.append("multi_day_adx_er_persistence_confirmed")
    return {
        "symbol": symbol, "direction": direction, "phase": phase, "score": round(total, 2),
        "eligible": not rejects, "rejection_reasons": rejects, "evidence": reasons,
        "components": {
            "daily_adx_er_and_directional_movement_25pct": round(daily_directional_momentum_score, 2),
            "daily_adx_points": round(daily_adx_points, 2),
            "daily_er_points": round(daily_er_points, 2),
            "daily_persistence_points": round(daily_persistence_points, 2),
            "daily_directional_movement_points": round(daily_movement_points, 2),
            "daily_direction_factor": daily_direction_factor,
            "daily_directional_momentum": round(daily_directional_momentum_score, 2),
            "early_wave_timing": round(timing, 2),
            "hourly_entry_location_and_reversal_readiness": round(entry_readiness_score, 2),
            "hourly_price_position_in_range": round(price_position, 3) if price_position is not None else None,
            "hourly_breakout_ready": breakout_ready,
            "hourly_pullback_reversal_ready": pullback_reversal_ready,
            "weekly_smoothness": round(smoothness, 2),
            "liquidity": round(liquidity, 2), "relative_strength": round(rs_score, 2),
            "technical_rating_confluence": round(technical_rating_score, 2),
            "volatility_penalty": round(volatility_penalty, 2),
            "extension_penalty": round(extension_penalty, 2),
            "daily_leader_next_wave_bonus": round(wave2_bonus, 2),
        },
        "daily": {k: daily.get(k) for k in (
            "adx14", "efficiency_ratio_7d", "efficiency_ratio_14d",
            "directional_consistency_7d", "directional_days_last_7", "return_3d_pct", "return_5d_pct",
            "return_7d_pct", "atr_pct", "extension_from_ema20_atr", "trend_stage",
            "rsi14")},
        "swing_setup": {
            "qualified": swing_qualified,
            "required_location": "confirmed_swing_low" if direction == "bullish" else "confirmed_swing_high",
            "trend_state": swing.get("trend_state"),
            "swing_high": swing.get("latest_swing_high"),
            "swing_low": swing.get("latest_swing_low"),
            "distance_to_swing_high_atr": swing.get("distance_to_swing_high_atr"),
            "distance_to_swing_low_atr": swing.get("distance_to_swing_low_atr"),
            "swing_high_age_bars": swing.get("swing_high_age_bars"),
            "swing_low_age_bars": swing.get("swing_low_age_bars"),
        },
        "entry_setup": {"ready": entry_location_ready,
                        "type": "aligned_hourly_breakout" if breakout_ready else
                                "pullback_reversal_from_favourable_hourly_zone" if pullback_reversal_ready else "not_ready",
                        "hourly_price_position": price_position,
                        "hourly_rsi14": rsi_1h,
                        "hourly_macd_histogram": hist,
                        "hourly_macd_histogram_previous": previous_hist,
                        "hourly_breakout": structure.get("breakout")},
        "hourly": {"direction": h1dir, "trend_score": h1_score,
                   "return_1h_pct": ((asset.get("timeframes") or {}).get("1h") or {}).get("momentum_pct", {}).get("1bar"),
                   "four_hour_direction": h4dir},
        "quote_volume_24h": quote_volume,
        "daily_return_24h_pct": daily_return_24h,
        "technical_rating": {tf: rating_map.get(tf) for tf in TV_INTERVAL_COLUMNS},
        "daily_leader": daily_leader,
        "wave2_review": daily_leader and phase == "leader_wave2_early",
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
            daily_direction = daily.get("direction")
            if daily_direction in ("bullish", "bearish"):
                return daily_direction
            emerging = (
                h1.get("direction") in ("bullish", "bearish")
                and h4.get("direction") == h1.get("direction")
                and (daily.get("efficiency_ratio_7d") or 0.0) >= 0.30
            )
            return h1.get("direction") if emerging else "unknown"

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
        # Swing location is the mandatory first-stage qualification. Among
        # those candidates, daily directional ADX/ER leads the ranking; the
        # remaining setup-quality score breaks ties and refines the order.
        eligible.sort(key=lambda x: (
            (x.get("components") or {}).get("daily_adx_er_and_directional_movement_25pct", 0.0),
            x.get("score", 0.0), x.get("quote_volume_24h") or 0.0,
        ), reverse=True)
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
                "policy": "Engine 2 scans only when BTC daily_trend direction is bullish or bearish and daily trend_stage is developing (early) or persistent (middle). Daily neutral/range, late, stale or unknown data closes the gate. BTC 1H/4H do not grant or revoke scan permission. All selected assets must match the single BTC daily direction.",
            },
            "selection_policy": {
                "max_selected": MAX_CANDIDATES,
                "ranking_priority": [
                    "mandatory_confirmed_1h_swing_low_for_buy_or_swing_high_for_sell",
                    "daily_directional_ADX_ER_and_multi_day_movement_ranked_first_after_swing_qualification",
                    "early_1h_asset_trend_aligned_with_btc_or_exceptionally_healthy_persistent_mid_trend",
                    "4h_directional_confirmation",
                    "daily_ADX_ER_and_directional_3d_5d_7d_movement_25_percent",
                    "hourly_favourable_price_location_or_aligned_breakout",
                    "hourly_pullback_reversal_RSI_MACD_confirmation",
                    "multi_day_smoothness",
                    "24h_quote_volume_liquidity",
                    "relative_strength_vs_btc",
                ],
                "excluded_conditions": [
                    "btc_gate_closed", "asset_direction_opposes_btc",
                    "asset_not_at_beginning_or_healthy_persistent_mid_trend", "late_or_overextended",
                    "range_or_choppy", "insufficient_data",
                ],
                "score_weights": {"daily_adx_er_and_directional_movement": 25,
                                  "early_or_mid_trend_timing": 20,
                                  "hourly_entry_location_and_reversal_readiness": 20,
                                  "multi_day_smoothness": 8, "liquidity": 7,
                                  "relative_strength_vs_btc": 5,
                                  "technical_rating_confluence": 15},
                "note": "A confirmed 1H swing low in a bullish aligned trend (BUY) or swing high in a bearish aligned trend (SELL) is mandatory. Only after that qualification are candidates ranked first by daily directional ADX/ER and aligned multi-day movement, then by the remaining setup-quality score. This is a watchlist/handoff, not a trade signal. Fewer than twenty are returned when fewer qualify.",
            },
            "universe_count": len(assets),
            "scored_count": len(scoring_assets),
            "eligible_count": len(eligible),
            "selected_count": len(selected),
            "selected_top_20": selected,
            "daily_leader_review": {
                "policy": "Daily leaders are only secondary ranking context; they cannot bypass the BTC daily direction gate or the asset's early-trend requirement.",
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
