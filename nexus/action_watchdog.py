"""Preserve queued NEXUS requests and let the guardian append a current-code successor."""
from __future__ import annotations

import base64
import json
import os
import sys
import time
from typing import Any

import requests

API = "https://api.github.com"
WORKFLOW = "nexus-futures.yml"
TIMEOUT = 20
TELEGRAM_API = "https://api.telegram.org"


def newest_run(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not runs:
        return None
    return max(runs, key=lambda run: (run.get("run_number", 0), run.get("created_at", "")))


def oldest_run(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not runs:
        return None
    return min(runs, key=lambda run: (run.get("created_at", ""), run.get("run_number", 0)))


def request(method: str, url: str, token: str, **kwargs):
    response = requests.request(
        method,
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=TIMEOUT,
        **kwargs,
    )
    if response.status_code not in (200, 201, 202, 204):
        raise RuntimeError(
            f"GitHub API {method} {url} failed: {response.status_code} {response.text[:500]}"
        )
    return response


def _list_runs(base: str, status: str, token: str) -> list[dict[str, Any]]:
    response = request(
        "GET", f"{base}/actions/workflows/{WORKFLOW}/runs", token,
        params={"status": status, "per_page": 100, "branch": "main"},
    )
    return [
        run for run in response.json().get("workflow_runs", [])
        if run.get("head_branch") == "main"
    ]


def _file_blob_sha(base: str, token: str, path: str, ref: str) -> str | None:
    try:
        response = request(
            "GET", f"{base}/contents/{path}", token,
            params={"ref": ref},
        )
        return response.json().get("sha")
    except Exception as exc:
        print(f"Could not compare runner version at {ref}: {type(exc).__name__}: {exc}")
        return None


def _runtime_is_outdated(base: str, token: str, run_ref: str) -> bool:
    """Compare only executable scanner files; archive commits do not force restarts."""
    runtime_paths = (
        "main.py",
        "nexus/continuous_runner.py",
        "nexus/engine1.py",
        "nexus/engine2.py",
        "nexus/engine3.py",
        "nexus/asset_history.py",
        "nexus/signal_archive.py",
        "nexus/market_data.py",
        "nexus/technical_ratings.py",
        "nexus/chart_reports.py",
        "nexus/latest_results.py",
        "nexus/cycle_state.py",
        "telegram_controller.py",
    )
    for path in runtime_paths:
        latest_sha = _file_blob_sha(base, token, path, "main")
        if not latest_sha:
            continue
        run_sha = _file_blob_sha(base, token, path, run_ref)
        if run_sha != latest_sha:
            print(f"Scanner runtime update detected in {path}.")
            return True
    return False


def _active_market_jobs(base: str, token: str,
                        in_progress_runs: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Count only the market job; Telegram polling can outlive a completed scan."""
    active: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for run in in_progress_runs:
        response = request(
            "GET", f"{base}/actions/runs/{run['id']}/jobs", token,
            params={"per_page": 100},
        )
        jobs = response.json().get("jobs", [])
        market_job = next((job for job in jobs if job.get("name") == "market-snapshot"), None)
        if market_job and market_job.get("status") in ("queued", "in_progress"):
            active.append((run, market_job))
    return active

def _queued_market_runs(base: str, token: str,
                        queued_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ignore queued push/test runs whose market-snapshot job is skipped."""
    selected: list[dict[str, Any]] = []
    for run in queued_runs:
        if run.get("event") != "workflow_dispatch":
            continue
        response = request(
            "GET", f"{base}/actions/runs/{run['id']}/jobs", token,
            params={"per_page": 100},
        )
        jobs = response.json().get("jobs", [])
        market_job = next((job for job in jobs if job.get("name") == "market-snapshot"), None)
        # GitHub can briefly expose a dispatched run before its job list is populated.
        if market_job is None or market_job.get("status") in ("queued", "pending"):
            selected.append(run)
    return selected


def check_telegram_connection(token: str) -> None:
    """Verify bot credentials every guardian cycle and remove conflicting webhooks."""
    if not token:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN; Telegram buttons cannot be monitored.")
    response = requests.get(f"{TELEGRAM_API}/bot{token}/getMe", timeout=TIMEOUT)
    if response.status_code != 200 or not response.json().get("ok"):
        raise RuntimeError(f"Telegram getMe health check failed: HTTP {response.status_code}")
    webhook = requests.get(f"{TELEGRAM_API}/bot{token}/getWebhookInfo", timeout=TIMEOUT)
    if webhook.status_code != 200 or not webhook.json().get("ok"):
        raise RuntimeError(f"Telegram getWebhookInfo health check failed: HTTP {webhook.status_code}")
    webhook_url = (webhook.json().get("result") or {}).get("url") or ""
    if webhook_url:
        repaired = requests.post(
            f"{TELEGRAM_API}/bot{token}/deleteWebhook",
            json={"drop_pending_updates": False},
            timeout=TIMEOUT,
        )
        if repaired.status_code != 200 or not repaired.json().get("ok"):
            raise RuntimeError("Telegram webhook conflict detected but automatic removal failed.")
        print("Removed conflicting Telegram webhook; pending button updates were preserved.")
    print("Telegram bot API connection is healthy.")


def notify_latest_failed_scan(base: str, token: str, telegram_token: str, chat_id: str) -> None:
    """Notify once when the newest completed market scan failed or was cancelled."""
    if not telegram_token or not chat_id:
        return
    runs = request(
        "GET", f"{base}/actions/workflows/{WORKFLOW}/runs", token,
        params={"per_page": 20, "branch": "main"},
    ).json().get("workflow_runs", [])
    ordered = sorted(
        (run for run in runs if run.get("head_branch") == "main"),
        key=lambda run: (run.get("run_number", 0), run.get("created_at", "")),
        reverse=True,
    )
    latest_scan = None
    for run in ordered:
        jobs = request(
            "GET", f"{base}/actions/runs/{run['id']}/jobs", token,
            params={"per_page": 100},
        ).json().get("jobs", [])
        job = next((item for item in jobs if item.get("name") == "market-snapshot"), None)
        if job:
            latest_scan = (run, job)
            break
    if not latest_scan:
        return
    run, job = latest_scan
    if job.get("status") != "completed" or job.get("conclusion") not in (
        "failure", "cancelled", "timed_out", "action_required"
    ):
        return

    marker_path = "data/guardian_state.json"
    marker_url = f"{base}/contents/{marker_path}"
    marker_sha = None
    marker = {}
    try:
        response = request("GET", marker_url, token, params={"ref": "main"})
        marker_payload = response.json()
        marker_sha = marker_payload.get("sha")
        encoded = marker_payload.get("content") or ""
        if encoded.strip():
            marker = json.loads(base64.b64decode(encoded).decode("utf-8"))
    except Exception:
        marker = {}
    if str(marker.get("last_notified_failed_run_id", "")) == str(run.get("id")):
        return

    conclusion = str(job.get("conclusion") or "نامشخص")
    run_url = run.get("html_url") or ""
    message = (
        "🚨 هشدار NEXUS FUTURES: اجرای اسکن بازار متوقف شد یا ناموفق بود.\n"
        f"شماره اجرا: #{run.get('run_number', 'نامشخص')}\n"
        f"وضعیت: {conclusion}\n"
        "Guardian درخواست اسکن تازه را بدون لغو درخواست‌های قبلی به صف اضافه می‌کند."
        + (f"\n{run_url}" if run_url else "")
    )
    response = requests.post(
        f"{TELEGRAM_API}/bot{telegram_token}/sendMessage",
        json={"chat_id": chat_id, "text": message, "disable_web_page_preview": True},
        timeout=TIMEOUT,
    )
    if response.status_code != 200 or not response.json().get("ok"):
        raise RuntimeError(f"Telegram scan-stop notification failed: HTTP {response.status_code}")

    updated_marker = {
        "last_notified_failed_run_id": str(run.get("id")),
        "last_notified_run_number": run.get("run_number"),
        "last_notified_conclusion": conclusion,
    }
    body = {
        "message": f"Record NEXUS Guardian notification for failed scan #{run.get('run_number')}",
        "content": base64.b64encode(
            json.dumps(updated_marker, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii"),
        "branch": "main",
    }
    if marker_sha:
        body["sha"] = marker_sha
    request("PUT", marker_url, token, json=body)
    print(f"Sent one-time Telegram stop notification for failed scan #{run.get('run_number')}.", flush=True)


def repair_failed_telegram_listener(base: str, token: str) -> None:
    """Rerun the latest failed listener job without rerunning the market engines."""
    runs = request(
        "GET", f"{base}/actions/workflows/{WORKFLOW}/runs", token,
        params={"per_page": 10, "branch": "main"},
    ).json().get("workflow_runs", [])
    for run in runs:
        jobs = request(
            "GET", f"{base}/actions/runs/{run['id']}/jobs", token,
            params={"per_page": 100},
        ).json().get("jobs", [])
        listener = next((job for job in jobs if job.get("name") == "telegram-listener"), None)
        if not listener:
            continue
        if listener.get("status") in ("in_progress", "queued"):
            print(f"Telegram listener is active (job {listener['id']}).")
            return
        if listener.get("conclusion") == "failure":
            request("POST", f"{base}/actions/jobs/{listener['id']}/rerun", token)
            print(f"Automatically restarted failed Telegram listener job {listener['id']}.")
            return
        if listener.get("conclusion") == "success":
            print(f"Latest Telegram listener completed successfully (job {listener['id']}).")
            return
    print("No recent Telegram listener job found; scheduled listener remains responsible for polling.")


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN")
    repository = os.environ.get("GITHUB_REPOSITORY")
    guardian_mode = os.environ.get("NEXUS_GUARDIAN") == "1"
    telegram_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token or not repository:
        print("Missing GITHUB_TOKEN or GITHUB_REPOSITORY; watchdog did not make changes.")
        return 2

    base = f"{API}/repos/{repository}"
    if guardian_mode:
        try:
            check_telegram_connection(telegram_token)
            repair_failed_telegram_listener(base, token)
        except Exception as exc:
            print(f"TELEGRAM BUTTON HEALTH WARNING: {type(exc).__name__}: {exc}", flush=True)
            # Telegram failure must not stop the independent engine watchdog.
    queued_workflows = _list_runs(base, "queued", token)
    queued_workflows.extend(_list_runs(base, "pending", token))
    queued = _queued_market_runs(base, token, queued_workflows)
    in_progress = _list_runs(base, "in_progress", token)
    if queued:
        print(f"Preserving all {len(queued)} queued NEXUS scan run(s); no queued request is cancelled.")

    active_market_jobs = _active_market_jobs(base, token, in_progress)
    if active_market_jobs:
        active_run, active_job = max(
            active_market_jobs,
            key=lambda item: (item[0].get("run_number", 0), item[0].get("created_at", "")),
        )
        runtime_is_outdated = _runtime_is_outdated(
            base, token, active_run.get("head_sha", "")
        )
        oldest_queued = oldest_run(queued)
        newest_queued = newest_run(queued)
        oldest_is_outdated = (
            bool(oldest_queued)
            and _runtime_is_outdated(base, token, oldest_queued.get("head_sha", ""))
        )
        newest_is_outdated = (
            bool(newest_queued)
            and _runtime_is_outdated(base, token, newest_queued.get("head_sha", ""))
        )
        if guardian_mode and (
            (oldest_is_outdated and newest_is_outdated)
            or (runtime_is_outdated and not newest_queued)
        ):
            request(
                "POST", f"{base}/actions/workflows/{WORKFLOW}/dispatches", token,
                json={"ref": "main", "inputs": {"run_market_snapshot": "true", "continuous": "true"}},
            )
            print(
                f"Latest scanner code queued as the successor to active run "
                f"#{active_run.get('run_number')}; the current scan is not interrupted."
            )
            return 0
        if queued:
            print("A successor scanner run is already queued with the latest runtime; current market cycle remains active.")
        else:
            print(
                f"NEXUS market scan is active: run #{active_run.get('run_number')} "
                f"job={active_job.get('status')} (id={active_job.get('id')}); no duplicate scan dispatched."
            )
        return 0
    if queued:
        first_queued = oldest_run(queued)
        last_queued = newest_run(queued)
        first_is_outdated = (
            guardian_mode
            and _runtime_is_outdated(base, token, first_queued.get("head_sha", ""))
        )
        last_is_outdated = (
            guardian_mode
            and _runtime_is_outdated(base, token, last_queued.get("head_sha", ""))
        )
        if guardian_mode and first_is_outdated and last_is_outdated:
            request(
                "POST", f"{base}/actions/workflows/{WORKFLOW}/dispatches", token,
                json={"ref": "main", "inputs": {"run_market_snapshot": "true", "continuous": "true"}},
            )
            print(
                f"The first queued scan (run #{first_queued.get('run_number')}) uses older code; "
                "a current-code scan was appended after the existing queue. Earlier requests remain untouched."
            )
            return 0
        last_queued = newest_run(queued)
        print(
            f"NEXUS has {len(queued)} queued run(s); newest is #{last_queued.get('run_number')} "
            f"(id={last_queued['id']}). All are preserved and will run sequentially."
        )
        return 0

    if guardian_mode and telegram_token and os.environ.get("TELEGRAM_CHAT_ID"):
        try:
            notify_latest_failed_scan(
                base, token, telegram_token, os.environ.get("TELEGRAM_CHAT_ID", "")
            )
        except Exception as exc:
            print(f"SCAN STOP NOTIFICATION WARNING: {type(exc).__name__}: {exc}", flush=True)

    if not guardian_mode:
        print(
            f"No engine run is active. The in-workflow watchdog cannot safely restart "
            f"its own workflow; the independent guardian will dispatch it. "
            f"All queued requests remain preserved."
        )
        return 0

    response = request(
        "POST",
        f"{base}/actions/workflows/{WORKFLOW}/dispatches",
        token,
        json={"ref": "main", "inputs": {"run_market_snapshot": "true", "continuous": "true"}},
    )
    print(
        f"No queued or in-progress NEXUS run exists. A fresh workflow_dispatch "
        f"was requested on main (HTTP {response.status_code})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
