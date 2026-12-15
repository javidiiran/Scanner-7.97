"""Run alternating NEXUS scan/completion cycles continuously inside a bounded Actions job."""
from __future__ import annotations

import argparse
import subprocess
import sys
import time

CYCLE_INTERVAL_SECONDS = 300


def next_cycle_delay(elapsed_seconds: float, interval_seconds: float = CYCLE_INTERVAL_SECONDS) -> float:
    return max(5.0, interval_seconds - elapsed_seconds)


def main() -> int:
    parser = argparse.ArgumentParser(description="Continuous NEXUS FUTURES cycle runner")
    parser.add_argument("--output-dir", default="output")
    args = parser.parse_args()
    cycle_number = 0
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
        delay = next_cycle_delay(elapsed)
        print(f"Next cycle starts in approximately {delay:.0f}s.", flush=True)
        time.sleep(delay)


if __name__ == "__main__":
    raise SystemExit(main())
