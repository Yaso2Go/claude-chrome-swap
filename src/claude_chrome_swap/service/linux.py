"""systemd user unit."""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from pathlib import Path

from claude_chrome_swap.runner import Runner, run
from claude_chrome_swap.service.base import SERVICE_NAME, ServiceStatus

UNIT = f"{SERVICE_NAME}.service"
IMPORT_ENV = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")


def _config_home() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    return Path(xdg) if xdg and os.path.isabs(xdg) else Path.home() / ".config"


def _env_line(key: str, value: str) -> str:
    esc = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'Environment="{key}={esc}"\n'


class LinuxService:
    name = "systemd user unit"

    def __init__(self, runner: Runner = run, unit_dir: Path | None = None):
        self.runner = runner
        self.unit_dir = unit_dir or _config_home() / "systemd" / "user"

    @property
    def unit_path(self) -> Path:
        return self.unit_dir / UNIT

    def render(
        self, command: list[str], state_dir: Path, env: Mapping[str, str] | None = None
    ) -> str:
        # systemd expands %specifiers and $VARIABLES inside ExecStart; double them to keep them
        exec_start = " ".join(shlex.quote(c).replace("%", "%%").replace("$", "$$") for c in command)
        return (
            "[Unit]\n"
            "Description=claude-chrome-swap: keep Claude in Chrome on the active account\n"
            "After=graphical-session.target\n"
            "PartOf=graphical-session.target\n\n"
            "[Service]\n"
            "Type=simple\n"
            f"ExecStart={exec_start}\n"
            + "".join(_env_line(k, v) for k, v in (env or {}).items())
            + "Restart=on-failure\n"  # a crash (exit 1) restarts; a duplicate watcher exits 0
            "RestartSec=10\n\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )

    def install(
        self, command: list[str], state_dir: Path, env: Mapping[str, str] | None = None
    ) -> str:
        self.unit_dir.mkdir(parents=True, exist_ok=True)
        self.unit_path.write_text(self.render(command, state_dir, env), encoding="utf-8")
        # the prompt (notify-send / zenity) needs the session's display variables
        self.runner(["systemctl", "--user", "import-environment", *IMPORT_ENV], 15)
        steps = (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", UNIT],
        )
        for cmd in steps:
            res = self.runner(cmd, 30)
            if res.code != 0:
                raise RuntimeError(f"{' '.join(cmd)} failed: {(res.err or res.out).strip()}")
        return f"installed {self.unit_path} and started it"

    def uninstall(self) -> str:
        self.runner(["systemctl", "--user", "disable", "--now", UNIT], 30)
        existed = self.unit_path.exists()
        self.unit_path.unlink(missing_ok=True)
        self.runner(["systemctl", "--user", "daemon-reload"], 30)
        return "removed the service" if existed else "service was not installed"

    def status(self) -> ServiceStatus:
        installed = self.unit_path.exists()
        res = self.runner(["systemctl", "--user", "is-active", UNIT], 10)
        state = res.out.strip() or "unknown"
        return ServiceStatus(installed, state == "active", state)

    def installed_env(self) -> dict[str, str] | None:
        """The ``Environment=`` pairs of the installed unit (None when not installed)."""
        try:
            text = self.unit_path.read_text(encoding="utf-8")
        except OSError:
            return None
        found: dict[str, str] = {}
        for line in text.splitlines():
            if line.startswith('Environment="') and line.endswith('"'):
                key, _, value = line[len('Environment="') : -1].partition("=")
                found[key] = value.replace('\\"', '"').replace("%%", "%").replace("\\\\", "\\")
        return found
