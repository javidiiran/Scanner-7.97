"""Durable last-completed NEXUS engine results for independent Telegram reporting."""
from __future__ import annotations

import base64
import json
from typing import Any

import requests

API = "https://api.github.com"
LATEST_RESULTS_PATH = "data/latest_scan_results.json"


def save_latest_results(snapshot: dict[str, Any], token: str, repository: str) -> str:
    """Atomically replace the last-completed snapshot on main."""
    if not token or not repository:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required to persist latest scan results")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    url = f"{API}/repos/{repository}/contents/{LATEST_RESULTS_PATH}"
    current = requests.get(url, headers=headers, params={"ref": "main"}, timeout=25)
    sha = None
    if current.status_code == 200:
        sha = current.json().get("sha")
    elif current.status_code != 404:
        current.raise_for_status()
    serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(serialized) > 75 * 1024 * 1024:
        raise RuntimeError("Complete latest-cycle package exceeds the safe GitHub storage limit")
    body: dict[str, Any] = {
        "message": "Persist complete latest NEXUS cycle package including chart images",
        "content": base64.b64encode(serialized).decode("ascii"),
        "branch": "main",
    }
    if sha:
        body["sha"] = sha
    response = requests.put(url, headers=headers, json=body, timeout=45)
    response.raise_for_status()
    result = response.json()
    content_sha = (result.get("content") or {}).get("sha")
    if not content_sha:
        raise RuntimeError("GitHub did not confirm persistence of latest NEXUS results")
    return str(content_sha)
