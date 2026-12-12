"""Test builders: real LevelDB log/table bytes, fake browser dirs, fake platform objects."""

from __future__ import annotations

import json
import struct
from pathlib import Path

from claude_chrome_swap import EXT_ID
from claude_chrome_swap.browsers import SPEC_BY_ID, Browser
from claude_chrome_swap.prompt import Decision

BLOCK = 32768
UUID_A = "11111111-1111-4111-8111-111111111111"
UUID_B = "22222222-2222-4222-8222-222222222222"
UUID_C = "33333333-3333-4333-8333-333333333333"


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def make_batch(seq: int, entries: list[tuple[str, str | bytes | None]]) -> bytes:
    """A LevelDB write batch; value None = delete."""
    body = bytearray(struct.pack("<QI", seq, len(entries)))
    for key, value in entries:
        k = key.encode()
        if value is None:
            body += b"\x00" + varint(len(k)) + k
        else:
            v = value.encode() if isinstance(value, str) else value
            body += b"\x01" + varint(len(k)) + k + varint(len(v)) + v
    return bytes(body)


def encode_log(payloads: list[bytes]) -> bytes:
    """Frame payloads into 32 KiB-block log records (FULL/FIRST/MIDDLE/LAST)."""
    out = bytearray()
    for payload in payloads:
        first = True
        pos = 0
        while True:
            room = BLOCK - (len(out) % BLOCK)
            if room < 7:
                out += b"\x00" * room
                room = BLOCK
            take = min(len(payload) - pos, room - 7)
            end = pos + take == len(payload)
            rtype = (1 if end else 2) if first else (4 if end else 3)
            out += struct.pack("<IHB", 0, take, rtype) + payload[pos : pos + take]
            pos += take
            first = False
            if end:
                break
    return bytes(out)


