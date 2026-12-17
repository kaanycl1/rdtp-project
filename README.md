# RDTP project

Two-person networking class project for reliable file transfer over two UDP connections. This repository contains the verified M0 server setup and collaboration contracts.

## Setup and build

Use WSL 2 Ubuntu or Linux with JDK 11, Python 3, Git, Maven, iproute2, and support for user/network namespaces and `netem`. Docker is optional. Clone the team repository with `git clone --recurse-submodules <repository-url>`. From the checkout root:

```bash
git submodule update --init --recursive
git -C upstream rev-parse HEAD
java -version
mvn -version
mvn -f upstream/FileListServer/pom.xml package
```

The upstream checkout must report `282acbb04d6b508733c58f2bac0209edf3f92e2d`. The Git submodule records this commit. The server build was verified with JDK 11 and Maven 3.9.9. Install Maven through Ubuntu with `sudo apt install maven`, or use the following user-local setup from the checkout root:

```bash
mkdir -p .tools
(
    set -e
    cd .tools
    archive=apache-maven-3.9.9-bin.tar.gz
    url=https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/3.9.9/$archive
    curl -fsSLO "$url"
    curl -fsSLO "$url.sha512"
    printf '%s  %s\n' "$(cat "$archive.sha512")" "$archive" | sha512sum -c -
    tar -xzf "$archive"
)
.tools/apache-maven-3.9.9/bin/mvn -f upstream/FileListServer/pom.xml package
```

## Start and test

From the checkout root, run the complete test in a fresh network namespace:

```bash
unshare -Urn bash m0_test.sh
```

The harness starts two IPv4 Java servers on UDP ports 5000 and 5001, tests file lists, sizes, and data against the upstream fixtures, then applies 120 ms of delay to each server's replies in turn. It tests both flows after each change and stops both servers on exit.

For a manual local run, start one command per terminal from `upstream/FileListServer`:

```bash
java -Djava.net.preferIPv4Stack=true -cp 'target/FileListServer-1.0.0.jar:target/lib/*' server.FileListServer 5000
java -Djava.net.preferIPv4Stack=true -cp 'target/FileListServer-1.0.0.jar:target/lib/*' server.FileListServer 5001
```

The server binds `0.0.0.0` and reads `conf/` and `files/` relative to its working directory. Run `python3 m0_smoke.py` from the checkout root in the same network namespace as both servers.

## Python client

The `rdtp` package holds the client. It needs only the Python 3.9+ standard library. With both servers running, from the checkout root:

```bash
python3 -m rdtp --list
python3 -m rdtp test2 --expect-file upstream/FileListServer/files/test2
```

The client uses `127.0.0.1:5000` and `127.0.0.1:5001` by default. Pass `--path NAME=HOST:PORT` once per path to change them. The file goes to `downloads/FILENAME` unless `-o` names another path. `--json` prints one machine-readable result. The exit code is 0 on success, 1 on an MD5 mismatch, and 2 on an error.

Run the tests and the simulated benchmark:

```bash
python3 -m unittest
python3 -m benchmarks.simulate
```

`python3 -m unittest` covers the following:

- Protocol, reassembly, and scheduler unit tests. The scheduler tests use a fake clock.
- Client tests over real UDP sockets against a Python fake server that injects loss and faults.
- End-to-end runs on a simulated test bed (`rdtp/netsim.py`) that follows the course `tc` policies.
- Downloads from two real Java servers, when the server is built and Java is installed. Set `RDTP_SKIP_JAVA=1` to skip them. `benchmarks/simulate.py` compares one path with two paths in that simulation. `tc` reads `Kbps` as kilobytes per second, so `rate 100Kbps` in a policy file is 100 kB/s.

### Shaped runs

`benchmarks/tc/compare.sh FILE [OFFSET...]` starts both servers on ports 5000 and 5001. It applies the course policies with the unchanged `tc_policy.sh`, then downloads FILE three times: over A only, over B only, and over both paths. It prints a markdown table and writes JSON results to `benchmarks/results/tc/`.

Each OFFSET is the number of seconds into the 180 s policy cycle. The script reaches it with phase-shifted copies of `policy1` and `policy2`, so a run never waits. The default offsets are 0, 30, 60, 90, 120, and 150.

