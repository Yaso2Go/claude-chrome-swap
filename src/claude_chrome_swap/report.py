"""Gather what to show (accounts, status, doctor) as plain data. Rendering is in ``ui``."""

from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass, field
from typing import Any

from claude_chrome_swap import __version__
from claude_chrome_swap.accounts import Account, merge_accounts
from claude_chrome_swap.app import App
from claude_chrome_swap.browsers import find_executable
from claude_chrome_swap.cswap_bridge import cswap_installed, load_cswap_accounts
from claude_chrome_swap.engine import ProfileView
from claude_chrome_swap.profiles import profiles_with_extension
from claude_chrome_swap.prompt import SystemPrompter
from claude_chrome_swap.service import ServiceStatus, get_backend, service_env
from claude_chrome_swap.state import State


@dataclass
class ProfileLine:
    ref: str
    name: str
    state: str  # "signed in" | "saved" | "-"


@dataclass
class AccountRow:
    index: int
    uuid: str
    email: str | None
    alias: str | None
    active: bool
    profiles: list[ProfileLine] = field(default_factory=list)


def known_accounts(app: App, state: State | None = None) -> list[Account]:
    """cswap's accounts, then the active one, then any account with a saved sign-in."""
    state = state or app.engine.preview_state()
    uuid, email = app.reader.read()
    active = [Account(uuid, email, source="active")] if uuid else []
    saved: list[Account] = []
    for info in app.snapshots.all():
        saved.append(Account(info.account, state.emails.get(info.account), source="saved"))
    held = [Account(u, state.emails.get(u), source="saved") for u in state.holds.values()]
    merged = merge_accounts(load_cswap_accounts(env=app.env), active, saved, held)
    return [
        Account(a.uuid, a.email or state.emails.get(a.uuid), a.alias, a.number, a.source)
        for a in merged
    ]


def account_rows(app: App) -> list[AccountRow]:
    state = app.engine.preview_state()
    active_uuid, _ = app.reader.read()
    views = [v for v in app.engine.views(state) if v.managed]
    rows = []
    for i, acct in enumerate(known_accounts(app, state), start=1):
        row = AccountRow(i, acct.uuid, acct.email, acct.alias, acct.uuid == active_uuid)
        for v in views:
            if v.current == acct.uuid:
                st = "waiting for sign-in" if v.awaiting else "signed in"
            elif acct.uuid in v.saved:
                st = "saved"
            else:
                st = "-"
            row.profiles.append(ProfileLine(v.ref, v.name, st))
        rows.append(row)
    return rows


def _profile_state(v: ProfileView, target: str | None, state: State) -> str:
    if target is None:
        return "idle"
    if v.current == target:
        return "awaiting sign-in" if v.awaiting else "ok"
    if v.current is None and v.known:
        return "signed out"
    return "will switch"


def build_status(app: App) -> dict[str, Any]:
    pending = not app.store.load().initialized  # shown as a preview until the first sync
    state = app.engine.preview_state()
    uuid, email = app.reader.read()
    svc = service_status(app)
    browsers = []
    for b in app.browsers:
        pid = app.process.main_pid(b)
        browsers.append({"id": b.id, "name": b.name, "running": pid is not None, "pid": pid})
    emails = {a.uuid: a.email for a in known_accounts(app, state) if a.email}
    profiles = []
    for v in app.engine.views(state):
        if not v.managed:
            continue
        profiles.append(
            {
                "ref": v.ref,
                "name": v.name,
                "account": v.current,
                "email": emails.get(v.current) if v.current else None,
                "state": _profile_state(v, uuid, state),
                "web_login": v.web_login,
                "saved": [emails.get(a, a) for a in v.saved],
                "stale": [emails.get(a, a) for a in v.stale],
            }
        )
    return {
        "version": __version__,
        "active": {"uuid": uuid, "email": email} if uuid else None,
        "paused": state.paused,
        "first_sync_pending": pending,
        "service": {"installed": svc.installed, "running": svc.running, "detail": svc.detail},
        "browsers": browsers,
        "profiles": profiles,
    }


def service_status(app: App) -> ServiceStatus:
    try:
        return get_backend(app.os_name).status()
    except OSError as exc:
        return ServiceStatus(False, False, str(exc))


def build_browsers(app: App) -> list[dict[str, Any]]:
    state = app.engine.preview_state()
    out = []
    for b in app.browsers:
        profs = []
        for p in profiles_with_extension(b):
            profs.append(
                {
                    "dir": p.dir,
                    "name": p.name,
                    "managed": f"{b.id}/{p.dir}" in state.profiles,
                }
            )
        out.append(
            {
                "id": b.id,
                "name": b.name,
                "user_data_dir": str(b.user_data_dir),
                "executable": find_executable(b, app.os_name, app.env),
                "profiles_with_extension": profs,
            }
        )
    return out


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail | info
    detail: str = ""


