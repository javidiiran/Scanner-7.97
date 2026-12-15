"""Run alternating NEXUS scan/completion cycles continuously inside a bounded Actions job."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

import requests

CYCLE_INTERVAL_SECONDS = 300
MAX_SESSION_SECONDS = 300 * 60
CYCLE_TIMEOUT_SECONDS = 2400


def next_cycle_delay(elapsed_seconds: float, interval_seconds: float = CYCLE_INTERVAL_SECONDS) -> float:
    return max(5.0, interval_seconds - elapsed_seconds)


def cycle_command(output_dir: str) -> list[str]:
    # Every continuous cycle must rebuild Engine 1 and reselect the top ten in Engine 2.
    return [sys.executable, "main.py", "--output-dir", output_dir, "--cycle-mode", "scan"]


def dispatch_successor(token: str, repository: str) -> bool:
    """Queue the next continuous session before the hosted runner time limit."""
    if not token or not repository:
        print("Cannot renew NEXUS session: GitHub token or repository is missing.", flush=True)
        return False
    response = requests.post(
        f"https://api.github.com/repos/{repository}/actions/workflows/nexus-futures.yml/dispatches",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"ref": "main", "inputs": {"run_market_snapshot": "true", "continuous": "true"}},
        timeout=20,
    )
    if response.status_code != 204:
        print(f"Continuous session renewal failed: HTTP {response.status_code} {response.text[:400]}", flush=True)
        return False
    print("Next continuous NEXUS session queued successfully.", flush=True)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Continuous NEXUS FUTURES cycle runner")
    parser.add_argument("--output-dir", default="output")
    args = parser.parse_args()
    cycle_number = 0
    session_started = time.monotonic()
    while True:
        cycle_number += 1
        started = time.monotonic()
        print(f"Starting continuous NEXUS cycle #{cycle_number}.", flush=True)
        try:
            result = subprocess.run(
                cycle_command(args.output_dir),
                check=False,
                timeout=CYCLE_TIMEOUT_SECONDS,
            )
            return_code = result.returncode
        except subprocess.TimeoutExpired:
            return_code = 124
            print(
                f"NEXUS cycle #{cycle_number} exceeded {CYCLE_TIMEOUT_SECONDS}s and was stopped; "
                "a fresh full scan will be attempted next cycle.",
                flush=True,
            )
        elapsed = time.monotonic() - started
        if return_code:
            print(
                f"NEXUS full-scan cycle #{cycle_number} failed with exit code {return_code}; "
                "retrying a fresh market scan on the next interval.",
                flush=True,
            )
        else:
            print(f"NEXUS full-scan cycle #{cycle_number} completed successfully in {elapsed:.1f}s.", flush=True)
        session_elapsed = time.monotonic() - session_started
        if session_elapsed >= MAX_SESSION_SECONDS:
            token = os.environ.get("GITHUB_TOKEN", "")
            repository = os.environ.get("GITHUB_REPOSITORY", "")
            if dispatch_successor(token, repository):
                return 0
            print("Will retry session renewal after the next cycle.", flush=True)
        delay = next_cycle_delay(elapsed)
        print(f"Next cycle starts in approximately {delay:.0f}s.", flush=True)
        time.sleep(delay)


if __name__ == "__main__":
    raise SystemExit(main())
