"""The top-level ``ccswap --help`` screen, laid out like ``cswap help``.

Adapted from claude-swap (MIT): the "Commands:" two-column list under a short
usage line. https://github.com/realiti4/claude-swap
"""

from __future__ import annotations

from rich.console import Console, Group, RenderableType
from rich.text import Text

from claude_chrome_swap.ui.printer import style_of

TAGLINE = "Keep Claude in Chrome signed in as the account Claude Code is using."

COMMANDS: list[tuple[str, str]] = [
    ("ccswap", "open the interactive screen"),
    ("ccswap list", "list accounts and where each one is signed in"),
    ("ccswap status", "one-screen summary (--json)"),
    ("ccswap sync [-y]", "make the browser match the active Claude Code account now"),
    ("ccswap switch <num|email|alias>", "put the extension on an account (Claude Code unchanged)"),
    ("ccswap watch", "run the foreground watcher (what the service runs)"),
    ("ccswap profiles", "list the browser profiles that have the extension"),
    ("ccswap profiles add <name>", "follow the account in a profile"),
    ("ccswap profiles remove <name>", "stop following a profile"),
    ("ccswap browsers", "detected browsers and their profiles"),
    (
        "ccswap forget <num|email|alias>",
        "delete the saved sign-ins (extension + claude.ai login) of an account",
    ),
    ("ccswap pause", "stop following account changes"),
    ("ccswap resume", "follow account changes again"),
    ("ccswap config [set KEY VALUE]", "show or change settings"),
    ("ccswap service install", "start ccswap at login (also: uninstall, status, logs)"),
    ("ccswap completion <bash|zsh|fish>", "print a shell completion script"),
    ("ccswap doctor", "check that everything is set up"),
]

OPTIONS: list[tuple[str, str]] = [
    ("-h, --help", "show this help"),
    ("--version", "show the version"),
]

NOTES = [
    "Accounts can be named by number (see `ccswap list`), email or cswap alias.",
    "Output is plain text when piped or when NO_COLOR is set.",
    "Inspired by claude-swap (cswap) by realiti4: https://github.com/realiti4/claude-swap",
]


def _row(left: str, right: str, width: int) -> Text:
    return Text.assemble("  ", (f"{left:<{width}}", style_of("accent")), right)


def render_help(version: str) -> RenderableType:
    width = max(len(c) for c, _ in COMMANDS) + 2
    lines: list[Text] = [
        Text.assemble(("usage: ", style_of("bold")), "ccswap <command> [options]"),
        Text(""),
        Text.assemble((f"ccswap {version}", style_of("accent")), f"  {TAGLINE}"),
        Text(""),
        Text("Commands:", style=style_of("bold")),
    ]
    lines += [_row(c, d, width) for c, d in COMMANDS]
    lines += [Text(""), Text("Options:", style=style_of("bold"))]
    lines += [_row(c, d, width) for c, d in OPTIONS]
    lines.append(Text(""))
    lines += [Text(n, style=style_of("muted")) for n in NOTES]
    return Group(*lines)


def plain_help(version: str) -> str:
    """The same screen as undecorated text (argparse's ``format_help``)."""
    console = Console(width=200, color_system=None, force_terminal=False, markup=False)
    with console.capture() as cap:
        console.print(render_help(version))
    return cap.get()
