"""NEXUS FUTURES Engine 2: select early asset trends in BTC's daily direction."""
from __future__ import annotations
from math import log1p
import time
from typing import Any

from .technical_ratings import TV_INTERVAL_COLUMNS

SCHEMA_VERSION = "nexus.engine2.trend-rank.v1"
MAX_CANDIDATES = 10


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
    h1dir = h1.get("direction", "unknown")
    h4dir = h4.get("direction", "unknown")
    er7 = daily.get("efficiency_ratio_7d") or 0.0
    emerging = (daily_direction not in ("bullish", "bearish")
                and h1dir in ("bullish", "bearish") and h4dir == h1dir and er7 >= 0.30)
    direction = daily_direction if daily_direction in ("bullish", "bearish") else (
        h1dir if emerging else "unknown")
    if asset.get("data_status") != "ok" or daily.get("status") != "ok":
        rejects.append("insufficient_daily_or_hourly_history")
    if direction not in ("bullish", "bearish"):
        rejects.append("no_daily_or_emerging_aligned_direction")
    if daily.get("range_like"):
        rejects.append("daily_market_is_range_or_choppy")
    if daily.get("late_or_extended"):
        rejects.append("daily_trend_is_late_or_overextended")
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
    if consistency < 0.50:
        rejects.append("weak_7d_directional_persistence")
    if quote_volume is None or quote_volume <= 0:
        rejects.append("quote_volume_unavailable_or_zero")
    if not isinstance(live_price, (int, float)) or isinstance(live_price, bool) or live_price <= 0:
        rejects.append("live_proposal_price_unavailable")

    # Weekly path quality receives the strongest historical weight.
    # ER measures net directional travel / total path, so choppy zig-zags score poorly.
    daily_strength = 8 * _clamp(adx / 35.0)
    efficiency = 16 * _clamp((0.70 * er7 + 0.30 * er14) / 0.55)
    persistence = 16 * _clamp((consistency - 0.40) / 0.60)
    daily_quality = daily_strength + efficiency + persistence  # /40

    aligned_1h = h1dir == direction
    aligned_4h = h4dir == direction
    h1_score = h1.get("trend_score") or 0
    directional_h1 = h1_score if direction == "bullish" else -h1_score
    # Asset-level eligibility remains early-only; BTC's middle-phase allowance
    # is implemented separately in TrendIntelligenceEngine._btc_gate.
    beginning_of_trend = aligned_1h and aligned_4h and 25 <= directional_h1 < 65
    if beginning_of_trend:
        timing = 20.0 if not emerging else 17.0
        phase = "emerging_trend" if emerging else "early_trend"
        reasons.append("fresh_1h_trend_at_beginning_with_4h_confirmation")
    else:
        timing = 0.0
        phase = "not_qualified"
        if not aligned_1h or not aligned_4h:
            rejects.append("1h_and_4h_must_confirm_same_direction")
        elif directional_h1 >= 65:
            rejects.append("trend_is_already_established_not_at_beginning")
        else:
            rejects.append("1h_trend_has_not_reached_directional_start_threshold")
    if daily_leader:
        if beginning_of_trend and not daily.get("late_or_extended"):
            phase = "leader_wave2_early"
            timing = max(timing, 22.0)
            reasons.append("daily_leader_recovered_and_a_fresh_early_wave_has_started")
        else:
            rejects.append("daily_leader_next_wave_not_at_early_stage")

    smoothness = 12 * _clamp((0.60 * er7 + 0.40 * consistency) / 0.75)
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

    # Scanner 7.6 / TradingView Recommend.All is an additional multi-timeframe
    # ranking input, not a hard gate. Missing or neutral ratings receive neutral
    # midpoint credit so an external-source outage cannot reject a valid setup.
    rating_map = ((asset.get("technical_rating") or {}).get("ratings") or {})
    expected_rating = "BULLISH" if direction == "bullish" else "BEARISH"
    opposite_rating = "BEARISH" if direction == "bullish" else "BULLISH"
    rating_weights = {"1h": 4.0, "4h": 4.0, "1d": 3.0}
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
    total = max(0.0, min(100.0, daily_quality + timing + smoothness + liquidity + rs_score
                         + technical_rating_score + wave2_bonus - volatility_penalty - extension_penalty))
    if direction in ("bullish", "bearish") and not rejects:
        reasons.insert(0, "daily_directional_trend_is_eligible")
        if daily.get("trend_stage") == "persistent":
            reasons.append("multi_day_adx_er_persistence_confirmed")
    return {
        "symbol": symbol, "direction": direction, "phase": phase, "score": round(total, 2),
        "eligible": not rejects, "rejection_reasons": rejects, "evidence": reasons,
        "components": {
            "weekly_directional_quality": round(daily_quality, 2),
            "early_wave_timing": round(timing, 2), "weekly_smoothness": round(smoothness, 2),
            "liquidity": round(liquidity, 2), "relative_strength": round(rs_score, 2),
            "technical_rating_confluence": round(technical_rating_score, 2),
            "volatility_penalty": round(volatility_penalty, 2),
            "extension_penalty": round(extension_penalty, 2),
            "daily_leader_next_wave_bonus": round(wave2_bonus, 2),
        },
        "daily": {k: daily.get(k) for k in (
            "adx14", "efficiency_ratio_7d", "efficiency_ratio_14d",
            "directional_consistency_7d", "directional_days_last_7", "return_3d_pct", "return_5d_pct",
            "return_7d_pct", "atr_pct", "extension_from_ema20_atr", "trend_stage")},
        "hourly": {"direction": h1dir, "trend_score": h1_score,
                   "four_hour_direction": h4dir},
        "quote_volume_24h": quote_volume,
        "daily_return_24h_pct": daily_return_24h,
        "technical_rating": {tf: rating_map.get(tf) for tf in TV_INTERVAL_COLUMNS},
        "daily_leader": daily_leader,
        "wave2_review": daily_leader and phase == "leader_wave2_early",
    }


