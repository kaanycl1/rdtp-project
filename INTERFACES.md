# Proposed Python interfaces

These are review proposals for M1. Approve shared signatures and responsibilities before writing dependent code.

## Shared types

| Type | Fields or conventions |
| --- | --- |
| `PathId` | Stable identifier for a UDP connection. The endpoint and file ID can differ per path. |
| `ByteRange` | `start: int, end: int`. One-based, inclusive. The byte count is `end - start + 1`. |
| `FileMetadata` | Filename, file size, and `file_id_by_path: Mapping[PathId, int]`. |
| `DataChunk` | Path ID, file ID, byte range, and payload trimmed to the validated range. |
| `RequestPlan` | Path ID, requested byte range, and timeout duration in seconds. |
| `PathMetrics` | Received unique bytes, requests, timeouts, retries, elapsed time, and estimated RTT in seconds. |

## Module contracts

| Proposed module | Owner | Operations and behavior |
| --- | --- | --- |
| `protocol.py` | A | `encode_request(kind, file_id, span) -> bytes`. `decode_response(datagram) -> Response` validates type, header, and payload and maps wire errors to typed responses. |
| `transport.py` | A | `send(path_id, datagram)` and `receive(deadline) -> ReceivedDatagram \| None`. Use a monotonic absolute deadline and report the path and receive timestamp. |
| `metadata.py` | A | `resolve_file(filename, paths) -> FileMetadata`. Resolve the ID independently per path and reject inconsistent sizes. |
| `reassembly.py` | A | `write_chunk(chunk) -> int` returns newly covered bytes. `missing_ranges() -> Sequence[ByteRange]` reports remaining coverage. `verify_md5(expected_hex) -> bool` runs only after complete coverage. |
| `scheduler.py` | B | `plan(now, missing_ranges) -> Sequence[RequestPlan]`. `on_chunk(chunk, newly_covered, now)` and `on_timeout(path_id, span, now)` update path state. `metrics() -> Mapping[PathId, PathMetrics]` returns a snapshot. |
| `cli.py` / benchmark tooling | A / B | CLI composes the modules and reports the result. Benchmarks drive the CLI and collect comparable results using explicit path settings. |

Use monotonic seconds for scheduling. The wire format has no request identifier, so match replies by path, file ID, and byte coverage. Allow out-of-order and duplicate chunks, count only newly covered bytes toward progress, and base retries on uncovered ranges. Supply the expected MD5 from the caller or a fixture because this server does not report a digest.
