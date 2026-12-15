"""Independent, continuously running NEXUS Engine 1/2/3 processes.

Engine 1 publishes market snapshots; Engine 2 consumes those snapshots and
publishes a BTC-gated candidate handoff; Engine 3 consumes that handoff and
is the only component allowed to publish final trade signals. No orders are sent.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import requests

from .engine1 import MarketIntelligenceEngine
from .engine2 import TrendIntelligenceEngine
from .engine3 import EntryTradePlanner
from .pipeline_store import load_json, save_json
from .market_data import KrakenPublicClient
from .btc_regime import analyze_btc_market_regime
from .engine1 import _closed_candles

ENGINE1_PATH = "data/engine1_latest.json"
ENGINE1_STATE_PATH = "data/engine1_state.json"
ENGINE2_PATH = "data/engine2_candidates.json"
ENGINE3_STATE_PATH = "data/engine3_state.json"
ENGINE3_ARCHIVE_PATH = "data/engine3_signal_archive.json"
ENGINE3_STATUS_PATH = "data/engine3_status.json"

SESSION_SECONDS = {"engine1": 1, "engine2": 1, "engine3": 340 * 60}
INTERVALS = {"engine1": 30 * 60, "engine2": 30 * 60, "engine3": 60}
MAX_ENGINE1_AGE_SECONDS = 15 * 60
MAX_ACTIVE_CANDIDATES = 60
CANDIDATE_TTL_SECONDS = 30 * 60
BTC_SYMBOL = "PF_XBTUSD"
API = "https://api.telegram.org"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def send_telegram(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        print("Telegram credentials unavailable; report remains pending where applicable.", flush=True)
        return False
    response = requests.post(
        f"{API}/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram rejected NEXUS message: {payload}")
    return True


def _btc_summary(context: dict[str, Any]) -> dict[str, Any]:
    btc = context.get("btc") or {}
    regime = btc.get("regime_analysis") or {}
    frames = regime.get("timeframes") or {}
    h1, h4 = frames.get("1h") or {}, frames.get("4h") or {}
    smc = btc.get("smc_15m_latest_box") or {}
    gate = TrendIntelligenceEngine._btc_gate(context)
    direction_fa = {"bullish": "صعودی", "bearish": "نزولی"}.get(h1.get("direction"), "نامشخص")
    h4_direction_fa = {"bullish": "صعودی", "bearish": "نزولی"}.get(h4.get("direction"), "نامشخص")
    reason_labels = {
        "btc_regime_data_unavailable": "داده معتبر روند بیت‌کوین در دسترس نیست",
        "btc_has_no_directional_regime": "جهت مشخص صعودی یا نزولی ندارد",
        "btc_is_late_or_range": "بیت‌کوین در رنج یا انتهای روند است",
        "btc_regime_stage_unavailable": "مرحله روند بیت‌کوین نامشخص است",
        "btc_4h_does_not_confirm_1h_direction": "روند ۴ساعته، جهت ۱ساعته را تأیید نمی‌کند",
    }
    rejection_reasons = gate.get("rejection_reasons") or []
    evidence_fields = (
        "trend_score", "adx14", "plus_di14", "minus_di14",
        "ema20", "ema50", "ema200", "ema20_slope_atr_6bars",
        "rsi14", "macd_histogram", "supertrend_direction",
        "structure_direction", "structure_breakout", "bars_since_breakout",
        "extension_from_ema20_atr", "efficiency_ratio_14", "obv_slope_20",
        "exhaustion_confirmed",
    )
    h1_evidence = {key: h1.get(key) for key in evidence_fields}
    h4_evidence = {key: h4.get(key) for key in evidence_fields}
    return {
        "h1_evidence": h1_evidence,
        "h4_evidence": h4_evidence,
        "direction": h1.get("direction", "unknown"),
        "direction_fa": direction_fa,
        "stage": h1.get("stage", "unknown"),
        "stage_fa": h1.get("stage_fa", "نامشخص"),
        "confidence": h1.get("confidence"),
        "strength": h1.get("trend_strength_fa", "نامشخص"),
        "h4_direction": h4.get("direction", "unknown"),
        "h4_direction_fa": h4_direction_fa,
        "h4_stage": h4.get("stage", "unknown"),
        "h4_stage_fa": h4.get("stage_fa", "نامشخص"),
        "scan_allowed": bool(gate.get("active")),
        "scan_reasons_fa": [reason_labels.get(reason, reason) for reason in rejection_reasons],
        "smc_15m_color": smc.get("color_fa", "نامشخص"),
        "smc_15m_status": smc.get("status", "unavailable"),
        "as_of": context.get("generated_at"),
    }



def _btc_three_state(context: dict[str, Any]) -> str:
    regime = ((context.get("btc") or {}).get("regime_analysis") or {}).get("timeframes") or {}
    h1 = (regime.get("1h") or {}).get("direction")
    h4 = (regime.get("4h") or {}).get("direction")
    if h1 in (None, "unknown", "unavailable") or h4 in (None, "unknown", "unavailable"):
        return "unknown"
    if h1 == h4 == "bullish":
        return "bullish"
    if h1 == h4 == "bearish":
        return "bearish"
    return "range"


def _btc_regime_transition_changed(previous: Any, current: str) -> bool:
    """Only direction-regime changes (bullish/bearish/range) trigger a BTC notice."""
    if isinstance(previous, (list, tuple)):
        previous = previous[0] if previous else None
    if current not in ("bullish", "bearish", "range"):
        return False
    return previous != current


def _snapshot_tf(snapshot: dict[str, Any], timeframe: str) -> dict[str, Any]:
    return (snapshot.get("timeframes") or {}).get(timeframe) or {}


def _market_snapshot(context: dict[str, Any], symbol: str, live_prices: dict[str, float]) -> dict[str, Any]:
    snapshot = dict(context.get("btc") or {}) if symbol == BTC_SYMBOL else dict((context.get("assets") or {}).get(symbol) or {})
    if not snapshot:
        return {"symbol": symbol, "data_status": "unavailable"}
    snapshot["live_price_at_signal"] = live_prices.get(symbol.upper(), snapshot.get("last_price"))
    return snapshot


def _format_market_snapshot(title: str, snapshot: dict[str, Any]) -> list[str]:
    if not snapshot or snapshot.get("data_status") == "unavailable":
        return [f"{title}: دادهٔ تحلیلی در دسترس نیست."]
    lines = [f"— {title} ({snapshot.get('symbol', 'N/A')}) —"]
    price = snapshot.get("live_price_at_signal", snapshot.get("last_price"))
    if price is None:
        price = snapshot.get("last_closed_price")
    lines.append(f"قیمت زنده/آخرین: {price if price is not None else 'ناموجود'}")
    regime_frames = (snapshot.get("regime_analysis") or {}).get("timeframes") or {}
    for tf in ("1h", "4h"):
        raw = _snapshot_tf(snapshot, tf)
        regime = regime_frames.get(tf) or {}
        ema = raw.get("ema") or {}
        macd = raw.get("macd_12_26_9") or {}
        dmi = raw.get("dmi_adx14") or {}
        bb = raw.get("bollinger20_2") or {}
        volume = raw.get("volume") or {}
        structure = raw.get("structure") or {}
        direction = regime.get("direction", raw.get("direction", "unknown"))
        stage = regime.get("stage_fa", raw.get("trend_stage", "نامشخص"))
        lines.append(
            f"{tf}: جهت {direction} | مرحله {stage} | RSI {raw.get('rsi14', 'N/A')} | "
            f"MACD H {macd.get('histogram', regime.get('macd_histogram', 'N/A'))} | "
            f"ADX {dmi.get('adx', regime.get('adx14', 'N/A'))} | "
            f"EMA20/50/200 {ema.get('ema20', regime.get('ema20', 'N/A'))}/"
            f"{ema.get('ema50', regime.get('ema50', 'N/A'))}/{ema.get('ema200', regime.get('ema200', 'N/A'))} | "
            f"ATR {raw.get('atr14', 'N/A')} | BB%B {bb.get('percent_b', 'N/A')} | "
            f"Vol× {volume.get('volume_ratio', 'N/A')} | ساختار {structure.get('state', regime.get('structure_direction', 'N/A'))}"
        )
    daily = snapshot.get("daily_trend") or {}
    derivatives = snapshot.get("derivatives") or {}
    if daily:
        lines.append(
            f"روزانه: {daily.get('direction', 'N/A')} | مرحله {daily.get('trend_stage', 'N/A')} | "
            f"RSI {daily.get('rsi14', 'N/A')} | ADX {daily.get('adx14', 'N/A')} | "
            f"بازده 24h {daily.get('return_24h_pct', 'N/A')}%"
        )
    if derivatives:
        lines.append(
            f"مشتقات: حجم مظنه 24h {derivatives.get('quote_volume_24h', 'N/A')} | "
            f"OI {derivatives.get('open_interest', 'N/A')} | Funding {derivatives.get('funding_rate', 'N/A')}"
        )
    box = snapshot.get("smc_15m_latest_box") or {}
    if box:
        lines.append(
            f"SMC 15m: {box.get('color_fa', box.get('side', 'N/A'))} | "
            f"باکس {box.get('low', 'N/A')} تا {box.get('high', 'N/A')} | {box.get('status', 'N/A')}"
        )
    return lines


def run_engine1_cycle(token: str, repository: str) -> None:
    context = MarketIntelligenceEngine().run()
    context["handoff_metadata"] = {
        "published_at": utc_now().isoformat(),
        "producer": "engine1",
        "independent_cycle_id": str(uuid.uuid4()),
    }
    save_json(
        ENGINE1_PATH, context, token, repository,
        "Publish latest independent NEXUS Engine 1 market snapshot", compress=True,
    )
    summary = _btc_summary(context)
    state, _ = load_json(ENGINE1_STATE_PATH, token, repository, default={})
    state = state if isinstance(state, dict) else {}
    three_state = _btc_three_state(context)
    previous = state.get("last_btc_regime_key")
    previous_state = previous[0] if isinstance(previous, (list, tuple)) and previous else (
        previous if isinstance(previous, str) else state.get("last_btc_three_state")
    )
    delivered = not _btc_regime_transition_changed(previous_state, three_state)
    if not delivered:
        state_labels = {"bullish": "صعودی", "bearish": "نزولی", "range": "رنج", "unknown": "نامشخص"}
        old_state = previous_state or "unknown"
        scan_status = "مجاز" if summary["scan_allowed"] else "غیرمجاز"
        scan_reason = "؛ ".join(summary["scan_reasons_fa"]) if summary["scan_reasons_fa"] else "جهت و مرحله روند معتبر است"
        confidence = summary["confidence"]
        confidence_text = f"{confidence}/100" if confidence is not None else "ناموجود"
        h1e, h4e = summary["h1_evidence"], summary["h4_evidence"]
        def shown(value):
            return "N/A" if value is None else f"{value:.2f}" if isinstance(value, (int, float)) else str(value)
        message = "\n".join([
            "₿ NEXUS FUTURES | گزارش تغییر وضعیت بیت‌کوین",
            f"تغییر ماهیت روند: {state_labels.get(old_state, 'نامشخص')} ← {state_labels.get(three_state, 'نامشخص')}",
            f"روند فعلی بیت‌کوین: {summary['direction_fa']} | موقعیت روند: {summary['stage_fa']}",
            f"وضعیت مجوز اسکن، انتخاب ۱۰ ارز و صدور سیگنال نهایی: {scan_status}",
            f"دلیل وضعیت مجوز: {scan_reason}",
            f"1H: {summary['direction_fa']} — {summary['stage_fa']} | امتیاز جهت {shown(h1e['trend_score'])} | اطمینان {confidence_text} | قدرت {summary['strength']}",
            f"1H شاخص‌ها: ADX {shown(h1e['adx14'])} | +DI/-DI {shown(h1e['plus_di14'])}/{shown(h1e['minus_di14'])} | RSI {shown(h1e['rsi14'])}",
            f"1H روند/شتاب: EMA20/50/200 {shown(h1e['ema20'])}/{shown(h1e['ema50'])}/{shown(h1e['ema200'])} | شیب EMA20/ATR {shown(h1e['ema20_slope_atr_6bars'])} | MACD-H {shown(h1e['macd_histogram'])} | Supertrend {shown(h1e['supertrend_direction'])}",
            f"1H ساختار/مرحله: ساختار {shown(h1e['structure_direction'])} | شکست {shown(h1e['structure_breakout'])} | کندل از شکست {shown(h1e['bars_since_breakout'])} | ER14 {shown(h1e['efficiency_ratio_14'])} | فاصله EMA20/ATR {shown(h1e['extension_from_ema20_atr'])} | OBV {shown(h1e['obv_slope_20'])} | فرسودگی {shown(h1e['exhaustion_confirmed'])}",
            f"4H: {summary['h4_direction_fa']} — {summary['h4_stage_fa']} | امتیاز جهت {shown(h4e['trend_score'])} | ADX {shown(h4e['adx14'])} | RSI {shown(h4e['rsi14'])} | EMA20/50/200 {shown(h4e['ema20'])}/{shown(h4e['ema50'])}/{shown(h4e['ema200'])} | MACD-H {shown(h4e['macd_histogram'])} | ساختار {shown(h4e['structure_direction'])}",
            f"آخرین SMC Box در 15m: {summary['smc_15m_color']}",
        ])
        try:
            delivered = send_telegram(message)
        except Exception as exc:
            print(f"engine1: BTC status notification failed: {type(exc).__name__}: {exc}", flush=True)
    state.update({
        "last_btc_regime_key": three_state if three_state in ("bullish", "bearish", "range") and delivered else previous,
        "last_btc_three_state": three_state if three_state in ("bullish", "bearish", "range") and delivered else state.get("last_btc_three_state", previous_state),
        "last_btc_summary": summary,
        "last_notification_delivered": bool(delivered),
        "updated_at": utc_now().isoformat(),
    })
    save_json(ENGINE1_STATE_PATH, state, token, repository,
              "Persist NEXUS Engine 1 BTC regime transition state")
    print(json.dumps({
        "engine": "engine1", "status": "ok",
        "generated_at": context.get("generated_at"),
        "universe": len(context.get("assets") or {}),
        "btc": summary,
    }, ensure_ascii=False), flush=True)


def _candidate_key(item: dict[str, Any]) -> str:
    return f"{item.get('symbol', '')}|{item.get('direction', '')}"


TECHNICAL_RATING_TIMEFRAMES = ("5m", "15m", "30m", "1h", "4h", "1d")


def _format_technical_rating_all(value: dict[str, Any] | None) -> str:
    ratings = value or {}
    if isinstance(ratings.get("ratings"), dict):
        ratings = ratings["ratings"]
    labels = {
        "BULLISH": ("🟢", "صعودی"),
        "BEARISH": ("🔴", "نزولی"),
        "NEUTRAL": ("🟡", "خنثی"),
    }
    parts = []
    for timeframe in TECHNICAL_RATING_TIMEFRAMES:
        icon, label = labels.get(str(ratings.get(timeframe) or "").upper(), ("⚪", "ناموجود"))
        parts.append(f"{timeframe} {icon}{label}")
    return " | ".join(parts)


def _rank_active_candidates(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Re-rank retained and newly selected candidates using their latest scores."""
    ranked = sorted(
        items,
        key=lambda item: (
            float(item.get("score") or 0.0),
            float(item.get("quote_volume_24h") or 0.0),
        ),
        reverse=True,
    )
    for index, item in enumerate(ranked, 1):
        item["rank"] = index
    return ranked


