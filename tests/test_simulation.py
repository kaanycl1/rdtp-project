"""End-to-end scheduler behavior on the simulated course test bed."""
import math
import unittest
from pathlib import Path

from rdtp.netsim import Link, Phase, parse_delay, parse_policy, parse_rate, simulate

KB = 1000
FILE_SIZE = 1_184_729  # upstream fixture test2
POLICY_DIR = Path(__file__).resolve().parent.parent / "upstream" / "FileListServer" / "tc"


def course_policy(name):
    path = POLICY_DIR / name
    if not path.is_file():
        raise unittest.SkipTest("upstream submodule is not checked out")
    return parse_policy(path.read_text())


class PolicyParserTest(unittest.TestCase):
    def test_tc_rate_units_follow_tc_case_insensitive_suffixes(self):
        self.assertEqual(parse_rate("100Kbps"), 100_000)  # kilobytes per second
        self.assertEqual(parse_rate("5Mbps"), 5_000_000)
        self.assertEqual(parse_rate("8mbit"), 1_000_000)
        self.assertEqual(parse_delay("75ms"), 0.075)
        with self.assertRaises(ValueError):
            parse_rate("fast")

    def test_each_wait_ends_a_phase(self):
        phases = parse_policy("loss 10%\ndelay 50ms\nrate 100Kbps\nwait 30\n"
                              "loss 0%\nrate 1Mbps \nwait 60\n")
        self.assertEqual(phases, [Phase(30, 100_000, 0.05, 0.1), Phase(60, 1_000_000, 0.05, 0.0)])

    def test_course_policies_parse(self):
        first = course_policy("policy1")[0]
        self.assertEqual(first, Phase(30, 100_000, 0.05, 0.1))
        self.assertEqual(course_policy("policy2")[0], Phase(60, 500_000, 0.0, 0.0))


class LinkTest(unittest.TestCase):
    def test_rate_limit_queues_datagrams_in_order(self):
        link = Link.static(rate=730, delay=0.5)
        self.assertEqual([link.send(0.0), link.send(0.0), link.send(5.0)], [1.5, 2.5, 6.5])

    def test_phases_cycle(self):
        link = Link([Phase(1, delay=0.1), Phase(2, delay=0.2)], offset=0.5)
        self.assertEqual([link.phase_at(t).delay for t in (0.0, 0.6, 2.4, 2.6)],
                         [0.1, 0.2, 0.2, 0.1])

    def test_loss_is_seeded(self):
        def pattern(seed):
            link = Link.static(loss=0.5, seed=seed)
            return [link.send(0.0) is None for _ in range(50)]
        self.assertEqual(pattern(3), pattern(3))
        self.assertIn(True, pattern(3))
        self.assertIn(False, pattern(3))


class TransferTest(unittest.TestCase):
    def run_alone(self, link):
        return simulate({"A": link}, FILE_SIZE)

    def test_equal_paths_share_the_file(self):
        result = simulate({"A": Link.static(500 * KB, 0.02),
                           "B": Link.static(500 * KB, 0.02, seed=1)}, FILE_SIZE)
        self.assertGreater(result.share("A"), 0.4)
        self.assertGreater(result.share("B"), 0.4)
        self.assertLess(result.duplicate_bytes, 0.02 * FILE_SIZE)
        alone = self.run_alone(Link.static(500 * KB, 0.02))
        self.assertLess(result.duration, 0.6 * alone.duration)

    def test_faster_path_carries_most_bytes(self):
        result = simulate({"A": Link.static(1000 * KB, 0.02),
                           "B": Link.static(100 * KB, 0.05, seed=1)}, FILE_SIZE)
        self.assertGreater(result.share("A"), 0.8)
        self.assertGreater(result.share("B"), 0.02)
        self.assertLess(result.duration, self.run_alone(Link.static(1000 * KB, 0.02)).duration)

    def test_completes_under_ten_percent_loss(self):
        lossy = simulate({"A": Link.static(500 * KB, 0.02, 0.1),
                          "B": Link.static(500 * KB, 0.02, 0.1, seed=1)}, FILE_SIZE)
        clean = simulate({"A": Link.static(500 * KB, 0.02),
                          "B": Link.static(500 * KB, 0.02, seed=1)}, FILE_SIZE)
        self.assertGreater(lossy.retried_bytes, 0.05 * FILE_SIZE)
        self.assertLess(lossy.duration, 1.2 * clean.duration)

    def test_dead_path_costs_little(self):
        result = simulate({"A": Link.static(500 * KB, 0.02),
                           "B": Link.static(500 * KB, 0.02, loss=1.0, seed=1)}, FILE_SIZE)
        self.assertEqual(result.share("B"), 0)
        self.assertLess(result.duration, 1.1 * self.run_alone(Link.static(500 * KB, 0.02)).duration)

    def test_path_that_dies_mid_transfer_is_abandoned(self):
        dying = Link([Phase(0.5, 500 * KB, 0.02), Phase(math.inf, 500 * KB, 0.02, 1.0)],
                     seed=1, cycle=False)
        result = simulate({"A": Link.static(500 * KB, 0.02), "B": dying}, FILE_SIZE)
        self.assertGreater(result.share("B"), 0.1)
        self.assertLess(result.duration, 1.1 * self.run_alone(Link.static(500 * KB, 0.02)).duration)

    def test_path_that_recovers_is_used_again(self):
        recovering = Link([Phase(1.0, 500 * KB, 0.02, 1.0), Phase(math.inf, 500 * KB, 0.02)],
                          seed=1, cycle=False)
        result = simulate({"A": Link.static(200 * KB, 0.02), "B": recovering}, 2 * FILE_SIZE)
        self.assertGreater(result.share("B"), 0.3)

    def test_two_paths_beat_either_path_under_course_policies(self):
        policy1, policy2 = course_policy("policy1"), course_policy("policy2")
        for offset in (0, 90):
            with self.subTest(offset=offset):
                both = simulate({"A": Link(policy1, offset=offset),
                                 "B": Link(policy2, offset=offset, seed=1)}, FILE_SIZE)
                only_a = simulate({"A": Link(policy1, offset=offset)}, FILE_SIZE)
                only_b = simulate({"B": Link(policy2, offset=offset, seed=1)}, FILE_SIZE)
                self.assertLess(both.duration, min(only_a.duration, only_b.duration))

    def test_simulation_is_deterministic(self):
        def run():
            result = simulate({"A": Link.static(300 * KB, 0.03, 0.05, seed=4),
                               "B": Link.static(700 * KB, 0.01, 0.05, seed=5)}, FILE_SIZE)
            return result.duration, dict(result.metrics)
        self.assertEqual(run(), run())


if __name__ == "__main__":
    unittest.main()
