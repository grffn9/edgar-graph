"""Read the SEC's nightly bulk file of company submissions, one JSON member at a time.

`submissions.zip` holds a `CIK##########.json` for every EDGAR filer, plus overflow files such as
`CIK##########-submissions-001.json` with the older filings of busy filers: around a million
members and more than a gigabyte. Python's `zipfile` builds an object for every member before
the first can be read (about 500 MB for a million), so this walks the zip's directory as a
stream instead and only unpacks the members asked for.

`companyfacts.zip` (financials.py) names its members the same way, so this reads it too.

A main file holds the company's details, with its latest filings as parallel arrays under
`filings.recent`. An overflow file is just those arrays, at the top level.
"""

import json
import re
import struct
import zlib
from collections.abc import Container, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from edgar_graph.load import DatasetError

MAX_MEMBER = 512 * 1024 * 1024  # unpacked bytes; far beyond any real filer, so it's a bad file
_MEMBER = re.compile(r"(?:^|/)CIK(\d{10})(?:-submissions-(\d+))?\.json$")

# Zip records, from the format's specification (APPNOTE.TXT sections 4.3.7 to 4.3.16).
_LOCAL = struct.Struct("<4s22x2H")
_ENTRY = struct.Struct("<4s4x2H4x3L3H8xL")
_END = struct.Struct("<4s6xH2LH")
_END64_LOCATOR = struct.Struct("<4s4xQ4x")
_END64 = struct.Struct("<4s28x3Q")
_FULL = 0xFFFFFFFF  # "the real number is in the zip64 record"


@dataclass(frozen=True)
class Submission:
    """One JSON file. Part 0 is the main file; 1 and up are overflow files of older filings."""

    cik: int
    part: int
    data: dict[str, Any] | None  # None when the file isn't usable JSON


@dataclass(frozen=True)
class _Entry:
    name: str
    flags: int
    method: int
    crc: int
    packed: int
    size: int
    offset: int


def read_submissions(
    path: Path, ciks: Container[int], older_filings: bool = False
) -> Iterator[Submission]:
    """Yield the files of these CIKs in the zip's own order, holding one in memory at a time.

    Overflow files are skipped unless `older_filings` is set.
    """
    seen = False
    try:
        with path.open("rb") as directory, path.open("rb") as members:
            for entry in _entries(directory, path):
                match = _MEMBER.search(entry.name)
                if not match:
                    continue
                seen = True
                cik, part = int(match.group(1)), int(match.group(2) or 0)
                if cik in ciks and (older_filings or part == 0):
                    yield Submission(cik, part, _parse(_unpack(members, entry, path)))
    except struct.error as err:
        raise DatasetError(f"{path.name} is damaged or cut short") from err
    if not seen:
        raise DatasetError(
            f"{path.name} isn't one of the SEC's bulk company files: no CIK files in it"
        )


def _entries(file: BinaryIO, path: Path) -> Iterator[_Entry]:
    """Walk the zip's central directory without keeping it."""
    count, start = _directory(file, path)
    file.seek(start)
    for _ in range(count):
        sig, flags, method, crc, packed, size, name_len, extra_len, comment_len, offset = (
            _ENTRY.unpack(file.read(_ENTRY.size))
        )
        if sig != b"PK\x01\x02":
            raise DatasetError(f"{path.name} is damaged: its list of files can't be read")
        name = file.read(name_len).decode("utf-8", errors="replace")
        extra = file.read(extra_len)
        file.read(comment_len)
        if _FULL in (size, packed, offset):
            size, packed, offset = _wide(extra, size, packed, offset)
        yield _Entry(name, flags, method, crc, packed, size, offset)


def _directory(file: BinaryIO, path: Path) -> tuple[int, int]:
    """Where the central directory starts, and how many entries it has."""
    length = file.seek(0, 2)
    file.seek(max(0, length - _END.size - 0xFFFF))  # a comment may follow the end record
    tail = file.read()
    at = tail.rfind(b"PK\x05\x06")
    if at < 0:
        raise DatasetError(f"{path} is not a zip file, or its download was cut short")
    _, count, _, start, _ = _END.unpack_from(tail, at)
    locator_at = at - _END64_LOCATOR.size
    if locator_at >= 0 and tail.startswith(b"PK\x06\x07", locator_at):
        # Over 65,535 files, which the real one is: the true numbers are in the zip64 record.
        _, end64 = _END64_LOCATOR.unpack_from(tail, locator_at)
        file.seek(end64)
        sig, count, _, start = _END64.unpack(file.read(_END64.size))
        if sig != b"PK\x06\x06":
            raise DatasetError(f"{path.name} is damaged: its list of files can't be found")
    return count, start


def _wide(extra: bytes, *values: int) -> Iterator[int]:
    """Swap in the 8-byte numbers a zip64 extra field gives for those that didn't fit in 4."""
    wide = b""
    at = 0
    while at + 4 <= len(extra):
        tag, length = struct.unpack_from("<2H", extra, at)
        if tag == 1:
            wide = extra[at + 4 : at + 4 + length]
        at += 4 + length
    for value in values:
        if value == _FULL:
            (value,), wide = struct.unpack("<Q", wide[:8]), wide[8:]
        yield value


def _unpack(file: BinaryIO, entry: _Entry, path: Path) -> bytes:
    problem = DatasetError(f"{path.name} is damaged: {entry.name} can't be unpacked")
    if entry.flags & 1 or entry.method not in (0, 8) or entry.size > MAX_MEMBER:
        raise problem
    file.seek(entry.offset)
    sig, name_len, extra_len = _LOCAL.unpack(file.read(_LOCAL.size))
    if sig != b"PK\x03\x04":
        raise problem
    file.seek(name_len + extra_len, 1)
    body = file.read(min(entry.packed, MAX_MEMBER))
    if entry.method == 8:
        try:
            body = zlib.decompressobj(-zlib.MAX_WBITS).decompress(body, entry.size + 1)
        except zlib.error as err:
            raise problem from err
    if len(body) != entry.size or zlib.crc32(body) != entry.crc:
        raise problem
    return body


def _parse(body: bytes) -> dict[str, Any] | None:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None
