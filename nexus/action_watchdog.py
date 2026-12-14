"""Keep the NEXUS Actions queue clean without interrupting healthy running jobs."""
from __future__ import annotations

import os
import sys
import time
from typing import Any

import requests

API = "https://api.github.com"
WORKFLOW = ".github/workflows/nexus-futures.yml"
TIMEOUT = 20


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
        raise RuntimeError(f"GitHub API {method} {url} failed: {response.status_code} {response.text[:500]}")
    return response


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN")
    repository = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repository:
        print("Missing GITHUB_TOKEN or GITHUB_REPOSITORY; watchdog did not make changes.")
        return 2

    base = f"{API}/repos/{repository}"
    url = f"{base}/actions/workflows/{WORKFLOW}/runs"
    response = request("GET", url, token, params={"status": "queued", "per_page": 100})
    runs = response.json().get("workflow_runs", [])
    keep = newest_run(runs)
    if keep is None:
        print("Action queue is clear; no queued runs found.")
        return 0

    print(f"Keeping newest queued run #{keep['run_number']} (id={keep['id']}).")
    stale = [run for run in runs if run["id"] != keep["id"]]
    for run in sorted(stale, key=lambda item: (item.get("run_number", 0), item.get("created_at", ""))):
        run_id = run["id"]
        run_number = run.get("run_number", "?")
        # Never cancel an in-progress job: this endpoint only receives status=queued runs.
        request("POST", f"{base}/actions/runs/{run_id}/cancel", token)
        print(f"Cancelled stale queued run #{run_number} (id={run_id}).")
        # GitHub only permits deleting a run after it has reached completed/cancelled.
        state = {}
        for attempt in range(5):
            state = request("GET", f"{base}/actions/runs/{run_id}", token).json()
            if state.get("status") == "completed" and state.get("conclusion") == "cancelled":
                break
            time.sleep(2)
        if state.get("status") == "completed" and state.get("conclusion") == "cancelled":
            request("DELETE", f"{base}/actions/runs/{run_id}", token)
            print(f"Deleted cancelled stale run #{run_number} (id={run_id}).")
        else:
            print(f"Run #{run_number} has not finished cancelling; it will remain as a cancelled history record.")

    print(f"Watchdog complete: kept 1 newest queued run; processed {len(stale)} older queued run(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
