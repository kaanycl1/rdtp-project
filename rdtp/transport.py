"""UDP transport: one connected socket per path, polled from a single thread."""
from __future__ import annotations

import selectors
import socket
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, Mapping, Optional, Tuple

from .types import PathId

Endpoint = Tuple[str, int]
DRAIN_LIMIT = 256
"""Most datagrams read from one socket per readiness event."""


@dataclass(frozen=True)
class ReceivedDatagram:
    path_id: PathId
    data: bytes
    timestamp: float
    """Monotonic time at which the datagram was read."""


def parse_endpoint(text: str) -> Endpoint:
    """Parse ``host:port``. IPv6 hosts use brackets, as in ``[::1]:5000``."""
    host, sep, port = text.rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"expected host:port, got {text!r}")
    return host.strip("[]"), int(port)


class UdpTransport:
    """Send datagrams on a path and receive datagrams from any path.

    Each path gets its own connected socket, so the kernel discards datagrams
    from other sources and replies are attributed to the path they arrived on.
    """

    def __init__(self, endpoints: Mapping[PathId, Endpoint], receive_buffer: int = 4 << 20,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if not endpoints:
            raise ValueError("at least one endpoint is required")
        self._clock = clock
        self._selector = selectors.DefaultSelector()
        self._sockets: Dict[PathId, socket.socket] = {}
        self._pending: Deque[ReceivedDatagram] = deque()
        self.receive_buffers: Dict[PathId, int] = {}
        """Receive buffer size the kernel granted per path, in bytes."""
        self.refused: Dict[PathId, int] = {}
        """ICMP port-unreachable errors per path, which usually mean no server is listening."""
        try:
            for path_id, (host, port) in endpoints.items():
                family, _, _, _, address = socket.getaddrinfo(
                    host, port, type=socket.SOCK_DGRAM)[0]
                sock = socket.socket(family, socket.SOCK_DGRAM)
                self._sockets[path_id] = sock
                self.receive_buffers[path_id] = _grow_receive_buffer(sock, receive_buffer)
                sock.connect(address)
                sock.setblocking(False)
                self._selector.register(sock, selectors.EVENT_READ, path_id)
                self.refused[path_id] = 0
        except BaseException:
            self.close()
            raise

    @property
    def paths(self):
        return list(self._sockets)

    def send(self, path_id: PathId, datagram: bytes) -> None:
        try:
            self._sockets[path_id].send(datagram)
        except (ConnectionRefusedError, BlockingIOError):
            # A previous ICMP error, or a full send buffer: UDP gives no delivery
            # guarantee anyway, and the scheduler retries.
            self.refused[path_id] += 1

    def receive(self, deadline: Optional[float]) -> Optional[ReceivedDatagram]:
        """Return the next datagram, waiting until the monotonic ``deadline``.

        ``None`` as the deadline waits indefinitely. A deadline in the past polls.
        """
        while not self._pending:
            timeout = None if deadline is None else max(0.0, deadline - self._clock())
            for key, _ in self._selector.select(timeout):
                self._drain(key.fileobj, key.data)
            if not self._pending and deadline is not None and self._clock() >= deadline:
                return None
        return self._pending.popleft()

    def receive_nowait(self) -> Optional[ReceivedDatagram]:
        return self.receive(float("-inf"))

    def _drain(self, sock: socket.socket, path_id: PathId) -> None:
        for _ in range(DRAIN_LIMIT):
            try:
                data = sock.recv(65535)
            except BlockingIOError:
                return
            except ConnectionRefusedError:
                self.refused[path_id] += 1
                continue
            self._pending.append(ReceivedDatagram(path_id, data, self._clock()))

    def close(self) -> None:
        for sock in self._sockets.values():
            try:
                self._selector.unregister(sock)
            except (KeyError, ValueError):
                pass
            sock.close()
        self._selector.close()

    def __enter__(self) -> "UdpTransport":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _grow_receive_buffer(sock: socket.socket, wanted: int) -> int:
    """Ask for ``wanted`` bytes of receive buffer, halving on refusal. Return the result."""
    size = wanted
    while size >= 1 << 16:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, size)
            break
        except OSError:
            size //= 2
    return sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
