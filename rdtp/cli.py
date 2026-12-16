"""Command line: list files or download one over several UDP paths.

Examples, from the repository root with both servers running::

    python3 -m rdtp --list
    python3 -m rdtp test2 -o downloads/test2 --expect-file upstream/FileListServer/files/test2
    python3 -m rdtp --path A=127.0.0.1:5000 test1 --md5 <hex> --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

from .client import Progress, TransferError, download
from .metadata import MetadataError, list_files, resolve_file
from .reassembly import file_md5
from .transport import Endpoint, UdpTransport, parse_endpoint

DEFAULT_PATHS = ["A=127.0.0.1:5000", "B=127.0.0.1:5001"]
EXIT_OK, EXIT_MISMATCH, EXIT_ERROR = 0, 1, 2


def parse_paths(values: List[str]) -> Dict[str, Endpoint]:
    paths: Dict[str, Endpoint] = {}
    for index, value in enumerate(values):
        name, sep, endpoint = value.partition("=")
        if not sep:
            name, endpoint = "AB"[index] if index < 2 else f"P{index}", value
        if name in paths:
            raise ValueError(f"path {name!r} is given twice")
        paths[name] = parse_endpoint(endpoint)
    return paths


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m rdtp", description=__doc__.splitlines()[0])
    parser.add_argument("filename", nargs="?", help="file to download, as the server lists it")
    parser.add_argument("--path", action="append", metavar="[NAME=]HOST:PORT",
                        help=f"server endpoint; repeat for each path (default: "
                             f"{' and '.join(DEFAULT_PATHS)})")
    parser.add_argument("--list", action="store_true", help="list the files on each path")
    parser.add_argument("-o", "--output", type=Path,
                        help="where to write the file (default: downloads/FILENAME)")
    expected = parser.add_mutually_exclusive_group()
    expected.add_argument("--md5", help="expected MD5 in hex")
    expected.add_argument("--expect-file", type=Path, help="local copy whose MD5 is expected")
    parser.add_argument("--stall-timeout", type=float, default=30.0,
                        help="give up after this many seconds without new data (default: 30)")
    parser.add_argument("--json", action="store_true", help="print one JSON result object")
    parser.add_argument("--quiet", action="store_true", help="no progress line")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.list and not args.filename:
        parser.error("give a filename or --list")
    try:
        paths = parse_paths(args.path or DEFAULT_PATHS)
    except ValueError as error:
        parser.error(str(error))

    try:
        with UdpTransport(paths) as transport:
            if args.list:
                for path_id in transport.paths:
                    files = list_files(transport, path_id)
                    print(f"{path_id} {paths[path_id][0]}:{paths[path_id][1]}")
                    for name, file_id in sorted(files.items()):
                        print(f"  {file_id:3d}  {name}")
                return EXIT_OK
            return _download(args, paths, transport)
    except (MetadataError, TransferError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_ERROR


def _download(args, paths, transport) -> int:
    metadata = resolve_file(transport, args.filename)
    for path_id, reason in metadata.unavailable.items():
        print(f"warning: leaving out path {path_id}: {reason}", file=sys.stderr)
    expected = args.md5.lower() if args.md5 else (
        file_md5(args.expect_file) if args.expect_file else None)
    output = args.output or Path("downloads") / args.filename
    show = None if args.quiet or args.json else _progress_printer()
    result = download(transport, metadata, output, stall_timeout=args.stall_timeout,
                      on_progress=show)
    if show:
        print(file=sys.stderr)
    verified = None if expected is None else result.md5 == expected

    if args.json:
        print(json.dumps({
            "file": metadata.filename, "output": str(result.path), "bytes": result.size,
            "seconds": result.seconds, "goodput_bytes_per_s": result.goodput,
            "md5": result.md5, "expected_md5": expected, "md5_ok": verified,
            "datagrams": result.datagrams, "ignored_datagrams": result.ignored_datagrams,
            "paths": {str(path_id): {
                "endpoint": f"{paths[path_id][0]}:{paths[path_id][1]}",
                "file_id": metadata.file_id_by_path[path_id],
                **{key: getattr(m, key) for key in m.__dataclass_fields__},
                "duplicate_bytes": m.duplicate_bytes,
            } for path_id, m in result.metrics.items()},
            "unavailable": {str(k): v for k, v in metadata.unavailable.items()},
        }))
    else:
        print(f"{metadata.filename}: {result.size} bytes in {result.seconds:.2f} s "
              f"({result.goodput / 1000:.1f} kB/s) -> {result.path}")
        print(f"MD5 {result.md5}" + ("" if verified is None else
                                     " matches" if verified else f" != expected {expected}"))
        for path_id, m in result.metrics.items():
            share = m.unique_bytes / result.size if result.size else 0.0
            rtt = f"{m.srtt * 1000:.0f} ms" if m.srtt is not None else "-"
            rate = f"{m.throughput / 1000:.0f} kB/s" if m.throughput else "-"
            print(f"  {path_id}: {share:6.1%} of file, {m.requests} requests, "
                  f"{m.timeouts} timeouts, {m.retried_bytes} retried B, "
                  f"{m.duplicate_bytes} duplicate B, RTT {rtt}, rate {rate}")
    return EXIT_MISMATCH if verified is False else EXIT_OK


def _progress_printer():
    def show(progress: Progress) -> None:
        share = progress.received / progress.size if progress.size else 1.0
        rate = progress.received / progress.elapsed / 1000 if progress.elapsed else 0.0
        print(f"\r{share:6.1%}  {progress.received}/{progress.size} B  {rate:.0f} kB/s",
              end="", file=sys.stderr, flush=True)
    return show


if __name__ == "__main__":
    sys.exit(main())
