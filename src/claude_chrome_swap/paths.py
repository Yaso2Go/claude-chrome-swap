"""Where things live on each OS: our state, Claude Code's config, cswap's backups."""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

APP_DIRNAME = "claude-chrome-swap"


def current_os() -> str:
    """'linux', 'macos' or 'windows'."""
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _abs_env_path(value: str | None) -> Path | None:
    """XDG rule: ignore unset, empty or relative values."""
    if not value:
        return None
    p = Path(os.path.expanduser(value))
    return p if p.is_absolute() else None


def state_dir(os_name: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    e = _env(env)
    override = e.get("CCSWAP_STATE_DIR")
    if override:
        return Path(override)
    os_name = os_name or current_os()
    home = Path.home()
    if os_name == "windows":
        base = _abs_env_path(e.get("LOCALAPPDATA")) or home / "AppData" / "Local"
        return base / APP_DIRNAME
    if os_name == "macos":
        return home / "Library" / "Application Support" / APP_DIRNAME
    base = _abs_env_path(e.get("XDG_DATA_HOME")) or home / ".local" / "share"
    return base / APP_DIRNAME


def state_file(sd: Path) -> Path:
    return sd / "state.json"


def snapshots_dir(sd: Path) -> Path:
    return sd / "snapshots"


def log_file(sd: Path) -> Path:
    return sd / "ccswap.log"


def _pick_global_config(legacy: Path, global_cfg: Path) -> Path:
    """Claude Code's choice between ``.config.json`` and ``.claude.json``.

    Adapted from claude-swap (cswap) by realiti4, MIT licensed; see NOTICE.
    """
    try:
        st = legacy.stat()  # follows symlinks; an error makes the global file win
    except OSError:
        return global_cfg
    if stat.S_ISREG(st.st_mode) and (
        st.st_size > 0 or (st.st_mode & 0o222 and not os.path.exists(global_cfg))
    ):
        return legacy
    return global_cfg


def claude_json_path(env: Mapping[str, str] | None = None) -> Path:
    """Claude Code's global config: the legacy ``<config home>/.config.json`` when Claude Code
    would use it, else ``$CLAUDE_CONFIG_DIR/.claude.json`` (or ``~/.claude.json``)."""
    e = _env(env)
    override = e.get("CCSWAP_CLAUDE_JSON")
    if override:
        return Path(override)
    cfg = e.get("CLAUDE_CONFIG_DIR")
    base = Path(cfg) if cfg else Path.home()
    home = Path(cfg) if cfg else Path.home() / ".claude"
    return _pick_global_config(home / ".config.json", base / ".claude.json")


def cswap_backup_root(os_name: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """cswap's data root (mirrors claude_swap/paths.py get_backup_root)."""
    e = _env(env)
    override = e.get("CCSWAP_CSWAP_DIR")
    if override:
        return Path(override)
    os_name = os_name or current_os()
    if os_name == "linux":
        base = _abs_env_path(e.get("XDG_DATA_HOME"))
        if base:
            return base / "claude-swap"
        return Path.home() / ".local" / "share" / "claude-swap"
    return Path.home() / ".claude-swap-backup"
