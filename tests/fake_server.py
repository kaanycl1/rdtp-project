"""A small Python stand-in for FileListServer, with fault injection, for client tests."""
import random
import socket
import struct
import threading

HEADER = struct.Struct("!BBII")
CHUNK = 720


class FakeServer:
    """Serves ``files`` on 127.0.0.1 like the pinned Java server.

    ``loss`` drops reply datagrams at random. ``mode`` changes behavior:
    ``"normal"``, ``"silent"`` (never answers), ``"no_data"`` (answers only
    list and size), or ``"data_error"`` (answers data requests with error 102).
    """

    def __init__(self, files, ids=None, loss=0.0, seed=0, mode="normal", chunk=CHUNK):
        self.files = dict(files)
        self.chunk = chunk
        self.ids = ids or {name: index + 1 for index, name in enumerate(sorted(self.files))}
        self.loss = loss
        self.mode = mode
        self.requests = []
        self._rng = random.Random(seed)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.settimeout(0.05)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        self._sock.close()

    @property
    def endpoint(self):
        return ("127.0.0.1", self.port)

    def _serve(self):
        while not self._stop.is_set():
            try:
                data, address = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            if len(data) < HEADER.size or self.mode == "silent":
                continue
            kind, file_id, start, end = HEADER.unpack_from(data)
            self.requests.append((kind, file_id, start, end))
            for reply in self._replies(kind, file_id, start, end):
                if self._rng.random() >= self.loss:
                    self._sock.sendto(reply, address)

    def _replies(self, kind, file_id, start, end):
        by_id = {file_id: name for name, file_id in self.ids.items()}
        if kind == 1:
            entries = b"".join(bytes([self.ids[n]]) + n.encode() + b"\0" for n in self.files)
            return [HEADER.pack(1, len(self.files), 0, 0) + entries]
        if kind not in (2, 3):
            return [HEADER.pack(100, 0, 0, 0)]
        if file_id not in by_id:
            return [HEADER.pack(101, 0, 0, 0)]
        content = self.files[by_id[file_id]]
        if kind == 2:
            return [HEADER.pack(2, file_id, 0, 0) + struct.pack("!I", len(content))]
        if self.mode == "no_data":
            return []
        if self.mode == "data_error" or start < 1 or end < start or start > len(content):
            return [HEADER.pack(102, 0, 0, 0)]
        replies = []
        end = min(end, len(content))
        for first in range(start, end + 1, self.chunk):
            last = min(first + self.chunk - 1, end)
            piece = content[first - 1:last]
            replies.append(HEADER.pack(3, file_id, first, last) + piece
                           + b"\xee" * (self.chunk - len(piece)))
        return replies


def unused_udp_port():
    """A UDP port on 127.0.0.1 that nothing listens on right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
