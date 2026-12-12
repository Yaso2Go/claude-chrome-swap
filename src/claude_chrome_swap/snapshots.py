"""Saved extension sign-ins, one directory per (browser, profile, account)."""

from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from claude_chrome_swap.cookies import COOKIE_FILE, CookieSet
from claude_chrome_swap.fsutil import (
    NEW_SUFFIX,
    OLD_SUFFIX,
    POSIX,
    copy_tree_private,
    ensure_private_dir,
    harden_tree,
    recover_swap,
    replace_dir_atomic,
    swap_dir,
)
from claude_chrome_swap.leveldb import read_latest

KEEP_UNLABELLED = 3
UNLABELLED_GRACE = 24 * 3600  # seconds; every copy younger than this is kept, however many
UNLABELLED_MAX_AGE = 30 * 24 * 3600  # seconds; older unlabelled copies are pruned
STORE_NEW = ".ccswap-new"
STORE_OLD = ".ccswap-old"
_LEFTOVER = (NEW_SUFFIX, OLD_SUFFIX)
_SAFE = re.compile(r"[^A-Za-z0-9._@+-]")


def safe_name(name: str) -> str:
    cleaned = _SAFE.sub("_", name).strip(".")
    return cleaned or "_"


@dataclass(frozen=True)
class SnapshotInfo:
    browser: str
    profile: str
    account: str
    path: Path


