from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from claude_chrome_swap import snapshots as snapmod
from claude_chrome_swap.snapshots import SnapshotStore, safe_name
from tests.helpers import UUID_A, UUID_B

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def make_src(tmp_path: Path, content: str = "secret") -> Path:
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    (src / "000003.log").write_text(content)
    (src / "LOCK").write_text("")
    sub = src / "sub"
    sub.mkdir(exist_ok=True)
    (sub / "f").write_text("x")
    return src


def test_save_copies_without_lock_and_restores(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path))
    dest = store.path_for("chrome", "Default", UUID_A)
    assert (dest / "000003.log").read_text() == "secret"
    assert not (dest / "LOCK").exists()
    target = tmp_path / "live"
    assert store.restore("chrome", "Default", UUID_A, target)
    assert (target / "000003.log").read_text() == "secret"


def test_restore_without_snapshot_returns_false(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    assert store.restore("chrome", "Default", UUID_A, tmp_path / "live") is False


def test_save_replaces_atomically_and_leaves_no_new_dir(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path, "one"))
    store.save("chrome", "Default", UUID_A, make_src(tmp_path, "two"))
    dest = store.path_for("chrome", "Default", UUID_A)
    assert (dest / "000003.log").read_text() == "two"
    assert not list(dest.parent.glob("*.new"))


def test_stale_new_dir_from_a_crash_is_cleaned(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    dest = store.path_for("chrome", "Default", UUID_A)
    stale = dest.with_name(dest.name + ".new")
    stale.mkdir(parents=True)
    (stale / "junk").write_text("half-copied")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path))
    assert not stale.exists()
    assert not (dest / "junk").exists()


def test_failed_copy_keeps_previous_snapshot(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path, "good"))
    with pytest.raises(FileNotFoundError):
        store.save("chrome", "Default", UUID_A, tmp_path / "does-not-exist")
    dest = store.path_for("chrome", "Default", UUID_A)
    assert (dest / "000003.log").read_text() == "good"


@posix_only
def test_permissions_are_private(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    src = make_src(tmp_path)
    os.chmod(src / "000003.log", 0o644)
    store.save("chrome", "Default", UUID_A, src)
    for dirpath, dirnames, filenames in os.walk(store.root):
        for d in dirnames:
            assert stat.S_IMODE(os.stat(Path(dirpath, d)).st_mode) == 0o700
        for f in filenames:
            assert stat.S_IMODE(os.stat(Path(dirpath, f)).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(store.root).st_mode) == 0o700
    assert store.insecure_paths() == []


@posix_only
def test_insecure_paths_detects_loose_files(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path))
    loose = store.path_for("chrome", "Default", UUID_A) / "000003.log"
    os.chmod(loose, 0o644)
    assert store.insecure_paths() == [loose]


def test_accounts_and_forget(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    src = make_src(tmp_path)
    store.save("chrome", "Default", UUID_A, src)
    store.save("chrome", "Profile 1", UUID_A, src)
    store.save("chrome", "Default", UUID_B, src)
    assert store.accounts_for("chrome", "Default") == sorted([UUID_A, UUID_B])
    assert len(store.all()) == 3
    assert store.forget(UUID_A) == 2
    assert store.accounts_for("chrome", "Default") == [UUID_B]
    assert store.has("chrome", "Profile 1", UUID_A) is False


def test_aside_copies_are_pruned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = SnapshotStore(tmp_path / "snaps")
    src = make_src(tmp_path)
    start = 1_000_000.0
    times = iter(start + i * 2 * snapmod.UNLABELLED_GRACE for i in range(6))
    monkeypatch.setattr(snapmod.time, "time", lambda: next(times))
    for _ in range(6):
        store.save_aside("chrome", "Default", src)
    kept = list((tmp_path / "snaps" / "chrome" / "Default").glob("_unlabelled-*"))
    assert len(kept) == snapmod.KEEP_UNLABELLED
    assert store.accounts_for("chrome", "Default") == []  # asides are not accounts


def test_names_are_sanitised(tmp_path: Path):
    assert safe_name("../../etc") == "_.._etc" or ".." not in safe_name("../../etc")
    assert "/" not in safe_name("a/b") and safe_name("") == "_"
    store = SnapshotStore(tmp_path / "snaps")
    p = store.path_for("chrome", "../evil", UUID_A)
    assert tmp_path / "snaps" in p.parents


# ---------------------------------------------------------------- crash safety
def test_save_keeps_the_old_snapshot_when_the_swap_fails(tmp_path: Path, monkeypatch):
    store = SnapshotStore(tmp_path / "snaps")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path, "old-token"))
    dest = store.path_for("chrome", "Default", UUID_A)
    real = os.replace

    def fail_new_into_place(a, b):
        if str(a).endswith(".new"):
            raise OSError("disk full")
        real(a, b)

    monkeypatch.setattr(os, "replace", fail_new_into_place)
    with pytest.raises(OSError):
        store.save("chrome", "Default", UUID_A, make_src(tmp_path, "new-token"))
    monkeypatch.undo()
    assert (dest / "000003.log").read_text() == "old-token"
    assert not dest.with_name(dest.name + ".old").exists()


