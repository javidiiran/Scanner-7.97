from __future__ import annotations

import base64
import gzip
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

API = "https://api.github.com"
REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GITHUB_TOKEN"]
TESTED_SHA = os.environ["TESTED_SHA"]
TEST_RUN_ID = os.environ["TEST_RUN_ID"]
HEADERS = {
    "Accept": "application/vnd.github+json",
    "Authorization": f"Bearer {TOKEN}",
    "X-GitHub-Api-Version": "2022-11-28",
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def get_json(url: str, **kwargs):
    response = SESSION.get(url, timeout=40, **kwargs)
    response.raise_for_status()
    return response.json()


def parse_time(value: str | None) -> datetime:
    if not value:
        raise ValueError("Missing UTC timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def age_seconds(value: str | None) -> float:
    return (datetime.now(timezone.utc) - parse_time(value)).total_seconds()


# Separate GitHub runners can have small UTC clock offsets. Snapshot provenance
# must match exactly; freshness allows up to ten minutes of future clock skew.
CLOCK_SKEW_TOLERANCE_SECONDS = 10 * 60


def within_age(value: str | None, max_age_seconds: int) -> bool:
    age = age_seconds(value)
    return -CLOCK_SKEW_TOLERANCE_SECONDS <= age <= max_age_seconds


def read_repo_json(path: str):
    payload = get_json(f"{API}/repos/{REPO}/contents/{path}", params={"ref": "main"})
    encoded = "".join(str(payload.get("content") or "").split())
    if not encoded:
        # GitHub's Contents API omits inline content for files larger than 1 MB.
        blob_sha = payload.get("sha")
        if not blob_sha:
            raise RuntimeError(f"GitHub returned no inline content or blob SHA for {path}")
        blob = get_json(f"{API}/repos/{REPO}/git/blobs/{blob_sha}")
        encoded = "".join(str(blob.get("content") or "").split())
    if not encoded:
        raise RuntimeError(f"GitHub returned no content for {path}")
    value = json.loads(base64.b64decode(encoded).decode("utf-8"))
    if isinstance(value, dict) and value.get("_nexus_storage_encoding") == "gzip+base64":
        packed = base64.b64decode(value.get("data") or "", validate=True)
        value = json.loads(gzip.decompress(packed).decode("utf-8"))
    return value


def runtime_tree(commit_sha: str) -> dict[str, str]:
    payload = get_json(f"{API}/repos/{REPO}/git/trees/{commit_sha}", params={"recursive": "1"})
    if payload.get("truncated") or not isinstance(payload.get("tree"), list) or not payload.get("tree"):
        raise RuntimeError(f"Git tree for {commit_sha[:8]} is missing, empty, or truncated; cannot verify runtime source.")
    non_runtime_prefixes = ("data/", "tests/", "docs/", "README")
    non_runtime_files = {
        "scripts/verify_master_ready.py",
        "nexus/engine_supervisor.py",
        ".github/workflows/nexus-guardian.yml",
        ".github/workflows/nexus-master-package.yml",
        ".github/workflows/nexus-futures.yml",
    }
    return {
        str(item.get("path")): str(item.get("sha"))
        for item in payload.get("tree", [])
        if item.get("type") == "blob"
        and item.get("path")
        and not str(item.get("path")).startswith(non_runtime_prefixes)
        and str(item.get("path")) not in non_runtime_files
    }


def compare_runtime_version(source_sha: str, main_sha: str) -> None:
    if source_sha == main_sha:
        return
    if runtime_tree(source_sha) != runtime_tree(main_sha):
        raise RuntimeError(
            f"Runtime source changed after the successful regression run: "
            f"{source_sha[:8]} -> {main_sha[:8]}. A new full test run is required."
        )


def latest_run(runs: list[dict], workflow_name: str) -> dict:
    matches = [
        item for item in runs
        if item.get("name") == workflow_name and item.get("head_branch") == "main"
    ]
    if not matches:
        raise RuntimeError(f"No main-branch workflow run found for {workflow_name}")
    return max(matches, key=lambda item: item.get("created_at") or "")


def verify_once() -> dict:
    test_run = get_json(f"{API}/repos/{REPO}/actions/runs/{TEST_RUN_ID}")
    if test_run.get("conclusion") != "success" or test_run.get("event") == "schedule":
        raise RuntimeError("The packaging trigger is not a successful push/manual regression run.")

    main_commit = get_json(f"{API}/repos/{REPO}/commits/main")
    main_sha = str(main_commit.get("sha") or "")
    compare_runtime_version(TESTED_SHA, main_sha)

    run_payload = get_json(
        f"{API}/repos/{REPO}/actions/runs",
        params={"branch": "main", "per_page": 100},
    )
    runs = run_payload.get("workflow_runs") or []

    # Engine 1 and Engine 3 are long-lived continuous processes. Their run
    # creation times do not describe the 10-minute market refresh cadence.
    engine1_runs = [
        item for item in runs
        if item.get("name") == "NEXUS Engine 1 - Market Intelligence"
        and item.get("head_branch") == "main"
    ]
    active_engine1_runs = [item for item in engine1_runs if item.get("status") == "in_progress"]
    successful_engine1_runs = [
        item for item in engine1_runs
        if item.get("status") == "completed" and item.get("conclusion") == "success"
    ]
    engine1_pool = active_engine1_runs or successful_engine1_runs
    if not engine1_pool:
        raise RuntimeError("Engine 1 has no active continuous producer or recent successful session.")
    engine1_run = max(engine1_pool, key=lambda item: item.get("created_at") or "")

    engine2_runs = [
        item for item in runs
        if item.get("name") == "NEXUS Engine 2 - BTC Regime and Candidate Selection"
        and item.get("head_branch") == "main"
        and item.get("status") == "completed"
        and item.get("conclusion") == "success"
    ]
    if not engine2_runs:
        raise RuntimeError("Engine 2 has no successful candidate-selection run.")
    engine2_run = max(engine2_runs, key=lambda item: item.get("created_at") or "")

    engine3_runs = [
        item for item in runs
        if item.get("name") == "NEXUS Engine 3 - Automatic Entry Signals"
        and item.get("head_branch") == "main"
        and item.get("status") == "in_progress"
    ]
    if not engine3_runs:
        raise RuntimeError("Engine 3 has no active continuous monitor.")
    engine3_run = max(engine3_runs, key=lambda item: item.get("created_at") or "")
    engine3_uptime = age_seconds(engine3_run.get("created_at"))
    if engine3_uptime < 11 * 60:
        raise RuntimeError("Engine 3 has not yet completed a full 10-minute Engine 1 refresh interval.")
    if engine3_uptime > 340 * 60:
        raise RuntimeError("Engine 3 continuous monitor exceeded its configured session window.")

    engine3_started_at = parse_time(engine3_run.get("created_at"))

    # Verify the actual published Engine 1 snapshots, not the start time of its
    # long-lived workflow. Engine 1 is expected to refresh every ten minutes
    # while the same Engine 3 monitor remains active.
    refresh_commits = get_json(
        f"{API}/repos/{REPO}/commits",
        params={"path": "data/engine1_latest.json", "per_page": 2},
    )
    if not isinstance(refresh_commits, list) or len(refresh_commits) < 2:
        raise RuntimeError("At least two Engine 1 snapshot commits are required to verify the refresh interval.")
    latest_refresh_at = parse_time(
        (refresh_commits[0].get("commit") or {}).get("committer", {}).get("date")
    )
    previous_refresh_at = parse_time(
        (refresh_commits[1].get("commit") or {}).get("committer", {}).get("date")
    )
    engine1_refresh_interval = (latest_refresh_at - previous_refresh_at).total_seconds()
    if latest_refresh_at < engine3_started_at:
        raise RuntimeError("Engine 1 has not published a market snapshot during the active Engine 3 session.")
    if not 8 * 60 <= engine1_refresh_interval <= 14 * 60:
        raise RuntimeError(
            f"Engine 1 snapshot refresh interval is {int(engine1_refresh_interval)}s, "
            "outside the accepted 8-14 minute window."
        )

    engine2_started_at = parse_time(engine2_run.get("created_at"))
    if engine2_started_at < latest_refresh_at:
        raise RuntimeError("Engine 2 run predates the latest verified Engine 1 snapshot.")

    if engine1_run.get("status") not in ("in_progress", "completed"):
        raise RuntimeError("Engine 1 continuous producer is not active or successfully completed.")
    if engine1_run.get("status") == "completed" and engine1_run.get("conclusion") != "success":
        raise RuntimeError("Engine 1 latest completed session did not succeed.")
    if not within_age(engine1_run.get("created_at"), 340 * 60 + 20 * 60):
        raise RuntimeError("Engine 1 continuous session is too old.")
    if engine2_run.get("status") != "completed" or engine2_run.get("conclusion") != "success":
        raise RuntimeError("Engine 2 latest successful selection run is not complete.")
    if not within_age(engine2_run.get("updated_at"), 20 * 60):
        raise RuntimeError("Engine 2 has no successful cycle within the last 20 minutes.")
    compare_runtime_version(str(engine1_run.get("head_sha") or ""), main_sha)
    compare_runtime_version(str(engine2_run.get("head_sha") or ""), main_sha)
    compare_runtime_version(str(engine3_run.get("head_sha") or ""), main_sha)

    engine1 = read_repo_json("data/engine1_latest.json")
    engine2 = read_repo_json("data/engine2_candidates.json")
    engine3 = read_repo_json("data/engine3_status.json")

    engine1_at = engine1.get("generated_at")
    engine2_at = engine2.get("generated_at")
    engine3_at = engine3.get("checked_at")
    if not within_age(engine1_at, 15 * 60):
        raise RuntimeError("Engine 1 market snapshot is stale.")
    if parse_time(engine1_at) < engine3_started_at:
        raise RuntimeError("The latest Engine 1 market snapshot predates the active Engine 3 session.")
    if not within_age(engine2_at, 15 * 60):
        raise RuntimeError("Engine 2 candidate snapshot is stale.")
    if not within_age(engine3_at, 4 * 60):
        raise RuntimeError("Engine 3 entry-plan snapshot is stale.")
    if engine2.get("source_engine1_fresh") is not True:
        raise RuntimeError("Engine 2 did not confirm a fresh Engine 1 source snapshot.")
    if engine2.get("source_engine1_generated_at") != engine1_at:
        raise RuntimeError("Engine 2 is not built from the exact latest Engine 1 snapshot.")

    candidates = engine2.get("selected_top_20") or []
    if len(candidates) > 20 or engine2.get("selected_count") != len(candidates):
        raise RuntimeError("Engine 2 does not contain one canonical list of at most 20 candidates.")
    candidate_ids = [str(item.get("candidate_id") or "") for item in candidates]
    symbols = [str(item.get("symbol") or "").upper() for item in candidates]
    if any(not value for value in candidate_ids + symbols):
        raise RuntimeError("An Engine 2 candidate is missing its stable ID or symbol.")
    # Duplicate symbols are explicitly allowed in candidate lists. Each
    # source_key/direction row has its own candidate_id; only IDs must be unique.
    if len(candidate_ids) != len(set(candidate_ids)):
        raise RuntimeError("Engine 2 contains duplicate candidate row IDs.")

    gate = engine2.get("btc_gate") or {}
    # Engine 2 uses BTC daily direction/stage for new admissions. BTC 1H/4H
    # are context only; each candidate's own 1H direction is confirmed by 4H.
    if gate.get("timeframe") != "1d":
        raise RuntimeError("The Engine 2 direction gate is not based on BTC daily direction and stage.")
    daily_direction = engine2.get("btc_daily_direction")
    if gate.get("active"):
        direction = gate.get("direction")
        if direction not in ("bullish", "bearish") or daily_direction != direction:
            raise RuntimeError("Active Engine 2 gate does not match the BTC daily direction.")
        if any(item.get("direction") != direction for item in candidates):
            raise RuntimeError("An Engine 2 candidate conflicts with the permitted BTC daily direction.")
    elif candidates:
        if daily_direction not in ("bullish", "bearish") or any(
            item.get("direction") != daily_direction for item in candidates
        ):
            raise RuntimeError("Engine 2 retained candidates after the BTC daily direction changed or became unavailable.")
        if int(engine2.get("newly_selected_count") or 0) != 0:
            raise RuntimeError("Engine 2 admitted new candidates while the BTC daily selection gate was closed.")

    if engine3.get("source_engine2_generated_at") != engine2_at:
        raise RuntimeError("Engine 3 has not consumed the exact latest Engine 2 snapshot.")
    if engine3.get("source_engine1_generated_at") != engine2.get("source_engine1_generated_at"):
        raise RuntimeError("Engine 3 and Engine 2 do not share the exact Engine 1 source snapshot.")
    plans = engine3.get("plans") or []
    if engine3.get("candidate_count") != len(candidates) or len(plans) != len(candidates):
        raise RuntimeError("Engine 3 has not prepared an entry plan for every persisted Engine 2 candidate.")
    identity = lambda values: [
        (str(item.get("candidate_id") or ""), str(item.get("symbol") or "").upper(),
         str(item.get("direction") or ""))
        for item in values
    ]
    if identity(candidates) != identity(plans):
        raise RuntimeError("Engine 3 candidate IDs, symbols, directions, or order differ from Engine 2.")

    return {
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "repository": REPO,
        "tested_commit": TESTED_SHA,
        "main_commit": main_sha,
        "test_run_id": TEST_RUN_ID,
        "engine1_run_id": engine1_run.get("id"),
        "engine2_run_id": engine2_run.get("id"),
        "engine3_active_run_id": engine3_run.get("id"),
        "engine3_uptime_seconds": int(engine3_uptime),
        "engine1_refreshed_during_engine3_session": True,
        "engine1_refresh_interval_seconds": int(engine1_refresh_interval),
        "engine2_started_after_engine1_cycle_started": True,
        "engine1_generated_at": engine1_at,
        "engine2_generated_at": engine2_at,
        "engine3_checked_at": engine3_at,
        "btc_gate": gate,
        "candidate_count": len(candidates),
        "entry_plan_count": len(plans),
        "candidate_identity_and_order_match": True,
        "signal_count_in_latest_cycle": engine3.get("signal_count", 0),
    }

def main() -> int:
    last_error = None
    # Engine 3 refreshes continuously, while the verifier also waits to observe
    # one complete 10-minute Engine 1 refresh interval after the active monitor starts.
    # Allow for the next scheduled 10-minute boundary plus GitHub queue delays.
    for attempt in range(60):
        try:
            result = verify_once()
            rendered = json.dumps(result, ensure_ascii=False, indent=2)
            with open("MASTER_VERIFICATION.txt", "w", encoding="utf-8") as handle:
                handle.write("NEXUS FUTURES MASTER READINESS VERIFICATION\n\n")
                handle.write(rendered + "\n")
            print(rendered)
            return 0
        except Exception as exc:
            last_error = exc
            print(f"Readiness attempt {attempt + 1}/60: {type(exc).__name__}: {exc}", flush=True)
            if attempt < 59:
                time.sleep(30)
    print(f"MASTER PACKAGE BLOCKED: {type(last_error).__name__}: {last_error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
