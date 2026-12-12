"""Terminal output: plain vs styled, help layout, the switch animation, engine step order."""

from __future__ import annotations

import io
from collections.abc import Callable

import pytest

from claude_chrome_swap import cli, report
from claude_chrome_swap.ui import console, printer, progress
from claude_chrome_swap.ui import help as ui_help
from tests.conftest import World
from tests.helpers import UUID_A, UUID_B

ESC = "\x1b["


class FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def tty(monkeypatch: pytest.MonkeyPatch) -> Callable[[], FakeTTY]:
    """Call inside the test: pytest re-installs its capture stream after fixtures run."""

    def install() -> FakeTTY:
        stream = FakeTTY()
        monkeypatch.setattr("sys.stdout", stream)
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.setenv("COLORTERM", "truecolor")
        return stream

    return install


def rows() -> list[report.AccountRow]:
    return [
        report.AccountRow(
            1, UUID_A, "you@example.com", "work", True,
            [report.ProfileLine("chrome/Default", "Personal", "signed in"),
             report.ProfileLine("chrome/Profile 1", "Work", "saved")],
        ),
        report.AccountRow(2, UUID_B, None, None, False,
                          [report.ProfileLine("chrome/Default", "Personal", "-")]),
    ]  # fmt: skip


def test_styled_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    assert console.styled(FakeTTY()) is True
    assert console.styled(io.StringIO()) is False  # a pipe or file
    monkeypatch.setenv("NO_COLOR", "1")
    assert console.styled(FakeTTY()) is False
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("TERM", "dumb")
    assert console.styled(FakeTTY()) is False


def test_list_is_plain_text_when_piped(capsys: pytest.CaptureFixture[str]) -> None:
    printer.out(printer.render_list(rows()))
    text = capsys.readouterr().out
    assert ESC not in text
    assert text.splitlines()[0] == "Accounts:"
    assert "  1: you@example.com (work)  ● active" in text
    assert "├ chrome/Default (Personal)  signed in" in text
    assert "└ chrome/Profile 1 (Work)  saved" in text
    assert "  2: " + UUID_B in text


def test_list_is_coloured_on_a_terminal(tty: Callable[[], FakeTTY]) -> None:
    stream = tty()
    printer.out(printer.render_list(rows()))
    text = stream.getvalue()
    assert ESC in text
    assert "● active" in text and "├" in text and "└" in text


def test_no_color_keeps_a_terminal_plain(
    tty: Callable[[], FakeTTY], monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = tty()
    monkeypatch.setenv("NO_COLOR", "1")
    printer.out(printer.render_list(rows()))
    printer.out(printer.render_status(_status()))
    assert ESC not in stream.getvalue()
    assert "claude code" in stream.getvalue()


def _status() -> dict:
    return {
        "version": "0.1.0",
        "active": {"uuid": UUID_A, "email": "you@example.com"},
        "paused": False,
        "service": {"installed": True, "running": True, "detail": ""},
        "browsers": [{"id": "chrome", "name": "Google Chrome", "running": False, "pid": None}],
        "profiles": [
            {"ref": "chrome/Default", "name": "Personal", "account": UUID_A,
             "email": "you@example.com", "state": "ok", "saved": []}
        ],
    }  # fmt: skip


def test_status_panel_on_a_terminal(tty: Callable[[], FakeTTY]) -> None:
    stream = tty()
    printer.out(printer.render_status(_status()))
    boxed = stream.getvalue()
    assert "╭" in boxed and "ccswap 0.1.0" in boxed and "you@example.com" in boxed


def test_status_is_plain_when_piped(capsys: pytest.CaptureFixture[str]) -> None:
    printer.out(printer.render_status(_status()))
    text = capsys.readouterr().out
    assert ESC not in text and "╭" not in text
    assert "claude code" in text and "watcher" in text and "service" in text


def test_help_layout(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    text = capsys.readouterr().out
    assert text.startswith("usage: ccswap <command> [options]")
    assert "Commands:" in text and "Options:" in text
    assert "ccswap switch <num|email|alias>" in text
    assert "claude-swap (cswap) by realiti4" in text
    assert ESC not in text


def test_every_cli_command_is_in_the_help() -> None:
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.dest == "cmd")
    text = ui_help.plain_help("0")
    for name in sub.choices:
        assert f"ccswap {name}" in text, name


def test_plain_reporter_when_piped() -> None:
    assert isinstance(progress.make_reporter(), printer.PlainReporter)


def test_live_reporter_on_a_terminal(tty: Callable[[], FakeTTY]) -> None:
    stream = tty()
    rep = progress.make_reporter()
    assert isinstance(rep, progress.LiveReporter)
    for step in ("Closing Google Chrome", "Saving sign-in for a@example.com"):
        rep.step(step)
    rep.warn("careful")
    rep.close()
    rep.close()  # idempotent
    text = stream.getvalue()
    assert "Closing Google Chrome" in text and "Saving sign-in for a@example.com" in text
    assert "✓" in text and "careful" in text


def test_plain_reporter_lines(capsys: pytest.CaptureFixture[str]) -> None:
    rep = printer.PlainReporter()
    rep.step("Closing Google Chrome")
    rep.done("extension now follows you@example.com")
    out = capsys.readouterr().out
    assert "  - Closing Google Chrome..." in out
    assert "✓ extension now follows you@example.com" in out


class Recorder:
    def __init__(self) -> None:
        self.steps: list[str] = []

    def step(self, text: str) -> None:
        self.steps.append(text)

    def done(self, text: str) -> None: ...
    def warn(self, text: str) -> None: ...


def test_engine_reports_the_switch_steps_in_order(world: World) -> None:
    world.profile("Default", UUID_A)
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_B, "me@example.org")
    world.proc.running = True
    rec = Recorder()
    world.engine.reporter = rec
    world.store.save(_with_email(world, UUID_A, "you@example.com"))
    world.engine.sync()
    assert rec.steps[0].startswith("Closing ")
    assert rec.steps[1:-1] == [
        "Saving sign-in for you@example.com",
        "Clearing sign-in, sign in once as me@example.org",
    ]
    assert rec.steps[-1].startswith("Reopening ")


def test_engine_says_restoring_when_a_sign_in_is_saved(world: World) -> None:
    world.profile("Default", UUID_A)
    world.manage("Default", holds={"Default": UUID_A})
    world.active(UUID_B, "me@example.org")
    world.engine.sync()  # A saved, B has none
    world.active(UUID_A, "you@example.com")
    rec = Recorder()
    world.engine.reporter = rec
    world.engine.sync()
    assert "Restoring sign-in for you@example.com" in rec.steps


def _with_email(world: World, uuid: str, email: str):
    state = world.store.load()
    state.emails[uuid] = email
    return state


def test_log_file_is_private_and_rollover_failures_are_swallowed(tmp_path):
    import logging
    import os
    import sys

    from claude_chrome_swap import log as logmod

    logger = logging.getLogger("ccswap")
    before = list(logger.handlers)
    logmod.setup_logging(tmp_path)
    try:
        target = tmp_path / "ccswap.log"
        if sys.platform != "win32":
            assert os.stat(target).st_mode & 0o077 == 0
        handler = next(h for h in logger.handlers if getattr(h, "_ccswap", False))
        handler.rotator = lambda s, d: (_ for _ in ()).throw(PermissionError("in use"))
        handler.doRollover()  # must not raise
        handler.handleError(logging.makeLogRecord({}))
    finally:
        for h in list(logger.handlers):
            if h not in before:
                logger.removeHandler(h)
                h.close()
