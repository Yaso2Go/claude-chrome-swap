"""Shell completion scripts for bash, zsh and fish (``ccswap completion <shell>``).

No runtime dependency: the scripts are plain text generated here. Account
candidates are fetched at TAB time from ``ccswap list --json`` (account numbers,
emails and cswap aliases), so they always match what ``ccswap switch`` accepts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

SHELLS = ("bash", "zsh", "fish")

COMMANDS = (
    "list",
    "status",
    "sync",
    "switch",
    "watch",
    "profiles",
    "browsers",
    "forget",
    "pause",
    "resume",
    "config",
    "service",
    "doctor",
    "completion",
)

# The scripts pipe `ccswap list --json` through this snippet. It must stay free of
# single quotes (the shells wrap it in '...') and mirror account_candidates() below.
_ACCOUNTS_SNIPPET = """\
import json
import sys
seen = set()
try:
    rows = json.load(sys.stdin)
except ValueError:
    rows = []
for row in rows if isinstance(rows, list) else []:
    if not isinstance(row, dict):
        continue
    for value in (row.get("index"), row.get("email"), row.get("alias")):
        text = "" if value is None else str(value)
        if text and text not in seen:
            seen.add(text)
            print(text)"""

# Fallback for shells with no python on PATH: pull the same fields out of the
# indented JSON with sed. Quoted strings only, so nulls are skipped.
_ACCOUNTS_SED = (
    's/.*"index": *([0-9]+),/\\1/p; s/.*"email": *"([^"]+)",/\\1/p; s/.*"alias": *"([^"]+)",/\\1/p'
)


def account_candidates(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """Completion candidates from ``ccswap list --json`` rows: number, email, alias.

    Order follows the rows; duplicates (an alias equal to an email, say) appear once.
    """
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in ("index", "email", "alias"):
            value = row.get(key)
            if value is None:
                continue
            text = str(value)
            if text and text not in seen:
                seen.add(text)
                out.append(text)
    return out


def render_completion(shell: str) -> str:
    """The completion script for ``shell`` (one of :data:`SHELLS`)."""
    renderers = {"bash": _bash, "zsh": _zsh, "fish": _fish}
    try:
        return renderers[shell]()
    except KeyError:
        raise ValueError(f"unknown shell '{shell}' (known: {', '.join(SHELLS)})") from None


def _fill(template: str) -> str:
    return (
        template.replace("__COMMANDS__", " ".join(COMMANDS))
        .replace("__SHELLS__", " ".join(SHELLS))
        .replace("__ACCOUNTS_SNIPPET__", _ACCOUNTS_SNIPPET)
        .replace("__ACCOUNTS_SED__", _ACCOUNTS_SED)
    )


_BASH = """\
# Shell completion for ccswap (bash).
# Install with: ccswap completion bash >> ~/.bashrc
_ccswap_accounts() {
    local json
    json="$(ccswap list --json 2>/dev/null)" || return 0
    if command -v python3 >/dev/null 2>&1; then
        printf '%s' "$json" | python3 -I -c '__ACCOUNTS_SNIPPET__' 2>/dev/null
    elif command -v python >/dev/null 2>&1; then
        printf '%s' "$json" | python -I -c '__ACCOUNTS_SNIPPET__' 2>/dev/null
    else
        printf '%s\\n' "$json" | sed -nE '__ACCOUNTS_SED__'
    fi
}

_ccswap_reply() {
    local cur="$1"
    shift
    local candidate
    COMPREPLY=()
    for candidate in "$@"; do
        [[ "$candidate" == "$cur"* ]] && COMPREPLY+=("$candidate")
    done
}

_ccswap_accounts_reply() {
    local cur="$1"
    local candidate accounts
    COMPREPLY=()
    accounts="$(_ccswap_accounts)"
    while IFS= read -r candidate; do
        [[ -n "$candidate" && "$candidate" == "$cur"* ]] && COMPREPLY+=("$candidate")
    done <<< "$accounts"
}

_ccswap() {
    local cur
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    if [[ "$COMP_CWORD" -eq 1 ]]; then
        _ccswap_reply "$cur" __COMMANDS__ --help --version
        return 0
    fi
    case "${COMP_WORDS[1]}" in
        switch|forget)
            [[ "$COMP_CWORD" -eq 2 ]] && _ccswap_accounts_reply "$cur"
            ;;
        completion)
            [[ "$COMP_CWORD" -eq 2 ]] && _ccswap_reply "$cur" __SHELLS__
            ;;
        profiles)
            [[ "$COMP_CWORD" -eq 2 ]] && _ccswap_reply "$cur" add remove
            ;;
        config)
            [[ "$COMP_CWORD" -eq 2 ]] && _ccswap_reply "$cur" set
            ;;
        service)
            [[ "$COMP_CWORD" -eq 2 ]] && _ccswap_reply "$cur" install uninstall status logs
            ;;
    esac
    if [[ "$cur" == -* ]]; then
        case "${COMP_WORDS[1]}" in
            sync|switch) _ccswap_reply "$cur" -y --yes --json --help ;;
            forget) _ccswap_reply "$cur" -y --yes --purge --json --help ;;
            list|status|profiles|browsers|doctor) _ccswap_reply "$cur" --json --help ;;
            *) _ccswap_reply "$cur" --help ;;
        esac
    fi
    return 0
}

