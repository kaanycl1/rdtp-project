import hashlib
import tempfile
import unittest
from pathlib import Path

from rdtp.reassembly import Reassembly, file_md5
from rdtp.types import ByteRange, DataChunk

DATA = bytes(range(256)) * 10  # 2560 bytes


def chunk(start, end, data=DATA):
    return DataChunk("A", 1, ByteRange(start, end), data[start - 1:end])


class ReassemblyTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.dest = Path(self.dir.name) / "out" / "file"

    def tearDown(self):
        self.dir.cleanup()

    def test_out_of_order_and_duplicate_chunks_build_the_file(self):
        r = Reassembly(self.dest, len(DATA))
        self.assertEqual(r.write_chunk(chunk(1441, 2160)), 720)
        self.assertEqual(r.write_chunk(chunk(1, 720)), 720)
        self.assertEqual(r.write_chunk(chunk(1, 720)), 0)
        self.assertEqual(r.write_chunk(chunk(500, 1500)), 720)  # overlaps both sides
        self.assertEqual([(s.start, s.end) for s in r.missing_ranges()], [(2161, 2560)])
        self.assertFalse(r.complete)
        with self.assertRaises(RuntimeError):
            r.md5()
        self.assertEqual(r.write_chunk(chunk(2161, 2560)), 400)
        self.assertTrue(r.verify_md5(hashlib.md5(DATA).hexdigest().upper()))
        self.assertEqual(r.finish(), self.dest)
        self.assertEqual(self.dest.read_bytes(), DATA)
        self.assertFalse(r.part_path.exists())
        self.assertEqual(file_md5(self.dest), hashlib.md5(DATA).hexdigest())

    def test_duplicates_never_overwrite_covered_bytes(self):
        r = Reassembly(self.dest, len(DATA))
        r.write_chunk(chunk(1, 720))
        self.assertEqual(r.write_chunk(chunk(1, 720, bytes(len(DATA)))), 0)
        r.write_chunk(chunk(721, 2560))
        r.finish()
        self.assertEqual(self.dest.read_bytes(), DATA)

    def test_rejects_chunks_that_do_not_fit(self):
        r = Reassembly(self.dest, 100)
        with self.assertRaises(ValueError):
            r.write_chunk(chunk(90, 110))
        with self.assertRaises(ValueError):
            r.write_chunk(DataChunk("A", 1, ByteRange(1, 10), b"short"))
        r.close()
        self.assertTrue(r.part_path.exists())

    def test_empty_file_is_complete_immediately(self):
        r = Reassembly(self.dest, 0)
        self.assertTrue(r.complete)
        self.assertEqual(r.md5(), hashlib.md5(b"").hexdigest())
        r.finish()
        self.assertEqual(self.dest.read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