def _candidate_set_hash(items: list[dict[str, Any]], btc_gate: dict[str, Any]) -> str:
    stable = {
        "btc": (btc_gate.get("direction"), btc_gate.get("stage"), btc_gate.get("active")),
        "candidates": sorted((x.get("candidate_id"), x.get("symbol"), x.get("direction")) for x in items),
    }
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


def _engine2_watchlist_report(document: dict[str, Any]) -> str:
    gate = document.get("btc_gate") or {}
    candidates = document.get("active_candidates") or []
    direction_fa = {"bullish": "صعودی", "bearish": "نزولی"}.get(gate.get("direction"), "نامشخص")
    lines = [
        "🧠 NEXUS FUTURES | موتور دوم — فهرست نامزدهای هم‌جهت با BTC",
        f"وضعیت مجوز BTC: {'فعال' if gate.get('active') else 'غیرفعال'}",
        f"جهت BTC: {direction_fa} | مرحله: {gate.get('stage_fa', gate.get('stage', 'نامشخص'))}",
        f"اطمینان BTC: {gate.get('confidence') if gate.get('confidence') is not None else 'ناموجود'}",
        (f"نامزدهای فعال در پایش موتور سوم: {len(candidates)}/{MAX_ACTIVE_CANDIDATES}"
         if gate.get("active") else
         f"نامزدهای نگهداری‌شده؛ پایش متوقف تا بازشدن مجوز BTC: {len(candidates)}/{MAX_ACTIVE_CANDIDATES}"),
        "این فهرست فقط نامزدهای پایش است؛ سیگنال نهایی را فقط موتور سوم صادر می‌کند.",
        "🌟 نشان طلایی = امتیاز ارز بالاتر از ۸۰ از ۱۰۰.",
        "",
    ]
    if not gate.get("active"):
        reasons = gate.get("rejection_reasons") or ["BTC در وضعیت مجاز روند نیست یا داده/تأیید لازم فراهم نشده است."]
        lines.append("اسکن اولیهٔ جهت‌دار جدید آغاز نشده است: " + "، ".join(reasons))
        lines.append("نامزدهای قبلی فقط تا پایان مهلت باقی‌مانده حفظ می‌شوند؛ هنگام بسته بودن مجوز BTC، پایش موتور سوم متوقف و مهلت تمدید نمی‌شود.")
    if not candidates:
        lines.append("در حال حاضر نامزد فعالی برای پایش وجود ندارد.")
    for item in candidates:
        arrow = "🟢" if item.get("direction") == "bullish" else "🔴"
        lines.append(
            f"{item.get('rank', '-')}. {arrow} {item.get('symbol')} {'🌟' if float(item.get('score') or 0) > 80 else ''} | "
            f"{'خرید' if item.get('direction') == 'bullish' else 'فروش'} | "
            f"امتیاز {item.get('score', 0):.1f}/100 | {item.get('phase', 'نامشخص')}"
            + (" | نامزد قبلیِ متوقف تا بازشدن مجوز BTC"
               if item.get("retained") and not gate.get("active") else
               " | نامزد قبلیِ در حال پایش" if item.get("retained") else "")
        )
        lines.append("Technical Rating ALL: " + _format_technical_rating_all(item.get("technical_rating")))
    return "\n".join(lines)


