"""The swap matrix: signed-out, unknown, same account, missing snapshot, restore, API key, paused."""

from __future__ import annotations

from claude_chrome_swap.engine import Status
from claude_chrome_swap.lock import InstanceLock
from claude_chrome_swap.prompt import Decision
from tests.conftest import World
from tests.helpers import UUID_A, UUID_B, UUID_C, make_store

REF = "chrome/Default"


def saved_text(w: World, uuid: str, profile: str = "Default") -> str:
    d = w.snaps.path_for("chrome", profile, uuid)
    return b"".join(p.read_bytes() for p in sorted(d.glob("*.log"))).decode("latin1")


def test_same_account_is_up_to_date(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default")
    world.active(UUID_A)
    res = world.engine.sync()
    assert res.status is Status.UP_TO_DATE
    assert world.proc.calls == [] and world.prompter.asked == []
    assert world.store.load().holds[REF] == UUID_A


def test_switch_saves_outgoing_and_signs_out_when_no_snapshot(world: World):
    store = world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.active(UUID_B, "b@example.com")
    res = world.engine.sync()
    assert res.status is Status.SWITCHED
    assert res.outcomes[REF].startswith("no saved sign-in")
    assert "tok-A" in saved_text(world, UUID_A)  # outgoing saved
    assert not store.exists()  # extension signed out for B
    assert world.store.load().holds[REF] == UUID_B
    assert world.store.load().emails[UUID_B] == "b@example.com"


def test_restore_saved_sign_in_and_roundtrip(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.active(UUID_B)
    world.engine.sync()  # A saved, store gone
    make_store(world.ud, "Default", UUID_B, "tok-B")  # user signs in as B in the browser
    world.active(UUID_A)
    res = world.engine.sync()
    assert res.status is Status.SWITCHED and res.outcomes[REF] == "restored saved sign-in"
    assert "tok-A" in world.token_in_store("Default")
    assert "tok-B" in saved_text(world, UUID_B)
    world.active(UUID_B)
    world.engine.sync()
    assert "tok-B" in world.token_in_store("Default")
    assert "tok-A" not in world.token_in_store("Default")


def test_signed_out_extension_with_snapshot_gets_it_restored(world: World):
    world.profile("Default", None, "tok-out")
    world.manage("Default")
    other = world.snaps.path_for("chrome", "Default", UUID_B)
    make_src = make_store(world.root / "scratch", "Default", UUID_B, "tok-B")
    world.snaps.save("chrome", "Default", UUID_B, make_src)
    assert other.exists()
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.SWITCHED
    assert "tok-B" in world.token_in_store("Default")
    aside = list((world.sd / "snapshots/chrome/Default").glob("_unlabelled-*"))
    assert len(aside) == 1  # the signed-out state was kept aside, not lost


def test_signed_out_and_nothing_to_install_needs_no_restart(world: World):
    world.profile("Default", None)
    world.manage("Default")
    world.proc.running = True
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.UP_TO_DATE
    assert world.proc.calls == [] and world.prompter.asked == []
    assert world.store.load().holds[REF] == UUID_B


def test_unknown_state_is_kept_aside(world: World):
    world.profile("Default", None, "tok-unknown", log_key=False)  # accountUuid not in the log
    world.manage("Default")
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.SWITCHED
    aside = list((world.sd / "snapshots/chrome/Default").glob("_unlabelled-*"))
    assert len(aside) == 1
    assert "tok-unknown" in b"".join(p.read_bytes() for p in aside[0].glob("*.log")).decode(
        "latin1"
    )


def test_compacted_log_falls_back_to_holds(world: World):
    world.profile("Default", None, "tok-A", log_key=False)
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.SWITCHED
    assert "tok-A" in saved_text(world, UUID_A)  # saved under the held account, not as unknown
    assert not list((world.sd / "snapshots/chrome/Default").glob("_unlabelled-*"))


def test_compacted_log_matching_hold_is_up_to_date(world: World):
    world.profile("Default", None, log_key=False)
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_A)
    assert world.engine.sync().status is Status.UP_TO_DATE


def test_api_key_account_does_nothing(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default")
    world.active(None)
    res = world.engine.sync()
    assert res.status is Status.NO_ACCOUNT
    assert world.store.load().holds == {}  # untouched
    assert "tok-Default-" in world.token_in_store("Default")


def test_missing_claude_json_counts_as_no_account(world: World):
    world.manage("Default")
    assert world.engine.sync().status is Status.NO_ACCOUNT


def test_paused_skips_but_forced_manual_switch_runs(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default")
    st = world.store.load()
    st.paused = True
    world.store.save(st)
    world.active(UUID_B)
    assert world.engine.sync().status is Status.PAUSED
    assert "tok-Default-" in world.token_in_store("Default")
    res = world.engine.sync(target=(UUID_C, "c@example.com"), force=True)
    assert res.status is Status.SWITCHED
    assert world.store.load().holds[REF] == UUID_C


def test_no_managed_profiles(world: World):
    world.manage()
    world.active(UUID_A)
    assert world.engine.sync().status is Status.NO_PROFILES


def test_first_run_manages_signed_in_profiles(world: World):
    world.profile("Default", UUID_A)
    world.profile("Profile 1", None)
    world.active(UUID_B)
    res = world.engine.sync()
    st = world.store.load()
    assert st.initialized and st.profiles == [REF]
    assert res.status is Status.SWITCHED
    assert st.holds[REF] == UUID_B


def test_initialization_does_not_rerun_after_user_removes_everything(world: World):
    world.profile("Default", UUID_A)
    world.manage()  # initialized, nothing managed
    world.active(UUID_B)
    assert world.engine.sync().status is Status.NO_PROFILES
    assert world.store.load().profiles == []


def test_running_browser_is_quit_swapped_and_relaunched(world: World):
    world.profile("Default", UUID_A)
    world.profile("Profile 1", UUID_A)
    world.manage("Default", "Profile 1")
    world.proc.running = True
    world.active(UUID_B, "b@example.com")
    res = world.engine.sync()
    assert res.status is Status.SWITCHED
    assert world.prompter.asked == [("b@example.com", 15)]
    kinds = [c[0] for c in world.proc.calls]
    assert kinds == ["quit", "launch"]
    assert world.proc.calls[1][2] == ["Default"]  # the profiles that were open
    assert world.proc.calls[1][3] is True  # restore session


def test_not_running_browser_is_not_restarted(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default")
    world.active(UUID_B)
    world.engine.sync()
    assert world.proc.calls == [] and world.prompter.asked == []


def test_user_postpones_nothing_changes(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.proc.running = True
    world.prompter.decision = Decision.LATER
    world.active(UUID_B)
    res = world.engine.sync()
    # "Not now" waits for the browser to be closed instead of asking again
    assert res.status is Status.DEFERRED and not res.status.retry
    assert world.proc.calls == []
    assert "tok-A" in world.token_in_store("Default")
    assert world.store.load().holds.get(REF) != UUID_B


def test_prompt_disabled_in_config_skips_asking(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default")
    st = world.store.load()
    st.config["prompt"] = False
    st.config["restore_session"] = False
    world.store.save(st)
    world.proc.running = True
    world.active(UUID_B)
    world.engine.sync()
    assert world.prompter.asked == []
    assert world.proc.calls[1][3] is False


def test_browser_that_will_not_quit_fails_without_touching_data(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.proc.running = True
    world.proc.quit_ok = False
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.FAILED and res.status.retry
    assert "tok-A" in world.token_in_store("Default")
    assert not world.snaps.has("chrome", "Default", UUID_A)


def test_relaunch_failure_is_reported(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default")
    world.proc.running = True

    def boom(*a, **k):
        raise FileNotFoundError("no exe")

    world.proc.launch = boom  # type: ignore[method-assign]
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.FAILED and "could not reopen" in res.message


def test_busy_when_another_sync_holds_the_lock(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default")
    world.active(UUID_B)
    with InstanceLock(world.sd / "sync.lock") as got:
        assert got
        res = world.engine.sync()
    assert res.status is Status.BUSY and res.status.retry
    assert world.engine.sync().status is Status.SWITCHED  # free again


def test_profile_without_directory_is_skipped(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default", "Profile 9")
    world.active(UUID_A)
    assert world.engine.sync().status is Status.UP_TO_DATE


def test_forget_removes_snapshots(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default")
    world.active(UUID_B)
    world.engine.sync()
    assert world.engine.forget(UUID_A) == 1
    assert not world.snaps.has("chrome", "Default", UUID_A)
    assert world.engine.forget(UUID_A) == 0


def test_views_report_holder_saved_and_managed(world: World):
    world.profile("Default", UUID_A)
    world.profile("Profile 1", UUID_B)
    world.manage("Default")
    views = {v.profile: v for v in world.engine.views()}
    assert views["Default"].current == UUID_A and views["Default"].managed
    assert views["Profile 1"].current == UUID_B and not views["Profile 1"].managed
    assert views["Default"].has_extension


# ---------------------------------------------------------------- robustness
def _running_switch(world: World):
    store = world.profile("Default", UUID_A, "tok-A")
    world.manage("Default", holds={"Default": UUID_A})
    world.proc.running = True
    world.active(UUID_B, "b@example.com")
    return store


def test_failure_during_swap_still_reopens_and_saves_state(world: World, monkeypatch):
    _running_switch(world)

    def boom(*a, **k):
        raise PermissionError("locked file")

    monkeypatch.setattr(world.snaps, "save", boom)
    res = world.engine.sync()
    assert res.status is Status.FAILED and "locked file" in res.message
    assert res.status.retry
    assert world.proc.calls[-1][0] == "launch" and world.proc.running  # browser is back
    assert world.store.load().holds[REF] == UUID_A  # nothing claimed that did not happen


def test_failed_restore_rolls_back_the_live_store(world: World, monkeypatch):
    store = _running_switch(world)
    src = make_store(world.root / "scratch", "Default", UUID_B, "tok-B")
    world.snaps.save("chrome", "Default", UUID_B, src)
    import claude_chrome_swap.snapshots as snapmod

    real = snapmod.swap_dir

    def fail_swap(new, dest, old):
        if dest == store:
            raise OSError("cannot rename")
        real(new, dest, old)

    monkeypatch.setattr(snapmod, "swap_dir", fail_swap)
    res = world.engine.sync()
    assert res.status is Status.FAILED
    assert "tok-A" in world.token_in_store("Default")  # the original store is intact
    assert not list(store.parent.glob("*.ccswap-*"))
    assert world.proc.running


def test_relaunch_failure_is_reported_after_a_good_swap(world: World, monkeypatch):
    _running_switch(world)

    def no_launch(*a, **k):
        raise FileNotFoundError("no chrome")

    monkeypatch.setattr(world.proc, "launch", no_launch)
    res = world.engine.sync()
    assert res.status is Status.FAILED and "could not reopen" in res.message
    assert world.store.load().holds[REF] == UUID_B


def test_browser_started_again_before_swap_is_never_touched(world: World, monkeypatch):
    store = _running_switch(world)
    real_quit = world.proc.quit

    def quit_then_user_relaunches(browser, timeout=30.0):
        real_quit(browser, timeout)
        world.proc.running = True  # the user opened it again straight away
        return True

    monkeypatch.setattr(world.proc, "quit", quit_then_user_relaunches)
    res = world.engine.sync()
    assert res.status is Status.BUSY
    assert "tok-A" in world.token_in_store("Default") and store.exists()
    assert not [c for c in world.proc.calls if c[0] == "launch"]


def test_browser_opened_during_the_swap_is_reported(world: World, monkeypatch):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_B)
    real = world.engine.swap_profile

    def swap_then_launch(*a, **k):
        out = real(*a, **k)
        world.proc.running = True  # browser started mid-swap
        return out

    monkeypatch.setattr(world.engine, "swap_profile", swap_then_launch)
    assert world.engine.sync().status is Status.BUSY


def test_locked_store_is_not_swapped(world: World, monkeypatch):
    store = _running_switch(world)
    import claude_chrome_swap.engine as engmod

    monkeypatch.setattr(engmod, "store_in_use", lambda s: True)
    res = world.engine.sync()
    assert res.status is Status.BUSY
    assert "tok-A" in world.token_in_store("Default") and store.exists()
    assert world.proc.running  # reopened


def test_account_change_during_the_prompt_abandons_the_run(world: World, monkeypatch):
    store = _running_switch(world)

    def user_answers_after_claude_moves(email, grace):
        world.active(UUID_C, "c@example.com")
        return Decision.NOW

    monkeypatch.setattr(world.prompter, "confirm", user_answers_after_claude_moves)
    res = world.engine.sync()
    assert res.status is Status.POSTPONED and res.status.retry
    assert world.proc.calls == []  # never quit
    assert store.exists() and "tok-A" in world.token_in_store("Default")


def test_account_change_during_quit_reopens_without_swapping(world: World, monkeypatch):
    _running_switch(world)
    real_quit = world.proc.quit

    def quit_slowly(browser, timeout=30.0):
        ok = real_quit(browser, timeout)
        world.active(UUID_C)
        return ok

    monkeypatch.setattr(world.proc, "quit", quit_slowly)
    res = world.engine.sync()
    assert res.status is Status.POSTPONED
    assert "tok-A" in world.token_in_store("Default")
    assert world.proc.running  # reopened on the unchanged store


def test_explicit_switch_ignores_claude_moving(world: World, monkeypatch):
    _running_switch(world)
    real_quit = world.proc.quit

    def quit_slowly(browser, timeout=30.0):
        ok = real_quit(browser, timeout)
        world.active(UUID_C)
        return ok

    monkeypatch.setattr(world.proc, "quit", quit_slowly)
    assert world.engine.sync(target=(UUID_B, None), force=True).status is Status.SWITCHED


def test_vanished_profile_is_skipped(world: World, monkeypatch):
    world.profile("Default", UUID_A)
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_B)
    import shutil

    real = world.engine._swap_all

    def vanish_first(state, browser, todo, *a):
        shutil.rmtree(browser.profile_path("Default"))
        return real(state, browser, todo, *a)

    monkeypatch.setattr(world.engine, "_swap_all", vanish_first)
    assert world.engine.sync().status is Status.SWITCHED  # nothing to swap, nothing crashed


def test_unreadable_store_never_overwrites_a_good_snapshot(world: World):
    store = world.profile("Default", UUID_B, "tok-B-live", log_key=False)  # no accountUuid known
    world.manage("Default", holds={"Default": UUID_A})
    good = make_store(world.root / "scratch", "Default", UUID_A, "tok-A-good")
    world.snaps.save("chrome", "Default", UUID_A, good)
    world.active(UUID_C)
    assert world.engine.sync().status is Status.SWITCHED
    assert "tok-A-good" in saved_text(world, UUID_A)  # still the good copy
    aside = list((world.sd / "snapshots/chrome/Default").glob("_unlabelled-*"))
    assert aside and "tok-B-live" in b"".join(
        p.read_bytes() for p in aside[0].glob("*.log")
    ).decode("latin1")
    assert not store.exists()


def test_interrupted_save_is_recovered_before_a_sync(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default", holds={"Default": UUID_A})
    good = make_store(world.root / "scratch", "Default", UUID_B, "tok-B-good")
    dest = world.snaps.path_for("chrome", "Default", UUID_B)
    dest.parent.mkdir(parents=True)
    good.rename(dest.with_name(dest.name + ".old"))  # crash left only the .old copy
    world.active(UUID_B)
    world.engine.sync()
    assert "tok-B-good" in world.token_in_store("Default")
    assert not list(dest.parent.glob("*.old"))


# ---------------------------------------------------------------- manual switch
def test_manual_switch_sticks_until_claude_code_changes_account(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_A)
    assert world.engine.sync(target=(UUID_B, "b@example.com"), force=True).status is Status.SWITCHED
    make_store(world.ud, "Default", UUID_B, "tok-B")  # the user signs the extension in as B
    st = world.store.load()
    assert st.manual_target == {"uuid": UUID_B, "email": "b@example.com", "claude": UUID_A}
    # the watcher's next sync (e.g. after a daemon restart) must not revert it
    res = world.engine.sync()
    assert res.status is Status.UP_TO_DATE and res.target == UUID_B
    # Claude Code moves to C: follow it again and forget the manual choice
    world.active(UUID_C, "c@example.com")
    res = world.engine.sync()
    assert res.status is Status.SWITCHED and res.target == UUID_C
    assert world.store.load().manual_target is None


def test_switching_to_claude_codes_own_account_clears_the_manual_choice(world: World):
    world.profile("Default", UUID_A)
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_A)
    world.engine.sync(target=(UUID_B, None), force=True)
    world.engine.sync(target=(UUID_A, None), force=True)
    assert world.store.load().manual_target is None


def test_pause_during_the_prompt_is_kept_and_honoured(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.proc.running = True
    world.active(UUID_B)
    world.prompter.on_confirm = lambda: world.store.update(lambda s: setattr(s, "paused", True))
    res = world.engine.sync()
    assert res.status is Status.PAUSED
    assert world.proc.calls == [] and "tok-A" in world.token_in_store("Default")
    assert world.store.load().paused


def test_changes_made_during_a_sync_survive_its_save(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.proc.running = True
    world.active(UUID_B)

    def user_edits():
        world.store.update(lambda s: s.config.__setitem__("poll_seconds", 9))

    world.prompter.on_confirm = user_edits
    assert world.engine.sync().status is Status.SWITCHED
    st = world.store.load()
    assert st.config["poll_seconds"] == 9 and st.holds[REF] == UUID_B


def test_a_failing_final_save_is_a_failed_result_not_a_raise(world: World, monkeypatch):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.active(UUID_B)
    real = world.store.update

    def boom(change, wait=10.0):
        raise PermissionError("state.json is locked")

    monkeypatch.setattr(world.store, "update", boom)
    res = world.engine.sync()
    monkeypatch.setattr(world.store, "update", real)
    assert res.status is Status.FAILED and res.status.retry
    assert "could not save state" in res.message


def test_describe_os_error_is_short_and_path_free():
    import errno
    import shutil

    from claude_chrome_swap.engine import describe_os_error

    many = shutil.Error(
        [("/home/u/a", "/home/u/b", "[Errno 28] No space left on device: '/home/u/b'")] * 3
    )
    assert describe_os_error(many) == "disk full (3 files)"
    assert describe_os_error(OSError(errno.ENOSPC, "No space left on device")) == "disk full"
    text = describe_os_error(PermissionError(errno.EACCES, "Permission denied", "/home/u/x"))
    assert text == "Permission denied" and "/home" not in text


# ---------------------------------------------------------------- claude.ai web login
def web_db(w: World, key: bytes, profile: str = "Default", network: bool = False):
    from tests.helpers import cookie_row, make_cookie_db

    rel = "Network/Cookies" if network else "Cookies"
    return make_cookie_db(
        w.ud / profile / rel,
        [
            cookie_row(".claude.ai", "sessionKey", key),
            cookie_row("platform.claude.com", "sessionKey", b"console"),
            cookie_row(".google.com", "SID", b"google"),
        ],
    )


def web_keys(db) -> set[bytes]:
    from tests.helpers import cookie_rows

    return {b for h, n, b in cookie_rows(db) if n == "sessionKey" and h == ".claude.ai"}


def test_switch_swaps_the_web_login_with_the_extension_and_roundtrips(world: World):
    world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A", network=True)
    world.manage("Default")
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.SWITCHED
    assert web_keys(db) == set()  # no snapshot for B: the old web login is gone too
    from tests.helpers import cookie_rows

    others = {(h, b) for h, _, b in cookie_rows(db)}
    assert ("platform.claude.com", b"v10console") in others and (
        ".google.com",
        b"v10google",
    ) in others
    # the user signs in as B (extension + web)
    make_store(world.ud, "Default", UUID_B, "tok-B")
    import sqlite3

    from tests.helpers import cookie_row

    c = sqlite3.connect(db)
    c.execute(
        "INSERT INTO cookies VALUES (?,?,?,?,?,?,?,?)",
        cookie_row(".claude.ai", "sessionKey", b"web-B"),
    )
    c.commit()
    c.close()
    world.active(UUID_A)
    res = world.engine.sync()
    assert res.outcomes[REF] == "restored saved sign-in"
    assert web_keys(db) == {b"v10web-A"} and "tok-A" in world.token_in_store("Default")
    world.active(UUID_B)
    world.engine.sync()
    assert web_keys(db) == {b"v10web-B"}
    assert not (world.browser.store_path("Default") / "ccswap-cookies.json").exists()


def test_no_snapshot_clears_web_login_and_store_so_it_cannot_resign_in(world: World):
    store = world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A")
    world.manage("Default")
    world.active(UUID_B)
    world.engine.sync()
    assert not store.exists() and web_keys(db) == set()


def test_old_snapshot_without_cookies_clears_the_web_login(world: World):
    world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A")
    src = make_store(world.root / "scratch", "Default", UUID_B, "tok-B")
    world.snaps.save("chrome", "Default", UUID_B, src)  # saved by an older version: no cookies
    world.manage("Default")
    world.active(UUID_B)
    world.engine.sync()
    assert "tok-B" in world.token_in_store("Default") and web_keys(db) == set()


def test_signed_out_extension_with_a_web_login_is_still_cleared(world: World):
    world.profile("Default", None, "tok-out")
    db = web_db(world, b"web-A")
    world.manage("Default")
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.SWITCHED and web_keys(db) == set()


def test_failed_store_swap_puts_the_web_login_back(world: World, monkeypatch):
    world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A")
    src = make_store(world.root / "scratch", "Default", UUID_B, "tok-B")
    world.snaps.save("chrome", "Default", UUID_B, src)
    world.manage("Default")
    world.active(UUID_B)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(world.snaps, "restore", boom)
    res = world.engine.sync()
    assert res.status.value == "failed"
    assert web_keys(db) == {b"v10web-A"}


def test_profile_without_cookie_db_still_switches_the_extension(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.active(UUID_B)
    assert world.engine.sync().status is Status.SWITCHED


def test_views_report_web_login_and_stale_snapshots(world: World):
    from tests.helpers import cookie_row

    world.profile("Default", UUID_A)
    web_db(world, b"web-A")
    world.manage("Default")
    src = make_store(world.root / "scratch", "Default", UUID_B)
    world.snaps.save("chrome", "Default", UUID_B, src)  # no cookies: stale
    from claude_chrome_swap.cookies import read_claude

    good = read_claude(web_db(world, b"web-C", profile="Scratch"))
    src2 = make_store(world.root / "scratch2", "Default", UUID_C)
    world.snaps.save("chrome", "Default", UUID_C, src2, good)
    (v,) = world.engine.views()
    assert v.web_login == "present" and v.stale == (UUID_B,)
    assert cookie_row  # helper import sanity


def _signed_in_both(world: World):
    """A and B both signed in with saved snapshots; the profile ends on A (store + web-A)."""
    import sqlite3

    from tests.helpers import cookie_row

    world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A")
    world.manage("Default")
    world.active(UUID_B)
    world.engine.sync()
    make_store(world.ud, "Default", UUID_B, "tok-B")
    c = sqlite3.connect(db)
    c.execute(
        "INSERT INTO cookies VALUES (?,?,?,?,?,?,?,?)",
        cookie_row(".claude.ai", "sessionKey", b"web-B"),
    )
    c.commit()
    c.close()
    world.active(UUID_A)
    world.engine.sync()
    assert web_keys(db) == {b"v10web-A"}
    return db


def _saved_keys(world: World, uuid: str) -> set[bytes]:
    cs = world.snaps.cookies_of("chrome", "Default", uuid)
    assert cs is not None
    n, b = cs.columns.index("name"), cs.columns.index("encrypted_value")
    return {r[b] for r in cs.rows if r[n] == "sessionKey"}


def test_crash_between_cookie_and_store_swap_never_poisons_the_snapshot(world: World):
    from claude_chrome_swap.cookies import replace_claude

    db = _signed_in_both(world)
    # simulate a hard kill mid-switch A -> B: B's cookies committed, store still A
    replace_claude(db, world.snaps.cookies_of("chrome", "Default", UUID_B))
    world.engine._journal_set(REF, {"from": UUID_A, "to": UUID_B})
    world.active(UUID_B)
    world.engine.sync()
    assert web_keys(db) == {b"v10web-B"}
    assert _saved_keys(world, UUID_A) == {b"v10web-A"}  # not B's login
    assert world.engine._journal() == {}


def test_crash_then_switching_back_repairs_the_cookies(world: World):
    from claude_chrome_swap.cookies import replace_claude

    db = _signed_in_both(world)
    replace_claude(db, world.snaps.cookies_of("chrome", "Default", UUID_B))
    world.engine._journal_set(REF, {"from": UUID_A, "to": UUID_B})
    world.active(UUID_A)
    world.engine.sync()
    assert web_keys(db) == {b"v10web-A"} and world.engine._journal() == {}


def test_web_login_without_an_extension_store_is_saved_aside(world: World):
    import shutil

    store = world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A")
    world.manage("Default")
    shutil.rmtree(store)
    world.active(UUID_B)
    world.engine.sync()
    assert web_keys(db) == set()
    asides = list((world.snaps.path_for("chrome", "Default", "_").parent).glob("_unlabelled-*"))
    assert len(asides) == 1 and (asides[0] / "ccswap-cookies.json").is_file()


def test_missing_cookie_db_warns_when_saved_cookies_cannot_be_restored(world: World):
    world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A")
    world.manage("Default")
    world.active(UUID_B)
    world.engine.sync()
    make_store(world.ud, "Default", UUID_B, "tok-B")
    world.active(UUID_A)
    world.engine.sync()  # A snapshot (with cookies) restored
    world.active(UUID_B)
    world.engine.sync()
    db.unlink()
    world.active(UUID_A)
    res = world.engine.sync()
    assert "web login was not restored" in res.outcomes[REF]


def test_failed_cookie_replace_leaves_no_interrupted_journal(world: World, monkeypatch):
    world.profile("Default", UUID_A, "tok-A")
    web_db(world, b"web-A")
    world.manage("Default", holds={"Default": UUID_A})
    world.proc.running = True
    world.active(UUID_B)
    import claude_chrome_swap.engine as eng

    def boom(*a, **k):
        raise PermissionError("locked db")

    monkeypatch.setattr(eng, "replace_claude", boom)
    res = world.engine.sync()
    assert res.status is Status.FAILED
    assert world.engine._journal() == {}  # a stale entry would discard live cookies next time


def test_hot_journal_read_is_retried_read_write(world: World, monkeypatch):
    world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A")
    import claude_chrome_swap.engine as eng
    from claude_chrome_swap.cookies import CookieError

    real = eng.read_claude
    modes: list[bool] = []

    def flaky(path, recover=False):
        modes.append(recover)
        if not recover:
            raise CookieError("attempt to write a readonly database")
        return real(path, recover=True)

    monkeypatch.setattr(eng, "read_claude", flaky)
    got = world.engine._read_cookies(db, "Default")
    assert modes == [False, True] and got is not None and len(got)


def test_empty_profile_cookies_do_not_overwrite_a_good_saved_login(world: World):
    world.profile("Default", UUID_A, "tok-A")
    db = web_db(world, b"web-A")
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_B)
    assert world.engine.sync().status is Status.SWITCHED  # saves A with its sessionKey
    # the browser dropped the cookies (could not decrypt, signed out): A is back, cookies empty
    make_store(world.ud, "Default", UUID_A, "tok-A")
    import sqlite3

    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM cookies WHERE host_key LIKE '%claude.ai'")
    conn.commit()
    conn.close()
    world.active(UUID_C)
    world.engine.sync()
    saved = world.snaps.cookies_of("chrome", "Default", UUID_A)
    assert saved is not None and saved.web_login() == "present"


def test_account_without_a_web_login_is_not_saved_as_a_sign_in(world: World):
    """Leaving an account that never signed in must not create a fake 'saved sign-in'."""
    from tests.helpers import cookie_row, make_cookie_db

    world.profile("Default", UUID_A, "tok-A")
    make_cookie_db(world.ud / "Default" / "Cookies", [cookie_row(".google.com", "SID", b"g")])
    world.manage("Default")
    world.active(UUID_B)
    res = world.engine.sync()
    assert res.status is Status.SWITCHED
    assert not world.snaps.has("chrome", "Default", UUID_A)


def test_progress_names_accounts_cswap_knows(world: World, monkeypatch):
    from claude_chrome_swap import engine as engmod
    from claude_chrome_swap.accounts import Account

    monkeypatch.setattr(
        engmod, "load_cswap_accounts", lambda: [Account(UUID_A, "a@example.com", source="cswap")]
    )
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.active(UUID_B, "b@example.com")
    world.engine.sync()
    assert world.store.load().emails[UUID_A] == "a@example.com"


def test_reopen_opens_the_sign_in_page_only_for_an_account_without_a_saved_sign_in(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.proc.running = True
    world.active(UUID_B)
    assert world.engine.sync().status is Status.SWITCHED
    assert world.proc.sign_in == ["Default"]  # B has never signed in here
    make_store(world.ud, "Default", UUID_B, "tok-B")  # the user signs in as B
    world.active(UUID_A)
    world.engine.sync()
    assert world.proc.sign_in == []  # A's sign-in was saved and is restored


def test_sign_in_page_can_be_turned_off(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    st = world.store.load()
    st.config["open_sign_in"] = False
    world.store.save(st)
    world.proc.running = True
    world.active(UUID_B)
    world.engine.sync()
    assert world.proc.calls[-1][0] == "launch" and world.proc.sign_in == []


def test_not_now_switches_quietly_once_the_browser_is_closed(world: World):
    _running_switch(world)
    world.prompter.decision = Decision.LATER
    res = world.engine.sync()
    assert res.status is Status.DEFERRED and not res.status.retry
    assert len(world.prompter.asked) == 1
    # the watcher's follow-up checks never ask again while the browser stays open
    res = world.engine.sync(when_closed=True)
    assert res.status is Status.DEFERRED and len(world.prompter.asked) == 1
    assert world.proc.calls == []
    world.proc.running = False  # the user closes the browser
    res = world.engine.sync(when_closed=True)
    assert res.status is Status.SWITCHED and len(world.prompter.asked) == 1
    assert world.store.load().holds[REF] == UUID_B
