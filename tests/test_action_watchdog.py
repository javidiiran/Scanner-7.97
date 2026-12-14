import unittest

from nexus.action_watchdog import newest_run


class ActionWatchdogTests(unittest.TestCase):
    def test_keeps_newest_queued_run(self):
        runs = [
            {"id": 11, "run_number": 10, "created_at": "2026-12-14T10:00:00Z"},
            {"id": 12, "run_number": 12, "created_at": "2026-12-14T10:02:00Z"},
            {"id": 13, "run_number": 11, "created_at": "2026-12-14T10:01:00Z"},
        ]
        self.assertEqual(newest_run(runs)["id"], 12)

    def test_empty_queue(self):
        self.assertIsNone(newest_run([]))


if __name__ == "__main__":
    unittest.main()