def run_engine2_cycle(token: str, repository: str) -> None:
    context, _ = load_json(ENGINE1_PATH, token, repository, default=None)
    if not isinstance(context, dict):
        print("engine2: waiting for the first Engine 1 snapshot.", flush=True)
        return
    generated = parse_time(context.get("generated_at"))
    if generated is None or (utc_now() - generated).total_seconds() > MAX_ENGINE1_AGE_SECONDS:
        print("engine2: Engine 1 snapshot is stale; no new candidate selection is allowed.", flush=True)
        fresh = False
        raw_result = {
            "btc_gate": {"active": False, "direction": None, "stage": "unknown",
                         "stage_fa": "نامشخص", "confidence": None,
                         "rejection_reasons": ["engine1_snapshot_stale"]},
            "selected_top_10": [],
        }
    else:
        fresh = True
        raw_result = TrendIntelligenceEngine().run(context)

    previous, _ = load_json(ENGINE2_PATH, token, repository, default={})
    previous = previous if isinstance(previous, dict) else {}
    engine3_state, _ = load_json(ENGINE3_STATE_PATH, token, repository, default={})
    engine3_state = engine3_state if isinstance(engine3_state, dict) else {}
    resolved = engine3_state.get("resolved_candidates") or {}
    if isinstance(resolved, list):
        resolved = {str(x): {"reason": "legacy_resolved"} for x in resolved}
    resolved_ids = set(resolved)

    blocked = previous.get("resolved_blocks") or {}
    raw_selected = list(raw_result.get("selected_top_10") or [])
    current_keys = {_candidate_key(x) for x in raw_selected}
    # Do not clear resolved-symbol blocks while the BTC gate is closed or the
    # Engine 1 snapshot is stale; clear only after a fresh eligible scan omits it.
    if fresh and (raw_result.get("btc_gate") or {}).get("active"):
        blocked = {k: v for k, v in blocked.items() if k in current_keys}

    previous_active = list(previous.get("active_candidates") or [])
    active: list[dict[str, Any]] = []
    active_keys: set[str] = set()
    now = utc_now()
    raw_by_key = {_candidate_key(x): x for x in raw_selected}
    candidate_windows = engine3_state.get("candidate_windows") or {}
    for old in previous_active:
        cid = str(old.get("candidate_id") or "")
        key = _candidate_key(old)
        if cid and cid in resolved_ids:
            blocked[key] = {"candidate_id": cid, "blocked_at": utc_now().isoformat()}
            continue
        if key in active_keys or not old.get("symbol") or old.get("direction") not in ("bullish", "bearish"):
            continue
        kept = dict(old)
        current_gate = raw_result.get("btc_gate") or {}
        asset_snapshot = (context.get("assets") or {}).get(str(old.get("symbol") or "")) or {}
        source_rating = asset_snapshot.get("technical_rating") or {}
        source_ratings = source_rating.get("ratings") or {}
        kept["technical_rating"] = {
            timeframe: source_ratings.get(timeframe)
            for timeframe in TECHNICAL_RATING_TIMEFRAMES
        }
        if current_gate.get("active") and old.get("direction") != current_gate.get("direction"):
            blocked[key] = {
                "candidate_id": cid, "blocked_at": now.isoformat(),
                "reason": "btc_direction_changed",
            }
            continue
        fresh_item = raw_by_key.get(key) if fresh and current_gate.get("active") else None
        window = candidate_windows.get(cid) if cid else None
        first_seen = parse_time((window or {}).get("first_seen_at") or old.get("first_seen_at") or old.get("added_at"))
        stored_deadline = (window or {}).get("expires_at") or old.get("expires_at")
        if stored_deadline is None and first_seen is not None:
            stored_deadline = first_seen.timestamp() + CANDIDATE_TTL_SECONDS
        effective_deadline = float(stored_deadline) if stored_deadline is not None else None
        # A fresh Engine 2 re-selection renews an expired-but-not-resolved window;
        # mere retention does not. Engine 3's resolved IDs are blocked above.
        if (not fresh_item and effective_deadline is not None
                and effective_deadline <= now.timestamp()):
            blocked[key] = {
                "candidate_id": cid, "expired_at": now.isoformat(),
                "reason": "thirty_minute_engine3_entry_window_expired",
            }
            continue

        if fresh_item:
            # Refresh only an Engine-3-started window. A newly selected candidate
            # without an Engine 3 window gets its first 30 minutes at first_seen.
            for field in (
                "score", "phase", "daily", "hourly", "evidence", "components",
                "technical_rating", "quote_volume_24h", "daily_return_24h_pct",
                "daily_leader", "wave2_review",
            ):
                if field in fresh_item:
                    kept[field] = fresh_item[field]
            kept["last_selected_at"] = now.isoformat()
            if window or old.get("expires_at") is not None or first_seen is not None:
                kept["expires_at"] = now.timestamp() + CANDIDATE_TTL_SECONDS
            else:
                kept.pop("expires_at", None)
        else:
            # A retained candidate is renewed only while BTC still grants
            # directional scanning permission. A closed gate pauses Engine 3
            # and lets the existing entry window expire naturally.
            if fresh and current_gate.get("active") and effective_deadline is not None:
                kept["last_selected_at"] = now.isoformat()
                kept["expires_at"] = now.timestamp() + CANDIDATE_TTL_SECONDS
            elif effective_deadline is not None:
                kept["expires_at"] = effective_deadline
        if first_seen is not None:
            kept["first_seen_at"] = first_seen.isoformat()
        kept["retained"] = True
        kept["rank"] = len(active) + 1
        active.append(kept)
        active_keys.add(key)

    # A resolved candidate cannot be immediately re-created from the same
    # still-current Engine 1 snapshot.
    for item in raw_selected:
        key = _candidate_key(item)
        if key in active_keys or key in blocked or len(active) >= MAX_ACTIVE_CANDIDATES:
            continue
        candidate = dict(item)
        candidate["candidate_id"] = str(uuid.uuid4())
        candidate["retained"] = False
        candidate["selected_at"] = now.isoformat()
        candidate["last_selected_at"] = now.isoformat()
        # The first TTL begins when Engine 3 first observes this candidate.
        candidate["rank"] = len(active) + 1
        candidate["source_engine1_generated_at"] = context.get("generated_at")
        candidate["btc_direction"] = (raw_result.get("btc_gate") or {}).get("direction")
        active.append(candidate)
        active_keys.add(key)

    active = _rank_active_candidates(active)

    gate = dict(raw_result.get("btc_gate") or {})
    document = {
        "schema_version": "nexus.engine2.candidates.v2",
        "engine": "engine2_btc_gated_candidate_selector",
        "generated_at": utc_now().isoformat(),
        "source_engine1_generated_at": context.get("generated_at"),
        "source_engine1_fresh": fresh,
        "btc_gate": gate,
        "active_candidates": active[:MAX_ACTIVE_CANDIDATES],
        "selected_top_10": raw_selected,
        "newly_selected_count": sum(1 for x in active if not x.get("retained")),
        "resolved_blocks": blocked,
        "universe_count": raw_result.get("universe_count", len(context.get("assets") or {})),
        "raw_eligible_count": raw_result.get("eligible_count", 0),
        "candidate_set_hash": _candidate_set_hash(active[:MAX_ACTIVE_CANDIDATES], gate),
        "policy": "BTC 1H valid bullish/bearish direction in EARLY or MIDDLE phase, plus same-direction BTC 4H confirmation, opens the scan gate; RANGE, LATE, TRANSITION, unknown phase, stale data, and missing confirmation close it; confidence is informational only. Engine 2 chooses only assets at the beginning of their own aligned trend and hands them to Engine 3. Engine 3 monitors entries only while the BTC gate is active. When the gate closes, existing candidates are paused and their current 30-minute window is not renewed; expired candidates are removed. A fresh eligible reselection can renew an unresolved candidate window.",
    }
    old_hash = previous.get("candidate_set_hash")
    changed = document["candidate_set_hash"] != old_hash
    document["telegram_delivery_status"] = (
        "pending" if changed else previous.get("telegram_delivery_status", "delivered")
    )
    save_json(ENGINE2_PATH, document, token, repository,
              "Publish NEXUS Engine 2 BTC-aligned candidate handoff")
    if document["telegram_delivery_status"] != "delivered":
        try:
            if send_telegram(_engine2_watchlist_report(document)):
                document["telegram_delivery_status"] = "delivered"
                save_json(ENGINE2_PATH, document, token, repository,
                          "Mark NEXUS Engine 2 candidate watchlist as delivered")
        except Exception as exc:
            print(f"engine2: candidate watchlist remains pending: {type(exc).__name__}: {exc}", flush=True)
    print(json.dumps({
        "engine": "engine2", "status": "ok", "btc_gate": gate,
        "active_candidates": len(active), "new_candidates": document["newly_selected_count"],
        "symbols": [x.get("symbol") for x in active[:10]],
    }, ensure_ascii=False), flush=True)


