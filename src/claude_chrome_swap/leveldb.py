"""Read which account the extension's chrome.storage.local holds.

The extension's sign-in lives in a LevelDB directory. While the browser runs we can
only read it (never write). The newest write to the key ``accountUuid`` tells which
account the profile is signed into. Writes land in the write-ahead ``*.log`` first;
once compacted they move into ``*.ldb`` tables (see :mod:`ldbtable`).

Log format: 32 KiB blocks of records ``crc32(4) len(2) type(1) payload``; type
FULL=1 FIRST=2 MIDDLE=3 LAST=4. A payload is a write batch: ``seq(8) count(4)`` then
entries ``type(1: put/0: delete) varint klen key [varint vlen value]``.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from claude_chrome_swap import ldbtable

BLOCK = 32768
HEADER = 7


@dataclass(frozen=True)
class Entry:
    seq: int
    key: bytes
    value: bytes | None  # None = deletion


def read_varint(buf: bytes, i: int) -> tuple[int, int]:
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


def iter_log_records(data: bytes, strict: bool = False) -> Iterator[bytes]:
    """Yield reassembled record payloads; an incomplete trailing record is dropped.

    Other damage ends the log quietly, or raises ValueError when ``strict``.
    """
    pending: bytearray | None = None
    for start in range(0, len(data), BLOCK):
        chunk = data[start : start + BLOCK]
        i = 0
        while i + HEADER <= len(chunk):
            length, rtype = struct.unpack_from("<HB", chunk, i + 4)
            if rtype == 0 and length == 0:
                break  # zero padding at the end of a block
            payload = chunk[i + HEADER : i + HEADER + length]
            if len(payload) != length:
                if strict and start + BLOCK < len(data):
                    raise ValueError("log record runs past its block")
                return  # torn tail
            i += HEADER + length
            if rtype == 1:
                yield bytes(payload)
                pending = None
            elif rtype == 2:
                pending = bytearray(payload)
            elif rtype in (3, 4) and pending is not None:
                pending += payload
                if rtype == 4:
                    yield bytes(pending)
                    pending = None
            elif strict:
                raise ValueError("damaged log record")
            elif rtype not in (3, 4):
                return


def parse_batch(batch: bytes, strict: bool = False) -> Iterator[Entry]:
    """Yield the entries of one write batch.

    Stops quietly at a malformed tail, or raises ValueError when ``strict``.
    """
    if len(batch) < 12:
        if strict:
            raise ValueError("short write batch")
        return
    seq, count = struct.unpack_from("<QI", batch, 0)
    i = 12
    for n in range(count):
        try:
            op = batch[i]
            i += 1
            klen, i = read_varint(batch, i)
            key = batch[i : i + klen]
            i += klen
            value = None
            if op == 1:
                vlen, i = read_varint(batch, i)
                value = batch[i : i + vlen]
                i += vlen
            elif op != 0:
                raise ValueError("unknown write batch entry")
            if strict and i > len(batch):
                raise ValueError("write batch entry runs past the end")
        except (IndexError, ValueError) as exc:
            if strict:
                raise ValueError("damaged write batch") from exc
            return
        yield Entry(seq + n, bytes(key), None if value is None else bytes(value))


def read_log(path: Path, strict: bool = False) -> Iterator[Entry]:
    try:
        data = path.read_bytes()
    except OSError:
        if strict:
            raise
        return
    for batch in iter_log_records(data, strict):
        yield from parse_batch(batch, strict)


def read_latest(store: Path, key: str) -> tuple[bool, str | None]:
    """:func:`read_latest_value` for a JSON string key; any other value reads as None."""
    known, value = read_latest_value(store, key)
    return known, value if isinstance(value, str) and value else None


def read_latest_value(store: Path, key: str, strict: bool = False) -> tuple[bool, object]:
    """(known, decoded JSON value) of ``key`` in the LevelDB dir ``store``.

    ``known`` is False when the key appears in neither the logs nor readable tables
    (callers then fall back to what ccswap last installed). A deleted key is
    ``(True, None)``: the extension is signed out. Files and values that cannot be read
    are passed over; with ``strict`` they raise OSError or ValueError.
    """
    k = key.encode()
    best: Entry | None = None
    if not store.is_dir():
        return False, None
    files = sorted(store.iterdir(), key=lambda p: p.name)
    entries: list[Entry] = []
    for path in files:
        if path.suffix == ".log":
            entries.extend(e for e in read_log(path, strict) if e.key == k)
        elif path.suffix in (".ldb", ".sst"):
            entries.extend(e for e in ldbtable.read_table(path, strict) if e.key == k)
    for e in entries:
        if best is None or e.seq >= best.seq:
            best = e
    if best is None:
        return False, None
    if best.value is None:
        return True, None
    try:
        return True, json.loads(best.value.decode("utf-8"))
    except ValueError:
        if strict:
            raise
        return True, None
