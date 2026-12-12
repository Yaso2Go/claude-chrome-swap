from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from claude_chrome_swap.accounts import (
    Account,
    AccountError,
    ActiveReader,
    merge_accounts,
    read_active,
    resolve_account,
)
from claude_chrome_swap.cswap_bridge import cswap_installed, load_cswap_accounts
from tests.helpers import UUID_A, UUID_B, UUID_C

ACCTS = [
    Account(UUID_A, "work@example.com", "work", 2),
    Account(UUID_B, "home@example.com", None, 3),
    Account(UUID_C, "other@example.org", "side", 7),
]


def test_read_active(tmp_path: Path):
    f = tmp_path / ".claude.json"
    f.write_text(
        json.dumps({"oauthAccount": {"accountUuid": UUID_A, "emailAddress": "a@example.com"}})
    )
    assert read_active(f) == (UUID_A, "a@example.com")


@pytest.mark.parametrize(
    "content",
    ["", "not json", "[]", json.dumps({}), json.dumps({"oauthAccount": None}),
     json.dumps({"oauthAccount": {"accountUuid": ""}}), json.dumps({"oauthAccount": {"accountUuid": 5}})],
)  # fmt: skip
def test_read_active_api_key_or_broken(tmp_path: Path, content: str):
    f = tmp_path / ".claude.json"
    f.write_text(content)
    assert read_active(f) == (None, None)


def test_read_active_missing_file(tmp_path: Path):
    assert read_active(tmp_path / "nope.json") == (None, None)


def test_active_reader_reparses_only_on_change(tmp_path: Path):
    f = tmp_path / ".claude.json"
    f.write_text(json.dumps({"oauthAccount": {"accountUuid": UUID_A}}))
    os.utime(f, ns=(1, 10**18))  # long ago: outside the racy window, so the cache is trusted
    reader = ActiveReader(f)
    assert reader.read()[0] == UUID_A
    calls = []
    import claude_chrome_swap.accounts as mod

    orig = mod.read_active
    mod.read_active = lambda p: calls.append(p) or orig(p)  # type: ignore[assignment]
    try:
        reader.read()
        reader.read()
        assert calls == []  # unchanged mtime/size: no re-parse
        f.write_text(json.dumps({"oauthAccount": {"accountUuid": UUID_B}}))
        os.utime(f, ns=(1, 10**18 + 10**9))
        assert reader.read()[0] == UUID_B
        assert len(calls) == 1
    finally:
        mod.read_active = orig  # type: ignore[assignment]
    f.unlink()
    assert reader.read() == (None, None)


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("1", UUID_A), ("2", UUID_B), ("3", UUID_C),  # list position
        ("work@example.com", UUID_A), ("WORK@example.com", UUID_A),  # email, case-insensitive
        ("work", UUID_A), ("side", UUID_C), ("Side", UUID_C),  # alias
        (UUID_B, UUID_B),  # uuid
        ("home", UUID_B),  # unique email fragment
    ],
)  # fmt: skip
def test_resolve_account(ref: str, expected: str):
    assert resolve_account(ref, ACCTS).uuid == expected


def test_resolve_by_cswap_slot_when_out_of_list_range():
    assert resolve_account("7", ACCTS).uuid == UUID_C


def test_resolve_errors():
    with pytest.raises(AccountError, match="no account"):
        resolve_account("9", ACCTS)
    with pytest.raises(AccountError, match="no account"):
        resolve_account("nobody@example.com", ACCTS)
    with pytest.raises(AccountError, match="several"):
        resolve_account("example", ACCTS)
    with pytest.raises(AccountError):
        resolve_account("  ", ACCTS)


def test_merge_accounts_fills_gaps_first_wins():
    a = [Account(UUID_A, None, None, 1, "cswap")]
    b = [Account(UUID_A, "a@example.com", "alias", None, "active"), Account(UUID_B, None)]
    merged = merge_accounts(a, b)
    assert [m.uuid for m in merged] == [UUID_A, UUID_B]
    assert merged[0].email == "a@example.com" and merged[0].alias == "alias"
    assert merged[0].number == 1 and merged[0].source == "cswap"


def write_sequence(root: Path, data: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "sequence.json").write_text(json.dumps(data))


def test_cswap_bridge_reads_only_identity_fields(tmp_path: Path):
    write_sequence(
        tmp_path,
        {
            "activeAccountNumber": 2,
            "sequence": [3, 2, 7],
            "accounts": {
                "2": {"email": "work@example.com", "uuid": UUID_A, "alias": "work",
                      "organizationUuid": "org", "credentials": "SHOULD-NEVER-BE-READ"},
                "3": {"email": "home@example.com", "uuid": UUID_B},
                "7": {"email": "key@example.com", "uuid": UUID_C, "kind": "api"},
                "9": {"email": "no-uuid@example.com"},
            },
        },
    )  # fmt: skip
    accts = load_cswap_accounts(tmp_path)
    assert [(a.number, a.email, a.alias) for a in accts] == [
        (3, "home@example.com", None),
        (2, "work@example.com", "work"),
    ]
    assert all(a.source == "cswap" for a in accts)
    assert "SHOULD-NEVER" not in repr(accts)
    assert cswap_installed(tmp_path)


def test_cswap_bridge_missing_or_broken(tmp_path: Path):
    assert load_cswap_accounts(tmp_path) == []
    assert not cswap_installed(tmp_path)
    (tmp_path / "sequence.json").write_text("{broken")
    assert load_cswap_accounts(tmp_path) == []
    write_sequence(tmp_path, {"accounts": []})
    assert load_cswap_accounts(tmp_path) == []


def test_cswap_bridge_never_opens_credential_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    write_sequence(tmp_path, {"accounts": {"1": {"email": "a@example.com", "uuid": UUID_A}}})
    (tmp_path / "credentials").mkdir()
    (tmp_path / "credentials" / ".creds-1.enc").write_text("SECRET")
    opened: list[str] = []
    real = Path.read_text

    def spy(self, *a, **k):
        opened.append(str(self))
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", spy)
    load_cswap_accounts(tmp_path)
    assert opened == [str(tmp_path / "sequence.json")]


def test_reader_sees_a_same_size_rewrite_within_one_timestamp_tick(tmp_path):
    """cswap can rewrite .claude.json twice inside one mtime tick; the size stays the same."""
    import json
    import os

    from claude_chrome_swap.accounts import ActiveReader

    f = tmp_path / ".claude.json"
    a = "11111111-1111-4111-8111-111111111111"
    b = "22222222-2222-4222-8222-222222222222"
    f.write_text(json.dumps({"oauthAccount": {"accountUuid": a, "emailAddress": "a@example.com"}}))
    st = f.stat()
    reader = ActiveReader(f)
    assert reader.read()[0] == a
    f.write_text(json.dumps({"oauthAccount": {"accountUuid": b, "emailAddress": "b@example.com"}}))
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))  # same tick, same size
    assert f.stat().st_size == st.st_size
    assert reader.read()[0] == b
