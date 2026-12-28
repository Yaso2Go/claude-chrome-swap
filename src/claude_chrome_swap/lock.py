"""Cross-platform non-blocking file lock for single-instance guarantees."""

from __future__ import annotations

import sys
from enum import Enum
from pathlib import Path
from types import TracebackType
from typing import IO

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class InstanceLock:
    """``with InstanceLock(path) as got:`` -> ``got`` is False if another process holds it."""

    def __init__(self, path: Path):
        self.path = path
        self._fh: IO[str] | None = None

    def acquire(self) -> bool:
        if self._fh is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+", encoding="utf-8")  # noqa: SIM115
        try:
            if sys.platform == "win32":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if sys.platform == "win32":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()


class LockState(Enum):
    FREE = "free"
    HELD = "held"
    UNKNOWN = "unknown"


def lock_state(store: Path) -> LockState:
    """Who holds the LevelDB ``LOCK`` file of ``store``.

    LevelDB takes an exclusive OS lock on ``<store>/LOCK`` while the database is open, so a
    refused probe means a browser process still has the extension's storage open. ``UNKNOWN``
    means the probe itself failed.
    """
    lock = store / "LOCK"
    try:
        fh = open(lock, "r+b")  # noqa: SIM115
    except FileNotFoundError:
        return LockState.FREE
    except OSError:
        # On Windows the browser's exclusive share mode shows up as a failed open.
        held = sys.platform == "win32" and lock.is_file()
        return LockState.HELD if held else LockState.UNKNOWN
    try:
        if sys.platform == "win32":
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.lockf(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.lockf(fh.fileno(), fcntl.LOCK_UN)
    except (BlockingIOError, PermissionError):
        return LockState.HELD
    except OSError:
        return LockState.UNKNOWN
    finally:
        fh.close()
    return LockState.FREE


def store_in_use(store: Path) -> bool:
    """True unless the storage in ``store`` is certainly closed."""
    return lock_state(store) is not LockState.FREE
