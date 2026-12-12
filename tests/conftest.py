from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from claude_chrome_swap.accounts import ActiveReader
from claude_chrome_swap.engine import Engine
from claude_chrome_swap.snapshots import SnapshotStore
from claude_chrome_swap.state import StateStore
from tests.helpers import FakeProcess, FakePrompter, chrome, local_state, make_store


class World:
    """A fake machine: browser user data dir, state dir, claude.json, fake process."""

    def __init__(self, root: Path):
        self.root = root
        self.ud = root / "chrome"
        self.ud.mkdir()
        self.sd = root / "state"
        self.claude_json = root / "claude.json"
        self.proc = FakeProcess()
        self.prompter = FakePrompter()
        self.browser = chrome(self.ud)
        self.store = StateStore(self.sd)
        self.snaps = SnapshotStore(self.sd / "snapshots")
        self.reader = ActiveReader(self.claude_json)
        self.engine = Engine(
            self.store, self.snaps, [self.browser], self.proc, self.reader.read, self.prompter
        )

    def profile(self, name: str, uuid: str | None, token: str | None = None, **kw) -> Path:
        store = make_store(self.ud, name, uuid, token or f"tok-{name}-{uuid}", **kw)
        dirs = sorted(
            n.name
            for n in self.ud.iterdir()
            if n.is_dir() and (n.name == "Default" or n.name.startswith("Profile "))
        )
        local_state(
            self.ud, {n: n for n in dirs}, last_used="Default" if "Default" in dirs else None
        )
        return store

    def manage(self, *profiles: str, holds: dict[str, str] | None = None) -> None:
        st = self.store.load()
        st.profiles = [f"chrome/{p}" for p in profiles]
        st.initialized = True
        st.holds = {f"chrome/{p}": u for p, u in (holds or {}).items()}
        self.store.save(st)

    def active(self, uuid: str | None, email: str | None = "you@example.com") -> None:
        data = {"oauthAccount": {"accountUuid": uuid, "emailAddress": email}} if uuid else {}
        self.claude_json.write_text(json.dumps(data))

    def token_in_store(self, profile: str) -> str:
        store = self.browser.store_path(profile)
        return b"".join(p.read_bytes() for p in sorted(store.glob("*.log"))).decode("latin1")


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture(autouse=True)
def _isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may see the real home, Claude config, browser dirs or terminal colour setting."""
    from tests.helpers import set_home

    set_home(monkeypatch, tmp_path / "home")
    for key in list(os.environ):
        if key.startswith("CCSWAP_") or key in ("CLAUDE_CONFIG_DIR", "NO_COLOR", "CCSWAP_THEME"):
            monkeypatch.delenv(key)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
