from __future__ import annotations

import base64
import gzip
import json
from io import BytesIO
import os
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any

import requests

from nexus.telegram_archive import archive_telegram_delivery

API = "https://api.telegram.org"
GITHUB_API = "https://api.github.com"
REPO = os.environ.get("GITHUB_REPOSITORY", "javidiiran/nexus-futures")
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
TIMEOUT = 35
# GitHub-hosted runners are finite. The listener runs for 5h40m, chains a new
# workflow_dispatch before exit, and is independently recovered by the guardian.
POLL_WINDOW_SECONDS = 5 * 60 * 60 + 40 * 60
LONG_POLL_SECONDS = 15
LISTENER_WORKFLOW = "nexus-futures.yml"


class TelegramAPIError(RuntimeError):
    def __init__(self, method: str, error_code: int, description: str):
        self.method = method
        self.error_code = error_code
        self.description = description
        super().__init__(f"Telegram {method} failed ({error_code}): {description}")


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
                raise TelegramAPIError(
                    method, int(data.get("error_code") or response.status_code or 0),
                    str(data.get("description") or data),
                )
            result = data["result"]
            if method == "sendMessage":
                archive_telegram_delivery(
                    kind="text", text=str(payload.get("text") or ""),
                    telegram_result=result, source="telegram_controller",
                )
            return result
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

def github_read_json(path: str) -> Any:
    """Read a repository JSON file, falling back to its Git blob above the 1 MB Contents API limit."""
    payload = github_get(f"/repos/{REPO}/contents/{path}?ref=main")
    encoded = "".join(str(payload.get("content") or "").split())
    if not encoded:
        blob_sha = payload.get("sha")
        if not blob_sha:
            raise RuntimeError(f"GitHub returned no inline content or blob SHA for {path}.")
        blob = github_get(f"/repos/{REPO}/git/blobs/{blob_sha}")
        encoded = "".join(str(blob.get("content") or "").split())
    if not encoded:
        raise RuntimeError(f"GitHub returned no content for {path}.")
    stored = json.loads(base64.b64decode(encoded).decode("utf-8"))
    if isinstance(stored, dict) and stored.get("_nexus_storage_encoding") == "gzip+base64":
        return json.loads(gzip.decompress(
            base64.b64decode(stored.get("data") or "", validate=True)
        ).decode("utf-8"))
    return stored


def send_asset_chart_photos(
    symbols: list[str], title: str = "گزارش نموداری", include_menu: bool = True
) -> None:
    """Send chart images and keep the menu on the final report part, including failures."""
    if not BOT_TOKEN or not CHAT_ID:
        return
    from nexus.telegram_charts import fetch_asset_charts
    unique = list(dict.fromkeys(str(symbol).upper() for symbol in symbols if symbol))
    images, failures = fetch_asset_charts(unique)
    available = [symbol for symbol in unique if images.get(symbol)]
    upload_failures: dict[str, str] = {}
    for index, symbol in enumerate(available):
        payload = images[symbol]
        data = {"chat_id": CHAT_ID, "caption": f"{title} | {symbol}"}
        if include_menu and not failures and not upload_failures and index == len(available) - 1:
            data["reply_markup"] = json.dumps(keyboard(), ensure_ascii=False)
        try:
            response = requests.post(
                f"{API}/bot{BOT_TOKEN}/sendPhoto",
                data=data,
                files={"photo": (f"{symbol}.png", BytesIO(payload), "image/png")},
                timeout=90,
            )
            response.raise_for_status()
            result = response.json()
            if not result.get("ok"):
                raise RuntimeError(f"Telegram sendPhoto failed: {result}")
            archive_telegram_delivery(
                kind="photo", caption=str(data.get("caption") or ""),
                telegram_result=result.get("result") or {},
                image_bytes=payload, image_name=f"{symbol}.png",
                source="telegram_controller",
            )
        except Exception as exc:
            upload_failures[symbol] = f"{type(exc).__name__}: {exc}"
    all_failures = {**failures, **upload_failures}
    if all_failures:
        failed_text = " | ".join(f"{symbol}: {reason}" for symbol, reason in all_failures.items())
        send_report("⚠️ برای بعضی ارزها تصویر ارسال نشد؛ گزارش در چرخه بعدی قابل بررسی است:\n" + failed_text)
    elif not available and unique:
        send_report("⚠️ برای ارزهای گزارش تصویری قابل ارسال ساخته نشد.")

def send_report(text: str, include_menu: bool = True) -> None:
    """Send a complete report in Telegram-safe chunks, keeping the menu on its final part."""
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
        if include_menu and index == len(chunks) - 1:
            payload["reply_markup"] = keyboard()
        telegram("sendMessage", payload)


def _timestamp_age_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        return None


