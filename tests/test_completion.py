"""Shell completion scripts (`ccswap completion bash|zsh|fish`) and account candidates.

The scripts fetch candidates from `ccswap list --json` at TAB time; the account
logic itself is exercised here against rows in that JSON shape, and the embedded
python snippet is run for real so the two cannot drift apart.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from claude_chrome_swap import cli
from claude_chrome_swap.completion import (
    _ACCOUNTS_SED,
    _ACCOUNTS_SNIPPET,
    COMMANDS,
    SHELLS,
    account_candidates,
    render_completion,
)
from tests.helpers import set_home

ROWS = [
    {"index": 1, "email": "you@example.com", "alias": "work", "uuid": "u1"},
    {"index": 2, "email": "me@example.org", "alias": None, "uuid": "u2"},
    {"index": 3, "email": None, "alias": "you@example.com", "uuid": "u3"},  # dup of an email
    {"index": 1, "email": "you@example.com", "alias": "work", "uuid": "u1"},  # repeated row
]


def test_account_candidates_are_numbers_emails_and_aliases_deduped():
    assert account_candidates(ROWS) == [
        "1",
        "you@example.com",
        "work",
        "2",
        "me@example.org",
        "3",
    ]


def test_account_candidates_empty_and_missing_fields():
    assert account_candidates([]) == []
    assert account_candidates([{"index": 1}, {"email": "", "alias": None}]) == ["1"]


def test_embedded_snippet_matches_account_candidates():
    proc = subprocess.run(
        [sys.executable, "-c", _ACCOUNTS_SNIPPET],
        input=json.dumps(ROWS),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == account_candidates(ROWS)


@pytest.mark.skipif(sys.platform == "win32", reason="sed fallback is POSIX-only")
@pytest.mark.skipif(shutil.which("sed") is None, reason="sed not installed")
def test_sed_fallback_extracts_candidates_from_pretty_json():
    # the no-python fallback in the scripts, fed the indented shape `list --json` prints
    proc = subprocess.run(
        ["sed", "-nE", _ACCOUNTS_SED],
        input=json.dumps(ROWS, indent=2),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert set(proc.stdout.splitlines()) == set(account_candidates(ROWS))


@pytest.mark.parametrize("shell", SHELLS)
def test_every_script_completes_commands_and_switch_accounts(shell: str):
    script = render_completion(shell)
    for command in COMMANDS:
        assert command in script
    # switch (and forget) accounts come from `ccswap list --json` at TAB time
    assert "ccswap list --json" in script
    assert _ACCOUNTS_SNIPPET in script
    assert "switch" in script
    for name in SHELLS:  # `ccswap completion <TAB>`
        assert name in script


def test_bash_script_registers_the_function():
    script = render_completion("bash")
    assert script.startswith("# Shell completion for ccswap (bash).")
    assert "_ccswap()" in script
    assert "complete -F _ccswap ccswap" in script
    assert "complete -F _ccswap claude-chrome-swap" in script


def test_zsh_script_is_a_compdef_file():
    script = render_completion("zsh")
    assert script.startswith("#compdef ccswap\n")
    assert "_ccswap()" in script
    assert "compdef _ccswap ccswap" in script
    assert "_values 'account'" in script


def test_fish_script_registers_both_names():
    script = render_completion("fish")
    assert "function __ccswap_accounts" in script
    assert "complete -c $cmd -f" in script
    assert "__fish_seen_subcommand_from switch forget" in script
    assert "'(__ccswap_accounts)'" in script


def test_unknown_shell_is_rejected():
    with pytest.raises(ValueError, match="unknown shell"):
        render_completion("powershell")


def test_completion_command_prints_the_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    set_home(monkeypatch, str(tmp_path / "home"))
    monkeypatch.setenv("CCSWAP_STATE_DIR", str(tmp_path / "state"))
    for shell in SHELLS:
        assert cli.main(["completion", shell]) == 0
        assert capsys.readouterr().out == render_completion(shell)


def test_completion_command_rejects_unknown_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    set_home(monkeypatch, str(tmp_path / "home"))
    monkeypatch.setenv("CCSWAP_STATE_DIR", str(tmp_path / "state"))
    with pytest.raises(SystemExit) as exc:
        cli.main(["completion", "powershell"])
    assert exc.value.code == 2


def test_help_lists_completion(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "completion" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform == "win32", reason="bash completion is POSIX-only")
@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_bash_completion_functional(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Source the bash script with a fake `ccswap` and drive _ccswap like readline."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "ccswap"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "list" ] && [ "$2" = "--json" ]; then\n'
        f"    cat <<'JSON'\n{json.dumps(ROWS)}\nJSON\n"
        "fi\n"
    )
    fake.chmod(0o755)
    script_file = tmp_path / "ccswap.bash"
    script_file.write_text(render_completion("bash"))
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CCSWAP_COMPLETION_SCRIPT", str(script_file))
    driver = """
source "$CCSWAP_COMPLETION_SCRIPT"
run_case() {
    COMP_CWORD="$1"; shift
    COMP_WORDS=("$@")
    _ccswap
    printf '%s\\n' "${COMPREPLY[@]}"
    echo ---
}
run_case 1 ccswap ""
run_case 1 ccswap sw
run_case 2 ccswap switch ""
run_case 2 ccswap switch "you@"
run_case 2 ccswap forget "wo"
run_case 2 ccswap completion ""
run_case 2 ccswap bogus ""
"""
    proc = subprocess.run(
        ["bash", "-c", driver], capture_output=True, text=True, check=False, timeout=30
    )
    assert proc.returncode == 0, proc.stderr
    cases = [block.splitlines() for block in proc.stdout.split("---\n")]
    top, prefix, switch, switch_prefix, forget, shells, bogus = cases[:7]
    assert "switch" in top and "completion" in top and "list" in top
    assert prefix == ["switch"]
    assert switch == [
        "1",
        "you@example.com",
        "work",
        "2",
        "me@example.org",
        "3",
    ]
    assert switch_prefix == ["you@example.com"]
    assert forget == ["work"]
    assert shells == ["bash", "fish", "zsh"] or shells == ["bash", "zsh", "fish"]
    assert bogus == [""] or bogus == []


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")
def test_zsh_script_parses(tmp_path: Path):
    script_file = tmp_path / "_ccswap"
    script_file.write_text(render_completion("zsh"))
    proc = subprocess.run(
        ["zsh", "-n", str(script_file)], capture_output=True, text=True, check=False, timeout=30
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("fish") is None, reason="fish not installed")
def test_fish_script_parses(tmp_path: Path):
    script_file = tmp_path / "ccswap.fish"
    script_file.write_text(render_completion("fish"))
    proc = subprocess.run(
        ["fish", "-n", str(script_file)], capture_output=True, text=True, check=False, timeout=30
    )
    assert proc.returncode == 0, proc.stderr
