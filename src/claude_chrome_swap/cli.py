"""Command line interface (``ccswap``)."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from collections.abc import Sequence
from typing import Any

from claude_chrome_swap import __version__, managed, report
from claude_chrome_swap import log as logmod
from claude_chrome_swap.accounts import AccountError, resolve_account
from claude_chrome_swap.app import App, build_app, refresh_browsers
from claude_chrome_swap.completion import SHELLS, render_completion
from claude_chrome_swap.engine import Status
from claude_chrome_swap.service import env_allowed, get_backend, service_env, watch_command
from claude_chrome_swap.session import profiles_in_session
from claude_chrome_swap.state import ConfigError, parse_config_value
from claude_chrome_swap.ui import help as ui_help
from claude_chrome_swap.ui import printer as ui
from claude_chrome_swap.ui.progress import make_reporter
from claude_chrome_swap.watcher import Watcher


class _RootParser(argparse.ArgumentParser):
    """Top-level parser: ``--help`` prints the cswap-style command list."""

    def format_help(self) -> str:
        return ui_help.plain_help(__version__)

    def print_help(self, file: Any = None) -> None:
        if file is None or file is sys.stdout:
            ui.out(ui_help.render_help(__version__))
        else:
            file.write(self.format_help())


def build_parser() -> argparse.ArgumentParser:
    p = _RootParser(prog="ccswap")
    p.add_argument("--version", action="version", version=f"ccswap {__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="<command>", parser_class=argparse.ArgumentParser)

    def add(name: str, help_: str, json_flag: bool = False) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_, description=help_)
        if json_flag:
            sp.add_argument("--json", action="store_true", help="machine-readable output")
        return sp

    add("list", "list known accounts and where each is signed in", True)
    add("status", "one-screen summary", True)
    sp = add(
        "sync",
        "make the browser match the active Claude Code account now (or your manual switch)",
        True,
    )
    sp.add_argument("-y", "--yes", action="store_true", help="restart the browser without asking")
    sp = add("switch", "put the extension on an account without changing Claude Code", True)
    sp.add_argument("account", help="number, email or cswap alias")
    sp.add_argument("-y", "--yes", action="store_true", help="restart the browser without asking")
    sp = add("watch", "run the foreground watcher (what the service runs)")
    sp.add_argument("--env", action="append", default=[], help=argparse.SUPPRESS)
    sp = add("profiles", "list or change the managed browser profiles", True)
    sp.add_argument("action", nargs="?", choices=["add", "remove"])
    sp.add_argument("name", nargs="?", help="profile directory or name, e.g. 'Profile 1'")
    add("browsers", "detected browsers and profiles with the extension", True)
    sp = add("forget", "delete saved sign-ins (extension + claude.ai cookies) for an account", True)
    sp.add_argument("account", nargs="?", help="number, email or cswap alias")
    sp.add_argument(
        "--purge", action="store_true",
        help="also delete the unlabelled copies and leftovers that still hold tokens",
    )  # fmt: skip
    sp.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    add("pause", "stop following account changes")
    add("resume", "follow account changes again")
    sp = add("config", "show or change settings")
    sp.add_argument("action", nargs="?", choices=["set"])
    sp.add_argument("key", nargs="?")
    sp.add_argument("value", nargs="?")
    sp = add("service", "manage the background service")
    sp.add_argument("action", choices=["install", "uninstall", "status", "logs"])
    sp.add_argument("-n", "--lines", type=int, default=50, help="log lines to show")
    sp.add_argument("-f", "--follow", action="store_true", help="keep printing new log lines")
    sp = add("completion", "print a shell completion script for bash, zsh or fish")
    sp.add_argument("shell", choices=list(SHELLS), help="shell the script is for")
    add("doctor", "check that everything is set up", True)
    return p


# ---------------------------------------------------------------- commands
def cmd_list(app: App, a: argparse.Namespace) -> int:
    rows = report.account_rows(app)
    if a.json:
        ui.out_json([_row_json(r) for r in rows])
    else:
        ui.out(ui.render_list(rows))
    return 0


def _row_json(r: report.AccountRow) -> dict[str, Any]:
    return {
        "index": r.index,
        "uuid": r.uuid,
        "email": r.email,
        "alias": r.alias,
        "active": r.active,
        "profiles": [{"ref": p.ref, "name": p.name, "state": p.state} for p in r.profiles],
    }


def cmd_status(app: App, a: argparse.Namespace) -> int:
    data = report.build_status(app)
    ui.out_json(data) if a.json else ui.out(ui.render_status(data))
    return 0


def _finish(res: Any, as_json: bool = False, reporter: Any = None) -> int:
    close = getattr(reporter, "close", None)
    if close is not None:
        close()  # stop the live steps first, or the result line makes them redraw
    ok = res.status in (Status.SWITCHED, Status.UP_TO_DATE, Status.NO_ACCOUNT, Status.DEFERRED)
    if as_json:
        ui.out_json(
            {
                "status": res.status.value,
                "ok": ok,
                "message": res.message,
                "target": res.target,
                "email": res.email,
                "outcomes": res.outcomes,
            }
        )
        return 0 if ok else 1
    line = res.message or res.status.value
    if res.status is Status.SWITCHED:
        notes = [f"{r}: {o}" for r, o in res.outcomes.items() if o.startswith("no saved")]
        ui.out(ui.ok_line(line))
        for n in notes:
            ui.out(ui.warn_line(n))
    elif ok:
        ui.out(ui.ok_line(line))
    else:
        ui.err(ui.bad_line(line))
    return 0 if ok else 1


def _manual_note(app: App) -> str | None:
    """Words for the user when ``sync`` is still honouring an earlier ``ccswap switch``."""
    manual = app.store.load().manual_target
    if not manual or not manual.get("uuid"):
        return None
    uuid, _ = app.reader.read()
    if manual.get("claude") != uuid:
        return None  # Claude Code moved on, so sync follows it again
    who = manual.get("email") or manual["uuid"]
    return (
        f"following your manual switch to {who} (`ccswap switch <Claude Code's account>` ends it)"
    )


def cmd_sync(env_app: App, a: argparse.Namespace) -> int:
    note = None if a.json else _manual_note(env_app)
    code = _finish(env_app.engine.sync(), a.json, env_app.engine.reporter)
    if note and code == 0:
        ui.out(ui.warn_line(note))
    return code


def cmd_switch(app: App, a: argparse.Namespace) -> int:
    try:
        acct = resolve_account(a.account, report.known_accounts(app))
    except AccountError as exc:
        ui.err(f"error: {exc}")
        return 2
    res = app.engine.sync(target=(acct.uuid, acct.email), force=True)
    return _finish(res, a.json, app.engine.reporter)


def cmd_watch(app: App, a: argparse.Namespace) -> int:
    logmod.setup_logging(app.state_dir, to_stderr=True)
    stop = {"flag": False}

    def _stop(*_: object) -> None:
        stop["flag"] = True

    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)
    launchd_log = app.state_dir / "launchd.log"

    def housekeeping() -> None:
        logmod.trim_file(launchd_log)
        for bid in refresh_browsers(app):
            logmod.get_logger().info("new browser detected: %s", bid)

    app.engine.in_session = profiles_in_session
    watcher = Watcher(app.engine, app.store, app.reader.read, housekeeping=housekeeping)
    return watcher.run(lambda: stop["flag"])


def cmd_profiles(app: App, a: argparse.Namespace) -> int:
    if a.action and not a.name:
        ui.err("error: profiles add/remove needs a profile directory or name, e.g. 'Profile 1'")
        return 2
    if a.action:
        try:
            bid, prof = managed.find_profile(app, a.name)
            if a.action == "add":
                managed.add_profile(app, bid, prof)
            else:
                managed.remove_profile(app, bid, prof)
        except managed.ManageError as exc:
            ui.err(f"error: {exc}")
            return 2
    rows = managed.profile_rows(app)
    if a.json:
        ui.out_json(rows)
    else:
        ui.out(ui.render_profiles(rows))
    return 0


def cmd_browsers(app: App, a: argparse.Namespace) -> int:
    data = report.build_browsers(app)
    ui.out_json(data) if a.json else ui.out(ui.render_browsers(data))
    return 0


def _forget_report(a: argparse.Namespace, removed: int | None, purged: int | None) -> None:
    if a.json:
        ui.out_json({"removed": removed, "purged": purged})
        return
    if removed is not None:
        ui.out(ui.ok_line(f"removed {removed} saved sign-in(s) for {a.label}"))
    if purged is not None:
        ui.out(ui.ok_line(f"removed {purged} unlabelled copy(ies)"))


def cmd_forget(app: App, a: argparse.Namespace) -> int:
    if a.account is None and not a.purge:
        ui.err("error: forget needs an account (or --purge for unlabelled copies)")
        return 2
    if a.account is None:
        _forget_report(a, None, app.snapshots.purge_unlabelled())
        return 0
    try:
        acct = resolve_account(a.account, report.known_accounts(app))
    except AccountError as exc:
        ui.err(f"error: {exc}")
        return 2
    if not a.yes and not a.json and sys.stdin.isatty():
        reply = input(f"Delete saved sign-ins for {acct.label}? [y/N] ")
        if reply.strip().lower() not in ("y", "yes"):
            ui.out("cancelled")
            return 1
    a.label = acct.label
    n = managed.forget_account(app, acct)
    m = app.snapshots.purge_unlabelled() if a.purge else None
    _forget_report(a, n, m)
    if not a.purge and not a.json:
        left = len(app.snapshots.unlabelled())
        if left:
            ui.out(f"{left} unlabelled copy(ies) remain; `ccswap forget --purge` deletes them")
    return 0


def cmd_pause(app: App, a: argparse.Namespace) -> int:
    paused = managed.set_paused(app, a.cmd == "pause")
    ui.out(ui.ok_line(f"watcher {'paused' if paused else 'resumed'}"))
    return 0


def cmd_config(app: App, a: argparse.Namespace) -> int:
    state = app.store.load()
    if a.action == "set":
        if not a.key or a.value is None:
            ui.err("error: usage: ccswap config set KEY VALUE")
            return 2
        try:
            value = parse_config_value(a.key, a.value)
        except ConfigError as exc:
            ui.err(f"error: {exc}")
            return 2
        key = a.key
        state = app.store.update(lambda st: st.config.__setitem__(key, value))
    ui.out(ui.render_config(state.config))
    return 0


def cmd_service(app: App, a: argparse.Namespace) -> int:
    backend = get_backend(app.os_name)
    try:
        if a.action == "install":
            ui.out(
                ui.ok_line(
                    backend.install(
                        watch_command(windowless=True), app.state_dir, service_env(app.env)
                    )
                )
            )
        elif a.action == "uninstall":
            ui.out(ui.ok_line(backend.uninstall()))
        elif a.action == "status":
            st = backend.status()
            word = (
                "running"
                if st.running
                else ("installed, not running" if st.installed else "not installed")
            )
            ui.out(f"{backend.name}: {word}" + (f" ({st.detail})" if st.detail else ""))
            return 0 if st.running else 1
        else:
            log_path = app.state_dir / "ccswap.log"
            lines = logmod.tail(log_path, a.lines)
            ui.out("\n".join(lines) if lines else "no log yet")
            if a.follow:
                logmod.follow(log_path, ui.out)
    except RuntimeError as exc:
        ui.err(ui.bad_line(str(exc)))
        return 1
    return 0


def cmd_completion(app: App, a: argparse.Namespace) -> int:
    ui.out_raw(render_completion(a.shell))
    return 0


def cmd_doctor(app: App, a: argparse.Namespace) -> int:
    checks = report.build_doctor(app)
    ui.out_json(report.to_json_checks(checks)) if a.json else ui.out(ui.render_doctor(checks))
    return 1 if any(c.status == "fail" for c in checks) else 0


COMMANDS = {
    "list": cmd_list, "status": cmd_status, "sync": cmd_sync, "switch": cmd_switch,
    "watch": cmd_watch, "profiles": cmd_profiles, "browsers": cmd_browsers,
    "forget": cmd_forget, "pause": cmd_pause, "resume": cmd_pause, "config": cmd_config,
    "service": cmd_service, "doctor": cmd_doctor, "completion": cmd_completion,
}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    ui.ensure_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd is None:
        return _no_command(parser)
    _apply_service_env(getattr(args, "env", []))
    quiet = args.cmd in ("sync", "switch") and getattr(args, "yes", False)
    as_json = bool(getattr(args, "json", False))
    reporter = make_reporter() if args.cmd in ("sync", "switch") and not as_json else None
    app = build_app(reporter=reporter, ask=not quiet)
    logmod.setup_logging(app.state_dir)
    try:
        return COMMANDS[args.cmd](app, args)
    except KeyboardInterrupt:
        return 130
    finally:
        if reporter is not None:
            reporter.close()


def _apply_service_env(pairs: Sequence[str]) -> None:
    """``watch --env KEY=VALUE``: the environment a Windows task cannot carry itself."""
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if sep and env_allowed(key):
            os.environ[key] = value


def _no_command(parser: argparse.ArgumentParser) -> int:
    """No arguments: the interactive screen on a terminal, else the help."""
    if sys.stdout.isatty() and sys.stdin.isatty():
        from claude_chrome_swap.ui.tui import run_tui

        return run_tui(build_app())
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