@pytest.mark.parametrize("crash", ["after_old_rename", "mid_copy_first_save", "complete_new_only"])
def test_recover_after_a_crash(tmp_path: Path, crash: str):
    from tests.helpers import make_store

    store = SnapshotStore(tmp_path / "snaps")
    dest = store.path_for("chrome", "Default", UUID_A)
    dest.parent.mkdir(parents=True)
    if crash == "after_old_rename":
        make_store(tmp_path / "s1", "Default", UUID_A, "tok-old").rename(
            dest.with_name(dest.name + ".old")
        )
        make_store(tmp_path / "s2", "Default", UUID_A, "tok-new").rename(
            dest.with_name(dest.name + ".new")
        )
    elif crash == "mid_copy_first_save":
        partial = dest.with_name(dest.name + ".new")
        partial.mkdir()
        (partial / "000003.log").write_bytes(b"\x00\x01")
    else:
        make_store(tmp_path / "s2", "Default", UUID_A, "tok-new").rename(
            dest.with_name(dest.name + ".new")
        )
    assert store.accounts_for("chrome", "Default") == []  # leftovers are never listed
    store.recover()
    leftovers = [p.name for p in dest.parent.iterdir() if p.name.endswith((".new", ".old"))]
    assert leftovers == []
    if crash == "mid_copy_first_save":
        assert not dest.exists()
    else:
        text = b"".join(p.read_bytes() for p in dest.glob("*.log")).decode("latin1")
        assert ("tok-old" if crash == "after_old_rename" else "tok-new") in text


def test_restore_rolls_back_when_the_copy_fails(tmp_path: Path, monkeypatch):
    store = SnapshotStore(tmp_path / "snaps")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path, "saved"))
    live = tmp_path / "live" / "ext"
    live.mkdir(parents=True)
    (live / "000003.log").write_text("live")

    def broken_copytree(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(snapmod.shutil, "copytree", broken_copytree)
    with pytest.raises(OSError):
        store.restore("chrome", "Default", UUID_A, live)
    assert (live / "000003.log").read_text() == "live"


def test_restore_replaces_and_leaves_no_temp_dirs(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path, "saved"))
    live = tmp_path / "live" / "ext"
    live.mkdir(parents=True)
    (live / "stale").write_text("x")
    assert store.restore("chrome", "Default", UUID_A, live) is True
    assert (live / "000003.log").read_text() == "saved" and not (live / "stale").exists()
    assert sorted(p.name for p in live.parent.iterdir()) == ["ext"]


# ---------------------------------------------------------------- forget / unlabelled
def test_forget_also_removes_that_accounts_leftovers(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    store.save("chrome", "Default", UUID_A, make_src(tmp_path))
    dest = store.path_for("chrome", "Default", UUID_A)
    (dest.with_name(dest.name + ".old")).mkdir()
    assert store.forget(UUID_A) == 1
    assert list(dest.parent.iterdir()) == []


def test_purge_removes_unlabelled_copies_and_leftovers(tmp_path: Path):
    store = SnapshotStore(tmp_path / "snaps")
    src = make_src(tmp_path)
    store.save("chrome", "Default", UUID_A, src)
    store.save_aside("chrome", "Default", src)
    dest = store.path_for("chrome", "Default", UUID_B)
    dest.with_name(dest.name + ".new").mkdir()
    assert len(store.unlabelled()) == 2
    assert store.purge_unlabelled() == 2
    assert store.unlabelled() == [] and store.has("chrome", "Default", UUID_A)


def test_old_unlabelled_copies_are_pruned_by_age(tmp_path: Path, monkeypatch):
    store = SnapshotStore(tmp_path / "snaps")
    src = make_src(tmp_path)
    now = 100 * 24 * 3600.0
    monkeypatch.setattr(snapmod.time, "time", lambda: now - 40 * 24 * 3600)
    store.save_aside("chrome", "Default", src)
    monkeypatch.setattr(snapmod.time, "time", lambda: now)
    fresh = store.save_aside("chrome", "Default", src)
    assert store.unlabelled() == [fresh]


def test_a_failed_copy_leaves_no_partial_token_copy(tmp_path: Path, monkeypatch):
    import shutil

    from claude_chrome_swap.fsutil import copy_tree_private, replace_dir_atomic

    src = tmp_path / "src"
    src.mkdir()
    (src / "000003.log").write_bytes(b"token")

    def full_disk(s, d, **kw):
        Path(d).mkdir()
        (Path(d) / "partial").write_bytes(b"to")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copytree", full_disk)
    with pytest.raises(OSError):
        copy_tree_private(src, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()
    with pytest.raises(OSError):
        replace_dir_atomic(src, tmp_path / "snap")
    assert not (tmp_path / "snap.new").exists()
    store = SnapshotStore(tmp_path / "snaps")
    saved = tmp_path / "saved"
    saved.mkdir()
    monkeypatch.undo()
    store.save("chrome", "Default", "u1", src)
    live = tmp_path / "ext"
    monkeypatch.setattr(shutil, "copytree", full_disk)
    with pytest.raises(OSError):
        store.restore("chrome", "Default", "u1", live)
    assert not list(tmp_path.glob("ext.ccswap-new*"))


def test_replace_retries_a_transient_permission_error(tmp_path: Path, monkeypatch):
    import os

    from claude_chrome_swap import fsutil

    calls = {"n": 0}
    real = os.replace

    def flaky(a, b):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(os, "replace", flaky)
    monkeypatch.setattr(fsutil.time, "sleep", lambda s: None)
    target = tmp_path / "state.json"
    fsutil.atomic_write_text(target, "{}")
    assert target.read_text() == "{}" and calls["n"] == 3


def test_rapid_flapping_keeps_every_recent_aside(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = SnapshotStore(tmp_path / "snaps")
    src = make_src(tmp_path)
    times = iter(1_000_000.0 + i * 60 for i in range(10))  # one swap a minute
    monkeypatch.setattr(snapmod.time, "time", lambda: next(times))
    for _ in range(10):
        store.save_aside("chrome", "Default", src)
    kept = list((tmp_path / "snaps" / "chrome" / "Default").glob("_unlabelled-*"))
    assert len(kept) == 10
