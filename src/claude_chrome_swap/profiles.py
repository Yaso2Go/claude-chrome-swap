"""Chromium profile discovery from ``Local State`` and the extension's presence."""

from __future__ import annotations

import json
from dataclasses import dataclass

from claude_chrome_swap.browsers import Browser


@dataclass(frozen=True)
class Profile:
    dir: str  # "Default", "Profile 1", ...
    name: str  # display name from Local State
    user_name: str | None  # signed-in Google account of the *browser* profile (not Claude)
    has_extension: bool


def read_local_state(browser: Browser) -> dict:
    """The browser's ``Local State``; raises OSError or ValueError when it cannot be read."""
    data = json.loads((browser.user_data_dir / "Local State").read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Local State is not an object")
    return data


def _local_state(browser: Browser) -> dict:
    try:
        return read_local_state(browser)
    except (OSError, ValueError):
        return {}


def discover_profiles(browser: Browser) -> list[Profile]:
    info = _local_state(browser).get("profile", {})
    cache = info.get("info_cache", {}) if isinstance(info, dict) else {}
    names: dict[str, dict] = cache if isinstance(cache, dict) else {}
    dirs = set(names)
    try:
        for child in browser.user_data_dir.iterdir():
            if child.is_dir() and (child.name == "Default" or child.name.startswith("Profile ")):
                dirs.add(child.name)
    except OSError:
        pass
    out = []
    for d in sorted(dirs, key=lambda x: (x != "Default", len(x), x)):
        meta = names.get(d, {}) if isinstance(names.get(d), dict) else {}
        user = meta.get("user_name") or None
        out.append(
            Profile(
                dir=d,
                name=str(meta.get("name") or d),
                user_name=user if isinstance(user, str) else None,
                has_extension=browser.extension_path(d).is_dir() or browser.store_path(d).is_dir(),
            )
        )
    return out


def profiles_with_extension(browser: Browser) -> list[Profile]:
    return [p for p in discover_profiles(browser) if p.has_extension]


def last_used_order(browser: Browser) -> list[str]:
    """Profile dirs, most relevant first: last_active_profiles, then last_used."""
    info = _local_state(browser).get("profile", {})
    if not isinstance(info, dict):
        return []
    order: list[str] = []
    active = info.get("last_active_profiles")
    if isinstance(active, list):
        order += [p for p in active if isinstance(p, str)]
    last = info.get("last_used")
    if isinstance(last, str) and last not in order:
        order.append(last)
    return order


def open_profiles(browser: Browser) -> list[str]:
    """Profiles to reopen after a restart (the ones that were open), existing dirs only."""
    order = last_used_order(browser) or ["Default"]
    return [p for p in order if browser.profile_path(p).is_dir()] or ["Default"]


def resolve_profile(browser: Browser, ref: str) -> Profile | None:
    """Find a profile by directory name or display name (case-insensitive)."""
    low = ref.strip().lower()
    profiles = discover_profiles(browser)
    for p in profiles:
        if p.dir.lower() == low:
            return p
    named = [p for p in profiles if p.name.lower() == low]
    return named[0] if len(named) == 1 else None


def default_managed(browser: Browser) -> list[str]:
    """First-run set: ONLY the most recently used profile that has the extension installed.

    Other profiles are opt-in (``ccswap profiles add``).
    """
    candidates = profiles_with_extension(browser)
    by_dir = {p.dir for p in candidates}
    for d in last_used_order(browser):
        if d in by_dir:
            return [d]
    return [candidates[0].dir] if candidates else []
