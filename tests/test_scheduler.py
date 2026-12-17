"""Scheduler tests driven by an explicit fake clock and scripted chunk events."""
import unittest

from rdtp.ranges import RangeSet
from rdtp.scheduler import Scheduler, SchedulerConfig
from rdtp.types import ByteRange, DataChunk

CHUNK = 720


class Harness:
    """Plays the CLI: owns coverage, forwards chunks, and records plans."""

    def __init__(self, paths, file_size, **config):
        self.scheduler = Scheduler(paths, file_size, SchedulerConfig(**config))
        self.missing = RangeSet([ByteRange(1, file_size)])

    def plan(self, now):
        return [(p.path_id, p.span.start, p.span.end)
                for p in self.scheduler.plan(now, self.missing)]

    def deliver(self, path_id, start, end, now):
        span = ByteRange(start, end)
        newly = self.missing.remove(span)
        self.scheduler.on_chunk(DataChunk(path_id, 1, span), newly, now)
        return newly

    def metrics(self, path_id):
        return self.scheduler.metrics()[path_id]


def small(paths=("A", "B"), chunks=20, **config):
    """Four-chunk initial windows split into two-chunk requests."""
    config.setdefault("initial_window_chunks", 4)
    config.setdefault("requests_per_window", 2)
    return Harness(paths, chunks * CHUNK, **config)


class InitialPlanTest(unittest.TestCase):
    def test_fills_each_path_window_with_disjoint_aligned_ranges(self):
        h = small()
        self.assertEqual(h.plan(0.0), [
            ("A", 1, 1440), ("A", 1441, 2880),
            ("B", 2881, 4320), ("B", 4321, 5760),
        ])
        self.assertEqual(h.metrics("A").in_flight_bytes, 2880)
        self.assertEqual(h.scheduler.next_deadline(), 1.0)

    def test_last_request_stops_at_end_of_file(self):
        h = Harness(["A", "B"], 2 * CHUNK + 100,
                    initial_window_chunks=4, requests_per_window=2)
        self.assertEqual(h.plan(0.0), [("A", 1, 1440), ("A", 1441, 1540)])

    def test_plans_nothing_when_windows_are_full(self):
        h = small()
        h.plan(0.0)
        self.assertEqual(h.plan(0.5), [])

    def test_plans_nothing_once_file_is_covered(self):
        h = small(chunks=1)
        self.assertEqual(h.plan(0.0), [("A", 1, 720)])
        h.deliver("A", 1, 720, 0.1)
        self.assertEqual(h.plan(0.1), [])
        self.assertIsNone(h.scheduler.next_deadline())


class CompletionTest(unittest.TestCase):
    def test_completed_request_frees_window_for_next_unassigned_range(self):
        h = small()
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.10)
        h.deliver("A", 721, 1440, 0.11)
        self.assertEqual(h.metrics("A").in_flight_bytes, 1440)
        self.assertEqual(h.plan(0.11), [("A", 5761, 7200)])

    def test_metrics_count_requests_and_unique_bytes(self):
        h = small()
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.10)
        metrics = h.metrics("A")
        self.assertEqual(metrics.requests, 2)
        self.assertEqual(metrics.requested_bytes, 2880)
        self.assertEqual(metrics.unique_bytes, 720)
        self.assertEqual(metrics.received_bytes, 720)
        self.assertEqual(metrics.duplicate_bytes, 0)


class RttTest(unittest.TestCase):
    def test_estimator_follows_rfc_6298(self):
        h = small(paths=("A",))
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.1)
        metrics = h.metrics("A")
        self.assertAlmostEqual(metrics.srtt, 0.1)
        self.assertAlmostEqual(metrics.rto, 0.3)
        h.deliver("A", 1441, 2160, 0.2)
        metrics = h.metrics("A")
        self.assertAlmostEqual(metrics.srtt, 0.1125)
        self.assertAlmostEqual(metrics.rto, 0.1125 + 4 * 0.0625)
        self.assertAlmostEqual(metrics.min_rtt, 0.1)

    def test_rto_never_drops_below_minimum(self):
        h = small(paths=("A",))
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.001)
        self.assertEqual(h.metrics("A").rto, 0.2)


