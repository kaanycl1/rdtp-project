# RDTP: reliable file download over two UDP paths

A Python client for the CS 468 Reliable Data Transfer Protocol project. It downloads one file from the course FileListServer over two UDP connections at once. It moves more of the file to whichever connection is faster at the moment, recovers lost and late packets, and checks the result with MD5.

## System requirements

- Linux, or macOS with Docker Desktop. The project description rules out Windows.
- Python 3.9 or newer. The client uses only the standard library, so there is nothing to install or compile.
- Docker, to run the course server with `tc` shaping. The first start needs internet access, because the image is built from the course repository.
- Optional: JDK 11+ and Maven, to build the server outside Docker and run its integration test.

Run every command below from this folder.

## 1. Start the server with tc

```bash
benchmarks/course_docker/serve.sh
```

This builds the course server image and starts FileListServer on UDP ports 5000 and 5001. It also starts the unchanged `tc_policy.sh` with the course policies `policy1` and `policy2`. The script prints the `tc` log (`setting rate on lo 2 500Kbps`, `setting loss on lo 1 10%`, ...). Wait for the `ready` line before you start the client. Ctrl-C stops and removes the container.

`benchmarks/course_docker/Dockerfile` is the course Dockerfile with two changes. Docker Hub no longer has `openjdk:8-jre-alpine`, so the runtime image is `eclipse-temurin:8-jre-alpine`. The clone is pinned to the server revision in `upstream/`. To serve other files, set `FILES_DIR=/path/to/files` before you run the script.

## 2. Run the client

In a second terminal:

```bash
python3 -m rdtp 127.0.0.1:5000 127.0.0.1:5001 --verify-dir upstream/FileListServer/files
```

1. The client prints the file list and asks `Enter a number:`. Enter a file ID.
2. It gets the file size and starts the download. While the download runs, it shows:
   - progress and elapsed time
   - for each connection: current and average speed, loss rate, and current and average RTT
3. When the download finishes, it prints:
   - the download time in ms and the MD5 hash
   - the MD5 check against the copy of the same name in `--verify-dir`, as true or false
   - the file size, the total downloaded bytes, and their ratio
   - the number of part requests and timeouts
   - a table with the statistics of each connection
4. It then shows the file list again.

Enter `q` to quit. Ctrl-C during a download cancels only that download. Downloaded files go to `downloads/`.

Other options (`python3 -m rdtp --help` shows all of them):

| Option | Effect |
| --- | --- |
| `--list` | Print the file list and exit. |
| `--file NAME_OR_ID` | Download one file without the menu, then exit. The exit code is 0 on success, 1 on an MD5 mismatch, and 2 on an error. |
| `--md5 HEX`, `--expect-file F` | With `--file`, check the download against this MD5, or against the MD5 of file F. |
| `--json` | With `--file`, print the result as one JSON object. |
| `--output-dir DIR`, `-o FILE` | Write downloads to DIR, or with `--file`, to FILE. |
| `--quiet` | Do not show the live statistics. |

For connections on two different hosts or interfaces, give each `HOST:PORT`. You can also name a path with `NAME=HOST:PORT`.

## 3. Run the tests

```bash
python3 -m unittest
```

The tests cover:

- the packet format, the scheduler, and file reassembly
- full downloads over real UDP sockets from a fake server that drops packets and sends errors
- simulated runs that follow the course `tc` policies

One more test downloads from two real FileListServer processes. It runs only when Java is installed and the server is built:

```bash
mvn -f upstream/FileListServer/pom.xml package
```

## How it works

| File | Role |
| --- | --- |
| `rdtp/protocol.py` | Encodes requests and decodes responses. The header is `type, file_id, start_byte, end_byte` (1+1+4+4 bytes, big endian). Byte offsets are one-based and inclusive. |
| `rdtp/transport.py` | One non-blocking UDP socket per path, with a large receive buffer. All sockets are read from one loop. |
| `rdtp/metadata.py` | Asks each server for the file list and the file size, retrying with growing timeouts. It also measures each server's packet payload size: 1000 bytes in the course Docker image, 720 with `conf/server.properties`. |
| `rdtp/scheduler.py` | Decides which byte range to request on which path, and when a request has been lost. |
| `rdtp/reassembly.py` | Writes each payload at its offset in `FILE.part`, keeps track of which bytes are still missing, and renames the file when it is complete. |
| `rdtp/client.py` | The transfer loop: plan requests, send them, receive replies, write them, repeat. |
| `rdtp/cli.py` | The menu, the live statistics, and the summary. |

The scheduler decides what to request and when to give up on a request:

- **Request size.** Each path measures its delivery rate and its round-trip time. It keeps about one RTT's worth of data in flight (`rate × (min RTT + queue target)`), so a faster path is asked for more.
- **Pull model.** Requests are cut from the missing bytes only when a path has room. Work therefore moves to a path as soon as it speeds up.
- **Timeouts.** Each request gets a deadline from the path's RTT (RFC 6298 style, with backoff). The deadline also counts the bytes queued ahead of the request on the same path.
- **Loss detection.** A request is also retried early when a newer request on the same path finishes first. The server sends replies in order, so the older reply was lost. This rule is switched off on a path that has delivered packets out of order: with zero `tc` delay, the server's threads can send replies out of order, and the rule would then retry packets that were not lost.
- **Endgame.** Near the end of the file, the last missing ranges are also requested on the other path, so a slow path cannot hold up the finish.
- **Duplicates.** Bytes that are already written are never written again. The client also ignores packets that are malformed, are for another file, or arrive late.

## Benchmarks

`benchmarks/course_docker/compare.sh FILE` compares path A alone, path B alone, and both paths, using the course container and policies. It shifts each run to start at a different point of the 180-second `tc` cycle. `REPEATS=3` repeats each case.

Example: test3.6M, three runs of each case. Both paths were 1.07 to 1.43 times faster than the better single path at every point of the cycle, and every download passed the MD5 check.
