from __future__ import annotations

import errno
import json
import os
import sys
from pathlib import Path

import pytest

from claude_chrome_swap import service
from claude_chrome_swap.engine import Status, SyncResult
from claude_chrome_swap.lock import InstanceLock
from claude_chrome_swap.runner import Result
from claude_chrome_swap.service.linux import LinuxService
from claude_chrome_swap.service.macos import MacService
from claude_chrome_swap.service.windows import WindowsService
from claude_chrome_swap.state import (
    DEFAULT_CONFIG,
    ConfigError,
    State,
    StateBusyError,
    StateStore,
    parse_config_value,
    ref,
    split_ref,
)
from claude_chrome_swap.watcher import Watcher
from tests.conftest import World
from tests.helpers import UUID_A, UUID_B, UUID_C

# ---- watcher


class FakeEngine:
    def __init__(self, statuses=None):
        self.calls = 0
        self.statuses = list(statuses or [])

    def sync(self, target=None, force=False, when_closed=False) -> SyncResult:
        self.calls += 1
        return SyncResult(self.statuses.pop(0) if self.statuses else Status.SWITCHED, "m")


class Feed:
    def __init__(self, *values):
        self.values = list(values)

    def __call__(self):
        v = self.values.pop(0) if len(self.values) > 1 else self.values[0]
        return v, None


def make_watcher(tmp_path: Path, feed, engine=None):
    t = {"now": 0.0}
    w = Watcher(engine or FakeEngine(), StateStore(tmp_path), feed, clock=lambda: t["now"],
                sleep=lambda s: None)  # fmt: skip
    return w, t


def test_debounce_needs_same_account_twice(tmp_path: Path):
    w, _ = make_watcher(tmp_path, Feed(UUID_A, UUID_A))
    assert w.tick() is None
    assert w.engine.calls == 0
    assert w.tick() is not None and w.engine.calls == 1
    assert w.tick() is None and w.engine.calls == 1  # steady: no more syncs


def test_flapping_account_is_ignored(tmp_path: Path):
    w, _ = make_watcher(tmp_path, Feed(UUID_A, UUID_B, UUID_A, UUID_B, UUID_B))
    for _ in range(4):
        assert w.tick() is None  # never two equal reads in a row
    assert w.engine.calls == 0
    w.tick()
    assert w.engine.calls == 1


def test_change_after_steady_state_syncs_once(tmp_path: Path):
    w, _ = make_watcher(tmp_path, Feed(UUID_A, UUID_A, UUID_A, UUID_C, UUID_C, UUID_C))
    for _ in range(6):
        w.tick()
    assert w.engine.calls == 2


def test_blip_back_to_confirmed_account_resets_pending(tmp_path: Path):
    w, _ = make_watcher(tmp_path, Feed(UUID_A, UUID_A, UUID_B, UUID_A, UUID_B, UUID_B))
    for _ in range(4):
        w.tick()
    assert w.engine.calls == 1  # only the initial A
    w.tick()
    w.tick()
    assert w.engine.calls == 2


def test_postponed_retries_after_ten_minutes(tmp_path: Path):
    eng = FakeEngine([Status.POSTPONED, Status.SWITCHED])
    w, t = make_watcher(tmp_path, Feed(UUID_A), eng)
    w.tick()
    w.tick()
    assert eng.calls == 1 and w.retry_at == 600
    t["now"] = 599
    assert w.tick() is None and eng.calls == 1
    t["now"] = 601
    assert w.tick() is not None and eng.calls == 2
    assert w.retry_at is None
    t["now"] = 5000
    assert w.tick() is None and eng.calls == 2


def test_failed_sync_keeps_retrying(tmp_path: Path):
    eng = FakeEngine([Status.FAILED, Status.FAILED, Status.UP_TO_DATE])
    w, t = make_watcher(tmp_path, Feed(UUID_A), eng)
    w.tick()
    w.tick()
    for now in (601, 1202):
        t["now"] = now
        w.tick()
    assert eng.calls == 3 and w.retry_at is None


