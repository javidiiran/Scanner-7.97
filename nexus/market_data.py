"""Kraken Futures public market data access."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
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
        response=self.session.get(url,params=params,timeout=self.timeout)
        response.raise_for_status()
        payload=response.json()
        if not isinstance(payload,dict):
            raise ValueError(f"Unexpected Kraken response from {url}")
        if payload.get("result")=="error" or payload.get("error"):
            raise RuntimeError(f"Kraken API error: {payload.get('error',payload)}")
        return payload

    def get_perpetual_tickers(self)->list[dict[str,Any]]:
        payload=self._get(f"{REST_BASE}/tickers")
        return [x for x in payload.get("tickers",[])
                if str(x.get("symbol","")).upper().startswith("PF_")
                and x.get("tag")=="perpetual" and not x.get("suspended",False)]

    def get_candles(self,symbol: str,resolution: str,lookback_hours: int)->list[dict[str,Any]]:
        now=int(datetime.now(timezone.utc).timestamp())
        payload=self._get(f"{CHARTS_BASE}/trade/{symbol}/{resolution}",
                          {"from":now-lookback_hours*3600,"to":now})
        candles=payload.get("candles",[])
        if not isinstance(candles,list):
            raise ValueError(f"Malformed candles for {symbol} {resolution}")
        return candles

    def _many(self,symbols:list[str],resolution:str,lookback_hours:int)->tuple[dict[str,list[dict]],list[str]]:
        result,failures={},[]
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            jobs={pool.submit(self.get_candles,s,resolution,lookback_hours):s for s in symbols}
            for job in as_completed(jobs):
                symbol=jobs[job]
                try: result[symbol]=job.result()
                except Exception: failures.append(symbol)
        return result,sorted(failures)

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
