import os
import unittest
from unittest.mock import patch

from nexus.action_watchdog import main, newest_run


class ActionWatchdogTests(unittest.TestCase):
    def test_keeps_newest_queued_run(self):
        runs = [
            {"id": 11, "run_number": 10, "created_at": "2026-12-14T10:00:00Z"},
            {"id": 12, "run_number": 12, "created_at": "2026-12-14T10:02:00Z"},
            {"id": 13, "run_number": 11, "created_at": "2026-12-14T10:01:00Z"},
        ]
        self.assertEqual(newest_run(runs)["id"], 12)


    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "test-token",
        "GITHUB_REPOSITORY": "owner/repo",
        "NEXUS_GUARDIAN": "1",
    })
    @patch("nexus.action_watchdog.request")
    @patch("nexus.action_watchdog._list_runs", side_effect=[[], []])
    def test_guardian_dispatches_when_no_queued_or_running_action(self, list_runs, request):
        request.return_value.status_code = 204
        self.assertEqual(main(), 0)
        request.assert_called_once_with(
            "POST",
            "https://api.github.com/repos/owner/repo/actions/workflows/nexus-futures.yml/dispatches",
            "test-token",
            json={"ref": "main", "inputs": {"run_market_snapshot": "true"}},
        )

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "test-token",
        "GITHUB_REPOSITORY": "owner/repo",
        "NEXUS_GUARDIAN": "1",
    })
    @patch("nexus.action_watchdog.request")
    @patch("nexus.action_watchdog._list_runs", side_effect=[[], [
        {"id": 21, "run_number": 21, "created_at": "2026-12-14T10:00:00Z"}
    ]])
    def test_guardian_does_not_interrupt_or_duplicate_a_running_action(self, list_runs, request):
        self.assertEqual(main(), 0)
        request.assert_not_called()

    def test_empty_queue(self):
        self.assertIsNone(newest_run([]))


if __name__ == "__main__":
    unittest.main()
