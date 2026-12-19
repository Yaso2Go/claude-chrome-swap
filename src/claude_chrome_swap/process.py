"""Detect, gracefully quit and relaunch a Chromium browser on Linux, macOS and Windows."""

from __future__ import annotations

import contextlib
import os
import shlex
import signal
import socket
import sys
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path, PureWindowsPath
from typing import Protocol

import psutil

from claude_chrome_swap import log as logmod
from claude_chrome_swap import paths
from claude_chrome_swap.browsers import (
    SPECS,
    Browser,
    BrowserSpec,
    candidate_dirs,
    find_executable,
)
from claude_chrome_swap.runner import Runner, Spawner, run, spawn

QUIT_TIMEOUT = 30.0
SIGN_IN_URL = "https://claude.ai/login"  # opened for a profile that has to sign in once


class ProcessController(Protocol):
    def main_pid(self, browser: Browser) -> int | None: ...
    def quit(self, browser: Browser, timeout: float = QUIT_TIMEOUT) -> bool: ...
    def launch(
        self,
        browser: Browser,
        profiles: list[str],
        restore_session: bool = True,
        sign_in: Collection[str] = (),
    ) -> None: ...


BROWSER_MARKERS = ("chrome", "chromium", "brave", "edge", "vivaldi", "opera", "arc")


def parse_singleton_lock(target: str) -> int | None:
    """``<host>-<pid>`` (the SingletonLock symlink target) -> pid."""
    return split_singleton_lock(target)[1]


def split_singleton_lock(target: str) -> tuple[str, int | None]:
    host, _, pid = target.rpartition("-")
    return host, int(pid) if pid.isdigit() else None


def pid_alive(pid: int) -> bool:
    try:
        return psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def looks_like_main_browser(name: str, exe: str, cmdline: Iterable[str]) -> bool:
    """A Chromium browser's main process: browser-like name, no ``--type=`` (helper) flag."""
    label = f"{name} {os.path.basename(exe)}".lower()
    if not any(m in label for m in BROWSER_MARKERS):
        return False
    return not any(str(a).startswith("--type=") for a in cmdline)


def inspect_pid(pid: int) -> dict[str, object] | None:
    """name / exe / cmdline of a live process owned by this user, else None."""
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return None
        if sys.platform != "win32" and proc.uids().real != os.getuid():
            return None
        return {"pid": pid, "name": proc.name(), "exe": proc.exe(), "cmdline": proc.cmdline()}
    except (psutil.Error, OSError):
        return None


def parse_user_data_dir(cmd: Iterable[object]) -> str | None:
    """``--user-data-dir=PATH`` or ``--user-data-dir PATH`` -> PATH (last one wins)."""
    args = [str(a) for a in cmd]
    found = None
    for i, a in enumerate(args):
        if a.startswith("--user-data-dir="):
            found = a.split("=", 1)[1].strip('"')
        elif a == "--user-data-dir" and i + 1 < len(args):
            found = args[i + 1].strip('"')
    return found or None


def _has_run(parts: tuple[str, ...], run_: tuple[str, ...]) -> bool:
    n = len(run_)
    return n > 0 and any(parts[i : i + n] == run_ for i in range(len(parts) - n + 1))


def exe_belongs_to(exe: object, spec: BrowserSpec) -> bool:
    """Is ``exe`` this browser's install? Several Chrome channels are all ``chrome.exe``.

    False only when the path positively belongs to a *different* known install; an unknown
    or unreadable path (portable / custom install) is given the benefit of the doubt.
    """
    if not isinstance(exe, str) or not exe:
        return True
    parts = tuple(p.lower() for p in PureWindowsPath(exe.replace("/", "\\")).parts)

    def key(s: BrowserSpec) -> tuple[str, ...]:
        return tuple(p.lower() for p in s.win_install[:-1])

    if _has_run(parts, key(spec)):
        return True
    return not any(
        o.id != spec.id and o.win_exe == spec.win_exe and _has_run(parts, key(o)) for o in SPECS
    )


