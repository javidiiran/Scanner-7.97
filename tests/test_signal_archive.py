import unittest
from datetime import datetime, timezone, timedelta

from nexus.signal_archive import build_recommendation_events, merge_archive


class RecommendationArchiveTests(unittest.TestCase):
    def test_builds_four_field_recommendation_with_live_proposal_price(self):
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
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0], {
            "symbol": "PF_XBTUSD", "direction": "bullish",
            "proposal_price": 90000.0, "proposed_at": "2026-12-14T10:00:00+00:00",
        })
        self.assertEqual(set(events[0]), {"symbol", "direction", "proposal_price", "proposed_at"})

    def test_repeated_scans_within_30_minutes_are_one_entry_episode(self):
        first = {"symbol": "PF_XBTUSD", "direction": "bullish", "proposal_price": 90000,
                 "proposed_at": "2026-12-14T10:00:00+00:00"}
        second = dict(first, proposal_price=91000, proposed_at="2026-12-14T10:05:00+00:00")
        archive = merge_archive({"events": [first, second]}, [])
        self.assertEqual(len(archive["events"]), 1)
        self.assertEqual(archive["events"][0]["proposal_price"], 90000)
        self.assertEqual(set(archive["events"][0]), {"symbol", "direction", "proposal_price", "proposed_at"})

    def test_reentry_after_30_minutes_and_direction_reversal_are_new_events(self):
        first = {"symbol": "PF_XBTUSD", "direction": "bullish", "proposal_price": 90000,
                 "proposed_at": "2026-12-14T10:00:00+00:00"}
        reentry = dict(first, proposal_price=91000, proposed_at="2026-12-14T10:31:00+00:00")
        reversal = dict(first, direction="bearish", proposal_price=90500,
                        proposed_at="2026-12-14T10:32:00+00:00")
        archive = merge_archive({"events": [first]}, [reentry, reversal])
        self.assertEqual(len(archive["events"]), 3)

    def test_same_active_symbol_is_not_archived_again_each_scan(self):
        ranked = {"generated_at": "2026-12-14T10:05:00+00:00",
                  "selected_top_10": [{"symbol": "PF_XBTUSD", "direction": "bullish"}]}
        context = {"assets": {"PF_XBTUSD": {"last_price": 91000}}}
        self.assertEqual(build_recommendation_events(ranked, context, {"PF_XBTUSD": "bullish"}), [])

    def test_symbol_reentering_after_removal_creates_a_new_entry_event(self):
        ranked = {"generated_at": "2026-12-14T10:10:00+00:00",
                  "selected_top_10": [{"symbol": "PF_XBTUSD", "direction": "bullish"}]}
        context = {"assets": {"PF_XBTUSD": {"last_price": 92000}}}
        events = build_recommendation_events(ranked, context, {})
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["proposal_price"], 92000.0)

    def test_direction_reversal_while_selected_creates_a_new_recommendation(self):
        ranked = {"generated_at": "2026-12-14T10:15:00+00:00",
                  "selected_top_10": [{"symbol": "PF_XBTUSD", "direction": "bearish"}]}
        context = {"assets": {"PF_XBTUSD": {"last_price": 90500}}}
        events = build_recommendation_events(ranked, context, {"PF_XBTUSD": "bullish"})
        self.assertEqual(events[0]["direction"], "bearish")
        self.assertEqual(events[0]["proposal_price"], 90500.0)

    def test_genuine_reentry_within_30_minutes_is_preserved(self):
        first = {"symbol": "PF_XBTUSD", "direction": "bullish", "proposal_price": 90000,
                 "proposed_at": "2026-12-14T10:00:00+00:00"}
        reentry = dict(first, proposal_price=91000, proposed_at="2026-12-14T10:10:00+00:00")
        archive = merge_archive({"events": [first]}, [reentry])
        self.assertEqual(len(archive["events"]), 2)
        self.assertEqual(archive["events"][1]["proposal_price"], 91000)

    def test_exact_retry_is_idempotent(self):
        event = {"symbol": "PF_XBTUSD", "direction": "bullish", "proposal_price": 90000,
                 "proposed_at": "2026-12-14T10:00:00+00:00"}
        archive = merge_archive({"events": [event]}, [dict(event)])
        self.assertEqual(len(archive["events"]), 1)

    def test_migrates_legacy_records_and_never_expires_them(self):
        now = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
        old = {"event_id": "old", "event_type": "legacy", "proposed_at": (now - timedelta(days=800)).isoformat(),
               "symbol": "PF_OLD", "direction": "bearish", "rank": 3,
               "proposal_price": 1.25, "proposal_price_source": "last"}
        archive = merge_archive({"events": [old]}, [], now=now)
        self.assertEqual(len(archive["events"]), 1)
        self.assertEqual(archive["events"][0], {
            "symbol": "PF_OLD", "direction": "bearish", "proposal_price": 1.25,
            "proposed_at": old["proposed_at"],
        })
        self.assertEqual(set(archive), {"events"})


if __name__ == "__main__":
    unittest.main()
