"""launchd LaunchAgent."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from xml.sax.saxutils import escape

from claude_chrome_swap.runner import Runner, run
from claude_chrome_swap.service.base import MAC_ID, ServiceStatus


class MacService:
    name = "launchd LaunchAgent"

    GONE_POLLS = 10
    GONE_INTERVAL = 0.3
    BOOTSTRAP_RETRIES = 2

    def __init__(
        self,
        runner: Runner = run,
        agents_dir: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.runner = runner
        self.sleep = sleep
        self.agents_dir = agents_dir or Path.home() / "Library" / "LaunchAgents"

    @property
    def plist_path(self) -> Path:
        return self.agents_dir / f"{MAC_ID}.plist"

    def render(
        self, command: list[str], state_dir: Path, env: Mapping[str, str] | None = None
    ) -> str:
        env_xml = ""
        if env:
            items = "".join(
                f"    <key>{escape(k)}</key>\n    <string>{escape(v)}</string>\n"
                for k, v in env.items()
            )
            env_xml = f"  <key>EnvironmentVariables</key>\n  <dict>\n{items}  </dict>\n"
        args = "\n".join(f"    <string>{escape(c)}</string>" for c in command)
        out = escape(str(state_dir / "launchd.log"))
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n'
            f"  <key>Label</key>\n  <string>{MAC_ID}</string>\n"
            f"  <key>ProgramArguments</key>\n  <array>\n{args}\n  </array>\n"
            "  <key>RunAtLoad</key>\n  <true/>\n"
            # restart after a crash only: a duplicate watcher exits 0 and stays down
            "  <key>KeepAlive</key>\n  <dict>\n    <key>SuccessfulExit</key>\n    <false/>\n"
            "  </dict>\n"
            "  <key>ThrottleInterval</key>\n  <integer>30</integer>\n"
            f"{env_xml}"
            f"  <key>StandardOutPath</key>\n  <string>{out}</string>\n"
            f"  <key>StandardErrorPath</key>\n  <string>{out}</string>\n"
            "</dict>\n</plist>\n"
        )

    def _domain(self) -> str:
        if sys.platform == "win32":  # never used there; keeps the type checker honest
            return "gui/0"
        return f"gui/{os.getuid()}"

    def install(
        self, command: list[str], state_dir: Path, env: Mapping[str, str] | None = None
    ) -> str:
        self.agents_dir.mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)
        self.plist_path.write_text(self.render(command, state_dir, env), encoding="utf-8")
        target = f"{self._domain()}/{MAC_ID}"
        self.runner(["launchctl", "bootout", target], 15)
        # bootout is asynchronous: wait until the old job is gone or bootstrap says "I/O error"
        for _ in range(self.GONE_POLLS):
            if self.runner(["launchctl", "print", target], 10).code != 0:
                break
            self.sleep(self.GONE_INTERVAL)
        res = self.runner(["launchctl", "bootstrap", self._domain(), str(self.plist_path)], 15)
        for _ in range(self.BOOTSTRAP_RETRIES):
            if res.code == 0:
                break
            self.sleep(1.0)
            res = self.runner(["launchctl", "bootstrap", self._domain(), str(self.plist_path)], 15)
        if res.code != 0:
            raise RuntimeError(f"launchctl bootstrap failed: {(res.err or res.out).strip()}")
        return f"installed {self.plist_path} and started it"

    def uninstall(self) -> str:
        self.runner(["launchctl", "bootout", f"{self._domain()}/{MAC_ID}"], 15)
        existed = self.plist_path.exists()
        self.plist_path.unlink(missing_ok=True)
        return "removed the service" if existed else "service was not installed"

    def status(self) -> ServiceStatus:
        installed = self.plist_path.exists()
        res = self.runner(["launchctl", "print", f"{self._domain()}/{MAC_ID}"], 10)
        running = res.code == 0 and "state = running" in res.out
        return ServiceStatus(installed, running, "running" if running else "not running")

    def installed_env(self) -> dict[str, str] | None:
        import plistlib

        try:
            data = plistlib.loads(self.plist_path.read_bytes())
        except (OSError, ValueError):
            return None
        env = data.get("EnvironmentVariables")
        return {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}