class LossTest(unittest.TestCase):
    def test_timeout_retries_unreceived_bytes_without_backoff_on_live_path(self):
        h = small()
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.1)  # RTO becomes 0.3
        deadline = h.scheduler.next_deadline()
        self.assertAlmostEqual(deadline, 0.3)
        self.assertEqual(h.plan(deadline), [("A", 1441, 2880)])
        metrics = h.metrics("A")
        self.assertEqual(metrics.timeouts, 1)
        self.assertEqual(metrics.retried_bytes, 1440)
        self.assertAlmostEqual(metrics.rto, 0.3)

    def test_retried_request_gives_no_rtt_sample(self):
        h = small()
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.1)
        h.plan(h.scheduler.next_deadline())  # 1441-2880 retried on A
        h.deliver("A", 1441, 2160, 0.35)
        self.assertAlmostEqual(h.metrics("A").srtt, 0.1)

    def test_hole_is_retried_soon_after_final_datagram_arrives(self):
        h = small(initial_window_chunks=6)  # three-chunk requests
        self.assertEqual(h.plan(0.0)[0], ("A", 1, 2160))
        h.deliver("A", 1, 720, 0.10)
        h.deliver("A", 1441, 2160, 0.12)  # 721-1440 was lost
        deadline = h.scheduler.next_deadline()
        self.assertAlmostEqual(deadline, 0.14)
        self.assertEqual(h.plan(deadline), [("A", 721, 1440)])
        self.assertEqual(h.metrics("A").timeouts, 1)
        self.assertAlmostEqual(h.metrics("A").rto, 0.3)

    def test_silent_path_backs_off_and_probes_one_chunk_from_end(self):
        h = small()
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.10)
        h.deliver("A", 721, 1440, 0.11)
        plans = h.plan(1.0)  # B never answered; A's second request also expired
        self.assertEqual(plans, [("A", 1441, 2880), ("A", 2881, 4320), ("B", 13681, 14400)])
        self.assertEqual(h.metrics("B").timeouts, 2)
        self.assertAlmostEqual(h.metrics("B").rto, 2.0)
        self.assertEqual(h.plan(1.2), [])  # one probe at a time

    def test_path_that_recovers_resets_backoff(self):
        h = small()
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.10)
        h.deliver("A", 721, 1440, 0.11)
        h.plan(1.0)
        h.deliver("B", 13681, 14400, 1.5)
        self.assertAlmostEqual(h.metrics("B").srtt, 0.5)
        self.assertAlmostEqual(h.metrics("B").rto, 1.5)

    @staticmethod
    def _overtake():
        """Request 1441-2880 (sent at 0) is overtaken by 2881-4320 (sent at 0.06)."""
        h = small(paths=("A",))
        h.plan(0.0)
        h.deliver("A", 1, 720, 0.05)
        h.deliver("A", 721, 1440, 0.06)
        assert h.plan(0.06) == [("A", 2881, 4320)]
        h.deliver("A", 2881, 3600, 0.07)
        return h

    def test_request_overtaken_by_a_newer_one_is_retried_after_grace(self):
        h = self._overtake()
        self.assertAlmostEqual(h.scheduler.next_deadline(), 0.09)
        self.assertEqual(h.plan(h.scheduler.next_deadline()), [("A", 1441, 2880)])

    def test_overtaken_request_that_still_delivers_turns_order_detection_off(self):
        h = self._overtake()
        h.deliver("A", 1441, 2160, 0.08)  # the server interleaved the two requests
        self.assertGreater(h.scheduler.next_deadline(), 0.2)  # RTO, not the 0.02 s grace
        self.assertTrue(all(start > 2880 for _, start, _ in h.plan(0.1)))
        h.deliver("A", 3601, 4320, 0.11)
        h.plan(0.11)
        h.deliver("A", 4321, 5040, 0.12)  # overtakes 1441-2880 again
        self.assertGreater(h.scheduler.next_deadline(), 0.2)
        self.assertTrue(all(start > 2880 for _, start, _ in h.plan(0.15)))
        self.assertEqual(h.metrics("A").timeouts, 0)

    def test_unmatched_chunk_counts_as_late(self):
        h = small()
        h.plan(0.0)
        newly = h.deliver("B", 10081, 10800, 0.2)
        self.assertEqual(newly, 720)
        metrics = h.metrics("B")
        self.assertEqual(metrics.late_chunks, 1)
        self.assertEqual(metrics.unique_bytes, 720)
        self.assertIsNone(metrics.srtt)


