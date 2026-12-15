"""Keep the newest queued NEXUS run and let the independent guardian restart an idle engine."""
from __future__ import annotations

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
        "nexus/cycle_state.py",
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


def _cancel_and_delete_stale_queued(base: str, token: str,
                                    queued: list[dict[str, Any]]) -> int:
    keep = newest_run(queued)
    if keep is None:
        print("No queued NEXUS run exists.")
        return 0
    print(f"Keeping newest queued run #{keep.get('run_number')} (id={keep['id']}).")
    stale = [run for run in queued if run["id"] != keep["id"]]
    for run in stale:
        run_id = run["id"]
        request("POST", f"{base}/actions/runs/{run_id}/cancel", token)
        print(f"Cancelled stale queued run #{run.get('run_number')} (id={run_id}).")
        state: dict[str, Any] = {}
        for attempt in range(5):
            state = request("GET", f"{base}/actions/runs/{run_id}", token).json()
            if state.get("status") == "completed" and state.get("conclusion") == "cancelled":
                break
            time.sleep(2)
        if state.get("status") == "completed" and state.get("conclusion") == "cancelled":
            request("DELETE", f"{base}/actions/runs/{run_id}", token)
            print(f"Deleted stale queued run #{run.get('run_number')} (id={run_id}).")
        else:
            print(f"Cancelled run {run_id} has not settled; deletion deferred.")
    return len(stale)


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
    stale_count = _cancel_and_delete_stale_queued(base, token, queued)

    active_market_jobs = _active_market_jobs(base, token, in_progress)
    if active_market_jobs:
        active_run, active_job = max(
            active_market_jobs,
            key=lambda item: (item[0].get("run_number", 0), item[0].get("created_at", "")),
        )
        runtime_is_outdated = _runtime_is_outdated(
            base, token, active_run.get("head_sha", "")
        )
        queued_run = newest_run(queued)
        queued_is_outdated = (
            bool(queued_run)
            and _runtime_is_outdated(base, token, queued_run.get("head_sha", ""))
        )
        if guardian_mode and (queued_is_outdated or (runtime_is_outdated and not queued_run)):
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
        keep = newest_run(queued)
        if guardian_mode and _runtime_is_outdated(base, token, keep.get("head_sha", "")):
            request(
                "POST", f"{base}/actions/workflows/{WORKFLOW}/dispatches", token,
                json={"ref": "main", "inputs": {"run_market_snapshot": "true", "continuous": "true"}},
            )
            print(
                f"Queued scanner run #{keep.get('run_number')} used outdated code; "
                "a replacement session with the latest scanner code was queued."
            )
            return 0
        print(
            f"NEXUS has one queued run #{keep.get('run_number')} (id={keep['id']}); "
            "waiting for GitHub to start it."
        )
        return 0

    if not guardian_mode:
        print(
            f"No engine run is active. The in-workflow watchdog cannot safely restart "
            f"its own workflow; the independent guardian will dispatch it. "
            f"Stale queued runs processed: {stale_count}."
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