def live_entry_confirmed(plan: dict[str, Any], live_price: float | None) -> bool:
    """Require a confirmed 5M trigger plus a live ticker inside the planned entry zone."""
    if plan.get("status") != "setup_ready" or live_price is None or live_price <= 0:
        return False
    # The 5M setup is already confirmed; the live ticker itself decides whether
    # the limit zone has been touched. Do not require the last candle close to
    # have entered the zone, or live touches can be missed indefinitely.
    zone = plan.get("entry_zone") or {}
    low, high = zone.get("low"), zone.get("high")
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)) or low > high:
        return False
    targets = plan.get("targets") or {}
    if not targets:
        return False
    entry, stop = plan.get("entry"), plan.get("stop_loss")
    if not isinstance(entry, (int, float)) or not isinstance(stop, (int, float)):
        return False
    if plan.get("side") == "long" and not stop < entry < min(targets.values()):
        return False
    if plan.get("side") == "short" and not max(targets.values()) < entry < stop:
        return False
    return float(low) <= live_price <= float(high)


def _signal_message(event: dict[str, Any]) -> str:
    side = "خرید 🟢 (BUY)" if event.get("direction") == "bullish" else "فروش 🔴 (SELL)"
    targets = event.get("targets") or {}
    target_text = " | ".join(
        f"TP{i}: {targets[key]:.8g}" for i, key in enumerate(("tp1", "tp2", "tp3", "tp4"), 1)
        if key in targets
    )
    lines = [
        "🚨 NEXUS FUTURES | سیگنال خودکار نهایی موتور سوم",
        "🌟 نشان طلایی کنار نام ارز = امتیاز نامزد بالاتر از ۸۰.",
        f"ارز: {event.get('symbol')} {'🌟' if float(event.get('candidate_score') or 0) > 80 else ''} | امتیاز نامزد: {event.get('candidate_score', 'ناموجود')} | جهت: {side}",
        "Technical Rating ALL: " + _format_technical_rating_all(event.get("technical_rating")),
        f"زمان تحقق شرایط: {event.get('signal_at')}",
        f"قیمت زنده هنگام تأیید: {event.get('live_price', 0):.8g}",
        f"قیمت ورود محاسبه‌شده: {event.get('entry_price', 0):.8g}",
        f"محدوده ورود: {event.get('entry_zone', {}).get('low', 0):.8g} تا {event.get('entry_zone', {}).get('high', 0):.8g}",
        f"حد ضرر ساختاری 1H: {event.get('stop_loss', 0):.8g}",
        f"اهداف ساختاری 1H: {target_text}",
        f"ریسک قیمتی تا حد ضرر: {event.get('risk_pct_price', 0):.2f}%",
        f"اهرم محاسباتی: {event.get('recommended_leverage', 10)}x | زیان مارجین برآوردی تا SL: {event.get('margin_loss_pct_at_recommended_leverage', 0):.1f}%",
        f"محرک ورود: {event.get('trigger', 'نامشخص')} | نسبت حجم 5M: {event.get('volume_ratio_5m') if event.get('volume_ratio_5m') is not None else 'ناموجود'}",
        f"همگرایی 3 از 8: {event.get('entry_confluence_score', 'N/A')}/8 | MACD: {event.get('macd_confirmation', 'N/A')} | SQZMOM: {event.get('sqzmom_confirmation', 'N/A')} | RSI5m: {event.get('rsi14_5m', 'N/A')} | SMC: {event.get('smc_zone_status', 'N/A')}",
        f"تأییدهای ورود: {event.get('entry_confluence_checks', {})} | BB%B: {(event.get('bollinger_5m') or {}).get('percent_b', 'N/A')} | ADX5m: {(event.get('dmi_adx_5m') or {}).get('adx', 'N/A')} | ساختار5m: {(event.get('structure_5m') or {}).get('state', 'N/A')}",
        f"فیلتر نهایی BTC: {event.get('btc_final_check', {}).get('reason', 'N/A')} | جهت 1H/4H: {event.get('btc_final_check', {}).get('btc_1h_direction', 'N/A')}/{event.get('btc_final_check', {}).get('btc_4h_direction', 'N/A')} | مرحله 1H: {event.get('btc_final_check', {}).get('btc_1h_stage', 'N/A')} | اطمینان: {event.get('btc_final_check', {}).get('btc_1h_confidence', 'N/A')} | زمان بررسی: {event.get('btc_final_check', {}).get('checked_at', 'N/A')}",
    ]
    lines.extend(_format_market_snapshot("بیت‌کوین", event.get("btc_market") or {}))
    lines.extend(_format_market_snapshot("طلا / XAUT", event.get("gold_market") or {}))
    lines.extend(_format_market_snapshot("ارز سیگنال", event.get("asset_market") or {}))
    lines.append("این پیام سیگنال تحلیلی است؛ هیچ سفارش معاملاتی به صرافی ارسال نشده است.")
    return "\n".join(lines)


