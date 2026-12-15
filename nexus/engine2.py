"""NEXUS FUTURES Engine 2: rank persistent daily trends and early/healthy 1h phases."""
from __future__ import annotations
from math import log1p
from typing import Any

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
    # "Beginning of trend" is a hard eligibility condition, not a ranking bonus:
    # 1h must be directional but not yet mature, and 4h must confirm the same side.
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
    wave2_bonus = 5.0 if daily_leader and phase == "leader_wave2_early" else 0.0
    total = max(0.0, min(100.0, daily_quality + timing + smoothness + liquidity + rs_score
                         + wave2_bonus - volatility_penalty - extension_penalty))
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
        "daily_leader": daily_leader,
        "wave2_review": daily_leader and phase == "leader_wave2_early",
    }


class TrendIntelligenceEngine:
    def run(self, engine1_context: dict[str, Any]) -> dict[str, Any]:
        assets = engine1_context.get("assets") or {}
        market = engine1_context.get("market") or {}
        raw_market_state = market.get("market_state")
        if raw_market_state not in ("strong_bullish", "strong_bearish", "range"):
            raw_market_state = market.get("regime")
        market_state = raw_market_state if raw_market_state in (
            "strong_bullish", "strong_bearish", "range"
        ) else "range"
        dominant_direction = ("bullish" if market_state == "strong_bullish" else
                               "bearish" if market_state == "strong_bearish" else None)

        def preliminary_direction(asset: dict[str, Any]) -> str:
            daily = asset.get("daily_trend") or {}
            tfs = asset.get("timeframes") or {}
            h1, h4 = tfs.get("1h") or {}, tfs.get("4h") or {}
            daily_direction = daily.get("direction")
            if daily_direction in ("bullish", "bearish"):
                return daily_direction
            emerging = (h1.get("direction") in ("bullish", "bearish")
                        and h4.get("direction") == h1.get("direction")
                        and (daily.get("efficiency_ratio_7d") or 0.0) >= 0.30)
            return h1.get("direction") if emerging else "unknown"

        # In a strong one-sided market, opposite-direction assets are excluded
        # before scoring; they are not ranked or passed through _asset_score.
        scoring_assets = {
            sym: asset for sym, asset in assets.items()
            if dominant_direction is None or preliminary_direction(asset) in (dominant_direction, "unknown")
        }
        skipped = [{
            "symbol": sym, "direction": preliminary_direction(asset),
            "phase": "skipped_by_market_direction_gate", "score": None, "eligible": False,
            "evaluation_status": "not_scored",
            "rejection_reasons": ["opposes_strong_btc_led_market_direction"],
            "evidence": [], "daily": {}, "hourly": {},
            "quote_volume_24h": (asset.get("derivatives") or {}).get("quote_volume_24h"),
            "daily_leader": False, "wave2_review": False,
        } for sym, asset in assets.items()
          if dominant_direction is not None
          and preliminary_direction(asset) in ("bullish", "bearish")
          and preliminary_direction(asset) != dominant_direction]
        volumes = [(a.get("derivatives") or {}).get("quote_volume_24h")
                   for a in scoring_assets.values()]
        max_volume = max((v for v in volumes if isinstance(v, (int, float)) and v > 0), default=0.0)
        movers = [(sym, (asset.get("daily_trend") or {}).get("return_24h_pct"))
                  for sym, asset in scoring_assets.items()]
        valid_movers = [(sym, float(ret)) for sym, ret in movers if isinstance(ret, (int, float))]
        top_gainers = sorted((x for x in valid_movers if x[1] > 0), key=lambda x: x[1], reverse=True)[:10]
        top_losers = sorted((x for x in valid_movers if x[1] < 0), key=lambda x: x[1])[:10]
        daily_leader_symbols = {sym for sym, _ in top_gainers + top_losers}
        directional_gate_active = dominant_direction in ("bullish", "bearish")
        evaluations = [_asset_score(asset, max_volume, sym in daily_leader_symbols)
                       for sym, asset in scoring_assets.items()]
        for item in evaluations:
            item["evaluation_status"] = "scored"
        evaluations.extend(skipped)
        eligible = [x for x in evaluations if x["eligible"]]
        eligible.sort(key=lambda x: (x["score"], x["quote_volume_24h"] or 0), reverse=True)
        selected = eligible[:MAX_CANDIDATES]
        for index, item in enumerate(selected, 1):
            item["rank"] = index
        return {
            "schema_version": SCHEMA_VERSION, "engine": "trend_intelligence_brain",
            "generated_at": engine1_context.get("generated_at"),
            "source_schema": engine1_context.get("schema_version"),
            "market_direction_gate": {
                "active": directional_gate_active,
                "market_state": market_state,
                "dominant_direction": dominant_direction,
                "excluded_before_scoring_count": len(skipped),
                "policy": "Only exact strong_bullish/strong_bearish/range states are accepted; legacy labels normalize to range. Strong states exclude opposite-direction assets before scoring. Every selected asset in every state must have aligned 1h+4h direction and a fresh 1h trend score in [25,65)."
            },
            "selection_policy": {
                "max_selected": MAX_CANDIDATES,
                "ranking_priority": [
                    "persistent_daily_direction_and_ADX_ER",
                    "fresh_beginning_of_1h_trend_confirmed_by_4h",
                    "multi_day_smoothness_and_directional_consistency",
                    "24h_quote_volume_liquidity",
                    "relative_strength_vs_BTC",
                ],
                "excluded_conditions": [
                    "range_or_choppy_daily_market", "late_or_overextended_daily_trend",
                    "weak_daily_persistence", "not_at_beginning_of_trend", "insufficient_data",
                ],
                "note": "All selected assets must be at the beginning of a fresh 1h trend confirmed by 4h. Strong markets additionally require alignment with the dominant market direction; range allows both directions. The list may contain fewer than ten if fewer qualify.",
            },
            "universe_count": len(assets),
            "eligible_count": len(eligible),
            "selected_count": len(selected),
            "selected_top_10": selected,
            "daily_leader_review": {
                "policy": "Review top 10 positive and negative 24h movers; only recovered leaders with a fresh aligned early 1h wave can qualify. Exhausted or merely paused leaders are excluded.",
                "gainers": [{"symbol": sym, "return_24h_pct": ret} for sym, ret in top_gainers],
                "losers": [{"symbol": sym, "return_24h_pct": ret} for sym, ret in top_losers],
                "wave2_watchlist": [x for x in selected if x.get("phase") == "leader_wave2_early"],
            },
            "all_asset_evaluations": evaluations,
            "handoff_to_engine3": {
                "instruction": "Evaluate fresh 5m entry timing only for selected candidates. Revalidate trend direction, structure and invalidation before producing a trade plan.",
                "candidate_symbols": [x["symbol"] for x in selected],
                "wave2_review_symbols": [x["symbol"] for x in selected if x.get("wave2_review")],
            },
        }
