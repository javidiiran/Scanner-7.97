"""Keep all independent NEXUS engines running the current main-branch version."""
from __future__ import annotations

import os
import requests

API = "https://api.github.com"
ACTIVE_STATUSES = {"queued", "in_progress", "pending", "requested", "waiting"}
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


def _main_sha(repository: str, token: str) -> str:
    response = requests.get(
        f"{API}/repos/{repository}/commits/main",
        headers=_headers(token), timeout=25,
    )
    response.raise_for_status()
    sha = str(response.json().get("sha") or "")
    if not sha:
        raise RuntimeError("GitHub did not return the current main commit SHA.")
    return sha



def _same_code_version(repository: str, run_sha: str, current_sha: str, token: str) -> bool:
    """Treat data-only commits in either direction as the same runner version."""
    if run_sha == current_sha:
        return True
    for base_sha, head_sha in ((run_sha, current_sha), (current_sha, run_sha)):
        response = requests.get(
            f"{API}/repos/{repository}/compare/{base_sha}...{head_sha}",
            headers=_headers(token), params={"per_page": 100}, timeout=25,
        )
        if response.status_code != 200:
            continue
        payload = response.json()
        if payload.get("status") == "identical":
            return True
        files = payload.get("files") or []
        if files:
            non_runtime_prefixes = ("data/", "tests/", "docs/")
            non_runtime_files = {"nexus/engine_supervisor.py", ".github/workflows/nexus-guardian.yml"}
            return all(
                str(item.get("filename") or "").startswith(non_runtime_prefixes)
                or str(item.get("filename") or "") in non_runtime_files
                or str(item.get("filename") or "").startswith("README")
                for item in files
            )
    return False


def ensure_engine_workflow(
    repository: str, token: str, workflow: str, current_sha: str | None = None
) -> str:
    current_sha = current_sha or _main_sha(repository, token)
    url = f"{API}/repos/{repository}/actions/workflows/{workflow}/runs"
    response = requests.get(
        url, headers=_headers(token),
        params={"branch": "main", "per_page": 50}, timeout=25,
    )
    response.raise_for_status()
    runs = response.json().get("workflow_runs", [])
    active = [
        run for run in runs
        if run.get("head_branch") == "main"
        and run.get("status") in ACTIVE_STATUSES
    ]
    version_cache: dict[str, bool] = {}
    def same_version(run: dict) -> bool:
        sha = str(run.get("head_sha") or "")
        if sha not in version_cache:
            version_cache[sha] = _same_code_version(repository, sha, current_sha, token)
        return version_cache[sha]
    current_runs = [run for run in active if same_version(run)]
    stale_runs = [run for run in active if not same_version(run)]

    cancelled = []
    for run in stale_runs:
        run_id = run.get("id")
        if not run_id:
            continue
        cancel = requests.post(
            f"{API}/repos/{repository}/actions/runs/{run_id}/cancel",
            headers=_headers(token), timeout=25,
        )
        # A run can finish between listing and cancellation. In that case the
        # next supervisor pass will observe the final state and recover safely.
        if cancel.status_code not in (202, 409, 404):
            cancel.raise_for_status()
        cancelled.append(run.get("run_number"))

    if current_runs:
        newest = max(current_runs, key=lambda x: x.get("created_at") or "")
        state = newest.get("status")
        suffix = f"; cancelled stale runs {cancelled}" if cancelled else ""
        return (
            f"{workflow}: current main {state} run #{newest.get('run_number')}"
            f" ({current_sha[:8]}){suffix}"
        )

    # Engine 2 must never race ahead of the Engine 1 snapshot it consumes.
    # The guardian visits Engine 1 before Engine 2, so a newly dispatched
    # Engine 1 run is visible here and Engine 2 waits for its completion.
    if workflow == "nexus-engine2.yml":
        engine1_response = requests.get(
            f"{API}/repos/{repository}/actions/workflows/nexus-engine1.yml/runs",
            headers=_headers(token),
            params={"branch": "main", "per_page": 50},
            timeout=25,
        )
        engine1_response.raise_for_status()
        engine1_runs = engine1_response.json().get("workflow_runs", [])
        current_engine1_runs = [
            run for run in engine1_runs
            if run.get("head_branch") == "main"
            and run.get("status") in ACTIVE_STATUSES
            and same_version(run)
        ]
        if current_engine1_runs:
            newest = max(current_engine1_runs, key=lambda x: x.get("created_at") or "")
            return (
                "nexus-engine2.yml: waiting for current Engine 1 cycle "
                f"#{newest.get('run_number')} to publish its snapshot"
            )
        completed_engine1 = [
            run for run in engine1_runs
            if run.get("head_branch") == "main"
            and run.get("status") == "completed"
            and run.get("completed_at")
            and same_version(run)
        ]
        if not completed_engine1:
            return "nexus-engine2.yml: waiting for the first successful Engine 1 snapshot"
        latest_engine1 = max(completed_engine1, key=lambda x: x.get("completed_at") or "")
        if latest_engine1.get("conclusion") != "success":
            return (
                "nexus-engine2.yml: waiting because the latest Engine 1 cycle "
                f"#{latest_engine1.get('run_number')} did not succeed"
            )

    # Engine 1 publishes every 15 minutes; Engine 2 is dispatched after each
    # successful Engine 1 cycle. The guardian only repairs a missed dispatch.
    if workflow in {"nexus-engine1.yml", "nexus-engine2.yml"}:
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        recent_completed = []
        for run in runs:
            completed_at = run.get("completed_at")
            if run.get("head_branch") != "main" or run.get("status") != "completed" or not completed_at:
                continue
            stamp = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
            age = (now - stamp).total_seconds()
            if 0 <= age < 20 * 60:
                recent_completed.append((run, age))
        recent_completed = [(run, age) for run, age in recent_completed if same_version(run)]
        if recent_completed:
            latest, age = min(recent_completed, key=lambda item: item[1])
            return (
                f"{workflow}: last 15-minute cycle completed "
                f"{int(age)}s ago; waiting for its next scheduled cycle"
            )

    dispatch = requests.post(
        f"{API}/repos/{repository}/actions/workflows/{workflow}/dispatches",
        headers=_headers(token), json={"ref": "main"}, timeout=25,
    )
    if dispatch.status_code not in (201, 204):
        raise RuntimeError(
            f"Could not dispatch current {workflow}: "
            f"HTTP {dispatch.status_code} {dispatch.text[:400]}"
        )
    suffix = f"; cancelled stale runs {cancelled}" if cancelled else ""
    return f"{workflow}: dispatched current main {current_sha[:8]}{suffix}"


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repository:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required.")
    current_sha = _main_sha(repository, token)
    results = []
    for workflow in WORKFLOWS:
        try:
            results.append(ensure_engine_workflow(repository, token, workflow, current_sha))
        except Exception as exc:
            results.append(f"{workflow}: supervisor error {type(exc).__name__}: {exc}")
    for line in results:
        print(line, flush=True)
    return 0 if all("supervisor error" not in line for line in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
