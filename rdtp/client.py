"""Transfer loop: composes transport, protocol, scheduler, and reassembly."""
from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional, Union

from . import protocol
from .metadata import FileMetadata
from .protocol import ErrorResponse, FileDataResponse
from .reassembly import Reassembly
from .scheduler import Scheduler, SchedulerConfig
from .transport import UdpTransport
from .types import DataChunk, PathId, PathMetrics

BATCH_LIMIT = 64
"""Most queued datagrams handled before the scheduler plans again."""


class TransferError(RuntimeError):
    """The transfer cannot finish, for example because no path makes progress."""


@dataclass(frozen=True)
class Progress:
    elapsed: float
    received: int
    size: int
    metrics: Mapping[PathId, PathMetrics] = dataclasses.field(default_factory=dict)


@dataclass(frozen=True)
class TransferResult:
    path: Path
    size: int
    seconds: float
    md5: str
    metrics: Mapping[PathId, PathMetrics]
    datagrams: int
    ignored_datagrams: int
    """Datagrams that were malformed, for another file, or not data."""

    @property
    def goodput(self) -> float:
        """File bytes per second."""
        return self.size / self.seconds if self.seconds > 0 else float("inf")


def download(transport: UdpTransport, metadata: FileMetadata, destination: Union[str, Path],
             config: Optional[SchedulerConfig] = None, stall_timeout: float = 30.0,
             clock: Callable[[], float] = time.monotonic,
             on_progress: Optional[Callable[[Progress], None]] = None,
             progress_interval: float = 0.5) -> TransferResult:
    """Download ``metadata.filename`` over every resolved path into ``destination``.

    Raises ``TransferError`` if no new byte arrives for ``stall_timeout`` seconds
    or a server answers a data request with an error.
    """
    file_ids = dict(metadata.file_id_by_path)
    size = metadata.size
    reassembly = Reassembly(destination, size)
    start = clock()
    datagrams = ignored = 0
    config = dataclasses.replace(config or SchedulerConfig(), chunk_size=metadata.chunk_size)
    scheduler = Scheduler(list(file_ids), size, config) if size else None
    try:
        missing = reassembly.missing_ranges()
        last_progress = next_report = start
        while missing:
            now = clock()
            if now - last_progress > stall_timeout:
                raise TransferError(f"no new data for {stall_timeout:.0f} s; "
                                    f"{missing.total} of {size} bytes missing")
            for request in scheduler.plan(now, missing):
                transport.send(request.path_id, protocol.encode_request(
                    protocol.DATA, file_ids[request.path_id], request.span))
            deadline = scheduler.next_deadline()
            stall_at = last_progress + stall_timeout
            deadline = stall_at if deadline is None else min(deadline, stall_at)
            received = transport.receive(deadline)
            handled = 0
            while received is not None:
                datagrams += 1
                newly = _handle(received, file_ids, size, reassembly, scheduler)
                if newly is None:
                    ignored += 1
                elif newly:
                    last_progress = received.timestamp
                handled += 1
                received = transport.receive_nowait() if handled < BATCH_LIMIT else None
            if on_progress is not None and clock() >= next_report:
                on_progress(Progress(clock() - start, size - missing.total, size,
                                     scheduler.metrics()))
                next_report = clock() + progress_interval
        seconds = clock() - start
        md5 = reassembly.md5()
        path = reassembly.finish()
    finally:
        reassembly.close()
    metrics = scheduler.metrics() if scheduler else {}
    return TransferResult(path, size, seconds, md5, metrics, datagrams, ignored)


def _handle(received, file_ids, size, reassembly, scheduler) -> Optional[int]:
    """Apply one datagram. Return newly covered bytes, or ``None`` if it was ignored."""
    try:
        response = protocol.decode_response(received.data)
    except protocol.ProtocolError:
        return None
    if isinstance(response, ErrorResponse):
        raise TransferError(f"path {received.path_id!r} answered a data request with "
                            f"{response.name}")
    if (not isinstance(response, FileDataResponse)
            or response.file_id != file_ids[received.path_id] or response.span.end > size):
        return None
    chunk = DataChunk(received.path_id, response.file_id, response.span, response.payload)
    newly = reassembly.write_chunk(chunk)
    scheduler.on_chunk(chunk, newly, received.timestamp)
    return newly
