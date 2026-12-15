import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from nexus import independent_runner as runner


def candidate(candidate_id="candidate-1"):
    return {
        "candidate_id": candidate_id, "symbol": "PF_TESTUSD",
        "direction": "bullish", "score": 48.5, "phase": "early_trend",
        "rank": 1, "retained": False,
    }


def closed_gate():
    return {
        "active": False, "direction": "bearish", "stage": "middle",
        "stage_fa": "وسط روند", "confidence": 88,
        "rejection_reasons": ["btc_is_not_at_the_beginning_of_a_trend"],
    }


class EngineHandoffTests(unittest.TestCase):
    def _run_engine2(self, previous, engine3_state, raw_result):
        context = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "assets": {"PF_TESTUSD": {"technical_rating": {
                "ratings": {"5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
                            "1h": "BULLISH", "4h": "BEARISH", "1d": "NEUTRAL"},
            }}},
        }
        def fake_load(path, token, repository, default=None):
            if path == runner.ENGINE1_PATH:
                return context, None
            if path == runner.ENGINE2_PATH:
                return previous, None
            if path == runner.ENGINE3_STATE_PATH:
                return engine3_state, None
            return default, None
        saved = []
        with patch.object(runner, "load_json", side_effect=fake_load), \
             patch.object(runner, "save_json", side_effect=lambda *a, **k: saved.append(a)), \
             patch.object(runner.TrendIntelligenceEngine, "run", return_value=raw_result), \
             patch.object(runner, "send_telegram", return_value=True):
            runner.run_engine2_cycle("token", "owner/repo")
        return saved[0][1]

    def test_previous_unresolved_candidates_survive_btc_gate_closing(self):
        old = candidate()
        previous = {
            "candidate_set_hash": "old-hash",
            "active_candidates": [old],
            "resolved_blocks": {},
        }
        document = self._run_engine2(
            previous, {"resolved_candidates": {}},
            {"btc_gate": closed_gate(), "selected_top_10": [], "universe_count": 1},
        )
        self.assertEqual(len(document["active_candidates"]), 1)
        self.assertEqual(document["active_candidates"][0]["candidate_id"], "candidate-1")
        self.assertTrue(document["active_candidates"][0]["retained"])
        self.assertEqual(document["active_candidates"][0]["technical_rating"], {
            "5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
            "1h": "BULLISH", "4h": "BEARISH", "1d": "NEUTRAL",
        })
        self.assertFalse(document["btc_gate"]["active"])

    def test_fresh_engine2_output_renews_retained_candidate_even_when_btc_gate_is_closed(self):
        now = datetime.now(timezone.utc)
        old = candidate()
        first_seen = now - timedelta(minutes=20)
        old_deadline = now.timestamp() + 90
        state = {"resolved_candidates": {}, "candidate_windows": {
            "candidate-1": {
                "first_seen_at": first_seen.isoformat(),
                "expires_at": old_deadline,
            }
        }}
        document = self._run_engine2(
            {"active_candidates": [old], "resolved_blocks": {}}, state,
            {"btc_gate": closed_gate(), "selected_top_10": [], "universe_count": 1},
        )
        self.assertAlmostEqual(
            document["active_candidates"][0]["expires_at"],
            datetime.now(timezone.utc).timestamp() + runner.CANDIDATE_TTL_SECONDS,
            delta=3,
        )

    def test_btc_direction_change_removes_all_old_direction_candidates(self):
        old = candidate("candidate-old-bear")
        old.update({"symbol": "PF_OLDUSD", "direction": "bearish"})
        previous = {
            "candidate_set_hash": "old-hash",
            "active_candidates": [old],
            "resolved_blocks": {},
        }
        document = self._run_engine2(
            previous, {"resolved_candidates": {}},
            {
                "btc_gate": {
                    "active": True, "direction": "bullish", "stage": "early",
                    "stage_fa": "ابتدای روند", "confidence": 58,
                    "rejection_reasons": [],
                },
                "selected_top_10": [{
                    "symbol": "PF_NEWUSD", "direction": "bullish",
                    "score": 55.0, "phase": "early_trend",
                }],
                "universe_count": 2, "eligible_count": 1,
            },
        )
        self.assertEqual(
            [(x["symbol"], x["direction"]) for x in document["active_candidates"]],
            [("PF_NEWUSD", "bullish")],
        )
        self.assertEqual(
            document["resolved_blocks"]["PF_OLDUSD|bearish"]["reason"],
            "btc_direction_changed",
        )

    def test_engine3_resolved_candidate_is_removed_and_blocked_while_still_eligible(self):
        old = candidate()
        previous = {
            "candidate_set_hash": "old-hash",
            "active_candidates": [old],
            "resolved_blocks": {},
        }
        document = self._run_engine2(
            previous,
            {"resolved_candidates": {"candidate-1": {"reason": "signal_issued"}}},
            {
                "btc_gate": {
                    "active": True, "direction": "bullish", "stage": "early",
                    "stage_fa": "ابتدای روند", "confidence": 90,
                    "rejection_reasons": [],
                },
                "selected_top_10": [{"symbol": "PF_TESTUSD", "direction": "bullish",
                                     "score": 50.0, "phase": "early_trend"}],
                "universe_count": 1, "eligible_count": 1,
            },
        )
        self.assertEqual(document["active_candidates"], [])
        self.assertIn("PF_TESTUSD|bullish", document["resolved_blocks"])

    def test_retained_candidate_window_is_renewed_while_btc_gate_is_closed(self):
        now = datetime.now(timezone.utc)
        old = candidate()
        old["selected_at"] = (now - timedelta(minutes=25)).isoformat()
        old["last_selected_at"] = old["selected_at"]
        old["expires_at"] = now.timestamp() + 5 * 60
        previous = {
            "generated_at": now.isoformat(),
            "candidate_set_hash": "old-hash",
            "active_candidates": [old],
            "resolved_blocks": {},
        }
        document = self._run_engine2(
            previous, {"resolved_candidates": {}},
            {"btc_gate": closed_gate(), "selected_top_10": [], "universe_count": 1},
        )
        self.assertEqual(len(document["active_candidates"]), 1)
        kept = document["active_candidates"][0]
        self.assertEqual(kept["candidate_id"], old["candidate_id"])
        self.assertTrue(kept["retained"])
        self.assertGreater(kept["expires_at"], old["expires_at"])
        self.assertNotEqual(kept["last_selected_at"], old["last_selected_at"])
        self.assertFalse(document["btc_gate"]["active"])

    def test_candidate_expires_thirty_minutes_after_it_leaves_engine2_list(self):
        now = datetime.now(timezone.utc)
        old = candidate()
        old["first_seen_at"] = (now - timedelta(minutes=31)).isoformat()
        previous = {
            "generated_at": now.isoformat(),
            "candidate_set_hash": "old-hash",
            "active_candidates": [old],
            "resolved_blocks": {},
        }
        document = self._run_engine2(
            previous, {"resolved_candidates": {}},
            {
                "btc_gate": {
                    "active": True, "direction": "bullish", "stage": "early",
                    "stage_fa": "ابتدای روند", "confidence": 90, "rejection_reasons": [],
                },
                "selected_top_10": [],
                "universe_count": 1, "eligible_count": 1,
            },
        )
        self.assertEqual(document["active_candidates"], [])
        self.assertEqual(document["resolved_blocks"]["PF_TESTUSD|bullish"]["reason"],
                         "thirty_minute_engine3_entry_window_expired")

    def test_reselection_renews_thirty_minute_window_without_changing_candidate_id(self):
        now = datetime.now(timezone.utc)
        first_seen = now - timedelta(minutes=25)
        old = candidate()
        old["first_seen_at"] = first_seen.isoformat()
        old["expires_at"] = first_seen.timestamp() + 30 * 60
        previous = {
            "generated_at": now.isoformat(),
            "candidate_set_hash": "old-hash",
            "active_candidates": [old],
            "resolved_blocks": {},
        }
        document = self._run_engine2(
            previous, {"resolved_candidates": {}},
            {
                "btc_gate": {
                    "active": True, "direction": "bullish", "stage": "early",
                    "stage_fa": "ابتدای روند", "confidence": 90, "rejection_reasons": [],
                },
                "selected_top_10": [{"symbol": "PF_TESTUSD", "direction": "bullish",
                                     "score": 58.0, "phase": "early_trend"}],
                "universe_count": 1, "eligible_count": 1,
            },
        )
        kept = document["active_candidates"][0]
        self.assertEqual(kept["candidate_id"], old["candidate_id"])
        self.assertEqual(kept["first_seen_at"], first_seen.isoformat())
        self.assertGreater(kept["expires_at"], old["expires_at"])
        self.assertAlmostEqual(kept["expires_at"], datetime.now(timezone.utc).timestamp() + 30 * 60, delta=3)
        self.assertIn("last_selected_at", kept)

    def test_candidate_remains_active_after_old_deadline_when_still_in_engine2_selection(self):
        now = datetime.now(timezone.utc)
        old = candidate()
        old["selected_at"] = (now - timedelta(minutes=31)).isoformat()
        old["last_selected_at"] = old["selected_at"]
        old["expires_at"] = now.timestamp() - 60
        previous = {
            "generated_at": now.isoformat(),
            "candidate_set_hash": "old-hash",
            "active_candidates": [old],
            "resolved_blocks": {},
        }
        document = self._run_engine2(
            previous, {"resolved_candidates": {}},
            {
                "btc_gate": {"active": True, "direction": "bullish", "stage": "early",
                             "stage_fa": "ابتدای روند", "confidence": 90, "rejection_reasons": []},
                "selected_top_10": [{"symbol": "PF_TESTUSD", "direction": "bullish",
                                     "score": 84.0, "phase": "early_trend"}],
                "universe_count": 1, "eligible_count": 1,
            },
        )
        self.assertEqual(len(document["active_candidates"]), 1)
        kept = document["active_candidates"][0]
        self.assertEqual(kept["candidate_id"], old["candidate_id"])
        self.assertGreater(kept["expires_at"], now.timestamp())

    def test_legacy_retained_expiry_is_refreshed_by_fresh_engine2_output(self):
        now = datetime.now(timezone.utc)
        first_seen = now - timedelta(minutes=25)
        old = candidate()
        old["first_seen_at"] = first_seen.isoformat()
        old["expires_at"] = first_seen.timestamp() + 3 * 60 * 60
        previous = {
            "generated_at": now.isoformat(),
            "candidate_set_hash": "old-hash",
            "active_candidates": [old],
            "resolved_blocks": {},
        }
        document = self._run_engine2(
            previous, {"resolved_candidates": {}},
            {"btc_gate": closed_gate(), "selected_top_10": [], "universe_count": 1},
        )
        self.assertEqual(len(document["active_candidates"]), 1)
        self.assertEqual(len(document["active_candidates"]), 1)
        self.assertAlmostEqual(
            document["active_candidates"][0]["expires_at"],
            datetime.now(timezone.utc).timestamp() + runner.CANDIDATE_TTL_SECONDS,
            delta=3,
        )

    def test_new_candidate_gets_stable_handoff_identity(self):
        previous = {"candidate_set_hash": None, "active_candidates": [], "resolved_blocks": {}}
        document = self._run_engine2(
            previous, {"resolved_candidates": {}},
            {
                "btc_gate": {
                    "active": True, "direction": "bullish", "stage": "early",
                    "stage_fa": "ابتدای روند", "confidence": 90,
                    "rejection_reasons": [],
                },
                "selected_top_10": [{"symbol": "PF_NEWUSD", "direction": "bullish",
                                     "score": 51.0, "phase": "early_trend"}],
                "universe_count": 1, "eligible_count": 1,
            },
        )
        selected = document["active_candidates"]
        self.assertEqual(len(selected), 1)
        self.assertTrue(selected[0]["candidate_id"])
        self.assertEqual(selected[0]["symbol"], "PF_NEWUSD")
        self.assertEqual(selected[0]["btc_direction"], "bullish")
        self.assertNotIn("first_seen_at", selected[0])
        self.assertTrue(selected[0]["selected_at"])
        self.assertNotIn("expires_at", selected[0])


if __name__ == "__main__":
    unittest.main()