class ClosingEngine:
    """Answers DEFERRED while the browser is open, then switches once it is closed."""

    def __init__(self):
        self.calls: list[bool] = []
        self.open = True

    def sync(self, target=None, force=False, when_closed=False) -> SyncResult:
        self.calls.append(when_closed)
        if self.open:
            return SyncResult(Status.DEFERRED, "not now")
        return SyncResult(Status.SWITCHED, "m")


def test_not_now_waits_for_the_browser_to_close_without_asking_again(tmp_path: Path):
    eng = ClosingEngine()
    w, t = make_watcher(tmp_path, Feed(UUID_A), eng)
    w.tick()
    w.tick()
    assert eng.calls == [False] and w.retry_at is None  # asked once, no 10-minute retry
    w.tick()
    assert eng.calls == [False]  # the next check is a few seconds away
    for now in (5, 10, 15):
        t["now"] = now
        w.tick()
    assert eng.calls == [False, True, True, True]  # quiet checks only
    eng.open = False
    t["now"] = 20
    res = w.tick()
    assert res is not None and res.status is Status.SWITCHED
    t["now"] = 100
    w.tick()
    assert eng.calls == [False, True, True, True, True]  # done: no more checks


def test_old_state_moves_to_the_auto_switch_defaults(tmp_path: Path):
    store = StateStore(tmp_path)
    old = {"restart_on_timeout": False, "grace_seconds": 20, "prompt": True}
    store.path.write_text(json.dumps({"config": old}))
    cfg = store.load().config
    assert cfg["restart_on_timeout"] is True and cfg["grace_seconds"] == 15
    # a v2 file keeps the user's own choice
    store.path.write_text(json.dumps({"version": 2, "config": old}))
    cfg = store.load().config
    assert cfg["restart_on_timeout"] is False and cfg["grace_seconds"] == 20
    store.save(store.load())
    assert json.loads(store.path.read_text())["version"] == 2


def test_paused_watcher_syncs_once_then_picks_change_up_after_resume(tmp_path: Path):
    eng = FakeEngine([Status.PAUSED, Status.SWITCHED])
    w, _ = make_watcher(tmp_path, Feed(UUID_A), eng)
    w.store.update(lambda st: setattr(st, "paused", True))
    for _ in range(20):
        w.tick()
    assert eng.calls == 1  # no re-debounce and no repeated sync while the pause lasts
    w.store.update(lambda st: setattr(st, "paused", False))
    w.tick()
    assert eng.calls == 2  # the owed sync runs as soon as the pause ends
    for _ in range(5):
        w.tick()
    assert eng.calls == 2


def test_api_key_state_is_a_value_too(tmp_path: Path):
    w, _ = make_watcher(tmp_path, Feed(UUID_A, UUID_A, None, None))
    for _ in range(4):
        w.tick()
    assert w.engine.calls == 2


def test_watcher_end_to_end_with_real_engine(world: World):
    world.profile("Default", UUID_A, "tok-A")
    world.manage("Default")
    world.active(UUID_B)
    w = Watcher(world.engine, world.store, world.reader.read, sleep=lambda s: None)
    w.tick()
    assert "tok-A" in world.token_in_store("Default")  # one read: debounced
    w.tick()
    assert not world.browser.store_path("Default").exists()


def test_watcher_run_loop_and_single_instance(world: World):
    sleeps: list[float] = []
    w = Watcher(FakeEngine(), world.store, Feed(UUID_A), sleep=sleeps.append)
    stop = iter([False, False, True])
    assert w.run(lambda: next(stop)) == 0
    assert sleeps == [3, 3]
    with InstanceLock(world.sd / "watch.lock") as got:
        assert got
        w2 = Watcher(FakeEngine(), world.store, Feed(UUID_A), sleep=lambda s: None)
        assert w2.run(lambda: True) == 0  # a duplicate exits cleanly: no respawn loop


