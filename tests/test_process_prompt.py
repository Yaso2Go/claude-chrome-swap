from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from claude_chrome_swap.browsers import SPEC_BY_ID, Browser
from claude_chrome_swap.process import (
    SIGN_IN_URL,
    SystemController,
    match_main_process,
    parse_singleton_lock,
)
from claude_chrome_swap.prompt import (
    Decision,
    NoPrompter,
    SystemPrompter,
    decide_notify_send,
    decide_osascript,
    decide_powershell,
    decide_zenity,
    notify_send_command,
    osascript_command,
    powershell_command,
    zenity_command,
)
from claude_chrome_swap.runner import Result, run


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def browser(tmp_path: Path, spec: str = "chrome") -> Browser:
    return Browser(SPEC_BY_ID[spec], tmp_path)


# ---- detection


def test_parse_singleton_lock():
    assert parse_singleton_lock("my-host-4321") == 4321
    assert parse_singleton_lock("host-name-with-dashes-77") == 77
    assert parse_singleton_lock("garbage") is None
    assert parse_singleton_lock("host-xyz") is None


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_linux_main_pid_from_singleton_lock(tmp_path: Path):
    b = browser(tmp_path)
    ctl = SystemController("linux", {}, hostname=lambda: "host", inspect=_inspect({}))
    assert ctl.main_pid(b) is None  # no lock
    lock = tmp_path / "SingletonLock"
    lock.symlink_to("host-4242")
    assert ctl.main_pid(b) is None  # the pid is not alive
    ctl = SystemController("linux", {}, hostname=lambda: "host", inspect=_inspect({4242: CHROME}))
    assert ctl.main_pid(b) == 4242
    lock.unlink()
    lock.symlink_to("host-2147483000")  # stale lock: no such process
    assert ctl.main_pid(b) is None


CHROME = {"name": "chrome", "exe": "/opt/google/chrome/chrome", "cmdline": ["/opt/x/chrome"]}


def _inspect(table):
    return lambda pid: {"pid": pid, **table[pid]} if pid in table else None


def test_linux_never_signals_a_reused_or_foreign_pid(tmp_path: Path):
    b = browser(tmp_path)
    lock = tmp_path / "SingletonLock"
    lock.symlink_to("host-4242")
    other = {"name": "postgres", "exe": "/usr/bin/postgres", "cmdline": ["postgres"]}
    helper = {"name": "chrome", "exe": "/opt/chrome", "cmdline": ["chrome", "--type=gpu-process"]}
    for proc in (other, helper):
        ctl = SystemController("linux", {}, hostname=lambda: "host", inspect=_inspect({4242: proc}))
        assert ctl.main_pid(b) is None
    ctl = SystemController(
        "linux", {}, hostname=lambda: "elsewhere", inspect=_inspect({4242: CHROME})
    )
    assert ctl.main_pid(b) is None  # lock written on another machine
    killed: list[int] = []
    ctl = SystemController(
        "linux", {}, hostname=lambda: "host", inspect=_inspect({4242: other}),
        sleep=lambda s: None,
    )  # fmt: skip
    assert ctl.quit(b) is True and killed == []  # nothing to quit, nothing signalled


def test_inspect_pid_real_process():
    from claude_chrome_swap.process import inspect_pid

    info = inspect_pid(os.getpid())
    assert info is not None and info["pid"] == os.getpid()
    assert inspect_pid(2147483000) is None


def test_parse_user_data_dir_both_forms():
    from claude_chrome_swap.process import parse_user_data_dir

    assert parse_user_data_dir(["c", "--user-data-dir=C:\\a"]) == "C:\\a"
    assert parse_user_data_dir(["c", "--user-data-dir", "C:\\b"]) == "C:\\b"
    assert parse_user_data_dir(["c", "--user-data-dir"]) is None
    assert parse_user_data_dir(["c"]) is None


def test_windows_matches_space_separated_user_data_dir(tmp_path: Path):
    b = browser(tmp_path / "A")
    default = tmp_path / "Other"
    procs = [
        {
            "pid": 7,
            "name": "chrome.exe",
            "cmdline": ["chrome.exe", "--user-data-dir", str(b.user_data_dir)],
        }
    ]
    assert match_main_process(procs, b, default) == 7
    procs = [
        {
            "pid": 8,
            "name": "chrome.exe",
            "cmdline": ["chrome.exe", "--user-data-dir", str(tmp_path / "Z")],
        }
    ]
    assert match_main_process(procs, b, tmp_path / "A") is None


