"""Ask the user before restarting their browser (desktop notification per OS)."""

from __future__ import annotations

import enum
import os
import shutil
import time
from collections.abc import Mapping
from typing import Protocol

from claude_chrome_swap import log as logmod
from claude_chrome_swap import paths
from claude_chrome_swap.runner import Result, Runner, run

POSTPONE_SECONDS = 600
_DISPLAY_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
NO_DISPLAY_PROBLEM = (
    "no display for prompts (DISPLAY, WAYLAND_DISPLAY and DBUS_SESSION_BUS_ADDRESS are all "
    "unset); a running browser will not be restarted until you answer a prompt. Restart the "
    "service from a desktop session or run `ccswap config set prompt false`"
)


class Decision(enum.Enum):
    NOW = "now"
    LATER = "later"


class Prompter(Protocol):
    def confirm(self, email: str | None, grace_seconds: int) -> Decision: ...


def message(email: str | None, grace: int, restart_on_timeout: bool = True) -> tuple[str, str]:
    who = email or "the new account"
    if restart_on_timeout:
        head = (
            f"Claude Code moved to {who}. Your browser restarts in {grace}s (tabs restored) "
            "so Claude in Chrome follows it."
        )
    else:
        head = (
            f"Claude Code moved to {who}. Restart your browser now (tabs restored) so Claude "
            "in Chrome follows it?"
        )
    return (
        "Claude in Chrome: switching account",
        f"{head} Not now: it switches the next time you close the browser.",
    )


def notify_send_command(title: str, body: str, grace: int) -> list[str]:
    return [
        "notify-send", "-u", "critical", "-a", "ccswap", "-t", str(grace * 1000),
        "-A", "now=Restart now", "-A", "later=Not now", title, body,
    ]  # fmt: skip


def zenity_command(title: str, body: str, grace: int) -> list[str]:
    return [
        "zenity", "--question", f"--timeout={grace}", "--title", title, "--text", body,
        "--ok-label=Restart now", "--cancel-label=Not now",
    ]  # fmt: skip


def osascript_command(title: str, body: str, grace: int) -> list[str]:
    safe_body = body.replace("\\", "\\\\").replace('"', '\\"')
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
    script = (
        f'display dialog "{safe_body}" with title "{safe_title}" '
        f'buttons {{"Not now", "Restart now"}} default button "Restart now" '
        f"giving up after {grace}"
    )
    return ["osascript", "-e", script]