def test_watcher_survives_a_crashing_tick(world: World):
    def bad():
        raise RuntimeError("boom")

    w = Watcher(FakeEngine(), world.store, bad, sleep=lambda s: None)
    stop = iter([False, True])
    assert w.run(lambda: next(stop)) == 0


# ---- lock


def test_lock_excludes_second_holder_and_releases(tmp_path: Path):
    a, b = InstanceLock(tmp_path / "x.lock"), InstanceLock(tmp_path / "x.lock")
    assert a.acquire() and a.acquire()  # re-acquire is fine
    assert b.acquire() is False
    a.release()
    assert b.acquire()
    b.release()


# ---- state


def test_state_roundtrip_and_defaults(tmp_path: Path):
    store = StateStore(tmp_path / "s")
    assert store.load() == State()
    st = State(profiles=["chrome/Default"], holds={"chrome/Default": UUID_A}, paused=True)
    st.config["grace_seconds"] = 5
    store.save(st)
    assert StateStore(tmp_path / "s").load() == st
    assert not list((tmp_path / "s").glob("*.tmp"))
    if sys.platform != "win32":
        assert (os.stat(store.path).st_mode & 0o777) == 0o600
        assert (os.stat(store.dir).st_mode & 0o777) == 0o700


@pytest.mark.parametrize("content", ["", "{bad", "[]", "null", '{"profiles": "x", "config": 5}'])
def test_state_tolerates_corruption(tmp_path: Path, content: str):
    store = StateStore(tmp_path)
    store.path.write_text(content)
    st = store.load()
    assert st.profiles == [] and st.config == DEFAULT_CONFIG


def test_state_ignores_unknown_config_keys(tmp_path: Path):
    store = StateStore(tmp_path)
    store.path.write_text(json.dumps({"config": {"grace_seconds": 9, "evil": 1}}))
    cfg = store.load().config
    assert cfg["grace_seconds"] == 9 and "evil" not in cfg


def test_ref_helpers():
    assert ref("chrome", "Profile 1") == "chrome/Profile 1"
    assert split_ref("chrome/Profile 1") == ("chrome", "Profile 1")
    st = State(profiles=["chrome/Default", "brave/Default", "chrome/Profile 1"])
    assert st.profiles_of("chrome") == ["Default", "Profile 1"]
    assert st.browsers() == ["chrome", "brave"]


@pytest.mark.parametrize(
    ("key", "raw", "value"),
    [("grace_seconds", "30", 30), ("prompt", "off", False), ("prompt", "YES", True),
     ("restore_session", "0", False), ("poll_seconds", "5", 5), ("browser", "brave", "brave"),
     ("browser", " ", "auto")],
)  # fmt: skip
def test_parse_config_value(key: str, raw: str, value: object):
    assert parse_config_value(key, raw) == value


@pytest.mark.parametrize(
    ("key", "raw"),
    [("nope", "1"), ("prompt", "maybe"), ("grace_seconds", "x"), ("grace_seconds", "0")],
)
def test_parse_config_value_rejects(key: str, raw: str):
    with pytest.raises(ConfigError):
        parse_config_value(key, raw)


# ---- service files (content only) and install flows with a fake runner

CMD = ["/opt/py thon/bin/python", "-m", "claude_chrome_swap", "watch"]


def test_linux_unit_content(tmp_path: Path):
    unit = LinuxService(unit_dir=tmp_path).render(CMD, tmp_path)
    assert "ExecStart='/opt/py thon/bin/python' -m claude_chrome_swap watch" in unit
    assert "WantedBy=default.target" in unit and "Restart=on-failure" in unit
    assert unit.startswith("[Unit]")


