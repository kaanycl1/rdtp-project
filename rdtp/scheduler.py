"""Adaptive multipath range scheduler.

The scheduler decides which uncovered byte range to request on which path,
tracks every outstanding request and its deadline, and retries bytes that do not
arrive. It never touches sockets or the clock: the caller passes ``now`` in
monotonic seconds, which makes every decision reproducible in tests.

How it adapts:

* Work allocation is pull-based. Each path keeps a byte window of outstanding
  requests and takes the next unassigned range whenever its window has room, so
  a faster path drains its window sooner and carries more of the file.
* The window follows the path's measured delivery rate:
  ``gain * rate * (min_rtt + queue_target)``, clamped to configured bounds.
* Request deadlines follow RFC 6298 RTO estimates plus the time the path needs to
  deliver the bytes queued ahead of the request at its measured rate.
* Each path is a FIFO queue and the server sends a request's datagrams in order.
  Missing datagrams are therefore known lost, after a short grace period, once a
  later datagram of the same request arrives or a request sent clearly later on
  the same path starts delivering.
* A path that stays silent through a timeout backs off its RTO and halves its
  rate estimate, and then probes with one chunk taken from the end of the file.
* In the endgame, when every uncovered byte is already in flight, a path with
  spare window duplicates outstanding requests of other paths that are overdue
  or that it can finish sooner.

Per-datagram work does not grow with the number of outstanding requests: requests
are found through a chunk index, deadlines live in a heap, and unassigned bytes
are kept as a range set.
"""
from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Set, Tuple

from .ranges import RangeSet
from .types import ByteRange, DataChunk, PathId, PathMetrics, RequestPlan

CHUNK_SIZE = 720
"""Payload bytes per data datagram at the pinned server revision."""


@dataclass(frozen=True)
class SchedulerConfig:
    chunk_size: int = CHUNK_SIZE
    initial_rto: float = 1.0
    min_rto: float = 0.2
    max_rto: float = 5.0
    initial_window_chunks: int = 8
    min_window_chunks: int = 2
    max_window_chunks: int = 512
    max_request_chunks: int = 32
    requests_per_window: int = 4
    """Target number of requests outstanding per full window."""
    window_gain: float = 2.0
    queue_target: float = 0.15
    """Extra seconds of data, beyond the minimum RTT, to keep queued per path."""
    rate_alpha: float = 0.25
    rate_interval: float = 0.1
    """Minimum seconds per delivery-rate sample. The path's SRTT is used if larger."""
    min_rtt_window: float = 10.0
    """Seconds after which a stale minimum RTT sample is replaced."""
    reorder_grace: float = 0.02
    """Seconds to wait for a request's missing datagrams once later data shows they are lost."""
    order_margin: float = 0.005
    """A request sent this many seconds before another on the same path is assumed to
    be fully emitted by the server first, so the path delivers it first."""
    reorder_hold: float = 10.0
    """Seconds to stop order-based loss detection on a path after it delivered a
    request out of order. The server answers each request in its own thread, and
    the threads interleave whenever its socket buffer is full."""
    refresh_tolerance: float = 0.1
    """Relative RTO or rate change that triggers recomputing a path's deadlines."""
    endgame: bool = True

    def __post_init__(self) -> None:
        if self.chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        if not 0 < self.min_rto <= self.max_rto:
            raise ValueError("need 0 < min_rto <= max_rto")
        if self.initial_rto <= 0:
            raise ValueError("initial_rto must be positive")
        if not 1 <= self.min_window_chunks <= self.max_window_chunks:
            raise ValueError("need 1 <= min_window_chunks <= max_window_chunks")
        if self.initial_window_chunks < 1 or self.max_request_chunks < 1:
            raise ValueError("window and request sizes must be positive")
        if self.requests_per_window < 1:
            raise ValueError("requests_per_window must be positive")
        if not 0 < self.rate_alpha <= 1:
            raise ValueError("rate_alpha must be in (0, 1]")


