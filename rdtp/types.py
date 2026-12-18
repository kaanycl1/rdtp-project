"""Shared value types from INTERFACES.md."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Hashable, Optional

PathId = Hashable
"""Stable identifier for one UDP connection, such as ``"A"`` or ``0``."""


@dataclass(frozen=True, order=True)
class ByteRange:
    """One-based, inclusive byte range, as used on the wire."""

    start: int
    end: int

    def __post_init__(self) -> None:
        if self.start < 1 or self.end < self.start:
            raise ValueError(f"invalid byte range {self.start}-{self.end}")

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    def contains(self, other: "ByteRange") -> bool:
        return self.start <= other.start and other.end <= self.end

    def __str__(self) -> str:
        return f"{self.start}-{self.end}"


@dataclass(frozen=True)
class DataChunk:
    """A validated data datagram, with the payload trimmed to ``span``."""

    path_id: PathId
    file_id: int
    span: ByteRange
    payload: bytes = b""


@dataclass(frozen=True)
class RequestPlan:
    """A data request the scheduler wants sent on ``path_id``.

    ``deadline`` is the absolute monotonic time the scheduler assigned when it
    issued the request. It is informational: the scheduler tracks deadlines
    itself and may extend them as data arrives.
    """

    path_id: PathId
    span: ByteRange
    deadline: float


@dataclass(frozen=True)
class PathMetrics:
    """Snapshot of one path's counters and estimates."""

    unique_bytes: int
    """Bytes this path covered first."""
    received_bytes: int
    """All payload bytes received on this path, duplicates included."""
    requested_bytes: int
    requests: int
    timeouts: int
    """Requests retired before all of their bytes arrived."""
    retried_bytes: int
    """Requested bytes that had already been requested on some path."""
    late_chunks: int
    """Chunks that matched no outstanding request, such as replies to expired requests."""
    in_flight_bytes: int
    window_bytes: int
    srtt: Optional[float]
    min_rtt: Optional[float]
    rto: float
    throughput: Optional[float]
    """Estimated delivery rate in bytes per second."""
    last_rtt: Optional[float] = None
    """Most recent RTT sample."""
    mean_rtt: Optional[float] = None
    """Mean of all RTT samples."""
    late_bytes: int = 0
    """Payload bytes of late chunks."""
    expired_bytes: int = 0
    """Bytes still missing when their request timed out."""

    @property
    def duplicate_bytes(self) -> int:
        return self.received_bytes - self.unique_bytes

    @property
    def lost_bytes(self) -> int:
        """Bytes that timed out and never arrived late, as far as this path can tell."""
        return max(0, self.expired_bytes - self.late_bytes)

    @property
    def loss_rate(self) -> float:
        """Share of requested bytes that were lost."""
        return self.lost_bytes / self.requested_bytes if self.requested_bytes else 0.0