def test_linux_install_uninstall_status(tmp_path: Path):
    calls: list[list[str]] = []
    svc = LinuxService(lambda c, t: calls.append(c) or Result(0, "active\n", ""), tmp_path)
    msg = svc.install(CMD, tmp_path)
    assert (tmp_path / "claude-chrome-swap.service").exists() and "installed" in msg
    assert ["systemctl", "--user", "enable", "--now", "claude-chrome-swap.service"] in calls
    st = svc.status()
    assert st.installed and st.running
    assert "removed" in svc.uninstall() and not (tmp_path / "claude-chrome-swap.service").exists()
    assert "not installed" in svc.uninstall()


def test_linux_install_failure_raises(tmp_path: Path):
    svc = LinuxService(lambda c, t: Result(1, "", "no bus"), tmp_path)
    with pytest.raises(RuntimeError, match="no bus"):
        svc.install(CMD, tmp_path)
    assert LinuxService(lambda c, t: Result(3, "inactive", ""), tmp_path).status().running is False


def test_macos_plist_content(tmp_path: Path):
    plist = MacService(agents_dir=tmp_path).render(
        ["/usr/bin/py&thon", "-m", "x", "watch"], tmp_path
    )
    assert "<key>RunAtLoad</key>\n  <true/>" in plist
    assert "<key>SuccessfulExit</key>\n    <false/>" in plist
    assert "<string>/usr/bin/py&amp;thon</string>" in plist
    assert "io.github.yaso2go.claude-chrome-swap" in plist
    import plistlib

    parsed = plistlib.loads(plist.encode())
    assert parsed["ProgramArguments"][-1] == "watch"
    assert parsed["KeepAlive"] == {"SuccessfulExit": False}
    env = plistlib.loads(
        MacService(agents_dir=tmp_path)
        .render(CMD, tmp_path, {"CLAUDE_CONFIG_DIR": "/c&d"})
        .encode()
    )
    assert env["EnvironmentVariables"] == {"CLAUDE_CONFIG_DIR": "/c&d"}


@pytest.mark.skipif(sys.platform == "win32", reason="getuid")
def test_macos_install_flow(tmp_path: Path):
    calls: list[list[str]] = []
    svc = MacService(
        lambda c, t: calls.append(c) or Result(0, "state = running", ""), tmp_path / "LA"
    )
    svc.install(CMD, tmp_path / "state")
    assert svc.plist_path.exists()
    assert calls[-1][:2] == ["launchctl", "bootstrap"]
    assert svc.status().running
    svc.uninstall()
    assert not svc.plist_path.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="getuid")
def test_macos_install_waits_for_bootout_and_retries_bootstrap(tmp_path: Path):
    calls: list[list[str]] = []
    state = {"print": 2, "boot": 1}

    def runner(cmd, timeout):
        calls.append(cmd)
        if cmd[1] == "print":
            state["print"] -= 1
            return Result(0 if state["print"] >= 0 else 113, "", "")
        if cmd[1] == "bootstrap":
            state["boot"] -= 1
            return Result(5 if state["boot"] >= 0 else 0, "", "Input/output error")
        return Result(0, "", "")

    svc = MacService(runner, tmp_path / "LA", sleep=lambda s: None)
    svc.install(CMD, tmp_path / "state")
    verbs = [c[1] for c in calls]
    assert verbs == ["bootout", "print", "print", "print", "bootstrap", "bootstrap"]


def test_windows_installed_env_keeps_values_with_spaces(tmp_path: Path):
    env = {"CLAUDE_CONFIG_DIR": "C:\\Users\\Jane Doe\\.claude", "CCSWAP_X": 'a"b'}
    xml_out = WindowsService(user="u").render(CMD, tmp_path, env)
    win = WindowsService(lambda c, t: Result(0, xml_out, ""))
    assert win.installed_env() == env


