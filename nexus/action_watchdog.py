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


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN")
    repository = os.environ.get("GITHUB_REPOSITORY")
    guardian_mode = os.environ.get("NEXUS_GUARDIAN") == "1"
    if not token or not repository:
        print("Missing GITHUB_TOKEN or GITHUB_REPOSITORY; watchdog did not make changes.")
        return 2

    base = f"{API}/repos/{repository}"
    queued = _list_runs(base, "queued", token)
    in_progress = _list_runs(base, "in_progress", token)
    stale_count = _cancel_and_delete_stale_queued(base, token, queued)

    if in_progress:
        active = newest_run(in_progress)
        print(
            f"Healthy NEXUS execution is active: run #{active.get('run_number')} "
            f"(id={active['id']}); no restart and no active run was interrupted."
        )
        return 0
    if queued:
        keep = newest_run(queued)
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
        json={"ref": "main", "inputs": {"run_market_snapshot": "true"}},
    )
    print(
        f"No queued or in-progress NEXUS run exists. A fresh workflow_dispatch "
        f"was requested on main (HTTP {response.status_code})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
