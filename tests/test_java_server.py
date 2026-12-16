"""End-to-end downloads from two real FileListServer processes.

Skipped unless the server is built (see README.md) and Java is available. Set
RDTP_SKIP_JAVA=1 to skip it anyway.
"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from rdtp.client import download
from rdtp.metadata import NoReply, list_files, resolve_file
from rdtp.reassembly import file_md5
from rdtp.transport import UdpTransport

from .fake_server import unused_udp_port

SERVER = Path(__file__).resolve().parent.parent / "upstream" / "FileListServer"
JAR = SERVER / "target" / "FileListServer-1.0.0.jar"


def java_command():
    home = os.environ.get("JAVA_HOME")
    if home and (Path(home) / "bin" / "java").exists():
        return str(Path(home) / "bin" / "java")
    return shutil.which("java")


@unittest.skipIf(os.environ.get("RDTP_SKIP_JAVA"), "RDTP_SKIP_JAVA is set")
@unittest.skipUnless(JAR.exists(), "FileListServer is not built")
@unittest.skipUnless(java_command(), "java is not installed")
class JavaServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        run_dir = Path(cls.tmp.name)
        for name in ("conf", "files"):
            (run_dir / name).symlink_to(SERVER / name)
        classpath = os.pathsep.join([str(JAR), str(SERVER / "target" / "lib" / "*")])
        cls.ports = [unused_udp_port(), unused_udp_port()]
        cls.servers = [
            subprocess.Popen([java_command(), "-Djava.net.preferIPv4Stack=true", "-cp", classpath,
                              "server.FileListServer", str(port)],
                             cwd=run_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for port in cls.ports
        ]
        cls.endpoints = {"A": ("127.0.0.1", cls.ports[0]), "B": ("127.0.0.1", cls.ports[1])}
        try:
            with UdpTransport(cls.endpoints) as transport:
                for path_id in transport.paths:
                    cls._wait_for(transport, path_id)
        except BaseException:
            cls.tearDownClass()
            raise

    @staticmethod
    def _wait_for(transport, path_id):
        stop = time.monotonic() + 20
        while True:
            try:
                return list_files(transport, path_id, timeout=0.2, attempts=1)
            except NoReply:
                if time.monotonic() > stop:
                    raise

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.terminate()
            server.wait(timeout=10)
        cls.tmp.cleanup()

    def test_downloads_match_the_fixtures(self):
        with UdpTransport(self.endpoints) as transport:
            for name in ("test1", "test2", "test3.6M"):
                with self.subTest(file=name):
                    metadata = resolve_file(transport, name)
                    self.assertEqual(set(metadata.file_id_by_path), {"A", "B"})
                    output = Path(self.tmp.name) / "out" / name
                    result = download(transport, metadata, output)
                    expected = file_md5(SERVER / "files" / name)
                    self.assertEqual(result.md5, expected)
                    self.assertEqual(file_md5(output), expected)
                    self.assertGreater(result.metrics["A"].unique_bytes, 0)
                    self.assertGreater(result.metrics["B"].unique_bytes, 0)


if __name__ == "__main__":
    unittest.main()
