"""Deterministic discrete-event model of the course test bed.

Each simulated path stands for one server port behind the course shaping in
``upstream/FileListServer/tc``. Requests reach the server instantly, because the
course filters shape only server replies. The server answers each data request
with back-to-back 730-byte datagrams. The reply direction applies the current
phase's random loss, rate limit, and one-way delay, in FIFO order.

The model is for scheduler tests and benchmarks, not for protocol correctness.
"""
from __future__ import annotations

import heapq
import math
import random
import re
from dataclasses import dataclass
from typing import Iterator, List, Mapping, Optional, Sequence

from .ranges import RangeSet
from .scheduler import CHUNK_SIZE, Scheduler, SchedulerConfig
from .types import ByteRange, DataChunk, PathId, PathMetrics

HEADER_SIZE = 10
DATAGRAM_SIZE = HEADER_SIZE + CHUNK_SIZE
"""The server always sends a full payload buffer, even for a short final chunk."""


@dataclass(frozen=True)
class Phase:
    duration: float
    """Seconds. Use ``math.inf`` for a phase that never ends."""
    rate: float = math.inf
    """Bytes per second in the reply direction."""
    delay: float = 0.0
    """One-way delay in seconds."""
    loss: float = 0.0
    """Probability in [0, 1] that a reply datagram is dropped."""


class Link:
    """Reply direction of one path, with seeded loss and a FIFO rate limit."""

    def __init__(self, phases: Sequence[Phase], seed: int = 0, offset: float = 0.0,
                 cycle: bool = True) -> None:
        if not phases:
            raise ValueError("a link needs at least one phase")
        self.phases = list(phases)
        self.offset = offset
        self.cycle = cycle
        self.cycle_length = sum(phase.duration for phase in self.phases)
        self._rng = random.Random(seed)
        self._free_at = 0.0

    @classmethod
    def static(cls, rate: float = math.inf, delay: float = 0.0, loss: float = 0.0,
               seed: int = 0) -> "Link":
        return cls([Phase(math.inf, rate, delay, loss)], seed=seed)

    def phase_at(self, time: float) -> Phase:
        time += self.offset
        if self.cycle and math.isfinite(self.cycle_length) and self.cycle_length > 0:
            time %= self.cycle_length
        for phase in self.phases:
            if time < phase.duration:
                return phase
            time -= phase.duration
        return self.phases[-1]

    def send(self, now: float, size: int = DATAGRAM_SIZE) -> Optional[float]:
        """Queue one reply datagram at ``now``. Return its arrival time, or ``None`` if lost."""
        if self._rng.random() < self.phase_at(now).loss:
            return None
        start = max(now, self._free_at)
        phase = self.phase_at(start)
        self._free_at = start + (size / phase.rate if math.isfinite(phase.rate) else 0.0)
        return self._free_at + phase.delay


_RATE_UNITS = {
    # tc compares suffixes case-insensitively, so "Kbps" means kilobytes per second.
    "bit": 1 / 8, "kbit": 1e3 / 8, "mbit": 1e6 / 8, "gbit": 1e9 / 8,
    "bps": 1.0, "kbps": 1e3, "mbps": 1e6, "gbps": 1e9,
}
_TIME_UNITS = {"s": 1.0, "sec": 1.0, "ms": 1e-3, "msec": 1e-3, "us": 1e-6, "usec": 1e-6}


def parse_rate(text: str) -> float:
    """Convert a tc rate such as ``100Kbps`` or ``8mbit`` to bytes per second."""
    match = re.fullmatch(r"([0-9.]+)([a-zA-Z]+)", text.strip())
    if not match or match.group(2).lower() not in _RATE_UNITS:
        raise ValueError(f"unsupported tc rate {text!r}")
    return float(match.group(1)) * _RATE_UNITS[match.group(2).lower()]


def parse_delay(text: str) -> float:
    match = re.fullmatch(r"([0-9.]+)([a-zA-Z]*)", text.strip())
    if not match or match.group(2).lower() not in _TIME_UNITS:
        raise ValueError(f"unsupported tc delay {text!r}")
    return float(match.group(1)) * _TIME_UNITS[match.group(2).lower()]


def parse_policy(text: str) -> List[Phase]:
    """Parse a course policy file. Each ``wait`` ends one phase with the settings so far.

    ``tc_policy.sh`` starts each class at 1024Mbps with no loss or delay.
    """
    rate, delay, loss = parse_rate("1024Mbps"), 0.0, 0.0
    phases = []
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        key, value = words[0], words[1]
        if key == "rate":
            rate = parse_rate(value)
        elif key == "delay":
            delay = parse_delay(value)
        elif key == "loss":
            loss = float(value.rstrip("%")) / 100
        elif key == "wait":
            phases.append(Phase(float(value), rate, delay, loss))
        else:
            raise ValueError(f"unknown policy command {key!r}")
    if not phases:
        raise ValueError("policy has no wait commands")
    return phases


@dataclass(frozen=True)
class SimResult:
    duration: float
    file_size: int
    metrics: Mapping[PathId, PathMetrics]

    @property
    def goodput(self) -> float:
        """File bytes per simulated second."""
        return self.file_size / self.duration if self.duration > 0 else math.inf

    def share(self, path_id: PathId) -> float:
        return self.metrics[path_id].unique_bytes / self.file_size

    @property
    def duplicate_bytes(self) -> int:
        return sum(m.duplicate_bytes for m in self.metrics.values())

    @property
    def retried_bytes(self) -> int:
        return sum(m.retried_bytes for m in self.metrics.values())

    @property
    def timeouts(self) -> int:
        return sum(m.timeouts for m in self.metrics.values())


def _chunks(span: ByteRange, size: int) -> Iterator[ByteRange]:
    start = span.start
    while start <= span.end:
        end = min(start + size - 1, span.end)
        yield ByteRange(start, end)
        start = end + 1


def simulate(links: Mapping[PathId, Link], file_size: int,
             config: Optional[SchedulerConfig] = None,
             time_limit: float = 10_000.0) -> SimResult:
    """Transfer one file over ``links`` with the real scheduler and simulated time.

    The loop mirrors the transfer loop in rdtp/client.py, with a perfect reassembler.
    """
    scheduler = Scheduler(list(links), file_size, config)
    chunk_size = scheduler.config.chunk_size
    missing = RangeSet([ByteRange(1, file_size)])
    events: list = []
    sequence = 0
    now = 0.0
    while missing:
        if now > time_limit:
            raise RuntimeError(f"{missing.total} bytes still missing after {time_limit} s")
        for request in scheduler.plan(now, missing):
            link = links[request.path_id]
            for part in _chunks(request.span, chunk_size):
                arrival = link.send(now)
                if arrival is not None:
                    heapq.heappush(events, (arrival, sequence, request.path_id, part))
                    sequence += 1
        deadline = scheduler.next_deadline()
        if events and (deadline is None or events[0][0] <= deadline):
            arrival, _, path_id, span = heapq.heappop(events)
            now = max(now, arrival)
            scheduler.on_chunk(DataChunk(path_id, 1, span), missing.remove(span), now)
        elif deadline is not None:
            now = max(now, deadline)
        else:
            raise RuntimeError("scheduler stalled with nothing in flight")
    return SimResult(now, file_size, scheduler.metrics())