def test_windows_task_command_and_xml(tmp_path: Path):
    svc = WindowsService()
    argv = [r"C:\Py thon\pythonw.exe", "-m", "claude_chrome_swap", "watch"]
    cmd = svc.create_command(argv, tmp_path)
    assert cmd[:2] == ["schtasks", "/Create"] and "/XML" in cmd
    assert cmd[cmd.index("/TN") + 1] == "ClaudeChromeSwap"
    xml = svc.render(argv, tmp_path)
    for needle in (
        "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
        "<RestartOnFailure>",
        "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>",
        "<LogonTrigger>",
        "<Command>C:\\Py thon\\pythonw.exe</Command>",
        "<Arguments>-m claude_chrome_swap watch</Arguments>",
    ):
        assert needle in xml
    import xml.dom.minidom as md

    md.parseString(xml.split("?>", 1)[1])  # well-formed


RUNNING_CSV = '"PC","\\ClaudeChromeSwap","N/A","En cours","Interactif","1/1/2026","267009","me"\n'
IDLE_CSV = '"PC","\\ClaudeChromeSwap","N/A","Prête","Interactif","1/1/2026","0","me"\n'


def test_windows_task_xml_has_user_and_env_arguments():
    svc = WindowsService(user="PC\\me")
    xml = svc.render(CMD, Path("."), {"CLAUDE_CONFIG_DIR": "C:\\cfg"})
    assert xml.count("<UserId>PC\\me</UserId>") == 2
    assert "--env=CLAUDE_CONFIG_DIR=C:\\cfg" in xml
    import xml.dom.minidom as md

    md.parseString(xml.replace('encoding="UTF-16"', ""))


def test_windows_install_status_uninstall(tmp_path: Path):
    calls: list[list[str]] = []
    svc = WindowsService(lambda c, t: calls.append(c) or Result(0, RUNNING_CSV, ""), user="PC\\me")
    svc.install(CMD, tmp_path)
    assert calls[-1][:2] == ["schtasks", "/Run"]
    assert "/XML" in calls[0] and not (tmp_path / "task.xml").exists()  # temp file removed
    assert svc.status().running
    idle = WindowsService(lambda c, t: Result(0, IDLE_CSV, ""))
    assert idle.status().installed and not idle.status().running  # localized text is ignored
    assert "removed" in svc.uninstall()
    missing = WindowsService(lambda c, t: Result(1, "", "not found"))
    assert missing.status().installed is False
    with pytest.raises(RuntimeError):
        missing.install(CMD, tmp_path)


def test_get_backend_per_os():
    assert isinstance(service.get_backend("linux"), LinuxService)
    assert isinstance(service.get_backend("macos"), MacService)
    assert isinstance(service.get_backend("windows"), WindowsService)


def test_watch_command_uses_this_interpreter():
    cmd = service.watch_command()
    assert cmd[0] == sys.executable and cmd[1:] == ["-m", "claude_chrome_swap", "watch"]


def test_linux_unit_escapes_specifiers_and_does_not_respawn_on_lock_contention(tmp_path: Path):
    unit = LinuxService(unit_dir=tmp_path).render(["/opt/100%/py", "-c", "$HOME"], tmp_path)
    assert "/opt/100%%/py" in unit and "$$HOME" in unit
    assert "RestartPreventExitStatus" not in unit and "Restart=on-failure" in unit
    assert "PartOf=graphical-session.target" in unit


def test_linux_install_imports_the_display_environment(tmp_path: Path):
    calls: list[list[str]] = []
    LinuxService(lambda c, t: calls.append(c) or Result(0, "", ""), tmp_path).install(CMD, tmp_path)
    assert calls[0][:3] == ["systemctl", "--user", "import-environment"]
    assert "DISPLAY" in calls[0] and "WAYLAND_DISPLAY" in calls[0]


def test_corrupt_state_is_kept_as_a_backup(tmp_path: Path):
    store = StateStore(tmp_path / "s")
    st = State(profiles=["chrome/Default"], initialized=True)
    store.save(st)
    store.path.write_text("{ not json")
    assert store.load() == State()
    assert store.bad_path.read_text() == "{ not json"
    assert not store.path.exists()
    store.path.write_text("[1, 2]")  # valid JSON of the wrong shape counts as corrupt too
    assert store.load() == State() and store.bad_path.read_text() == "[1, 2]"


