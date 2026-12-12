"""The claude.ai web login of a browser profile: read, save and replace its cookie rows.

The Claude in Chrome extension signs back in silently with the profile's claude.ai web
login, so a switch has to swap those cookies together with the extension's own storage.
Rows are copied exactly as stored (``encrypted_value`` stays encrypted; it is never decrypted,
and no value is ever printed or logged), so a snapshot only works in the browser install that
wrote it. Only ``claude.ai`` and its subdomains are touched.
"""

from __future__ import annotations

import base64
import contextlib
import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from claude_chrome_swap.fsutil import atomic_write_text

COOKIE_FILE = "ccswap-cookies.json"
SESSION_COOKIE = "sessionKey"
_FORMAT = 1
_SCOPE = "(host_key = 'claude.ai' OR host_key LIKE '%.claude.ai')"
_EPOCH_DELTA = 11644473600  # seconds between 1601-01-01 (Chrome) and 1970-01-01


class CookieError(OSError):
    """The cookie database could not be read or changed. The message has no values in it."""


def find_db(profile_dir: Path) -> Path | None:
    """``<profile>/Network/Cookies`` (newer builds) or ``<profile>/Cookies``, if present."""
    for p in (profile_dir / "Network" / "Cookies", profile_dir / "Cookies"):
        if p.is_file():
            return p
    return None


