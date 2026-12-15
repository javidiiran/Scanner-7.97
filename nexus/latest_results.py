"""Durable, per-cycle NEXUS packages and an atomic latest-cycle pointer."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
from typing import Any

import requests

API = "https://api.github.com"
LATEST_RESULTS_PATH = "data/latest_scan_results.json"


def _headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _put_file(url: str, path: str, content: bytes, token: str,
              message: str) -> dict[str, Any]:
    body = {"message": message, "content": base64.b64encode(content).decode("ascii"),
            "branch": "main"}
    response = requests.put(url, headers=_headers(token), json=body, timeout=90)
    response.raise_for_status()
    saved = response.json().get("content") or {}
    if not saved.get("sha"):
        raise RuntimeError(f"GitHub did not confirm saving {path}")
    return saved


def save_latest_results(snapshot: dict[str, Any], token: str, repository: str) -> str:
    """Save immutable cycle assets first, then atomically move the latest pointer."""
    if not token or not repository:
        raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required to persist latest scan results")

    package = dict(snapshot)
    image_payloads = package.pop("chart_images", {}) or {}
    completed_at = str(package.get("completed_at") or "")
    cycle_id = f"{int(time.time())}-{hashlib.sha256((completed_at + uuid.uuid4().hex).encode()).hexdigest()[:10]}"
    base_path = f"data/latest_cycles/{cycle_id}"
    chart_files: dict[str, str] = {}

    for symbol, encoded in image_payloads.items():
        if not isinstance(encoded, str) or not encoded:
            raise RuntimeError(f"Invalid chart payload for {symbol}")
        try:
            image_bytes = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise RuntimeError(f"Invalid base64 chart payload for {symbol}") from exc
        safe_symbol = re.sub(r"[^A-Za-z0-9_.-]", "_", str(symbol))
        chart_path = f"{base_path}/charts/{safe_symbol}.png"
        chart_url = f"{API}/repos/{repository}/contents/{chart_path}"
        _put_file(chart_url, chart_path, image_bytes, token,
                  f"Archive NEXUS {cycle_id} chart {safe_symbol}")
        chart_files[str(symbol)] = chart_path

    package["schema_version"] = "nexus.latest-results.v2"
    package["cycle_id"] = cycle_id
    package["chart_files"] = chart_files
    package_path = f"{base_path}/snapshot.json"
    package_bytes = json.dumps(package, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    package_url = f"{API}/repos/{repository}/contents/{package_path}"
    package_saved = _put_file(package_url, package_path, package_bytes, token,
                              f"Archive complete NEXUS cycle {cycle_id}")
    package_download_url = package_saved.get("download_url")
    if not package_download_url:
        raise RuntimeError("GitHub did not return a download URL for the complete cycle package")

    pointer = {
        "schema_version": "nexus.latest-pointer.v1",
        "completed_at": completed_at,
        "cycle_id": cycle_id,
        "snapshot_path": package_path,
        "snapshot_download_url": package_download_url,
        "snapshot_sha": package_saved["sha"],
        "chart_count": len(chart_files),
    }
    pointer_bytes = json.dumps(pointer, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    pointer_url = f"{API}/repos/{repository}/contents/{LATEST_RESULTS_PATH}"
    current = requests.get(pointer_url, headers=_headers(token), params={"ref": "main"}, timeout=25)
    pointer_sha = None
    if current.status_code == 200:
        pointer_sha = current.json().get("sha")
    elif current.status_code != 404:
        current.raise_for_status()
    body = {"message": "Atomically point NEXUS reports to the latest complete cycle",
            "content": base64.b64encode(pointer_bytes).decode("ascii"), "branch": "main"}
    if pointer_sha:
        body["sha"] = pointer_sha
    response = requests.put(pointer_url, headers=_headers(token), json=body, timeout=45)
    response.raise_for_status()
    pointer_content = response.json().get("content") or {}
    if not pointer_content.get("sha"):
        raise RuntimeError("GitHub did not confirm publication of the latest-cycle pointer")
    return str(pointer_content["sha"])
