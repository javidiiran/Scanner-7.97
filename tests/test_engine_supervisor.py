import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from nexus.engine_supervisor import ensure_engine_workflow


def response(payload=None, status=200, text=""):
    value = Mock()
    value.status_code = status
    value.text = text
    value.json.return_value = payload or {}
    value.raise_for_status.return_value = None
    return value


class EngineSupervisorTests(unittest.TestCase):
    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_cancels_stale_runner_and_keeps_current_main_runner(self, get, post):
        get.return_value = response({"workflow_runs": [
            {
                "id": 10, "run_number": 10, "head_branch": "main",
                "head_sha": "old-sha", "status": "in_progress",
                "created_at": "2026-12-15T10:00:00Z",
            },
            {
                "id": 11, "run_number": 11, "head_branch": "main",
                "head_sha": "current-sha", "status": "pending",
                "created_at": "2026-12-15T10:01:00Z",
            },
        ]})
        post.return_value = response(status=202)
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine1.yml", "current-sha")
        self.assertIn("current main pending run #11", result)
        self.assertIn("cancelled stale runs [10]", result)
        self.assertEqual(post.call_count, 1)
        self.assertIn("/actions/runs/10/cancel", post.call_args.args[0])

    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_engine2_dispatches_only_after_successful_engine1_cycle(self, get, post):
        completed = datetime.now(timezone.utc).isoformat()
        get.side_effect = [
            response({"workflow_runs": []}),
            response({"workflow_runs": [{
                "id": 31, "run_number": 31, "head_branch": "main",
                "head_sha": "current-sha", "status": "completed",
                "conclusion": "success", "completed_at": completed,
            }]}),
        ]
        post.return_value = response(status=204)
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine2.yml", "current-sha")
        self.assertIn("dispatched current main current-", result)
        self.assertIn("/actions/workflows/nexus-engine2.yml/dispatches", post.call_args.args[0])

    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_engine2_waits_while_engine1_is_still_running(self, get, post):
        get.side_effect = [
            response({"workflow_runs": []}),
            response({"workflow_runs": [{
                "id": 32, "run_number": 32, "head_branch": "main",
                "head_sha": "current-sha", "status": "in_progress",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }]}),
        ]
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine2.yml", "current-sha")
        self.assertIn("waiting for current Engine 1 cycle #32", result)
        post.assert_not_called()

    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_engine2_waits_after_unsuccessful_engine1_cycle(self, get, post):
        completed = datetime.now(timezone.utc).isoformat()
        get.side_effect = [
            response({"workflow_runs": []}),
            response({"workflow_runs": [{
                "id": 33, "run_number": 33, "head_branch": "main",
                "head_sha": "current-sha", "status": "completed",
                "conclusion": "failure", "completed_at": completed,
            }]}),
        ]
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine2.yml", "current-sha")
        self.assertIn("latest Engine 1 cycle #33 did not succeed", result)
        post.assert_not_called()

    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_data_only_commit_does_not_cancel_current_runner(self, get, post):
        get.side_effect = [
            response({"workflow_runs": [{
                "id": 21, "run_number": 21, "head_branch": "main",
                "head_sha": "runner-sha", "status": "in_progress",
                "created_at": "2026-12-15T10:00:00Z",
            }]}),
            response({"status": "ahead", "files": [{"filename": "data/engine1_latest.json"}]}),
        ]
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine3.yml", "new-data-sha")
        self.assertIn("current main in_progress run #21", result)
        post.assert_not_called()

    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_test_and_supervisor_only_commits_do_not_restart_engine3(self, get, post):
        get.side_effect = [
            response({"workflow_runs": [{
                "id": 24, "run_number": 24, "head_branch": "main",
                "head_sha": "runner-sha", "status": "in_progress",
                "created_at": "2026-12-15T10:00:00Z",
            }]}),
            response({"status": "ahead", "files": [
                {"filename": "tests/test_engine_supervisor.py"},
                {"filename": "nexus/engine_supervisor.py"},
                {"filename": "data/engine3_status.json"},
            ]}),
        ]
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine3.yml", "latest-main-sha")
        self.assertIn("current main in_progress run #24", result)
        post.assert_not_called()

    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_runner_ahead_of_supervisor_snapshot_by_data_commit_is_still_current(self, get, post):
        get.side_effect = [
            response({"workflow_runs": [{
                "id": 23, "run_number": 23, "head_branch": "main",
                "head_sha": "runner-data-sha", "status": "in_progress",
                "created_at": "2026-12-15T10:00:00Z",
            }]}),
            response(status=404),
            response({"status": "ahead", "files": [{"filename": "data/engine2_candidates.json"}]}),
        ]
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine2.yml", "older-code-sha")
        self.assertIn("current main in_progress run #23", result)
        post.assert_not_called()

    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_recent_completed_engine1_cycle_survives_data_only_commit(self, get, post):
        completed = datetime.now(timezone.utc).isoformat()
        get.side_effect = [
            response({"workflow_runs": [{
                "id": 22, "run_number": 22, "head_branch": "main",
                "head_sha": "runner-sha", "status": "completed",
                "completed_at": completed,
            }]}),
            response({"status": "ahead", "files": [{"filename": "data/engine1_latest.json"}]}),
        ]
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine1.yml", "new-data-sha")
        self.assertIn("last 15-minute cycle completed", result)
        post.assert_not_called()

    @patch("nexus.engine_supervisor.requests.post")
    @patch("nexus.engine_supervisor.requests.get")
    def test_cancels_old_runner_and_dispatches_when_current_version_is_not_queued(self, get, post):
        get.return_value = response({"workflow_runs": [{
            "id": 12, "run_number": 12, "head_branch": "main",
            "head_sha": "old-sha", "status": "in_progress",
            "created_at": "2026-12-15T10:00:00Z",
        }]})
        post.side_effect = [response(status=202), response(status=204)]
        result = ensure_engine_workflow("owner/repo", "token", "nexus-engine3.yml", "current-sha")
        self.assertIn("dispatched current main", result)
        self.assertEqual(post.call_count, 2)
        self.assertIn("/actions/runs/12/cancel", post.call_args_list[0].args[0])
        self.assertIn("/dispatches", post.call_args_list[1].args[0])


if __name__ == "__main__":
    unittest.main()
