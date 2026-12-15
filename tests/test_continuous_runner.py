import unittest

from nexus.continuous_runner import next_cycle_delay


class ContinuousRunnerTests(unittest.TestCase):
    def test_waits_until_five_minute_cycle_boundary(self):
        self.assertEqual(next_cycle_delay(90), 210)

    def test_does_not_wait_again_if_cycle_took_longer_than_interval(self):
        self.assertEqual(next_cycle_delay(360), 5)


if __name__ == "__main__":
    unittest.main()