class _Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def _win(procs_at, tmp_path, runner, terminate=None):
    clk = _Clock()
    return SystemController(
        "windows", {"LOCALAPPDATA": str(tmp_path)}, runner=runner, sleep=clk.sleep,
        clock=clk.now, list_procs=lambda: procs_at(clk), terminate=terminate or (lambda pid: None),
    ), clk  # fmt: skip


def test_windows_quit_escalates_for_background_only_process(tmp_path: Path):
    b = Browser(SPEC_BY_ID["chrome"], tmp_path / "Google/Chrome/User Data")
    state = {"alive": True}
    calls: list[list[str]] = []

    def procs(_clk):
        return (
            [{"pid": 9, "name": "chrome.exe", "cmdline": ["chrome.exe"]}] if state["alive"] else []
        )

    def runner(cmd, timeout):
        calls.append(cmd)
        return Result(0, "", "")

    ctl, _ = _win(procs, tmp_path, runner, terminate=lambda pid: state.update(alive=False))
    assert ctl.quit(b, timeout=20) is True
    assert calls[0] == ["taskkill", "/PID", "9"]
    assert calls[1] == ["taskkill", "/PID", "9", "/T"]
    assert not any("/F" in c for c in calls)


def test_windows_quit_waits_for_helper_processes(tmp_path: Path):
    b = Browser(SPEC_BY_ID["chrome"], tmp_path / "Google/Chrome/User Data")

    def procs(clk):
        main = [{"pid": 9, "name": "chrome.exe", "cmdline": ["chrome.exe"]}] if clk.t < 1 else []
        helper = [{"pid": 10, "name": "chrome.exe", "cmdline": ["chrome.exe", "--type=utility"]}]
        return main + (helper if clk.t < 6 else [])

    ctl, clk = _win(procs, tmp_path, lambda c, t: Result(0, "", ""))
    assert ctl.quit(b, timeout=30) is True
    assert clk.t >= 6  # kept waiting for the helper that still holds the LevelDB lock
    ctl, clk = _win(
        lambda c: [{"pid": 10, "name": "chrome.exe", "cmdline": ["chrome.exe", "--type=gpu"]}],
        tmp_path,
        lambda c, t: Result(0, "", ""),
    )
    assert ctl.quit(b, timeout=4) is False


def test_windows_main_process_matching(tmp_path: Path):
    b = browser(tmp_path / "User Data")
    default = tmp_path / "User Data"
    procs = [
        {"pid": 1, "name": "chrome.exe", "cmdline": ["chrome.exe", "--type=renderer"]},
        {"pid": 2, "name": "notepad.exe", "cmdline": ["notepad.exe"]},
        {"pid": 3, "name": "chrome.exe", "cmdline": ["chrome.exe", "--user-data-dir=C:\\other"]},
        {"pid": 4, "name": "Chrome.EXE", "cmdline": ["chrome.exe"]},
        {"pid": 5, "name": "chrome.exe", "cmdline": None},
    ]
    assert match_main_process(procs, b, default) == 4
    assert match_main_process(procs, b, None) is None  # bare chrome.exe needs the default dir
    explicit = [{"pid": 9, "name": "chrome.exe", "cmdline": [f"--user-data-dir={default}"]}]
    assert match_main_process(explicit, b, None) == 9
    edge = Browser(SPEC_BY_ID["edge"], default)
    assert match_main_process(procs, edge, default) is None  # wants msedge.exe


# ---- quitting


def test_quit_linux_sends_sigterm_and_waits(tmp_path: Path):
    clock = Clock()
    pids = iter([123, 123, None])
    killed: list[int] = []

    class Ctl(SystemController):
        def main_pid(self, browser):
            return next(pids)

        @staticmethod
        def _terminate(pid: int) -> None:
            killed.append(pid)

    ctl = Ctl("linux", {}, sleep=clock.sleep, clock=clock.now)
    assert ctl.quit(browser(tmp_path), timeout=5)
    assert killed == [123]


