"""The interactive screen launched by a bare ``ccswap``.

Accounts x profiles grid, saved sign-ins, service state and a log of what a sync
did. Keys: s sync now, p pause/resume, a/r add/remove profile, f forget, q quit.

Look and layout adapted from claude-swap's Textual TUI (MIT, realiti4): flat dark
surface, one terracotta accent, left-bar row highlight, flat modal buttons.
https://github.com/realiti4/claude-swap
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.theme import Theme
from textual.widgets import DataTable, Footer, RichLog, Static

from claude_chrome_swap import __version__, managed, report
from claude_chrome_swap.accounts import Account
from claude_chrome_swap.app import App as Core
from claude_chrome_swap.engine import Status, SyncResult
from claude_chrome_swap.prompt import NoPrompter
from claude_chrome_swap.state import split_ref
from claude_chrome_swap.ui.theme import DARK, DOT, LIGHT, OK, WARN, Palette, theme_name
from claude_chrome_swap.ui.tui_modals import ConfirmModal, PickModal

_OK_STATUSES = (Status.SWITCHED, Status.UP_TO_DATE, Status.NO_ACCOUNT)


def _theme(name: str, p: Palette, dark: bool) -> Theme:
    return Theme(
        name=name,
        primary=p.accent,
        secondary=p.muted,
        accent=p.accent,
        foreground=p.foreground,
        background=p.background,
        surface=p.surface,
        panel=p.panel,
        success=p.ok,
        warning=p.warn,
        error=p.bad,
        dark=dark,
        variables={"footer-key-foreground": p.accent, "block-cursor-text-style": "none"},
    )


@dataclass
class TuiData:
    """Everything one refresh of the screen needs, gathered off the UI thread."""

    status: dict[str, Any]
    rows: list[report.AccountRow]


def gather(core: Core) -> TuiData:
    return TuiData(report.build_status(core), report.account_rows(core))


class TuiReporter:
    """Engine reporter that writes the steps of a sync into the TUI log."""

    def __init__(self) -> None:
        self.sink: Callable[[str, str], None] | None = None

    def _emit(self, text: str, kind: str) -> None:
        if self.sink is not None:
            self.sink(text, kind)

    def step(self, text: str) -> None:
        self._emit(f"{text}...", "step")

    def done(self, text: str) -> None:
        self._emit(text, "ok")

    def warn(self, text: str) -> None:
        self._emit(text, "warn")


class TuiApp(App[int]):
    TITLE = "ccswap"
    BINDINGS = [
        Binding("s", "sync", "Sync now"),
        Binding("p", "pause", "Pause/resume"),
        Binding("a", "add_profile", "Add profile"),
        Binding("r", "remove_profile", "Remove profile"),
        Binding("f", "forget", "Forget"),
        Binding("q", "quit", "Quit"),
    ]
    CSS = """
    Screen { background: $background; }
    #brand { height: auto; padding: 1 3 0 3; }
    #status { height: auto; padding: 0 3 1 3; border-bottom: solid $panel; }
    .section { height: 1; margin-top: 1; padding: 0 3; color: $secondary; }
    #grid { height: auto; max-height: 14; margin: 0 2; background: $background;
            scrollbar-size-vertical: 1; }
    #grid > .datatable--cursor { background: $surface; color: $foreground; text-style: none; }
    #grid > .datatable--header { background: $background; color: $secondary; text-style: none; }
    #saved { height: auto; padding: 0 3; }
    #empty { height: auto; padding: 1 3; color: $secondary; }
    #log { height: 1fr; margin: 0 2; border-top: solid $panel; background: $background;
           scrollbar-size-vertical: 1; }
    PickModal, ConfirmModal { align: center middle; background: $background 60%; }
    .modal-box { width: 64; max-width: 90%; height: auto; max-height: 80%;
                 background: $surface; border: round $panel; padding: 1 2; }
    .modal-title { text-style: bold; color: $primary; margin-bottom: 1; }
    .modal-body { color: $foreground; margin-bottom: 1; }
    .modal-hint { height: 1; margin-top: 1; color: $secondary; }
    .modal-buttons { height: auto; align-horizontal: right; margin-top: 1; }
    .modal-buttons Button { border: none; height: 1; min-width: 12; padding: 0 2;
                            margin-left: 2; background: $panel; color: $foreground;
                            text-style: none; }
    .modal-buttons Button:focus { background: $primary; color: $background; text-style: bold; }
    OptionList { background: $surface; border: none; max-height: 14; }
    """

    def __init__(self, core: Core, reporter: TuiReporter | None = None) -> None:
        super().__init__()
        self.core = core
        self.reporter = reporter or TuiReporter()
        self.reporter.sink = self.log_line
        # An explicit key press is the consent: never pop a desktop dialog from the TUI.
        core.engine.reporter = self.reporter
        core.engine.prompter = NoPrompter()
        self.data: TuiData | None = None
        self.busy = False
        self._ui_thread = threading.get_ident()

    # ------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Static(id="brand")
        yield Static(id="status")
        yield Static("Accounts and profiles", classes="section")
        with Vertical():
            yield DataTable(id="grid", cursor_type="row", zebra_stripes=False)
            yield Static(id="empty")
        yield Static("Saved sign-ins", classes="section")
        yield Static(id="saved")
        yield Static("Activity", classes="section")
        yield RichLog(id="log", wrap=True, markup=False, highlight=False)
        yield Footer()

    def on_mount(self) -> None:
        self._ui_thread = threading.get_ident()
        dark = theme_name() == "dark"
        self.register_theme(_theme("ccswap-dark", DARK, True))
        self.register_theme(_theme("ccswap-light", LIGHT, False))
        self.theme = "ccswap-dark" if dark else "ccswap-light"
        self.query_one("#grid", DataTable).focus()
        self.refresh_data()
        interval = max(1, int(self.core.store.load().config.get("poll_seconds", 3))) * 2
        self.set_interval(interval, self.refresh_data)

    # ------------------------------------------------------------ data
    def refresh_data(self) -> None:
        def work() -> None:
            self._call_ui(self._apply, gather(self.core))

        self.run_worker(work, thread=True, group="refresh", exclusive=True)

    def _call_ui(self, fn: Callable[..., Any], *args: Any) -> None:
        if threading.get_ident() == self._ui_thread:
            fn(*args)
        else:
            self.call_from_thread(fn, *args)

    def _apply(self, data: TuiData) -> None:
        self.data = data
        p = DARK if theme_name() == "dark" else LIGHT
        self._render_status(data, p)
        self._render_grid(data, p)
        self._render_saved(data, p)

    def _render_status(self, data: TuiData, p: Palette) -> None:
        st = data.status
        active = st["active"]
        brand = Text.assemble((f"ccswap {__version__}", f"bold {p.accent}"))
        brand.append("  keep Claude in Chrome on the account Claude Code uses", style=p.muted)
        self.query_one("#brand", Static).update(brand)

        svc = st["service"]
        svc_word = "running" if svc["running"] else "installed" if svc["installed"] else "off"
        svc_style = p.ok if svc["running"] else p.muted
        line = Text()
        if active:
            line.append(f"{DOT} ", style=f"bold {p.accent}")
            line.append(active["email"] or active["uuid"])
        else:
            line.append("API key / not signed in", style=p.muted)
        line.append("   watcher ", style=p.muted)
        line.append("paused" if st["paused"] else "on", style=p.warn if st["paused"] else p.ok)
        line.append("   service ", style=p.muted)
        line.append(svc_word, style=svc_style)
        for b in st["browsers"]:
            line.append(f"   {b['name'].lower()} ", style=p.muted)
            line.append("running" if b["running"] else "closed", style=p.ok if b["running"] else "")
        if self.busy:
            line.append("   syncing...", style=p.accent)
        self.query_one("#status", Static).update(line)

    def _render_grid(self, data: TuiData, p: Palette) -> None:
        table = self.query_one("#grid", DataTable)
        keep = table.cursor_row
        table.clear(columns=True)
        cols = data.status["profiles"]
        empty = self.query_one("#empty", Static)
        if not data.rows or not cols:
            table.display = False
            empty.display = True
            hint = (
                "No profile is managed yet. Press a to add one."
                if not cols
                else "No accounts known yet. Sign in with Claude Code, then press s."
            )
            empty.update(Text(hint))
            return
        table.display = True
        empty.display = False
        table.add_column("")
        for c in cols:
            table.add_column(Text(f"{c['name']}", style=p.muted), key=c["ref"])
        for row in data.rows:
            label = Text(f"{row.index}  ")
            label.append(row.email or row.uuid)
            if row.alias:
                label.append(f" ({row.alias})", style=p.muted)
            if row.active:
                label.append(f"  {DOT}", style=f"bold {p.accent}")
            cells: list[Text] = [label]
            for c in cols:
                state = next((x.state for x in row.profiles if x.ref == c["ref"]), "-")
                cells.append(_state_cell(state, p))
            table.add_row(*cells, key=row.uuid)
        if table.row_count:
            table.move_cursor(row=min(keep, table.row_count - 1))

    def _render_saved(self, data: TuiData, p: Palette) -> None:
        out = Text()
        for row in data.rows:
            saved = [x.ref for x in row.profiles if x.state in ("saved", "signed in")]
            out.append(f"{row.email or row.uuid}", style="")
            out.append("  ")
            out.append(", ".join(saved) if saved else "none", style=p.muted)
            out.append("\n")
        self.query_one("#saved", Static).update(out if data.rows else Text("none", style=p.muted))

    def log_line(self, text: str, kind: str) -> None:
        def write() -> None:
            p = DARK if theme_name() == "dark" else LIGHT
            style = {"ok": p.ok, "warn": p.warn, "bad": p.bad, "step": p.muted}.get(kind, "")
            glyph = {"ok": OK, "warn": WARN, "bad": "x"}.get(kind, " ")
            self.query_one("#log", RichLog).write(Text(f"{glyph} {text}", style=style))

        self._call_ui(write)

    # ------------------------------------------------------------ actions
    def _selected(self) -> Account | None:
        table = self.query_one("#grid", DataTable)
        if self.data is None or not table.row_count:
            return None
        row = self.data.rows[min(table.cursor_row, len(self.data.rows) - 1)]
        return Account(row.uuid, row.email, row.alias)

    def action_sync(self) -> None:
        if self.busy:
            self.notify("A sync is already running.", severity="warning")
            return
        self.busy = True
        self.log_line("Syncing with the active Claude Code account", "step")

        def work() -> None:
            try:
                result = self.core.engine.sync()
            except Exception as exc:  # keep the UI alive whatever the engine hit
                result = SyncResult(Status.FAILED, str(exc))
            self._call_ui(self._after_sync, result)

        self.run_worker(work, thread=True, group="sync")

    def _after_sync(self, result: SyncResult) -> None:
        self.busy = False
        ok = result.status in _OK_STATUSES
        text = result.message or result.status.value
        self.log_line(text, "ok" if ok else "bad")
        self.notify(text, severity="information" if ok else "error")
        for r, outcome in result.outcomes.items():
            if outcome.startswith("no saved"):
                self.log_line(f"{r}: {outcome}", "warn")
        self.refresh_data()

    def action_pause(self) -> None:
        paused = managed.set_paused(self.core, not self.core.store.load().paused)
        self.log_line("watcher paused" if paused else "watcher resumed", "ok")
        self.refresh_data()

    def action_add_profile(self) -> None:
        rows = [
            r for r in managed.profile_rows(self.core) if r["has_extension"] and not r["managed"]
        ]
        if not rows:
            self.notify("No other profile with Claude in Chrome found.", severity="warning")
            return
        options = [(str(r["ref"]), f"{r['ref']}  ({r['name']})") for r in rows]
        self.push_screen(PickModal("Add a profile to follow", options), self._on_add)

    def _on_add(self, value: str | None) -> None:
        if value:
            self._run_manage(
                lambda: managed.add_profile(self.core, *split_ref(value)), "now following"
            )

    def action_remove_profile(self) -> None:
        rows = [r for r in managed.profile_rows(self.core) if r["managed"]]
        if not rows:
            self.notify("No profile is managed.", severity="warning")
            return
        options = [(str(r["ref"]), f"{r['ref']}  ({r['name']})") for r in rows]
        self.push_screen(PickModal("Stop following a profile", options), self._on_remove)

    def _on_remove(self, value: str | None) -> None:
        if value:
            self._run_manage(
                lambda: managed.remove_profile(self.core, *split_ref(value)), "no longer following"
            )

    def action_forget(self) -> None:
        acct = self._selected()
        if acct is None:
            self.notify("No account selected.", severity="warning")
            return
        body = f"Delete the saved sign-ins for {acct.label}? You will have to sign in again."
        self.push_screen(
            ConfirmModal("Forget account", body, yes_label="Forget"),
            lambda yes: self._on_forget(acct, bool(yes)),
        )

    def _on_forget(self, acct: Account, yes: bool) -> None:
        if yes:
            n = managed.forget_account(self.core, acct)
            self.log_line(f"removed {n} saved sign-in(s) for {acct.label}", "ok")
            self.refresh_data()

    def _run_manage(self, fn: Callable[[], str], verb: str) -> None:
        try:
            r = fn()
        except managed.ManageError as exc:
            self.notify(str(exc), severity="error")
            self.log_line(str(exc), "bad")
            return
        self.log_line(f"{verb} {r}", "ok")
        self.refresh_data()


def _state_cell(state: str, p: Palette) -> Text:
    if state == "signed in":
        return Text(f"{DOT} signed in", style=p.ok)
    if state == "waiting for sign-in":
        return Text(f"{DOT} sign in once", style=p.warn)
    if state == "saved":
        return Text("saved", style=p.muted)
    return Text("-", style="dim")


def run_tui(core: Core) -> int:
    """Run the screen until the user quits. Returns the process exit code."""
    result = TuiApp(core).run()
    return int(result or 0)
