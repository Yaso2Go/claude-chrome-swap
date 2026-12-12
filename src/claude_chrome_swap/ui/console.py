"""One place that decides whether output is coloured, and builds the Rich console."""

from __future__ import annotations

import os
import sys
from typing import Any

from rich.console import Console


def styled(stream: Any = None) -> bool:
    """True when colour/animation is wanted: a real terminal, no NO_COLOR, not TERM=dumb."""
    if os.environ.get("NO_COLOR", ""):
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    target = stream if stream is not None else sys.stdout
    try:
        return bool(target.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def make_console(stderr: bool = False) -> Console:
    """A console for the current stdout/stderr; plain text (no escape codes) unless styled."""
    stream = sys.stderr if stderr else sys.stdout
    on = styled(stream)
    return Console(
        file=stream,
        color_system="auto" if on else None,
        force_terminal=on or None,
        highlight=False,
        markup=False,
        emoji=False,
        soft_wrap=True,
        legacy_windows=False,
    )