@dataclass(eq=False)
class _Request:
    path: "_PathState"
    span: ByteRange
    sent_at: float
    ahead_bytes: int
    """Unreceived bytes already outstanding on the path when this request was sent."""
    is_retry: bool
    """Some bytes were requested on this path before, so a reply may belong to the
    earlier request and cannot be used as an RTT sample (Karn's algorithm)."""
    overlaps_earlier: bool
    """Some bytes were requested on any path before."""
    received: RangeSet = field(default_factory=RangeSet)
    last_rx: Optional[float] = None
    tail_rx: Optional[float] = None
    """When later data showed that the still-missing datagrams were lost."""
    overtaken: bool = False
    """``tail_rx`` was set because a newer request delivered first, not by this
    request's own final datagram."""
    duplicated: bool = False
    """Another path holds an endgame duplicate of some of these bytes."""
    deadline: float = 0.0
    live: bool = True

    @property
    def unreceived(self) -> int:
        return self.span.length - self.received.total


@dataclass(eq=False)
class _PathState:
    path_id: PathId
    index: int
    rto: float
    requests: List[_Request] = field(default_factory=list)
    """Outstanding requests in the order they were sent."""
    by_chunk: Dict[int, _Request] = field(default_factory=dict)
    """Outstanding request covering each chunk index on this path."""
    assigned: RangeSet = field(default_factory=RangeSet)
    """Spans of outstanding requests. Requests on one path never overlap."""
    requested: RangeSet = field(default_factory=RangeSet)
    in_flight: int = 0
    """Unreceived bytes of outstanding requests."""
    srtt: Optional[float] = None
    rttvar: float = 0.0
    min_rtt: Optional[float] = None
    min_rtt_at: float = 0.0
    last_rtt: Optional[float] = None
    rtt_sum: float = 0.0
    rtt_samples: int = 0
    backoff: float = 1.0
    rate: Optional[float] = None
    sample_start: Optional[float] = None
    sample_bytes: int = 0
    resumed: bool = False
    """The path was idle and has new work, so the next chunk ends an idle gap."""
    unordered_until: float = float("-inf")
    """Order-based loss detection is off on this path until this time."""
    reorderings: int = 0
    last_rx: Optional[float] = None
    refreshed_rto: float = 0.0
    refreshed_rate: Optional[float] = None
    unique_bytes: int = 0
    received_bytes: int = 0
    requested_bytes: int = 0
    request_count: int = 0
    timeouts: int = 0
    retried_bytes: int = 0
    late_chunks: int = 0
    late_bytes: int = 0
    expired_bytes: int = 0