def _load_ticker_prices(client: KrakenPublicClient, symbols: list[str]) -> dict[str, float]:
    wanted = {str(x).upper() for x in symbols}
    prices: dict[str, float] = {}
    for ticker in client.get_perpetual_tickers():
        symbol = str(ticker.get("symbol") or "").upper()
        if symbol not in wanted:
            continue
        try:
            price = float(ticker.get("last"))
        except (TypeError, ValueError):
            continue
        if price > 0:
            prices[symbol] = price
    return prices


def _deliver_pending_signal_events(
    events: list[dict[str, Any]], token: str, repository: str
) -> int:
    """Deliver archived signals with retry semantics; persist successful deliveries."""
    delivered_count = 0
    changed = False
    for event in events:
        if event.get("delivery_status") != "pending":
            continue
        try:
            if send_telegram(_signal_message(event)):
                event["delivery_status"] = "delivered"
                event["delivered_at"] = utc_now().isoformat()
                delivered_count += 1
                changed = True
        except Exception as exc:
            print(
                f"engine3: signal delivery remains pending: {type(exc).__name__}: {exc}",
                flush=True,
            )
    if changed:
        save_json(
            ENGINE3_ARCHIVE_PATH,
            {"schema_version": "nexus.engine3.signals.v1", "events": events},
            token, repository, "Mark NEXUS Engine 3 signal delivery status",
        )
    return delivered_count



