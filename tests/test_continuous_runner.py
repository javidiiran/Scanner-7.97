import unittest
from unittest.mock import Mock, patch

from nexus.continuous_runner import cycle_command, dispatch_successor, next_cycle_delay


class ContinuousRunnerTests(unittest.TestCase):
    def test_every_continuous_cycle_runs_a_full_market_rescan(self):
        command = cycle_command("output")
        self.assertEqual(command, ["python", "main.py", "--output-dir", "output"])
        self.assertNotIn("--cycle-mode", command)

    def test_waits_until_five_minute_cycle_boundary(self):
        self.assertEqual(next_cycle_delay(90), 210)

    def test_does_not_wait_again_if_cycle_took_longer_than_interval(self):
        self.assertEqual(next_cycle_delay(360), 5)

    @patch("nexus.continuous_runner.requests.post")
    def test_queues_successor_with_continuous_mode(self, post):
        response = Mock(status_code=204)
        post.return_value = response
        self.assertTrue(dispatch_successor("token", "owner/repo"))
        self.assertEqual(post.call_args.kwargs["json"], {
            "ref": "main",
            "inputs": {"run_market_snapshot": "true", "continuous": "true"},
        })


if __name__ == "__main__":
    unittest.main()