class SnapshotStore:
    """``<root>/<browser>/<profile>/<accountUuid>/``; dirs 0700, files 0600 on POSIX."""

    def __init__(self, root: Path):
        self.root = root

    def path_for(self, browser: str, profile: str, account: str) -> Path:
        return self.root / safe_name(browser) / safe_name(profile) / safe_name(account)

    def has(self, browser: str, profile: str, account: str) -> bool:
        return self.path_for(browser, profile, account).is_dir()

    def save(
        self,
        browser: str,
        profile: str,
        account: str,
        source: Path,
        cookies: CookieSet | None = None,
    ) -> Path:
        """Atomically store a copy of ``source`` (the LOCK file is left out) plus the profile's
        claude.ai cookie rows, so one snapshot is the whole sign-in."""
        ensure_private_dir(self.root)
        dest = self.path_for(browser, profile, account)
        ensure_private_dir(dest.parent)
        extra = cookies.save if cookies is not None else None
        replace_dir_atomic(source, dest, extra=extra)
        return dest

    def cookies_of(self, browser: str, profile: str, account: str) -> CookieSet | None:
        """The claude.ai cookies saved with an account's snapshot (None = none saved)."""
        return CookieSet.load(self.path_for(browser, profile, account))

    def save_aside(
        self, browser: str, profile: str, source: Path, cookies: CookieSet | None = None
    ) -> Path:
        """Keep an unlabelled copy (signed out / unknown) rather than lose it."""
        parent = self.path_for(browser, profile, "_").parent
        ensure_private_dir(parent)
        now = time.time()
        dest = parent / f"_unlabelled-{int(now * 1000)}"
        copy_tree_private(source, dest)
        if cookies is not None:
            cookies.save(dest)
            harden_tree(dest)
        old = sorted(p for p in parent.glob("_unlabelled-*") if p.is_dir())
        recent = (now - UNLABELLED_GRACE) * 1000
        # rapid flapping must not push out the only copy of a never-labelled sign-in
        stale = [p for p in old[:-KEEP_UNLABELLED] if _stamp(p) < recent]
        cutoff = (now - UNLABELLED_MAX_AGE) * 1000
        stale += [p for p in old[-KEEP_UNLABELLED:] if _stamp(p) < cutoff and p != dest]
        for p in stale:
            shutil.rmtree(p, ignore_errors=True)
        return dest

    def restore(self, browser: str, profile: str, account: str, store: Path) -> bool:
        """Replace ``store`` with the saved copy. False when none is saved."""
        src = self.path_for(browser, profile, account)
        if not src.is_dir():
            return False
        store.parent.mkdir(parents=True, exist_ok=True)
        new = store.with_name(store.name + STORE_NEW)
        old = store.with_name(store.name + STORE_OLD)
        recover_swap(store, new, old)
        shutil.rmtree(new, ignore_errors=True)
        try:
            # the live store is untouched until the copy is complete
            shutil.copytree(src, new)
            (new / COOKIE_FILE).unlink(missing_ok=True)  # belongs to the cookie DB, not the store
            swap_dir(new, store, old)  # old store kept until the new one is in place
        finally:
            shutil.rmtree(new, ignore_errors=True)
        return True

    def recover(self) -> int:
        """Finish or undo a save that was interrupted by a crash. Returns how many were fixed."""
        fixed = 0
        if not self.root.is_dir():
            return fixed
        for profile_dir in (d for b in self.root.iterdir() if b.is_dir() for d in b.iterdir()):
            if not profile_dir.is_dir():
                continue
            for left in sorted(profile_dir.iterdir()):
                if not left.is_dir() or not left.name.endswith(_LEFTOVER):
                    continue
                dest = left.with_name(left.name.rsplit(".", 1)[0])
                new = dest.with_name(dest.name + NEW_SUFFIX)
                old = dest.with_name(dest.name + OLD_SUFFIX)
                if not (new.exists() or old.exists()):
                    continue  # already handled through its sibling
                if not dest.exists() and not old.exists() and read_latest(new, "accountUuid")[0]:
                    os.replace(new, dest)  # a complete copy and nothing else: keep it
                else:
                    recover_swap(dest, new, old)
                    shutil.rmtree(new, ignore_errors=True)
                fixed += 1
        return fixed

    def accounts_for(self, browser: str, profile: str) -> list[str]:
        d = self.path_for(browser, profile, "_").parent
        if not d.is_dir():
            return []
        return sorted(
            p.name
            for p in d.iterdir()
            if p.is_dir() and not p.name.startswith("_") and not p.name.endswith(_LEFTOVER)
        )

    def all(self) -> list[SnapshotInfo]:
        out: list[SnapshotInfo] = []
        if not self.root.is_dir():
            return out
        for b in sorted(self.root.iterdir()):
            for p in sorted(b.iterdir()) if b.is_dir() else []:
                for a in sorted(p.iterdir()) if p.is_dir() else []:
                    if a.is_dir() and not a.name.startswith("_") and not a.name.endswith(_LEFTOVER):
                        out.append(SnapshotInfo(b.name, p.name, a.name, a))
        return out

    def forget(self, account: str) -> int:
        """Delete every saved sign-in for ``account``; returns how many were removed."""
        n = 0
        for info in self.all():
            if info.account == safe_name(account):
                shutil.rmtree(info.path, ignore_errors=True)
                for suffix in _LEFTOVER:
                    shutil.rmtree(info.path.with_name(info.path.name + suffix), ignore_errors=True)
                n += 1
        return n

    def unlabelled(self) -> list[Path]:
        """Copies that hold a sign-in but no account label (kept by ``save_aside`` / crashes)."""
        out: list[Path] = []
        if not self.root.is_dir():
            return out
        for b in self.root.iterdir():
            for p in b.iterdir() if b.is_dir() else []:
                for a in p.iterdir() if p.is_dir() else []:
                    if a.is_dir() and (
                        a.name.startswith("_unlabelled-") or a.name.endswith(_LEFTOVER)
                    ):
                        out.append(a)
        return sorted(out)

    def purge_unlabelled(self) -> int:
        """Delete every unlabelled copy and leftover; returns how many were removed."""
        found = self.unlabelled()
        for p in found:
            shutil.rmtree(p, ignore_errors=True)
        return len(found)

    def insecure_paths(self) -> list[Path]:
        """Paths under the store whose mode is looser than 0700 (dirs) / 0600 (files)."""
        bad: list[Path] = []
        if not POSIX or not self.root.exists():
            return bad
        for dirpath, dirnames, filenames in os.walk(self.root):
            for d in dirnames:
                p = Path(dirpath, d)
                if p.stat().st_mode & 0o077:
                    bad.append(p)
            for f in filenames:
                p = Path(dirpath, f)
                if p.stat().st_mode & 0o077:
                    bad.append(p)
        return bad


def _stamp(p: Path) -> float:
    """Milliseconds since the epoch in an ``_unlabelled-<ms>`` name (0 when unparseable)."""
    try:
        return float(p.name.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return 0.0
