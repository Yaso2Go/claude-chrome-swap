"""Minimal LevelDB table (``*.ldb``) reader, with a tiny pure-Python Snappy decoder.

Only what ccswap needs: iterate data-block entries as (seq, key, value). Blocks with
an unknown compression type are skipped; a damaged table yields what parsed.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from claude_chrome_swap.leveldb import Entry

MAGIC = 0xDB4775248B80FB57
FOOTER = 48


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def snappy_decompress(data: bytes) -> bytes:
    """Decode a raw Snappy block (no framing)."""
    n, i = _varint(data, 0)
    out = bytearray()
    while i < len(data):
        tag = data[i]
        i += 1
        kind = tag & 3
        if kind == 0:
            length = tag >> 2
            if length >= 60:
                extra = length - 59
                length = int.from_bytes(data[i : i + extra], "little")
                i += extra
            length += 1
            out += data[i : i + length]
            i += length
            continue
        if kind == 1:
            length = 4 + ((tag >> 2) & 7)
            offset = ((tag >> 5) << 8) | data[i]
            i += 1
        elif kind == 2:
            length = (tag >> 2) + 1
            offset = int.from_bytes(data[i : i + 2], "little")
            i += 2
        else:
            length = (tag >> 2) + 1
            offset = int.from_bytes(data[i : i + 4], "little")
            i += 4
        if offset <= 0 or offset > len(out):
            raise ValueError("bad snappy copy offset")
        for _ in range(length):  # byte-wise: copies may overlap their own output
            out.append(out[-offset])
    if len(out) != n:
        raise ValueError("snappy length mismatch")
    return bytes(out)


def _block(data: bytes, offset: int, size: int) -> bytes:
    raw = data[offset : offset + size]
    trailer = data[offset + size : offset + size + 1]
    if len(raw) != size or len(trailer) != 1:
        raise ValueError("table block runs past the end")
    if trailer[0] == 0:
        return raw
    if trailer[0] == 1:
        return snappy_decompress(raw)
    raise ValueError("unknown table compression")


def _block_entries(block: bytes) -> Iterator[tuple[bytes, bytes]]:
    if len(block) < 4:
        raise ValueError("short table block")
    restarts = struct.unpack_from("<I", block, len(block) - 4)[0]
    end = len(block) - 4 - 4 * restarts
    if end < 0:
        raise ValueError("bad restart count")
    i = 0
    key = b""
    while i < end:
        shared, i = _varint(block, i)
        non_shared, i = _varint(block, i)
        vlen, i = _varint(block, i)
        if shared > len(key) or i + non_shared + vlen > end:
            raise ValueError("bad table entry")
        key = key[:shared] + block[i : i + non_shared]
        i += non_shared
        value = block[i : i + vlen]
        i += vlen
        yield key, value


def _index(data: bytes) -> bytes:
    if len(data) < FOOTER or struct.unpack_from("<Q", data, len(data) - 8)[0] != MAGIC:
        raise ValueError("not a table")
    footer = data[len(data) - FOOTER :]
    _, i = _varint(footer, 0)  # metaindex offset
    _, i = _varint(footer, i)  # metaindex size
    idx_off, i = _varint(footer, i)
    idx_size, i = _varint(footer, i)
    return _block(data, idx_off, idx_size)


def _data_entries(data: bytes, handle: bytes) -> Iterator[Entry]:
    from claude_chrome_swap.leveldb import Entry

    off, i = _varint(handle, 0)
    size, _ = _varint(handle, i)
    for ikey, value in _block_entries(_block(data, off, size)):
        if len(ikey) < 8:
            raise ValueError("short table key")
        tag = struct.unpack_from("<Q", ikey, len(ikey) - 8)[0]
        kind = tag & 0xFF
        if kind not in (0, 1):
            raise ValueError("unknown table entry")
        yield Entry(tag >> 8, ikey[:-8], value if kind == 1 else None)


def read_table(path: Path, strict: bool = False) -> Iterator[Entry]:
    """Entries of the table at ``path``.

    A damaged block is skipped and an unreadable file yields nothing; with ``strict``
    both raise OSError or ValueError.
    """
    try:
        data = path.read_bytes()
        for _, handle in _block_entries(_index(data)):
            try:
                yield from _data_entries(data, handle)
            except (ValueError, IndexError):
                if strict:
                    raise
    except (OSError, ValueError):
        if strict:
            raise
    except IndexError as exc:
        if strict:
            raise ValueError("damaged table") from exc