def test_quit_times_out(tmp_path: Path):
    clock = Clock()

    class Ctl(SystemController):
        def main_pid(self, browser):
            return 7

        @staticmethod
        def _terminate(pid: int) -> None:
            pass

    ctl = Ctl("linux", {}, sleep=clock.sleep, clock=clock.now)
    assert ctl.quit(browser(tmp_path), timeout=2) is False
    assert clock.t >= 2


def test_quit_when_not_running_is_a_noop(tmp_path: Path):
    calls: list = []

    class Ctl(SystemController):
        def main_pid(self, browser):
            return None

    ctl = Ctl("windows", {}, runner=lambda c, t: calls.append(c) or Result(0, "", ""))
    assert ctl.quit(browser(tmp_path)) is True and calls == []


def test_quit_windows_uses_taskkill_without_force(tmp_path: Path):
    calls: list = []
    pids = iter([55, None])

    class Ctl(SystemController):
        def main_pid(self, browser):
            return next(pids)

    clock = Clock()
    ctl = Ctl("windows", {}, runner=lambda c, t: calls.append(c) or Result(0, "", ""),
              sleep=clock.sleep, clock=clock.now)  # fmt: skip
    assert ctl.quit(browser(tmp_path), timeout=5)
    assert calls == [["taskkill", "/PID", "55"]]
    assert "/F" not in calls[0]


def test_quit_macos_uses_osascript_then_falls_back_to_sigterm(tmp_path: Path):
    calls: list = []
    killed: list = []

    class Ctl(SystemController):
        def __init__(self, *a, rc: int, **k):
            super().__init__(*a, **k)
            self.seq = iter([9, None])

        def main_pid(self, browser):
            return next(self.seq)

        @staticmethod
        def _terminate(pid: int) -> None:
            killed.append(pid)

    clock = Clock()
    ok = Ctl("macos", {}, rc=0, runner=lambda c, t: calls.append(c) or Result(0, "", ""),
             sleep=clock.sleep, clock=clock.now)  # fmt: skip
    assert ok.quit(browser(tmp_path, "brave"), timeout=5)
    assert calls == [["osascript", "-e", 'quit app "Brave Browser"']] and killed == []
    bad = Ctl("macos", {}, rc=1, runner=lambda c, t: Result(1, "", "boom"),
              sleep=clock.sleep, clock=clock.now)  # fmt: skip
    assert bad.quit(browser(tmp_path), timeout=5)
    assert killed == [9]


# ---- launching


def test_launch_first_profile_then_the_rest(tmp_path: Path):
    spawned: list = []
    clock = Clock()
    env = {"CCSWAP_BROWSER_BIN": "/bin/chrome"}
    ctl = SystemController("linux", env, spawner=spawned.append, sleep=clock.sleep, clock=clock.now)
    ctl.launch(browser(tmp_path), ["Default", "Profile 1"])
    assert [c[-2] for c in spawned] == [
        "--profile-directory=Default",
        "--profile-directory=Profile 1",
    ]
    assert all(c[-1] == "--restore-last-session" for c in spawned)
    assert clock.t == 2  # short wait after the first launch


def test_launch_without_executable_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    ctl = SystemController("linux", {})
    with pytest.raises(FileNotFoundError):
        ctl.launch(browser(tmp_path), ["Default"])


def test_launch_macos_falls_back_to_open(tmp_path: Path):
    spawned: list = []
    ctl = SystemController("macos", {}, spawner=spawned.append)
    ctl.launch(browser(tmp_path), ["Default"])
    assert spawned[0][:3] == ["open", "-a", "Google Chrome"]


# ---- prompts


def test_prompt_command_builders():
    n = notify_send_command("T", "B", 20)
    assert n[:2] == ["notify-send", "-u"] and "20000" in n and "now=Restart now" in n
    assert zenity_command("T", "B", 20)[:2] == ["zenity", "--question"]
    o = osascript_command("T", 'say "hi"', 20)
    assert o[:2] == ["osascript", "-e"] and "giving up after 20" in o[2] and '\\"hi\\"' in o[2]
    p = powershell_command("T", "it's", 20)
    assert p[0] == "powershell" and "Popup('it''s', 20, 'T', 4)" in p[-1]


