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

## M2/M3 shaped runs (`feature/tc-harness`)

**Two paths beat the best single path under the course tc policies.** This holds at every tested point in the cycle except one test3.6M run that fell within noise. Measured at `29fd8b71dec8c7cfa04cf91d8e81c5134db12150`.

- **Setup.** `benchmarks/tc/docker_compare.sh` ran in Docker Desktop on macOS: Linux 6.12 linuxkit, JDK 17, and Python 3.14. The container ran the unchanged `tc_policy.sh` on `lo`. The kernel granted a 425,984-byte receive buffer, the Docker default.
- **Bug found and fixed: zero-delay phases.** In phases with `delay 0ms`, netem does not orphan skbs. The server's socket then blocks on its send buffer, and its per-request threads interleave responses. The scheduler's overtaken rule read this reordering as loss and collapsed: B alone took 89 s instead of 7.6 s and pulled 27 MB of duplicates for a 3.5 MB file. The scheduler now stops order-based loss detection on a path for 10 s after an overtaken request still delivers. Two new unit tests cover this, and the reordering one fails without the fix.
- **Tests run.**
  - `python3 -m unittest` passed 71 tests on macOS (Python 3.9.6 and 3.13) and inside the Linux container.
  - The harness ran test3.6M at offsets 0 to 150 s and test3 at offsets 0 and 90 s. All 24 downloads matched MD5.

test3.6M (3.55 MB), in seconds:

| Offset | A only | B only | A+B | A+B vs best single |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 29.31 | 7.62 | 6.39 | 0.84x |
| 30 | 4.33 | 7.62 | 3.01 | 0.70x |
| 60 | 4.34 | 29.56 | 3.90 | 0.90x |
| 90 | 19.44 | 1.69 | 1.83 | 1.08x |
| 120 | 2.33 | 4.31 | 1.73 | 0.74x |
| 150 | 2.31 | 4.62 | 1.63 | 0.71x |

At offset 90 the transfer is short, because B runs at 5 MB/s. The two earlier runs at that offset gave 0.90x and 0.92x. Repeated runs at offsets 120 and 150 put A only between 1.82 and 2.40 s, and A+B between 1.56 and 1.73 s.

test3 (26 MB) took 36.38 s over A+B at offset 0, against 54.17 s for A only and 56.56 s for B only (0.67x). At offset 90 it took 6.85 s, against 35.27 s and 7.60 s (0.90x).

The simulator predicted all of these within about 10%. The exception is the zero-delay collapse, because the simulator always delivers in order.

**Open issues**

- Repeat each run several times and report the spread.
- Run on WSL or the course machine, where the receive buffer and server CPU differ.
- The simulator does not model server-side reordering.

## Course Docker setup (`feature/course-docker`)

**The client works against the course's own Docker setup.** In this setup the servers and `tc_policy.sh` run in a container, the client runs on the host, and traffic goes through Docker's UDP port forwarding with `eth0` shaped. Measured at `e84adc9c27916de7122fb55188f74efc817969de` on macOS with Docker Desktop. The image is amd64, emulated on Apple silicon.

- **Bug found and fixed: chunk size.** The course image has no `conf/server.properties`, so the server uses its default `MAX_DATA_SIZE` of 1000 bytes.
  - The client assumed 720 and dropped every full datagram. test2 crawled at 5.9 kB/s.
  - The client now reads one byte per path and uses the reply's buffer length as that server's chunk size. Tests cover 1000-byte and mixed 720/1000 servers.
- **Course Dockerfile no longer builds.** `openjdk:8-jre-alpine` is gone from Docker Hub. `benchmarks/course_docker/Dockerfile` swaps in `eclipse-temurin:8-jre-alpine` and pins the clone. The cloned repository's HEAD is the same commit as our submodule.
- **Docker Desktop gotcha.** A datagram that reaches a published UDP port before the server binds it breaks forwarding on that port until the container is recreated. Idling for 100 s or restarting the server does not help. `compare.sh` waits for `netstat` inside the container before it sends anything.
- **Tests run.**
  - `python3 -m unittest` passed 73 tests on Python 3.9.6 and 3.13.
  - `benchmarks/course_docker/compare.sh test3.6M` and `compare.sh test3 0` ran 21 downloads. All matched MD5.

test3.6M, in seconds:

| Offset | A only | B only | A+B | A+B vs best single |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 29.56 | 7.49 | 6.29 | 0.84x |
| 30 | 4.24 | 7.50 | 3.04 | 0.72x |
| 60 | 4.18 | 29.54 | 3.86 | 0.92x |
| 90 | 18.92 | 1.99 | 1.75 | 0.88x |
| 120 | 1.58 | 4.09 | 1.48 | 0.94x |
| 150 | 1.62 | 4.26 | 1.54 | 0.95x |

