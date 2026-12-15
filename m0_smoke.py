#!/usr/bin/env python3
"""Check the bundled FileListServer fixtures over UDP."""
import argparse
import socket
import statistics
import struct
import time
from pathlib import Path

HEADER = struct.Struct("!BBII")
CHUNK_SIZE = 720
PORTS = (5000, 5001)
FILES = Path(__file__).resolve().parent / "upstream" / "FileListServer" / "files"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def receive(sock):
    packet = sock.recv(65535)
    require(len(packet) >= HEADER.size, "response header is truncated")
    return HEADER.unpack_from(packet), packet[HEADER.size:]


def exchange(sock, kind, file_id=0, start=0, end=0):
    sock.send(HEADER.pack(kind, file_id, start, end))
    return receive(sock)


def open_connection(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(2)
    sock.connect(("127.0.0.1", port))
    return sock


def check_range(sock, file_id, start, end, fixture):
    sock.send(HEADER.pack(3, file_id, start, end))
    last = min(end, len(fixture))
    expected = {
        offset: min(offset + CHUNK_SIZE - 1, last)
        for offset in range(start, last + 1, CHUNK_SIZE)
    }
    while expected:
        (kind, actual_id, first, final), payload = receive(sock)
        require(kind == 3 and actual_id == file_id, "wrong data type or file ID")
        require(expected.pop(first, None) == final, f"unexpected chunk {first}–{final}")
        require(len(payload) == CHUNK_SIZE, "wrong data datagram size")
        require(payload[: final - first + 1] == fixture[first - 1 : final],
                f"file bytes differ at offsets {first}–{final}")


def check_server(port):
    fixture = (FILES / "test1").read_bytes()
    with open_connection(port) as sock:
        (kind, count, start, end), payload = exchange(sock, 1)
        require((kind, start, end) == (1, 0, 0), "wrong list header")
        entries = {}
        cursor = 0
        for _ in range(count):
            stop = payload.find(b"\0", cursor + 1)
            require(stop > cursor + 1, "invalid list entry")
            name = payload[cursor + 1 : stop].decode("ascii")
            entries[name] = payload[cursor]
            cursor = stop + 1
        require(cursor == len(payload) and count == len(entries), "list count mismatch")
        require(entries.keys() == {path.name for path in FILES.iterdir() if path.is_file()},
                "list does not match bundled fixture names")
        require(len(set(entries.values())) == count, "duplicate file IDs")
        file_id = entries["test1"]

        header, payload = exchange(sock, 2, file_id)
        require(header == (2, file_id, 0, 0), "wrong size header")
        require(payload == struct.pack("!I", len(fixture)), "wrong file size")
        check_range(sock, file_id, 1, 1, fixture)
        check_range(sock, file_id, 257, 1777, fixture)
        check_range(sock, file_id, len(fixture) - 2, len(fixture) + 20, fixture)
        require(exchange(sock, 3, file_id, 0, 1) == ((102, 0, 0, 0), b""),
                "wrong error for offset zero")
    print(f"PASS UDP {port}: {count} files, test1={len(fixture)} bytes, "
          "single byte, 3 chunks, EOF clamp, offset-zero rejection")


def check_delay(shaped_port):
    samples = {port: [] for port in PORTS}
    with open_connection(PORTS[0]) as first, open_connection(PORTS[1]) as second:
        for _ in range(5):
            for port, sock in zip(PORTS, (first, second)):
                start = time.monotonic()
                header, _ = exchange(sock, 1)
                require(header[0] == 1, "delay probe did not return a file list")
                samples[port].append((time.monotonic() - start) * 1000)
    medians = {port: statistics.median(values) for port, values in samples.items()}
    other_port = next(port for port in PORTS if port != shaped_port)
    result = ", ".join(f"{port}={delay:.1f} ms" for port, delay in medians.items())
    require(medians[shaped_port] >= 105 and medians[other_port] < 45,
            f"expected 120 ms netem on port {shaped_port}: {result}")
    print(f"PASS netem on UDP {shaped_port}: median RTT {result}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shaped-port", type=int, choices=PORTS)
    args = parser.parse_args()
    if args.shaped_port is None:
        for port in PORTS:
            check_server(port)
    else:
        check_delay(args.shaped_port)
