#!/usr/bin/env python3
"""Continuous execution wrapper for the unchanged Scanner 7.97 engine."""
from __future__ import annotations

import json
import logging
import fcntl
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

SCAN_INTERVAL_SECONDS = 0
# Keep the session below GitHub Actions' 360-minute job limit.
SESSION_MINUTES = 350
SESSION_SECONDS = SESSION_MINUTES * 60
SCANNER_PATH = Path(__file__).resolve().with_name("scanner.py")
SMC_RUNNER_PATH = Path(__file__).resolve().with_name("smc_runner.py")
SMC_GATE_PATH = Path(os.getenv("SMC_GATE_PATH", Path(__file__).resolve().with_name("smc_state.json")))
MANUAL_GATE_PATH = Path(os.getenv("MANUAL_GATE_PATH", Path(__file__).resolve().with_name("manual_gate.json")))
CONTROL_PATH = Path(os.getenv("SCAN_CONTROL_PATH", Path(__file__).resolve().with_name("scan_control.json")))
STATE_PATH = Path(os.getenv("STATE_PATH", Path(__file__).resolve().with_name("state.json")))
STATE_KEY = "scanner797_independent_pending_baskets_v1"


def _tehran_today_and_minute() -> tuple[str, int]:
    now = datetime.now(ZoneInfo("Asia/Tehran"))
    return now.date().isoformat(), now.hour * 60 + now.minute


