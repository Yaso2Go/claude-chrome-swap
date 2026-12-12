"""Small filesystem helpers: atomic writes, private permissions."""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path

POSIX = sys.platform != "win32"
NEW_SUFFIX = ".new"
OLD_SUFFIX = ".old"


def ensure_private_dir(path: Path) -> None:
    """Create ``path`` (and parents) with mode 0700 on POSIX."""
    missing: list[Path] = []
    p = path
    while not p.exists():
        missing.append(p)
        p = p.parent
    for d in reversed(missing):
        d.mkdir(exist_ok=True)
        if POSIX:
            os.chmod(d, 0o700)
    if POSIX:
        os.chmod(path, 0o700)


def atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Write via a temp file in the same directory, then rename over the target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    if POSIX:
        os.chmod(tmp, mode)
    replace_with_retry(tmp, path)


def replace_with_retry(src: Path, dest: Path, attempts: int = 8, delay: float = 0.05) -> None:
    """``os.replace`` that rides out Windows' transient PermissionError (a reader has the
    target open for a moment). Other errors, and the last failure, are raised."""
    for i in range(attempts):
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))


def harden_tree(root: Path) -> None:
    """Directories 0700, files 0600 (POSIX); a no-op elsewhere."""
    if not POSIX:
        return
    os.chmod(root, 0o700)
    for dirpath, dirnames, filenames in os.walk(root):
        for d in dirnames:
            os.chmod(os.path.join(dirpath, d), 0o700)
        for f in filenames:
            os.chmod(os.path.join(dirpath, f), 0o600)


def copy_tree_private(src: Path, dest: Path, ignore: tuple[str, ...] = ("LOCK",)) -> None:
    """Copy ``src`` to ``dest`` (which must not exist) with private permissions."""
    ensure_private_dir(dest.parent)
    try:
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns(*ignore))
        harden_tree(dest)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)  # never leave a partial token copy behind
        raise


def swap_dir(new: Path, dest: Path, old: Path) -> None:
    """Put ``new`` at ``dest`` by renames only; the old ``dest`` is kept as ``old`` until done.

    A crash at any point leaves either the old or the new directory intact (see
    :func:`recover_swap`); a failure raises after rolling ``dest`` back.
    """
    shutil.rmtree(old, ignore_errors=True)
    had_old = dest.exists()
    if had_old:
        os.replace(dest, old)
    try:
        os.replace(new, dest)
    except OSError:
        if had_old:
            with contextlib.suppress(OSError):
                os.replace(old, dest)
        raise
    shutil.rmtree(old, ignore_errors=True)


def recover_swap(dest: Path, new: Path, old: Path) -> None:
    """Undo an interrupted :func:`swap_dir`: bring ``old`` back, drop half-copied ``new``."""
    if not dest.exists() and old.exists():
        os.replace(old, dest)
    elif old.exists():
        shutil.rmtree(old, ignore_errors=True)
    if new.exists() and dest.exists():
        shutil.rmtree(new, ignore_errors=True)


def replace_dir_atomic(
    src: Path,
    dest: Path,
    ignore: tuple[str, ...] = ("LOCK",),
    extra: Callable[[Path], None] | None = None,
) -> None:
    """Copy ``src`` next to ``dest`` as ``<dest>.new`` then swap it in (``<dest>.old`` kept).

    ``extra`` may add files to the copy before it is swapped in.
    """
    tmp = dest.with_name(dest.name + NEW_SUFFIX)
    shutil.rmtree(tmp, ignore_errors=True)
    copy_tree_private(src, tmp, ignore)
    if extra is not None:
        try:
            extra(tmp)
            harden_tree(tmp)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    swap_dir(tmp, dest, dest.with_name(dest.name + OLD_SUFFIX))
