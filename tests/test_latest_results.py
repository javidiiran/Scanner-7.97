from __future__ import annotations

import base64
import json
import unittest
from unittest.mock import patch

from nexus.latest_results import save_latest_results


class LatestResultsTests(unittest.TestCase):
    @patch("nexus.latest_results.requests.put")
    @patch("nexus.latest_results.requests.get")
    def test_updates_existing_snapshot_with_complete_engine_results(self, get, put):
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"sha": "old-sha"}
        put.return_value.json.return_value = {"content": {"sha": "new-sha"}}
        snapshot = {
            "schema_version": "nexus.latest-results.v2",
            "engine2_report": "آخرین ده ارز",
            "engine3_report": "آخرین نقاط ورود",
            "engine2": {"selected_top_10": [{"symbol": "PF_XBTUSD"}]},
            "engine3": {"plans": []},
            "chart_images": {"PF_XBTUSD": "cG5n"},
        }
        self.assertEqual(save_latest_results(snapshot, "token", "owner/repo"), "new-sha")
        body = put.call_args.kwargs["json"]
        self.assertEqual(body["sha"], "old-sha")
        self.assertEqual(json.loads(base64.b64decode(body["content"])), snapshot)

    @patch("nexus.latest_results.requests.put")
    @patch("nexus.latest_results.requests.get")
    def test_creates_snapshot_when_no_previous_file_exists(self, get, put):
        get.return_value.status_code = 404
        put.return_value.json.return_value = {"content": {"sha": "created-sha"}}
        result = save_latest_results({"schema_version": "nexus.latest-results.v1"}, "token", "owner/repo")
        self.assertEqual(result, "created-sha")
        self.assertNotIn("sha", put.call_args.kwargs["json"])

    def test_requires_persistent_credentials(self):
        with self.assertRaises(RuntimeError):
            save_latest_results({}, "", "owner/repo")


if __name__ == "__main__":
    unittest.main()