class EndgameTest(unittest.TestCase):
    def setUp(self):
        self.h = small(chunks=8)
        self.assertEqual(self.h.plan(0.0), [
            ("A", 1, 1440), ("A", 1441, 2880),
            ("B", 2881, 4320), ("B", 4321, 5760),
        ])
        for index, start in enumerate(range(2881, 5761, CHUNK)):
            self.h.deliver("B", start, start + CHUNK - 1, 0.05 + index / 100)

    def test_idle_fast_path_duplicates_slow_path_requests(self):
        self.assertEqual(self.h.plan(0.08), [("B", 1, 1440), ("B", 1441, 2880)])
        self.assertEqual(self.h.metrics("B").retried_bytes, 2880)
        self.assertEqual(self.h.plan(0.09), [])  # bytes already duplicated on B stay single

    def test_requests_covered_by_other_path_are_retired(self):
        h = self.h
        h.plan(0.08)
        h.deliver("B", 1, 720, 0.10)
        h.deliver("B", 721, 1440, 0.11)
        h.plan(0.11)
        self.assertEqual(h.metrics("A").in_flight_bytes, 1440)
        h.deliver("B", 1441, 2160, 0.12)
        h.deliver("B", 2161, 2880, 0.13)
        self.assertEqual(h.plan(0.13), [])
        self.assertEqual(h.metrics("A").in_flight_bytes, 0)
        self.assertIsNone(h.scheduler.next_deadline())
        self.assertEqual(h.deliver("A", 1, 720, 0.5), 0)
        self.assertEqual(h.metrics("A").late_chunks, 1)
        self.assertEqual(h.metrics("A").duplicate_bytes, 720)

    def test_no_duplicate_when_other_path_would_finish_first(self):
        h = small(chunks=4)
        self.assertEqual(h.plan(0.0), [("A", 1, 1440), ("A", 1441, 2880)])


class RateTest(unittest.TestCase):
    def test_window_follows_measured_delivery_rate(self):
        h = small(paths=("A",), chunks=100, queue_target=0.25)
        h.plan(0.0)
        for index in range(8):  # 7 chunks over 7/64 s after the first
            start = 50 * CHUNK + index * CHUNK + 1
            h.deliver("A", start, start + CHUNK - 1, index / 64)
        metrics = h.metrics("A")
        self.assertEqual(metrics.throughput, 46080.0)
        self.assertEqual(metrics.window_bytes, 2 * 46080 // 4)

    def test_idle_gaps_do_not_count_against_the_rate(self):
        h = small(paths=("A",), chunks=100, queue_target=0.25)
        h.plan(0.0)
        for index in range(4):  # both requests finish, then the path sits idle
            h.deliver("A", index * CHUNK + 1, (index + 1) * CHUNK, index / 64)
        self.assertIsNone(h.metrics("A").throughput)
        self.assertEqual(h.plan(1.0), [("A", 2881, 4320), ("A", 4321, 5760)])
        for index in range(4):  # the first chunk after the gap only ends the gap
            start = 2880 + index * CHUNK + 1
            h.deliver("A", start, start + CHUNK - 1, 1.125 + index / 64)
        h.deliver("A", 50 * CHUNK + 1, 51 * CHUNK, 1.125 + 4 / 64)
        self.assertEqual(h.metrics("A").throughput, 7 * CHUNK / (7 / 64))

    def test_faster_path_gets_larger_requests(self):
        h = small(paths=("A", "B"), chunks=200, queue_target=0.25)
        h.plan(0.0)
        for index in range(8):
            start = 100 * CHUNK + index * CHUNK + 1
            h.deliver("B", start, start + CHUNK - 1, index / 64)
        self.assertGreater(h.metrics("B").throughput, 0)
        self.assertIsNone(h.metrics("A").throughput)
        self.assertEqual(h.plan(0.2), [("B", 5761, 17280)])


class ValidationTest(unittest.TestCase):
    def test_rejects_bad_construction(self):
        with self.assertRaises(ValueError):
            Scheduler([], 100)
        with self.assertRaises(ValueError):
            Scheduler(["A", "A"], 100)
        with self.assertRaises(ValueError):
            Scheduler(["A"], 0)
        with self.assertRaises(ValueError):
            SchedulerConfig(min_rto=2.0, max_rto=1.0)

    def test_rejects_ranges_outside_file(self):
        scheduler = Scheduler(["A"], 1000)
        with self.assertRaises(ValueError):
            scheduler.plan(0.0, [ByteRange(1, 1001)])
        with self.assertRaises(ValueError):
            scheduler.on_chunk(DataChunk("A", 1, ByteRange(990, 1010)), 0, 0.0)

    def test_rejects_unknown_path_and_bad_coverage(self):
        scheduler = Scheduler(["A"], 1000)
        with self.assertRaises(ValueError):
            scheduler.on_chunk(DataChunk("Z", 1, ByteRange(1, 10)), 10, 0.0)
        with self.assertRaises(ValueError):
            scheduler.on_chunk(DataChunk("A", 1, ByteRange(1, 10)), 11, 0.0)


class DeterminismTest(unittest.TestCase):
    def script(self):
        h = small()
        log = [h.plan(0.0)]
        h.deliver("A", 1, 720, 0.1)
        log.append(h.plan(0.1))
        log.append(h.plan(0.3))
        log.append(h.plan(1.0))
        return log, h.scheduler.metrics()

    def test_same_events_give_same_plans_and_metrics(self):
        self.assertEqual(self.script(), self.script())


if __name__ == "__main__":
    unittest.main()
