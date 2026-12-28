#!/usr/bin/env bash
# lanes.sh — what each claude-chrome-swap ci-hub lane runs; lanes.toml says when.
#
#   lanes.sh <lane>    install | ruff | format | mypy | test
#   lanes.sh --list    implemented lane ids, one per line
#
# Exit contract: 0 pass · 1 the code failed (every step still runs) · 2 infra (a tool or input is
# missing: retried once, says nothing about the code). A timeout is a failure.
#
# Inputs (<P> = ci-hub's env prefix, found from the one exported *_WORKDIR): <P>WORKDIR (the tree under
# test, required), <P>OUT (steps.tsv + junit), <P>CACHE (shared across jobs: uv cache and Pythons),
# <P>RUNTIME (per-lane scratch).
#
# Linux only: ci-hub has no macOS or Windows runners (ci.yml ran those too).
# No uv.lock: like ci.yml, every run resolves ".[dev]" fresh. The install lane does that with network;
# the others reuse its cache with --offline.

set -euo pipefail

LANE_IDS=(install ruff format mypy test)
DEV_PY=3.12                       # lint, format and types
TEST_PYS=(3.10 3.11 3.12 3.13)    # ci.yml's matrix
FETCH_PYS=(3.10 3.13)             # not in AlmaLinux; 3.11 and 3.12 are /usr/bin's
FAILED=0

infra() { printf 'lane: infra error: %s\n' "$*" >&2; exit 2; }

prefix() {
  local vars
  vars=$(compgen -e | grep '_WORKDIR$' || true)
  [ "$(printf '%s' "$vars" | grep -c .)" -eq 1 ] || infra "expected one exported <PREFIX>WORKDIR, found: ${vars:-none}"
  printf '%s' "${vars%WORKDIR}"
}

input() { local v="${PRE}$1"; printf '%s' "${!v:-}"; }

# step <name> <command...>: keep going on a failure, so every check reports.
step() {
  local name=$1 start rc=0 state
  shift
  printf '== step: %s\n' "$name"
  start=$(date +%s)
  "$@" || rc=$?
  if [ "$rc" -eq 0 ]; then state=pass; else state=fail; FAILED=1; fi
  [ -z "$OUT" ] || printf '%s\t%s\t%s\t\n' "$name" "$state" "$(( $(date +%s) - start ))" >> "$OUT/steps.tsv"
  printf '   %s: %s (exit %s)\n' "$state" "$name" "$rc"
}

# run <python version> <command...>: the command in a throwaway env holding the project and its dev deps.
run() {
  local v=$1
  shift
  uv run --quiet --isolated --no-project --python "$v" --with-editable '.[dev]' -- "$@"
}

# env_ok <python version>: a resolve or interpreter failure offline is infra, not the code's fault.
env_ok() { run "$1" python -c '' || infra "cannot build the py$1 environment (the install lane fills the cache)"; }

lane_install() {
  local v
  UV_PYTHON_DOWNLOADS=manual uv python install --quiet --no-bin "${FETCH_PYS[@]}" \
    || infra "could not fetch Python ${FETCH_PYS[*]}"
  # a broken pyproject.toml fails here: that one is the code's fault
  for v in "${TEST_PYS[@]}"; do
    uv python find --no-project "$v" >/dev/null || infra "no Python $v (3.11 and 3.12 come from /usr/bin)"
    step "deps-py$v" run "$v" python -c ''
  done
}

lane_ruff() {
  env_ok "$DEV_PY"
  step ruff-check run "$DEV_PY" ruff check --no-cache .
}

lane_format() {
  env_ok "$DEV_PY"
  step ruff-format run "$DEV_PY" ruff format --no-cache --check .
}

lane_mypy() {
  env_ok "$DEV_PY"
  step mypy run "$DEV_PY" mypy --cache-dir "$RUNTIME/mypy"
  step mypy-win32 run "$DEV_PY" mypy --cache-dir "$RUNTIME/mypy" --platform win32
  step mypy-darwin run "$DEV_PY" mypy --cache-dir "$RUNTIME/mypy" --platform darwin
}

suite() { # suite <python version>
  PYTHONUTF8=1 run "$1" python -m pytest -rfE -p no:cacheprovider ${OUT:+--junitxml="$OUT/junit-py$1.xml"}
}

lane_test() {
  local v
  for v in "${TEST_PYS[@]}"; do
    env_ok "$v"
    step "pytest-py$v" suite "$v"
  done
}

main() {
  local lane=${1:-} id known=0 workdir
  case "$lane" in
    --list) printf '%s\n' "${LANE_IDS[@]}"; return 0 ;;
    '') printf 'usage: lanes.sh <lane> | --list\n' >&2; return 2 ;;
  esac
  for id in "${LANE_IDS[@]}"; do [ "$id" = "$lane" ] && known=1; done
  [ "$known" -eq 1 ] || { printf 'lanes.sh: unknown lane %s (try --list)\n' "$lane" >&2; return 2; }
  PRE=$(prefix)
  workdir=$(input WORKDIR)
  OUT=$(input OUT)
  CACHE=$(input CACHE); CACHE=${CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/ccswap-ci}
  RUNTIME=$(input RUNTIME); RUNTIME=${RUNTIME:-$(mktemp -d)}
  export UV_CACHE_DIR="$CACHE/uv" UV_PYTHON_INSTALL_DIR="$CACHE/python" UV_PYTHON_DOWNLOADS=never \
    UV_NO_PROGRESS=1 PYTHONDONTWRITEBYTECODE=1
  command -v uv >/dev/null || infra "uv is not on PATH (toolchain.toml pins it)"
  mkdir -p "$CACHE" "$RUNTIME" || infra "cannot create $CACHE or $RUNTIME"
  if [ "$lane" != install ]; then
    # only the install lane may write the shared cache, and uv must write to its own: use a private copy
    export UV_OFFLINE=1 UV_CACHE_DIR="$RUNTIME/uv-cache"
    if [ -d "$CACHE/uv" ]; then cp -a "$CACHE/uv" "$UV_CACHE_DIR" || infra "could not copy the uv cache"; fi
  fi
  cd "$workdir" || infra "cannot enter $workdir"
  if [ -n "$OUT" ]; then mkdir -p "$OUT"; : > "$OUT/steps.tsv"; fi
  "lane_$lane"
  return "$FAILED"
}

main "$@"