def test_manual_target_round_trips(tmp_path: Path):
    store = StateStore(tmp_path / "s")
    st = State(manual_target={"uuid": "u", "email": "you@example.com", "claude": None})
    store.save(st)
    assert store.load().manual_target == st.manual_target


def test_trim_file_keeps_the_tail(tmp_path: Path):
    from claude_chrome_swap.log import trim_file

    f = tmp_path / "launchd.log"
    f.write_text("small\n")
    assert trim_file(f) is False
    f.write_text("".join(f"line {i}\n" for i in range(100_000)))
    assert trim_file(f, keep_bytes=1000, max_bytes=5000) is True
    text = f.read_text()
    assert len(text) <= 1000 and text.endswith("line 99999\n") and text.startswith("line ")


def test_watcher_runs_housekeeping(tmp_path: Path):
    ran: list[int] = []
    w = Watcher(
        None, StateStore(tmp_path), lambda: (None, None), housekeeping=lambda: ran.append(1)
    )
    w.tick = lambda: None  # type: ignore[method-assign]
    n = {"i": 0}

    def stop() -> bool:
        n["i"] += 1
        return n["i"] > 3

    w.sleep = lambda s: None
    assert w.run(stop) == 0 and ran == [1]  # once per hour, not once per tick


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fcntl lock")
def test_store_in_use_sees_a_lock_held_by_another_process(tmp_path: Path):
    import subprocess
    import textwrap

    from claude_chrome_swap.lock import store_in_use

    store = tmp_path / "ext"
    store.mkdir()
    assert store_in_use(store) is False  # no LOCK file
    (store / "LOCK").write_text("")
    assert store_in_use(store) is False
    holder = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(f"""
            import fcntl, sys, time
            fh = open({str(store / "LOCK")!r}, "r+b")
            fcntl.lockf(fh.fileno(), fcntl.LOCK_EX)
            print("ready", flush=True)
            time.sleep(30)
        """)],
        stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "ready"
        assert store_in_use(store) is True
    finally:
        holder.kill()
        holder.wait()
    assert store_in_use(store) is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fcntl lock")
def test_a_lock_that_fails_to_probe_is_unknown_and_in_use(tmp_path: Path, monkeypatch):
    from claude_chrome_swap import lock

    (tmp_path / "LOCK").write_text("")

    def no_locks(*_):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(lock.fcntl, "lockf", no_locks)
    assert lock.lock_state(tmp_path) is lock.LockState.UNKNOWN
    assert lock.store_in_use(tmp_path) is True


def test_linux_unit_carries_the_environment_and_follows_xdg(tmp_path: Path, monkeypatch):
    unit = LinuxService(unit_dir=tmp_path).render(
        CMD, tmp_path, {"CLAUDE_CONFIG_DIR": "/home/u/my claude", "CCSWAP_X": '5%"'}
    )
    assert 'Environment="CLAUDE_CONFIG_DIR=/home/u/my claude"' in unit
    assert 'Environment="CCSWAP_X=5%%\\""' in unit
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert LinuxService().unit_dir == tmp_path / "xdg" / "systemd" / "user"


def test_service_env_keeps_only_what_selects_the_config():
    env = {"CLAUDE_CONFIG_DIR": "/c", "XDG_DATA_HOME": "/d", "CCSWAP_STATE_DIR": "/s",
           "HOME": "/h", "PATH": "/bin", "XDG_CONFIG_HOME": ""}  # fmt: skip
    assert service.service_env(env) == {
        "CCSWAP_STATE_DIR": "/s", "CLAUDE_CONFIG_DIR": "/c", "XDG_DATA_HOME": "/d",
    }  # fmt: skip
    assert service.env_allowed("CLAUDE_CONFIG_DIR") and not service.env_allowed("PATH")


