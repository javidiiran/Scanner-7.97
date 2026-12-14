import unittest
from datetime import datetime, timezone, timedelta

from nexus.signal_archive import build_recommendation_events, merge_archive


class RecommendationArchiveTests(unittest.TestCase):
    def test_builds_first_seen_recommendation_with_live_proposal_price(self):
        ranked = {
            "generated_at": "2026-12-14T10:00:00+00:00",
            "selected_top_10": [
                {"symbol": "PF_XBTUSD", "direction": "bullish", "rank": 1},
                {"symbol": "PF_ETHUSD", "direction": "bearish", "rank": 2},
            ],
        }
        context = {"assets": {
            "PF_XBTUSD": {"last_price": 90000, "last_closed_price": 89900},
            "PF_ETHUSD": {"last_closed_price": 3000},
        }}
        events = build_recommendation_events(ranked, context)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["proposal_price"], 90000)
        self.assertEqual(events[0]["proposal_price_source"], "ticker_last")
        self.assertEqual(events[1]["proposal_price"], 3000)
        self.assertEqual(events[1]["proposal_price_source"], "last_closed_1h_fallback")

    def test_merge_deduplicates_by_tehran_day_symbol_and_direction(self):
        stamp = "2026-12-14T10:00:00+00:00"
        event = {"event_id": "2026-12-14:PF_XBTUSD:bullish", "proposed_at": stamp,
                 "symbol": "PF_XBTUSD", "direction": "bullish", "proposal_price": 90000}
        archive = merge_archive({"events": [event]}, [dict(event, proposal_price=91000)],
                                now=datetime(2026, 12, 14, 11, tzinfo=timezone.utc))
        self.assertEqual(len(archive["events"]), 1)
        self.assertEqual(archive["events"][0]["proposal_price"], 90000)

    def test_merge_expires_events_older_than_seven_days(self):
        now = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
        old = {"event_id": "old", "proposed_at": (now - timedelta(days=8)).isoformat()}
        fresh = {"event_id": "fresh", "proposed_at": (now - timedelta(days=2)).isoformat()}
        archive = merge_archive({"events": [old, fresh]}, [], now=now)
        self.assertEqual([x["event_id"] for x in archive["events"]], ["fresh"])


if __name__ == "__main__":
    unittest.main()
