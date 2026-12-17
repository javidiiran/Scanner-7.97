import unittest
from unittest.mock import patch

import requests

from nexus.market_data import KrakenPublicClient


class FakeResponse:
    def __init__(self, status=200):
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return {"result": "success", "candles": []}


class FakeSession:
    def __init__(self, statuses=None):
        self.headers = {}
        self.statuses = list(statuses or [])
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        status = self.statuses.pop(0) if self.statuses else 200
        return FakeResponse(status)


class KrakenHistoryFetchTests(unittest.TestCase):
    def test_perpetual_universe_excludes_tradfi_underlying_markets(self):
        client = KrakenPublicClient(session=FakeSession())
        client._get = lambda url, params=None: {
            "tickers": [
                {"symbol": "PF_XBTUSD", "tag": "perpetual", "suspended": False},
                {"symbol": "PF_SOXSUSD", "tag": "perpetual", "suspended": False,
                 "isUnderlyingMarketClosed": False},
                {"symbol": "PF_AAPLXUSD", "tag": "perpetual", "suspended": False,
                 "isUnderlyingMarketClosed": True},
                {"symbol": "PI_XBTUSD", "tag": "perpetual", "suspended": False},
                {"symbol": "PF_ETHUSD", "tag": "month", "suspended": False},
            ],
        }
        symbols = [item["symbol"] for item in client.get_perpetual_tickers()]
        self.assertEqual(symbols, ["PF_XBTUSD"])

    def test_daily_history_longer_than_one_hundred_days_is_paged(self):
        session = FakeSession()
        client = KrakenPublicClient(session=session)
        client.get_candles("PF_XBTUSD", "1d", lookback_hours=7200)
        self.assertEqual(len(session.calls), 4)

    def test_intraday_history_over_six_hundred_bars_is_paged(self):
        session = FakeSession()
        client = KrakenPublicClient(session=session)
        client.get_candles("PF_XBTUSD", "5m", lookback_hours=72)
        self.assertEqual(len(session.calls), 2)

    def test_transient_rate_limit_is_retried(self):
        session = FakeSession(statuses=[429, 200])
        client = KrakenPublicClient(session=session)
        with patch("nexus.market_data.time.sleep"):
            result = client._get("https://example.test", {})
        self.assertEqual(result["result"], "success")
        self.assertEqual(len(session.calls), 2)

    def test_engine3_sequential_fetch_spaces_unique_assets_and_reuses_duplicate_symbols(self):
        session = FakeSession()
        client = KrakenPublicClient(session=session)
        with patch("nexus.market_data.time.sleep") as sleep:
            results, failures = client.get_many_sequential(
                ["PF_AUSD", "PF_BUSD", "PF_AUSD"],
                {"1h": 1, "15m": 1},
                spacing_seconds=5.0,
            )
        self.assertEqual(set(results["1h"]), {"PF_AUSD", "PF_BUSD"})
        self.assertEqual(set(results["15m"]), {"PF_AUSD", "PF_BUSD"})
        self.assertEqual(failures, {"1h": [], "15m": []})
        self.assertEqual(sleep.call_count, 1)
        sleep.assert_called_once_with(5.0)
        requested = [call["url"].split("/trade/")[1].split("/")[0] for call in session.calls]
        self.assertCountEqual(requested, ["PF_AUSD", "PF_AUSD", "PF_BUSD", "PF_BUSD"])


if __name__ == "__main__":
    unittest.main()
