"""Task Scheduler logon task."""

from __future__ import annotations

import csv
import io
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path
from xml.sax.saxutils import escape

from claude_chrome_swap.runner import Runner, run
from claude_chrome_swap.service.base import WIN_TASK, ServiceStatus

TASK_RUNNING = 267009  # SCHED_S_TASK_RUNNING (0x41301): the task's "Last Result" while it runs


def current_user() -> str | None:
    """``DOMAIN\\user`` of whoever installs the task (None when the environment lacks it)."""
    name = os.environ.get("USERNAME")
    if not name:
        return None
    domain = os.environ.get("USERDOMAIN")
    return f"{domain}\\{name}" if domain else name


class WindowsService:
    name = "Task Scheduler task"

    def __init__(self, runner: Runner = run, user: str | None = None):
        self.runner = runner
        self.user = user if user is not None else current_user()

    def render(
        self, command: list[str], state_dir: Path, env: Mapping[str, str] | None = None
    ) -> str:
        """The task definition (Task Scheduler XML) registered with ``schtasks /XML``.

        ``schtasks /Create`` defaults would stop the watcher after 72 hours and whenever the
        laptop goes on battery, and never restart it; the XML switches all of that off.
        """
        # a scheduled task has no per-task environment: pass the variables as arguments
        extra = [f"--env={k}={v}" for k, v in (env or {}).items()]
        exe, args = command[0], subprocess.list2cmdline([*command[1:], *extra])
        uid = f"<UserId>{escape(self.user)}</UserId>" if self.user else ""
        return (
            '<?xml version="1.0" encoding="UTF-16"?>\n'
            '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
            "  <RegistrationInfo><Description>claude-chrome-swap: keep Claude in Chrome on the "
            "active account</Description></RegistrationInfo>\n"
            f"  <Triggers><LogonTrigger><Enabled>true</Enabled>{uid}</LogonTrigger></Triggers>\n"
            f'  <Principals><Principal id="Author">{uid}<LogonType>InteractiveToken</LogonType>'
            "<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n"
            "  <Settings>\n"
            "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
            "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
            "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
            "    <StartWhenAvailable>true</StartWhenAvailable>\n"
            "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n"
            "    <Enabled>true</Enabled>\n"
            "    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>\n"
            "  </Settings>\n"
            '  <Actions Context="Author"><Exec>'
            f"<Command>{escape(exe)}</Command><Arguments>{escape(args)}</Arguments>"
            "</Exec></Actions>\n"
            "</Task>\n"
        )

    def xml_path(self, state_dir: Path) -> Path:
        return state_dir / "task.xml"

    def create_command(self, command: list[str], state_dir: Path) -> list[str]:
        return [
            "schtasks", "/Create", "/F", "/TN", WIN_TASK, "/XML", str(self.xml_path(state_dir)),
        ]  # fmt: skip

    def install(
        self, command: list[str], state_dir: Path, env: Mapping[str, str] | None = None
    ) -> str:
        state_dir.mkdir(parents=True, exist_ok=True)
        xml = self.xml_path(state_dir)
        xml.write_text(self.render(command, state_dir, env), encoding="utf-16")
        try:
            res = self.runner(self.create_command(command, state_dir), 30)
        finally:
            xml.unlink(missing_ok=True)
        if res.code != 0:
            raise RuntimeError(f"schtasks /Create failed: {(res.err or res.out).strip()}")
        self.runner(["schtasks", "/Run", "/TN", WIN_TASK], 30)
        return f"created the '{WIN_TASK}' logon task and started it"

    def uninstall(self) -> str:
        self.runner(["schtasks", "/End", "/TN", WIN_TASK], 30)
        res = self.runner(["schtasks", "/Delete", "/F", "/TN", WIN_TASK], 30)
        return "removed the service" if res.code == 0 else "service was not installed"

    def status(self) -> ServiceStatus:
        # CSV columns are localized, so read "Last Result" (index 6) by number, not by word
        res = self.runner(["schtasks", "/Query", "/TN", WIN_TASK, "/FO", "CSV", "/NH", "/V"], 15)
        if res.code != 0:
            return ServiceStatus(False, False, "not installed")
        running = False
        for row in csv.reader(io.StringIO(res.out)):
            if len(row) > 6 and row[6].strip() == str(TASK_RUNNING):
                running = True
        return ServiceStatus(True, running, "running" if running else "installed")

    def installed_env(self) -> dict[str, str] | None:
        from xml.etree import ElementTree

        res = self.runner(["schtasks", "/Query", "/TN", WIN_TASK, "/XML"], 15)
        if res.code != 0:
            return None
        try:
            root = ElementTree.fromstring(res.out.lstrip("\ufeff"))
        except ElementTree.ParseError:
            return None
        found: dict[str, str] = {}
        for el in root.iter():
            if el.tag.rsplit("}", 1)[-1] != "Arguments" or not el.text:
                continue
            for arg in split_windows_args(el.text):
                if arg.startswith("--env="):
                    key, _, value = arg[len("--env=") :].partition("=")
                    if key:
                        found[key] = value
        return found


def split_windows_args(text: str) -> list[str]:
    """Split a command line the way ``subprocess.list2cmdline`` joined it (MS C runtime rules)."""
    args: list[str] = []
    cur: list[str] = []
    in_arg = in_quotes = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            j = i
            while j < n and text[j] == "\\":
                j += 1
            slashes = j - i
            if j < n and text[j] == '"':
                cur.append("\\" * (slashes // 2))
                if slashes % 2:
                    cur.append('"')
                    j += 1
                i, in_arg = j, True
                continue
            cur.append("\\" * slashes)
            i, in_arg = j, True
            continue
        if c == '"':
            in_quotes, in_arg = not in_quotes, True
        elif c in " \t" and not in_quotes:
            if in_arg:
                args.append("".join(cur))
                cur, in_arg = [], False
        else:
            cur.append(c)
            in_arg = True
        i += 1
    if in_arg:
        args.append("".join(cur))
    return args