def test_decisions():
    assert decide_notify_send(Result(0, "later\n", "")) is Decision.LATER
    assert decide_notify_send(Result(0, "now\n", "")) is Decision.NOW
    assert decide_notify_send(Result(0, "", "")) is Decision.LATER  # dismissed early
    assert decide_notify_send(Result(0, "", ""), True) is Decision.NOW  # timeout = switch
    assert decide_notify_send(Result(0, "", ""), True, False) is Decision.LATER  # opt-out
    assert decide_notify_send(Result(0, "", ""), False, True) is Decision.LATER  # dismissed
    assert decide_notify_send(Result(1, "now\n", "boom")) is Decision.LATER  # tool failure
    # GNOME never expires a critical toast: our own timeout is the unanswered case
    assert decide_notify_send(Result(124, "", "")) is Decision.NOW
    assert decide_notify_send(Result(124, "", ""), False, False) is Decision.LATER
    assert decide_zenity(Result(1, "", "")) is Decision.LATER
    assert decide_zenity(Result(0, "", "")) is Decision.NOW
    assert decide_zenity(Result(5, "", "")) is Decision.NOW  # timeout = switch by default
    assert decide_zenity(Result(5, "", ""), False) is Decision.LATER  # opt-out
    assert decide_zenity(Result(124, "", "")) is Decision.LATER
    assert decide_zenity(Result(255, "", "")) is Decision.LATER
    assert (
        decide_osascript(Result(0, "button returned:Not now, gave up:false", "")) is Decision.LATER
    )
    assert (
        decide_osascript(Result(0, "button returned:Restart now, gave up:false", ""))
        is Decision.NOW
    )
    assert decide_osascript(Result(0, "button returned:, gave up:true", "")) is Decision.NOW
    assert (
        decide_osascript(Result(0, "button returned:, gave up:true", ""), False) is Decision.LATER
    )
    assert decide_osascript(Result(1, "", "User canceled. (-128)")) is Decision.LATER
    assert decide_powershell(Result(0, "7\r\n", "")) is Decision.LATER
    assert decide_powershell(Result(0, "6\r\n", "")) is Decision.NOW
    assert decide_powershell(Result(0, "-1\r\n", "")) is Decision.NOW  # timeout = switch
    assert decide_powershell(Result(0, "-1\r\n", ""), False) is Decision.LATER
    assert decide_powershell(Result(1, "6", "failed")) is Decision.LATER  # tool failure
    assert decide_powershell(Result(0, "", "")) is Decision.LATER
    assert decide_powershell(Result(124, "", "")) is Decision.LATER
    assert decide_osascript(Result(124, "gave up:true", "")) is Decision.LATER


def test_system_prompter_per_os():
    seen: list = []

    def runner(out: str):
        def _r(cmd, timeout):
            seen.append((cmd[0], timeout))
            return Result(0, out, "")

        return _r

    def which_all(name):
        return f"/usr/bin/{name}"

    assert SystemPrompter("macos", {}, runner("button returned:Not now, gave up:false")
                          ).confirm("a@example.com", 20) is Decision.LATER  # fmt: skip
    assert SystemPrompter("windows", {}, runner("7")).confirm(None, 20) is Decision.LATER
    linux = SystemPrompter("linux", {"DBUS_SESSION_BUS_ADDRESS": "x"}, runner("later"), which_all)
    assert linux.confirm("a@example.com", 20) is Decision.LATER
    assert seen == [("osascript", 30), ("powershell", 30), ("notify-send", 22)]


def test_linux_prompter_fallbacks():
    zen = SystemPrompter(
        "linux", {"DISPLAY": ":0"}, lambda c, t: Result(1, "", ""),
        lambda n: "/usr/bin/zenity" if n == "zenity" else None,
    )  # fmt: skip
    assert zen.confirm("a@example.com", 5) is Decision.LATER
    none = SystemPrompter(
        "linux", {"DISPLAY": ":0"}, lambda c, t: Result(0, "", ""), lambda n: None
    )
    assert none.confirm("a@example.com", 5) is Decision.NOW  # no tool: no prompt
    headless = SystemPrompter("linux", {}, lambda c, t: Result(0, "later", ""), lambda n: "/x")
    assert headless.confirm("a@example.com", 5) is Decision.LATER  # never restart unasked
    assert "no display" in (headless.problem() or "")


