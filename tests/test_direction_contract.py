import unittest

from nexus.direction_contract import (
    DirectionContractError, candidate_views, enforce_directional_candidates,
    gate_direction, normalize_direction,
)


class DirectionContractTests(unittest.TestCase):
    def test_normalizes_buy_sell_aliases(self):
        self.assertEqual(normalize_direction("BUY"), "bullish")
        self.assertEqual(normalize_direction("sell"), "bearish")
        self.assertEqual(normalize_direction("long"), "bullish")

    def test_bullish_gate_rejects_any_bearish_member(self):
        with self.assertRaises(DirectionContractError):
            enforce_directional_candidates(
                [{"symbol": "PF_AUSD", "direction": "bullish"},
                 {"symbol": "PF_BUSD", "direction": "bearish"}],
                {"active": True, "direction": "bullish", "stage": "early"},
            )

    def test_bearish_gate_rejects_missing_direction(self):
        with self.assertRaises(DirectionContractError):
            enforce_directional_candidates(
                [{"symbol": "PF_AUSD"}],
                {"active": True, "direction": "bearish", "stage": "middle"},
            )

    def test_closed_or_late_gate_fails_closed(self):
        self.assertEqual(enforce_directional_candidates(
            [], {"active": False, "direction": None, "stage": "range"}), [])
        with self.assertRaises(DirectionContractError):
            gate_direction({"active": True, "direction": "bullish", "stage": "late"})

    def test_top10_is_not_an_alias_for_top20(self):
        rows = [{"symbol": f"PF_COIN{i}USD", "direction": "bullish"} for i in range(20)]
        views = candidate_views(rows, {"active": True, "direction": "bullish", "stage": "early"})
        self.assertEqual(len(views["selected_top_20"]), 20)
        self.assertEqual(len(views["selected_top_10"]), 10)
        self.assertEqual(views["selected_top_10"], views["selected_top_20"][:10])

    def test_deduplicates_symbols_without_changing_direction(self):
        rows = [{"symbol": "PF_AUSD", "direction": "bullish"},
                {"symbol": "pf_ausd", "direction": "BUY"}]
        result = enforce_directional_candidates(
            rows, {"active": True, "direction": "bullish", "stage": "middle"})
        self.assertEqual(len(result), 1)


if __name__ == "__main__":
    unittest.main()