def _tehran_signal_time_and_age(value: str | None) -> tuple[str, str]:
    age = _timestamp_age_seconds(value)
    if age is None:
        return "نامشخص", "سن نامشخص"
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    local = stamp.astimezone(ZoneInfo("Asia/Tehran")).strftime("%Y-%m-%d %H:%M:%S")
    seconds = max(0, int(age))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    age_text = (f"{hours} ساعت و {minutes} دقیقه و {seconds} ثانیه" if hours
                else f"{minutes} دقیقه و {seconds} ثانیه" if minutes
                else f"{seconds} ثانیه")
    if age > 30 * 60:
        age_text += " | ⚠️ قدیمی؛ بیش از ۳۰ دقیقه"
    else:
        age_text += " | تازه"
    return local, age_text


def _fresh_engine2_handoff(document: dict[str, Any]) -> bool:
    if document.get("source_engine1_fresh") is not True:
        return False
    for key in ("generated_at", "source_engine1_generated_at"):
        value = document.get(key)
        if not value:
            return False
        try:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - stamp).total_seconds()
        except (TypeError, ValueError):
            return False
        if not -5 * 60 <= age <= 15 * 60:
            return False
    return True


def _load_engine1_snapshot() -> dict[str, Any]:
    return github_read_json("data/engine1_latest.json")


def _load_matching_engine1_context(document: dict[str, Any]) -> dict[str, Any] | None:
    embedded = document.get("market_context")
    if isinstance(embedded, dict) and isinstance(embedded.get("btc"), dict):
        return embedded
    return _load_engine1_snapshot()


def send_market_report() -> None:
    """Show the latest Engine 1 market/BTC snapshot without triggering a new scan."""
    try:
        context = _load_engine1_snapshot()
        stamp = datetime.fromisoformat(str(context.get("generated_at") or "").replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - stamp).total_seconds()
        from main import build_engine1_report
        report = build_engine1_report(context)
        if age_seconds < -5 * 60 or age_seconds > 15 * 60:
            report = (
                "⚠️ snapshot موتور اول تازه نیست؛ گزارش زیر فقط آخرین داده ذخیره‌شده را نشان می‌دهد و برای تصمیم ورود لحظه‌ای معتبر نیست.\n\n"
                + report
            )
        send_report(report)
    except Exception as exc:
        send_report(
            "🌐 NEXUS FUTURES | گزارش وضعیت بازار\n"
            f"دریافت گزارش موتور اول ناموفق بود: {type(exc).__name__}: {str(exc)[:300]}"
        )