def build_doctor(app: App) -> list[Check]:
    state = app.engine.preview_state()
    checks: list[Check] = []
    with_ext = [(b, profiles_with_extension(b)) for b in app.browsers]
    relevant = [(b, p) for b, p in with_ext if p]
    others = [b.name for b, p in with_ext if not p]
    if not app.browsers:
        checks.append(
            Check("browser found", "fail", "no Chromium browser user data directory found")
        )
    elif not relevant:
        checks.append(Check("browser found", "warn", "Claude in Chrome is not installed"))
    else:
        checks.append(Check("browser found", "ok", ", ".join(b.name for b, _ in relevant)))
    for b, withext in relevant:
        exe = find_executable(b, app.os_name, app.env)
        checks.append(
            Check(
                f"{b.name} executable",
                "ok" if exe else "warn",
                exe or "not found; restarts will fail",
            )
        )
        checks.append(Check(f"{b.name} extension", "ok", f"installed in {len(withext)} profile(s)"))
    if others and relevant:
        checks.append(
            Check("other browsers", "info", f"{', '.join(others)}: no Claude in Chrome, ignored")
        )
    checks += _web_login_checks(app, state)
    checks.append(
        Check(
            "managed profiles",
            "ok" if state.profiles else "warn",
            ", ".join(state.profiles) or "none (run `ccswap profiles add NAME`)",
        )
    )
    uuid, email = app.reader.read()
    if uuid:
        checks.append(Check("active account", "ok", email or uuid))
    else:
        checks.append(
            Check("active account", "warn", f"no OAuth login in {app.claude_json.name} (API key?)")
        )
    bad = app.snapshots.insecure_paths()
    checks.append(
        Check(
            "snapshot permissions",
            "fail" if bad else "ok",
            f"{len(bad)} loose path(s)" if bad else "0700/0600",
        )
    )
    stray = app.snapshots.unlabelled()
    if stray:
        checks.append(
            Check(
                "unlabelled copies",
                "warn",
                f"{len(stray)} copy(ies) of sign-ins with no account label still hold tokens; "
                "`ccswap forget --purge` deletes them",
            )
        )
    if app.store.bad_path.exists():
        checks.append(
            Check(
                "state file",
                "warn",
                f"state.json was unreadable and was moved to {app.store.bad_path.name}; "
                "managed profiles were reset (see `ccswap profiles`)",
            )
        )
    if app.os_name == "windows":
        checks.append(
            Check(
                "background apps",
                "warn",
                "turn off 'Continue running background apps when the browser is closed' "
                "(and Edge startup boost) or ccswap must end the idle background process",
            )
        )
    svc = service_status(app)
    checks.append(
        Check(
            "background service",
            "ok" if svc.running else "warn",
            svc.detail if svc.installed else "not installed (ccswap service install)",
        )
    )
    drift = service_env_drift(app) if svc.installed else None
    if drift:
        checks.append(Check("service environment", "warn", drift))
    checks.append(
        Check(
            "cswap detected",
            "ok" if cswap_installed(env=app.env) else "warn",
            "reading emails/aliases only"
            if cswap_installed(env=app.env)
            else "not found (optional)",
        )
    )
    if app.os_name == "linux":
        if not shutil.which("notify-send") and not shutil.which("zenity"):
            checks.append(
                Check("desktop prompt", "warn", "notify-send missing; restarts will not ask first")
            )
        else:
            problem = SystemPrompter(app.os_name, app.env).problem()
            if problem:
                checks.append(Check("desktop prompt", "warn", f"prompt unavailable: {problem}"))
    return checks


def _web_login_checks(app: App, state: State) -> list[Check]:
    out = []
    emails = {a.uuid: a.email for a in known_accounts(app, state) if a.email}
    for v in app.engine.views(state):
        if not v.managed:
            continue
        word = {
            "present": ("ok", "web login present"),
            "expired": ("warn", "web login expired: sign in to claude.ai again"),
            "missing": ("warn", "web login missing: sign in to claude.ai in this profile"),
            "unknown": ("warn", "web login unreadable (database locked?); try again later"),
        }[v.web_login]
        out.append(Check(f"{v.ref} claude.ai", word[0], word[1]))
        if v.stale:
            names = ", ".join(emails.get(a, a) for a in v.stale)
            out.append(
                Check(
                    f"{v.ref} snapshots",
                    "warn",
                    f"stale (web login expired or not saved): {names}; "
                    "sign in again once after switching to them",
                )
            )
    return out


def service_env_drift(app: App) -> str | None:
    """A message when the installed service runs with a different environment than this shell."""
    try:
        installed = get_backend(app.os_name).installed_env()
    except (OSError, ValueError):
        return None
    if installed is None:
        return None
    want = service_env(app.env)
    if installed == want:
        return None
    return (
        f"the service sees {installed or 'none of'} the settings your shell has ({want or 'none'});"
        " run `ccswap service install` again to update it"
    )


def to_json_checks(checks: list[Check]) -> list[dict[str, str]]:
    return [asdict(c) for c in checks]