def powershell_command(title: str, body: str, grace: int) -> list[str]:
    def q(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    # Popup type 4 = Yes/No; Yes (6) = restart now, No (7) = later, -1 = timed out.
    script = f"(New-Object -ComObject WScript.Shell).Popup({q(body)}, {grace}, {q(title)}, 4)"
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


# One rule everywhere: an explicit "restart now" means yes and "Not now" (or a dismissed
# prompt, Cancel, a failing tool) means LATER. Not answering within the grace period (a
# timeout) follows ``restart_on_timeout``: NOW by default, like cswap, which needs no answer.


def _timeout(restart_on_timeout: bool) -> Decision:
    return Decision.NOW if restart_on_timeout else Decision.LATER


def decide_notify_send(
    res: Result, timed_out: bool = False, restart_on_timeout: bool = True
) -> Decision:
    if res.code == 0 and res.out.strip() == "now":
        return Decision.NOW
    if res.code == 124:
        # GNOME keeps a critical notification until it is clicked, so notify-send never
        # returns by itself: the runner's timeout is the unanswered case
        return _timeout(restart_on_timeout)
    # an unanswered toast and a dismissed one look alike; only a full-length wait is a timeout
    return _timeout(restart_on_timeout) if res.code == 0 and timed_out else Decision.LATER


def decide_zenity(res: Result, restart_on_timeout: bool = True) -> Decision:
    if res.code == 0:
        return Decision.NOW
    return _timeout(restart_on_timeout) if res.code == 5 else Decision.LATER  # 5 = timed out


def decide_osascript(res: Result, restart_on_timeout: bool = True) -> Decision:
    if res.code != 0:
        return Decision.LATER  # -128 = Cancel; anything else = the tool failed
    if "gave up:true" in res.out:
        return _timeout(restart_on_timeout)
    return Decision.NOW if "Restart now" in res.out else Decision.LATER


def decide_powershell(res: Result, restart_on_timeout: bool = True) -> Decision:
    # Popup: 6 = Yes (restart now), 7 = No, -1 = timed out
    if res.code != 0:
        return Decision.LATER
    answer = res.out.strip()
    if answer == "6":
        return Decision.NOW
    return _timeout(restart_on_timeout) if answer == "-1" else Decision.LATER


class SystemPrompter:
    def __init__(
        self,
        os_name: str | None = None,
        env: Mapping[str, str] | None = None,
        runner: Runner = run,
        which=shutil.which,
        restart_on_timeout: bool = True,
        clock=time.monotonic,
    ):
        self.os = os_name or paths.current_os()
        self.env = os.environ if env is None else env
        self.runner = runner
        self.which = which
        self.restart_on_timeout = restart_on_timeout
        self.clock = clock
        self._live_env = (
            self.env is os.environ
        )  # only the real process environment can be refreshed

    def _has_display(self) -> bool:
        env = self.env
        return bool(
            env.get("DBUS_SESSION_BUS_ADDRESS") or env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")
        )

    def _import_session_env(self) -> None:
        """A service that started before the graphical session never saw its variables.

        The systemd user manager gets them imported later, so ask it instead of the
        stale environment this process was started with.
        """
        if self.os != "linux" or not self._live_env or not self.which("systemctl"):
            return
        res = self.runner(["systemctl", "--user", "show-environment"], 10)
        if res.code != 0:
            return
        for line in res.out.splitlines():
            key, _, value = line.partition("=")
            if key in _DISPLAY_VARS and value and not os.environ.get(key):
                os.environ[key] = value

    def problem(self) -> str | None:
        """Why the prompt cannot work here (None when it can). Shown by ``ccswap doctor``."""
        if self.os != "linux":
            return None
        if not self._has_display():
            self._import_session_env()
            return None if self._has_display() else NO_DISPLAY_PROBLEM
        if self.which("zenity"):
            return None
        if self.which("notify-send"):
            help_ = self.runner(["notify-send", "--help"], 10)
            if "--action" not in help_.out + help_.err:
                return (
                    "notify-send has no action buttons and zenity is missing, so every "
                    "prompt would mean 'later'; install zenity or run `ccswap config set "
                    "prompt false`"
                )
        return None

    def confirm(self, email: str | None, grace_seconds: int) -> Decision:
        rot = self.restart_on_timeout
        title, body = message(email, grace_seconds, rot)
        wait = grace_seconds + 10
        if self.os == "macos":
            res = self.runner(osascript_command(title, body, grace_seconds), wait)
            return decide_osascript(res, rot)
        if self.os == "windows":
            res = self.runner(powershell_command(title, body, grace_seconds), wait)
            return decide_powershell(res, rot)
        if not self._has_display():
            self._import_session_env()
        if not self._has_display():
            logmod.get_logger().warning(
                "no display available for the restart prompt; postponing the browser restart. "
                "Set `ccswap config set prompt false` to restart without asking"
            )
            return Decision.LATER
        if self.which("notify-send"):
            start = self.clock()
            # GNOME never expires a critical toast, so our own deadline ends the wait: keep it
            # just past the countdown the toast shows
            res = self.runner(notify_send_command(title, body, grace_seconds), grace_seconds + 2)
            if res.code in (0, 124):  # other codes: no action support / no daemon; try zenity
                timed_out = self.clock() - start >= grace_seconds - 1
                return decide_notify_send(res, timed_out, rot)
            if not self.which("zenity"):
                logmod.get_logger().warning(
                    "prompt unavailable: notify-send failed and zenity is missing; "
                    "install zenity or run `ccswap config set prompt false`"
                )
                return Decision.LATER
        if self.which("zenity"):
            return decide_zenity(self.runner(zenity_command(title, body, grace_seconds), wait), rot)
        return Decision.NOW


class NoPrompter:
    """Used when ``prompt`` is off in the config."""

    def confirm(self, email: str | None, grace_seconds: int) -> Decision:
        return Decision.NOW