- **On Linux or WSL**, run the script as root. It replaces the root qdisc on `lo` and `eth0`.
- **On macOS**, which has no `tc`, run `benchmarks/tc/docker_compare.sh FILE [OFFSET...]` with Docker Desktop running. It runs the same script in a Linux container that has the `NET_ADMIN` capability.

```bash
benchmarks/tc/docker_compare.sh test3.6M
```

### Course Docker setup

`upstream/FileListServer/docker_start.sh` no longer builds, because Docker Hub removed `openjdk:8-jre-alpine`. `benchmarks/course_docker/Dockerfile` is the same image with two changes: `eclipse-temurin:8-jre-alpine` as the runtime base, and the clone pinned to the submodule commit.

That image has no `conf/` directory, so the server sends 1000-byte chunks instead of 720. The client measures the chunk size per path and handles either.

`benchmarks/course_docker/compare.sh FILE [OFFSET...]` runs the same one-path versus two-path comparison as `benchmarks/tc/compare.sh`, with three differences:

- The client runs on the host.
- The servers and the unchanged `tc_policy.sh` run in a fresh container for each run.
- `tc_policy.sh` shapes the container's `eth0`.

The script needs Docker and free UDP ports 5000 and 5001. Results go to `benchmarks/results/course_docker/`.

Both comparison scripts accept two environment variables:

- `REPEATS=N` runs each case N times. The table then shows the mean time and the range.
- `FILES_DIR=DIR` (course Docker script only) serves DIR as `/app/files`, as `docker_start.sh` does with `./files`, which lets you test larger files.

```bash
REPEATS=3 benchmarks/course_docker/compare.sh test3.6M
```

Start the client only after both servers are listening inside the container. With Docker Desktop on macOS, a datagram that reaches a published UDP port before the server binds it breaks forwarding on that port. It stays broken until the container is recreated: idling and restarting the server do not help. The script waits for `netstat` inside the container before it sends anything.

## Team workflow

Start from [PROJECT_PLAN.md](PROJECT_PLAN.md), [RDTP_STATUS.md](RDTP_STATUS.md), and [INTERFACES.md](INTERFACES.md). Follow [AGENTS.md](AGENTS.md) for reviews and handoffs.

## Wire format at the pinned revision

Both directions use the same 10-byte header. All multi-byte integers are unsigned and big-endian. Python's equivalent format is `!BBII`.

| Wire bytes (zero-based) | Field |
| --- | --- |
| 0 | Request or response type, uint8 |
| 1 | File ID, uint8. In a successful list response, this is the entry count. |
| 2–5 | Start byte, uint32 |
| 6–9 | End byte, uint32 |
| 10 onward | Response payload, if present |

| Type | Request | Response |
| --- | --- | --- |
| 1 | List. Set ID and offsets to zero. | Count in header byte 1, zero offsets, then repeated `[uint8 file ID][filename bytes][NUL]`. Filenames use Java's default charset. |
| 2 | Size. Set the file ID and zero offsets. | Same file ID, zero offsets, four-byte uint32 file size. |
| 3 | Data. Set file ID and inclusive, one-based offsets. | One or more datagrams with that file ID and each chunk's inclusive offsets. |
| 100 / 101 / 102 | | Invalid request type / file ID / offsets. Remaining header fields are zero and there is no payload. |

- Send exactly 10 bytes for each supported request. The shipped `MAX_DATA_SIZE=720` gives a 730-byte receive buffer. Java truncates datagrams beyond that buffer, and the handler reads the backing array. Trailing request bytes are unused by all three operations.
- Each data response carries a 720-byte payload buffer, including the final short chunk. Its meaningful byte count is `end - start + 1`. Discard trailing bytes, which may contain data from a preceding chunk.
- A single data request can span multiple response datagrams. The handler has no separate requested-range cap. Its maximum encoded end offset is `4,294,967,295`, and an end offset past EOF is clamped to file length. Start offsets below 1 or beyond EOF and reversed ranges return 102.
- The size response carries only 32 bits of the file size. Resolve filenames to IDs separately on each server at startup because IDs depend on file enumeration order.

The reference implementation is in `upstream/FileListServer/src/model/`, `upstream/FileListServer/src/server/FileListServer.java`, and `FileListServer/src/server/FileRequestHandler.java`. The configured payload size is in `upstream/FileListServer/conf/server.properties`.
