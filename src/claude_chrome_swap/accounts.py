"""Claude Code's active account, and resolving an account named by number/email/alias."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Account:
    uuid: str
    email: str | None = None
    alias: str | None = None
    number: int | None = None  # cswap slot, when known
    source: str = "saved"  # saved | active | cswap

    @property
    def label(self) -> str:
        return self.email or self.uuid


class AccountError(ValueError):
    pass


def read_active(claude_json: Path) -> tuple[str | None, str | None]:
    """(accountUuid, email) Claude Code is signed in as; (None, None) for API-key logins."""
    try:
        data = json.loads(claude_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    acct = data.get("oauthAccount") if isinstance(data, dict) else None
    if not isinstance(acct, dict):
        return None, None
    uuid = acct.get("accountUuid")
    email = acct.get("emailAddress")
    return (
        uuid if isinstance(uuid, str) and uuid else None,
        email if isinstance(email, str) else None,
    )


RACY_WINDOW_NS = 2_000_000_000


class ActiveReader:
    """Reads the active account, re-parsing only when the file's mtime/size changed."""

    def __init__(self, claude_json: Path):
        self.path = claude_json
        self._sig: tuple[int, int] | None = None
        self._value: tuple[str | None, str | None] = (None, None)

    def read(self) -> tuple[str | None, str | None]:
        try:
            st = self.path.stat()
        except OSError:
            self._sig = None
            self._value = (None, None)
            return self._value
        sig = (st.st_mtime_ns, st.st_size)
        # A rewrite inside one timestamp tick (coarse on some filesystems/Windows) with the same
        # size (account uuids all have one length) keeps the signature: never trust the cache
        # for a file modified moments ago (the "racy clean" rule git uses for its index).
        recent = time.time_ns() - st.st_mtime_ns < RACY_WINDOW_NS
        if sig != self._sig or recent:
            self._value = read_active(self.path)
            self._sig = sig
        return self._value


def merge_accounts(*groups: list[Account]) -> list[Account]:
    """Merge account lists by uuid; earlier groups win, later ones fill gaps."""
    order: list[str] = []
    merged: dict[str, Account] = {}
    for group in groups:
        for acct in group:
            cur = merged.get(acct.uuid)
            if cur is None:
                merged[acct.uuid] = acct
                order.append(acct.uuid)
                continue
            merged[acct.uuid] = Account(
                uuid=acct.uuid,
                email=cur.email or acct.email,
                alias=cur.alias or acct.alias,
                number=cur.number if cur.number is not None else acct.number,
                source=cur.source,
            )
    return [merged[u] for u in order]


def resolve_account(ref: str, accounts: list[Account]) -> Account:
    """Resolve ``ref`` (list number, cswap slot, email, alias or uuid) to one account.

    A bare number means the 1-based position in ``accounts`` (what ``ccswap list``
    prints); cswap slot numbers are accepted too when no list position matches.
    """
    ref = ref.strip()
    if not ref:
        raise AccountError("no account given")
    low = ref.lower()
    for acct in accounts:
        if acct.uuid.lower() == low or (acct.email or "").lower() == low:
            return acct
    aliases = [a for a in accounts if a.alias and a.alias.lower() == low]
    if len(aliases) == 1:
        return aliases[0]
    if ref.isdigit():
        n = int(ref)
        if 1 <= n <= len(accounts):
            return accounts[n - 1]
        slots = [a for a in accounts if a.number == n]
        if len(slots) == 1:
            return slots[0]
    partial = [a for a in accounts if low in (a.email or "").lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        raise AccountError(f"'{ref}' matches several accounts; use the full email or a number")
    raise AccountError(f"no account matches '{ref}'")
