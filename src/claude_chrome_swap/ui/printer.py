"""ALL terminal output formatting lives here (Rich; plain text off a terminal).

Layout and colours follow claude-swap (cswap): bold section headers, a single
terracotta accent, dim secondary text, ``●`` for the active account and ``├ └``
tree lines. Adapted from claude-swap (MIT) https://github.com/realiti4/claude-swap
"""

from __future__ import annotations

import contextlib
import json
import sys
from typing import Any

from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.text import Text

from claude_chrome_swap.report import AccountRow, Check
from claude_chrome_swap.ui.console import make_console, styled
from claude_chrome_swap.ui.theme import BAD, DOT, END, MID, OK, WARN, palette

__all__ = ["BAD", "OK", "WARN"]

_STATE_STYLE = {
    "signed in": "ok",
    "saved": "muted",
    "waiting for sign-in": "warn",
    "-": "dim",
}


def ensure_utf8() -> None:
    """Never crash on a legacy console encoding (cp1252): replace what it cannot show."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(ValueError, OSError):
                reconfigure(encoding="utf-8", errors="replace")


def style_of(kind: str) -> str:
    """Rich style for a semantic kind: accent, ok, warn, bad, muted, dim, bold."""
    p = palette()
    return {
        "accent": f"bold {p.accent}",
        "ok": p.ok,
        "warn": p.warn,
        "bad": p.bad,
        "muted": p.muted,
        "dim": "dim",
        "bold": "bold",
    }.get(kind, "")


def out(content: RenderableType = "") -> None:
    make_console().print(content)
    sys.stdout.flush()


def err(content: RenderableType = "") -> None:
    make_console(stderr=True).print(content)
    sys.stderr.flush()


def dumps(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True)


def out_json(data: Any) -> None:
    """JSON is never styled: raw text so pipes and ``jq`` always work."""
    print(dumps(data), flush=True)


def out_raw(text: str) -> None:
    """Write text exactly as given (completion scripts): no styling or wrapping."""
    sys.stdout.write(text)
    sys.stdout.flush()


def _t(*parts: tuple[str, str]) -> Text:
    t = Text()
    for text, kind in parts:
        t.append(text, style=style_of(kind))
    return t


def ok_line(text: str) -> Text:
    return _t((f"{OK} ", "ok"), (text, ""))


def bad_line(text: str) -> Text:
    return _t((f"{BAD} ", "bad"), (text, ""))


def warn_line(text: str) -> Text:
    return _t((f"{WARN} ", "warn"), (text, "warn"))


class PlainReporter:
    """Prints the steps of a switch one per line (non-terminal, NO_COLOR, tests)."""

    def step(self, text: str) -> None:
        out(f"  - {text}...")

    def done(self, text: str) -> None:
        out(ok_line(text))

    def warn(self, text: str) -> None:
        err(warn_line(text))

    def close(self) -> None: ...


def account_label(email: str | None, uuid: str, alias: str | None = None) -> str:
    base = email or uuid
    return f"{base} ({alias})" if alias else base


def render_list(rows: list[AccountRow]) -> RenderableType:
    if not rows:
        return _t(
            ("No accounts known yet. Sign in with Claude Code, then run `ccswap sync`.", "muted")
        )
    lines: list[Text] = [_t(("Accounts:", "bold"))]
    for row in rows:
        label = account_label(row.email, row.uuid, row.alias)
        head = _t((f"  {row.index}: ", "muted"), (label, ""))
        if row.active:
            head.append("  ")
            head.append(f"{DOT} active", style=style_of("accent"))
        lines.append(head)
        for i, p in enumerate(row.profiles):
            glyph = END if i == len(row.profiles) - 1 else MID
            line = _t((f"     {glyph} ", "dim"), (p.ref, ""), (f" ({p.name})", "muted"))
            line.append("  ")
            line.append(p.state, style=style_of(_STATE_STYLE.get(p.state, "")))
            lines.append(line)
        lines.append(Text(""))
    return Group(*lines[:-1])


def service_word(svc: dict[str, Any]) -> str:
    if svc["running"]:
        return "running"
    return "installed, not running" if svc["installed"] else "not installed"


def render_status(data: dict[str, Any]) -> RenderableType:
    active = data["active"]
    svc = data["service"]
    claude = (
        _t((active["email"] or active["uuid"], ""))
        if active
        else _t(("API key / not signed in", "muted"))
    )
    rows: list[tuple[str, Text]] = [
        ("claude code", claude),
        ("watcher", _t(("paused", "warn")) if data["paused"] else _t(("on", "ok"))),
        ("service", _t((service_word(svc), "ok" if svc["running"] else "muted"))),
    ]
    for b in data["browsers"]:
        if b["running"]:
            state = _t((f"running (pid {b['pid']})", "ok"))
        else:
            state = _t(("not running", "muted"))
        rows.append((b["name"].lower(), state))
    if not data["profiles"]:
        rows.append(("profiles", _t(("none managed (ccswap profiles add NAME)", "muted"))))
    elif data.get("first_sync_pending"):
        rows.append(("profiles", _t(("will be managed on the first sync", "muted"))))
    for p in data["profiles"]:
        who = p["email"] or p["account"] or "signed out"
        saved = ", ".join(p["saved"]) or "none"
        value = _t((who, ""), (f"  [{p['state']}]", "ok" if p["state"] == "ok" else "warn"))
        web = p.get("web_login", "missing")
        value.append(
            f"  claude.ai web login: {web}", style=style_of("ok" if web == "present" else "warn")
        )
        value.append(f"  saved: {saved}", style=style_of("muted"))
        if p.get("stale"):
            value.append(f"  stale: {', '.join(p['stale'])}", style=style_of("warn"))
        rows.append((p["ref"], value))
    width = max(len(k) for k, _ in rows)
    if not styled():
        plain = [Text(f"claude-chrome-swap {data['version']}")]
        plain += [Text.assemble(f"{k:<{width}} : ", v) for k, v in rows]
        return Group(*plain)
    body = Group(*[Text.assemble((f"{k:<{width}}  ", style_of("muted")), v) for k, v in rows])
    return Panel(
        body,
        title=Text(f"ccswap {data['version']}", style=style_of("accent")),
        title_align="left",
        border_style=palette().muted,
        box=box.ROUNDED,
        padding=(0, 2),
    )


def render_browsers(data: list[dict[str, Any]]) -> RenderableType:
    if not data:
        return _t(("No supported Chromium browser found.", "muted"))
    lines: list[Text] = []
    for b in data:
        lines.append(_t((b["name"], "bold"), (f" ({b['id']})", "muted")))
        lines.append(_t((f"  {MID} data: ", "dim"), (b["user_data_dir"], "")))
        lines.append(_t((f"  {MID} exe : ", "dim"), (b["executable"] or "not found", "")))
        profs = b["profiles_with_extension"]
        if not profs:
            lines.append(_t((f"  {END} profiles with the extension: none", "dim")))
        for i, p in enumerate(profs):
            glyph = END if i == len(profs) - 1 else MID
            line = _t((f"  {glyph} ", "dim"), (p["dir"], ""), (f" ({p['name']})", "muted"))
            if p["managed"]:
                line.append(f"  {DOT} managed", style=style_of("accent"))
            lines.append(line)
    return Group(*lines)


def render_profiles(rows: list[dict[str, Any]]) -> RenderableType:
    if not rows:
        return _t(("No profiles found.", "muted"))
    lines = []
    for r in rows:
        mark = _t((DOT, "accent")) if r["managed"] else Text(" ")
        ext = _t(("extension", "ok")) if r["has_extension"] else _t(("no extension", "dim"))
        name = Text(f"{r['name']:<20} ", style=style_of("muted"))
        lines.append(Text.assemble(mark, f" {r['ref']:<22} ", name, ext))
    return Group(*lines)


def render_doctor(checks: list[Check]) -> RenderableType:
    sym = {"ok": (OK, "ok"), "warn": (WARN, "warn"), "fail": (BAD, "bad"), "info": ("-", "muted")}
    lines = []
    for c in checks:
        glyph, kind = sym[c.status]
        lines.append(_t((f"{glyph} ", kind), (c.name, "bold"), (f": {c.detail}", "muted")))
    return Group(*lines)


def render_config(cfg: dict[str, Any]) -> RenderableType:
    lines = []
    for k, v in cfg.items():
        val = str(v).lower() if isinstance(v, bool) else str(v)
        lines.append(_t((f"{k} = ", "muted"), (val, "")))
    return Group(*lines)