class TrendIntelligenceEngine:
    """Select early asset trends only in BTC's valid daily directional regime."""

    @staticmethod
    def _btc_gate(context: dict[str, Any]) -> dict[str, Any]:
        btc = context.get("btc") or {}
        regime = btc.get("regime_analysis") or {}
        frames = regime.get("timeframes") or {}
        h1, h4 = frames.get("1h") or {}, frames.get("4h") or {}
        direction = h1.get("direction")
        stage = h1.get("stage", "unknown")
        reasons: list[str] = []

        now_ms = int(time.time() * 1000)
        h1_time = h1.get("last_closed_candle_time")
        h4_time = h4.get("last_closed_candle_time")
        try:
            h1_age = now_ms - int(float(h1_time)) if h1_time is not None else None
            h4_age = now_ms - int(float(h4_time)) if h4_time is not None else None
        except (TypeError, ValueError, OverflowError):
            h1_age = h4_age = None
        if regime.get("status") != "ok" or h1.get("status") != "ok" or h4.get("status") != "ok":
            reasons.append("btc_regime_data_unavailable")
        if h1_age is None or h4_age is None or h1_age < 0 or h4_age < 0 or h1_age > 2 * 3600 * 1000 or h4_age > 8 * 3600 * 1000:
            reasons.append("btc_regime_data_stale")
        if direction not in ("bullish", "bearish"):
            reasons.append("btc_has_no_directional_regime")
        if stage in ("late", "range"):
            reasons.append("btc_is_late_or_range")
        elif stage == "transition":
            reasons.append("btc_regime_transition_not_confirmed")
        elif stage not in ("early", "middle"):
            reasons.append("btc_regime_stage_unavailable")
        if h4.get("direction") not in ("bullish", "bearish") or h4.get("direction") != direction:
            reasons.append("btc_4h_does_not_confirm_1h_direction")

        # Keep rejection reasons unique while preserving diagnostic order.
        reasons = list(dict.fromkeys(reasons))
        return {
            "active": not reasons,
            "direction": direction if direction in ("bullish", "bearish") else None,
            "stage": stage,
            "stage_fa": h1.get("stage_fa", "نامشخص"),
            "confidence": h1.get("confidence"),  # informational only; never a gate
            "h4_direction": h4.get("direction", "unknown"),
            "h4_stage": h4.get("stage", "unknown"),
            "h4_confidence": h4.get("confidence"),
            "timeframe": "1h",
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
                "symbol": sym, "direction": preliminary_direction(asset),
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
            evaluations = [
                _asset_score(asset, max_volume, sym in daily_leader_symbols)
                for sym, asset in scoring_assets.items()
            ]
            for item in evaluations:
                item["evaluation_status"] = "scored"
                item["btc_direction"] = btc_direction
        evaluations.extend(skipped)
        eligible = [x for x in evaluations if x["eligible"]]
        eligible.sort(key=lambda x: (x["score"], x["quote_volume_24h"] or 0), reverse=True)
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
                "policy": "Engine 2 scans only when BTC daily trend is bullish or bearish and its daily lifecycle is developing (early) or persistent (middle). Daily neutral/range, late/extended, or unavailable data closes the gate. All selected assets must match the one daily BTC direction; BTC 1H/4H never provide an alternate scan permission.",
            },
            "selection_policy": {
                "max_selected": MAX_CANDIDATES,
                "ranking_priority": [
                    "early_1h_asset_trend_aligned_with_btc",
                    "4h_directional_confirmation",
                    "daily_ADX_ER_quality_and_persistence",
                    "multi_day_smoothness",
                    "24h_quote_volume_liquidity",
                    "relative_strength_vs_btc",
                ],
                "excluded_conditions": [
                    "btc_gate_closed", "asset_direction_opposes_btc",
                    "asset_not_at_beginning_of_1h_trend", "late_or_overextended",
                    "range_or_choppy", "insufficient_data",
                ],
                "note": "The top-ten list is a watchlist/handoff only. It is not a trade signal. Fewer than ten are returned when fewer qualify.",
            },
            "universe_count": len(assets),
            "scored_count": len(scoring_assets),
            "eligible_count": len(eligible),
            "selected_count": len(selected),
            "selected_top_10": selected,
            "daily_leader_review": {
                "policy": "Daily leaders are only secondary ranking context; they cannot bypass the BTC daily direction gate or the asset's early-trend requirement.",
                "gainers": [{"symbol": sym, "return_24h_pct": ret} for sym, ret in top_gainers],
                "losers": [{"symbol": sym, "return_24h_pct": ret} for sym, ret in top_losers],
                "wave2_watchlist": [x for x in selected if x.get("phase") == "leader_wave2_early"],
            },
            "all_asset_evaluations": evaluations,
            "handoff_to_engine3": {
                "instruction": "Continuously monitor only active candidates. Emit a final signal only after Engine 3 confirms its entry trigger, volume, live price touch, and valid structural risk levels.",
                "candidate_symbols": [x["symbol"] for x in selected],
                "wave2_review_symbols": [x["symbol"] for x in selected if x.get("wave2_review")],
            },
        }
