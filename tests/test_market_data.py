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


if __name__ == "__main__":
    unittest.main()