def send_top20_candidates() -> None:
    """Render the single twenty-candidate Engine 2 ranking."""
    report_size = "۲۰"
    document = github_read_json("data/engine2_candidates.json")
    gate = document.get("btc_gate") or {}
    engine1_context = _load_matching_engine1_context(document)
    context_available = engine1_context is not None
    latest_engine1_at = None
    try:
        latest_engine1_at = _load_engine1_snapshot().get("generated_at")
    except Exception:
        pass
    consumed_engine1_at = document.get("source_engine1_generated_at")
    engine1_handoff_matches = bool(latest_engine1_at and consumed_engine1_at == latest_engine1_at)
    list_age_seconds = _timestamp_age_seconds(document.get("generated_at"))
    list_age_text = (
        f"{max(0, int(list_age_seconds))} ثانیه"
        if list_age_seconds is not None else "نامشخص"
    )
    if list_age_seconds is None or list_age_seconds > 30 * 60 or list_age_seconds < -5 * 60:
        send_report(
            "📊 NEXUS FUTURES | لیست ۲۰ ارز\n"
            f"آخرین فهرست معتبر نیست؛ سن آن {list_age_text} است و سقف مجاز ۳۰ دقیقه است. "
            "فهرست قدیمی به‌عنوان فهرست جاری نمایش داده نشد؛ پس از چرخه تازه موتور اول و دوم دوباره درخواست کنید."
        )
        return
    if engine1_context is None:
        # Keep the read-only list button responsive even if the matching Engine 1
        # context is temporarily unavailable; the warning below blocks actionability.
        engine1_context = {"btc": {}, "assets": {}}
    permitted_direction = gate.get("direction") if gate.get("direction") in ("bullish", "bearish") else None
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
    ):
        send_report("📊 NEXUS FUTURES | لیست ۲۰ ارز\nخروجی موتور دوم با قرارداد فهرست یگانهٔ ۲۰تایی یا مجوز جهت روزانه سازگار نیست؛ فهرست ناقص/بازسازی‌شده نمایش داده نشد.")
        return
    direction_fa = {"bullish": "صعودی", "bearish": "نزولی"}.get(permitted_direction, "نامشخص")
    try:
        selected_at = datetime.fromisoformat(str(document.get("generated_at") or "").replace("Z", "+00:00"))
        if selected_at.tzinfo is None:
            selected_at = selected_at.replace(tzinfo=timezone.utc)
        selected_at_tehran = selected_at.astimezone(ZoneInfo("Asia/Tehran")).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        selected_at_tehran = "نامشخص"
    from main import format_market_asset_summary
    btc_context = engine1_context.get("btc") or {}
    xaut_context = (engine1_context.get("assets") or {}).get("PF_XAUTUSD") or {}
    from main import format_btc_regime_report_lines
    lines = [
        "📊 NEXUS FUTURES | لیست ۲۰ ارز | آخرین انتخاب موتور دوم",
        f"زمان تشکیل فهرست و آماده‌سازی ستاپ‌ها: {selected_at_tehran} (وقت تهران)",
        *format_btc_regime_report_lines(btc_context, include_smc=False),
        "وضعیت بیت‌کوین:",
        format_market_asset_summary("PF_XBTUSD", btc_context),
        "روند طلا / XAUT:",
        format_market_asset_summary("PF_XAUTUSD", xaut_context),
        f"جهت مجاز نهایی BTC: {direction_fa} | مرحله: {gate.get('stage_fa', gate.get('stage', 'نامشخص'))}",
        f"زمان ثبت UTC انتخاب: {document.get('generated_at', 'نامشخص')}",
        f"سن فهرست: {list_age_text} | سقف اعتبار درخواستی: ۳۰ دقیقه",
        f"تعداد نامزدهای نمایش‌داده‌شده: {len(candidates)} از حداکثر ۲۰",
        "چکر تازگی: " + (
            "تازه ✓" if (_fresh_engine2_handoff(document) and engine1_handoff_matches)
            else "قدیمی ✗؛ موتور دوم هنوز آخرین snapshot موتور اول را مصرف نکرده است یا داده منقضی است"
        ),
        "ترتیب ثابت ردیف ارزها: دایره جهت، نام ارز، امتیاز، رشد روزانه، رشد ساعتی، سپس فقط شش دایره جهت‌دار Technical Rating ALL.",
        "فهرست دقیقاً مطابق انتخاب ذخیره‌شده موتور دوم است؛ در صورت مغایرت مجوز BTC، هشدار عدم اعتبار جهت‌دار درج می‌شود.",
        "",
    ]
    if not context_available:
        lines.append("⚠️ snapshot منطبق موتور اول در دسترس نیست؛ فهرست زیر فقط آخرین انتخاب ذخیره‌شده است و هیچ مجوز سیگنال از آن استنباط نمی‌شود.")
    if not _fresh_engine2_handoff(document):
        lines.append("⚠️ snapshot موتور دوم/منبع موتور اول تازه نیست؛ فهرست زیر آخرین انتخاب ذخیره‌شده است و سیگنال قابل اقدام محسوب نمی‌شود.")
    if not engine1_handoff_matches:
        lines.append(
            "⚠️ موتور دوم هنوز آخرین snapshot موتور اول را مصرف نکرده است؛ "
            f"منبع انتخاب: {consumed_engine1_at or 'نامشخص'} | "
            f"آخرین snapshot موتور اول: {latest_engine1_at or 'نامشخص'}."
        )
    if (permitted_direction not in ("bullish", "bearish")
            or btc_daily_direction != permitted_direction
            or any(item.get("direction") != permitted_direction for item in candidates)):
        lines.append("⚠️ جهت روزانه BTC با جهت فهرست منطبق نیست؛ این فهرست فقط برای مشاهده است و نباید سیگنال جهت‌دار صادر کند.")
    elif not gate_open:
        lines.append("ℹ️ پذیرش نامزد جدید به‌علت مرحله روند روزانه متوقف است؛ نامزدهای باقی‌مانده تا زمانی که جهت روزانه BTC تغییر نکرده و قیمت در باکس سویینگ باشد حفظ می‌شوند.")
    if not candidates:
        lines.append("در آخرین بسته موتور دوم نامزد هم‌جهتی وجود ندارد یا مجوز روزانهٔ BTC بسته است.")
    from main import format_asset_summary
    for item in candidates:
        lines.append(format_asset_summary(item))
    lines.extend(["", f"جهت مجاز نهایی برای کل فهرست: {direction_fa} | مجوز روزانه BTC: {'فعال' if gate.get('active') else 'بسته'}"])
    send_report("\n".join(lines), include_menu=False)
    # The report remains a read-only snapshot; charts are fetched separately from Kraken.
    send_asset_chart_photos(["PF_XBTUSD", "PF_XAUTUSD"] + [item.get("symbol") for item in candidates],
                            "لیست ۲۰ ارز | ۵۰ کندل ۱ساعته و اندیکاتورها")


def _tehran_report_time(value: Any) -> str:
    try:
        stamp = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(ZoneInfo("Asia/Tehran")).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return "نامشخص"


