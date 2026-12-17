"""Resolve a file name to a size and a per-path file ID."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Mapping, Optional

from . import protocol
from .protocol import ErrorResponse, FileDataResponse, FileListResponse, FileSizeResponse, Response
from .transport import UdpTransport
from .types import ByteRange, PathId


class MetadataError(RuntimeError):
    """The file cannot be resolved consistently on the available paths."""


class NoReply(MetadataError):
    """A path did not answer a list or size request after every attempt."""


@dataclass(frozen=True)
class FileMetadata:
    filename: str
    size: int
    file_id_by_path: Mapping[PathId, int]
    """Only paths that answered. IDs can differ between servers."""
    unavailable: Mapping[PathId, str] = field(default_factory=dict)
    """Paths that were left out, with the reason."""
    chunk_size_by_path: Mapping[PathId, int] = field(default_factory=dict)
    """Data payload size each server uses. Empty for an empty file."""

    @property
    def chunk_size(self) -> int:
        """The smallest chunk size among the paths, or the course default."""
        return min(self.chunk_size_by_path.values(), default=protocol.MAX_DATA_SIZE)


def request_reply(transport: UdpTransport, path_id: PathId, request: bytes,
                  accept: Callable[[Response], bool], timeout: float = 0.5,
                  attempts: int = 6, clock: Callable[[], float] = time.monotonic) -> Response:
    """Send ``request`` on one path until a reply passes ``accept``.

    Other datagrams, including late replies to earlier attempts, are ignored.
    The wait doubles after each attempt, up to four seconds.
    """
    return _request_datagram(transport, path_id, request, accept, timeout, attempts, clock)[0]


def _request_datagram(transport, path_id, request, accept, timeout=0.5, attempts=6,
                      clock=time.monotonic):
    """Like ``request_reply``, but also return the raw datagram."""
    wait = timeout
    for _ in range(attempts):
        transport.send(path_id, request)
        deadline = clock() + wait
        while True:
            received = transport.receive(deadline)
            if received is None:
                break
            if received.path_id != path_id:
                continue
            try:
                response = protocol.decode_response(received.data)
            except protocol.ProtocolError:
                continue
            if accept(response):
                return response, received.data
        wait = min(wait * 2, 4.0)
    raise NoReply(f"path {path_id!r} did not answer after {attempts} attempts")


def list_files(transport: UdpTransport, path_id: PathId, **options) -> Dict[str, int]:
    response = request_reply(transport, path_id, protocol.encode_request(protocol.LIST),
                             lambda r: isinstance(r, (FileListResponse, ErrorResponse)), **options)
    if isinstance(response, ErrorResponse):
        raise MetadataError(f"path {path_id!r} rejected the list request: {response.name}")
    return response.files


def file_size(transport: UdpTransport, path_id: PathId, file_id: int, **options) -> int:
    def accept(response: Response) -> bool:
        return (isinstance(response, ErrorResponse)
                or isinstance(response, FileSizeResponse) and response.file_id == file_id)
    response = request_reply(transport, path_id, protocol.encode_request(protocol.SIZE, file_id),
                             accept, **options)
    if isinstance(response, ErrorResponse):
        raise MetadataError(f"path {path_id!r} rejected file ID {file_id}: {response.name}")
    return response.size


def chunk_size(transport: UdpTransport, path_id: PathId, file_id: int, **options) -> int:
    """Ask for the first byte and measure the payload buffer of the reply."""
    def accept(response: Response) -> bool:
        return (isinstance(response, ErrorResponse)
                or isinstance(response, FileDataResponse) and response.file_id == file_id
                and response.span == ByteRange(1, 1))
    request = protocol.encode_request(protocol.DATA, file_id, ByteRange(1, 1))
    response, datagram = _request_datagram(transport, path_id, request, accept, **options)
    if isinstance(response, ErrorResponse):
        raise MetadataError(f"path {path_id!r} rejected a one-byte read: {response.name}")
    return len(datagram) - protocol.HEADER.size


def resolve_file(transport: UdpTransport, filename: str,
                 paths: Optional[Iterable[PathId]] = None, **options) -> FileMetadata:
    """Look the file up on every path, resolving its ID separately on each server.

    A path that does not answer is left out. A path that answers but lacks the
    file, or reports a different size, is an error, because the servers would
    not be serving the same file.
    """
    file_ids: Dict[PathId, int] = {}
    sizes: Dict[PathId, int] = {}
    chunks: Dict[PathId, int] = {}
    unavailable: Dict[PathId, str] = {}
    for path_id in list(paths if paths is not None else transport.paths):
        try:
            files = list_files(transport, path_id, **options)
            if filename not in files:
                raise MetadataError(f"path {path_id!r} has no file named {filename!r}; "
                                    f"it lists {', '.join(sorted(files)) or 'nothing'}")
            size = file_size(transport, path_id, files[filename], **options)
            if size:
                try:
                    chunks[path_id] = chunk_size(transport, path_id, files[filename], **options)
                except MetadataError:
                    pass  # the transfer reports data errors and stalls on this path
            sizes[path_id] = size
            file_ids[path_id] = files[filename]
        except NoReply as error:
            unavailable[path_id] = str(error)
    if not file_ids:
        raise MetadataError("no path answered: " + "; ".join(unavailable.values()))
    if len(set(sizes.values())) > 1:
        detail = ", ".join(f"{path!r}={size}" for path, size in sizes.items())
        raise MetadataError(f"paths report different sizes for {filename!r}: {detail}")
    return FileMetadata(filename, next(iter(sizes.values())), file_ids, unavailable, chunks)
