from __future__ import annotations

import io
import os
import zipfile
from typing import Any

import requests

API = "https://api.telegram.org"
GITHUB_API = "https://api.github.com"
REPO = os.environ.get("GITHUB_REPOSITORY", "javidiiran/Scanner-7.97")
WORKFLOW = "nexus-futures.yml"
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
TIMEOUT = 25


def telegram(method: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = requests.post(f"{API}/bot{BOT_TOKEN}/{method}", json=payload, timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {data}")
    return data["result"]


def github_get(path: str) -> dict[str, Any]:
    response = requests.get(
        f"{GITHUB_API}{path}",
        headers={"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def send_report(text: str) -> None:
    """Send a complete report in Telegram-safe chunks, keeping the menu on the final part."""
    chunks = []
    remaining = text
    while len(remaining) > 3800:
        split = remaining.rfind("\\n\\n", 0, 3800)
        if split < 1000:
            split = remaining.rfind("\\n", 0, 3800)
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


def latest_top10_report() -> str:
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
            candidates = [n for n in archive.namelist() if n.endswith("engine2_telegram_report.txt")]
            if candidates:
                return archive.read(candidates[0]).decode("utf-8")
    return "هنوز گزارش موفقی از موتورهای ۱ و ۲ در مخزن ذخیره نشده است. ابتدا «اسکن کامل بازار» را اجرا کنید."


def trigger_full_scan() -> None:
    response = requests.post(
        f"{GITHUB_API}/repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches",
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"ref": "main", "inputs": {"run_market_snapshot": "true"}},
        timeout=TIMEOUT,
    )
    if response.status_code not in (201, 204):
        raise RuntimeError(f"GitHub workflow dispatch failed: {response.status_code} {response.text[:500]}")


def handle_update(update: dict[str, Any]) -> bool:
    """Return True only after the update is safely handled and may be acknowledged."""
    message_update = update.get("message") or {}
    if message_update:
        chat_id = str((message_update.get("chat") or {}).get("id", ""))
        command = (message_update.get("text") or "").strip().split(" ", 1)[0].lower()
        if chat_id == CHAT_ID and command in ("/start", "/menu"):
            telegram("sendMessage", {
                "chat_id": CHAT_ID,
                "text": "NEXUS FUTURES | کنترل اسکنر\\nیکی از فرمان‌های زیر را انتخاب کنید:",
                "reply_markup": keyboard(),
            })
        return True

    callback = update.get("callback_query")
    if not callback:
        return True
    message = callback.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    if chat_id != CHAT_ID:
        telegram("answerCallbackQuery", {
            "callback_query_id": callback["id"],
            "text": "این دکمه برای این گفتگو مجاز نیست.",
            "show_alert": True,
        })
        return True

    action = callback.get("data")
    telegram("answerCallbackQuery", {"callback_query_id": callback["id"], "text": "درخواست دریافت شد."})
    if action == "show_top10":
        report = latest_top10_report()
        send_report(report)
    elif action == "full_scan":
        trigger_full_scan()
        telegram("sendMessage", {
            "chat_id": CHAT_ID,
            "text": "🔄 درخواست اسکن کامل ثبت شد. موتورهای ۱ و ۲ بازار را تازه بررسی می‌کنند و پس از پایان، گزارش در همین گفتگو ارسال می‌شود.",
            "reply_markup": keyboard(),
        })
    elif action == "entry_report":
        telegram("sendMessage", {
            "chat_id": CHAT_ID,
            "text": "⏳ موتور ۳ (برنامه‌ریز ورود، حد ضرر و حد سود) هنوز پیاده‌سازی و فعال نشده است؛ بنابراین فعلاً گزارش نقطه ورود تولید نمی‌شود.",
            "reply_markup": keyboard(),
        })
    else:
        telegram("sendMessage", {"chat_id": CHAT_ID, "text": "فرمان ناشناخته است.", "reply_markup": keyboard()})
    return True


def keyboard() -> dict[str, Any]:
    return {"inline_keyboard": [
        [{"text": "📊 نمایش ۱۰ ارز برتر", "callback_data": "show_top10"}],
        [{"text": "🔄 اسکن کامل بازار", "callback_data": "full_scan"}],
        [{"text": "🎯 گزارش نقاط ورود", "callback_data": "entry_report"}],
    ]}


def main() -> None:
    if not BOT_TOKEN or not CHAT_ID or not GITHUB_TOKEN:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, or GITHUB_TOKEN")
    allowed_updates = ["callback_query", "message"]
    updates = telegram("getUpdates", {"offset": 0, "timeout": 0, "allowed_updates": allowed_updates})
    pending = sorted(updates, key=lambda item: item["update_id"])
    highest_handled = None
    for item in pending:
        if handle_update(item):
            highest_handled = item["update_id"]
    # Confirm the entire successfully handled batch once, preserving both update types.
    if highest_handled is not None:
        telegram("getUpdates", {
            "offset": highest_handled + 1,
            "timeout": 0,
            "allowed_updates": allowed_updates,
        })


if __name__ == "__main__":
    main()