def _btc_final_signal_gate(client: KrakenPublicClient, direction: str) -> dict[str, Any]:
    """Recheck fresh closed BTC 1H/4H candles immediately before a final signal."""
    checked_at = utc_now().isoformat()
    try:
        now_ms = int(utc_now().timestamp() * 1000)
        raw_1h = client.get_candles(BTC_SYMBOL, "1h", lookback_hours=240)
        raw_4h = client.get_candles(BTC_SYMBOL, "4h", lookback_hours=1440)
        closed_1h = _closed_candles(raw_1h, 3600, now_ms)
        closed_4h = _closed_candles(raw_4h, 14400, now_ms)
        if not closed_1h or not closed_4h:
            return {"allowed": False, "reason": "btc_closed_candles_unavailable", "checked_at": checked_at}
        if now_ms - closed_1h[-1]["time"] > 2 * 3600 * 1000:
            return {"allowed": False, "reason": "btc_1h_data_stale", "checked_at": checked_at}
        if now_ms - closed_4h[-1]["time"] > 8 * 3600 * 1000:
            return {"allowed": False, "reason": "btc_4h_data_stale", "checked_at": checked_at}
        regime = analyze_btc_market_regime(closed_1h, closed_4h)
        frames = regime.get("timeframes") or {}
        h1 = frames.get("1h") or {}
        h4 = frames.get("4h") or {}
        btc_1h = h1.get("direction", "unknown")
        btc_4h = h4.get("direction", "unknown")
        btc_stage = h1.get("stage")
        btc_confidence = h1.get("confidence")
        stage_allowed = btc_stage in ("early", "middle")
        allowed = (
            regime.get("status") == "ok"
            and h1.get("status") == "ok"
            and h4.get("status") == "ok"
            and btc_1h == direction
            and btc_4h == direction
            and stage_allowed
        )
        if allowed:
            reason = "btc_direction_and_phase_confirmed"
        elif btc_stage in ("late", "range"):
            reason = "btc_late_range_or_unconfirmed_phase"
        elif btc_stage == "transition":
            reason = "btc_regime_transition_not_confirmed"
        elif not stage_allowed:
            reason = "btc_regime_stage_unavailable"
        else:
            reason = "btc_direction_changed_or_unconfirmed"
        return {
            "allowed": allowed,
            "reason": reason,
            "btc_1h_direction": btc_1h,
            "btc_4h_direction": btc_4h,
            "btc_1h_stage": btc_stage,
            "btc_1h_confidence": btc_confidence,
            "checked_at": checked_at,
        }
    except Exception as exc:
        return {
            "allowed": False,
            "reason": f"btc_final_check_failed:{type(exc).__name__}",
            "checked_at": checked_at,
        }


