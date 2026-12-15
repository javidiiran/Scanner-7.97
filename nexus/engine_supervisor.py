"""Restart any independent NEXUS engine workflow that is not queued or running."""
from __future__ import annotations

import os
import requests

API = "https://api.github.com"
WORKFLOWS = (
    "nexus-engine1.yml",
    "nexus-engine2.yml",
    "nexus-engine3.yml",
)


def _headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def ensure_engine_workflow(repository: str, token: str, workflow: str) -> str:
    url = f"{API}/repos/{repository}/actions/workflows/{workflow}/runs"
    response = requests.get(
        url, headers=_headers(token),
        params={"branch": "main", "per_page": 20}, timeout=25,
    )
    response.raise_for_status()
    runs = response.json().get("workflow_runs", [])
    active = [
        run for run in runs
        if run.get("head_branch") == "main"
        and run.get("status") in ("queued", "in_progress", "pending", "requested", "waiting")
    ]
    if active:
        newest = max(active, key=lambda x: x.get("created_at") or "")
        return f"{workflow}: active/queued run #{newest.get('run_number')}"
    dispatch = requests.post(
        f"{API}/repos/{repository}/actions/workflows/{workflow}/dispatches",
        headers=_headers(token), json={"ref": "main"}, timeout=25,
    )
    if dispatch.status_code not in (201, 204):
        raise RuntimeError(
            f"Could not restart {workflow}: HTTP {dispatch.status_code} {dispatch.text[:400]}"
        )
    return f"{workflow}: dispatched a replacement runner"


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repository:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required.")
    results = []
    for workflow in WORKFLOWS:
        try:
            results.append(ensure_engine_workflow(repository, token, workflow))
        except Exception as exc:
            results.append(f"{workflow}: supervisor error {type(exc).__name__}: {exc}")
    for line in results:
        print(line, flush=True)
    return 0 if all("supervisor error" not in line for line in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
