# RDTP project plan

| Milestone | Deliverable | Exit criteria |
| --- | --- | --- |
| M0 | Pinned native server and test harness | Both UDP ports pass file list, size, and data tests. Delay can be applied to either port independently. |
| M1 | Wire protocol, UDP transport, metadata and scheduler foundations | Protocol and scheduler tests pass independently against the agreed contracts. |
| M2 | Integrated reliable transfer | Two paths transfer and reassemble files with complete byte coverage and a matching expected MD5, including retry scenarios. |
| M3 | Adaptation and benchmarking | Repeatable runs compare one path and two paths under asymmetric conditions and record goodput, retries, and completion time. |

## Architecture and ownership

The CLI resolves metadata per endpoint and starts a transfer session. The scheduler decides which uncovered range goes to which endpoint and when to retry. Transport sends datagrams and returns receive or timeout events. The assembler writes validated chunks at their file offsets and tracks coverage. The CLI reports completion and the MD5 result.

| Owner | Branch | Work |
| --- | --- | --- |
| Developer A (Kaan) | `feature/protocol` | Packet encoding and decoding, UDP transport, metadata requests, file reconstruction, byte coverage tracking, MD5 verification, and CLI integration. |
| Developer B (teammate) | `feature/scheduler` | Dual-path scheduling, adaptive workload distribution, adaptive timeouts and retries, connection metrics, and performance benchmarking. |

`main` is the stable, tested integration branch. Review shared contract changes together before either feature branch depends on them. The Java server stays pinned in `upstream`.
