"""Command line client for RDTP.

Without ``--file`` or ``--list`` the client is interactive, as the project
description asks. It prints the server's file list, downloads the file whose
number is entered, and then shows the list again. Examples, from the
repository root with both servers running::

    python3 -m rdtp 127.0.0.1:5000 127.0.0.1:5001
    python3 -m rdtp 127.0.0.1:5000 127.0.0.1:5001 --verify-dir upstream/FileListServer/files
    python3 -m rdtp --list
    python3 -m rdtp --file test2 --expect-file upstream/FileListServer/files/test2
    python3 -m rdtp A=127.0.0.1:5000 --file 1 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, TextIO, Tuple

from .client import Progress, TransferError, TransferResult, download
from .metadata import FileMetadata, MetadataError, NoReply, list_files, resolve_file
from .reassembly import file_md5
from .transport import Endpoint, UdpTransport, parse_endpoint
from .types import PathId, PathMetrics

DEFAULT_PATHS = ["A=127.0.0.1:5000", "B=127.0.0.1:5001"]
EXIT_OK, EXIT_MISMATCH, EXIT_ERROR = 0, 1, 2
QUIT_WORDS = {"q", "quit", "exit"}


def parse_paths(values: List[str]) -> Dict[str, Endpoint]:
    """Map ``[NAME=]HOST:PORT`` values to endpoints. Unnamed paths are A, B, P2, ..."""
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
    parser = argparse.ArgumentParser(
        prog="python3 -m rdtp", formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__.split("\n\n")[0] + "\n\n" + __doc__.split("\n\n")[1])
    parser.add_argument("endpoints", nargs="*", metavar="[NAME=]HOST:PORT",
                        help=f"one server endpoint per path (default: {' '.join(DEFAULT_PATHS)})")
    parser.add_argument("--file", metavar="NAME_OR_ID",
                        help="download this file once and exit instead of showing the menu")
    parser.add_argument("--list", action="store_true", help="print the file list and exit")
    parser.add_argument("-o", "--output", type=Path,
                        help="where to write the --file download (default: OUTPUT_DIR/NAME)")
    parser.add_argument("--output-dir", type=Path, default=Path("downloads"),
                        help="folder for downloaded files (default: downloads)")
    expected = parser.add_mutually_exclusive_group()
    expected.add_argument("--md5", help="expected MD5 of the --file download, in hex")
    expected.add_argument("--expect-file", type=Path,
                          help="local copy whose MD5 the --file download must match")
    expected.add_argument("--verify-dir", type=Path,
                          help="folder with reference copies; each download is checked "
                               "against the file of the same name, such as "
                               "upstream/FileListServer/files")
    parser.add_argument("--stall-timeout", type=float, default=30.0,
                        help="give up after this many seconds without new data (default: 30)")
    parser.add_argument("--json", action="store_true",
                        help="with --file, print one JSON result object")
    parser.add_argument("--quiet", action="store_true", help="no live statistics")
    return parser


def main(argv: Optional[List[str]] = None, input_fn: Callable[[str], str] = input) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if (args.output or args.md5 or args.expect_file or args.json) and not args.file:
        parser.error("-o, --md5, --expect-file and --json need --file")
    try:
        paths = parse_paths(args.endpoints or DEFAULT_PATHS)
    except ValueError as error:
        parser.error(str(error))

    try:
        with UdpTransport(paths) as transport:
            if args.list:
                for path_id in transport.paths:
                    files = list_files(transport, path_id)
                    print(f"{path_id} {_endpoint(paths, path_id)}")
                    for name, file_id in sorted(files.items(), key=lambda item: item[1]):
                        print(f"  {file_id:3d}  {name}")
                return EXIT_OK
            if args.file:
                return _download_once(args, paths, transport)
            return _interactive(args, paths, transport, input_fn)
    except (MetadataError, TransferError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_ERROR


# ------------------------------------------------------------------ modes

def _interactive(args, paths, transport, input_fn) -> int:
    """List, ask, download, repeat. Leave on q, an empty input stream, or Ctrl-C."""
    while True:
        catalog = _catalog(transport)
        print("File List:")
        for file_id, name in sorted(catalog.items()):
            print(f"{file_id}\t{name}")
        try:
            choice = input_fn("Enter a number: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return EXIT_OK
        if choice.lower() in QUIT_WORDS:
            return EXIT_OK
        if not choice:
            continue
        if not choice.isdigit() or int(choice) not in catalog:
            print(f"There is no file {choice!r}. Enter one of the numbers above, or q to quit.\n")
            continue

        file_id, name = int(choice), catalog[int(choice)]
        print(f"File {file_id} has been selected. Getting the size information...")
        try:
            metadata = resolve_file(transport, name)
        except MetadataError as error:
            print(f"Could not get the file size: {error}\n")
            continue
        _warn_unavailable(metadata)
        print(f"File {file_id} is {metadata.size} bytes. Starting to download...")
        expected, reference = _expected_md5(args, name)
        try:
            result = _run_download(args, transport, metadata, paths,
                                   args.output_dir / name)
        except TransferError as error:
            print(f"\nDownload failed: {error}\n")
            continue
        except KeyboardInterrupt:
            print("\nDownload interrupted.\n")
            continue
        _print_summary(sys.stdout, file_id, metadata, result, paths, expected, reference)
        print()


def _download_once(args, paths, transport) -> int:
    name = args.file
    file_id: Optional[int] = None
    if name.isdigit():
        file_id = int(name)
        catalog = _catalog(transport)
        if file_id not in catalog:
            raise MetadataError(f"there is no file with ID {file_id}; the servers list "
                                + ", ".join(f"{i}={n}" for i, n in sorted(catalog.items())))
        name = catalog[file_id]
    metadata = resolve_file(transport, name)
    _warn_unavailable(metadata)
    if file_id is None:
        file_id = next(iter(metadata.file_id_by_path.values()))
    expected, reference = _expected_md5(args, name)
    output = args.output or args.output_dir / name
    result = _run_download(args, transport, metadata, paths, output, live=not args.json)
    verified = None if expected is None else result.md5 == expected

    if args.json:
        print(json.dumps({
            "file": metadata.filename, "output": str(result.path), "bytes": result.size,
            "seconds": result.seconds, "goodput_bytes_per_s": result.goodput,
            "md5": result.md5, "expected_md5": expected, "md5_ok": verified,
            "downloaded_bytes": _downloaded(result.metrics),
            "requests": sum(m.requests for m in result.metrics.values()),
            "datagrams": result.datagrams, "ignored_datagrams": result.ignored_datagrams,
            "paths": {str(path_id): {
                "endpoint": _endpoint(paths, path_id),
                "file_id": metadata.file_id_by_path[path_id],
                **{key: getattr(m, key) for key in m.__dataclass_fields__},
                "duplicate_bytes": m.duplicate_bytes,
                "lost_bytes": m.lost_bytes,
            } for path_id, m in result.metrics.items()},
            "unavailable": {str(k): v for k, v in metadata.unavailable.items()},
        }))
    else:
        _print_summary(sys.stdout, file_id, metadata, result, paths, expected, reference)
    return EXIT_MISMATCH if verified is False else EXIT_OK


# ---------------------------------------------------------------- helpers

def _catalog(transport: UdpTransport) -> Dict[int, str]:
    """File IDs and names from the first path that answers a list request."""
    errors = []
    for path_id in transport.paths:
        try:
            files = list_files(transport, path_id)
        except NoReply as error:
            errors.append(str(error))
            continue
        return {file_id: name for name, file_id in files.items()}
    raise MetadataError("no server answered the file list request: " + "; ".join(errors))


def _expected_md5(args, name: str) -> Tuple[Optional[str], Optional[str]]:
    """The MD5 to check against and where it came from, or ``(None, None)``."""
    if args.md5:
        return args.md5.lower(), "--md5"
    reference = args.expect_file
    if reference is None and args.verify_dir is not None:
        reference = args.verify_dir / name
    if reference is not None and reference.is_file():
        return file_md5(reference), str(reference)
    return None, None


def _run_download(args, transport, metadata, paths, output, live=True) -> TransferResult:
    show = None
    if live and not args.quiet:
        show = LiveStats(sys.stdout, {p: _endpoint(paths, p) for p in metadata.file_id_by_path})
    return download(transport, metadata, output, stall_timeout=args.stall_timeout,
                    on_progress=show)


def _warn_unavailable(metadata: FileMetadata) -> None:
    for path_id, reason in metadata.unavailable.items():
        print(f"warning: leaving out path {path_id}: {reason}", file=sys.stderr)


def _endpoint(paths: Mapping[str, Endpoint], path_id: PathId) -> str:
    host, port = paths[path_id]
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _downloaded(metrics: Mapping[PathId, PathMetrics]) -> int:
    """File payload bytes received on all paths, duplicates included."""
    return sum(m.received_bytes for m in metrics.values())


def _ms(seconds: Optional[float]) -> str:
    return "-" if seconds is None else f"{seconds * 1000:.0f} ms"


def _rate(bytes_per_s: Optional[float]) -> str:
    return "-" if bytes_per_s is None else f"{bytes_per_s / 1000:.1f} kB/s"


class LiveStats:
    """Redraws a block of per-connection statistics while a download runs."""

    def __init__(self, out: TextIO, endpoints: Mapping[PathId, str]):
        self.out = out
        self.endpoints = endpoints
        self.redraw = out.isatty()
        self.lines = 0
        self.last: Optional[Progress] = None

    def __call__(self, progress: Progress) -> None:
        lines = [self._total_line(progress)]
        for path_id, m in progress.metrics.items():
            lines.append(self._path_line(path_id, m, progress))
        if self.redraw and self.lines:
            self.out.write(f"\x1b[{self.lines}F\x1b[J")
        self.out.write("\n".join(lines) + "\n")
        self.out.flush()
        self.lines = len(lines)
        self.last = progress

    def _total_line(self, progress: Progress) -> str:
        share = progress.received / progress.size if progress.size else 1.0
        speed = progress.received / progress.elapsed if progress.elapsed > 0 else None
        return (f"{share:6.1%}  {progress.received:,}/{progress.size:,} bytes  "
                f"elapsed {progress.elapsed:.1f} s  average {_rate(speed)}")

    def _path_line(self, path_id: PathId, m: PathMetrics, progress: Progress) -> str:
        now = None
        if self.last is not None and path_id in self.last.metrics:
            interval = progress.elapsed - self.last.elapsed
            if interval > 0:
                now = (m.received_bytes - self.last.metrics[path_id].received_bytes) / interval
        average = m.received_bytes / progress.elapsed if progress.elapsed > 0 else None
        return (f"  {path_id} {self.endpoints.get(path_id, '')}: speed {_rate(now)} "
                f"(average {_rate(average)}), loss {m.loss_rate:.1%}, "
                f"RTT {_ms(m.last_rtt)} (average {_ms(m.mean_rtt)})")


def _print_summary(out: TextIO, file_id: int, metadata: FileMetadata, result: TransferResult,
                   paths: Mapping[str, Endpoint], expected: Optional[str],
                   reference: Optional[str]) -> None:
    metrics = result.metrics
    downloaded = _downloaded(metrics)
    requests = sum(m.requests for m in metrics.values())
    timeouts = sum(m.timeouts for m in metrics.values())
    ratio = result.size / downloaded if downloaded else 1.0
    print(f"File {file_id} has been downloaded in {result.seconds * 1000:.0f} ms. "
          f"The md5 hash is {result.md5}.", file=out)
    if expected is None:
        print("MD5 verification: not checked (no reference copy; see --verify-dir)", file=out)
    else:
        verified = result.md5 == expected
        print(f"MD5 verification: {str(verified).lower()} "
              f"({'matches' if verified else f'expected {expected} from'} {reference})", file=out)
    print(f"Saved to {result.path}", file=out)
    print(f"File size: {result.size:,} bytes | Total downloaded: {downloaded:,} bytes | "
          f"File size / downloaded: {ratio:.3f}", file=out)
    print(f"Part requests: {requests} | Timeouts: {timeouts} | "
          f"Average speed: {_rate(result.goodput if result.seconds > 0 else None)}", file=out)
    header = ("Path", "Endpoint", "Share", "Downloaded", "Requests", "Timeouts", "Loss",
              "RTT avg", "RTT min", "Speed")
    rows = [header]
    for path_id, m in metrics.items():
        share = m.unique_bytes / result.size if result.size else 0.0
        speed = m.received_bytes / result.seconds if result.seconds > 0 else None
        rows.append((str(path_id), _endpoint(paths, path_id), f"{share:.1%}",
                     f"{m.received_bytes:,}", str(m.requests), str(m.timeouts),
                     f"{m.loss_rate:.1%}", _ms(m.mean_rtt), _ms(m.min_rtt), _rate(speed)))
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    for row in rows:
        print("  " + "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip(),
              file=out)


if __name__ == "__main__":
    sys.exit(main())
