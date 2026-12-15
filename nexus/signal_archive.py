"""Permanent four-field archive of every Engine 2 recommendation for NEXUS FUTURES."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any

import requests

API = "https://api.github.com"
ARCHIVE_PATH = "data/signal_archive.json"


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def _clean_event(event: dict[str, Any]) -> dict[str, Any] | None:
    symbol = str(event.get("symbol") or "").strip()
    direction = event.get("direction")
    proposed_at = event.get("proposed_at")
    price = event.get("proposal_price")
    if not symbol or direction not in ("bullish", "bearish") or not _dt(proposed_at):
        return None
    if not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0:
        return None
    # Deliberately keep exactly the four user-approved archive fields.
    return {
        "symbol": symbol,
        "direction": direction,
        "proposal_price": float(price),
        "proposed_at": _dt(proposed_at).isoformat(),
    }


def build_recommendation_events(
    ranked: dict[str, Any],
    context: dict[str, Any],
    previous_active: dict[str, str] | list[str] | None = None,
) -> list[dict[str, Any]]:
    """Capture only first entry into the active list, not every repeated scan."""
    generated_at = ranked.get("generated_at") or context.get("generated_at")
    moment = _dt(generated_at) or datetime.now(timezone.utc)
    assets = context.get("assets") or {}
    if isinstance(previous_active, dict):
        previous = {str(k): str(v) for k, v in previous_active.items()}
    else:
        previous = {str(symbol): "unknown" for symbol in (previous_active or [])}
    events = []
    for item in ranked.get("selected_top_10") or []:
        symbol = str(item.get("symbol") or "").strip()
        direction = item.get("direction")
        if not symbol or direction not in ("bullish", "bearish"):
            continue
        # Remain silent while the same symbol/direction stays selected. A direction
        # reversal is a new recommendation; after removal, a later re-entry is new.
        old_direction = previous.get(symbol)
        if symbol in previous and old_direction in ("unknown", direction):
            continue
        price = (assets.get(symbol) or {}).get("last_price")
        if not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0:
            continue
        events.append({
            "symbol": symbol,
            "direction": direction,
            "proposal_price": float(price),
            "proposed_at": moment.isoformat(),
        })
    return events


def merge_archive(existing: dict[str, Any] | None, current_recommendations: list[dict[str, Any]],
                  now: datetime | None = None) -> dict[str, Any]:
    """Keep one record per entry episode; collapse repeated scans of a still-active asset."""
    del now  # Kept in the signature for compatibility with callers and tests.
    legacy_events: list[dict[str, Any]] = []
    current_events: list[dict[str, Any]] = []
    for raw in ((existing or {}).get("events") or []):
        if isinstance(raw, dict):
            event = _clean_event(raw)
            if event is not None:
                legacy_events.append(event)
    for raw in current_recommendations or []:
        if isinstance(raw, dict):
            event = _clean_event(raw)
            if event is not None:
                current_events.append(event)
    legacy_events.sort(key=lambda item: (item["proposed_at"], item["symbol"]))
    events: list[dict[str, Any]] = []
    last_by_symbol: dict[str, dict[str, Any]] = {}
    seen: set[tuple[Any, ...]] = set()
    # One-time migration: collapse old per-cycle duplicates into their first entry
    # within each 30-minute freshness window.
    for event in legacy_events:
        identity = (event["symbol"], event["direction"], event["proposal_price"], event["proposed_at"])
        if identity in seen:
            continue
        seen.add(identity)
        previous = last_by_symbol.get(event["symbol"])
        if previous and previous["direction"] == event["direction"]:
            gap = (_dt(event["proposed_at"]) - _dt(previous["proposed_at"])).total_seconds() / 60.0
            if 0 <= gap <= 30:
                continue
        events.append(event)
        last_by_symbol[event["symbol"]] = event
    # Current events are already filtered by the persisted active-list state.
    # Preserve genuine exits/re-entries even when they occur within 30 minutes.
    for event in current_events:
        identity = (event["symbol"], event["direction"], event["proposal_price"], event["proposed_at"])
        if identity in seen:
            continue
        seen.add(identity)
        events.append(event)
    events.sort(key=lambda item: (item["proposed_at"], item["symbol"]))
    return {"events": events}


def load_merge_and_persist(new_events: list[dict[str, Any]], token: str, repository: str,
                           now: datetime | None = None) -> dict[str, Any]:
    if not token or not repository:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required for persistent recommendation history")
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
    archive = merge_archive(existing, new_events, now=now)
    old_events = (existing or {}).get("events") or []
    old_clean = [_clean_event(item) for item in old_events if isinstance(item, dict)]
    old_clean = [item for item in old_clean if item is not None]
    if sha is None or old_clean != archive["events"]:
        body = {
            "message": "Make NEXUS FUTURES recommendation archive permanent and four-field",
            "content": base64.b64encode(
                json.dumps(archive, ensure_ascii=False, indent=2).encode("utf-8")
            ).decode("ascii"),
            "branch": "main",
        }
        if sha:
            body["sha"] = sha
        saved = requests.put(url, headers=headers, json=body, timeout=30)
        saved.raise_for_status()
    return archive