def send_entry_points_report() -> None:
    """Render the latest complete Engine 3 plan snapshot; never start a scan from a report button."""
    try:
        status = github_read_json("data/engine3_status.json")
    except Exception as exc:
        send_report(
            "🎯 NEXUS FUTURES | گزارش دستی نقطه ورود ۲۰ ارز\n"
            f"دریافت snapshot موتور سوم ناموفق بود: {type(exc).__name__}: {str(exc)[:300]}"
        )
        return

    checked_at = status.get("checked_at")
    age_seconds = float("inf")
    try:
        stamp = datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - stamp).total_seconds()
    except (TypeError, ValueError):
        pass

    if status.get("reason") == "engine2_handoff_stale":
        gate = status.get("btc_gate") or {}
        direction = {"bullish": "صعودی", "bearish": "نزولی"}.get(gate.get("direction"), "نامشخص")
        stage = gate.get("stage_fa", gate.get("stage", "نامشخص"))
        reason = ("خروجی موتور دوم قدیمی است" if status.get("reason") == "engine2_handoff_stale"
                  else "مجوز جهت روزانه BTC بسته است")
        send_report(
            "🎯 NEXUS FUTURES | وضعیت موتور سوم\n"
            f"{reason} | جهت BTC: {direction} | مرحله: {stage}\n"
            f"آخرین بررسی: {checked_at or 'نامشخص'}\n"
            "چکر تازگی منبع: قدیمی ✗ | گزارش ورود تا دریافت handoff تازه قابل اقدام نیست.\n"
            "هیچ سیگنال جدیدی صادر نمی‌شود؛ پس از دریافت داده تازه، برنامه‌ها دوباره محاسبه می‌شوند."
        )
        return

    plans = list(status.get("plans") or [])
    expected_count = status.get("candidate_count")
    planned_level_count = status.get(
        "planned_level_count",
        sum(1 for plan in plans
            if isinstance(plan.get("entry"), (int, float))
            and isinstance(plan.get("stop_loss"), (int, float))),
    )
    structural_target_count = status.get(
        "structural_target_count",
        sum(1 for plan in plans if bool(plan.get("targets"))),
    )
    fully_planned_count = status.get(
        "fully_planned_count",
        sum(1 for plan in plans
            if isinstance(plan.get("entry"), (int, float))
            and isinstance(plan.get("stop_loss"), (int, float))
            and bool(plan.get("targets"))),
    )
    if not plans:
        send_report(
            "🎯 NEXUS FUTURES | گزارش نقطه ورود ۲۰ ارز\n"
            f"در آخرین snapshot موتور سوم برنامه‌ای ذخیره نشده است. تعداد اعلام‌شده: {expected_count or 0} | زمان بررسی: {checked_at or 'نامشخص'}\n"
            + ("چکر تازگی: تازه ✓" if age_seconds <= 300 and age_seconds >= -60 else "چکر تازگی: قدیمی ✗")
        )
        return

    warnings = []
    freshness = status.get("report_freshness") or {}
    freshness_limit = int(freshness.get("max_age_seconds") or 300)
    if age_seconds > freshness_limit or age_seconds < -60:
        warnings.append(
            f"⚠️ چکر تازگی: گزارش موتور سوم قدیمی است (سن {int(age_seconds)} ثانیه؛ حد مجاز {freshness_limit} ثانیه). "
            "اطلاعات فقط برای مشاهده است و مبنای ورود لحظه‌ای نیست."
        )
    else:
        warnings.append(f"چکر تازگی گزارش نقطه ورود: تازه ✓ | سن گزارش {max(0, int(age_seconds))} ثانیه")
    if freshness and freshness.get("complete") is False:
        warnings.append(
            f"⚠️ چکر تکمیل ردیف‌ها: فقط {freshness.get('published_plan_count', len(plans))} برنامه از "
            f"{freshness.get('expected_candidate_count', expected_count)} نامزد در snapshot ذخیره شده است."
        )
    levels_complete = freshness.get("levels_complete", fully_planned_count == len(plans))
    if not levels_complete:
        warnings.append(
            f"⚠️ پوشش سطوح هنوز کامل نیست: ورود+حدضرر {planned_level_count} از {len(plans)}، "
            f"هدف ساختاری {structural_target_count} از {len(plans)}، "
            f"برنامه کامل {fully_planned_count} از {len(plans)}. "
            "ردیف فاقد سطح با علت انتظار نمایش داده می‌شود و سیگنال برای آن صادر نمی‌شود."
        )
    if not isinstance(expected_count, int) or expected_count != len(plans):
        warnings.append(
            f"⚠️ snapshot ناقص است: {len(plans)} برنامه ذخیره شده از {expected_count if expected_count is not None else 'تعداد نامشخص'} نامزد."
        )

    engine2_document = None
    latest_engine1_at = None
    try:
        engine2_document = github_read_json("data/engine2_candidates.json")
    except Exception as exc:
        warnings.append(f"⚠️ دریافت فهرست جاری موتور دوم ممکن نشد ({type(exc).__name__})؛ ترتیب زیر مربوط به آخرین snapshot کامل موتور سوم است.")
    try:
        latest_engine1_at = _load_engine1_snapshot().get("generated_at")
    except Exception as exc:
        warnings.append(f"⚠️ زمان آخرین snapshot موتور اول قابل بررسی نیست ({type(exc).__name__}).")

    if engine2_document:
        source_engine1_at = engine2_document.get("source_engine1_generated_at")
        if not latest_engine1_at or source_engine1_at != latest_engine1_at:
            warnings.append(
                "⚠️ موتور دوم هنوز آخرین snapshot موتور اول را مصرف نکرده است؛ "
                f"منبع انتخاب: {source_engine1_at or 'نامشخص'} | "
                f"آخرین snapshot موتور اول: {latest_engine1_at or 'نامشخص'}."
            )
        if not _fresh_engine2_handoff(engine2_document):
            warnings.append("⚠️ منبع موتور اول/دوم قدیمی است؛ برنامه‌ها برای مشاهده نمایش داده می‌شوند و تا دریافت داده تازه نباید مبنای ورود باشند.")
        engine2_candidates = engine2_document.get("selected_top_20") or []
        identity = lambda items: [
            (str(item.get("candidate_id") or ""), str(item.get("symbol") or "").upper(),
             str(item.get("direction") or "")) for item in items
        ]
        latest_engine2_at = engine2_document.get("generated_at")
        consumed_engine2_at = status.get("source_engine2_generated_at")
        if not latest_engine2_at or consumed_engine2_at != latest_engine2_at:
            warnings.append(
                "⚠️ موتور سوم هنوز آخرین handoff موتور دوم را پردازش نکرده است؛ "
                f"منبع برنامه‌ها: {consumed_engine2_at or 'نامشخص'} | "
                f"آخرین انتخاب موتور دوم: {latest_engine2_at or 'نامشخص'}. "
                "برنامه‌های فعلی تا چرخه بعدی موتور سوم صرفاً snapshot قبلی هستند."
            )
        if (identity(engine2_candidates) != identity(plans)
                or engine2_document.get("selected_count") != len(engine2_candidates)
                or identity(engine2_candidates) != identity(engine2_document.get("active_candidates") or [])):
            warnings.append("⚠️ فهرست موتور دوم پس از snapshot موتور سوم تغییر کرده است؛ این گزارش آخرین برنامه‌های محاسبه‌شدهٔ موتور سوم را نشان می‌دهد، نه نامزدهای هنوز پردازش‌نشدهٔ چرخه جدید.")

    market_context = status.get("market_context") or {}
    btc_daily = ((market_context.get("btc") or {}).get("daily_trend") or {})
    gate = status.get("btc_gate") or {}
    permitted_direction = gate.get("direction") if gate.get("direction") in ("bullish", "bearish") else None
    if permitted_direction not in ("bullish", "bearish") or btc_daily.get("direction") != permitted_direction:
        warnings.append("⚠️ جهت روزانه BTC در snapshot با جهت نامزدها منطبق نیست؛ هیچ‌یک از برنامه‌ها به‌معنای مجوز سیگنال نیست.")
    elif any(plan.get("direction") != permitted_direction for plan in plans):
        warnings.append("⚠️ دست‌کم یک نامزد با جهت مجاز BTC هم‌جهت نیست؛ گزارش برای مشاهده حفظ شده ولی سیگنال صادر نمی‌شود.")

    from main import build_entry_report
    result = {
        "candidate_count": expected_count if isinstance(expected_count, int) else len(plans),
        "setup_ready_count": status.get("setup_ready_count", sum(1 for p in plans if p.get("status") == "setup_ready")),
        "waiting_confirmation_count": status.get("waiting_confirmation_count", sum(1 for p in plans if p.get("status") == "waiting_confirmation")),
        "planned_level_count": planned_level_count,
        "structural_target_count": structural_target_count,
        "fully_planned_count": fully_planned_count,
        "plans": plans,
    }
    report = build_entry_report(result, six_tf=None, market_context=market_context)
    prefix = (
        "این برنامه‌ها بر پایه همان خروجی ۲۰تایی موتور دوم در snapshot موتور سوم محاسبه شده‌اند؛ هشدارهای همگام‌سازی نسخه در ادامه آمده‌اند.\n"
        f"زمان تهیه اطلاعات ستاپ و آخرین محاسبه موتور سوم: {_tehran_report_time(checked_at)} (وقت تهران)\n"
        f"زمان انتخاب فهرست موتور دوم: {_tehran_report_time(status.get('source_engine2_generated_at'))} (وقت تهران)\n"
        f"آخرین snapshot موتور اول: {_tehran_report_time(latest_engine1_at)} (وقت تهران)\n"
        f"تعداد ردیف‌های ذخیره‌شده: {len(plans)} از {expected_count if expected_count is not None else 'نامشخص'}\n"
        f"ورود+حدضرر: {planned_level_count} از {len(plans)} | هدف ساختاری: {structural_target_count} از {len(plans)} | برنامه کامل: {fully_planned_count} از {len(plans)}\n"
        f"چکر تازگی: {'تازه ✓' if age_seconds <= freshness_limit and age_seconds >= -60 else 'قدیمی ✗'} | "
        f"وضعیت تکمیل: {'کامل ✓' if len(plans) == expected_count else 'ناقص ✗'}\n"
    )
    if warnings:
        prefix += "\n".join(warnings) + "\n"
    send_report(prefix + "\n" + report)

