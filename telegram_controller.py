from __future__ import annotations

import base64
import io
import gzip
import json
import os
import time
import zipfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any

import requests

API = "https://api.telegram.org"
GITHUB_API = "https://api.github.com"
REPO = os.environ.get("GITHUB_REPOSITORY", "javidiiran/nexus-futures")
WORKFLOW = "nexus-futures.yml"
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
TIMEOUT = 35
POLL_WINDOW_SECONDS = 350
LONG_POLL_SECONDS = 25


def telegram(method: str, payload: dict[str, Any]) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.post(
                f"{API}/bot{BOT_TOKEN}/{method}", json=payload, timeout=TIMEOUT
            )
            if response.status_code == 429 and attempt < 2:
                retry_after = response.json().get("parameters", {}).get("retry_after", 2)
                time.sleep(min(10, max(1, int(retry_after))))
                continue
            response.raise_for_status()
            data = response.json()
            if not data.get("ok"):
                raise RuntimeError(f"Telegram {method} failed: {data}")
            return data["result"]
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
    if last_error:
        raise last_error
    raise RuntimeError(f"Telegram {method} failed after retries")


def github_get(path: str) -> dict[str, Any]:
    response = requests.get(
        f"{GITHUB_API}{path}",
        headers={"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


TECHNICAL_RATING_TIMEFRAMES = ("5m", "15m", "30m", "1h", "4h", "1d")


def format_technical_rating_detail(value: dict[str, Any] | None) -> str:
    ratings = value or {}
    if isinstance(ratings.get("ratings"), dict):
        ratings = ratings["ratings"]
    labels = {"BULLISH": "صعودی", "BEARISH": "نزولی", "NEUTRAL": "خنثی"}
    return " | ".join(
        f"{tf}={labels.get(str(ratings.get(tf) or '').upper(), 'ناموجود')}"
        for tf in TECHNICAL_RATING_TIMEFRAMES
    )


def format_technical_rating_all(value: dict[str, Any] | None, direction: str | None = None) -> str:
    """Six dots encode Technical Rating ALL alignment against the asset's permitted signal direction."""
    ratings = value or {}
    if isinstance(ratings.get("ratings"), dict):
        ratings = ratings["ratings"]
    expected = "BULLISH" if direction == "bullish" else "BEARISH" if direction == "bearish" else None
    opposite = "BEARISH" if expected == "BULLISH" else "BULLISH" if expected == "BEARISH" else None
    output = []
    for timeframe in TECHNICAL_RATING_TIMEFRAMES:
        rating = str(ratings.get(timeframe) or "").upper()
        if rating == "NEUTRAL":
            output.append("🟡")
        elif expected and rating == expected:
            output.append("🟢")
        elif opposite and rating == opposite:
            output.append("🔴")
        else:
            output.append("⚪")
    return "".join(output)


def send_report(text: str) -> None:
    """Send a complete report in Telegram-safe chunks, keeping the menu on the final part."""
    chunks = []
    remaining = text
    while len(remaining) > 3800:
        split = remaining.rfind("\n\n", 0, 3800)
        if split < 1000:
            split = remaining.rfind("\n", 0, 3800)
        if split < 1:
            split = 3800
        chunks.append(remaining[:split])
        remaining = remaining[split:].lstrip()
    if remaining:
        chunks.append(remaining)
    for index, chunk in enumerate(chunks):
        payload = {"chat_id": CHAT_ID, "text": chunk, "disable_web_page_preview": True}
        if index == len(chunks) - 1:
            payload["reply_markup"] = keyboard()
        telegram("sendMessage", payload)


def latest_report_bundle(filename: str, fallback: str) -> tuple[str, list[tuple[str, bytes]]]:
    runs = github_get(f"/repos/{REPO}/actions/workflows/{WORKFLOW}/runs?status=success&per_page=30")
    for run in runs.get("workflow_runs", []):
        if run.get("head_branch") != "main":
            continue
        artifacts = github_get(f"/repos/{REPO}/actions/runs/{run['id']}/artifacts")
        artifact = next((a for a in artifacts.get("artifacts", [])
                         if a.get("name") == "nexus-daily-market-and-top10" and not a.get("expired")), None)
        if not artifact:
            continue
        url = f"{GITHUB_API}/repos/{REPO}/actions/artifacts/{artifact['id']}/zip"
        response = requests.get(
            url,
            headers={"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"},
            timeout=60,
        )
        response.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            candidates = [name for name in archive.namelist() if name.endswith(filename)]
            if not candidates:
                continue
            report_text = archive.read(candidates[0]).decode("utf-8")
            images = [
                (name, archive.read(name))
                for name in archive.namelist()
                if name.lower().endswith(".png") and "/charts/" in f"/{name.lower()}"
            ]
            images.sort(key=lambda item: item[0])
            return report_text, images
    return fallback, []


def latest_report(filename: str, fallback: str) -> str:
    return latest_report_bundle(filename, fallback)[0]

def _load_latest_artifact_snapshot() -> dict[str, Any]:
    """Recover the latest completed cycle from its Actions artifact if the pointer is not published."""
    # Search all recent successful workflow pages; test-only runs must not hide
    # the latest completed market-scan artifact from Telegram report buttons.
    for page in range(1, 11):
        runs = github_get(
            f"/repos/{REPO}/actions/workflows/{WORKFLOW}/runs"
            f"?status=success&per_page=100&page={page}"
        )
        page_runs = runs.get("workflow_runs", [])
        if not page_runs:
            break
        for run in page_runs:
            if run.get("head_branch") != "main":
                continue
            artifacts = github_get(f"/repos/{REPO}/actions/runs/{run['id']}/artifacts")
            artifact = next((item for item in artifacts.get("artifacts", [])
                             if item.get("name") == "nexus-daily-market-and-top10"
                             and not item.get("expired")), None)
            if not artifact:
                continue
            response = requests.get(
                f"{GITHUB_API}/repos/{REPO}/actions/artifacts/{artifact['id']}/zip",
                headers={"Authorization": f"Bearer {GITHUB_TOKEN}",
                         "Accept": "application/vnd.github+json"},
                timeout=60,
            )
            response.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                names = archive.namelist()
                def read_json(suffix: str) -> dict[str, Any]:
                    match = next((name for name in names if name.endswith(suffix)), None)
                    return json.loads(archive.read(match).decode("utf-8")) if match else {}
                def read_text(suffix: str) -> str:
                    match = next((name for name in names if name.endswith(suffix)), None)
                    return archive.read(match).decode("utf-8") if match else ""
                charts: dict[str, str] = {}
                for name in names:
                    if name.lower().endswith(".png") and "/charts/" in f"/{name.lower()}":
                        symbol = name.rsplit("/", 1)[-1][:-4]
                        charts[symbol] = base64.b64encode(archive.read(name)).decode("ascii")
                engine2 = read_json("engine2_top10.json")
                engine3 = read_json("engine3_entry_plans.json")
                engine2_symbols = [item.get("symbol") for item in (engine2.get("selected_top_20") or engine2.get("selected_top_10") or [])
                                   if item.get("symbol")]
                engine3_symbols = [item.get("symbol") for item in engine3.get("plans", [])
                                   if item.get("status") == "setup_ready" and item.get("symbol")]
                if not engine2_symbols and not read_text("engine2_telegram_report.txt"):
                    continue
                return {
                    "schema_version": "nexus.latest-results.v2",
                    "completed_at": run.get("updated_at") or run.get("created_at"),
                    "engine2_report": read_text("engine2_telegram_report.txt"),
                    "engine3_report": read_text("engine3_entry_report.txt"),
                    "engine1_context": read_json("engine1_context.json"),
                    "engine2": engine2, "engine3": engine3,
                    "six_timeframe_technical": read_json("six_timeframe_technical.json"),
                    "engine2_chart_symbols": engine2_symbols,
                    "engine3_chart_symbols": engine3_symbols,
                    "chart_images": charts,
                }
    raise RuntimeError("هنوز بستهٔ کامل و ذخیره‌شده‌ای از اسکن بازار برای دکمه‌ها در دسترس نیست؛ پس از پایان یک اسکن کامل دوباره تلاش کنید.")


def load_latest_results() -> dict[str, Any]:
    """Resolve the latest pointer, with a saved Actions artifact as recovery source."""
    try:
        payload = github_get(f"/repos/{REPO}/contents/data/latest_scan_results.json?ref=main")
    except requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code != 404:
            raise
        return _load_latest_artifact_snapshot()
    raw = base64.b64decode(payload.get("content", "")).decode("utf-8")
    latest = json.loads(raw)
    if not isinstance(latest, dict):
        raise RuntimeError("آخرین بسته نتایج اسکن معتبر نیست.")
    if latest.get("schema_version") == "nexus.latest-pointer.v1":
        package_path = latest.get("snapshot_path")
        if not package_path:
            raise RuntimeError("مسیر بسته کامل آخرین چرخه ثبت نشده است.")
        package_payload = github_get(f"/repos/{REPO}/contents/{package_path}?ref=main")
        package_content = package_payload.get("content") or ""
        if package_content.strip():
            package_raw = base64.b64decode(package_content).decode("utf-8")
        else:
            download_url = package_payload.get("download_url") or latest.get("snapshot_download_url")
            if not download_url:
                raise RuntimeError("نشانی دریافت بسته کامل آخرین چرخه موجود نیست.")
            response = requests.get(download_url, timeout=60)
            response.raise_for_status()
            package_raw = response.content.decode("utf-8")
        snapshot = json.loads(package_raw)
    else:
        snapshot = latest
    if not isinstance(snapshot, dict) or snapshot.get("schema_version") not in (
        "nexus.latest-results.v1", "nexus.latest-results.v2"
    ):
        raise RuntimeError("آخرین بسته نتایج اسکن معتبر نیست.")
    return snapshot


def load_latest_chart(symbol: str, snapshot: dict[str, Any]) -> bytes:
    """Read the chart file belonging to this exact immutable cycle package."""
    chart_path = (snapshot.get("chart_files") or {}).get(symbol)
    if chart_path:
        payload = github_get(f"/repos/{REPO}/contents/{chart_path}?ref=main")
        content = payload.get("content") or ""
        if content.strip():
            return base64.b64decode(content)
        download_url = payload.get("download_url")
        if not download_url:
            raise RuntimeError(f"نشانی نمودار {symbol} در مخزن موجود نیست.")
        response = requests.get(download_url, timeout=60)
        response.raise_for_status()
        return response.content
    encoded = (snapshot.get("chart_images") or {}).get(symbol)
    if encoded:
        return base64.b64decode(encoded, validate=True)
    raise RuntimeError(f"نمودار {symbol} در بسته آخرین چرخه وجود ندارد.")


def send_latest_engine_report(engine: str) -> None:
    key = "engine2_report" if engine == "engine2" else "engine3_report"
    snapshot = load_latest_results()
    report = snapshot.get(key)
    if not isinstance(report, str) or not report.strip():
        raise RuntimeError("گزارش ذخیره‌شده برای این موتور موجود نیست.")
    symbols_key = "engine2_chart_symbols" if engine == "engine2" else "engine3_chart_symbols"
    symbols = snapshot.get(symbols_key) or []
    label = "۲۰ ارز منتخب آخرین چرخه" if engine == "engine2" else "نقاط ورود آخرین چرخه"
    send_report(report)
    for symbol in symbols:
        try:
            image_bytes = load_latest_chart(symbol, snapshot)
            response = requests.post(
                f"{API}/bot{BOT_TOKEN}/sendPhoto",
                data={"chat_id": CHAT_ID, "caption": f"📈 {label} | {symbol}"},
                files={"photo": (symbol + ".png", io.BytesIO(image_bytes), "image/png")},
                timeout=45,
            )
            response.raise_for_status()
            if not response.json().get("ok"):
                raise RuntimeError(f"Telegram chart delivery failed for {symbol}")
        except Exception as exc:
            # Keep the saved text report available even if one optional chart is missing.
            telegram("sendMessage", {
                "chat_id": CHAT_ID,
                "text": f"⚠️ گزارش ارسال شد، اما نمودار {symbol} دریافت نشد: {str(exc)[:300]}",
            })


def send_report_bundle(filename: str, fallback: str, report_label: str) -> None:
    report_text, images = latest_report_bundle(filename, fallback)
    send_report(report_text)
    if not images:
        telegram("sendMessage", {
            "chat_id": CHAT_ID,
            "text": "⚠️ برای این گزارش هنوز تصویر نمودار در بسته خروجی وجود ندارد. یک اسکن کامل تازه اجرا کنید.",
            "reply_markup": keyboard(),
        })
        return
    for name, image_bytes in images:
        symbol = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        response = requests.post(
            f"{API}/bot{BOT_TOKEN}/sendPhoto",
            data={"chat_id": CHAT_ID, "caption": f"📈 {report_label} | {symbol} | نمودار قیمت و سطوح ساختاری"},
            files={"photo": (symbol + ".png", io.BytesIO(image_bytes), "image/png")},
            timeout=45,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram sendPhoto failed for {symbol}: {payload}")

def current_futures_prices(symbols: list[str]) -> dict[str, float]:
    """Fetch live last prices for the archived Kraken Futures recommendation symbols."""
    response = requests.get(
        "https://futures.kraken.com/derivatives/api/v3/tickers",
        headers={"Accept": "application/json", "User-Agent": "NEXUS-FUTURES/2.0"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    wanted = set(symbols)
    prices: dict[str, float] = {}
    for ticker in payload.get("tickers", []):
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


def build_manual_recommendation_report(
    archive: dict[str, Any],
    prices: dict[str, float],
    market_context: dict[str, Any] | None = None,
    six_tf: dict[str, dict[str, Any]] | None = None,
) -> str:
    events = sorted(
        archive.get("events") or [],
        key=lambda item: (item.get("proposed_at") or "", item.get("symbol") or ""),
    )
    market_context = market_context or {}
    market = market_context.get("market") or {}
    btc = market_context.get("btc") or {}
    btc_daily = btc.get("daily_trend") or {}
    state = market.get("market_state", market.get("regime", "نامشخص"))
    state_label = {
        "strong_bullish": "صعودی قدرتمند",
        "strong_bearish": "نزولی قدرتمند",
        "range": "رنج بازار؛ مجوز جهت‌دار فقط با روند معتبر BTC",
    }.get(state, "نامشخص")
    from main import format_asset_summary, format_market_asset_summary, format_btc_regime_report_lines
    xaut = (market_context.get("assets") or {}).get("PF_XAUTUSD") or {}
    lines = [
        "🌍 وضعیت بازار و روند غالب",
        f"بازار: {state_label} | پهنا: صعودی {market.get('bullish_count', 0)} "
        f"({market.get('bullish_pct', 0)}%)، نزولی {market.get('bearish_count', 0)} "
        f"({market.get('bearish_pct', 0)}%)، خنثی {market.get('neutral_count', 0)}",
        "━━ وضعیت بیت‌کوین (BTC) ━━",
        *format_btc_regime_report_lines(btc),
        format_market_asset_summary("PF_XBTUSD", btc, six_tf),
        "━━ وضعیت طلا (XAUT) ━━",
        format_market_asset_summary("PF_XAUTUSD", xaut, six_tf),
        "",
        "📚 گزارش دستی NEXUS FUTURES | تمام پیشنهادهای ثبت‌شده",
        "آرشیو دائمی | ترتیب: زمان پیشنهاد",
        "🟩 حرکت هم‌جهت | 🟥 حرکت خلاف جهت | ⬜ قیمت زنده ناموجود یا بدون تغییر",
        "",
    ]
    if not events:
        lines.append("هنوز پیشنهادی در آرشیو ثبت نشده است.")
        return "\n".join(lines)
    tehran = ZoneInfo("Asia/Tehran")
    for index, event in enumerate(events, 1):
        symbol = str(event.get("symbol") or "نامشخص")
        direction = event.get("direction")
        direction_fa = "صعودی" if direction == "bullish" else "نزولی" if direction == "bearish" else "نامشخص"
        proposed = event.get("proposal_price")
        current = prices.get(symbol)
        if isinstance(proposed, (int, float)) and proposed > 0 and current is not None:
            change = (current / proposed - 1.0) * 100.0
            aligned = (change > 0) if direction == "bullish" else (change < 0) if direction == "bearish" else False
            square = "🟩" if aligned else "🟥" if change != 0 else "⬜"
            change_text = f"{change:+.2f}%"
            proposed_text = f"{proposed:.8g}"
            current_text = f"{current:.8g}"
        else:
            square = "⬜"
            change_text = "ناموجود"
            proposed_text = f"{proposed:.8g}" if isinstance(proposed, (int, float)) else "ناموجود"
            current_text = "ناموجود"
        stamp = event.get("proposed_at") or ""
        try:
            moment = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(tehran)
            time_text = moment.strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            time_text = "زمان نامشخص"
        display_item = {
            "symbol": symbol,
            "direction": direction,
            "technical_rating": event.get("technical_rating") or {},
            "hourly": event.get("hourly") or {},
            "daily_return_24h_pct": event.get("daily_return_24h_pct"),
        }
        lines.append(f"{format_asset_summary(display_item, six_tf)} | {square} | {time_text} تهران")
        lines.append(
            f"   قیمت پیشنهاد: {proposed_text} | قیمت فعلی: {current_text} | تغییر: {change_text}"
        )
    return "\n".join(lines)

def send_manual_recommendation_report() -> None:
    try:
        payload = github_get(f"/repos/{REPO}/contents/data/signal_archive.json?ref=main")
        raw = base64.b64decode(payload.get("content", "")).decode("utf-8")
        archive = json.loads(raw)
    except requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code != 404:
            raise
        archive = {"events": []}
    events = archive.get("events") or []
    symbols = sorted({str(item.get("symbol")) for item in events if item.get("symbol")})
    try:
        prices = current_futures_prices(symbols) if symbols else {}
    except Exception as exc:
        # The manual archive report must remain available even if the live ticker API is down.
        print(f"Live prices unavailable for manual report: {type(exc).__name__}: {exc}", flush=True)
        prices = {}
    try:
        snapshot = load_latest_results()
        market_context = snapshot.get("engine1_context") or {}
        six_tf = snapshot.get("six_timeframe_technical") or {}
    except Exception as exc:
        print(f"Latest market context unavailable for manual report: {type(exc).__name__}: {exc}", flush=True)
        market_context, six_tf = {}, {}
    send_report(build_manual_recommendation_report(archive, prices, market_context, six_tf))


def _fresh_engine2_handoff(document: dict[str, Any]) -> bool:
    if not document.get("source_engine1_fresh"):
        return False
    value = document.get("source_engine1_generated_at")
    if not value:
        return False
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        return 0 <= age <= 15 * 60
    except (TypeError, ValueError):
        return False


def _load_matching_engine1_context(document: dict[str, Any]) -> dict[str, Any] | None:
    if not _fresh_engine2_handoff(document):
        return None
    embedded = document.get("market_context")
    if isinstance(embedded, dict) and isinstance(embedded.get("btc"), dict):
        return embedded
    payload = github_get(f"/repos/{REPO}/contents/data/engine1_latest.json?ref=main")
    stored = json.loads(base64.b64decode(payload.get("content", "")).decode("utf-8"))
    if stored.get("_nexus_storage_encoding") == "gzip+base64":
        context = json.loads(gzip.decompress(base64.b64decode(stored.get("data", ""))).decode("utf-8"))
    else:
        context = stored
    if context.get("generated_at") != document.get("source_engine1_generated_at"):
        return None
    return context


def send_top20_candidates() -> None:
    """Render the single twenty-candidate Engine 2 ranking."""
    report_size = "۲۰"
    payload = github_get(f"/repos/{REPO}/contents/data/engine2_candidates.json?ref=main")
    raw = base64.b64decode(payload.get("content", "")).decode("utf-8")
    document = json.loads(raw)
    gate = document.get("btc_gate") or {}
    engine1_context = _load_matching_engine1_context(document)
    if engine1_context is None:
        send_report(f"📊 NEXUS FUTURES | {report_size} ارز برتر\nدادهٔ موتور اول تازه و منطبق با آخرین خروجی موتور دوم در دسترس نیست؛ برای جلوگیری از نمایش فهرست قدیمی، گزارش جهت‌دار متوقف شد.")
        return
    permitted_direction = gate.get("direction") if gate.get("active") else None
    source_candidates = document.get("selected_top_20") or []
    # Do not re-rank, filter, or reconstruct this list in Telegram:
    # its order and membership must be byte-for-byte the canonical Engine 2 handoff.
    candidates = list(source_candidates)
    selected_identity = [
        (str(item.get("candidate_id") or ""), str(item.get("symbol") or "").upper(),
         str(item.get("direction") or ""))
        for item in candidates
    ]
    active_identity = [
        (str(item.get("candidate_id") or ""), str(item.get("symbol") or "").upper(),
         str(item.get("direction") or ""))
        for item in (document.get("active_candidates") or [])
    ]
    btc_daily_direction = ((engine1_context.get("btc") or {}).get("daily_trend") or {}).get("direction")
    gate_open = bool(gate.get("active"))
    if (
        len(candidates) > 20
        or not document.get("generated_at")
        or document.get("selected_count") != len(candidates)
        or selected_identity != active_identity
        or any(not item[0] for item in selected_identity)
        or (gate_open and (
            permitted_direction not in ("bullish", "bearish")
            or btc_daily_direction != permitted_direction
            or any(item.get("direction") != permitted_direction for item in candidates)
        ))
        or (not gate_open and bool(candidates))
    ):
        send_report("📊 NEXUS FUTURES | لیست ۲۰ ارز\nخروجی موتور دوم با قرارداد فهرست یگانهٔ ۲۰تایی یا مجوز جهت روزانه سازگار نیست؛ فهرست ناقص/بازسازی‌شده نمایش داده نشد.")
        return
    direction_fa = {"bullish": "صعودی", "bearish": "نزولی"}.get(permitted_direction, "نامشخص")
    from main import format_market_asset_summary
    btc_context = engine1_context.get("btc") or {}
    xaut_context = (engine1_context.get("assets") or {}).get("PF_XAUTUSD") or {}
    from main import format_btc_regime_report_lines
    lines = [
        "📊 NEXUS FUTURES | لیست ۲۰ ارز | آخرین انتخاب موتور دوم",
        *format_btc_regime_report_lines(btc_context, include_smc=False),
        "وضعیت بیت‌کوین:",
        format_market_asset_summary("PF_XBTUSD", btc_context),
        "روند طلا / XAUT:",
        format_market_asset_summary("PF_XAUTUSD", xaut_context),
        f"جهت مجاز نهایی BTC: {direction_fa} | مرحله: {gate.get('stage_fa', gate.get('stage', 'نامشخص'))}",
        f"زمان آخرین انتخاب: {document.get('generated_at', document.get('updated_at', 'نامشخص'))}",
        f"تعداد نامزدهای نمایش‌داده‌شده: {len(candidates)} از حداکثر ۲۰",
        "ترتیب ثابت ردیف ارزها: دایره جهت، نام ارز، رشد روزانه، رشد ساعتی، سپس فقط شش دایره جهت‌دار Technical Rating ALL.",
        "فقط نامزدهای هم‌جهت با مجوز فعال روند روزانه BTC نمایش داده می‌شوند.",
        "",
    ]
    if not candidates:
        reasons = gate.get("rejection_reasons") or []
        lines.append("در آخرین بسته موتور دوم نامزد هم‌جهتی وجود ندارد یا مجوز BTC بسته است.")
        if reasons:
            lines.append("علت: " + "، ".join(reasons))
    from main import format_asset_summary
    for index, item in enumerate(candidates, 1):
        item_for_display = dict(item)
        item_for_display["rank"] = index
        lines.append(format_asset_summary(item_for_display))
    lines.extend(["", f"جهت مجاز نهایی برای کل فهرست: {direction_fa} | مجوز روزانه BTC: {'فعال' if gate.get('active') else 'بسته'}"])
    send_report("\n".join(lines))


def send_entry_points_report() -> None:
    """Show the exact latest complete Engine 3 plan snapshot for Engine 2's twenty candidates."""
    try:
        payload = github_get(f"/repos/{REPO}/contents/data/engine3_status.json?ref=main")
        status = json.loads(base64.b64decode(payload.get("content", "")).decode("utf-8"))
    except Exception as exc:
        send_report(
            "🎯 NEXUS FUTURES | گزارش دستی نقطه ورود ۲۰ ارز\n"
            f"خروجی ذخیره‌شده موتور سوم در دسترس نیست؛ گزارش قدیمی یا محاسبه جداگانه نمایش داده نشد. علت: {type(exc).__name__}"
        )
        return

    checked_at = status.get("checked_at")
    try:
        stamp = datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - stamp).total_seconds()
    except (TypeError, ValueError):
        age_seconds = float("inf")
    if age_seconds < 0 or age_seconds > 15 * 60:
        send_report(
            "🎯 NEXUS FUTURES | گزارش دستی نقطه ورود ۲۰ ارز\n"
            f"آخرین snapshot موتور سوم تازه نیست یا زمان آن معتبر نیست: {checked_at or 'نامشخص'}\n"
            "برای جلوگیری از نمایش نقطه ورود قدیمی، گزارش متوقف شد."
        )
        return

    if status.get("reason") in ("btc_gate_closed_monitoring_paused", "engine2_handoff_stale"):
        gate = status.get("btc_gate") or {}
        direction = {"bullish": "صعودی", "bearish": "نزولی"}.get(gate.get("direction"), "نامشخص")
        stage = gate.get("stage_fa", gate.get("stage", "نامشخص"))
        if status.get("reason") == "engine2_handoff_stale":
            message = (
                "🎯 NEXUS FUTURES | موتور سوم در انتظار خروجی تازه موتور دوم\\n"
                f"زمان آخرین خروجی موتور دوم: {status.get('source_engine2_generated_at', 'نامشخص')}\\n"
                "به‌دلیل قدیمی‌بودن داده موتور اول/دوم، هیچ ستاپ یا سیگنال قدیمی استفاده نمی‌شود. پس از انتشار handoff تازه، برنامه ورود دوباره محاسبه خواهد شد."
            )
        else:
            message = (
                "🎯 NEXUS FUTURES | موتور سوم متوقف به‌علت بسته‌شدن مجوز BTC روزانه\\n"
                f"جهت BTC: {direction} | مرحله: {stage}\\n"
                "هیچ ستاپ قدیمی برای ورود یا سیگنال جدید استفاده نمی‌شود. پس از بازشدن مجدد مجوز روزانه، موتور سوم از آخرین فهرست موتور دوم به‌روزرسانی خواهد شد."
            )
        send_report(message)
        return

    plans = status.get("plans") or []
    expected_count = status.get("candidate_count")
    if not isinstance(expected_count, int) or expected_count != len(plans):
        send_report(
            "🎯 NEXUS FUTURES | گزارش دستی نقطه ورود ۲۰ ارز\n"
            f"snapshot موتور سوم کامل نیست: تعداد نامزد اعلام‌شده {expected_count or 'نامشخص'}، تعداد برنامه ذخیره‌شده {len(plans)}.\n"
            "تا تکمیل snapshot، گزارش ناقص نمایش داده نمی‌شود."
        )
        return
    try:
        engine2_payload = github_get(f"/repos/{REPO}/contents/data/engine2_candidates.json?ref=main")
        engine2_document = json.loads(base64.b64decode(engine2_payload.get("content", "")).decode("utf-8"))
    except Exception:
        send_report("🎯 NEXUS FUTURES | گزارش دستی نقطه ورود ۲۰ ارز\nآخرین خروجی موتور دوم در دسترس نیست؛ تا تطبیق دو موتور، گزارش ارسال نشد.")
        return
    engine2_generated_at = engine2_document.get("generated_at")
    engine3_source_at = status.get("source_engine2_generated_at")
    engine2_candidates = engine2_document.get("selected_top_20") or []
    engine2_identity = [
        (str(item.get("candidate_id") or ""), str(item.get("symbol") or "").upper(),
         str(item.get("direction") or ""))
        for item in engine2_candidates
    ]
    engine3_identity = [
        (str(item.get("candidate_id") or ""), str(item.get("symbol") or "").upper(),
         str(item.get("direction") or ""))
        for item in plans
    ]
    engine2_source_at = status.get("source_engine2_generated_at")
    if (
        not engine2_generated_at
        or engine3_source_at != engine2_generated_at
        or engine2_source_at != engine2_generated_at
        or engine2_identity != engine3_identity
        or len(engine2_identity) != len(engine3_identity)
        or any(not item[0] for item in engine2_identity)
    ):
        send_report(
            "🎯 NEXUS FUTURES | گزارش دستی نقطه ورود ۲۰ ارز\n"
            "موتور دوم فهرست جدیدی منتشر کرده و موتور سوم هنوز ستاپ همان ۲۰ ارز را کامل به‌روزرسانی نکرده است.\n"
            "این گزارش پس از همگام‌شدن دو موتور در چرخه بعدی آماده می‌شود."
        )
        return

    market_context = status.get("market_context") or {}
    btc_daily = ((market_context.get("btc") or {}).get("daily_trend") or {})
    gate = status.get("btc_gate") or {}
    permitted_direction = gate.get("direction") if gate.get("active") else None
    if permitted_direction not in ("bullish", "bearish") or btc_daily.get("direction") != permitted_direction:
        send_report(
            "🎯 NEXUS FUTURES | گزارش دستی نقطه ورود ۲۰ ارز\n"
            "مجوز جهت روزانه BTC در snapshot موتور سوم معتبر یا هم‌جهت نیست؛ هیچ گزارش جهت‌داری صادر نشد."
        )
        return
    if any(plan.get("direction") != permitted_direction for plan in plans):
        send_report(
            "🎯 NEXUS FUTURES | گزارش دستی نقطه ورود ۲۰ ارز\n"
            "در snapshot موتور سوم ارز با جهت مخالف مجوز روزانه BTC وجود دارد؛ گزارش برای جلوگیری از خروجی متناقض متوقف شد."
        )
        return

    from main import build_entry_report
    result = {
        "candidate_count": expected_count,
        "setup_ready_count": status.get("setup_ready_count", sum(1 for p in plans if p.get("status") == "setup_ready")),
        "waiting_confirmation_count": status.get("waiting_confirmation_count", sum(1 for p in plans if p.get("status") == "waiting_confirmation")),
        "plans": plans,
    }
    report = build_entry_report(result, six_tf=None, market_context=market_context)
    report = (
        f"آخرین چرخه موتور سوم: {checked_at}\n"
        f"منبع نامزدها: همان خروجی ۲۰تایی موتور دوم | زمان انتخاب: {status.get('source_engine2_generated_at', 'نامشخص')}\n"
        f"تعداد ستاپ‌های ذخیره‌شده: {len(plans)} از {expected_count}\n\n"
        + report
    )
    send_report(report)

def send_signal_archive_report() -> None:
    try:
        payload = github_get(f"/repos/{REPO}/contents/data/engine3_signal_archive.json?ref=main")
        raw = base64.b64decode(payload.get("content", "")).decode("utf-8")
        archive = json.loads(raw)
    except requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code != 404:
            raise
        archive = {"events": []}
    events = sorted(archive.get("events") or [], key=lambda x: x.get("signal_at") or "")
    lines = [
        "📚 NEXUS FUTURES | آرشیو سیگنال‌های نهایی موتور سوم",
        f"تعداد سیگنال‌های ثبت‌شده: {len(events)}",
        "این آرشیو فقط سیگنال‌هایی را نشان می‌دهد که شروط ورود موتور سوم را تکمیل کرده‌اند.",
        "",
    ]
    if not events:
        lines.append("هنوز سیگنال نهایی در آرشیو ثبت نشده است.")
    from main import format_asset_summary
    for index, event in enumerate(events, 1):
        display_item = {
            "symbol": event.get("symbol"),
            "direction": event.get("direction"),
            "rank": index,
            "score": event.get("candidate_score"),
            "technical_rating": event.get("technical_rating"),
            "hourly": event.get("hourly") or {},
            "daily_return_24h_pct": event.get("daily_return_24h_pct"),
        }
        direction_circle = "🟢" if event.get("direction") == "bullish" else "🔴"
        targets = event.get("targets") or {}
        target_text = " | ".join(
            f"TP{i}: {targets[key]:.8g}"
            for i, key in enumerate(("tp1", "tp2", "tp3", "tp4"), 1)
            if isinstance(targets.get(key), (int, float))
        ) or "هدف ساختاری ثبت نشده"
        lines.extend([
            format_asset_summary(display_item),
            f"   زمان سیگنال: {event.get('signal_at', 'زمان نامشخص')} | قیمت زنده: {event.get('live_price', 'ناموجود')} | ورود: {event.get('entry_price', 'ناموجود')}",
            f"   حد ضرر: {event.get('stop_loss', 'ناموجود')} | {target_text} | وضعیت ارسال: {event.get('delivery_status', 'نامشخص')}",
        ])
    send_report("\n".join(lines))


def trigger_full_scan() -> None:
    response = requests.post(
        f"{GITHUB_API}/repos/{REPO}/actions/workflows/nexus-engine1.yml/dispatches",
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"ref": "main"},
        timeout=TIMEOUT,
    )
    if response.status_code not in (201, 204):
        raise RuntimeError(f"GitHub workflow dispatch failed: {response.status_code} {response.text[:500]}")


def _answer_callback(callback: dict[str, Any], message: str = "درخواست دریافت شد.") -> None:
    try:
        telegram("answerCallbackQuery", {
            "callback_query_id": callback["id"], "text": message[:190],
        })
    except Exception:
        # The callback token may have expired; the user-facing sendMessage below remains authoritative.
        pass


def handle_update(update: dict[str, Any]) -> bool:
    """Handle one update; acknowledge it to Telegram only after a user-visible response succeeds."""
    message_update = update.get("message") or {}
    if message_update:
        chat_id = str((message_update.get("chat") or {}).get("id", ""))
        command = (message_update.get("text") or "").strip().split(" ", 1)[0].lower()
        if chat_id == CHAT_ID and command in ("/start", "/menu"):
            telegram("sendMessage", {
                "chat_id": CHAT_ID,
                "text": "NEXUS FUTURES | کنترل اسکنر\nیکی از فرمان‌های زیر را انتخاب کنید:",
                "reply_markup": keyboard(),
            })
        return True

    callback = update.get("callback_query")
    if not callback:
        return True
    message = callback.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    if chat_id != CHAT_ID:
        _answer_callback(callback, "این دکمه برای این گفتگو مجاز نیست.")
        return True

    _answer_callback(callback, "درخواست دریافت شد؛ در حال پردازش…")
    action = callback.get("data")
    try:
        telegram("sendMessage", {"chat_id": CHAT_ID, "text": "⏳ درخواست دریافت شد؛ در حال پردازش است.", "reply_markup": keyboard()})
        if action == "show_top20":
            send_top20_candidates()
        elif action == "full_scan":
            trigger_full_scan()
            telegram("sendMessage", {
                "chat_id": CHAT_ID,
                "text": "🔄 درخواست اسکن کامل به موتور اول ارسال شد. تنها مجوز موتور دوم، روند روزانه BTC است: فقط جهت صعودی یا نزولی در ابتدای یا میانه روند اجازه انتخاب می‌دهد. روند روزانه خنثی، رنج، انتهای روند، داده قدیمی یا نامعتبر یعنی توقف کامل انتخاب ارز. در هر چرخه فقط همان یک جهت BTC انتخاب می‌شود و هر ۲۰ ارز باید هم‌جهت با آن باشند. موتور سوم نامزدها را با داده تازه 1H/5M و قیمت زنده پالایش می‌کند و فقط پس از تأیید ستاپ و ورود قیمت به محدوده معتبر، سیگنال نهایی را خودکار می‌فرستد.",
                "reply_markup": keyboard(),
            })
        elif action == "entry_points":
            send_entry_points_report()
        elif action == "signal_archive":
            send_signal_archive_report()
        else:
            telegram("sendMessage", {
                "chat_id": CHAT_ID, "text": "فرمان ناشناخته است؛ از منوی زیر استفاده کنید.",
                "reply_markup": keyboard(),
            })
        return True
    except Exception as exc:
        # Do not silently lose a click: report the actual failure and leave the update unacked if that fails.
        telegram("sendMessage", {
            "chat_id": CHAT_ID,
            "text": f"⚠️ اجرای درخواست ناموفق بود. خطا: {str(exc)[:700]}\nلطفاً دوباره دکمه را بزنید.",
            "reply_markup": keyboard(),
        })
        return True


def keyboard() -> dict[str, Any]:
    return {"inline_keyboard": [
        [{"text": "📊 لیست ۲۰ ارز", "callback_data": "show_top20"}],
        [{"text": "🎯 نقطه ورود ۲۰ ارز", "callback_data": "entry_points"}],
        [{"text": "🔄 اسکن کامل بازار", "callback_data": "full_scan"}],
        [{"text": "📚 آرشیو سیگنال‌های نهایی", "callback_data": "signal_archive"}],
    ]}


def main() -> None:
    if not BOT_TOKEN or not CHAT_ID or not GITHUB_TOKEN:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, or GITHUB_TOKEN")
    allowed_updates = ["callback_query", "message"]
    # GitHub Actions uses Telegram long polling; remove any stale webhook registration
    # without discarding pending button clicks.
    telegram("deleteWebhook", {"drop_pending_updates": False})
    offset = 0
    deadline = time.monotonic() + POLL_WINDOW_SECONDS
    print("Telegram long-poll listener started; live button validation enabled", flush=True)
    # Keep a real long-poll listener alive for most of the five-minute schedule interval.
    # A zero-timeout one-shot poll exits before most users can click the Telegram menu.
    consecutive_errors = 0
    while time.monotonic() < deadline:
        try:
            pending = telegram("getUpdates", {
                "offset": offset, "timeout": LONG_POLL_SECONDS,
                "allowed_updates": allowed_updates,
            })
            consecutive_errors = 0
        except requests.RequestException as exc:
            consecutive_errors += 1
            delay = min(10, 2 ** min(consecutive_errors, 3))
            print(
                f"Telegram getUpdates network error ({consecutive_errors}); "
                f"retrying in {delay}s: {type(exc).__name__}: {exc}",
                flush=True,
            )
            time.sleep(delay)
            continue
        for item in sorted(pending, key=lambda value: value["update_id"]):
            try:
                handled = handle_update(item)
            except Exception as exc:
                # Keep this update pending; the next scheduled listener can retry it.
                print(
                    f"Telegram update {item.get('update_id')} failed and remains pending: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
                break
            if not handled:
                break
            offset = item["update_id"] + 1

    # Confirm the last successfully handled update before this short-lived Actions
    # listener exits. Any newer update remains pending for the next five-minute run.
    try:
        telegram("getUpdates", {
            "offset": offset, "timeout": 0, "allowed_updates": allowed_updates,
        })
    except requests.RequestException as exc:
        print(f"Telegram final offset confirmation failed: {exc}", flush=True)


if __name__ == "__main__":
    main()
