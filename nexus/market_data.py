"""Public Kraken Futures market-data client for NEXUS."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any
import requests


REST_BASE = "https://futures.kraken.com/derivatives/api/v3"
CHARTS_BASE = "https://futures.kraken.com/api/charts/v1"


class KrakenPublicClient:
    def __init__(self, timeout: int = 15, workers: int = 8, session: requests.Session | None = None):
        self.timeout = timeout
        self.workers = workers
        self.session = session or requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": "NEXUS-FUTURES/1.0"})

    def _get(self, url: str, params: dict | None = None) -> dict[str, Any]:
        response = self.session.get(url, params=params, timeout=self.timeout)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError(f"Unexpected Kraken response from {url}")
        if payload.get("result") == "error" or payload.get("error"):
            raise RuntimeError(f"Kraken API error: {payload.get('error', payload)}")
        return payload

    def get_perpetual_tickers(self) -> list[dict[str, Any]]:
        payload = self._get(f"{REST_BASE}/tickers")
        tickers = payload.get("tickers", [])
        return [
            item for item in tickers
            if str(item.get("symbol", "")).upper().startswith("PF_")
            and item.get("tag") == "perpetual"
            and not item.get("suspended", False)
        ]

    def get_candles(self, symbol: str, resolution: str, lookback_hours: int) -> list[dict[str, Any]]:
        now = int(datetime.now(timezone.utc).timestamp())
        start = now - lookback_hours * 3600
        url = f"{CHARTS_BASE}/trade/{symbol}/{resolution}"
        payload = self._get(url, params={"from": start, "to": now})
        candles = payload.get("candles", [])
        if not isinstance(candles, list):
            raise ValueError(f"Malformed candles for {symbol} {resolution}")
        return candles

    def get_many_1h(self, symbols: list[str], lookback_hours: int = 80) -> tuple[dict[str, list[dict]], list[str]]:
        results: dict[str, list[dict]] = {}
        failures: list[str] = []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(self.get_candles, symbol, "1h", lookback_hours): symbol for symbol in symbols}
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    results[symbol] = future.result()
                except Exception:
                    failures.append(symbol)
        return results, sorted(failures)