def send_signal_archive_report() -> None:
    try:
        archive = github_read_json("data/engine3_signal_archive.json")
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
            "technical_rating": event.get("technical_rating"),
            "daily_mover_top10_aligned": event.get("daily_mover_top10_aligned", False),
            "daily_adx_er_top10": event.get("daily_adx_er_top10", False),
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
        zone = event.get("planned_entry_zone") or event.get("entry_zone") or {}
        zone_text = (
            f"{zone['low']:.8g} تا {zone['high']:.8g}"
            if isinstance(zone.get("low"), (int, float)) and isinstance(zone.get("high"), (int, float))
            else "ناموجود"
        )
        volume_ratio_5m = event.get("volume_ratio_5m")
        volume_ratio_15m = event.get("volume_ratio_15m")
        volume_5m_text = (
            f"{volume_ratio_5m:.2f}x میانگین (اطلاعاتی؛ شرط مستقل سیگنال نیست)"
            if isinstance(volume_ratio_5m, (int, float)) else "ناموجود"
        )
        volume_15m_confirmed = event.get("volume_participation_15m_confirmed")
        if volume_15m_confirmed is None:
            volume_15m_confirmed = (
                ((event.get("15m_trigger") or {}).get("checks") or {}).get("volume_participation")
            )
        volume_15m_status = (
            "بله" if volume_15m_confirmed is True
            else "خیر" if volume_15m_confirmed is False
            else "نامشخص"
        )
        volume_15m_text = (
            f"{volume_ratio_15m:.2f}x میانگین | مشارکت در امتیاز تریگر: {volume_15m_status}"
            if isinstance(volume_ratio_15m, (int, float)) else "ناموجود"
        )
        rr = event.get("risk_reward") or {}
        if not rr:
            entry_price = event.get("entry_price")
            stop_price = event.get("stop_loss")
            risk_distance = (
                abs(float(entry_price) - float(stop_price))
                if isinstance(entry_price, (int, float)) and isinstance(stop_price, (int, float))
                else 0.0
            )
            if risk_distance > 0:
                rr = {
                    key: abs(float(target) - float(entry_price)) / risk_distance
                    for key, target in (event.get("targets") or {}).items()
                    if isinstance(target, (int, float))
                }
        rr_text = " | ".join(
            f"{key.upper()} {float(value):.2f}R"
            for key, value in rr.items() if isinstance(value, (int, float))
        ) or "ناموجود"
        lines.extend([
            format_asset_summary(display_item),
            f"   زمان سیگنال (تهران): {_tehran_signal_time_and_age(event.get('signal_at'))[0]} | مدت از تأیید نهایی: {_tehran_signal_time_and_age(event.get('signal_at'))[1]}",
            f"   قیمت زنده: {event.get('live_price', 'ناموجود')} | ورود بازار: {event.get('entry_price', 'ناموجود')}",
            f"   ورود برنامه‌ریزی اولیه: {event.get('planned_entry', 'ناموجود')} | محدوده مرجع اولیه: {zone_text}",
            f"   حد ضرر: {event.get('stop_loss', 'ناموجود')} | {target_text} | RR: {rr_text}",
            f"   حجم تریگر 15M: {volume_15m_text} | حجم 5M: {volume_5m_text}",
            f"   وضعیت ارسال: {event.get('delivery_status', 'نامشخص')} | وضعیت ستاپ: {'تکمیل شده' if event.get('entry_setup_confirmed', True) else 'در انتظار تکمیل'}",
        ])
    send_report("\n".join(lines))


