"""Background service install/uninstall/status per OS."""

from __future__ import annotations

from claude_chrome_swap import paths
from claude_chrome_swap.service.base import (
    ServiceBackend,
    ServiceStatus,
    env_allowed,
    service_env,
    watch_command,
)


def get_backend(os_name: str | None = None) -> ServiceBackend:
    os_name = os_name or paths.current_os()
    if os_name == "macos":
        from claude_chrome_swap.service.macos import MacService

        return MacService()
    if os_name == "windows":
        from claude_chrome_swap.service.windows import WindowsService

        return WindowsService()
    from claude_chrome_swap.service.linux import LinuxService

    return LinuxService()


__all__ = [
    "ServiceBackend",
    "ServiceStatus",
    "env_allowed",
    "get_backend",
    "service_env",
    "watch_command",
]
