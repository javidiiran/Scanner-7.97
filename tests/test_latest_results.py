from __future__ import annotations

import base64
import json
import unittest
from unittest.mock import patch

from nexus.latest_results import save_latest_results


class LatestResultsTests(unittest.TestCase):
    @patch("nexus.latest_results.requests.put")
    @patch("nexus.latest_results.requests.get")
    def test_saves_immutable_charts_and_package_before_moving_latest_pointer(self, get, put):
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"sha": "old-pointer-sha"}
        def response(payload):
            return type("R", (), {"raise_for_status": lambda self: None,
                                  "json": lambda self: payload})()
        put.side_effect = [
            response({"content": {"sha": "chart-sha"}}),
            response({"content": {"sha": "package-sha",
                                  "download_url": "https://raw.example/snapshot.json"}}),
            response({"content": {"sha": "pointer-sha"}}),
        ]
        snapshot = {
            "schema_version": "nexus.latest-results.v2",
            "completed_at": "2026-12-15T10:00:00Z",
            "engine2_report": "آخرین ده ارز",
            "engine3_report": "آخرین نقاط ورود",
            "engine2": {"selected_top_20": [{"symbol": "PF_XBTUSD"}]},
            "engine3": {"plans": []},
            "chart_images": {"PF_XBTUSD": base64.b64encode(b"png-bytes").decode("ascii")},
        }
        self.assertEqual(save_latest_results(snapshot, "token", "owner/repo"), "pointer-sha")
        self.assertEqual(put.call_count, 3)
        self.assertEqual(base64.b64decode(put.call_args_list[0].kwargs["json"]["content"]), b"png-bytes")
        package = json.loads(base64.b64decode(put.call_args_list[1].kwargs["json"]["content"]))
        self.assertEqual(package["chart_files"]["PF_XBTUSD"],
                         f"data/latest_cycles/{package['cycle_id']}/charts/PF_XBTUSD.png")
        pointer = json.loads(base64.b64decode(put.call_args_list[2].kwargs["json"]["content"]))
        self.assertEqual(pointer["schema_version"], "nexus.latest-pointer.v1")
        self.assertEqual(pointer["snapshot_path"], f"data/latest_cycles/{package['cycle_id']}/snapshot.json")
        self.assertEqual(put.call_args_list[2].kwargs["json"]["sha"], "old-pointer-sha")

    @patch("nexus.latest_results.requests.put")
    @patch("nexus.latest_results.requests.get")
    def test_creates_first_pointer_after_package_is_saved(self, get, put):
        get.return_value.status_code = 404
        def response(payload):
            return type("R", (), {"raise_for_status": lambda self: None,
                                  "json": lambda self: payload})()
        put.side_effect = [
            response({"content": {"sha": "package-sha",
                                  "download_url": "https://raw.example/snapshot.json"}}),
            response({"content": {"sha": "pointer-sha"}}),
        ]
        result = save_latest_results({"completed_at": "2026-12-15T10:00:00Z"}, "token", "owner/repo")
        self.assertEqual(result, "pointer-sha")
        self.assertEqual(put.call_count, 2)
        self.assertNotIn("sha", put.call_args.kwargs["json"])

    def test_requires_persistent_credentials(self):
        with self.assertRaises(RuntimeError):
            save_latest_results({}, "", "owner/repo")


if __name__ == "__main__":
    unittest.main()