complete -F _ccswap ccswap
complete -F _ccswap claude-chrome-swap
"""


def _bash() -> str:
    return _fill(_BASH)


_ZSH = """\
#compdef ccswap
# Shell completion for ccswap (zsh).
# Install with: ccswap completion zsh > "${fpath[1]}/_ccswap" && compinit

_ccswap_accounts() {
    local json
    json="$(ccswap list --json 2>/dev/null)" || return 0
    if command -v python3 >/dev/null 2>&1; then
        printf '%s' "$json" | python3 -I -c '__ACCOUNTS_SNIPPET__' 2>/dev/null
    elif command -v python >/dev/null 2>&1; then
        printf '%s' "$json" | python -I -c '__ACCOUNTS_SNIPPET__' 2>/dev/null
    else
        printf '%s\\n' "$json" | sed -nE '__ACCOUNTS_SED__'
    fi
}

_ccswap() {
    local -a commands accounts
    commands=(__COMMANDS__)
    _arguments -C \\
        '(-h --help --version)'{-h,--help}'[show help]' \\
        '--version[show version]' \\
        '1:command:->command' \\
        '*::arg:->args'
    case "$state" in
        command)
            _values 'ccswap command' "${commands[@]}"
            ;;
        args)
            # With -C, CURRENT counts from the subcommand, so 2 is its first argument.
            case "${line[1]}" in
                switch|forget)
                    if (( CURRENT == 2 )); then
                        local text
                        text="$(_ccswap_accounts)"
                        if [[ -n "$text" ]]; then
                            accounts=(${(f)text})
                            _values 'account' "${accounts[@]}"
                        fi
                    fi
                    ;;
                completion)
                    (( CURRENT == 2 )) && _values 'shell' __SHELLS__
                    ;;
                profiles)
                    (( CURRENT == 2 )) && _values 'action' add remove
                    ;;
                config)
                    (( CURRENT == 2 )) && _values 'action' set
                    ;;
                service)
                    (( CURRENT == 2 )) && _values 'action' install uninstall status logs
                    ;;
                *)
                    return 1
                    ;;
            esac
            ;;
    esac
}

compdef _ccswap ccswap
compdef _ccswap claude-chrome-swap

# An autoloaded completion file runs as the function body on first use, so call
# the function explicitly then; the guard keeps sourcing this file quiet.
if (( CURRENT )); then
    _ccswap "$@"
fi
"""


def _zsh() -> str:
    return _fill(_ZSH)


_FISH = """\
# Shell completion for ccswap (fish).
# Install with: ccswap completion fish > ~/.config/fish/completions/ccswap.fish

function __ccswap_accounts
    set -l json (ccswap list --json 2>/dev/null)
    if test -n "$json"
        if type -q python3
            string join \\n $json | python3 -I -c '__ACCOUNTS_SNIPPET__' 2>/dev/null
        else if type -q python
            string join \\n $json | python -I -c '__ACCOUNTS_SNIPPET__' 2>/dev/null
        else
            string join \\n $json | sed -nE '__ACCOUNTS_SED__'
        end
    end
end

for cmd in ccswap claude-chrome-swap
    complete -c $cmd -f
    complete -c $cmd -n '__fish_use_subcommand' -s h -l help -d 'show help'
    complete -c $cmd -n '__fish_use_subcommand' -l version -d 'show version'
    complete -c $cmd -n '__fish_use_subcommand' -a '__COMMANDS__'
    complete -c $cmd -n '__fish_seen_subcommand_from switch forget' -a '(__ccswap_accounts)'
    complete -c $cmd -n '__fish_seen_subcommand_from completion' -a '__SHELLS__'
    complete -c $cmd -n '__fish_seen_subcommand_from profiles' -a 'add remove'
    complete -c $cmd -n '__fish_seen_subcommand_from config' -a 'set'
    complete -c $cmd -n '__fish_seen_subcommand_from service' -a 'install uninstall status logs'
    complete -c $cmd -n '__fish_seen_subcommand_from sync switch' -s y -l yes -d 'no asking'
    complete -c $cmd -n '__fish_seen_subcommand_from forget' -s y -l yes -d 'no asking'
    complete -c $cmd -n '__fish_seen_subcommand_from forget' -l purge -d 'delete unlabelled too'
    complete -c $cmd -n '__fish_seen_subcommand_from list status sync switch' -l json
    complete -c $cmd -n '__fish_seen_subcommand_from profiles browsers' -l json
    complete -c $cmd -n '__fish_seen_subcommand_from forget doctor' -l json
end
"""


def _fish() -> str:
    return _fill(_FISH)