def clear_final_signal_archive() -> int:
    """Atomically replace the final-signal archive with an empty, timestamped archive."""
    path = "data/engine3_signal_archive.json"
    url = f"{GITHUB_API}/repos/{REPO}/contents/{path}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    for attempt in range(6):
        current = requests.get(url, headers=headers, params={"ref": "main"}, timeout=TIMEOUT)
        if current.status_code == 404:
            previous_events = []
            sha = None
        else:
            current.raise_for_status()
            payload = current.json()
            sha = payload.get("sha")
            encoded = "".join(str(payload.get("content") or "").split())
            if not encoded and sha:
                blob = github_get(f"/repos/{REPO}/git/blobs/{sha}")
                encoded = "".join(str(blob.get("content") or "").split())
            previous = json.loads(base64.b64decode(encoded).decode("utf-8")) if encoded else {}
            previous_events = list(previous.get("events") or []) if isinstance(previous, dict) else []
        cleared_at = datetime.now(timezone.utc).isoformat()
        empty_archive = {
            "schema_version": "nexus.engine3.signals.v1",
            "events": [],
            "cleared_at": cleared_at,
        }
        body = {
            "message": "Clear all saved NEXUS Engine 3 final signals",
            "content": base64.b64encode(
                json.dumps(empty_archive, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ).decode("ascii"),
            "branch": "main",
        }
        if sha:
            body["sha"] = sha
        saved = requests.put(url, headers=headers, json=body, timeout=TIMEOUT)
        if saved.status_code in (409, 422) and attempt < 5:
            time.sleep(0.5 * (attempt + 1))
            continue
        saved.raise_for_status()
        if not (saved.json().get("content") or {}).get("sha"):
            raise RuntimeError("GitHub پاک‌سازی آرشیو را تأیید نکرد.")
        return len(previous_events)
    raise RuntimeError("پاک‌سازی آرشیو به‌دلیل تغییر هم‌زمان فایل انجام نشد؛ دوباره تلاش کنید.")


def trigger_full_scan() -> None:
    # Engine 1 is a long-lived 10-minute publisher. Dispatching another Engine 1
    # run queues behind that session, so the existing Market Scan button must
    # request Engine 2's immediate full reselection from the latest fresh snapshot.
    engine1 = github_read_json("data/engine1_latest.json")
    generated_at = engine1.get("generated_at") if isinstance(engine1, dict) else None
    try:
        snapshot_time = datetime.fromisoformat(str(generated_at).replace("Z", "+00:00"))
        if snapshot_time.tzinfo is None:
            snapshot_time = snapshot_time.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - snapshot_time.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        raise RuntimeError("بازانتخاب انجام نشد: زمان snapshot موتور اول معتبر نیست.")
    if age_seconds < -300 or age_seconds > 15 * 60:
        raise RuntimeError(
            f"بازانتخاب انجام نشد: snapshot موتور اول تازه نیست ({int(age_seconds)} ثانیه). "
            "فهرست قبلی پاک نشد؛ پس از انتشار داده تازه دوباره اسکن بازار را بزنید."
        )
    response = requests.post(
        f"{GITHUB_API}/repos/{REPO}/actions/workflows/nexus-engine2.yml/dispatches",
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"ref": "main", "inputs": {"force_reselect": "true"}},
        timeout=TIMEOUT,
    )
    if response.status_code not in (201, 204):
        raise RuntimeError(f"GitHub workflow dispatch failed: {response.status_code} {response.text[:500]}")
    # Engine 2 checks Engine 1 snapshot freshness before clearing/rebuilding the list.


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

    action = callback.get("data")
    # Report buttons only read the latest persisted engine snapshots. They never
    # start a scan or emit a misleading "processing" chat message.
    report_actions = {"show_top20", "entry_points", "signal_archive", "market_report"}
    _answer_callback(
        callback,
        "گزارش ذخیره‌شده در حال ارسال است." if action in report_actions
        else "درخواست بازانتخاب کامل به موتور دوم ارسال می‌شود." if action == "full_scan"
        else "درخواست دریافت شد.",
    )
    try:
        if action == "show_top20":
            send_top20_candidates()
        elif action == "market_report":
            send_market_report()
        elif action == "full_scan":
            telegram("sendMessage", {"chat_id": CHAT_ID, "text": "⏳ بازانتخاب کامل فهرست ۲۰ ارز به موتور دوم سپرده شد."})
            trigger_full_scan()
            telegram("sendMessage", {
                "chat_id": CHAT_ID,
                "text": "🔄 درخواست بازانتخاب کامل فهرست ۲۰ ارز به موتور دوم ارسال شد. موتور دوم از آخرین snapshot موتور اول استفاده می‌کند و فقط اگر داده‌ها تازه باشند، فهرست را از ابتدا امتیازدهی و بازسازی می‌کند؛ در صورت قدیمی یا نامعتبر بودن snapshot، انتخاب متوقف می‌شود. تنها مجوز انتخاب جدید، روند روزانه BTC در جهت صعودی یا نزولی و مرحله ابتدای یا میانه روند است. روند خنثی، رنج یا انتهای روند، پذیرش نامزد جدید را متوقف می‌کند. نامزدهای قبلی فقط تا زمان تغییر جهت روزانه BTC، تغییر جهت ۱H/۴H خود ارز یا خروج قیمت از باکس ثابت سویینگ ۱H حفظ می‌شوند. موتور سوم برای همه نامزدهای باقی‌مانده برنامه اولیه ورود/حدضرر/اهداف را محاسبه می‌کند؛ سپس با تریگر بسته‌شده ۱۵ دقیقه، تأیید ۵ دقیقه، هم‌جهتی MACD یک‌دقیقه و تأیید نهایی جهت روزانه BTC، سیگنال را با قیمت لحظه‌ای بازار همان زمان صادر می‌کند و منتظر لمس محدوده Limit نمی‌ماند.",
                "reply_markup": keyboard(),
            })
        elif action == "entry_points":
            send_entry_points_report()
        elif action == "signal_archive":
            send_signal_archive_report()
        elif action == "clear_signal_archive":
            telegram("sendMessage", {
                "chat_id": CHAT_ID,
                "text": "⚠️ تأیید پاک‌سازی آرشیو سیگنال‌های نهایی\nبا تأیید، تمام سیگنال‌های ذخیره‌شده در آرشیو حذف می‌شوند. این کار قابل بازگشت نیست و روی منطق اسکن، فهرست ارزها یا وضعیت موتورها اثری ندارد.",
                "reply_markup": {"inline_keyboard": [
                    [{"text": "بله، همه سیگنال‌ها پاک شوند", "callback_data": "confirm_clear_signal_archive"}],
                    [{"text": "انصراف", "callback_data": "cancel_clear_signal_archive"}],
                ]},
            })
        elif action == "confirm_clear_signal_archive":
            removed = clear_final_signal_archive()
            telegram("sendMessage", {
                "chat_id": CHAT_ID,
                "text": f"🗑 آرشیو سیگنال‌های نهایی پاک شد. تعداد سیگنال‌های حذف‌شده: {removed}",
                "reply_markup": keyboard(),
            })
        elif action == "cancel_clear_signal_archive":
            telegram("sendMessage", {
                "chat_id": CHAT_ID, "text": "پاک‌سازی لغو شد؛ هیچ سیگنالی حذف نشد.",
                "reply_markup": keyboard(),
            })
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
        [{"text": "🌐 گزارش وضعیت بازار", "callback_data": "market_report"}],
        [{"text": "📊 لیست ۲۰ ارز", "callback_data": "show_top20"}],
        [{"text": "🎯 نقطه ورود ۲۰ ارز", "callback_data": "entry_points"}],
        [{"text": "🔄 اسکن بازار / انتخاب مجدد ۲۰ ارز", "callback_data": "full_scan"}],
        [{"text": "📚 آرشیو سیگنال‌های نهایی", "callback_data": "signal_archive"}],
        [{"text": "🗑 پاک کردن سیگنال‌های نهایی", "callback_data": "clear_signal_archive"}],
    ]}



