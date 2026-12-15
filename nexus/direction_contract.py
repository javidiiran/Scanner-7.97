"""Shared directional contract for every NEXUS candidate handoff and report.

The BTC daily regime is the single source of permission. This module deliberately
fails closed: a mixed-direction payload is invalid, not something a report may
silently repair by hiding the offending rows.
"""
from __future__ import annotations

from typing import Any


class DirectionContractError(ValueError):
    """Raised when a directional snapshot violates the active BTC daily regime."""


def normalize_direction(value: Any) -> str | None:
    if value is None:
        return None
    raw = str(value).strip().lower()
    mapping = {
        "bullish": "bullish", "buy": "bullish", "long": "bullish",
        "up": "bullish", "صعودی": "bullish",
        "bearish": "bearish", "sell": "bearish", "short": "bearish",
        "down": "bearish", "نزولی": "bearish",
    }
    return mapping.get(raw)


def gate_direction(gate: dict[str, Any] | None) -> str:
    gate = gate if isinstance(gate, dict) else {}
    direction = normalize_direction(gate.get("direction"))
    if gate.get("active") is not True or direction not in ("bullish", "bearish"):
        raise DirectionContractError("BTC daily direction gate is closed or invalid.")
    stage = str(gate.get("stage") or "").strip().lower()
    if stage in ("late", "range", "unknown", "neutral", "late_or_extended", "range_or_choppy"):
        raise DirectionContractError(f"BTC daily lifecycle stage does not permit signals: {stage}.")
    return direction


def enforce_directional_candidates(
    candidates: Any,
    gate: dict[str, Any] | None,
    *,
    allow_closed_empty: bool = True,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Validate all rows against BTC permission; never silently mix or flip sides."""
    rows = candidates if isinstance(candidates, list) else []
    try:
        permitted = gate_direction(gate)
    except DirectionContractError:
        if allow_closed_empty and not rows:
            return []
        raise
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise DirectionContractError(f"Candidate #{index + 1} is not an object.")
        symbol = str(row.get("symbol") or "").strip().upper()
        direction = normalize_direction(row.get("direction"))
        if not symbol:
            raise DirectionContractError(f"Candidate #{index + 1} has no symbol.")
        if direction != permitted:
            raise DirectionContractError(
                f"Mixed or conflicting direction in {symbol}: {direction or 'missing'}; BTC permits {permitted} only."
            )
        if symbol in seen:
            continue
        seen.add(symbol)
        normalized = dict(row)
        normalized["symbol"] = symbol
        normalized["direction"] = permitted
        normalized["btc_direction"] = permitted
        validated.append(normalized)
        if limit is not None and len(validated) >= limit:
            break
    return validated


def candidate_views(candidates: Any, gate: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """Return distinct, correctly sized 10- and 20-candidate views."""
    top20 = enforce_directional_candidates(candidates, gate, limit=20)
    return {"selected_top_20": top20, "selected_top_10": top20[:10]}