def test_headless_service_imports_the_session_environment(monkeypatch: pytest.MonkeyPatch):
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
        monkeypatch.delenv(k, raising=False)
    seen: list[list[str]] = []

    def runner(cmd, timeout):
        seen.append(cmd)
        return Result(0, "DISPLAY=:7\nOTHER=x\n", "")

    p = SystemPrompter("linux", os.environ, runner, lambda n: f"/usr/bin/{n}")
    assert p.problem() is None
    assert seen[0][:3] == ["systemctl", "--user", "show-environment"]
    assert os.environ["DISPLAY"] == ":7" and "OTHER" not in os.environ


def test_no_prompter_always_restarts():
    assert NoPrompter().confirm("x", 1) is Decision.NOW


def test_runner_handles_missing_program_and_timeout(tmp_path: Path):
    assert run(["definitely-not-a-program-xyz"]).code == 127
    assert run([sys.executable, "-c", "print('hi')"]).out.strip() == "hi"
    assert run([sys.executable, "-c", "import time; time.sleep(5)"], 0.2).code == 124


def test_launch_macos_fallback_keeps_the_profile_flags(tmp_path: Path):
    spawned: list = []
    ctl = SystemController("macos", {}, spawner=spawned.append)
    ctl.launch(browser(tmp_path / "custom"), ["Profile 1"], restore_session=True)
    assert spawned[0] == [
        "open", "-a", "Google Chrome", "--args",
        f"--user-data-dir={tmp_path / 'custom'}", "--profile-directory=Profile 1",
        "--restore-last-session",
    ]  # fmt: skip


def test_find_executable_macos_checks_user_applications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import claude_chrome_swap.browsers as browsers_mod
    from claude_chrome_swap.browsers import find_executable
    from tests.helpers import set_home

    set_home(monkeypatch, tmp_path)
    # a CI runner may have Chrome in /Applications: look only at the user's folder here
    monkeypatch.setattr(browsers_mod, "MAC_SYSTEM_APPS", tmp_path / "no-system-apps")
    exe = tmp_path / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    assert find_executable(browser(tmp_path), "macos", {}) == str(exe)


def test_confirm_never_restarts_on_tool_failure_or_dismissal(tmp_path: Path):
    def runner(res):
        return lambda cmd, timeout: res

    def prompter(os_name, res, which=lambda n: "/x"):
        return SystemPrompter(os_name, {"DISPLAY": ":0"}, runner(res), which)

    assert prompter("linux", Result(0, "", "")).confirm("a", 5) is Decision.LATER  # dismissed
    assert prompter("linux", Result(0, "now\n", "")).confirm("a", 5) is Decision.NOW
    assert prompter("macos", Result(1, "", "boom")).confirm("a", 5) is Decision.LATER
    assert prompter("windows", Result(1, "", "boom")).confirm("a", 5) is Decision.LATER
    # notify-send cannot do actions: zenity answers instead
    seen: list[str] = []

    def r(cmd, timeout):
        seen.append(cmd[0])
        return Result(1, "", "unknown option") if cmd[0] == "notify-send" else Result(0, "", "")

    assert (
        SystemPrompter("linux", {"DISPLAY": ":0"}, r, lambda n: "/x").confirm("a", 5)
        is Decision.NOW
    )
    assert seen == ["notify-send", "zenity"]
    # notify-send broken and nothing else to ask with: wait rather than restart blind
    only_ns = lambda n: "/x" if n == "notify-send" else None  # noqa: E731
    res = SystemPrompter("linux", {"DISPLAY": ":0"}, runner(Result(1, "", "")), only_ns).confirm(
        "a", 5
    )
    assert res is Decision.LATER
    # no prompt tool at all: restart as before
    assert (
        SystemPrompter(
            "linux", {"DISPLAY": ":0"}, runner(Result(0, "", "")), lambda n: None
        ).confirm("a", 5)
        is Decision.NOW
    )


def test_windows_default_dir_match_needs_the_right_install():
    """Beta/Dev/Canary/Chromium are all chrome.exe: a bare process only matches its own."""
    from claude_chrome_swap.browsers import SPECS

    stable = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    procs = [{"pid": 11, "name": "chrome.exe", "exe": stable, "cmdline": ["chrome.exe"]}]
    root = Path("/ud")  # every Browser's default dir equals its own user_data_dir
    got = {
        s.id: match_main_process(procs, Browser(s, root), root)
        for s in SPECS
        if s.win_exe == "chrome.exe"
    }
    assert got == {
        "chrome": 11, "chrome-beta": None, "chrome-dev": None, "chrome-canary": None,
        "chromium": None,
    }  # fmt: skip
    beta = r"C:\Users\u\AppData\Local\Google\Chrome Beta\Application\chrome.exe"
    procs = [{"pid": 12, "name": "chrome.exe", "exe": beta, "cmdline": ["chrome.exe"]}]
    assert match_main_process(procs, Browser(SPEC_BY_ID["chrome-beta"], root), root) == 12
    assert match_main_process(procs, Browser(SPEC_BY_ID["chrome"], root), root) is None
    custom = [{"pid": 13, "name": "chrome.exe", "exe": r"D:\Tools\chrome.exe", "cmdline": []}]
    assert match_main_process(custom, Browser(SPEC_BY_ID["chrome"], root), root) == 13