def dispatch_listener_restart() -> None:
    """Chain the next bounded GitHub Actions listener before this runner exits."""
    url = f"{GITHUB_API}/repos/{REPO}/actions/workflows/{LISTENER_WORKFLOW}/dispatches"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    last_error: Exception | None = None
    for attempt in range(5):
        try:
            response = requests.post(
                url, headers=headers, json={"ref": "main"}, timeout=TIMEOUT,
            )
            if response.status_code in (201, 204):
                print("Telegram listener: next runner dispatched successfully.", flush=True)
                return
            if response.status_code >= 500 or response.status_code == 429:
                last_error = RuntimeError(
                    f"GitHub workflow dispatch returned HTTP {response.status_code}: {response.text[:300]}"
                )
            else:
                response.raise_for_status()
                raise RuntimeError(
                    f"GitHub workflow dispatch returned unexpected HTTP {response.status_code}: {response.text[:300]}"
                )
        except requests.RequestException as exc:
            last_error = exc
        if attempt < 4:
            delay = min(30, 2 ** (attempt + 1))
            print(f"Telegram listener: restart dispatch retry in {delay}s: {last_error}", flush=True)
            time.sleep(delay)
    raise RuntimeError(f"Could not chain the next Telegram listener runner: {last_error}")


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
        except TelegramAPIError as exc:
            # Telegram returns HTTP 200 with ok=false for API conflicts. In
            # particular, error 409 means another getUpdates poller owns this bot.
            # Do not terminate the listener: back off and reclaim polling when it exits.
            if exc.method != "getUpdates" or exc.error_code not in (409, 429, 500, 502, 503, 504):
                raise
            consecutive_errors += 1
            delay = 5 if exc.error_code == 409 else min(30, 2 ** min(consecutive_errors, 5))
            print(
                f"Telegram getUpdates API error ({consecutive_errors}, {exc.error_code}); "
                f"retrying in {delay}s: {exc.description}",
                flush=True,
            )
            time.sleep(delay)
            continue
        except requests.RequestException as exc:
            consecutive_errors += 1
            delay = min(30, 2 ** min(consecutive_errors, 5))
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
    except (requests.RequestException, TelegramAPIError) as exc:
        print(f"Telegram final offset confirmation failed: {exc}", flush=True)

    # A successful bounded run always schedules its successor. If dispatch fails,
    # exit non-zero; the independent five-minute guardian will repair the gap.
    dispatch_listener_restart()


if __name__ == "__main__":
    main()
