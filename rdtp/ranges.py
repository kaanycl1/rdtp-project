"""Sorted set of disjoint one-based inclusive byte ranges."""
from __future__ import annotations

import bisect
from typing import Iterable, Iterator, List

from .types import ByteRange


class RangeSet:
    """A set of bytes stored as sorted, disjoint, merged ``ByteRange`` values.

    Adjacent ranges merge, so ``1-720`` plus ``721-1440`` is stored as ``1-1440``.
    """

    __slots__ = ("_starts", "_ends", "_total")

    def __init__(self, ranges: Iterable[ByteRange] = ()) -> None:
        self._starts: List[int] = []
        self._ends: List[int] = []
        self._total = 0
        for span in ranges:
            self.add(span)

    def add(self, span: ByteRange) -> int:
        """Add ``span`` and return how many of its bytes were not already present."""
        start, end = span.start, span.end
        first = bisect.bisect_left(self._ends, start - 1)
        last = first
        overlap = 0
        merged_start, merged_end = start, end
        while last < len(self._starts) and self._starts[last] <= end + 1:
            low, high = self._starts[last], self._ends[last]
            overlap += max(0, min(high, end) - max(low, start) + 1)
            merged_start = min(merged_start, low)
            merged_end = max(merged_end, high)
            last += 1
        self._starts[first:last] = [merged_start]
        self._ends[first:last] = [merged_end]
        added = span.length - overlap
        self._total += added
        return added

    def remove(self, span: ByteRange) -> int:
        """Remove ``span`` and return how many of its bytes were present."""
        start, end = span.start, span.end
        first = bisect.bisect_left(self._ends, start)
        last = first
        removed = 0
        kept_starts: List[int] = []
        kept_ends: List[int] = []
        while last < len(self._starts) and self._starts[last] <= end:
            low, high = self._starts[last], self._ends[last]
            removed += min(high, end) - max(low, start) + 1
            if low < start:
                kept_starts.append(low)
                kept_ends.append(start - 1)
            if high > end:
                kept_starts.append(end + 1)
                kept_ends.append(high)
            last += 1
        self._starts[first:last] = kept_starts
        self._ends[first:last] = kept_ends
        self._total -= removed
        return removed

    def intersection(self, span: ByteRange) -> List[ByteRange]:
        """Return the parts of ``span`` that are in this set, in order."""
        index = bisect.bisect_left(self._ends, span.start)
        parts = []
        while index < len(self._starts) and self._starts[index] <= span.end:
            parts.append(ByteRange(max(self._starts[index], span.start),
                                   min(self._ends[index], span.end)))
            index += 1
        return parts

    def overlaps(self, span: ByteRange) -> bool:
        index = bisect.bisect_left(self._ends, span.start)
        return index < len(self._starts) and self._starts[index] <= span.end

    def copy(self) -> "RangeSet":
        clone = RangeSet()
        clone._starts = list(self._starts)
        clone._ends = list(self._ends)
        clone._total = self._total
        return clone

    @property
    def total(self) -> int:
        """Number of bytes in the set."""
        return self._total

    def first(self) -> ByteRange:
        return ByteRange(self._starts[0], self._ends[0])

    def last(self) -> ByteRange:
        return ByteRange(self._starts[-1], self._ends[-1])

    def __iter__(self) -> Iterator[ByteRange]:
        for start, end in zip(self._starts, self._ends):
            yield ByteRange(start, end)

    def __len__(self) -> int:
        """Number of disjoint ranges, not bytes. Use ``total`` for bytes."""
        return len(self._starts)

    def __bool__(self) -> bool:
        return bool(self._starts)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, RangeSet):
            return NotImplemented
        return self._starts == other._starts and self._ends == other._ends

    def __repr__(self) -> str:
        return "RangeSet([" + ", ".join(str(span) for span in self) + "])"
