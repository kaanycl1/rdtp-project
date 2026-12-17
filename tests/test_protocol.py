import struct
import unittest

from rdtp import protocol as p
from rdtp.types import ByteRange


def header(kind, file_id=0, start=0, end=0):
    return struct.pack("!BBII", kind, file_id, start, end)


class EncodeTest(unittest.TestCase):
    def test_requests_are_ten_big_endian_bytes(self):
        self.assertEqual(p.encode_request(p.LIST), b"\x01" + bytes(9))
        self.assertEqual(p.encode_request(p.SIZE, 3), header(2, 3))
        self.assertEqual(p.encode_request(p.DATA, 3, ByteRange(257, 1777)),
                         b"\x03\x03\x00\x00\x01\x01\x00\x00\x06\xf1")

    def test_rejects_invalid_requests(self):
        with self.assertRaises(ValueError):
            p.encode_request(p.DATA, 1)
        with self.assertRaises(ValueError):
            p.encode_request(p.SIZE, 256)
        with self.assertRaises(ValueError):
            p.encode_request(p.DATA, 1, ByteRange(1, 2 ** 32))
        with self.assertRaises(ValueError):
            p.encode_request(7)
        with self.assertRaises(ValueError):
            p.encode_request(p.LIST, span=ByteRange(1, 1))


class DecodeTest(unittest.TestCase):
    def test_data_payload_is_trimmed_to_the_header_range(self):
        buffer = b"x" * 100 + b"stale" * 124  # the server always sends 720 bytes
        response = p.decode_response(header(3, 2, 206_861, 206_960) + buffer)
        self.assertEqual(response, p.FileDataResponse(2, ByteRange(206_861, 206_960), b"x" * 100))

    def test_rejects_bad_data_ranges(self):
        for start, end, size in ((0, 5, 720), (10, 9, 720), (1, 721, 720), (1, 100, 50)):
            with self.subTest(start=start, end=end), self.assertRaises(p.ProtocolError):
                p.decode_response(header(3, 1, start, end) + bytes(size))

    def test_accepts_the_default_1000_byte_chunks(self):
        response = p.decode_response(header(3, 1, 1001, 2000) + b"y" * 1000)
        self.assertEqual(response.span, ByteRange(1001, 2000))
        self.assertEqual(len(response.payload), 1000)

    def test_size_response(self):
        response = p.decode_response(header(2, 4) + struct.pack("!I", 206_960))
        self.assertEqual(response, p.FileSizeResponse(4, 206_960))
        with self.assertRaises(p.ProtocolError):
            p.decode_response(header(2, 4) + b"\x00\x01")

    def test_file_list(self):
        payload = b"\x01test1\x00\x02test3.6M\x00"
        response = p.decode_response(header(1, 2) + payload)
        self.assertEqual(response.files, {"test1": 1, "test3.6M": 2})

    def test_rejects_malformed_file_lists(self):
        for count, payload in ((3, b"\x01a\x00\x02b\x00"), (1, b"\x01abc"),
                               (1, b"\x01a\x00junk"), (2, b"\x01a\x00\x02a\x00")):
            with self.subTest(payload=payload), self.assertRaises(p.ProtocolError):
                p.decode_response(header(1, count) + payload)

    def test_error_responses(self):
        response = p.decode_response(header(102))
        self.assertEqual(response, p.ErrorResponse(102))
        self.assertEqual(response.name, "invalid start or end byte")

    def test_rejects_short_and_unknown_datagrams(self):
        with self.assertRaises(p.ProtocolError):
            p.decode_response(b"\x03\x01")
        with self.assertRaises(p.ProtocolError):
            p.decode_response(header(9))


if __name__ == "__main__":
    unittest.main()
