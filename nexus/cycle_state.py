"""Persistent alternating scan / technical-completion cycle state for NEXUS FUTURES."""
from __future__ import annotations

import base64
import json
from typing import Any

import requests

API = "https://api.github.com"
STATE_PATH = "data/technical_cycle_state.json"


def previous_active_assets(state: dict[str, Any] | None) -> dict[str, str]:
    """Return only the prior Engine 2 selection; never confuse scanned symbols with selected ones."""
    current = (state or {}).get("active_selected_assets")
    if isinstance(current, dict):
        return {
            str(symbol): str(direction)
            for symbol, direction in current.items()
            if str(symbol).strip() and direction in ("bullish", "bearish", "unknown")
        }
    # Compatibility with older state files that stored only the selected symbols.
    legacy = (state or {}).get("previous_selected_symbols")
    if isinstance(legacy, list):
        return {str(symbol): "unknown" for symbol in legacy if str(symbol).strip()}
    # previous_scan_symbols is the entire technical scan universe, not the top-ten list.
    # Treating it as active suppresses every future first-entry recommendation.
    return {}


def resolve_cycle_mode(requested: str, state: dict[str, Any] | None) -> str:
    if requested in ("scan", "complete"):
        return requested
    if requested != "auto":
        raise ValueError(f"Unsupported cycle mode: {requested}")
    # Automatic operation always performs a fresh market scan and rebuilds Engine 2's list.
    return "scan"


def merge_technical_results(
    previous: dict[str, dict[str, Any]],
    refreshed: dict[str, dict[str, Any]],
    symbols: list[str],
    timeframes: tuple[str, ...],
) -> dict[str, dict[str, Any]]:
    """Prefer fresh valid values; retain prior valid values explicitly marked stale."""
    merged: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        merged[symbol] = {}
        for timeframe in timeframes:
            fresh = ((refreshed.get(symbol) or {}).get(timeframe) or {})
            old = ((previous.get(symbol) or {}).get(timeframe) or {})
            if fresh.get("status") == "ok":
                merged[symbol][timeframe] = fresh
            elif old.get("status") in ("ok", "stale"):
                merged[symbol][timeframe] = {
                    **old,
                    "status": "stale",
                    "last_refresh_status": fresh.get("status", "not_refreshed"),
                    "last_refresh_at": fresh.get("updated_at"),
                }
            else:
                merged[symbol][timeframe] = fresh or old or {
                    "status": "insufficient_data", "direction": "نامشخص"
                }
    return merged


def load_cycle_state(token: str, repository: str) -> tuple[dict[str, Any], str | None]:
    if not token or not repository:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required for persistent NEXUS cycle scheduling")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    response = requests.get(
        f"{API}/repos/{repository}/contents/{STATE_PATH}",
        headers=headers, params={"ref": "main"}, timeout=25,
    )
    if response.status_code == 404:
        return {}, None
    response.raise_for_status()
    payload = response.json()
    raw = base64.b64decode(payload.get("content", "")).decode("utf-8")
    state = json.loads(raw) if raw.strip() else {}
    if not isinstance(state, dict):
        raise ValueError("NEXUS technical cycle state must be a JSON object")
    return state, payload.get("sha")


def save_cycle_state(state: dict[str, Any], sha: str | None, token: str, repository: str) -> str:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    body: dict[str, Any] = {
        "message": "Persist NEXUS alternating scan and technical completion cycle",
        "content": base64.b64encode(
            json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii"),
        "branch": "main",
    }
    if sha:
        body["sha"] = sha
    response = requests.put(
        f"{API}/repos/{repository}/contents/{STATE_PATH}",
        headers=headers, json=body, timeout=30,
    )
    response.raise_for_status()
    return str((response.json().get("content") or {}).get("sha") or "")