def test_cli_apply_service_env(monkeypatch):
    from claude_chrome_swap import cli

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("PATH_X", raising=False)
    cli._apply_service_env(["CLAUDE_CONFIG_DIR=/zz", "PATH=/evil", "junk"])
    assert os.environ["CLAUDE_CONFIG_DIR"] == "/zz" and os.environ["PATH"] != "/evil"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")


def test_state_update_merges_under_a_lock(tmp_path: Path):
    store = StateStore(tmp_path / "s")
    store.save(State(profiles=["chrome/Default"], initialized=True))
    store.update(lambda st: setattr(st, "paused", True))
    store.update(lambda st: st.config.__setitem__("grace_seconds", 5))
    st = store.load()
    assert st.paused and st.config["grace_seconds"] == 5 and st.profiles == ["chrome/Default"]
    holder = InstanceLock(store.dir / "state.lock")
    assert holder.acquire()
    try:
        with pytest.raises(StateBusyError):
            store.update(lambda s: None, wait=0.1)
    finally:
        holder.release()


def test_merge_engine_fields_keeps_user_changes():
    fresh = State(profiles=["chrome/A"], initialized=True, paused=True)
    fresh.config["grace_seconds"] = 3
    mine = State(profiles=["chrome/A", "chrome/B"], initialized=True)
    mine.holds.update({"chrome/A": "u1", "chrome/B": "u1"})
    mine.emails["u1"] = "a@example.com"
    fresh.merge_engine_fields(mine)
    assert fresh.paused and fresh.config["grace_seconds"] == 3
    assert fresh.profiles == ["chrome/A"]  # B was removed meanwhile
    assert fresh.holds == {"chrome/A": "u1"} and fresh.emails == {"u1": "a@example.com"}


def test_a_sync_that_raises_is_retried(tmp_path: Path):
    class Flaky(FakeEngine):
        def sync(self, target=None, force=False, when_closed=False):
            self.calls += 1
            if self.calls == 1:
                raise OSError("disk went away")
            return SyncResult(Status.SWITCHED, "ok")

    w, t = make_watcher(tmp_path, Feed(UUID_A), Flaky())
    w.tick()
    res = w.tick()
    assert res is not None and res.status is Status.FAILED and w.retry_at is not None
    t["now"] = w.retry_seconds + 1
    res = w.tick()
    assert res is not None and res.status is Status.SWITCHED and w.engine.calls == 2
    assert w.retry_at is None


def test_installed_env_round_trips_and_doctor_sees_drift(tmp_path: Path):
    env = {"CLAUDE_CONFIG_DIR": "/home/u/my claude", "CCSWAP_X": '5%"'}
    svc = LinuxService(unit_dir=tmp_path)
    assert svc.installed_env() is None
    svc.unit_path.write_text(svc.render(CMD, tmp_path, env))
    assert svc.installed_env() == env
    mac = MacService(agents_dir=tmp_path)
    mac.plist_path.write_text(mac.render(CMD, tmp_path, env))
    assert mac.installed_env() == env
    xml_out = WindowsService(user="u").render(CMD, tmp_path, {"CLAUDE_CONFIG_DIR": "C:\\cfg"})
    win = WindowsService(lambda c, t: Result(0, xml_out, ""))
    assert win.installed_env() == {"CLAUDE_CONFIG_DIR": "C:\\cfg"}


def test_doctor_warns_when_the_service_environment_differs(world: World, monkeypatch, tmp_path):
    from claude_chrome_swap import report
    from claude_chrome_swap.service.base import ServiceStatus

    class Backend:
        name = "x"

        def status(self):
            return ServiceStatus(True, True, "active")

        def installed_env(self):
            return {}

    app = type("A", (), {})()
    app.os_name, app.env = "linux", {"CLAUDE_CONFIG_DIR": "/c"}
    monkeypatch.setattr(report, "get_backend", lambda os_name: Backend())
    msg = report.service_env_drift(app)
    assert msg and "service install" in msg
    app.env = {}
    assert report.service_env_drift(app) is None
