import unittest

from rdtp.ranges import RangeSet
from rdtp.types import ByteRange as R


def spans(range_set):
    return [(span.start, span.end) for span in range_set]


class ByteRangeTest(unittest.TestCase):
    def test_length_is_inclusive(self):
        self.assertEqual(R(1, 1).length, 1)
        self.assertEqual(R(721, 1440).length, 720)

    def test_rejects_zero_and_reversed_ranges(self):
        with self.assertRaises(ValueError):
            R(0, 5)
        with self.assertRaises(ValueError):
            R(10, 9)


class RangeSetTest(unittest.TestCase):
    def test_add_merges_overlapping_and_adjacent_ranges(self):
        ranges = RangeSet()
        self.assertEqual(ranges.add(R(1, 720)), 720)
        self.assertEqual(ranges.add(R(1441, 2160)), 720)
        self.assertEqual(spans(ranges), [(1, 720), (1441, 2160)])
        self.assertEqual(ranges.add(R(721, 1440)), 720)
        self.assertEqual(spans(ranges), [(1, 2160)])
        self.assertEqual(ranges.total, 2160)

    def test_add_returns_only_new_bytes(self):
        ranges = RangeSet([R(10, 20), R(30, 40)])
        self.assertEqual(ranges.add(R(15, 35)), 9)
        self.assertEqual(spans(ranges), [(10, 40)])
        self.assertEqual(ranges.add(R(12, 18)), 0)
        self.assertEqual(ranges.total, 31)

    def test_remove_splits_ranges_and_returns_removed_bytes(self):
        ranges = RangeSet([R(1, 100)])
        self.assertEqual(ranges.remove(R(10, 19)), 10)
        self.assertEqual(spans(ranges), [(1, 9), (20, 100)])
        self.assertEqual(ranges.remove(R(5, 25)), 11)
        self.assertEqual(spans(ranges), [(1, 4), (26, 100)])
        self.assertEqual(ranges.remove(R(200, 300)), 0)
        self.assertEqual(ranges.total, 79)

    def test_remove_everything_leaves_empty_set(self):
        ranges = RangeSet([R(1, 10), R(20, 30)])
        self.assertEqual(ranges.remove(R(1, 30)), 21)
        self.assertFalse(ranges)
        self.assertEqual(ranges.total, 0)

    def test_intersection_and_overlaps(self):
        ranges = RangeSet([R(1, 10), R(20, 30), R(40, 50)])
        self.assertEqual(ranges.intersection(R(5, 45)), [R(5, 10), R(20, 30), R(40, 45)])
        self.assertEqual(ranges.intersection(R(11, 19)), [])
        self.assertTrue(ranges.overlaps(R(10, 11)))
        self.assertFalse(ranges.overlaps(R(31, 39)))

    def test_copy_is_independent(self):
        ranges = RangeSet([R(1, 10)])
        clone = ranges.copy()
        clone.remove(R(1, 5))
        self.assertEqual(spans(ranges), [(1, 10)])
        self.assertEqual(spans(clone), [(6, 10)])
        self.assertEqual(ranges.first(), R(1, 10))
        self.assertEqual(clone.last(), R(6, 10))


if __name__ == "__main__":
    unittest.main()