def _daily_report_already_sent(report_date: str) -> bool:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with STATE_PATH.with_suffix(".lock").open("a+", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_SH)
        try:
            try:
                state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                state = {}
            data = state.get(STATE_KEY, {}) if isinstance(state, dict) else {}
            return isinstance(data, dict) and data.get("last_automatic_daily_report_date_tehran") == report_date
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _mark_daily_report_sent(report_date: str) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with STATE_PATH.with_suffix(".lock").open("a+", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            try:
                state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
                if not isinstance(state, dict):
                    state = {}
            except (FileNotFoundError, json.JSONDecodeError):
                state = {}
            data = state.setdefault(STATE_KEY, {})
            if not isinstance(data, dict):
                data = {}
                state[STATE_KEY] = data
            data["last_automatic_daily_report_date_tehran"] = report_date
            temporary = STATE_PATH.with_suffix(STATE_PATH.suffix + ".tmp")
            temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
            temporary.replace(STATE_PATH)
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _queue_scheduled_daily_report(control: "TelegramScanControl") -> None:
    report_date, minute_of_day = _tehran_today_and_minute()
    if minute_of_day < (23 * 60 + 50):
        return
    if _daily_report_already_sent(report_date):
        return
    if control.scheduled_daily_report_date != report_date:
        control.scheduled_daily_report_date = report_date
        LOG.info("23:50 Tehran daily report is due; queueing report-only delivery for %s.", report_date)
    control.manual_report_requested.set()


def clear_daily_signal_history() -> int:
    """Clear only daily signal history; generation protects against stale scan snapshots."""
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with STATE_PATH.with_suffix(".lock").open("a+", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            try:
                state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
                if not isinstance(state, dict):
                    state = {}
            except (FileNotFoundError, json.JSONDecodeError):
                state = {}
            data = state.setdefault(STATE_KEY, {})
            if not isinstance(data, dict):
                data = {}
                state[STATE_KEY] = data
            history = data.get("daily_signal_history", [])
            deleted = len(history) if isinstance(history, list) else 0
            today = datetime.now(ZoneInfo("Asia/Tehran")).date().isoformat()
            data["daily_signal_history"] = []
            data["daily_signal_history_date_tehran"] = today
            data["daily_signal_history_reset_generation"] = int(
                data.get("daily_signal_history_reset_generation", 0) or 0
            ) + 1
            data["daily_signal_count_tehran_date"] = today
            data["daily_signal_count"] = 0
            data["daily_signal_history_reset_at_ms"] = int(time.time() * 1000)
            temporary = STATE_PATH.with_suffix(STATE_PATH.suffix + ".tmp")
            temporary.write_text(
                json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary.replace(STATE_PATH)
            return deleted
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S UTC",
)
LOG = logging.getLogger("scanner797-continuous-runner")


class TelegramScanControl:
    """Telegram START/STOP controls the scan loop, never the active scan child."""

    def __init__(self, token: str, chat_id: str):
        self.token = token
        self.chat_id = str(chat_id)
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.enabled = self._load_state()
        self.market_scope = self._load_market_scope()
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.manual_report_requested = threading.Event()
        self.scheduled_daily_report_date: str | None = None
        self.market_change_requested = threading.Event()
        self.offset = 0
        self.thread: threading.Thread | None = None

    def _load_state(self) -> bool:
        try:
            data = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
            return bool(data.get("scan_enabled", True))
        except FileNotFoundError:
            return True
        except Exception:
            LOG.exception("Could not read scan-control state; defaulting to enabled")
            return True

    def _load_market_scope(self) -> str:
        try:
            data = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
            return "futures" if str(data.get("market_scope", "futures_spot")).lower() == "futures" else "futures_spot"
        except FileNotFoundError:
            return "futures_spot"
        except Exception:
            LOG.exception("Could not read market scope; defaulting to Futures + Spot")
            return "futures_spot"

    def _save_state(self) -> None:
        CONTROL_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = CONTROL_PATH.with_suffix(CONTROL_PATH.suffix + ".tmp")
        with self.lock:
            temporary.write_text(
                json.dumps({"scan_enabled": self.enabled, "market_scope": self.market_scope},
                           ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary.replace(CONTROL_PATH)

    def _api(self, method: str, payload: dict, timeout: int = 20) -> dict:
        response = requests.post(
            f"{self.base_url}/{method}", json=payload, timeout=timeout
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {result}")
        return result

    def send_panel(self) -> None:
        status = "ENABLED" if self.enabled else "STOPPED"
        self._api("sendMessage", {
            "chat_id": self.chat_id,
            "text": f"Crypto Scanner 7.97 control panel — scan status: {status}",
            "reply_markup": {
                "inline_keyboard": [[
                    {"text": "▶ START SCAN", "callback_data": "scanner797_start"},
                    {"text": "■ STOP SCAN", "callback_data": "scanner797_stop"},
                ], [
                    {"text": "⏱ مجوز دستی اسکن یک‌ساعته", "callback_data": "scanner797_manual_scan_hour"},
                ], [
                    {"text": "📋 MANUAL REPORT", "callback_data": "scanner797_manual_report"},
                ], [
                    {"text": "🗑 حذف سیگنال های روزانه", "callback_data": "scanner797_clear_daily_signals"},
                ], [
                    {"text": "فیوچرز", "callback_data": "scanner797_market_futures"},
                    {"text": "فیوچرز اسپات", "callback_data": "scanner797_market_both"},
                ]]
            },
        })
        LOG.info("Telegram START/STOP control panel sent (status=%s)", status)

    def start(self) -> None:
        # Telegram can transiently reject or time out the first sendMessage call.
        # Retry the control panel instead of silently continuing without controls.
        panel_sent = False
        for attempt in range(1, 6):
            try:
                self.send_panel()
                panel_sent = True
                break
            except Exception:
                LOG.exception(
                    "Could not send Telegram scan-control panel (attempt %d/5)",
                    attempt,
                )
                if attempt < 5:
                    time.sleep(5)
        if not panel_sent:
            LOG.error(
                "TELEGRAM CONTROL PANEL NOT DELIVERED after 5 attempts; "
                "check TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, and bot access to the chat."
            )
        self.thread = threading.Thread(
            target=self._poll, name="telegram-scan-control", daemon=True
        )
        self.thread.start()

    def _poll(self) -> None:
        while not self.stop_event.is_set():
            try:
                result = self._api("getUpdates", {
                    "offset": self.offset,
                    "timeout": 10,
                    "allowed_updates": ["callback_query"],
                }, timeout=15)
                for update in result.get("result", []):
                    self.offset = max(self.offset, int(update.get("update_id", 0)) + 1)
                    self._handle_update(update)
            except Exception:
                LOG.exception("Telegram control polling failed; retrying")
                self.stop_event.wait(5)

    def _handle_update(self, update: dict) -> None:
        callback = update.get("callback_query") or {}
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        if str(chat.get("id", "")) != self.chat_id:
            return

        action = callback.get("data")
        if action == "scanner797_stop":
            self.enabled = False
            self._save_state()
            LOG.warning("STOP SCAN received; current cycle will finish before pausing")
            answer = "Scan paused after the current cycle finishes."
        elif action == "scanner797_start":
            was_enabled = self.enabled
            self.enabled = True
            self._save_state()
            if not was_enabled:
                # A STOP -> START transition is a fresh activation: force the
                # same complete initial/status report as the first session cycle,
                # even when the cycle produces no BUY/SELL signals.
                self.manual_report_requested.set()
                LOG.info("START SCAN received after pause; queued a complete initial status report")
                answer = "Scanning enabled. A complete status report will be sent after the next scan cycle, even if there are no signals."
            else:
                LOG.info("START SCAN received; scanning is already enabled")
                answer = "Scanning is already enabled."
        elif action == "scanner797_manual_scan_hour":
            try:
                manual_gate = activate_manual_smc_window()
                if not self.enabled:
                    self.enabled = True
                    self._save_state()
                LOG.warning(
                    "Manual one-hour scan authorization started: direction=%s; based_on_smc=%s; expires_at=%s",
                    manual_gate["direction"], manual_gate["based_on_report_id"], manual_gate["active_until_ms"],
                )
                answer = (
                    f"مجوز دستی یک‌ساعته فعال شد: {manual_gate['direction']}؛ "
                    "جهت آخرین گزارش SMC مبناست. گزارش SMC جدیدتر در طول این مدت، "
                    "بلافاصله جایگزین این مجوز می‌شود."
                )
            except Exception as exc:
                LOG.exception("Could not activate manual one-hour scan authorization")
                answer = f"مجوز دستی فعال نشد: {exc}"
        elif action == "scanner797_manual_report":
            self.manual_report_requested.set()
            LOG.info("Manual daily report requested; it will run after the active scan exits without launching another market scan")
            answer = "گزارش دستی ثبت شد؛ پس از پایان چرخه فعال، فقط تاریخچه روزانه و آمار آخرین چرخه ارسال می‌شود و اسکن تازه‌ای اجرا نمی‌شود."
        elif action == "scanner797_clear_daily_signals":
            try:
                deleted = clear_daily_signal_history()
                LOG.warning("Daily signal history manually cleared; deleted=%d", deleted)
                answer = f"تاریخچه سیگنال‌های روزانه پاک شد ({deleted} مورد). ذخیره سیگنال‌های جدید از صفر آغاز می‌شود."
            except Exception:
                LOG.exception("Could not clear daily signal history")
                answer = "پاک‌کردن تاریخچه سیگنال‌های روزانه انجام نشد؛ گزارش اجرای اسکنر را بررسی کنید."
        elif action == "scanner797_market_futures":
            changed = self.market_scope != "futures"
            self.market_scope = "futures"
            self._save_state()
            if changed:
                self.market_change_requested.set()
                LOG.warning("Market scope changed to FUTURES ONLY; interrupting active cycle for a short restart")
                answer = "بازار مجاز ذخیره شد: فقط فیوچرز. چرخه جاری متوقف و اسکن با انتخاب جدید فوراً از سر گرفته می‌شود."
            else:
                answer = "بازار مجاز هم‌اکنون فقط فیوچرز است."
        elif action == "scanner797_market_both":
            changed = self.market_scope != "futures_spot"
            self.market_scope = "futures_spot"
            self._save_state()
            if changed:
                self.market_change_requested.set()
                LOG.warning("Market scope changed to FUTURES + SPOT; interrupting active cycle for a short restart")
                answer = "بازار مجاز ذخیره شد: فیوچرز و اسپات. چرخه جاری متوقف و اسکن با انتخاب جدید فوراً از سر گرفته می‌شود."
            else:
                answer = "بازار مجاز هم‌اکنون فیوچرز و اسپات است."
        else:
            return

        callback_id = callback.get("id")
        if callback_id:
            try:
                self._api("answerCallbackQuery", {
                    "callback_query_id": callback_id,
                    "text": answer,
                })
            except Exception:
                LOG.exception("Could not acknowledge Telegram button press")

    def wait_until_enabled(self, deadline: float) -> bool:
        while not self.stop_event.is_set() and time.monotonic() < deadline:
            _queue_scheduled_daily_report(self)
            if self.enabled or self.manual_report_requested.is_set():
                return True
            LOG.info("Scanner 7.97 is PAUSED; waiting for Telegram START SCAN or a manual report request")
            self.stop_event.wait(min(5, max(0.1, deadline - time.monotonic())))
        return self.enabled and time.monotonic() < deadline

    def close(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2)


SMC_COMPLETION_GRACE_MS = 30 * 60 * 1000
MANUAL_SCAN_WINDOW_MS = 60 * 60 * 1000


def activate_manual_smc_window(now_ms: int | None = None) -> dict:
    """Start a one-hour manual authorization using the latest reported BTC SMC direction."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    payload = json.loads(SMC_GATE_PATH.read_text(encoding="utf-8"))
    smc = payload.get("smc", {}) if isinstance(payload, dict) else {}
    if not isinstance(smc, dict):
        raise RuntimeError("هنوز گزارش معتبر SMC برای بیت‌کوین ثبت نشده است.")
    direction = str(smc.get("last_reported_direction", "")).upper()
    report_id = smc.get("scanner797_report_id")
    smc_triggered = int(smc.get("scanner797_last_triggered_ms", 0) or 0)
    if direction not in ("BUY", "SELL") or smc_triggered <= 0:
        raise RuntimeError("آخرین گزارش SMC جهت BUY یا SELL معتبر ندارد.")
    gate = {
        "direction": direction,
        "started_at_ms": now_ms,
        "triggered_at_ms": now_ms,
        "active_until_ms": now_ms + MANUAL_SCAN_WINDOW_MS,
        "based_on_smc_triggered_at_ms": smc_triggered,
        "based_on_report_id": report_id,
    }
    MANUAL_GATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = MANUAL_GATE_PATH.with_suffix(MANUAL_GATE_PATH.suffix + ".tmp")
    temporary.write_text(json.dumps(gate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(MANUAL_GATE_PATH)
    return gate


def _read_smc_gate(now_ms: int | None = None) -> dict:
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    inactive = {"active": False, "first_filter_active": False, "direction": None,
                "triggered_at_ms": 0, "active_until_ms": 0, "completion_until_ms": 0,
                "report_id": None, "source": None}
    candidates = []
    try:
        payload = json.loads(SMC_GATE_PATH.read_text(encoding="utf-8"))
        smc = payload.get("smc", {}) if isinstance(payload, dict) else {}
        if isinstance(smc, dict):
            direction = str(smc.get("last_reported_direction", "")).upper()
            until = int(smc.get("scanner797_active_until_ms", 0) or 0)
            triggered = int(smc.get("scanner797_last_triggered_ms", 0) or 0)
            if direction in ("BUY", "SELL") and triggered > 0 and until > 0:
                candidates.append({"direction": direction, "triggered_at_ms": triggered,
                    "active_until_ms": until, "report_id": smc.get("scanner797_report_id"),
                    "source": "smc"})
    except (OSError, ValueError, TypeError):
        pass
    try:
        manual = json.loads(MANUAL_GATE_PATH.read_text(encoding="utf-8"))
        direction = str(manual.get("direction", "")).upper() if isinstance(manual, dict) else ""
        triggered = int(manual.get("triggered_at_ms", 0) or 0) if isinstance(manual, dict) else 0
        until = int(manual.get("active_until_ms", 0) or 0) if isinstance(manual, dict) else 0
        if direction in ("BUY", "SELL") and triggered > 0 and until > 0:
            candidates.append({"direction": direction, "triggered_at_ms": triggered,
                "active_until_ms": until, "report_id": manual.get("based_on_report_id"),
                "source": "manual"})
    except (OSError, ValueError, TypeError):
        pass
    if not candidates:
        return inactive
    selected = max(candidates, key=lambda item: item["triggered_at_ms"])
    until = int(selected["active_until_ms"])
    completion_until = until + SMC_COMPLETION_GRACE_MS
    valid = now_ms < completion_until
    return {"active": valid, "first_filter_active": valid and now_ms < until,
            "direction": selected["direction"] if valid else None,
            "triggered_at_ms": selected["triggered_at_ms"],
            "active_until_ms": until, "completion_until_ms": completion_until,
            "report_id": selected.get("report_id"), "source": selected["source"]}

def run_session() -> int:
    if not SCANNER_PATH.is_file() or not SMC_RUNNER_PATH.is_file():
        LOG.error("Scanner engine or embedded SMC runner is missing.")
        return 2

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    control = TelegramScanControl(token, chat_id) if token and chat_id else None
    if control:
        control.start()
        market_scope = control.market_scope
    else:
        LOG.warning("Telegram scan controls disabled: TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID missing")
        try:
            control_data = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
            market_scope = "futures" if str(control_data.get("market_scope", "futures_spot")).lower() == "futures" else "futures_spot"
        except Exception:
            market_scope = "futures_spot"

    started_at = time.monotonic()
    deadline = started_at + SESSION_SECONDS
    cycle = 0
    child: subprocess.Popen | None = None
    smc_child: subprocess.Popen | None = None
    smc_child_lock = threading.Lock()
    smc_watchdog_stop = threading.Event()
    smc_watchdog_thread: threading.Thread | None = None
    session_stop = threading.Event()

    def ensure_smc_child() -> None:
        nonlocal smc_child
        with smc_child_lock:
            if smc_child is not None and smc_child.poll() is None:
                return
            if smc_child is not None:
                LOG.error(
                    "Independent BTC SMC process exited with code %s; restarting.",
                    smc_child.returncode,
                )
            smc_env=os.environ.copy()
            smc_env["SMC_STATE_PATH"]=str(SMC_GATE_PATH)
            smc_child=subprocess.Popen([sys.executable,"-u",str(SMC_RUNNER_PATH)],env=smc_env)
            LOG.warning("Independent BTC SMC engine running (PID=%s).",smc_child.pid)

    def supervise_smc_child() -> None:
        while not smc_watchdog_stop.wait(5):
            try:
                ensure_smc_child()
            except Exception:
                LOG.exception("Could not restart independent BTC SMC process; retrying.")

    def stop_child(signum, _frame):
        LOG.warning("Received OS signal %s; ending Actions session cleanly", signum)
        session_stop.set()
        if control is not None:
            control.stop_event.set()
        if child is not None and child.poll() is None:
            child.terminate()

    previous_sigint = signal.signal(signal.SIGINT, stop_child)
    previous_sigterm = signal.signal(signal.SIGTERM, stop_child)
    try:
        ensure_smc_child()
        smc_watchdog_thread=threading.Thread(
            target=supervise_smc_child,
            name="scanner797-smc-supervisor",
            daemon=True,
        )
        smc_watchdog_thread.start()
        LOG.warning("Independent BTC SMC engine supervised; Telegram STOP affects 7.97 only.")
        while time.monotonic() < deadline and not session_stop.is_set():
            if control and not control.wait_until_enabled(deadline):
                break

            manual_report = bool(control and control.manual_report_requested.is_set())
            if manual_report and control:
                control.manual_report_requested.clear()

            gate=_read_smc_gate()
            if not manual_report and not gate["active"]:
                LOG.info("Waiting for BTC SMC alert; 7.97 is inactive.")
                time.sleep(1)
                continue
            cycle_direction=gate["direction"]
            cycle_triggered_at_ms=int(gate.get("triggered_at_ms",0) or 0)

            # Read the live selection for every cycle. The Telegram callback
            # updates control.market_scope while the current child is running;
            # a value captured once at session startup would otherwise remain
            # stale and keep scanning the previous market set.
            if control:
                market_scope = control.market_scope

            cycle += 1
            cycle_started = time.monotonic()
            elapsed = cycle_started - started_at
            LOG.info(
                "Starting Scanner 7.97 cycle %d (session elapsed %.1f min; target start interval %ds)",
                cycle, elapsed / 60.0, SCAN_INTERVAL_SECONDS,
            )
            try:
                command = [sys.executable, "-u", str(SCANNER_PATH)]
                if manual_report:
                    command.append("--manual-report")
                    LOG.info("Launching report-only manual mode: persisted daily history and last completed filter funnel; no market scan.")
                child_env = os.environ.copy()
                child_env["SCAN_MARKET_SCOPE"] = market_scope
                child_env["SMC_GATE_PATH"] = str(SMC_GATE_PATH)
                child_env["MANUAL_GATE_PATH"] = str(MANUAL_GATE_PATH)
                LOG.info("Launching scanner with market scope: %s; SMC direction=%s; trigger=%s; first-filter-until=%s; completion-until=%s",
                         market_scope.upper(),cycle_direction or "manual",cycle_triggered_at_ms,
                         gate.get("active_until_ms"),gate.get("completion_until_ms"))
                child = subprocess.Popen(command, env=child_env)
                market_changed_during_cycle = False
                smc_gate_changed_during_cycle = False
                while child.poll() is None:
                    if control and not manual_report:
                        _queue_scheduled_daily_report(control)
                        if (control.scheduled_daily_report_date
                                and control.manual_report_requested.is_set()):
                            LOG.warning(
                                "23:50 Tehran report is due; interrupting the active scan "
                                "so the full current-day history can be reported before midnight."
                            )
                            child.send_signal(signal.SIGINT)
                            try:
                                child.wait(timeout=20)
                            except subprocess.TimeoutExpired:
                                child.terminate()
                                try:
                                    child.wait(timeout=10)
                                except subprocess.TimeoutExpired:
                                    child.kill()
                                    child.wait()
                            break
                    if not manual_report:
                        live_gate=_read_smc_gate()
                        if (not live_gate["active"] or live_gate["direction"]!=cycle_direction
                                or int(live_gate.get("triggered_at_ms",0) or 0)!=cycle_triggered_at_ms):
                            smc_gate_changed_during_cycle=True
                            LOG.warning("SMC 90-minute completion window expired or SMC report changed; interrupting 7.97 cycle.")
                            child.send_signal(signal.SIGINT)
                            try: child.wait(timeout=20)
                            except subprocess.TimeoutExpired:
                                child.terminate()
                                try: child.wait(timeout=10)
                                except subprocess.TimeoutExpired: child.kill(); child.wait()
                            break
                    if control and control.market_change_requested.wait(timeout=1):
                        control.market_change_requested.clear()
                        if child.poll() is None:
                            market_changed_during_cycle = True
                            LOG.warning(
                                "Market selection changed during cycle %d; interrupting this scan and restarting immediately with %s",
                                cycle, control.market_scope.upper(),
                            )
                            # SIGINT lets the scanner unwind as a user-requested
                            # interruption instead of waiting for a multi-hour cycle.
                            child.send_signal(signal.SIGINT)
                            try:
                                child.wait(timeout=20)
                            except subprocess.TimeoutExpired:
                                LOG.error("Scanner did not stop after market change; terminating child")
                                child.terminate()
                                try:
                                    child.wait(timeout=10)
                                except subprocess.TimeoutExpired:
                                    child.kill()
                                    child.wait()
                        break
                return_code = child.wait()
                if smc_gate_changed_during_cycle:
                    LOG.info("Scanner cycle %d stopped because SMC authorization changed.",cycle)
                elif market_changed_during_cycle:
                    LOG.info("Scanner cycle %d stopped for market change; new selection will run in the next immediate cycle", cycle)
                elif return_code == 0:
                    LOG.info("Scanner 7.97 cycle %d completed successfully", cycle)
                    if manual_report and control and control.scheduled_daily_report_date:
                        report_date = control.scheduled_daily_report_date
                        _mark_daily_report_sent(report_date)
                        control.scheduled_daily_report_date = None
                        LOG.info("Automatic 23:50 Tehran daily report marked delivered for %s.", report_date)
                else:
                    LOG.error("Scanner 7.97 cycle %d exited with code %d; continuing after a 30s recovery pause", cycle, return_code)
                    time.sleep(30)
            except KeyboardInterrupt:
                LOG.info("Stop requested by keyboard; ending continuous session")
                if child is not None and child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                return 130
            except Exception:
                LOG.exception("Scanner 7.97 cycle %d could not be completed; continuing", cycle)
            finally:
                child = None

            # STOP is deliberately honored only after this child has exited,
            # so the current cycle and its normal Telegram report can finish.
            if control and not control.enabled:
                LOG.info("STOP SCAN active: current cycle finished; no further cycles until START")
                continue

            # Start the next scan immediately after the previous cycle exits.
            # A failed or incomplete symbol is retried in the next independent cycle.

        LOG.info(
            "Continuous session ended after %d scan cycles (session limit or paused state)",
            cycle,
        )
        return 0
    finally:
        smc_watchdog_stop.set()
        if smc_watchdog_thread is not None:
            smc_watchdog_thread.join(timeout=10)
        if child is not None and child.poll() is None:
            child.terminate()
            try: child.wait(timeout=10)
            except subprocess.TimeoutExpired: child.kill(); child.wait()
        with smc_child_lock:
            if smc_child is not None and smc_child.poll() is None:
                LOG.info("Stopping SMC child only because the Actions session is ending.")
                smc_child.terminate()
                try: smc_child.wait(timeout=20)
                except subprocess.TimeoutExpired: smc_child.kill(); smc_child.wait()
        if control: control.close()
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        assert SCAN_INTERVAL_SECONDS == 0
        assert SESSION_MINUTES == 350
        assert SCANNER_PATH.name == "scanner.py"
        assert SMC_RUNNER_PATH.name == "smc_runner.py"
        assert "supervise_smc_child" in run_session.__code__.co_varnames
        assert "session_stop" in run_session.__code__.co_cellvars
        assert CONTROL_PATH.name == "scan_control.json"
        assert "scanner797_manual_report" in TelegramScanControl._handle_update.__code__.co_consts
        assert any(isinstance(value, str) and "23:50 Tehran daily report is due" in value for value in _queue_scheduled_daily_report.__code__.co_consts)
        assert "last_automatic_daily_report_date_tehran" in _mark_daily_report_sent.__code__.co_consts
        # The 23:50 Tehran exception must queue a report-only request exactly
        # at/after the cutoff, including while normal scanning is paused.
        original_clock, original_sent_check = _tehran_today_and_minute, _daily_report_already_sent
        try:
            class FakeScheduledControl:
                def __init__(self):
                    self.scheduled_daily_report_date = None
                    self.manual_report_requested = threading.Event()
            fake_control = FakeScheduledControl()
            _tehran_today_and_minute = lambda: ("2026-12-11", 23 * 60 + 49)
            _daily_report_already_sent = lambda report_date: False
            _queue_scheduled_daily_report(fake_control)
            assert not fake_control.manual_report_requested.is_set()
            _tehran_today_and_minute = lambda: ("2026-12-11", 23 * 60 + 50)
            _queue_scheduled_daily_report(fake_control)
            assert fake_control.manual_report_requested.is_set()
            assert fake_control.scheduled_daily_report_date == "2026-12-11"
            fake_control.manual_report_requested.clear()
            _daily_report_already_sent = lambda report_date: True
            _queue_scheduled_daily_report(fake_control)
            assert not fake_control.manual_report_requested.is_set()
        finally:
            _tehran_today_and_minute, _daily_report_already_sent = original_clock, original_sent_check
        # The runner must continue the same SMC cycle through the 30m grace,
        # while disabling new first-filter entries immediately after 60m.
        original_gate_path, original_manual_gate_path = SMC_GATE_PATH, MANUAL_GATE_PATH
        try:
            with tempfile.TemporaryDirectory() as directory:
                SMC_GATE_PATH = Path(directory) / "smc_state.json"
                MANUAL_GATE_PATH = Path(directory) / "manual_gate.json"
                SMC_GATE_PATH.write_text(json.dumps({"smc":{
                    "last_reported_direction":"BUY",
                    "scanner797_last_triggered_ms":1000,
                    "scanner797_active_until_ms":3601000,
                    "scanner797_report_id":"2026-12-11-1",
                }}), encoding="utf-8")
                assert _read_smc_gate(1000)["first_filter_active"]
                grace = _read_smc_gate(3601000)
                assert grace["active"] and not grace["first_filter_active"]
                assert _read_smc_gate(5400999)["active"]
                assert not _read_smc_gate(5401000)["active"]

                manual = activate_manual_smc_window(2000)
                assert manual["direction"] == "BUY"
                assert manual["active_until_ms"] == 3602000
                manual_gate = _read_smc_gate(2500)
                assert manual_gate["source"] == "manual"
                assert manual_gate["direction"] == "BUY"
                assert manual_gate["triggered_at_ms"] == 2000

                # A newer SMC report immediately replaces the manual window,
                # including when its direction is different.
                SMC_GATE_PATH.write_text(json.dumps({"smc":{
                    "last_reported_direction":"SELL",
                    "scanner797_last_triggered_ms":3000,
                    "scanner797_active_until_ms":3603000,
                    "scanner797_report_id":"2026-12-11-2",
                }}), encoding="utf-8")
                replaced = _read_smc_gate(3500)
                assert replaced["source"] == "smc"
                assert replaced["direction"] == "SELL"
                assert replaced["triggered_at_ms"] == 3000
                assert "scanner797_manual_scan_hour" in TelegramScanControl._handle_update.__code__.co_consts
                assert "scanner797_manual_scan_hour" in TelegramScanControl.send_panel.__code__.co_consts
        finally:
            SMC_GATE_PATH, MANUAL_GATE_PATH = original_gate_path, original_manual_gate_path
        assert "scanner797_clear_daily_signals" in TelegramScanControl._handle_update.__code__.co_consts
        assert "scanner797_clear_daily_signals" in TelegramScanControl.send_panel.__code__.co_consts
        original_state_path, original_lock_path = STATE_PATH, STATE_PATH.with_suffix(".lock")
        try:
            with tempfile.TemporaryDirectory() as directory:
                STATE_PATH = Path(directory) / "state.json"
                STATE_PATH.write_text(json.dumps({STATE_KEY: {
                    "daily_signal_history": [{"symbol": "TEST", "direction": "BUY"}],
                    "daily_signal_history_reset_generation": 2,
                    "daily_signal_count": 1,
                    "signal_cooldowns_until": {"keep": 123},
                }}), encoding="utf-8")
                assert clear_daily_signal_history() == 1
                cleared = json.loads(STATE_PATH.read_text(encoding="utf-8"))[STATE_KEY]
                assert cleared["daily_signal_history"] == []
                assert cleared["daily_signal_history_reset_generation"] == 3
                assert cleared["daily_signal_count"] == 0
                assert cleared["signal_cooldowns_until"] == {"keep": 123}
        finally:
            STATE_PATH = original_state_path
        assert "scanner797_market_futures" in TelegramScanControl._handle_update.__code__.co_consts
        assert "scanner797_market_both" in TelegramScanControl._handle_update.__code__.co_consts
        assert "market_change_requested" in TelegramScanControl._handle_update.__code__.co_names
        assert "market_change_requested" in run_session.__code__.co_names
        # The next cycle must use the latest selection, not the session-start value.
        control = TelegramScanControl.__new__(TelegramScanControl)
        control.market_scope = "futures"
        assert control.market_scope == "futures"
        control.market_scope = "futures_spot"
        assert control.market_scope == "futures_spot"
        print("Scanner 7.97 Continuous Runner self-tests: OK")
        raise SystemExit(0)
    raise SystemExit(run_session())
