"""Shared service types."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

SERVICE_NAME = "claude-chrome-swap"
MAC_ID = "io.github.yaso2go.claude-chrome-swap"
WIN_TASK = "ClaudeChromeSwap"


@dataclass(frozen=True)
class ServiceStatus:
    installed: bool
    running: bool
    detail: str = ""


ENV_KEYS = ("CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME")


def service_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The variables that decide *which* Claude Code config and state dir ccswap uses.

    A service does not inherit the user's shell, so ``service install`` copies these in.
    """
    e = os.environ if environ is None else environ
    keep = {k: e[k] for k in ENV_KEYS if e.get(k)}
    keep.update({k: v for k, v in e.items() if k.startswith("CCSWAP_") and v})
    return dict(sorted(keep.items()))


def env_allowed(key: str) -> bool:
    return key in ENV_KEYS or key.startswith("CCSWAP_")


class ServiceBackend(Protocol):
    name: str

    def render(
        self, command: list[str], state_dir: Path, env: Mapping[str, str] | None = None
    ) -> str: ...
    def install(
        self, command: list[str], state_dir: Path, env: Mapping[str, str] | None = None
    ) -> str: ...
    def uninstall(self) -> str: ...
    def status(self) -> ServiceStatus: ...
    def installed_env(self) -> dict[str, str] | None: ...


def watch_command(windowless: bool = False) -> list[str]:
    """argv that runs the foreground watcher with the interpreter ccswap is installed in."""
    exe = sys.executable
    if windowless and sys.platform == "win32":
        pyw = Path(exe).with_name("pythonw.exe")
        if pyw.is_file():
            exe = str(pyw)
    return [exe, "-m", "claude_chrome_swap", "watch"]
