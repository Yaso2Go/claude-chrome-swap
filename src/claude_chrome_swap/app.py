"""Wiring: build the engine and everything it needs from the environment."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from claude_chrome_swap import paths
from claude_chrome_swap.accounts import ActiveReader
from claude_chrome_swap.browsers import Browser, detect_browsers
from claude_chrome_swap.engine import Engine, Reporter
from claude_chrome_swap.process import ProcessController, SystemController
from claude_chrome_swap.prompt import NoPrompter, Prompter, SystemPrompter
from claude_chrome_swap.snapshots import SnapshotStore
from claude_chrome_swap.state import StateStore


@dataclass
class App:
    env: Mapping[str, str]
    os_name: str
    state_dir: Path
    claude_json: Path
    store: StateStore
    snapshots: SnapshotStore
    browsers: list[Browser]
    process: ProcessController
    reader: ActiveReader
    engine: Engine

    def browser(self, browser_id: str) -> Browser | None:
        return next((b for b in self.browsers if b.id == browser_id), None)


def detect_for(os_name: str, env: Mapping[str, str], prefer: str) -> list[Browser]:
    """Browsers to manage: all detected ones, narrowed to ``prefer`` when one is configured."""
    browsers = detect_browsers(os_name, env, prefer=prefer)
    if prefer != "auto" and not env.get("CCSWAP_USER_DATA_DIR"):
        browsers = [b for b in browsers if b.id == prefer] or browsers
    return browsers


def refresh_browsers(app: App) -> list[str]:
    """Re-detect browsers (a long-running watcher would never see a new install otherwise).
    Returns the ids that appeared."""
    found = detect_for(app.os_name, app.env, str(app.store.load().config.get("browser", "auto")))
    new = [b for b in found if b.id not in app.engine.browsers]
    for b in new:
        app.engine.browsers[b.id] = b
        app.browsers.append(b)
    return [b.id for b in new]


def build_app(
    env: Mapping[str, str] | None = None,
    os_name: str | None = None,
    reporter: Reporter | None = None,
    prompter: Prompter | None = None,
    process: ProcessController | None = None,
    browsers: list[Browser] | None = None,
    ask: bool = True,
) -> App:
    """Create an :class:`App`. ``ask=False`` never prompts (``sync --yes``)."""
    e = os.environ if env is None else env
    os_name = os_name or paths.current_os()
    sd = paths.state_dir(os_name, e)
    store = StateStore(sd)
    cfg = store.load().config
    if browsers is None:
        browsers = detect_for(os_name, e, str(cfg.get("browser", "auto")))
    claude_json = paths.claude_json_path(e)
    reader = ActiveReader(claude_json)
    proc = process or SystemController(os_name, e)
    if prompter is None:
        prompter = (
            SystemPrompter(os_name, e, restart_on_timeout=bool(cfg.get("restart_on_timeout")))
            if ask and cfg.get("prompt", True)
            else NoPrompter()
        )
    snapshots = SnapshotStore(paths.snapshots_dir(sd))
    engine = Engine(store, snapshots, browsers, proc, reader.read, prompter, reporter)
    return App(e, os_name, sd, claude_json, store, snapshots, browsers, proc, reader, engine)