test3 (26 MB) at offset 0 took 36.85 s over A+B, against 54.04 s for A only and 68.75 s for B only (0.68x).

**Open issues**

- Each configuration ran once.
- Not run on Windows or Linux Docker hosts, where port forwarding differs.
- The 1000-byte chunk size also applies to anyone who runs the server without `conf/`.

## M3 repeated runs and large files (`feature/repeat-runs`)

**M3 exit criteria are met.** Repeatable runs compare one path and two paths, and they record completion time, goodput, and retries. Measured at `5b5de21f08457f735d646668920d6bcaa6eceab7` with `benchmarks/course_docker/compare.sh`: macOS, Docker Desktop, the course container, and the unchanged `tc_policy.sh` on `eth0`. All 59 downloads matched MD5. `python3 -m unittest` passed 73 tests.

test3.6M, 3 runs per case. Times are in seconds, shown as mean (min-max).

| Offset | A only | B only | A+B | A+B vs best single | A+B goodput (kB/s) | Retried % | Duplicate % |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 29.86 (29.61-30.00) | 7.51 (7.50-7.52) | 6.29 (6.29-6.29) | 0.84x | 565 | 2.4 | 0.5 |
| 30 | 4.26 (4.23-4.33) | 7.50 (7.50-7.50) | 3.00 (2.98-3.03) | 0.70x | 1184 | 9.6 | 4.8 |
| 60 | 4.24 (4.22-4.27) | 29.75 (29.64-29.93) | 3.86 (3.82-3.94) | 0.91x | 920 | 1.4 | 0.2 |
| 90 | 18.98 (18.70-19.20) | 1.77 (1.57-2.00) | 1.60 (1.56-1.63) | 0.90x | 2222 | 6.7 | 1.3 |
| 120 | 1.57 (1.53-1.63) | 4.06 (4.02-4.12) | 1.46 (1.35-1.52) | 0.93x | 2443 | 7.8 | 3.7 |
| 150 | 1.76 (1.57-2.00) | 4.35 (4.21-4.49) | 1.51 (1.45-1.59) | 0.86x | 2362 | 7.7 | 3.8 |

At every offset, the slowest A+B run beat the fastest run of the better single path. The one exception is offset 120, where the slowest A+B run (1.52 s) was about level with the fastest A-only run (1.53 s).

Large files used random data served through `FILES_DIR`.

| File | Conditions | A only (s) | B only (s) | A+B (s) | A+B vs best single | Client peak memory |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 200 MB | tc, offset 0 | 148.50 | 150.09 | 112.11 (1.78 MB/s) | 0.75x | - |
| 1 GB | no tc | 16.93 | - | 16.81 (59 MB/s) | 0.99x | 28.8 MB |

Without shaping, the Python client is the bottleneck (about 59 MB/s), so two paths do not help there. Client memory stays flat as file size grows, because only in-flight requests and the coverage `RangeSet` are kept.

**Open issues**

- Not run with Docker on Windows or Linux hosts. The project description says not to use Windows, so the demo runs on macOS with Docker Desktop.
- Kaan has not yet reviewed the protocol-side code merged into main.

## Demo client (`feature/interactive-client`)

The client now behaves as the project description specifies:

- It takes the server endpoints as positional arguments: `python3 -m rdtp 127.0.0.1:5000 127.0.0.1:5001`.
- It prints the file list, asks `Enter a number:`, reports the selection and size in the description's wording, and downloads. Then it shows the list again.
- It shows live statistics during the download: progress, elapsed time, and for each connection the current and average speed, loss rate, and current and average RTT.
- It prints a summary at the end:
  - `File N has been downloaded in X ms. The md5 hash is ...`
  - The MD5 check result as true or false, against `--verify-dir`.
  - File size, total downloaded bytes, and their ratio.
  - Part requests and timeouts.
  - A per-connection table.

`--file NAME_OR_ID` keeps the one-shot mode for scripts, and the comparison scripts use it. `benchmarks/course_docker/serve.sh` starts the course test bed with the `tc` log visible, for the demo.

Checked on macOS against the course container with the unchanged policies:

- The interactive client downloaded test1, test2 and test3.6M in a row. All three MD5 checks were true.
- test3.6M took 6380 ms, and the size-to-downloaded ratio was 0.995.
- Path A reported 8.6% loss while policy1 applied 10% loss. Path B, with no loss in its policy, reported 0.0%.

`python3 -m unittest` passed 77 tests on Python 3.13 and 3.9.6.

**Still to do for submission:** the zip `lastname1_lastname2_project2.zip`, and the demo with the TAs.

## Handoff

Run `git rev-parse HEAD` to identify the foundation checkout and record that hash with subsequent handoffs. Follow [PROJECT_PLAN.md](PROJECT_PLAN.md) for ownership and review [INTERFACES.md](INTERFACES.md) before M1. The smoke harness covers local WSL networking. Cross-host UDP remains untested.
