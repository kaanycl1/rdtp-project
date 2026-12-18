"""Client modules over real UDP sockets against the Python fake server."""
import contextlib
import hashlib
import io
import json
import random
import tempfile
import unittest
from pathlib import Path

from rdtp import cli
from rdtp.client import Progress, TransferError, download
from rdtp.metadata import MetadataError, list_files, resolve_file
from rdtp.transport import UdpTransport, parse_endpoint
from rdtp.types import PathMetrics

from .fake_server import FakeServer, unused_udp_port

CONTENT = random.Random(1).randbytes(300_000) if hasattr(random.Random, "randbytes") \
    else bytes(random.Random(1).getrandbits(8) for _ in range(300_000))
FILES = {"big": CONTENT, "small": b"hello", "empty": b""}
FAST = {"timeout": 0.05, "attempts": 3}


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def fetch(self, servers, name="big", **options):
        endpoints = {path: server.endpoint for path, server in servers.items()}
        with UdpTransport(endpoints) as transport:
            metadata = resolve_file(transport, name, **FAST)
            return metadata, download(transport, metadata, self.out, **options)

    def test_two_paths_with_different_file_ids(self):
        with FakeServer(FILES, ids={"big": 7, "small": 1, "empty": 2}) as a, \
                FakeServer(FILES, ids={"big": 3, "small": 9, "empty": 4}) as b:
            metadata, result = self.fetch({"A": a, "B": b})
        self.assertEqual(dict(metadata.file_id_by_path), {"A": 7, "B": 3})
        self.assertEqual(self.out.read_bytes(), CONTENT)
        self.assertEqual(result.md5, hashlib.md5(CONTENT).hexdigest())
        self.assertGreater(result.metrics["A"].unique_bytes, 0)
        self.assertGreater(result.metrics["B"].unique_bytes, 0)

    def test_detects_each_server_chunk_size(self):
        with FakeServer(FILES, chunk=1000) as a, FakeServer(FILES, chunk=720) as b:
            metadata, result = self.fetch({"A": a, "B": b})
        self.assertEqual(dict(metadata.chunk_size_by_path), {"A": 1000, "B": 720})
        self.assertEqual(metadata.chunk_size, 720)
        self.assertEqual(self.out.read_bytes(), CONTENT)
        self.assertEqual(result.ignored_datagrams, 0)
        with FakeServer(FILES, chunk=1000) as a:
            metadata, result = self.fetch({"A": a})
        self.assertEqual(metadata.chunk_size, 1000)
        self.assertEqual(self.out.read_bytes(), CONTENT)
        self.assertEqual(result.ignored_datagrams, 0)

    def test_recovers_from_ten_percent_loss(self):
        with FakeServer(FILES, loss=0.1, seed=2) as a, FakeServer(FILES, loss=0.1, seed=3) as b:
            _, result = self.fetch({"A": a, "B": b})
        self.assertEqual(self.out.read_bytes(), CONTENT)
        self.assertGreater(sum(m.retried_bytes for m in result.metrics.values()), 0)
        for m in result.metrics.values():
            self.assertGreater(m.loss_rate, 0.02)
            self.assertLess(m.loss_rate, 0.3)

    def test_no_loss_reported_without_loss(self):
        with FakeServer(FILES) as a, FakeServer(FILES) as b:
            _, result = self.fetch({"A": a, "B": b})
        self.assertEqual([m.lost_bytes for m in result.metrics.values()], [0, 0])

    def test_silent_and_closed_paths_are_left_out(self):
        with FakeServer(FILES) as a, FakeServer(FILES, mode="silent") as b:
            endpoints = {"A": a.endpoint, "B": b.endpoint, "C": ("127.0.0.1", unused_udp_port())}
            with UdpTransport(endpoints) as transport:
                metadata = resolve_file(transport, "big", **FAST)
                result = download(transport, metadata, self.out)
        self.assertEqual(set(metadata.file_id_by_path), {"A"})
        self.assertEqual(set(metadata.unavailable), {"B", "C"})
        self.assertEqual(self.out.read_bytes(), CONTENT)
        self.assertEqual(set(result.metrics), {"A"})

    def test_empty_file(self):
        with FakeServer(FILES) as a:
            _, result = self.fetch({"A": a}, name="empty")
        self.assertEqual(self.out.read_bytes(), b"")
        self.assertEqual(result.md5, hashlib.md5(b"").hexdigest())

    def test_metadata_errors(self):
        with FakeServer(FILES) as a, FakeServer({"big": CONTENT[:-1]}) as b:
            with UdpTransport({"A": a.endpoint, "B": b.endpoint}) as transport:
                self.assertEqual(set(list_files(transport, "A", **FAST)), set(FILES))
                with self.assertRaisesRegex(MetadataError, "no file named 'small'"):
                    resolve_file(transport, "small", **FAST)
                with self.assertRaisesRegex(MetadataError, "different sizes"):
                    resolve_file(transport, "big", **FAST)
        with FakeServer(FILES, mode="silent") as a:
            with UdpTransport({"A": a.endpoint}) as transport:
                with self.assertRaisesRegex(MetadataError, "no path answered"):
                    resolve_file(transport, "big", **FAST)

    def test_stalled_transfer_gives_up(self):
        with FakeServer(FILES, mode="no_data") as a:
            with self.assertRaisesRegex(TransferError, "no new data"):
                self.fetch({"A": a}, stall_timeout=0.3)
        self.assertFalse(self.out.exists())

    def test_server_error_stops_the_transfer(self):
        with FakeServer(FILES, mode="data_error") as a:
            with self.assertRaisesRegex(TransferError, "invalid start or end byte"):
                self.fetch({"A": a})


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_download_verify_and_list(self):
        with tempfile.TemporaryDirectory() as tmp, FakeServer(FILES) as a, FakeServer(FILES) as b:
            paths = [f"A=127.0.0.1:{a.port}", f"B=127.0.0.1:{b.port}"]
            expected = Path(tmp) / "expected"
            expected.write_bytes(CONTENT)
            output = Path(tmp) / "big"
            code, out, _ = self.run_cli(*paths, "--file", "big", "-o", str(output),
                                        "--expect-file", str(expected), "--json")
            self.assertEqual(code, cli.EXIT_OK)
            result = json.loads(out)
            self.assertTrue(result["md5_ok"])
            self.assertEqual(result["bytes"], len(CONTENT))
            self.assertGreaterEqual(result["downloaded_bytes"], len(CONTENT))
            self.assertEqual(set(result["paths"]), {"A", "B"})

            code, out, _ = self.run_cli(*paths, "--file", "big", "-o", str(output),
                                        "--md5", "0" * 32, "--quiet")
            self.assertEqual(code, cli.EXIT_MISMATCH)
            self.assertIn("MD5 verification: false", out)

            code, out, _ = self.run_cli(*paths, "--list")
            self.assertEqual(code, cli.EXIT_OK)
            self.assertIn("big", out)

            code, _, err = self.run_cli(*paths, "--file", "missing", "-o", str(output))
            self.assertEqual(code, cli.EXIT_ERROR)
            self.assertIn("no file named", err)

    def test_file_by_id_prints_the_summary(self):
        with tempfile.TemporaryDirectory() as tmp, FakeServer(FILES) as a, FakeServer(FILES) as b:
            listing = self.run_cli(f"127.0.0.1:{a.port}", "--list")[1]
            file_id = next(line.split()[0] for line in listing.splitlines()
                           if line.split()[-1] == "big")
            reference = Path(tmp) / "ref"
            reference.mkdir()
            (reference / "big").write_bytes(CONTENT)
            code, out, _ = self.run_cli(f"127.0.0.1:{a.port}", f"127.0.0.1:{b.port}",
                                        "--file", file_id, "--output-dir", str(Path(tmp) / "out"),
                                        "--verify-dir", str(reference), "--quiet")
            self.assertEqual(code, cli.EXIT_OK)
            self.assertRegex(out, rf"File {file_id} has been downloaded in \d+ ms\. "
                                  rf"The md5 hash is {hashlib.md5(CONTENT).hexdigest()}\.")
            self.assertIn("MD5 verification: true", out)
            self.assertRegex(out, r"File size / downloaded: [01]\.\d{3}")
            self.assertRegex(out, r"Part requests: \d+")
            self.assertEqual((Path(tmp) / "out" / "big").read_bytes(), CONTENT)

    def test_interactive_menu(self):
        with tempfile.TemporaryDirectory() as tmp, FakeServer(FILES) as a, FakeServer(FILES) as b:
            listing = self.run_cli(f"127.0.0.1:{a.port}", "--list")[1]
            file_id = next(line.split()[0] for line in listing.splitlines()
                           if line.split()[-1] == "big")
            answers = iter(["7x", file_id, "q"])
            prompts = []

            def answer(prompt):
                prompts.append(prompt)
                return next(answers)

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
                code = cli.main([f"127.0.0.1:{a.port}", f"127.0.0.1:{b.port}",
                                 "--output-dir", tmp, "--quiet"], input_fn=answer)
            out = stdout.getvalue()
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(prompts, ["Enter a number: "] * 3)
            self.assertEqual(out.count("File List:"), 3)
            self.assertIn(f"{file_id}\tbig", out)
            self.assertIn("There is no file '7x'", out)
            self.assertIn(f"File {file_id} has been selected. Getting the size information...",
                          out)
            self.assertIn(f"File {file_id} is {len(CONTENT)} bytes. Starting to download...", out)
            self.assertIn("MD5 verification: not checked", out)
            self.assertEqual((Path(tmp) / "big").read_bytes(), CONTENT)

    def test_live_statistics(self):
        out = io.StringIO()
        show = cli.LiveStats(out, {"A": "h:1"})
        metrics = PathMetrics(unique_bytes=500, received_bytes=600, requested_bytes=1000,
                              requests=3, timeouts=1, retried_bytes=0, late_chunks=0,
                              in_flight_bytes=200, window_bytes=0, srtt=0.05, min_rtt=0.04,
                              rto=0.2, throughput=None, last_rtt=0.06, mean_rtt=0.05,
                              late_bytes=100, expired_bytes=300)
        show(Progress(1.0, 500, 1000, {"A": metrics}))
        text = out.getvalue()
        self.assertIn(" 50.0%  500/1,000 bytes", text)
        self.assertIn("A h:1: speed - (average 0.6 kB/s), loss 20.0%, RTT 60 ms (average 50 ms)",
                      text)

    def test_path_arguments(self):
        self.assertEqual(cli.parse_paths(["127.0.0.1:5000", "x=[::1]:5001"]),
                         {"A": ("127.0.0.1", 5000), "x": ("::1", 5001)})
        with self.assertRaises(ValueError):
            parse_endpoint("localhost")
        with self.assertRaises(ValueError):
            cli.parse_paths(["A=h:1", "A=h:2"])


if __name__ == "__main__":
    unittest.main()