@dataclass
class CookieSet:
    """claude.ai cookie rows, column-agnostic: ``rows`` follow ``columns``."""

    columns: list[str] = field(default_factory=list)
    rows: list[list[object]] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.rows)

    def _index(self, name: str) -> int | None:
        return self.columns.index(name) if name in self.columns else None

    def web_login(self, now: float | None = None) -> str:
        """'present', 'expired' or 'missing' for the sessionKey cookie (never its value)."""
        name_i, exp_i = self._index("name"), self._index("expires_utc")
        if name_i is None:
            return "missing"
        t = time.time() if now is None else now
        best: str = "missing"
        for row in self.rows:
            if row[name_i] != SESSION_COOKIE:
                continue
            exp = row[exp_i] if exp_i is not None else 0
            if not isinstance(exp, int) or exp == 0 or exp / 1_000_000 - _EPOCH_DELTA > t:
                return "present"  # 0 = a session cookie
            best = "expired"
        return best

    def to_json(self) -> str:
        enc = [[_enc(v) for v in row] for row in self.rows]
        return json.dumps({"version": _FORMAT, "columns": self.columns, "rows": enc})

    @classmethod
    def from_json(cls, text: str) -> CookieSet:
        data = json.loads(text)
        if not isinstance(data, dict) or data.get("version") != _FORMAT:
            raise ValueError("unsupported cookie snapshot")
        cols = data["columns"]
        rows = [[_dec(v) for v in row] for row in data["rows"]]
        if not all(isinstance(c, str) for c in cols) or any(len(r) != len(cols) for r in rows):
            raise ValueError("malformed cookie snapshot")
        return cls(list(cols), rows)

    def save(self, directory: Path) -> None:
        atomic_write_text(directory / COOKIE_FILE, self.to_json())

    @classmethod
    def load(cls, directory: Path) -> CookieSet | None:
        """The saved cookies in a snapshot directory; None when it has none (or unreadable)."""
        try:
            return cls.from_json((directory / COOKIE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError):
            return None


def _enc(v: object) -> object:
    if isinstance(v, bytes):
        return {"b64": base64.b64encode(v).decode("ascii")}
    return v


def _dec(v: object) -> object:
    if isinstance(v, dict) and "b64" in v:
        return base64.b64decode(v["b64"])
    return v


def _connect(db: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:  # never create journal/wal files next to a database a browser may have open
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    else:
        conn = sqlite3.connect(db, timeout=5, isolation_level=None)  # we manage transactions
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _columns(conn: sqlite3.Connection) -> list[str]:
    return [r[1] for r in conn.execute("PRAGMA table_info(cookies)")]


def read_claude(db: Path, recover: bool = False) -> CookieSet:
    """Every claude.ai row of ``db`` (partitioned ones included), values untouched.

    ``recover`` opens read-write so SQLite can roll back a hot journal a crashed browser left
    (only use it once the browser is known to be closed).
    """
    try:
        conn = _connect(db, readonly=not recover)
        try:
            cols = _columns(conn)
            if not cols:
                raise CookieError("cookie database has no cookies table")
            quoted = ", ".join(f'"{c}"' for c in cols)
            rows = [list(r) for r in conn.execute(f"SELECT {quoted} FROM cookies WHERE {_SCOPE}")]
            return CookieSet(cols, rows)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise CookieError(f"could not read the cookie database ({_why(exc)})") from exc


def _why(exc: sqlite3.Error) -> str:
    """The sqlite error class and message (these name tables/columns, never row values)."""
    return f"{type(exc).__name__}: {exc}"


def web_login_status(db: Path | None) -> str:
    """'present' / 'expired' / 'missing' for a profile's claude.ai web login.

    'unknown' when the database exists but could not be read (locked, mid-write): that is
    not the same as no login, so callers must not treat it as one.
    """
    if db is None:
        return "missing"
    try:
        return read_claude(db).web_login()
    except CookieError:
        return "unknown"


def db_locked(db: Path | None) -> bool:
    """True when another process holds a lock that stops us writing the cookie database.

    Probes with a write lock that is released straight away (nothing is changed), so a
    browser that is still alive fails fast instead of after SQLite's 5 s busy wait.
    """
    if db is None or not db.is_file():
        return False
    try:
        conn = sqlite3.connect(db, timeout=0.3, isolation_level=None)
    except sqlite3.Error:
        return False
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError as exc:
        return "locked" in str(exc).lower() or "busy" in str(exc).lower()
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return False


def _required_missing(conn: sqlite3.Connection, have: set[str]) -> list[str]:
    """Names of NOT NULL, default-less columns of ``cookies`` that ``have`` does not cover."""
    return [
        r[1]
        for r in conn.execute("PRAGMA table_info(cookies)")
        if r[3] and r[4] is None and not r[5] and r[1] not in have
    ]


def replace_claude(db: Path, new: CookieSet | None) -> int:
    """Delete the claude.ai rows and insert ``new`` (None = just delete), in ONE transaction.

    Columns are intersected with the live table, so a snapshot from another browser version
    still loads. The row count is verified before committing; any problem rolls back and
    leaves the database untouched. Returns how many rows the database holds afterwards.
    """
    try:
        conn = _connect(db)
    except sqlite3.Error as exc:
        raise CookieError(f"could not open the cookie database ({_why(exc)})") from exc
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            live = _columns(conn)
            if not live:
                raise CookieError("cookie database has no cookies table")
            conn.execute(f"DELETE FROM cookies WHERE {_SCOPE}")
            want = 0
            if new is not None and new.rows:
                use = [(i, c) for i, c in enumerate(new.columns) if c in live]
                missing = _required_missing(conn, {c for _, c in use})
                if missing:
                    raise CookieError(
                        "the browser's cookie table needs columns the saved sign-in lacks: "
                        + ", ".join(missing)
                        + " (saved with another browser version; sign in again and re-save)"
                    )
                if not use:
                    raise CookieError("saved cookies do not match the database")
                names = ", ".join(f'"{c}"' for _, c in use)
                marks = ", ".join("?" for _ in use)
                sql = f"INSERT INTO cookies ({names}) VALUES ({marks})"
                for row in new.rows:
                    conn.execute(sql, [row[i] for i, _ in use])
                    want += 1
            have = conn.execute(f"SELECT COUNT(*) FROM cookies WHERE {_SCOPE}").fetchone()[0]
            if have != want:
                raise CookieError("cookie row count differs after the restore")
            conn.execute("COMMIT")
            return int(have)
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise CookieError(f"could not update the cookie database ({_why(exc)})") from exc
    finally:
        conn.close()
