"""Is a Claude session using the browser right now?

The Claude in Chrome extension keeps ``mcpConnected`` in its storage: true while a Claude
client is connected to it, false when the last one leaves. ccswap only reads it, the same
way it reads ``accountUuid``.
"""

from __future__ import annotations

from pathlib import Path

from claude_chrome_swap.browsers import Browser
from claude_chrome_swap.leveldb import read_latest_value
from claude_chrome_swap.lock import LockState, lock_state
from claude_chrome_swap.profiles import profiles_with_extension, read_local_state

CONNECTED_KEY = "mcpConnected"


def _in_session(store: Path) -> bool:
    """Whether a client is connected to the extension that keeps its storage in ``store``.

    A storage the browser has not loaded is free, whatever its flag says: a crash can leave
    ``true`` behind. A lock or a flag that cannot be read counts as a session.
    """
    lock = lock_state(store)
    if lock is not LockState.HELD:
        return lock is LockState.UNKNOWN
    try:
        _, connected = read_latest_value(store, CONNECTED_KEY, strict=True)
    except (OSError, ValueError):
        return True
    return connected is not None and connected is not False


def profiles_in_session(browser: Browser) -> list[str]:
    """Profiles of ``browser`` that a Claude client is, or may be, connected to.

    Every profile counts, managed or not: a restart closes them all. When the browser's own
    list of profiles cannot be read, one could be missed, so that counts as a session too.
    """
    try:
        read_local_state(browser)
    except (OSError, ValueError):
        return ["its list of profiles cannot be read"]
    dirs = [p.dir for p in profiles_with_extension(browser)]
    return [prof for prof in dirs if _in_session(browser.store_path(prof))]