def test_prompt_message_matches_the_timeout_rule():
    from claude_chrome_swap.prompt import message

    auto = message("a@example.com", 15)[1]
    assert "restarts in 15s" in auto and "the next time you close the browser" in auto
    ask = message("a@example.com", 15, False)[1]
    assert "Restart your browser now" in ask and "the next time you close" in ask


def test_prompter_reports_a_toast_without_actions(monkeypatch):
    from claude_chrome_swap.prompt import SystemPrompter

    env = {"DISPLAY": ":0"}
    which = lambda n: "/bin/notify-send" if n == "notify-send" else None  # noqa: E731
    bad = SystemPrompter("linux", env, lambda c, t: Result(0, "usage: notify-send", ""), which)
    assert "zenity" in (bad.problem() or "")
    good = SystemPrompter("linux", env, lambda c, t: Result(0, "-A, --action=...", ""), which)
    assert good.problem() is None
    assert SystemPrompter("macos", env).problem() is None


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_renamed_host_still_finds_the_browser_running_this_profile(tmp_path: Path):
    b = browser(tmp_path)
    (tmp_path / "SingletonLock").symlink_to("old-name-4242")
    mine = dict(CHROME, cmdline=["/opt/x/chrome", f"--user-data-dir={tmp_path}"])
    other = dict(CHROME, cmdline=["/opt/x/chrome", f"--user-data-dir={tmp_path / 'else'}"])
    for proc, want in ((mine, 4242), (other, None)):
        ctl = SystemController(
            "linux", {}, hostname=lambda: "new-name", inspect=_inspect({4242: proc})
        )
        assert ctl.main_pid(b) == want


def test_macos_second_profile_opens_a_new_instance(tmp_path: Path):
    spawned: list = []
    ctl = SystemController("macos", {}, spawner=spawned.append, sleep=lambda s: None)
    ctl.launch(browser(tmp_path), ["Default", "Profile 1"])
    assert spawned[0][:3] == ["open", "-a", "Google Chrome"]
    assert spawned[1][:4] == ["open", "-n", "-a", "Google Chrome"]


def test_launch_opens_the_sign_in_page_in_the_profiles_that_need_it(tmp_path: Path):
    spawned: list = []
    clock = Clock()
    env = {"CCSWAP_BROWSER_BIN": "/bin/chrome"}
    ctl = SystemController("linux", env, spawner=spawned.append, sleep=clock.sleep, clock=clock.now)
    ctl.launch(browser(tmp_path), ["Default", "Profile 1"], sign_in=["Profile 1"])
    assert SIGN_IN_URL not in spawned[0]
    assert spawned[1][-1] == SIGN_IN_URL and "--profile-directory=Profile 1" in spawned[1]


def test_macos_open_passes_the_sign_in_page_as_an_argument(tmp_path: Path):
    spawned: list = []
    ctl = SystemController("macos", {}, spawner=spawned.append)
    ctl.launch(browser(tmp_path), ["Default"], sign_in=["Default"])
    assert spawned[0][:3] == ["open", "-a", "Google Chrome"]
    assert spawned[0][-1] == SIGN_IN_URL


def test_gnome_toast_that_never_returns_is_one_prompt_then_a_switch():
    calls: list[str] = []

    def runner(cmd, timeout):
        calls.append(cmd[0])
        return Result(124, "", "")  # GNOME: critical toast never expires, we kill it

    p = SystemPrompter("linux", {"DISPLAY": ":0"}, runner, lambda n: f"/usr/bin/{n}")
    assert p.confirm("a@example.com", 15) is Decision.NOW
    assert calls == ["notify-send"]  # no second zenity dialog
