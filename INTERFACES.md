# Python interfaces

Contracts for the Python client. Every module below is implemented in the `rdtp` package.

## Shared types

| Type | Fields or conventions |
| --- | --- |
| `PathId` | Stable, hashable identifier for a UDP connection, such as `"A"`. The endpoint and file ID can differ per path. |
| `ByteRange` | `start: int, end: int`. One-based, inclusive. The byte count is `end - start + 1`. |
| `RangeSet` | Sorted, disjoint, merged `ByteRange` values with `add`, `remove`, `intersection`, and `total`. `add` returns newly added bytes and `remove` returns removed bytes. |
| `FileMetadata` | Filename, file size, `file_id_by_path: Mapping[PathId, int]` for the paths that answered, and `unavailable` paths with the reason. |
| `DataChunk` | Path ID, file ID, byte range, and payload trimmed to the validated range. |
| `RequestPlan` | Path ID, requested byte range, and the absolute monotonic deadline the scheduler assigned. The deadline is informational because the scheduler tracks it. |
| `PathMetrics` | Unique and total received bytes (the difference is duplicate waste), requested bytes, requests, timeouts, retried bytes, late chunks, in-flight bytes, window, smoothed and minimum RTT, RTO, and throughput estimate in bytes per second. |

`rdtp/types.py` defines `ByteRange`, `DataChunk`, `RequestPlan`, and `PathMetrics`. `rdtp/ranges.py` defines `RangeSet`. `rdtp/metadata.py` defines `FileMetadata`, and `rdtp/protocol.py` defines the response types.

## Module contracts

| Module | Owner | Operations and behavior |
| --- | --- | --- |
| `protocol.py` | A | `encode_request(kind, file_id=0, span=None) -> bytes` with `kind` in `LIST`, `SIZE`, `DATA`. `decode_response(datagram)` returns `FileListResponse`, `FileSizeResponse`, `FileDataResponse` (payload trimmed to its range), or `ErrorResponse`, and raises `ProtocolError` for malformed datagrams. |
| `transport.py` | A | `UdpTransport(endpoints)` opens one connected socket per path with a 4 MB receive buffer where the kernel allows it. `send(path_id, datagram)`, `receive(deadline) -> ReceivedDatagram \| None` with a monotonic absolute deadline (`None` waits forever), and `receive_nowait()`. Each datagram carries its path and receive timestamp. |
| `metadata.py` | A | `resolve_file(transport, filename) -> FileMetadata` lists files and asks for the size on each path, with retries. It also reads one byte per path to learn the server's chunk size (`chunk_size_by_path`): 720 with the shipped `conf/server.properties`, and 1000 without it, as in the course Docker image. A path that never answers is left out. A missing file or inconsistent sizes raise `MetadataError`. |
| `reassembly.py` | A | `Reassembly(destination, size)` writes into `destination.part` and `finish()` renames it once complete. `write_chunk(chunk) -> int` writes and returns only newly covered bytes. `missing_ranges() -> RangeSet` reports remaining coverage. Returning the live `RangeSet` avoids a copy on every loop iteration. `verify_md5(expected_hex) -> bool` runs only after complete coverage. |
| `scheduler.py` | B | Implemented. `Scheduler(paths, file_size, config=None)`. The scheduler owns all in-flight requests and their deadlines. `plan(now, missing_ranges) -> list[RequestPlan]` expires overdue requests, then returns new requests for uncovered bytes that are not already in flight. `on_chunk(chunk, newly_covered, now)` matches the chunk to an outstanding request on its path by byte range. `next_deadline() -> float \| None` returns when `plan` must run again, or `None` when nothing is in flight. `metrics() -> Mapping[PathId, PathMetrics]` returns a snapshot. |
| `netsim.py` | B | Implemented. Deterministic model of the course shaping for scheduler tests and benchmarks. `simulate(links, file_size)` runs the transfer loop below with simulated time. |
| `client.py` | A | `download(transport, metadata, destination) -> TransferResult` runs the scheduler with `metadata.chunk_size` and the transfer loop below, verifies coverage, and computes the MD5. It raises `TransferError` after `stall_timeout` seconds without new data or on a server error response. |
| `cli.py` / benchmark tooling | A / B | `python3 -m rdtp [HOST:PORT ...]` is the interactive menu from the project description: file list, `Enter a number:`, live per-path statistics, and a summary with the MD5 check (`--verify-dir`). `--file NAME_OR_ID` downloads once over `127.0.0.1:5000` and `:5001` by default, verifies against `--md5`, `--expect-file` or `--verify-dir`, and prints the summary or `--json`. Exit codes: 0 success, 1 MD5 mismatch, 2 error. `benchmarks/simulate.py` compares one and two paths in simulation. Real benchmarks should drive the CLI with `--json`. |

Use monotonic seconds for scheduling. The wire format has no request identifier, so match replies by path, file ID, and byte coverage. Allow out-of-order and duplicate chunks, count only newly covered bytes toward progress, and base retries on uncovered ranges. Supply the expected MD5 from the caller or a fixture because this server does not report a digest.

## Transfer loop

One thread drives every module. The CLI keeps no timers or request table. Timeouts happen inside `plan`.

```python
while missing := reassembly.missing_ranges():
    for request in scheduler.plan(clock(), missing):
        file_id = metadata.file_id_by_path[request.path_id]
        transport.send(request.path_id, encode_request(DATA, file_id, request.span))
    received = transport.receive(scheduler.next_deadline())
    if received is not None:
        chunk = validated_chunk(received)  # protocol.py; None for a foreign or invalid datagram
        if chunk is not None:
            scheduler.on_chunk(chunk, reassembly.write_chunk(chunk), received.timestamp)
```

- `plan` returns at least one request whenever uncovered bytes exist and nothing is in flight, so `next_deadline()` returns `None` only after the file is complete.
- The CLI may call `on_chunk` for every datagram that is already queued before it calls `plan` again. At 5 MB/s a path delivers about 6,900 datagrams per second, so keep per-datagram work small.
- Each path can have up to 512 chunks (369 KB) in flight. Request a large `SO_RCVBUF`, such as 4 MB, on each socket so the client does not drop bursts. Linux caps the value at `net.core.rmem_max`, so read it back with `getsockopt`.
- `missing_ranges()` returns sorted, disjoint, merged ranges within `1..file_size`.
- Chunks that arrive after their request expired are still passed to `on_chunk`. They count toward throughput, but they are not used as RTT samples.
- Error responses 100–102 carry no file ID or offsets, so they cannot be attributed to a request. The CLI handles them and the scheduler never receives them.
