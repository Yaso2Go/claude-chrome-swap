"""Changing what ccswap manages: profiles, saved sign-ins, the pause flag.

One implementation shared by the CLI and the TUI, so both do exactly the same thing.
"""

from __future__ import annotations

from claude_chrome_swap.accounts import Account
from claude_chrome_swap.app import App
from claude_chrome_swap.profiles import discover_profiles
from claude_chrome_swap.state import State, ref


class ManageError(ValueError):
    """A change that cannot be made; the message is meant for the user."""


def profile_rows(app: App) -> list[dict[str, object]]:
    """Every profile of every detected browser with whether it is managed."""
    state = app.engine.preview_state()
    rows: list[dict[str, object]] = []
    for b in app.browsers:
        for p in discover_profiles(b):
            r = ref(b.id, p.dir)
            rows.append(
                {"ref": r, "browser": b.id, "dir": p.dir, "name": p.name,
                 "has_extension": p.has_extension, "managed": r in state.profiles}
            )  # fmt: skip
    return rows


def find_profile(app: App, name: str) -> tuple[str, str]:
    """(browser id, profile dir) for a name, dir or ``<browser>/<dir>``; raises ManageError."""
    low = name.strip().lower()
    hits = [
        (str(r["browser"]), str(r["dir"]))
        for r in profile_rows(app)
        if low in (str(r["ref"]).lower(), str(r["dir"]).lower(), str(r["name"]).lower())
    ]
    if not hits:
        raise ManageError(f"no profile '{name}' found (see `ccswap browsers`)")
    if len(hits) > 1:
        first = f"{hits[0][0]}/{hits[0][1]}"
        raise ManageError(
            f"'{name}' matches several browsers; use <browser>/<profile>, e.g. {first}"
        )
    return hits[0]


def add_profile(app: App, browser_id: str, profile: str) -> str:
    """Start following a profile. Returns its ref."""
    browser = app.browser(browser_id)
    if browser is None:
        raise ManageError(f"unknown browser '{browser_id}'")
    r = ref(browser_id, profile)
    if not browser.extension_path(profile).is_dir() and not browser.store_path(profile).is_dir():
        raise ManageError(f"Claude in Chrome is not installed in {r}")

    def change(state: State) -> None:
        if r not in state.profiles:
            state.profiles.append(r)
        _, uuid = app.engine.holder(browser, profile, state)
        if uuid:
            state.holds[r] = uuid
        state.initialized = True

    app.store.update(change)
    return r


def remove_profile(app: App, browser_id: str, profile: str) -> str:
    """Stop following a profile. Returns its ref."""
    r = ref(browser_id, profile)

    def change(state: State) -> None:
        state.profiles = [p for p in state.profiles if p != r]
        state.holds.pop(r, None)
        state.initialized = True

    app.store.update(change)
    return r


def forget_account(app: App, account: Account) -> int:
    """Delete every saved sign-in of an account. Returns how many were removed."""
    removed = app.engine.forget(account.uuid)

    def change(state: State) -> None:
        for r in [r for r, u in state.holds.items() if u == account.uuid]:
            state.holds.pop(r)

    app.store.update(change)
    return removed


def set_paused(app: App, paused: bool) -> bool:
    app.store.update(lambda state: setattr(state, "paused", paused))
    return paused
