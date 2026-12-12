"""Read-only bridge to claude-swap (cswap): emails, uuids and aliases ONLY.

cswap's ``sequence.json`` lists its accounts. We never open its credential files:
the extension signs in with a different OAuth client, so they are useless to us
and must not be touched.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from claude_chrome_swap import paths
from claude_chrome_swap.accounts import Account


def load_cswap_accounts(
    root: Path | None = None, env: Mapping[str, str] | None = None
) -> list[Account]:
    root = root or paths.cswap_backup_root(env=env)
    try:
        data = json.loads((root / "sequence.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    raw = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return []
    order = data.get("sequence")
    slots = [str(s) for s in order] if isinstance(order, list) else []
    slots += [k for k in raw if k not in slots]
    out: list[Account] = []
    for slot in slots:
        entry = raw.get(slot)
        if not isinstance(entry, dict):
            continue
        uuid = entry.get("uuid")
        if not isinstance(uuid, str) or not uuid:
            continue
        if entry.get("kind") == "api":  # API-key accounts cannot sign the extension in
            continue
        email = entry.get("email")
        alias = entry.get("alias")
        out.append(
            Account(
                uuid=uuid,
                email=email if isinstance(email, str) else None,
                alias=alias if isinstance(alias, str) and alias else None,
                number=int(slot) if slot.isdigit() else None,
                source="cswap",
            )
        )
    return out


def cswap_installed(root: Path | None = None, env: Mapping[str, str] | None = None) -> bool:
    root = root or paths.cswap_backup_root(env=env)
    return (root / "sequence.json").is_file()
