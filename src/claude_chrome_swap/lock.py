"""Cross-platform non-blocking file lock for single-instance guarantees."""

from __future__ import annotations

import sys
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


def store_in_use(store: Path) -> bool:
    """True when something (the browser) holds the LevelDB ``LOCK`` file of ``store``.

    LevelDB takes an exclusive OS lock on ``<store>/LOCK`` while the database is open, so a
    failed probe means a browser process still has the extension's storage open.
    """
    lock = store / "LOCK"
    if not lock.is_file():
        return False
    try:
        fh = open(lock, "r+b")  # noqa: SIM115
    except OSError:
        return sys.platform == "win32"  # an exclusive share mode shows up as a failed open
    try:
        if sys.platform == "win32":
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.lockf(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.lockf(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        return True
    finally:
        fh.close()
    return False
