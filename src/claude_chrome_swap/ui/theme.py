"""Colours and glyphs shared by the CLI printer and the TUI.

The warm terracotta accent, soft greys and desaturated status colours follow the
look of claude-swap (cswap) by realiti4, so both tools feel like one family.
Adapted from claude-swap (MIT): palette values only. https://github.com/realiti4/claude-swap
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    accent: str
    foreground: str
    muted: str
    background: str
    surface: str
    panel: str
    ok: str
    warn: str
    bad: str


DARK = Palette(
    accent="#d7875f",  # warm terracotta (xterm 173)
    foreground="#e8e4de",
    muted="#8a8a8a",
    background="#141414",
    surface="#1e1e1e",
    panel="#262626",
    ok="#87af87",
    warn="#d7af5f",
    bad="#d75f5f",
)

LIGHT = Palette(
    accent="#954c2a",
    foreground="#2b2723",
    muted="#635d55",
    background="#faf7f2",
    surface="#efeae1",
    panel="#e2dbcf",
    ok="#3d6b3d",
    warn="#795911",
    bad="#ad3128",
)

DOT = "●"
MID = "├"
END = "└"
OK = "✓"
BAD = "✗"
WARN = "!"
ASCII_GLYPHS = {DOT: "*", MID: "|-", END: "`-", OK: "OK", BAD: "x", WARN: "!"}


def theme_name() -> str:
    """``dark`` (default) or ``light``; set CCSWAP_THEME=light on light terminals."""
    return "light" if os.environ.get("CCSWAP_THEME", "").strip().lower() == "light" else "dark"


def palette() -> Palette:
    return LIGHT if theme_name() == "light" else DARK
