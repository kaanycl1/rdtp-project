# RDTP status

**M0 complete.** Production client implementation starts in M1.

- Verified on Ubuntu 24.04.3 LTS, WSL 2.7.14.0, kernel `6.18.33.2-microsoft-standard-WSL2`, OpenJDK 11.0.33.1, and Maven 3.9.9. The original apt installation required interactive sudo. The documented project-local Maven installation also supports the build.
- The Git submodule at `upstream` pins `282acbb04d6b508733c58f2bac0209edf3f92e2d`. Build and run procedures are in [README.md](README.md). The Java source is unchanged.
- Both UDP ports listed all four fixtures, returned 206960 bytes as the size of `test1`, and returned the expected bytes for a one-byte read, a three-datagram range, and an EOF-clamped range. Both rejected offset zero. Isolated shaping delayed each selected path by about 120 ms while the other stayed below 2 ms in the original M0 runs. A separate namespace test verified a 1 Mbit/s TBF cap.
- The wire format uses a 10-byte big-endian `!BBII` header and one-based inclusive offsets. The shipped data payload buffer is 720 bytes. Use both offsets to trim the final chunk, and resolve file IDs per endpoint.

## M1 scheduler (B, `feature/scheduler`)

**Scheduler foundation complete** at `8a61058b165ccfc222c7ef8aab6e84d0b5a06d70`. The protocol-side modules are not started, so nothing has run against the real server yet.

- Changed files: `rdtp/types.py`, `rdtp/ranges.py`, `rdtp/scheduler.py`, `rdtp/netsim.py`, `benchmarks/simulate.py`, `tests/test_ranges.py`, `tests/test_scheduler.py`, `tests/test_simulation.py`, `INTERFACES.md`, and `README.md`.
- The scheduler allocates work by measured rate, uses RFC 6298 timeouts with Karn's rule, detects losses from FIFO ordering, backs off silent paths, and duplicates stragglers in the endgame. The contract is in [INTERFACES.md](INTERFACES.md).
- Tests run: `python3 -m unittest` passed 45 tests on macOS with Python 3.9.6, 3.12.11, and 3.13.5. The M0 smoke test passed on UDP 5000 and 5001 on macOS with JDK 17, because macOS has no JDK 11 installed. The `unshare` and `netem` steps need Linux and were not run.
- Simulated results from `python3 -m benchmarks.simulate`, with policy1 on A and policy2 on B, 4 cycle offsets, and 3 seeds: two paths took 0.81–0.85× the time of the best single path on test1, test2, and test3.6M, with 2–3% duplicate bytes. These are model results, not measurements.
- `tc` reads `Kbps` and `Mbps` as kilobytes and megabytes per second, so the course policies range from 100 kB/s to 5 MB/s.
- Open issues: tune the defaults against the real server and `tc` on Linux once the transport exists. Check that the client keeps up at 5 MB/s and that `SO_RCVBUF` is large enough. Unshaped local runs may drop bursts at the 512-chunk window cap.
- Next steps: A implements `protocol.py`, `transport.py`, `metadata.py`, `reassembly.py`, and the CLI loop in INTERFACES.md. B then runs M2 integration and real `tc` benchmarks.

## M2 client (`feature/client`)

**Two-path downloads work end to end on local servers** at `23974a31ad76dd88945c8352a239f44ada1b3c59`. MD5 is verified. Retry behavior under real `tc` shaping is not tested yet.

- Changed files: `rdtp/protocol.py`, `rdtp/transport.py`, `rdtp/metadata.py`, `rdtp/reassembly.py`, `rdtp/client.py`, `rdtp/cli.py`, `rdtp/__main__.py`, `rdtp/scheduler.py`, the new `tests/test_protocol.py`, `tests/test_reassembly.py`, `tests/test_client.py`, `tests/test_java_server.py`, and `tests/fake_server.py`, plus `INTERFACES.md` and `README.md`.
- These modules were planned for A. B implemented them by agreement, so the contracts in [INTERFACES.md](INTERFACES.md) now describe working code.
- Tests run: `python3 -m unittest` passed 69 tests on macOS with Python 3.9.6, 3.12.11, and 3.13.5. They include downloads of test1, test2, and test3.6M from two real Java servers (Java 26 and JDK 17) with matching MD5. A Python fake server injected 10% loss, silent paths, closed ports, server errors, and stalls.
- Manual runs of `python3 -m rdtp` on unshaped loopback downloaded all four fixtures with matching MD5. test3 (26 MB) took 0.62 s over two paths and 0.53 s over one, because Python CPU time, not the network, limits unshaped loopback.
- Scheduler fix: rate samples now skip idle gaps. Before the fix, windows never grew past 8 chunks on real loopback, and the simulation could not show it.
- Open issues: run under `tc` on Linux, using `upstream/FileListServer/tc/tc_policy.sh` or the M0 namespace harness. Confirm M2 retry scenarios and the M3 one-path versus two-path benchmark with `python3 -m rdtp ... --json`.

## Handoff

Run `git rev-parse HEAD` to identify the foundation checkout and record that hash with subsequent handoffs. Follow [PROJECT_PLAN.md](PROJECT_PLAN.md) for ownership and review [INTERFACES.md](INTERFACES.md) before M1. The smoke harness covers local WSL networking. Cross-host UDP remains untested.