class Scheduler:
    """Plans data requests across paths for one file transfer.

    Drive it from a single thread::

        while missing := reassembly.missing_ranges():
            for request in scheduler.plan(clock(), missing):
                send(request)
            received = transport.receive(scheduler.next_deadline())
            if received is a valid chunk:
                scheduler.on_chunk(chunk, reassembly.write_chunk(chunk), received.timestamp)

    ``on_chunk`` may be called for several datagrams before the next ``plan``.
    """

    def __init__(self, paths: Iterable[PathId], file_size: int,
                 config: Optional[SchedulerConfig] = None) -> None:
        self.config = config or SchedulerConfig()
        if file_size < 1:
            raise ValueError("file_size must be positive")
        self.file_size = file_size
        self._paths: Dict[PathId, _PathState] = {}
        for index, path_id in enumerate(paths):
            if path_id in self._paths:
                raise ValueError(f"duplicate path {path_id!r}")
            self._paths[path_id] = _PathState(path_id, index, rto=self.config.initial_rto,
                                              refreshed_rto=self.config.initial_rto)
        if not self._paths:
            raise ValueError("at least one path is required")
        self._requested = RangeSet()
        self._unassigned = RangeSet([ByteRange(1, file_size)])
        """Bytes in no outstanding request. Covered bytes are dropped lazily."""
        self._deadlines: List[Tuple[float, int, _Request]] = []
        self._sequence = itertools.count()
        self._maybe_covered: Set[_Request] = set()
        """Outstanding requests whose bytes another path may have covered."""
        self._wakeup: Optional[float] = None
        """When an endgame duplicate becomes worthwhile, if one is pending."""
        self._in_endgame = False
        """Every uncovered byte was already in flight at the last full plan."""

    # ------------------------------------------------------------------ API

    def plan(self, now: float, missing_ranges: Iterable[ByteRange]) -> List[RequestPlan]:
        """Expire overdue requests, then return new requests to send now.

        ``missing_ranges`` are the bytes not yet covered by reassembly, ideally as a
        ``RangeSet``. Every returned span lies inside them and inside no other
        outstanding request, except endgame duplicates, which deliberately overlap
        another path's request.
        """
        missing = (missing_ranges if isinstance(missing_ranges, RangeSet)
                   else RangeSet(missing_ranges))
        if missing and (missing.first().start < 1 or missing.last().end > self.file_size):
            raise ValueError("missing ranges fall outside the file")
        woken = self._wakeup is not None and self._wakeup <= now
        if woken:
            self._wakeup = None
        self._expire(now, missing)
        self._retire_covered(missing)
        if not missing:
            self._wakeup = None
            return []
        if not woken and not any(self._has_room(p, self._in_endgame)
                                 for p in self._paths.values()):
            return []
        if (not any(p.requests for p in self._paths.values())
                and self._first_unassigned(missing) is None):
            # Nothing is outstanding yet bytes are missing, so trust the caller.
            self._unassigned = missing.copy()

        plans: List[RequestPlan] = []
        for path in self._by_preference():
            while self._has_room(path):
                probing = path.backoff > 1
                if probing:
                    gap = self._last_unassigned(missing)
                    if gap is None:
                        break
                    span = self._carve(gap, self.config.chunk_size, from_end=True)
                else:
                    gap = self._first_unassigned(missing)
                    if gap is None:
                        break
                    span = self._carve(gap, self._request_bytes(path))
                self._unassigned.remove(span)
                plans.append(self._issue(path, span, now))

        self._in_endgame = self.config.endgame and self._first_unassigned(missing) is None
        self._wakeup = None
        if self._in_endgame:
            plans.extend(self._endgame(now, missing))
        return plans

    def on_chunk(self, chunk: DataChunk, newly_covered: int, now: float) -> None:
        """Record a validated data chunk received on ``chunk.path_id``.

        ``newly_covered`` is the number of its bytes that reassembly had not
        covered before. Chunks for expired requests are counted but cannot
        produce RTT samples.
        """
        path = self._paths.get(chunk.path_id)
        if path is None:
            raise ValueError(f"unknown path {chunk.path_id!r}")
        span = chunk.span
        if span.end > self.file_size:
            raise ValueError(f"chunk {span} extends past the file")
        if not 0 <= newly_covered <= span.length:
            raise ValueError("newly_covered must be between 0 and the chunk length")

        changed = self._sample_rate(path, span.length, now)
        path.received_bytes += span.length
        path.unique_bytes += newly_covered
        path.last_rx = now
        force = path.backoff != 1.0
        path.backoff = 1.0

        request = self._find(path, span)
        if newly_covered:
            self._note_cross_coverage(path, span)
        if request is None:
            path.late_chunks += 1
            path.late_bytes += span.length
        else:
            first_progress = request.last_rx is None
            added = request.received.add(span)
            if added:
                path.in_flight -= added
                request.last_rx = now
                if request.overtaken:
                    self._distrust_order(path, now)
                if first_progress:
                    if not request.is_retry:
                        self._sample_rtt(path, now - request.sent_at, now)
                        changed = True
                    self._mark_overtaken(request, now)
                if request.unreceived == 0:
                    self._retire(request)
                else:
                    if span.end == request.span.end:
                        request.tail_rx = now
                        request.overtaken = False
                    self._set_deadline(request)
        if changed or force:
            self._refresh(path, force)

    def next_deadline(self) -> Optional[float]:
        """When ``plan`` must run again even if no data arrives.

        This is the earliest outstanding request deadline, or an earlier endgame
        wake-up. It is ``None`` only when nothing is outstanding.
        """
        heap = self._deadlines
        while heap and self._stale(heap[0]):
            heapq.heappop(heap)
        times = [heap[0][0]] if heap else []
        if self._wakeup is not None:
            times.append(self._wakeup)
        return min(times) if times else None

    def metrics(self) -> Mapping[PathId, PathMetrics]:
        return {
            path.path_id: PathMetrics(
                unique_bytes=path.unique_bytes,
                received_bytes=path.received_bytes,
                requested_bytes=path.requested_bytes,
                requests=path.request_count,
                timeouts=path.timeouts,
                retried_bytes=path.retried_bytes,
                late_chunks=path.late_chunks,
                late_bytes=path.late_bytes,
                expired_bytes=path.expired_bytes,
                in_flight_bytes=path.in_flight,
                window_bytes=self._window(path),
                srtt=path.srtt,
                min_rtt=path.min_rtt,
                rto=path.rto,
                last_rtt=path.last_rtt,
                mean_rtt=path.rtt_sum / path.rtt_samples if path.rtt_samples else None,
                throughput=path.rate,
            )
            for path in self._paths.values()
        }

    # ------------------------------------------------------------ estimates

    def _rto(self, path: _PathState) -> float:
        cfg = self.config
        if path.srtt is None:
            base = cfg.initial_rto
        else:
            base = max(cfg.min_rto, path.srtt + 4 * path.rttvar)
        return min(cfg.max_rto, base * path.backoff)

    def _refresh(self, path: _PathState, force: bool = False) -> None:
        """Update the path's RTO and, after a large enough change, its deadlines."""
        path.rto = self._rto(path)
        tolerance = self.config.refresh_tolerance
        old_rate, rate = path.refreshed_rate, path.rate
        rate_moved = (old_rate is None) != (rate is None) or (
            rate is not None and abs(rate - old_rate) > tolerance * old_rate)
        if force or rate_moved or abs(path.rto - path.refreshed_rto) > tolerance * path.refreshed_rto:
            path.refreshed_rto = path.rto
            path.refreshed_rate = rate
            for request in path.requests:
                self._set_deadline(request)

    def _window(self, path: _PathState) -> int:
        cfg = self.config
        if path.rate is None:
            chunks = cfg.initial_window_chunks
        else:
            seconds = (path.min_rtt or 0.0) + cfg.queue_target
            chunks = int(cfg.window_gain * path.rate * seconds) // cfg.chunk_size
        chunks = max(cfg.min_window_chunks, min(cfg.max_window_chunks, chunks))
        return chunks * cfg.chunk_size

    def _request_bytes(self, path: _PathState) -> int:
        cfg = self.config
        chunks = self._window(path) // cfg.chunk_size // cfg.requests_per_window
        return max(1, min(cfg.max_request_chunks, chunks)) * cfg.chunk_size

    def _transfer_time(self, path: _PathState, size: int) -> float:
        return size / path.rate if path.rate else 0.0

    def _deadline(self, request: _Request) -> float:
        path = request.path
        rto = path.rto
        deadline = request.sent_at + rto + self._transfer_time(
            path, request.ahead_bytes + request.span.length)
        if request.last_rx is not None:
            deadline = max(deadline, request.last_rx + rto
                           + self._transfer_time(path, request.unreceived))
        if request.tail_rx is not None:
            deadline = min(deadline, request.tail_rx + self.config.reorder_grace)
        return deadline

    def _eta(self, request: _Request) -> float:
        """Expected completion time of ``request``, without timeout slack."""
        path = request.path
        rtt = path.srtt if path.srtt is not None else path.rto
        eta = request.sent_at + rtt + self._transfer_time(
            path, request.ahead_bytes + request.span.length)
        if request.last_rx is not None:
            eta = max(eta, request.last_rx + self._transfer_time(path, request.unreceived))
        return eta

    def _sample_rtt(self, path: _PathState, rtt: float, now: float) -> None:
        rtt = max(rtt, 0.0)
        path.last_rtt = rtt
        path.rtt_sum += rtt
        path.rtt_samples += 1
        if path.srtt is None:
            path.srtt = rtt
            path.rttvar = rtt / 2
        else:
            path.rttvar = 0.75 * path.rttvar + 0.25 * abs(path.srtt - rtt)
            path.srtt = 0.875 * path.srtt + 0.125 * rtt
        if (path.min_rtt is None or rtt <= path.min_rtt
                or now - path.min_rtt_at > self.config.min_rtt_window):
            path.min_rtt = rtt
            path.min_rtt_at = now

    def _sample_rate(self, path: _PathState, size: int, now: float) -> bool:
        """Accumulate delivered bytes. Return whether the rate estimate changed.

        Time while the path had no outstanding request does not count, so a path
        the scheduler left idle is not mistaken for a slow one.
        """
        if path.sample_start is None:
            path.sample_start = now
            path.sample_bytes = 0
            path.resumed = False
            return False
        if path.resumed:
            path.resumed = False
            path.sample_start += max(0.0, now - (path.last_rx or path.sample_start))
            return False
        path.sample_bytes += size
        elapsed = now - path.sample_start
        if elapsed > 0 and elapsed >= max(self.config.rate_interval, path.srtt or 0.0):
            sample = path.sample_bytes / elapsed
            alpha = self.config.rate_alpha
            path.rate = sample if path.rate is None else (1 - alpha) * path.rate + alpha * sample
            path.sample_start = now
            path.sample_bytes = 0
            return True
        return False

    # ------------------------------------------------------------ bookkeeping

    def _set_deadline(self, request: _Request) -> None:
        request.deadline = self._deadline(request)
        heapq.heappush(self._deadlines, (request.deadline, next(self._sequence), request))
        live = sum(len(path.requests) for path in self._paths.values())
        if len(self._deadlines) > 4 * live + 64:
            self._deadlines = [(r.deadline, next(self._sequence), r)
                               for path in self._paths.values() for r in path.requests]
            heapq.heapify(self._deadlines)

    @staticmethod
    def _stale(entry: Tuple[float, int, _Request]) -> bool:
        deadline, _, request = entry
        return not request.live or request.deadline != deadline

    def _chunk_indexes(self, span: ByteRange) -> range:
        size = self.config.chunk_size
        return range((span.start - 1) // size, (span.end - 1) // size + 1)

    def _find(self, path: _PathState, span: ByteRange) -> Optional[_Request]:
        size = self.config.chunk_size
        request = path.by_chunk.get((span.start - 1) // size)
        if request is not None and request.span.contains(span):
            return request
        if (span.start - 1) % size == 0:
            return None  # aligned chunks are always indexed by their own request
        return next((r for r in path.requests if r.span.contains(span)), None)

    def _note_cross_coverage(self, path: _PathState, span: ByteRange) -> None:
        for other in self._paths.values():
            if other is path:
                continue
            for index in {self._chunk_indexes(span)[0], self._chunk_indexes(span)[-1]}:
                request = other.by_chunk.get(index)
                if request is not None and request.span.start <= span.end \
                        and span.start <= request.span.end:
                    self._maybe_covered.add(request)

    def _first_unassigned(self, missing: RangeSet) -> Optional[ByteRange]:
        """First unassigned range that is still missing, dropping covered bytes."""
        while self._unassigned:
            gap = self._unassigned.first()
            parts = missing.intersection(gap)
            if not parts:
                self._unassigned.remove(gap)
                continue
            if parts[0].start > gap.start:
                self._unassigned.remove(ByteRange(gap.start, parts[0].start - 1))
            return parts[0]
        return None

    def _last_unassigned(self, missing: RangeSet) -> Optional[ByteRange]:
        while self._unassigned:
            gap = self._unassigned.last()
            parts = missing.intersection(gap)
            if not parts:
                self._unassigned.remove(gap)
                continue
            if parts[-1].end < gap.end:
                self._unassigned.remove(ByteRange(parts[-1].end + 1, gap.end))
            return parts[-1]
        return None

    # ------------------------------------------------------------ lifecycle

    def _has_room(self, path: _PathState, endgame: bool = False) -> bool:
        """Whether ``path`` may take another request now. An idle path always may.

        In the endgame one chunk of room is enough for a duplicate.
        """
        if not path.requests:
            return True
        if path.backoff > 1:
            return False
        need = self.config.chunk_size if endgame else self._request_bytes(path)
        return self._window(path) - path.in_flight >= need

    def _by_preference(self) -> List[_PathState]:
        return sorted(self._paths.values(), key=lambda p: (-(p.rate or 0.0), p.index))

    def _carve(self, gap: ByteRange, size: int, from_end: bool = False) -> ByteRange:
        """Take up to ``size`` bytes from one end of ``gap``, aligned to chunks."""
        chunk = self.config.chunk_size
        chunks = max(1, size // chunk)
        if from_end:
            start = ((gap.end - 1) // chunk - (chunks - 1)) * chunk + 1
            return ByteRange(max(start, gap.start), gap.end)
        end = ((gap.start - 1) // chunk + chunks) * chunk
        return ByteRange(gap.start, min(end, gap.end))

    def _issue(self, path: _PathState, span: ByteRange, now: float) -> RequestPlan:
        retried = span.length - self._requested.add(span)
        request = _Request(path, span, now, path.in_flight,
                           is_retry=path.requested.overlaps(span), overlaps_earlier=retried > 0)
        path.requested.add(span)
        if not path.requests:
            path.resumed = True
        path.requests.append(request)
        path.assigned.add(span)
        for index in self._chunk_indexes(span):
            path.by_chunk[index] = request
        path.in_flight += span.length
        path.request_count += 1
        path.requested_bytes += span.length
        path.retried_bytes += retried
        self._set_deadline(request)
        return RequestPlan(path.path_id, span, request.deadline)

    def _retire(self, request: _Request, missing: Optional[RangeSet] = None) -> None:
        """Forget ``request``. Its still-missing bytes become unassigned again."""
        path = request.path
        request.live = False
        path.requests.remove(request)
        path.assigned.remove(request.span)
        for index in self._chunk_indexes(request.span):
            if path.by_chunk.get(index) is request:
                del path.by_chunk[index]
        path.in_flight -= request.unreceived
        self._maybe_covered.discard(request)
        if missing is None or request.unreceived == 0:
            return
        free = RangeSet(missing.intersection(request.span))
        for part in request.received:
            free.remove(part)
        for other in self._paths.values():
            for part in other.assigned.intersection(request.span):
                free.remove(part)
        for part in free:
            self._unassigned.add(part)

    def _expire(self, now: float, missing: RangeSet) -> None:
        silent = []
        heap = self._deadlines
        while heap and heap[0][0] <= now:
            entry = heapq.heappop(heap)
            if self._stale(entry):
                continue
            request = entry[2]
            path = request.path
            path.timeouts += 1
            path.expired_bytes += request.unreceived
            if request.last_rx is None and (path.last_rx is None
                                            or path.last_rx < request.sent_at):
                silent.append(path)
            self._retire(request, missing)
        for path in set(silent):
            path.backoff = min(path.backoff * 2, self.config.max_rto / self.config.min_rto)
            if path.rate is not None:
                path.rate /= 2
            self._refresh(path, force=True)

    def _retire_covered(self, missing: RangeSet) -> None:
        candidates, self._maybe_covered = self._maybe_covered, set()
        for request in candidates:
            if request.live and not missing.overlaps(request.span):
                self._retire(request, missing)

    def _mark_overtaken(self, request: _Request, now: float) -> None:
        """Treat older requests on the path as finished once a newer one delivers.

        The path is a FIFO queue, so datagrams of a request sent clearly earlier
        that are still missing were lost. They become retryable after
        ``reorder_grace``, which also catches a lost final datagram.
        """
        path = request.path
        if now < path.unordered_until:
            return
        cutoff = request.sent_at - self.config.order_margin
        for older in path.requests:
            if older.sent_at >= cutoff:
                break
            if older.tail_rx is None:
                older.tail_rx = now
                older.overtaken = True
                self._set_deadline(older)

    def _distrust_order(self, path: _PathState, now: float) -> None:
        """An overtaken request still delivered, so this path reorders requests.

        Stop inferring loss from request order for ``reorder_hold`` seconds and
        give back the normal deadline to every request judged lost that way.
        Timeouts and a request's own final datagram still detect loss.
        """
        path.unordered_until = now + self.config.reorder_hold
        path.reorderings += 1
        for request in path.requests:
            if request.overtaken:
                request.overtaken = False
                request.tail_rx = None
                self._set_deadline(request)

    def _endgame(self, now: float, missing: RangeSet) -> List[RequestPlan]:
        plans: List[RequestPlan] = []
        for path in self._by_preference():
            budget = self._window(path) - path.in_flight
            if path.backoff > 1 or budget < self.config.chunk_size:
                continue
            size = self._request_bytes(path)
            rtt = path.srtt if path.srtt is not None else path.rto
            start_by = now + rtt + self._transfer_time(path, path.in_flight)
            victims = heapq.merge(*(other.requests for other in self._paths.values()
                                    if other is not path), key=lambda r: r.sent_at)
            for victim in list(victims):
                eta = self._eta(victim)
                if eta > now and start_by >= eta:
                    self._wake_at(eta)
                    continue
                needed = RangeSet(missing.intersection(victim.span))
                for part in victim.received:
                    needed.remove(part)
                for part in path.assigned.intersection(victim.span):
                    needed.remove(part)
                if not needed:
                    continue
                if eta > now and start_by + self._transfer_time(path, needed.total) >= eta:
                    self._wake_at(eta)
                    continue
                victim.duplicated = True
                while needed and budget >= self.config.chunk_size:
                    span = self._carve(needed.first(), min(size, budget))
                    needed.remove(span)
                    budget -= span.length
                    plans.append(self._issue(path, span, now))
                if budget < self.config.chunk_size:
                    break
        return plans

    def _wake_at(self, time: float) -> None:
        if self._wakeup is None or time < self._wakeup:
            self._wakeup = time
