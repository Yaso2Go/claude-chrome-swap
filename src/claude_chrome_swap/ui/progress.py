"""The switch "animation": a live spinner over the steps of a sign-in swap.

    ✓ Closing Chrome
    ✓ Saving sign-in for you@example.com
    ⠋ Restoring sign-in for me@example.org

Plain one-line-per-step output is used instead when stdout is not a terminal or
NO_COLOR is set. Styled after claude-swap (cswap)'s step output (MIT).
"""

from __future__ import annotations

from rich.console import Group
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from claude_chrome_swap.ui import printer
from claude_chrome_swap.ui.console import make_console, styled
from claude_chrome_swap.ui.theme import OK


class LiveReporter:
    """Reporter (see :class:`claude_chrome_swap.engine.Reporter`) with a Rich live spinner."""

    def __init__(self) -> None:
        self._done: list[Text] = []
        self._current: str | None = None
        self._live: Live | None = None

    # -- engine API
    def step(self, text: str) -> None:
        self._finish_current()
        self._current = text
        self._ensure_live()
        self._refresh()

    def done(self, text: str) -> None:
        self._finish_current()
        self._done.append(printer.ok_line(text))
        self._refresh()

    def warn(self, text: str) -> None:
        self._finish_current()
        self._done.append(printer.warn_line(text))
        self._refresh()

    def close(self) -> None:
        """Stop the spinner and leave the finished steps on screen."""
        self._finish_current()
        if self._live is not None:
            self._refresh()
            self._live.stop()
            self._live = None

    # -- internals
    def _finish_current(self) -> None:
        if self._current is not None:
            line = Text()
            line.append(f"{OK} ", style=printer.style_of("ok"))
            line.append(self._current, style=printer.style_of("muted"))
            self._done.append(line)
            self._current = None

    def _ensure_live(self) -> None:
        if self._live is None:
            self._live = Live(
                self._render(), console=make_console(), refresh_per_second=12, transient=False
            )
            self._live.start()

    def _render(self) -> Group:
        rows: list = list(self._done)
        if self._current is not None:
            spinner = Spinner("dots", text=Text(self._current), style=printer.style_of("accent"))
            rows.append(spinner)
        return Group(*rows)

    def _refresh(self) -> None:
        if self._live is not None:
            self._live.update(self._render(), refresh=True)


def make_reporter() -> printer.PlainReporter | LiveReporter:
    """The animated reporter on a colour terminal, the plain one everywhere else."""
    return LiveReporter() if styled() else printer.PlainReporter()


__all__ = ["LiveReporter", "make_reporter"]
