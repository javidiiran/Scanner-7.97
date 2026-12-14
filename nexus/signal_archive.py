"""Seven-day, chronological archive of Engine 2 recommendations for Scanner 7.97."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import requests

API = "https://api.github.com"
ARCHIVE_PATH = "data/signal_archive.json"
RETENTION_DAYS = 7
TEHRAN = ZoneInfo("Asia/Tehran")


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def build_recommendation_events(ranked: dict[str, Any], context: dict[str, Any]) -> list[dict[str, Any]]:
    """Build the current recommendation snapshot; transitions become archived events."""
    generated_at = ranked.get("generated_at") or context.get("generated_at")
    moment = _dt(generated_at) or datetime.now(timezone.utc)
    assets = context.get("assets") or {}
    events = []
    for item in ranked.get("selected_top_10") or []:
        symbol = str(item.get("symbol") or "").strip()
        direction = item.get("direction")
        if not symbol or direction not in ("bullish", "bearish"):
            continue
        asset = assets.get(symbol) or {}
        price = asset.get("last_price")
        price_source = "ticker_last"
        if not isinstance(price, (int, float)) or price <= 0:
            price = asset.get("last_closed_price")
            price_source = "last_closed_1h_fallback"
        if not isinstance(price, (int, float)) or price <= 0:
            # Never create a recommendation record with a fabricated proposal price.
            continue
        stamp = moment.isoformat()
        events.append({
            "event_id": f"{stamp}:{symbol}:{direction}",
            "event_type": "engine2_recommendation",
            "proposed_at": stamp,
            "symbol": symbol,
            "direction": direction,
            "rank": item.get("rank"),
            "proposal_price": float(price),
            "proposal_price_source": price_source,
        })
    return events


def merge_archive(existing: dict[str, Any] | None, current_recommendations: list[dict[str, Any]],
                  now: datetime | None = None) -> dict[str, Any]:
    """Archive only entry/side-change transitions, not every repeated five-minute snapshot."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=RETENTION_DAYS)
    by_id: dict[str, dict[str, Any]] = {}
    for event in (existing or {}).get("events") or []:
        stamp = _dt(event.get("proposed_at"))
        if stamp and stamp >= cutoff and event.get("event_id"):
            by_id[event["event_id"]] = event

    previous_active = (existing or {}).get("active_recommendations") or {}
    current_active: dict[str, str] = {}
    for recommendation in current_recommendations:
        symbol = recommendation.get("symbol")
        direction = recommendation.get("direction")
        if not symbol or direction not in ("bullish", "bearish"):
            continue
        current_active[symbol] = direction
        if previous_active.get(symbol) != direction:
            stamp = _dt(recommendation.get("proposed_at"))
            if stamp and stamp >= cutoff and recommendation.get("event_id"):
                by_id.setdefault(recommendation["event_id"], recommendation)

    ordered = sorted(by_id.values(), key=lambda item: (
        _dt(item.get("proposed_at")) or datetime.min.replace(tzinfo=timezone.utc),
        item.get("rank") or 999,
        item.get("symbol", ""),
    ))
    return {
        "schema_version": "scanner-7.97.recommendation-archive.v1",
        "retention_days": RETENTION_DAYS,
        "updated_at": now.astimezone(timezone.utc).isoformat(),
        "active_recommendations": current_active,
        "events": ordered,
    }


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
    old_ids = {x.get("event_id") for x in (existing or {}).get("events", [])}
    new_ids = {x.get("event_id") for x in archive["events"]}
    old_active = (existing or {}).get("active_recommendations") or {}
    if sha is None or old_ids != new_ids or old_active != archive["active_recommendations"]:
        body = {
            "message": "Maintain Scanner 7.97 seven-day recommendation archive",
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
