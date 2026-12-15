"""Hourly persistent history of Engine 2 selected assets and their technical context."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any

import requests

API = "https://api.github.com"
ARCHIVE_PATH = "data/selected_assets_hourly.json"


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def selected_list_age_minutes(scan_at: str | None, now: datetime | None = None) -> float | None:
    formed = _dt(scan_at)
    if formed is None:
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return max(0.0, (current - formed).total_seconds() / 60.0)


def build_asset_snapshot(
    ranked: dict[str, Any],
    context: dict[str, Any],
    technical: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    captured_at = ranked.get("generated_at") or context.get("generated_at")
    moment = _dt(captured_at) or datetime.now(timezone.utc)
    assets = context.get("assets") or {}
    selected = []
    for item in ranked.get("selected_top_10") or []:
        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            continue
        source = assets.get(symbol) or {}
        selected.append({
            "rank": item.get("rank"),
            "symbol": symbol,
            "direction": item.get("direction"),
            "first_seen_in_hour": captured_at,
            "phase": item.get("phase"),
            "score": item.get("score"),
            "price": source.get("last_price"),
            "daily_trend": source.get("daily_trend") or {},
            "relative_strength_vs_btc": source.get("relative_strength_vs_btc") or {},
            "quote_volume_24h": (source.get("derivatives") or {}).get("quote_volume_24h"),
            "technical": technical.get(symbol) or {},
        })
    return {
        "captured_at": moment.isoformat(),
        "hour_utc": moment.replace(minute=0, second=0, microsecond=0).isoformat(),
        "market_state": (context.get("market") or {}).get("market_state",
                         (context.get("market") or {}).get("regime")),
        "universe_count": ranked.get("universe_count"),
        "eligible_count": ranked.get("eligible_count"),
        "selected_count": len(selected),
        "selected_assets": selected,
    }


def merge_hourly_history(existing: dict[str, Any] | None, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Collect every distinct selected asset once per UTC hour, preserving its first entry."""
    snapshots = [
        dict(item) for item in ((existing or {}).get("snapshots") or [])
        if isinstance(item, dict) and item.get("hour_utc")
    ]
    by_hour = {item["hour_utc"]: item for item in snapshots}
    hour = snapshot["hour_utc"]
    current = by_hour.get(hour)
    if current is None:
        current = {
            "hour_utc": hour,
            "captured_at": snapshot.get("captured_at"),
            "market_state": snapshot.get("market_state"),
            "universe_count": snapshot.get("universe_count"),
            "eligible_count": snapshot.get("eligible_count"),
            "selected_count": 0,
            "selected_assets": [],
        }
        by_hour[hour] = current
    # Migrate the earlier snapshot format without losing the assets already stored.
    stored = current.get("selected_assets")
    if stored is None:
        stored = current.get("assets") or []
    assets = list(stored)
    seen = {str(item.get("symbol")) for item in assets if isinstance(item, dict)}
    for item in snapshot.get("selected_assets") or []:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()
        if not symbol or symbol in seen:
            continue
        assets.append(item)
        seen.add(symbol)
    current["selected_assets"] = assets
    current["selected_count"] = len(assets)
    # Keep the first capture time and first per-symbol snapshot for this hour.
    current.setdefault("first_captured_at", snapshot.get("captured_at"))
    return {"snapshots": sorted(by_hour.values(), key=lambda item: item["hour_utc"])}


def load_merge_and_persist(snapshot: dict[str, Any], token: str, repository: str) -> dict[str, Any]:
    if not token or not repository:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required for persistent hourly asset history")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    url = f"{API}/repos/{repository}/contents/{ARCHIVE_PATH}"
    response = requests.get(url, headers=headers, params={"ref": "main"}, timeout=25)
    sha = None
    existing = None
    if response.status_code == 200:
        payload = response.json()
        sha = payload.get("sha")
        raw = base64.b64decode(payload.get("content", "")).decode("utf-8")
        existing = json.loads(raw) if raw.strip() else None
    elif response.status_code != 404:
        response.raise_for_status()
    history = merge_hourly_history(existing, snapshot)
    if existing is not None and history == existing:
        return history
    body = {
        "message": "Persist hourly NEXUS selected-asset and technical snapshot",
        "content": base64.b64encode(
            json.dumps(history, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii"),
        "branch": "main",
    }
    if sha:
        body["sha"] = sha
    saved = requests.put(url, headers=headers, json=body, timeout=30)
    saved.raise_for_status()
    return history