def write_log(path: Path, batches: list[bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_log(batches))


def _block(entries: list[tuple[bytes, bytes]]) -> bytes:
    body = bytearray()
    for key, value in entries:
        body += varint(0) + varint(len(key)) + varint(len(value)) + key + value
    body += struct.pack("<I", 0) + struct.pack("<I", 1)  # one restart at 0
    return bytes(body)


def snappy_literal(data: bytes) -> bytes:
    """Smallest valid snappy stream: one literal element."""
    n = len(data) - 1
    if n < 60:
        head = bytes([n << 2])
    else:
        head = bytes([60 << 2, n]) if n < 256 else bytes([61 << 2]) + n.to_bytes(2, "little")
    return varint(len(data)) + head + data


def write_table(
    path: Path, rows: list[tuple[str, int, int, str | None]], snappy: bool = False
) -> None:
    """rows = (user key, seq, type 1 put / 0 delete, value). One data block + index + footer."""
    entries = [
        (k.encode() + struct.pack("<Q", (seq << 8) | typ), (v or "").encode())
        for k, seq, typ, v in sorted(rows)
    ]
    data_block = _block(entries)
    if snappy:
        data_block = snappy_literal(data_block)
    out = bytearray(data_block + bytes([1 if snappy else 0]) + b"\x00\x00\x00\x00")
    handle = varint(0) + varint(len(data_block))
    index = _block([(entries[-1][0], handle)])
    idx_off = len(out)
    out += index + b"\x00" + b"\x00\x00\x00\x00"
    footer = bytearray(varint(0) + varint(0) + varint(idx_off) + varint(len(index)))
    footer += b"\x00" * (40 - len(footer))
    footer += struct.pack("<Q", 0xDB4775248B80FB57)
    out += footer
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def make_store(
    ud: Path,
    profile: str,
    uuid: str | None,
    token: str = "fake-token",
    log_key: bool = True,
) -> Path:
    """An extension storage dir like Chrome's: LevelDB log with accountUuid + tokens."""
    store = ud / profile / "Local Extension Settings" / EXT_ID
    store.mkdir(parents=True, exist_ok=True)
    (ud / profile / "Extensions" / EXT_ID).mkdir(parents=True, exist_ok=True)
    entries: list[tuple[str, str | None]] = [("accessToken", json.dumps(f"{token}-access"))]
    if log_key:
        entries.append(("accountUuid", json.dumps(uuid) if uuid else None))
    write_log(store / "000003.log", [make_batch(1, entries)])
    (store / "LOCK").write_text("")
    (store / "CURRENT").write_text("MANIFEST-000001\n")
    return store


def local_state(ud: Path, profiles: dict[str, str], last_used: str | None = None) -> None:
    info = {p: {"name": n, "user_name": f"{p.replace(' ', '').lower()}@example.com"}
            for p, n in profiles.items()}  # fmt: skip
    state = {"profile": {"info_cache": info, "last_used": last_used or next(iter(profiles))}}
    state["profile"]["last_active_profiles"] = [last_used or next(iter(profiles))]
    (ud / "Local State").write_text(json.dumps(state))


def chrome(ud: Path) -> Browser:
    return Browser(SPEC_BY_ID["chrome"], ud)


class FakeProcess:
    """ProcessController double: tracks running state, records calls."""

    def __init__(self, running: bool = False, quit_ok: bool = True):
        self.running = running
        self.quit_ok = quit_ok
        self.calls: list[tuple] = []
        self.sign_in: list[str] = []

    def main_pid(self, browser) -> int | None:
        return 4242 if self.running else None

    def quit(self, browser, timeout: float = 30.0) -> bool:
        self.calls.append(("quit", browser.id))
        if self.quit_ok:
            self.running = False
        return self.quit_ok

    def launch(self, browser, profiles, restore_session: bool = True, sign_in=()) -> None:
        self.calls.append(("launch", browser.id, list(profiles), restore_session))
        self.sign_in = list(sign_in)
        self.running = True


class FakePrompter:
    def __init__(self, decision: Decision = Decision.NOW):
        self.decision = decision
        self.asked: list[tuple[str | None, int]] = []
        self.on_confirm = None  # a callback run while "the user is deciding"

    def confirm(self, email, grace_seconds) -> Decision:
        self.asked.append((email, grace_seconds))
        if self.on_confirm:
            self.on_confirm()
        return self.decision


def set_home(monkeypatch, path) -> None:
    """Point ``Path.home()`` at ``path`` on every OS (Windows reads USERPROFILE, not HOME)."""
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("USERPROFILE", str(path))


COOKIE_SCHEMA = """CREATE TABLE cookies (
    creation_utc INTEGER NOT NULL, host_key TEXT NOT NULL, top_frame_site_key TEXT NOT NULL,
    name TEXT NOT NULL, value TEXT NOT NULL, encrypted_value BLOB NOT NULL,
    path TEXT NOT NULL, expires_utc INTEGER NOT NULL{extra})"""
FAR_FUTURE = (4_000_000_000 + 11644473600) * 1_000_000  # Chrome microseconds, year ~2096
LONG_PAST = (1_000_000_000 + 11644473600) * 1_000_000


def cookie_row(
    host: str, name: str, blob: bytes, expires: int = FAR_FUTURE, top: str = ""
) -> tuple:
    return (1, host, top, name, "", b"v10" + blob, "/", expires)


def make_cookie_db(
    path: Path, rows: list[tuple], extra_col: str = "", extra_val: object = None
) -> Path:
    """A Chrome-like cookie DB (``extra_col`` simulates a newer schema with one more column)."""
    import sqlite3

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        COOKIE_SCHEMA.format(extra=f", {extra_col} INTEGER NOT NULL DEFAULT 0" if extra_col else "")
    )
    cols = "creation_utc, host_key, top_frame_site_key, name, value, encrypted_value, path, expires_utc"
    for r in rows:
        conn.execute(f"INSERT INTO cookies ({cols}) VALUES (?,?,?,?,?,?,?,?)", r)
    conn.commit()
    conn.close()
    return path


def cookie_rows(path: Path) -> list[tuple[str, str, bytes]]:
    """(host, name, encrypted blob) of every row, sorted."""
    import sqlite3

    conn = sqlite3.connect(path)
    try:
        return sorted(conn.execute("SELECT host_key, name, encrypted_value FROM cookies"))
    finally:
        conn.close()
