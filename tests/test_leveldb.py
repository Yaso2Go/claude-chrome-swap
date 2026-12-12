from __future__ import annotations

import json
import struct
from pathlib import Path

from claude_chrome_swap import ldbtable, leveldb
from tests.helpers import (
    BLOCK,
    UUID_A,
    UUID_B,
    encode_log,
    make_batch,
    snappy_literal,
    varint,
    write_log,
    write_table,
)


def put(uuid: str | None) -> tuple[str, str | None]:
    return ("accountUuid", json.dumps(uuid) if uuid else None)


def test_latest_put(tmp_path: Path):
    write_log(tmp_path / "000003.log", [make_batch(1, [put(UUID_A)])])
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_A)


def test_newest_write_wins(tmp_path: Path):
    write_log(
        tmp_path / "000003.log",
        [make_batch(1, [put(UUID_A)]), make_batch(2, [put(UUID_B)])],
    )
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_B)


def test_delete_means_signed_out(tmp_path: Path):
    write_log(
        tmp_path / "000003.log",
        [make_batch(1, [put(UUID_A)]), make_batch(2, [put(None)])],
    )
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, None)


def test_key_absent_is_unknown(tmp_path: Path):
    write_log(tmp_path / "000003.log", [make_batch(1, [("other", '"x"')])])
    assert leveldb.read_latest(tmp_path, "accountUuid") == (False, None)


def test_missing_dir_is_unknown(tmp_path: Path):
    assert leveldb.read_latest(tmp_path / "nope", "accountUuid") == (False, None)


def test_batch_with_several_entries_uses_sequence_offsets(tmp_path: Path):
    batch = make_batch(5, [put(UUID_A), put(UUID_B)])
    write_log(tmp_path / "000003.log", [batch])
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_B)


def test_record_fragmented_across_blocks(tmp_path: Path):
    big = "x" * (BLOCK + 5000)  # forces FIRST/MIDDLE/LAST
    batch = make_batch(1, [("blob", json.dumps(big)), put(UUID_A)])
    data = encode_log([batch, make_batch(10, [put(UUID_B)])])
    assert data[6] == 2  # FIRST fragment fills block 0
    assert data[BLOCK + 6] == 4  # LAST fragment opens block 1
    (tmp_path / "000003.log").write_bytes(data)
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_B)


def test_three_block_record(tmp_path: Path):
    big = "y" * (BLOCK * 2 + 10)
    write_log(
        tmp_path / "000003.log",
        [make_batch(1, [("blob", json.dumps(big)), put(UUID_A)])],
    )
    data = (tmp_path / "000003.log").read_bytes()
    assert data[6] == 2 and data[BLOCK + 6] == 3  # FIRST then MIDDLE
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_A)


def test_torn_tail_keeps_earlier_data(tmp_path: Path):
    data = encode_log([make_batch(1, [put(UUID_A)]), make_batch(2, [put(UUID_B)])])
    (tmp_path / "000003.log").write_bytes(data[:-6])  # chop the last record
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_A)


def test_torn_header_and_garbage_do_not_crash(tmp_path: Path):
    data = encode_log([make_batch(1, [put(UUID_A)])]) + b"\x01\x02\x03"
    (tmp_path / "000003.log").write_bytes(data)
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_A)


def test_unterminated_first_fragment_is_dropped(tmp_path: Path):
    good = encode_log([make_batch(1, [put(UUID_A)])])
    first = struct.pack("<IHB", 0, 5, 2) + b"abcde"  # FIRST without LAST
    (tmp_path / "000003.log").write_bytes(good + first)
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_A)


def test_malformed_batch_stops_quietly():
    bad = struct.pack("<QI", 1, 3) + b"\x01\x0aabc"  # klen runs past the end
    assert list(leveldb.parse_batch(bad)) == []
    assert list(leveldb.parse_batch(b"short")) == []


def test_invalid_json_value_is_signed_out(tmp_path: Path):
    write_log(tmp_path / "000003.log", [make_batch(1, [("accountUuid", "not json")])])
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, None)


def test_newer_log_file_overrides_older(tmp_path: Path):
    write_log(tmp_path / "000003.log", [make_batch(1, [put(UUID_A)])])
    write_log(tmp_path / "000005.log", [make_batch(7, [put(UUID_B)])])
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_B)


def test_table_value_is_found_when_log_has_nothing(tmp_path: Path):
    write_table(tmp_path / "000004.ldb", [("accountUuid", 3, 1, json.dumps(UUID_A))])
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_A)


def test_snappy_compressed_table(tmp_path: Path):
    write_table(tmp_path / "000004.ldb", [("accountUuid", 3, 1, json.dumps(UUID_A))], snappy=True)
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_A)


def test_log_newer_than_table_wins_and_vice_versa(tmp_path: Path):
    write_table(tmp_path / "000004.ldb", [("accountUuid", 3, 1, json.dumps(UUID_A))])
    write_log(tmp_path / "000005.log", [make_batch(9, [put(UUID_B)])])
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_B)
    write_log(tmp_path / "000005.log", [make_batch(1, [put(UUID_B)])])  # older than the table
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, UUID_A)


def test_table_deletion_marker(tmp_path: Path):
    write_table(
        tmp_path / "000004.ldb",
        [("accountUuid", 3, 1, json.dumps(UUID_A)), ("accountUuid", 4, 0, None)],
    )
    assert leveldb.read_latest(tmp_path, "accountUuid") == (True, None)


def test_garbage_table_is_ignored(tmp_path: Path):
    (tmp_path / "000004.ldb").write_bytes(b"\x00" * 100)
    assert leveldb.read_latest(tmp_path, "accountUuid") == (False, None)


def test_snappy_copy_elements():
    # "abcabcabc": literal "abc" then copy len 6 offset 3 (tag type 2)
    data = (
        varint(9)
        + bytes([2 << 2])
        + b"abc"
        + bytes([((6 - 1) << 2) | 2])
        + (3).to_bytes(2, "little")
    )
    assert ldbtable.snappy_decompress(data) == b"abcabcabc"
    # one-byte-offset copy (tag type 1): length 4..11, offset < 2048
    data = varint(8) + bytes([3 << 2]) + b"abcd" + bytes([((4 - 4) << 2) | 1, 4])
    assert ldbtable.snappy_decompress(data) == b"abcdabcd"


def test_snappy_rejects_bad_streams():
    import pytest

    with pytest.raises(ValueError):
        ldbtable.snappy_decompress(varint(5) + bytes([0]) + b"a")  # length mismatch
    with pytest.raises(ValueError):
        ldbtable.snappy_decompress(varint(4) + bytes([1 | 0]) + b"\x09")  # offset beyond output


def test_snappy_long_literal():
    payload = bytes(range(200))
    assert ldbtable.snappy_decompress(snappy_literal(payload)) == payload
