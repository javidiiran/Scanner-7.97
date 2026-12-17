"""Kraken Futures public market data access."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import time
from typing import Any
import requests

REST_BASE = "https://futures.kraken.com/derivatives/api/v3"
CHARTS_BASE = "https://futures.kraken.com/api/charts/v1"


class KrakenPublicClient:
    def __init__(self, timeout: int = 18, workers: int = 8, session: requests.Session | None = None):
        self.timeout, self.workers = timeout, workers
        self.session = session or requests.Session()
        self.session.headers.update({"Accept":"application/json","User-Agent":"NEXUS-FUTURES/2.0"})

    def _get(self,url: str,params: dict | None=None)->dict[str,Any]:
        """GET Kraken data with bounded retries for rate limits and transient failures."""
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response=self.session.get(url,params=params,timeout=self.timeout)
                if response.status_code == 429 or response.status_code >= 500:
                    response.raise_for_status()
                response.raise_for_status()
                payload=response.json()
                if not isinstance(payload,dict):
                    raise ValueError(f"Unexpected Kraken response from {url}")
                if payload.get("result")=="error" or payload.get("error"):
                    raise RuntimeError(f"Kraken API error: {payload.get('error',payload)}")
                return payload
            except (requests.RequestException, ValueError, TypeError, RuntimeError) as exc:
                last_error=exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Kraken request failed after 3 attempts: {last_error}") from last_error

    def get_perpetual_tickers(self)->list[dict[str,Any]]:
        payload=self._get(f"{REST_BASE}/tickers")
        # Kraken exposes isUnderlyingMarketClosed only for TradFi-linked
        # markets. Its presence identifies equity/index/FX-style contracts,
        # even while the underlying market is open; keep this scanner crypto-only.
        return [x for x in payload.get("tickers",[])
                if str(x.get("symbol","")).upper().startswith("PF_")
                and x.get("tag")=="perpetual" and not x.get("suspended",False)
                and "isUnderlyingMarketClosed" not in x]

    def get_candles(self,symbol: str,resolution: str,lookback_hours: int)->list[dict[str,Any]]:
        """Fetch complete requested history, paging long daily windows into safe chunks."""
        now=int(datetime.now(timezone.utc).timestamp())
        seconds_per_bar={
            "1m":60,"5m":300,"15m":900,"30m":1800,
            "1h":3600,"4h":14400,"12h":43200,"1d":86400,"1w":604800,
        }
        interval=seconds_per_bar.get(resolution)
        if interval is None:
            raise ValueError(f"Unsupported Kraken candle resolution: {resolution}")
        start=now-max(1,int(lookback_hours))*3600
        # Kraken Futures chart responses can be truncated on long daily windows.
        # Keep each daily request below 90 bars and other requests below 600 bars.
        chunk_bars=90 if resolution=="1d" else 600
        chunk_seconds=chunk_bars*interval
        candles=[]
        cursor=start
        while cursor < now:
            end=min(now,cursor+chunk_seconds)
            payload=self._get(
                f"{CHARTS_BASE}/trade/{symbol}/{resolution}",
                {"from":cursor,"to":end},
            )
            batch=payload.get("candles",[])
            if not isinstance(batch,list):
                raise ValueError(f"Malformed candles for {symbol} {resolution}")
            candles.extend(batch)
            cursor=end+1
        # Deduplicate inclusive chunk boundaries and return chronological candles.
        unique={}
        for candle in candles:
            try:
                stamp=int(float(candle.get("time")))
            except (TypeError,ValueError):
                continue
            unique[stamp]=candle
        return [unique[key] for key in sorted(unique)]

    def _many(self,symbols:list[str],resolution:str,lookback_hours:int)->tuple[dict[str,list[dict]],list[str]]:
        result,failures={},[]
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            jobs={pool.submit(self.get_candles,s,resolution,lookback_hours):s for s in symbols}
            for job in as_completed(jobs):
                symbol=jobs[job]
                try: result[symbol]=job.result()
                except Exception: failures.append(symbol)
        return result,sorted(failures)

    def get_many_sequential(
        self, symbols: list[str], lookbacks: dict[str, int], spacing_seconds: float = 5.0,
    ) -> tuple[dict[str, dict[str, list[dict]]], dict[str, list[str]]]:
        """Fetch each unique asset's timeframes serially with spaced asset starts."""
        results: dict[str, dict[str, list[dict]]] = {tf: {} for tf in lookbacks}
        failures: dict[str, set[str]] = {tf: set() for tf in lookbacks}
        unique_symbols = list(dict.fromkeys(str(symbol) for symbol in symbols if symbol))
        timeframe_workers = max(1, min(len(lookbacks), 4))
        for index, symbol in enumerate(unique_symbols):
            if index and spacing_seconds > 0:
                time.sleep(float(spacing_seconds))
            # Fetch one asset's timeframe set concurrently, but do not begin
            # the next asset until this bounded group finishes. This preserves
            # the five-second inter-asset throttle while avoiding five serial
            # network round trips per candidate on every Engine 3 refresh.
            with ThreadPoolExecutor(max_workers=timeframe_workers) as pool:
                futures = {
                    pool.submit(self.get_candles, symbol, resolution, int(lookback_hours)): resolution
                    for resolution, lookback_hours in lookbacks.items()
                }
                for future in as_completed(futures):
                    resolution = futures[future]
                    try:
                        results[resolution][symbol] = future.result()
                    except Exception:
                        failures[resolution].add(symbol)
        return results, {tf: sorted(values) for tf, values in failures.items()}
    def get_many_1h(self,symbols:list[str],lookback_hours:int=240):
        return self._many(symbols,"1h",lookback_hours)

    def get_many_4h(self,symbols:list[str],lookback_hours:int=1440):
        return self._many(symbols,"4h",lookback_hours)

    def get_many_1d(self,symbols:list[str],lookback_days:int=60):
        return self._many(symbols,"1d",lookback_days*24)

    def get_many_30m(self,symbols:list[str],lookback_hours:int=120):
        return self._many(symbols,"30m",lookback_hours)

    def get_many_15m(self,symbols:list[str],lookback_hours:int=60):
        return self._many(symbols,"15m",lookback_hours)

    def get_many_5m(self,symbols:list[str],lookback_hours:int=72):
        return self._many(symbols,"5m",lookback_hours)

    def get_many_1m(self,symbols:list[str],lookback_hours:int=24):
        return self._many(symbols,"1m",lookback_hours)
