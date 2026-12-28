"""Persistent state (``state.json``): managed profiles, holds, pause flag, config."""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from claude_chrome_swap import paths
from claude_chrome_swap.fsutil import atomic_write_text, ensure_private_dir
from claude_chrome_swap.lock import InstanceLock

DEFAULT_CONFIG: dict[str, Any] = {
    "grace_seconds": 15,
    "prompt": True,
    "browser": "auto",
    "poll_seconds": 3,
    "restore_session": True,
    "open_sign_in": True,  # open claude.ai/login in a profile whose account has no saved sign-in
    # an unanswered prompt switches (like cswap: no answer needed); "Not now" waits for the
    # browser to be closed instead
    "restart_on_timeout": True,
    # the service leaves a browser alone while a Claude session is using it
    "wait_for_session": True,
}
_BOOLS = {"prompt", "restore_session", "open_sign_in", "restart_on_timeout", "wait_for_session"}
_INTS = {"grace_seconds", "poll_seconds"}


LOCK_WAIT = 10.0
STATE_VERSION = 2


class ConfigError(ValueError):
    pass


class StateBusyError(OSError):
    """Another process holds ``state.lock`` for too long."""


def ref(browser: str, profile: str) -> str:
    """A managed profile is stored as ``<browser id>/<profile dir>``."""
    return f"{browser}/{profile}"


def split_ref(value: str) -> tuple[str, str]:
    browser, _, profile = value.partition("/")
    return browser, profile


def parse_config_value(key: str, raw: str) -> Any:
    if key not in DEFAULT_CONFIG:
        raise ConfigError(f"unknown config key '{key}' (known: {', '.join(DEFAULT_CONFIG)})")
    if key in _BOOLS:
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
        raise ConfigError(f"{key} must be true or false")
    if key in _INTS:
        try:
            val = int(raw)
        except ValueError:
            raise ConfigError(f"{key} must be a whole number") from None
        if val < 1:
            raise ConfigError(f"{key} must be at least 1")
        return val
    return raw.strip() or "auto"


@dataclass
class State:
    profiles: list[str] = field(default_factory=list)  # "<browser>/<profile dir>"
    holds: dict[str, str] = field(default_factory=dict)  # ref -> accountUuid last installed
    emails: dict[str, str] = field(default_factory=dict)  # accountUuid -> email
    paused: bool = False
    initialized: bool = False
    manual_target: dict[str, Any] | None = None  # set by `ccswap switch`: uuid, email, claude
    config: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_CONFIG))

    def to_json(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "profiles": self.profiles,
            "holds": self.holds,
            "emails": self.emails,
            "paused": self.paused,
            "initialized": self.initialized,
            "manual_target": self.manual_target,
            "config": self.config,
        }

    @classmethod
    def from_json(cls, data: Any) -> State:
        if not isinstance(data, dict):
            return cls()
        cfg = dict(DEFAULT_CONFIG)
        raw_cfg = data.get("config")
        if isinstance(raw_cfg, dict):
            cfg.update({k: v for k, v in raw_cfg.items() if k in DEFAULT_CONFIG})
        version = data.get("version", 1)
        if not isinstance(version, int) or version < 2:
            # 0.1.x wrote every default into state.json, so its restart_on_timeout=false is
            # the old default, not a choice: move it to the new one
            cfg["restart_on_timeout"] = DEFAULT_CONFIG["restart_on_timeout"]
            if cfg.get("grace_seconds") == 20:
                cfg["grace_seconds"] = DEFAULT_CONFIG["grace_seconds"]
        profiles = data.get("profiles")
        holds = data.get("holds")
        emails = data.get("emails")
        manual = data.get("manual_target")
        return cls(
            profiles=[p for p in profiles if isinstance(p, str)]
            if isinstance(profiles, list)
            else [],
            holds=dict(holds) if isinstance(holds, dict) else {},
            emails=dict(emails) if isinstance(emails, dict) else {},
            paused=bool(data.get("paused", False)),
            initialized=bool(data.get("initialized", False)),
            manual_target=manual if isinstance(manual, dict) and manual.get("uuid") else None,
            config=cfg,
        )

    def merge_engine_fields(self, mine: State) -> None:
        """Take what a sync owns (holds, emails, manual target, first-run profiles) from
        ``mine`` and keep everything the user may have changed meanwhile (pause, config,
        profiles added/removed) as it is in ``self``, the freshly loaded state."""
        if mine.initialized and not self.initialized:
            self.profiles = list(mine.profiles)
            self.initialized = True
        self.emails.update(mine.emails)
        self.manual_target = mine.manual_target
        for r, uuid in mine.holds.items():
            if r in self.profiles:
                self.holds[r] = uuid

    def profiles_of(self, browser: str) -> list[str]:
        return [split_ref(p)[1] for p in self.profiles if split_ref(p)[0] == browser]

    def browsers(self) -> list[str]:
        seen: list[str] = []
        for p in self.profiles:
            b = split_ref(p)[0]
            if b not in seen:
                seen.append(b)
        return seen


class StateStore:
    """Loads and saves ``state.json`` atomically."""

    def __init__(self, directory: Path):
        self.dir = directory
        self.path = paths.state_file(directory)

    @property
    def bad_path(self) -> Path:
        return self.path.with_name(self.path.name + ".bad")

    def load(self) -> State:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError:
            return State()  # no state yet
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("state.json is not an object")
        except ValueError:
            # keep the unreadable file: the next save would otherwise wipe what it held
            with contextlib.suppress(OSError):
                os.replace(self.path, self.bad_path)
            return State()
        return State.from_json(data)

    def update(self, change: Callable[[State], object], wait: float = LOCK_WAIT) -> State:
        """Load, ``change`` and save under ``state.lock`` so concurrent writers never lose
        each other's edits. Raises ``StateBusyError`` if the lock stays taken."""
        lock = InstanceLock(self.dir / "state.lock")
        end = time.monotonic() + wait
        while not lock.acquire():
            if time.monotonic() >= end:
                raise StateBusyError("state.json is being updated by another ccswap process")
            time.sleep(0.05)
        try:
            state = self.load()
            change(state)
            self.save(state)
            return state
        finally:
            lock.release()

    def save(self, state: State) -> None:
        ensure_private_dir(self.dir)
        atomic_write_text(self.path, json.dumps(state.to_json(), indent=2, sort_keys=True))
