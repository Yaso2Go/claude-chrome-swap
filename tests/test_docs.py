"""The troubleshooting page stays linked, covers the four cases, and quotes doctor lines
that the code still produces (no network, no browser, no real home directory)."""

from __future__ import annotations

import re
from pathlib import Path

from claude_chrome_swap.prompt import NO_DISPLAY_PROBLEM

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "TROUBLESHOOTING.md"
REPORT_SRC = ROOT / "src" / "claude_chrome_swap" / "report.py"
PROMPT_SRC = ROOT / "src" / "claude_chrome_swap" / "prompt.py"


def page() -> str:
    return PAGE.read_text(encoding="utf-8")


def test_readme_links_the_troubleshooting_page() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "## Troubleshooting" in readme
    assert "[TROUBLESHOOTING.md](TROUBLESHOOTING.md)" in readme
    assert "contains no tokens or cookies" in readme


def test_page_covers_each_case_with_its_fix_command() -> None:
    text = page()
    for heading in (
        "Claude in Chrome shows signed out after a switch",
        "Chrome did not reopen, or reopened without the last session",
        "The desktop prompt does not appear",
        "Several Chrome profiles: only some follow the account",
    ):
        assert heading in text
    for command in (
        "ccswap doctor",
        "sign in to claude.ai",  # first use of an account in a profile: sign in once
        "ccswap config set restore_session true",
        "ccswap config set prompt false",
        'ccswap profiles add "Profile 1"',
        "ccswap service logs",
    ):
        assert command in text
    assert "open an issue" in text
    assert "contains no tokens or cookies" in text


def test_quoted_doctor_lines_are_still_produced_by_the_code() -> None:
    text = page()
    report = REPORT_SRC.read_text(encoding="utf-8")
    prompt = PROMPT_SRC.read_text(encoding="utf-8")
    # Full lines as printed by `ccswap doctor` (rendered as "<name>: <detail>" in ui/printer.py).
    for line in (
        "web login missing: sign in to claude.ai in this profile",
        "web login expired: sign in to claude.ai again",
        "stale (web login expired or not saved)",
        "sign in again once after switching to them",
        "not found; restarts will fail",
        "Continue running background apps when the browser is closed' (and Edge "
        "startup boost) or ccswap must end the idle background process",
        "notify-send missing; restarts will not ask first",
        "notify-send has no action buttons and zenity is missing, so every prompt "
        "would mean 'later'; install zenity or run `ccswap config set prompt false`",
        "none (run `ccswap profiles add NAME`)",
        NO_DISPLAY_PROBLEM,
    ):
        assert line in text
    # The same wording, still in the code that produces it. Some details are built from
    # several adjacent string literals in report.py/prompt.py, so check those pieces.
    for fragment in (
        "web login missing: sign in to claude.ai in this profile",
        "web login expired: sign in to claude.ai again",
        "stale (web login expired or not saved)",
        "sign in again once after switching to them",
        "not found; restarts will fail",
        "Continue running background apps when the browser is closed",
        "(and Edge startup boost) or ccswap must end the idle background process",
        "notify-send missing; restarts will not ask first",
        "none (run `ccswap profiles add NAME`)",
    ):
        assert fragment in report
    for fragment in (
        "notify-send has no action buttons and zenity is missing, so every ",
        "prompt would mean 'later'; install zenity or run `ccswap config set ",
    ):
        assert fragment in prompt
    # NO_DISPLAY_PROBLEM is built from adjacent literals in prompt.py, so check its pieces.
    assert (
        "no display for prompts (DISPLAY, WAYLAND_DISPLAY and DBUS_SESSION_BUS_ADDRESS are all "
        in prompt
    )
    assert (
        "a running browser will not be restarted until you answer a prompt. Restart the " in prompt
    )
    daemon = (
        "prompt unavailable: notify-send failed and zenity is missing; "
        "install zenity or run `ccswap config set prompt false`"
    )
    assert daemon in text
    assert "prompt unavailable: notify-send failed and zenity is missing; " in prompt
    assert "install zenity or run `ccswap config set prompt false`" in prompt


def test_page_has_no_personal_data() -> None:
    text = page()
    assert "you@example.com" in text
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text)
    assert "tok-" not in text
