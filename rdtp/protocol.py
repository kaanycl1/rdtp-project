"""Wire format of the pinned FileListServer.

Every datagram starts with a 10-byte big-endian header ``!BBII``: type, file ID,
start byte, end byte. Offsets are one-based and inclusive. See README.md.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Dict, Optional, Union

from .types import ByteRange

HEADER = struct.Struct("!BBII")
MAX_OFFSET = 0xFFFFFFFF
MAX_DATA_SIZE = 720
"""Payload buffer size set by upstream/FileListServer/conf/server.properties.

A server started without that file uses its built-in default of 1000 bytes, as
the course Docker image does. Every data datagram carries the full buffer, so
``len(datagram) - HEADER.size`` is the server's chunk size.
"""

LIST = 1
SIZE = 2
DATA = 3
INVALID_REQUEST_TYPE = 100
INVALID_FILE_ID = 101
INVALID_RANGE = 102
ERROR_NAMES = {
    INVALID_REQUEST_TYPE: "invalid request type",
    INVALID_FILE_ID: "invalid file ID",
    INVALID_RANGE: "invalid start or end byte",
}


class ProtocolError(ValueError):
    """A datagram that does not follow the wire format."""


@dataclass(frozen=True)
class FileListResponse:
    files: Dict[str, int]
    """File name to file ID. IDs are specific to the server that sent the list."""


@dataclass(frozen=True)
class FileSizeResponse:
    file_id: int
    size: int


@dataclass(frozen=True)
class FileDataResponse:
    file_id: int
    span: ByteRange
    payload: bytes
    """Exactly ``span.length`` bytes. Trailing buffer bytes are discarded."""


@dataclass(frozen=True)
class ErrorResponse:
    code: int

    @property
    def name(self) -> str:
        return ERROR_NAMES.get(self.code, f"error {self.code}")


Response = Union[FileListResponse, FileSizeResponse, FileDataResponse, ErrorResponse]


def encode_request(kind: int, file_id: int = 0, span: Optional[ByteRange] = None) -> bytes:
    """Encode a list, size, or data request. Data requests need ``span``."""
    if kind not in (LIST, SIZE, DATA):
        raise ValueError(f"unknown request type {kind}")
    if not 0 <= file_id <= 0xFF:
        raise ValueError(f"file ID {file_id} does not fit in one byte")
    if kind == DATA:
        if span is None:
            raise ValueError("a data request needs a byte range")
        if span.end > MAX_OFFSET:
            raise ValueError(f"offset {span.end} does not fit in 32 bits")
        return HEADER.pack(DATA, file_id, span.start, span.end)
    if span is not None:
        raise ValueError("only data requests carry a byte range")
    return HEADER.pack(kind, file_id if kind == SIZE else 0, 0, 0)


def decode_response(datagram: bytes) -> Response:
    """Validate and decode one response datagram, or raise ``ProtocolError``."""
    if len(datagram) < HEADER.size:
        raise ProtocolError(f"datagram of {len(datagram)} bytes is shorter than the header")
    kind, file_id, start, end = HEADER.unpack_from(datagram)
    payload = datagram[HEADER.size:]
    if kind == DATA:
        if start < 1 or end < start:
            raise ProtocolError(f"invalid data range {start}-{end}")
        length = end - start + 1
        if length > len(payload):
            raise ProtocolError(f"data range {start}-{end} exceeds the {len(payload)}-byte payload")
        return FileDataResponse(file_id, ByteRange(start, end), bytes(payload[:length]))
    if kind == SIZE:
        if len(payload) < 4:
            raise ProtocolError("size response has no four-byte size")
        return FileSizeResponse(file_id, struct.unpack_from("!I", payload)[0])
    if kind == LIST:
        return FileListResponse(_decode_list(file_id, payload))
    if kind in ERROR_NAMES:
        return ErrorResponse(kind)
    raise ProtocolError(f"unknown response type {kind}")


def _decode_list(count: int, payload: bytes) -> Dict[str, int]:
    """Decode ``count`` entries of ``[uint8 file ID][name bytes][NUL]``."""
    files: Dict[str, int] = {}
    cursor = 0
    for _ in range(count):
        if cursor >= len(payload):
            raise ProtocolError(f"file list ends after {len(files)} of {count} entries")
        file_id = payload[cursor]
        stop = payload.find(b"\0", cursor + 1)
        if stop < 0:
            raise ProtocolError("file list entry has no NUL terminator")
        # Java's default charset is UTF-8 on modern JDKs; keep odd bytes visible.
        name = payload[cursor + 1:stop].decode("utf-8", errors="surrogateescape")
        if not name or name in files:
            raise ProtocolError(f"empty or duplicate file name {name!r}")
        files[name] = file_id
        cursor = stop + 1
    if cursor != len(payload):
        raise ProtocolError("file list has trailing bytes")
    return files
