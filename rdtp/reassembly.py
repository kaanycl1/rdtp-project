"""Write validated chunks at their offsets and track byte coverage."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Union

from .ranges import RangeSet
from .types import ByteRange, DataChunk


class Reassembly:
    """Builds ``destination`` from chunks in any order, through a ``.part`` file.

    Only bytes not covered before are written, so duplicates cost no disk I/O.
    """

    def __init__(self, destination: Union[str, Path], size: int) -> None:
        if size < 0:
            raise ValueError("size must not be negative")
        self.destination = Path(destination)
        self.size = size
        self.part_path = self.destination.with_name(self.destination.name + ".part")
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(self.part_path, "w+b")
        self._file.truncate(size)
        self._missing = RangeSet([ByteRange(1, size)]) if size else RangeSet()

    def write_chunk(self, chunk: DataChunk) -> int:
        """Write the chunk's new bytes and return how many there were."""
        span = chunk.span
        if span.end > self.size:
            raise ValueError(f"chunk {span} extends past the {self.size}-byte file")
        if len(chunk.payload) != span.length:
            raise ValueError(f"chunk {span} carries {len(chunk.payload)} bytes")
        newly = 0
        for part in self._missing.intersection(span):
            offset = part.start - span.start
            self._file.seek(part.start - 1)
            self._file.write(chunk.payload[offset:offset + part.length])
            newly += self._missing.remove(part)
        return newly

    def missing_ranges(self) -> RangeSet:
        """The live set of uncovered bytes. Do not modify it."""
        return self._missing

    @property
    def complete(self) -> bool:
        return not self._missing

    def md5(self) -> str:
        """MD5 of the reassembled file. Only valid after complete coverage."""
        if not self.complete:
            raise RuntimeError(f"{self._missing.total} bytes are still missing")
        self._file.flush()
        digest = hashlib.md5()
        self._file.seek(0)
        for block in iter(lambda: self._file.read(1 << 20), b""):
            digest.update(block)
        return digest.hexdigest()

    def verify_md5(self, expected_hex: str) -> bool:
        return self.md5() == expected_hex.strip().lower()

    def finish(self) -> Path:
        """Close the file and move it to ``destination``. Requires complete coverage."""
        if not self.complete:
            raise RuntimeError(f"{self._missing.total} bytes are still missing")
        self._file.close()
        os.replace(self.part_path, self.destination)
        return self.destination

    def close(self) -> None:
        """Stop without finishing. The ``.part`` file stays for inspection."""
        if not self._file.closed:
            self._file.close()


def file_md5(path: Union[str, Path]) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()
