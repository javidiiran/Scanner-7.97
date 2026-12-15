"""Run alternating NEXUS scan/completion cycles continuously inside a bounded Actions job."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

import requests

CYCLE_INTERVAL_SECONDS = 300
MAX_SESSION_SECONDS = 320 * 60


def next_cycle_delay(elapsed_seconds: float, interval_seconds: float = CYCLE_INTERVAL_SECONDS) -> float:
    return max(5.0, interval_seconds - elapsed_seconds)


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
        result = subprocess.run(
            [sys.executable, "main.py", "--output-dir", args.output_dir, "--cycle-mode", "auto"],
            check=False,
        )
        elapsed = time.monotonic() - started
        if result.returncode:
            print(
                f"NEXUS cycle #{cycle_number} failed with exit code {result.returncode}; "
                "persistent cycle state is authoritative, retrying on the next interval.",
                flush=True,
            )
        else:
            print(f"NEXUS cycle #{cycle_number} completed successfully in {elapsed:.1f}s.", flush=True)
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
