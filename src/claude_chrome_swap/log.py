"""Rotating file log in the state dir (never contains token values)."""

from __future__ import annotations

import contextlib
import logging
import sys
import time
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path

from claude_chrome_swap import paths
from claude_chrome_swap.fsutil import POSIX, ensure_private_dir

LOGGER = "ccswap"


def _private_file(path: Path) -> None:
    if POSIX:
        with contextlib.suppress(OSError):
            path.chmod(0o600)  # the log names account emails


class _TolerantRotatingFileHandler(RotatingFileHandler):
    """Rotation can fail on Windows while another ccswap process has the log open; keep going."""

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:  # a half-done rollover closed it; reopen and append
                self.stream = self._open()
        _private_file(Path(self.baseFilename))

    def handleError(self, record: logging.LogRecord) -> None:
        pass  # a logging failure must never print tracebacks or stop the tool


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER)


def setup_logging(
    state_dir: Path, to_stderr: bool = False, level: int = logging.INFO
) -> logging.Logger:
    logger = get_logger()
    logger.setLevel(level)
    target = paths.log_file(state_dir)
    if not any(
        getattr(h, "_ccswap", False) and getattr(h, "baseFilename", "") == str(target)
        for h in logger.handlers
    ):
        ensure_private_dir(state_dir)
        fh = _TolerantRotatingFileHandler(target, maxBytes=512_000, backupCount=3, encoding="utf-8")
        _private_file(target)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        fh._ccswap = True  # type: ignore[attr-defined]
        logger.addHandler(fh)
    if to_stderr and not any(getattr(h, "_ccswap_err", False) for h in logger.handlers):
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(logging.Formatter("[ccswap %(asctime)s] %(message)s", "%H:%M:%S"))
        sh._ccswap_err = True  # type: ignore[attr-defined]
        logger.addHandler(sh)
    return logger


def tail(path: Path, lines: int = 50) -> list[str]:
    try:
        data = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return data[-lines:]


def follow(
    path: Path,
    emit: Callable[[str], object],
    sleep: Callable[[float], None] = time.sleep,
    should_stop: Callable[[], bool] = lambda: False,
) -> None:
    """Print lines appended to ``path`` until interrupted (``tail -f``); copes with rotation."""
    pos = path.stat().st_size if path.exists() else 0
    while not should_stop():
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if size < pos:  # rotated or trimmed: start over
            pos = 0
        if size > pos:
            with open(path, "rb") as fh:
                fh.seek(pos)
                chunk = fh.read()
            cut = chunk.rfind(b"\n") + 1  # only whole lines
            pos += cut
            for line in chunk[:cut].decode("utf-8", "replace").splitlines():
                emit(line)
        sleep(1.0)


def trim_file(path: Path, keep_bytes: int = 64_000, max_bytes: int = 512_000) -> bool:
    """Cut a plain log that something else appends to (launchd) down to its last lines."""
    try:
        if path.stat().st_size <= max_bytes:
            return False
        with open(path, "r+b") as fh:
            fh.seek(-keep_bytes, 2)
            tail = fh.read().partition(b"\n")[2]
            fh.seek(0)
            fh.write(tail)
            fh.truncate()
    except OSError:
        return False
    return True
