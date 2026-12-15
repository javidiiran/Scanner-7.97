import os
import unittest
from unittest.mock import Mock, patch

from nexus.action_watchdog import main, newest_run, _queued_market_runs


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
    @patch("nexus.action_watchdog._list_runs", side_effect=[[], [], []])
    def test_guardian_dispatches_when_no_queued_or_running_action(self, list_runs, request):
        request.return_value.status_code = 204
        self.assertEqual(main(), 0)
        request.assert_called_once_with(
            "POST",
            "https://api.github.com/repos/owner/repo/actions/workflows/nexus-futures.yml/dispatches",
            "test-token",
            json={"ref": "main", "inputs": {"run_market_snapshot": "true", "continuous": "true"}},
        )

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "test-token",
        "GITHUB_REPOSITORY": "owner/repo",
        "NEXUS_GUARDIAN": "1",
    })
    @patch("nexus.action_watchdog.check_telegram_connection")
    @patch("nexus.action_watchdog.repair_failed_telegram_listener")
    @patch("nexus.action_watchdog.request")
    @patch("nexus.action_watchdog._runtime_is_outdated", return_value=False)
    @patch("nexus.action_watchdog._list_runs", side_effect=[[], [], [
        {"id": 21, "run_number": 21, "created_at": "2026-12-14T10:00:00Z"}
    ]])
    def test_guardian_does_not_duplicate_a_running_market_snapshot_job(self, list_runs, runtime_outdated, request, repair_listener, check_telegram):
        jobs_response = Mock()
        jobs_response.json.return_value = {"jobs": [
            {"id": 99, "name": "market-snapshot", "status": "in_progress"}
        ]}
        request.return_value = jobs_response
        self.assertEqual(main(), 0)
        runtime_outdated.assert_called_once()
        self.assertEqual(request.call_count, 1)

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "test-token",
        "GITHUB_REPOSITORY": "owner/repo",
        "NEXUS_GUARDIAN": "1",
    })
    @patch("nexus.action_watchdog.check_telegram_connection")
    @patch("nexus.action_watchdog.repair_failed_telegram_listener")
    @patch("nexus.action_watchdog.request")
    @patch("nexus.action_watchdog._list_runs", side_effect=[[], [], [
        {"id": 22, "run_number": 22, "created_at": "2026-12-14T10:05:00Z"}
    ]])
    def test_guardian_restarts_when_workflow_is_active_but_scan_job_has_finished(self, list_runs, request, repair_listener, check_telegram):
        from unittest.mock import Mock
        jobs_response, dispatch_response = Mock(), Mock()
        jobs_response.json.return_value = {"jobs": [
            {"id": 100, "name": "market-snapshot", "status": "completed", "conclusion": "failure"}
        ]}
        dispatch_response.status_code = 204
        request.side_effect = [jobs_response, dispatch_response]
        self.assertEqual(main(), 0)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[1].args[:3], (
            "POST",
            "https://api.github.com/repos/owner/repo/actions/workflows/nexus-futures.yml/dispatches",
            "test-token",
        ))

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "test-token",
        "GITHUB_REPOSITORY": "owner/repo",
        "NEXUS_GUARDIAN": "1",
    })
    @patch("nexus.action_watchdog.check_telegram_connection")
    @patch("nexus.action_watchdog.repair_failed_telegram_listener")
    @patch("nexus.action_watchdog.request")
    @patch("nexus.action_watchdog._runtime_is_outdated", return_value=True)
    @patch("nexus.action_watchdog._list_runs", side_effect=[[], [], [
        {"id": 23, "run_number": 23, "head_sha": "old-commit", "created_at": "2026-12-14T10:10:00Z"}
    ]])
    def test_guardian_queues_new_runner_version_without_interrupting_active_job(self, list_runs, runtime_outdated, request, repair_listener, check_telegram):
        jobs_response, dispatch_response = Mock(), Mock()
        jobs_response.json.return_value = {"jobs": [
            {"id": 101, "name": "market-snapshot", "status": "in_progress"}
        ]}
        request.side_effect = [jobs_response, dispatch_response]
        dispatch_response.status_code = 204
        self.assertEqual(main(), 0)
        runtime_outdated.assert_called_once()
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[-1].args[:3], (
            "POST",
            "https://api.github.com/repos/owner/repo/actions/workflows/nexus-futures.yml/dispatches",
            "test-token",
        ))

    @patch("nexus.action_watchdog.request")
    def test_queued_push_test_run_is_not_mistaken_for_a_market_scan(self, request):
        runs = [{"id": 31, "event": "push", "run_number": 31}]
        self.assertEqual(_queued_market_runs("https://api.github.com/repos/owner/repo", "token", runs), [])
        request.assert_not_called()

    @patch("nexus.action_watchdog.request")
    def test_pending_dispatched_market_job_counts_as_queued(self, request):
        response = Mock()
        response.json.return_value = {"jobs": [
            {"name": "market-snapshot", "status": "pending"}
        ]}
        request.return_value = response
        run = {"id": 32, "event": "workflow_dispatch", "run_number": 32}
        self.assertEqual(_queued_market_runs("https://api.github.com/repos/owner/repo", "token", [run]), [run])

    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "test-token",
        "GITHUB_REPOSITORY": "owner/repo",
    })
    @patch("nexus.action_watchdog.request")
    @patch("nexus.action_watchdog._list_runs", side_effect=[
        [
            {"id": 41, "event": "workflow_dispatch", "run_number": 41},
            {"id": 42, "event": "workflow_dispatch", "run_number": 42},
        ],
        [],
        [],
    ])
    def test_watchdog_preserves_all_queued_scans_without_cancelling_earlier_requests(self, list_runs, request):
        response = Mock()
        response.json.return_value = {"jobs": [
            {"name": "market-snapshot", "status": "pending"}
        ]}
        request.return_value = response
        self.assertEqual(main(), 0)
        self.assertEqual(request.call_count, 2)
        self.assertFalse(any("/cancel" in str(call.args) for call in request.call_args_list))
        self.assertFalse(any("/delete" in str(call.args) for call in request.call_args_list))

    def test_empty_queue(self):
        self.assertIsNone(newest_run([]))


if __name__ == "__main__":
    unittest.main()
