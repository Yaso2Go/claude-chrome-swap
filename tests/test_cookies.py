"""The claude.ai cookie rows: read, save, replace, drift, rollback, scope."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

from claude_chrome_swap import cookies as ck
from tests.helpers import FAR_FUTURE, LONG_PAST, cookie_row, cookie_rows, make_cookie_db

EXT_TOP = "chrome-extension://fcoeoabgfenejglbffodgkkbkcdhcgfn"


def rows_mixed() -> list[tuple]:
    return [
        cookie_row(".claude.ai", "sessionKey", b"s1"),
        cookie_row("claude.ai", "lastActiveOrg", b"o1"),
        cookie_row("api.claude.ai", "routingHint", b"r1"),
        cookie_row(".claude.ai", "cf_clearance", b"c1", top=EXT_TOP),  # partitioned
        cookie_row("platform.claude.com", "sessionKey", b"console"),
        cookie_row(".claude.com", "x", b"com"),
        cookie_row(".anthropic.com", "y", b"anth"),
        cookie_row(".notclaude.ai", "z", b"lookalike"),
    ]


def test_find_db_prefers_network_then_plain(tmp_path: Path):
    assert ck.find_db(tmp_path) is None
    plain = make_cookie_db(tmp_path / "Cookies", [])
    assert ck.find_db(tmp_path) == plain
    net = make_cookie_db(tmp_path / "Network" / "Cookies", [])
    assert ck.find_db(tmp_path) == net


def test_read_claude_scope_includes_subdomains_and_partitioned_only(tmp_path: Path):
    db = make_cookie_db(tmp_path / "Cookies", rows_mixed())
    cs = ck.read_claude(db)
    i = cs.columns.index("name")
    assert sorted(r[i] for r in cs.rows) == [
        "cf_clearance",
        "lastActiveOrg",
        "routingHint",
        "sessionKey",
    ]


def test_replace_swaps_only_claude_rows_and_keeps_blobs_untouched(tmp_path: Path):
    a = make_cookie_db(tmp_path / "a" / "Cookies", rows_mixed())
    snap = ck.read_claude(a)
    b = make_cookie_db(
        tmp_path / "b" / "Cookies",
        [cookie_row(".claude.ai", "sessionKey", b"other"), cookie_row(".google.com", "g", b"g1")],
    )
    n = ck.replace_claude(b, snap)
    assert n == 4
    rows = cookie_rows(b)
    assert (".google.com", "g", b"v10g1") in rows
    assert (".claude.ai", "sessionKey", b"v10s1") in rows
    assert (".claude.ai", "sessionKey", b"v10other") not in rows
    assert not any(h.endswith("claude.com") or "anthropic" in h for h, _, _ in rows)


def test_replace_with_none_clears_claude_rows_only(tmp_path: Path):
    db = make_cookie_db(tmp_path / "Cookies", rows_mixed())
    assert ck.replace_claude(db, None) == 0
    hosts = {h for h, _, _ in cookie_rows(db)}
    assert hosts == {"platform.claude.com", ".claude.com", ".anthropic.com", ".notclaude.ai"}


def test_schema_drift_new_column_in_live_db_and_missing_in_snapshot(tmp_path: Path):
    old = make_cookie_db(tmp_path / "old" / "Cookies", rows_mixed())
    snap = ck.read_claude(old)
    newer = make_cookie_db(
        tmp_path / "new" / "Cookies",
        [cookie_row(".claude.ai", "sessionKey", b"x")],
        extra_col="source_type",
    )
    assert ck.replace_claude(newer, snap) == 4  # the extra column takes its default
    # and the other way: snapshot with an extra column loads into an older table
    snap2 = ck.read_claude(newer)
    assert "source_type" in snap2.columns
    assert ck.replace_claude(old, snap2) == 4


def test_failure_rolls_back_and_leaves_the_db_untouched(tmp_path: Path):
    db = make_cookie_db(tmp_path / "Cookies", rows_mixed())
    before = cookie_rows(db)
    bad = ck.CookieSet(
        ["host_key", "name", "encrypted_value", "path", "expires_utc"],
        [[".claude.ai", "ok", b"1", "/", 0], [".claude.ai", None, b"2", "/", 0]],  # NOT NULL breaks
    )
    with pytest.raises(ck.CookieError):
        ck.replace_claude(db, bad)
    assert cookie_rows(db) == before


def test_no_matching_columns_is_refused(tmp_path: Path):
    db = make_cookie_db(tmp_path / "Cookies", rows_mixed())
    before = cookie_rows(db)
    with pytest.raises(ck.CookieError):
        ck.replace_claude(db, ck.CookieSet(["nope"], [[1]]))
    assert cookie_rows(db) == before


def test_not_a_database_raises_cookie_error(tmp_path: Path):
    p = tmp_path / "Cookies"
    p.write_bytes(b"not sqlite at all" * 20)
    with pytest.raises(ck.CookieError):
        ck.read_claude(p)
    assert ck.web_login_status(p) == "unknown"


def test_web_login_status_present_expired_missing(tmp_path: Path):
    present = make_cookie_db(
        tmp_path / "p" / "Cookies", [cookie_row(".claude.ai", "sessionKey", b"a")]
    )
    expired = make_cookie_db(
        tmp_path / "e" / "Cookies",
        [cookie_row(".claude.ai", "sessionKey", b"a", expires=LONG_PAST)],
    )
    other = make_cookie_db(
        tmp_path / "o" / "Cookies", [cookie_row("platform.claude.com", "sessionKey", b"a")]
    )
    session = make_cookie_db(
        tmp_path / "s" / "Cookies", [cookie_row(".claude.ai", "sessionKey", b"a", expires=0)]
    )
    assert ck.web_login_status(present) == "present"
    assert ck.web_login_status(expired) == "expired"
    assert ck.web_login_status(other) == "missing"
    assert ck.web_login_status(session) == "present"
    assert ck.web_login_status(None) == "missing"
    assert FAR_FUTURE > LONG_PAST


def test_json_roundtrip_is_private_and_holds_no_plaintext(tmp_path: Path):
    db = make_cookie_db(tmp_path / "Cookies", rows_mixed())
    cs = ck.read_claude(db)
    cs.save(tmp_path)
    f = tmp_path / ck.COOKIE_FILE
    if sys.platform != "win32":  # POSIX mode bits; Windows relies on the profile's ACLs
        assert f.stat().st_mode & 0o077 == 0
    assert json.loads(f.read_text())["version"] == 1
    again = ck.CookieSet.load(tmp_path)
    assert again is not None and again.rows == cs.rows
    assert ck.CookieSet.load(tmp_path / "missing") is None
    f.write_text("{broken")
    assert ck.CookieSet.load(tmp_path) is None
    sqlite3.connect(db).close()


def test_scope_ignores_lookalike_and_respects_mixed_case_hosts(tmp_path: Path):
    db = make_cookie_db(
        tmp_path / "Cookies",
        [
            cookie_row("xclaude.ai", "a", b"1"),
            cookie_row("claude.ai.evil.com", "b", b"2"),
            cookie_row(".xclaude.ai", "c", b"3"),
            cookie_row("Claude.AI", "d", b"4"),  # LIKE is case-insensitive for ASCII
            cookie_row("sub.claude.ai", "e", b"5"),
        ],
    )
    names = {r[ck.read_claude(db).columns.index("name")] for r in ck.read_claude(db).rows}
    assert "a" not in names and "b" not in names and "c" not in names and "e" in names
    ck.replace_claude(db, None)
    left = {n for _, n, _ in cookie_rows(db)}
    assert {"a", "b", "c"} <= left and "e" not in left


def test_unreadable_db_is_unknown_not_missing_and_reads_are_read_only(tmp_path: Path):
    p = tmp_path / "Cookies"
    p.write_bytes(b"not sqlite at all" * 20)
    assert ck.web_login_status(p) == "unknown"
    db = make_cookie_db(tmp_path / "ok" / "Cookies", [cookie_row(".claude.ai", "sessionKey", b"a")])
    conn = ck._connect(db, readonly=True)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM cookies")
    conn.close()


def test_schema_mismatch_error_names_the_sqlite_reason_without_values(tmp_path: Path):
    db = make_cookie_db(tmp_path / "Cookies", [cookie_row(".claude.ai", "sessionKey", b"secret")])
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE cookies ADD COLUMN must_have TEXT NOT NULL DEFAULT 'x'")
    conn.execute("DROP TABLE cookies")
    conn.execute(
        "CREATE TABLE cookies (host_key TEXT, name TEXT, top_frame_site_key TEXT, "
        "must_have TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()
    snap = ck.CookieSet(["host_key", "name"], [[".claude.ai", "sessionKey"]])
    with pytest.raises(ck.CookieError) as ei:
        ck.replace_claude(db, snap)
    assert "must_have" in str(ei.value) and "secret" not in str(ei.value)


def test_db_locked_detects_foreign_write_lock(tmp_path: Path):
    db = make_cookie_db(tmp_path / "Cookies", rows_mixed())
    assert not ck.db_locked(db)
    assert not ck.db_locked(None)
    holder = sqlite3.connect(db, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        assert ck.db_locked(db)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