def match_main_process(
    procs: Iterable[Mapping[str, object]],
    browser: Browser,
    default_dir: Path | None,
    helpers: bool = False,
) -> int | None:
    """Windows rule: the browser's exe, no ``--type=`` flag, same user-data-dir.

    With ``helpers`` the ``--type=`` child processes count too (they keep files locked).
    """
    want = browser.spec.win_exe.lower()
    for info in procs:
        name = str(info.get("name") or "").lower()
        cmd = info.get("cmdline") or []
        if name != want or not isinstance(cmd, (list, tuple)):
            continue
        if not helpers and any(str(a).startswith("--type=") for a in cmd):
            continue
        udd = parse_user_data_dir(cmd)
        if udd:
            same = _same_dir(Path(udd), browser.user_data_dir)
        else:  # the install's default dir: only that install's own exe qualifies
            same = (
                default_dir is not None
                and _same_dir(default_dir, browser.user_data_dir)
                and exe_belongs_to(info.get("exe"), browser.spec)
            )
        if same:
            pid = info.get("pid")
            if isinstance(pid, int):
                return pid
    return None


def _same_dir(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def launch_command(
    browser: Browser,
    profile: str,
    os_name: str,
    env: Mapping[str, str],
    restore_session: bool = True,
    sign_in: bool = False,
) -> list[str] | None:
    """argv to open ``profile`` (None when no executable is found).

    ``sign_in`` also opens the claude.ai sign-in page in it (an account with no saved sign-in).
    """
    exe = find_executable(browser, os_name, env)
    if not exe:
        return None
    cmd = [exe, *shlex.split(env.get("CCSWAP_BROWSER_ARGS", ""), posix=os_name != "windows")]
    defaults = candidate_dirs(browser.spec, os_name, env, Path.home())
    if browser.user_data_dir not in defaults:
        cmd.append(f"--user-data-dir={browser.user_data_dir}")
    cmd.append(f"--profile-directory={profile}")
    if restore_session:
        cmd.append("--restore-last-session")
    if sign_in:
        cmd.append(SIGN_IN_URL)
    return cmd


class SystemController:
    """The real thing, with the clock, runner and spawner injectable for tests."""

    def __init__(
        self,
        os_name: str | None = None,
        env: Mapping[str, str] | None = None,
        runner: Runner = run,
        spawner: Spawner = spawn,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        inspect: Callable[[int], dict[str, object] | None] = inspect_pid,
        hostname: Callable[[], str] = socket.gethostname,
        list_procs: Callable[[], Iterable[Mapping[str, object]]] | None = None,
        terminate: Callable[[int], None] | None = None,
    ):
        self.os = os_name or paths.current_os()
        self.env = os.environ if env is None else env
        self.runner = runner
        self.spawner = spawner
        self.sleep = sleep
        self.clock = clock
        self.inspect = inspect
        self.hostname = hostname
        self.list_procs = list_procs or _list_procs
        self.terminate = terminate or _hard_terminate

    # -- detection
    def _win_pid(self, browser: Browser, helpers: bool = False) -> int | None:
        default = candidate_dirs(browser.spec, "windows", self.env, Path.home())[0]
        return match_main_process(self.list_procs(), browser, default, helpers)

    def main_pid(self, browser: Browser) -> int | None:
        if self.os == "windows":
            return self._win_pid(browser)
        lock = browser.user_data_dir / "SingletonLock"
        try:
            host, pid = split_singleton_lock(os.readlink(lock))
        except OSError:
            return None
        if pid is None:
            return None
        info = self.inspect(pid)  # a stale lock may name a pid since reused by something else
        if info is None:
            return None
        cmd = info.get("cmdline") or []
        ok = isinstance(cmd, (list, tuple)) and looks_like_main_browser(
            str(info.get("name") or ""), str(info.get("exe") or ""), cmd
        )
        if ok and host and host.lower() != self.hostname().lower():
            # the lock names another host: either it really is another machine (shared home)
            # or this one was renamed (DHCP). Trust it only if this pid runs *this* profile dir.
            assert isinstance(cmd, (list, tuple))
            ok = self._runs_user_data_dir(cmd, browser)
        return pid if ok else None

    def _runs_user_data_dir(self, cmd: Iterable[object], browser: Browser) -> bool:
        udd = parse_user_data_dir(cmd)
        if udd:
            return _same_dir(Path(udd), browser.user_data_dir)
        default = candidate_dirs(browser.spec, self.os, self.env, Path.home())[0]
        return _same_dir(default, browser.user_data_dir)

    # -- quit
    def _gone(self, browser: Browser) -> bool:
        """The main process is gone and (Windows) no helper still holds the profile's files."""
        if self.main_pid(browser) is not None:
            return False
        return not (self.os == "windows" and self._win_pid(browser, helpers=True) is not None)

    def _wait_gone(self, browser: Browser, timeout: float) -> bool:
        end = self.clock() + timeout
        while self.clock() < end:
            if self._gone(browser):
                return True
            self.sleep(0.25)
        return self._gone(browser)

    def quit(self, browser: Browser, timeout: float = QUIT_TIMEOUT) -> bool:
        pid = self.main_pid(browser)
        if pid is None:
            return self._wait_gone(browser, min(timeout, 10.0))
        if self.os == "windows":
            return self._quit_windows(browser, pid, timeout)
        if self.os == "macos":
            res = self.runner(["osascript", "-e", f'quit app "{browser.spec.mac_app}"'], 15)
            if res.code != 0:
                self._terminate(pid)
        else:
            self._terminate(pid)  # Chrome shuts down cleanly on SIGTERM
        return self._wait_gone(browser, timeout)

    def _quit_windows(self, browser: Browser, pid: int, timeout: float) -> bool:
        """WM_CLOSE first; background-only processes ignore it, so escalate step by step.

        Chrome/Edge keep the main process alive with no window ("continue running
        background apps", Edge startup boost); only the last step can end such a process.
        """
        self.runner(["taskkill", "/PID", str(pid)], 10)  # no /F: WM_CLOSE, graceful
        if self._wait_gone(browser, timeout * 0.5):
            return True
        self.runner(["taskkill", "/PID", str(pid), "/T"], 10)  # the whole tree, still graceful
        if self._wait_gone(browser, timeout * 0.25):
            return True
        left = self.main_pid(browser)
        if left is not None:
            logmod.get_logger().warning(
                "%s has no window left but is still running in the background; ending it "
                "(turn off 'continue running background apps' to avoid this)",
                browser.name,
            )
            self.terminate(left)  # no window left to close: end the idle background process
        return self._wait_gone(browser, timeout * 0.25)

    @staticmethod
    def _terminate(pid: int) -> None:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)

    # -- launch
    def _mac_open_command(
        self,
        browser: Browser,
        profile: str,
        restore_session: bool,
        new_instance: bool,
        sign_in: bool = False,
    ) -> list[str]:
        """``open -a`` goes through LaunchServices (Dock, Handoff, per-app permissions)."""
        cmd = ["open", *(["-n"] if new_instance else []), "-a", browser.spec.mac_app, "--args"]
        defaults = candidate_dirs(browser.spec, "macos", self.env, Path.home())
        if browser.user_data_dir not in defaults:
            cmd.append(f"--user-data-dir={browser.user_data_dir}")
        cmd.append(f"--profile-directory={profile}")
        if restore_session:
            cmd.append("--restore-last-session")
        if sign_in:
            cmd.append(SIGN_IN_URL)
        return cmd

    def launch(
        self,
        browser: Browser,
        profiles: list[str],
        restore_session: bool = True,
        sign_in: Collection[str] = (),
    ) -> None:
        for i, profile in enumerate(profiles):
            login = profile in sign_in
            direct = launch_command(browser, profile, self.os, self.env, restore_session, login)
            if self.os == "macos" and not self.env.get("CCSWAP_BROWSER_BIN"):
                # a second profile needs -n: without it `open` drops the args of a running app
                opened = self._mac_open_command(browser, profile, restore_session, i > 0, login)
                try:
                    self.spawner(opened)
                except FileNotFoundError:  # no `open` (never on a real Mac): run the binary
                    if direct is None:
                        raise
                    self.spawner(direct)
            elif direct is None:
                raise FileNotFoundError(f"could not find the {browser.name} executable")
            else:
                self.spawner(direct)
            if i == 0 and len(profiles) > 1:
                self.sleep(2)  # let the first launch become the running instance


def _list_procs() -> Iterable[Mapping[str, object]]:
    for p in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        yield p.info


def _hard_terminate(pid: int) -> None:
    with contextlib.suppress(psutil.Error):
        psutil.Process(pid).terminate()