def run_engine3_cycle(token: str, repository: str) -> None:
    document, _ = load_json(ENGINE2_PATH, token, repository, default={})
    document = document if isinstance(document, dict) else {}
    candidates = list(document.get("active_candidates") or [])
    archive, _ = load_json(ENGINE3_ARCHIVE_PATH, token, repository, default={"events": []})
    archive = archive if isinstance(archive, dict) else {"events": []}
    events = list(archive.get("events") or [])
    # Delivery retries must run even when Engine 2 currently has no candidates
    # or the BTC scan gate is closed.
    _deliver_pending_signal_events(events, token, repository)
    btc_gate = document.get("btc_gate") or {}
    if candidates and not btc_gate.get("active"):
        paused_status = {
            "schema_version": "nexus.engine3.status.v1",
            "checked_at": utc_now().isoformat(),
            "candidate_count": len(candidates),
            "paused_candidate_count": len(candidates),
            "signal_count": 0,
            "pending_delivery_count": sum(
                1 for event in events if event.get("delivery_status") == "pending"
            ),
            "plans": [],
            "btc_gate": btc_gate,
            "reason": "btc_gate_closed_monitoring_paused",
        }
        save_json(ENGINE3_STATUS_PATH, paused_status, token, repository,
                  "Pause NEXUS Engine 3 while BTC scan gate is closed")
        print(json.dumps({
            "engine": "engine3", "status": "paused",
            "reason": "btc_gate_closed_monitoring_paused",
            "paused_candidates": len(candidates),
        }, ensure_ascii=False), flush=True)
        return
    if not candidates:
        empty_status = {
            "schema_version": "nexus.engine3.status.v1",
            "checked_at": utc_now().isoformat(),
            "candidate_count": 0,
            "signal_count": 0,
            "pending_delivery_count": sum(
                1 for event in events if event.get("delivery_status") == "pending"
            ),
            "plans": [],
            "reason": "no_active_engine2_candidates",
        }
        save_json(ENGINE3_STATUS_PATH, empty_status, token, repository,
                  "Publish empty NEXUS Engine 3 monitoring status")
        print("engine3: no active Engine 2 candidates to monitor.", flush=True)
        return
    signalled_ids = {str(x.get("candidate_id")) for x in events if x.get("candidate_id")}
    state, _ = load_json(ENGINE3_STATE_PATH, token, repository, default={})
    state = state if isinstance(state, dict) else {}
    resolved = state.get("resolved_candidates") or {}
    if isinstance(resolved, list):
        resolved = {str(x): {"reason": "legacy_resolved"} for x in resolved}
    resolved = dict(resolved)
    candidate_windows = dict(state.get("candidate_windows") or {})
    now = utc_now()
    active_for_entry: list[dict[str, Any]] = []
    for candidate in candidates:
        cid = str(candidate.get("candidate_id") or "")
        if not cid:
            continue
        window = candidate_windows.get(cid)
        if not window:
            first_seen = now
            window = {
                "first_seen_at": first_seen.isoformat(),
                "expires_at": first_seen.timestamp() + CANDIDATE_TTL_SECONDS,
            }
            candidate_windows[cid] = window
        first_seen = parse_time(window.get("first_seen_at")) or now
        # Engine 2 is authoritative: a fresh 30-minute confirmation refreshes
        # candidate["expires_at"]; Engine 3 must honor it without resetting it
        # on every 60-second monitoring cycle.
        candidate_deadline = candidate.get("expires_at")
        if candidate_deadline is not None:
            expires_at = float(candidate_deadline)
        else:
            # Engine 2 selection time does not start the first entry-search window.
            expires_at = first_seen.timestamp() + CANDIDATE_TTL_SECONDS
        window["expires_at"] = expires_at
        window["last_selected_at"] = candidate.get("last_selected_at") or candidate.get("selected_at")
        candidate_windows[cid] = window
        candidate["first_seen_at"] = first_seen.isoformat()
        candidate["expires_at"] = expires_at
        if expires_at <= now.timestamp():
            resolved[cid] = {
                "symbol": candidate.get("symbol"), "direction": candidate.get("direction"),
                "reason": "thirty_minute_entry_window_expired", "resolved_at": now.isoformat(),
            }
            candidate_windows.pop(cid, None)
            continue
        active_for_entry.append(candidate)
    candidates = active_for_entry
    if not candidates:
        save_json(ENGINE3_STATE_PATH, {
            "schema_version": "nexus.engine3.state.v1",
            "updated_at": utc_now().isoformat(),
            "resolved_candidates": resolved,
            "candidate_windows": candidate_windows,
        }, token, repository, "Persist NEXUS Engine 3 expired candidate windows")
        save_json(ENGINE3_STATUS_PATH, {
            "schema_version": "nexus.engine3.status.v1",
            "checked_at": utc_now().isoformat(),
            "candidate_count": 0, "signal_count": 0,
            "pending_delivery_count": sum(1 for event in events if event.get("delivery_status") == "pending"),
            "plans": [], "reason": "all_candidates_expired_or_resolved",
        }, token, repository, "Publish NEXUS Engine 3 expired candidate status")
        return

    save_json(ENGINE3_STATE_PATH, {
        "schema_version": "nexus.engine3.state.v1",
        "updated_at": utc_now().isoformat(),
        "resolved_candidates": resolved,
        "candidate_windows": candidate_windows,
    }, token, repository, "Start and persist NEXUS Engine 3 thirty-minute candidate windows")

    engine1_context, _ = load_json(ENGINE1_PATH, token, repository, default={})
    engine1_context = engine1_context if isinstance(engine1_context, dict) else {}
    planner = EntryTradePlanner()
    ranked = {"selected_top_10": candidates, "generated_at": document.get("generated_at")}
    result = planner.run(ranked)
    symbols = [str(x.get("symbol")) for x in candidates if x.get("symbol")]
    prices = _load_ticker_prices(planner.client, symbols + [BTC_SYMBOL, "PF_XAUTUSD"])
    candidate_by_symbol = {str(x.get("symbol")): x for x in candidates}
    new_events = []
    btc_final_checks: dict[str, dict[str, Any]] = {}
    for plan in result.get("plans") or []:
        symbol = str(plan.get("symbol") or "")
        candidate = candidate_by_symbol.get(symbol) or {}
        candidate_id = str(candidate.get("candidate_id") or "")
        if not candidate_id:
            continue
        expires_at = candidate.get("expires_at")
        if expires_at is not None and float(expires_at) <= utc_now().timestamp():
            resolved[candidate_id] = {"symbol": symbol, "direction": candidate.get("direction"), "reason": "thirty_minute_entry_window_expired", "resolved_at": utc_now().isoformat()}
            candidate_windows.pop(candidate_id, None)
            continue
        if plan.get("direction") != candidate.get("direction"):
            continue
        if plan.get("status") == "invalidated":
            resolved[candidate_id] = {
                "symbol": symbol, "direction": candidate.get("direction"),
                "reason": "engine3_invalidated", "resolved_at": utc_now().isoformat(),
            }
            candidate_windows.pop(candidate_id, None)
            continue
        if candidate_id in signalled_ids:
            resolved[candidate_id] = {
                "symbol": symbol, "direction": candidate.get("direction"),
                "reason": "signal_already_archived", "resolved_at": utc_now().isoformat(),
            }
            candidate_windows.pop(candidate_id, None)
            continue
        live_price = prices.get(symbol.upper())
        entry_confirmed_live = live_entry_confirmed(plan, live_price)
        # Publish the live-price gate result in status for transparent diagnosis.
        # This is observability only; it does not relax or alter signal conditions.
        plan["live_price"] = live_price
        plan["live_entry_confirmed"] = entry_confirmed_live
        if not entry_confirmed_live:
            continue
        direction = str(candidate.get("direction") or "")
        if direction not in btc_final_checks:
            btc_final_checks[direction] = _btc_final_signal_gate(planner.client, direction)
        btc_check = btc_final_checks[direction]
        if not btc_check.get("allowed"):
            resolved[candidate_id] = {
                "symbol": symbol, "direction": direction,
                "reason": "btc_final_direction_mismatch",
                "btc_final_check": btc_check,
                "resolved_at": utc_now().isoformat(),
            }
            candidate_windows.pop(candidate_id, None)
            print(f"engine3: BTC final gate cancelled {symbol}: {btc_check.get('reason')}", flush=True)
            continue
        signal_id = hashlib.sha256(candidate_id.encode()).hexdigest()[:24]
        event = {
            "signal_id": signal_id,
            "candidate_id": candidate_id,
            "symbol": symbol,
            "direction": candidate.get("direction"),
            "candidate_score": candidate.get("score"),
            "technical_rating": candidate.get("technical_rating") or {},
            "signal_at": utc_now().isoformat(),
            "live_price": live_price,
            "entry_price": plan.get("entry"),
            "entry_zone": plan.get("entry_zone"),
            "stop_loss": plan.get("stop_loss"),
            "targets": plan.get("targets") or {},
            "risk_pct_price": plan.get("risk_pct_price"),
            "recommended_leverage": plan.get("recommended_leverage"),
            "margin_loss_pct_at_recommended_leverage": plan.get("margin_loss_pct_at_recommended_leverage"),
            "trigger": plan.get("trigger"),
            "volume_ratio_5m": plan.get("volume_ratio_5m"),
            "entry_basis": plan.get("entry_basis"),
            "source_engine2_generated_at": document.get("generated_at"),
            "source_engine1_generated_at": document.get("source_engine1_generated_at"),
            "btc_gate": document.get("btc_gate") or {},
            "btc_final_check": btc_check,
            "btc_market": _market_snapshot(engine1_context, BTC_SYMBOL, prices),
            "gold_market": _market_snapshot(engine1_context, "PF_XAUTUSD", prices),
            "asset_market": _market_snapshot(engine1_context, symbol, prices),
            "entry_confluence_score": plan.get("entry_confluence_score"),
            "entry_confluence_checks": plan.get("entry_confluence_checks"),
            "macd_confirmation": plan.get("macd_confirmation"),
            "sqzmom_confirmation": plan.get("sqzmom_confirmation"),
            "rsi14_5m": plan.get("rsi14_5m"),
            "smc_zone_status": plan.get("smc_zone_status"),
            "bollinger_5m": plan.get("bollinger_5m"),
            "dmi_adx_5m": plan.get("dmi_adx_5m"),
            "structure_5m": plan.get("structure_5m"),
            "delivery_status": "pending",
        }
        new_events.append(event)
        signalled_ids.add(candidate_id)
        resolved[candidate_id] = {
            "symbol": symbol, "direction": candidate.get("direction"),
            "reason": "signal_issued", "resolved_at": event["signal_at"],
        }
        candidate_windows.pop(candidate_id, None)

    if new_events:
        events.extend(new_events)
        archive = {"schema_version": "nexus.engine3.signals.v1", "events": events}
        # Persist the signal before attempting Telegram delivery, then deliver
        # immediately in this same cycle rather than waiting for the next poll.
        save_json(ENGINE3_ARCHIVE_PATH, archive, token, repository,
                  "Archive automatic NEXUS Engine 3 final signals")
        _deliver_pending_signal_events(events, token, repository)

    # Resolve any candidate whose signal was already archived before this cycle.
    for candidate in candidates:
        cid = str(candidate.get("candidate_id") or "")
        if cid and cid in signalled_ids and cid not in resolved:
            resolved[cid] = {
                "symbol": candidate.get("symbol"), "direction": candidate.get("direction"),
                "reason": "signal_already_archived", "resolved_at": utc_now().isoformat(),
            }
            candidate_windows.pop(cid, None)

    state = {
        "schema_version": "nexus.engine3.state.v1",
        "updated_at": utc_now().isoformat(),
        "resolved_candidates": resolved,
        "candidate_windows": candidate_windows,
    }
    save_json(ENGINE3_STATE_PATH, state, token, repository,
              "Persist NEXUS Engine 3 candidate resolution state")
    status = {
        "schema_version": "nexus.engine3.status.v1",
        "checked_at": utc_now().isoformat(),
        "candidate_count": len(candidates),
        "signal_count": len(new_events),
        "plans": [
            {
                "symbol": x.get("symbol"), "direction": x.get("direction"),
                "technical_rating": (candidate_by_symbol.get(str(x.get("symbol") or "")) or {}).get("technical_rating") or {},
                "live_price": prices.get(str(x.get("symbol") or "").upper()),
                "live_price_inside_entry_zone": (
                    prices.get(str(x.get("symbol") or "").upper()) is not None
                    and isinstance((x.get("entry_zone") or {}).get("low"), (int, float))
                    and isinstance((x.get("entry_zone") or {}).get("high"), (int, float))
                    and (x.get("entry_zone") or {}).get("low")
                    <= prices.get(str(x.get("symbol") or "").upper())
                    <= (x.get("entry_zone") or {}).get("high")
                ),
                "status": x.get("status"), "entry_status": x.get("entry_status"),
                "entry": x.get("entry"), "entry_zone": x.get("entry_zone"),
                "distance_to_entry_pct": x.get("distance_to_entry_pct"),
                "entry_confluence_score": x.get("entry_confluence_score"),
                "entry_confluence_checks": x.get("entry_confluence_checks"),
                "live_price": x.get("live_price"),
                "live_entry_confirmed": x.get("live_entry_confirmed", False),
                "macd_confirmation": x.get("macd_confirmation"),
                "sqzmom_confirmation": x.get("sqzmom_confirmation"),
                "rsi14_5m": x.get("rsi14_5m"),
                "smc_zone_status": x.get("smc_zone_status"),
                "smc_order_block_5m": x.get("smc_order_block_5m"),
                "reason": x.get("reason"),
            }
            for x in (result.get("plans") or [])
        ],
    }
    save_json(ENGINE3_STATUS_PATH, status, token, repository,
              "Publish NEXUS Engine 3 monitoring status")
    print(json.dumps({
        "engine": "engine3", "status": "ok", "candidates": len(candidates),
        "signals_created": len(new_events),
        "signal_symbols": [x.get("symbol") for x in new_events],
        "invalidated": sum(1 for x in result.get("plans", []) if x.get("status") == "invalidated"),
    }, ensure_ascii=False), flush=True)


def run_once(engine: str, token: str, repository: str) -> None:
    if engine == "engine1":
        run_engine1_cycle(token, repository)
    elif engine == "engine2":
        run_engine2_cycle(token, repository)
    elif engine == "engine3":
        run_engine3_cycle(token, repository)
    else:
        raise ValueError(f"Unsupported engine: {engine}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent continuous NEXUS engine runner")
    parser.add_argument("--engine", choices=("engine1", "engine2", "engine3"), required=True)
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit.")
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repository:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required.")
    interval = INTERVALS[args.engine]
    session_limit = SESSION_SECONDS[args.engine]
    session_started = time.monotonic()
    cycle_number = 0
    while True:
        cycle_number += 1
        started = time.monotonic()
        try:
            run_once(args.engine, token, repository)
        except Exception as exc:
            print(
                f"{args.engine} cycle #{cycle_number} failed: {type(exc).__name__}: {exc}",
                flush=True,
            )
        if args.once or time.monotonic() - session_started >= session_limit:
            break
        elapsed = time.monotonic() - started
        time.sleep(max(5.0, interval - elapsed))
    print(f"{args.engine} session ended after {cycle_number} cycle(s).", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
