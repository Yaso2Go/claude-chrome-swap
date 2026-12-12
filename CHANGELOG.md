# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## Unreleased

### Changed
- A switch now swaps the profile's **claude.ai web login** (cookies on `claude.ai` and its
  subdomains, copied encrypted, in one SQLite transaction with rollback) together with the
  extension storage: the extension keeps its tokens in memory and silently signs back in
  from that web login. A profile with no snapshot for the target account has both cleared.
  Snapshots saved by earlier versions have no cookies and are reported as stale.
- First run manages only the most recently used profile that has the extension.
- `ccswap status` shows emails and the web login state; `ccswap doctor` reports only
  browsers with the extension (the rest collapse into one info line) and checks each
  managed profile's web login.

### Fixed
- Windows: several `chrome.exe` installs (Stable, Beta, Dev, Canary, Chromium) are told apart
  by their executable path; a bare Stable process no longer matches Beta and friends.
- CI: `uv venv` + `uv run`, and `mypy --platform win32/darwin` on Linux; the three
  platform-only type errors are gone.
- The watcher retries a sync that raised, not only one that returned `failed`.
- `state.json` is updated under `state.lock`; a sync merges only what it owns, so `pause`,
  `config set` and `profiles` changes made during a sync (or its prompt) are kept. Pausing
  during the prompt stops the restart.
- One prompt rule everywhere: a timeout means "later" (opt in to the old behaviour with
  `restart_on_timeout`); `doctor` reports an unusable prompt.
- A duplicate watcher exits 0, so systemd restarts real crashes and launchd stops respawning
  duplicates (`KeepAlive` is now `SuccessfulExit=false`).
- The service carries `CLAUDE_CONFIG_DIR`, `XDG_*` and `CCSWAP_*`; the systemd unit dir
  follows `XDG_CONFIG_HOME`; `doctor` warns about drift.
- Windows: atomic writes retry a transient `PermissionError`; a failing final state save is a
  `failed` result; the service status no longer depends on the Windows language; the task is
  bound to the installing user.
- Failed copies (full disk) no longer leave partial token copies behind.
- macOS relaunch goes through `open -a`; a renamed host no longer hides a running browser.

### Added
- `status`, `list` and `doctor` preview the first-sync choice; the watcher re-detects
  browsers hourly; `service logs -f`; `--json` for `sync`, `switch` and `forget`.

## [Unreleased]

### Fixed

- The browser is always reopened, even when saving or restoring a sign-in fails; the failure
  is reported (and retried) instead of escaping.
- Saving and restoring snapshots swap by rename and keep the old copy until the new one is in
  place; interrupted swaps are repaired at the start of the next sync.
- Linux/macOS only signal a pid after checking it is this machine's Chromium main process
  (stale and reused pids, other hosts' locks and helper processes are ignored). Flatpak
  browsers are no longer detected, since their pids live in a sandbox.
- Windows: closing escalates (WM_CLOSE, process tree, idle background process) and waits for
  helper processes; the scheduled task has no 72 h limit, runs on battery and restarts.
- Re-checks for a running browser and a changed Claude Code account around the swap; refuses
  to swap a store the browser still has locked.
- An unreadable store no longer overwrites a good snapshot (kept aside instead).
- Prompts: only an explicit yes restarts; dismissal, timeouts of our own and tool failures
  postpone.
- `ccswap forget --purge`, unlabelled-copy aging (30 days) and a doctor warning.
- `ccswap switch` is remembered until Claude Code's account changes.
- Reads Claude Code's legacy `.config.json`; understands `--user-data-dir PATH`; a corrupt
  `state.json` is kept as `state.json.bad`.
- systemd unit escapes `%`/`$`, no respawn loop, imports the display variables; launchd log is
  trimmed; macOS fallback launch keeps the profile flags and finds `~/Applications`.

## [0.1.0] - 2026-12-12

First release.

### Added

- Follows the active Claude Code account (`oauthAccount.accountUuid` in `~/.claude.json`,
  honouring `CLAUDE_CONFIG_DIR`) and switches the Claude in Chrome extension's sign-in to it.
- Chromium browsers on Linux, macOS and Windows: Chrome (stable, beta, dev/canary),
  Chromium, Brave and Edge, with multiple profiles per browser.
- Reads which account a profile holds from the extension's LevelDB write-ahead log.
- Per-account sign-in snapshots (`0700` / `0600`, atomic writes), restored on switch.
- Graceful browser quit and relaunch with the last session restored, with a desktop
  confirmation (*Restart now* / *Later*) on every platform.
- Background watcher with debounce, single-instance lock and a rotating log file;
  service install for systemd (user), LaunchAgent and Task Scheduler.
- Commands: `list`, `status`, `sync`, `switch`, `watch`, `profiles`, `browsers`, `forget`,
  `pause`, `resume`, `config`, `service`, `doctor`; `--json` where it makes sense.
- Accounts can be named by number, email or cswap alias; reads cswap's account list
  (emails, ids, aliases only) when cswap is installed.
- Coloured Rich output in the style of claude-swap (cswap), plain text when piped or with
  `NO_COLOR`, and a live-spinner animation of the switch steps.
- Interactive Textual screen (`ccswap` with no arguments): accounts x profiles grid, saved
  sign-ins, service state; keys `s` `p` `a` `r` `f` `q`.
