# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- The background service no longer restarts a browser while a Claude session is using it. It
  tries again every 10 minutes. `ccswap config set wait_for_session false` turns this off.
- A profile whose storage lock cannot be checked is no longer switched, and the browser is not
  restarted for it.
- Vivaldi, Opera and Arc as supported browsers on the platforms each ships on
  (Arc has no Linux build). Opera's Windows user data is read from the Roaming
  `%APPDATA%` folder, where Opera keeps it, instead of LocalAppData.
- Troubleshooting page (`TROUBLESHOOTING.md`), linked from the README: the cases people hit,
  each with the `ccswap doctor` output that shows it and the fix (signed out after a first
  switch, Chrome not reopening or reopening without the last session, a desktop prompt that
  does not appear, and which of several profiles ccswap manages).
- Shell completions for bash, zsh and fish: `ccswap completion bash|zsh|fish` prints
  a script. Commands complete after `ccswap`, and account numbers, emails and cswap
  aliases (from `ccswap list --json`) complete after `ccswap switch` and
  `ccswap forget`.

## [0.1.2] - 2026-12-15

### Changed
- Switching works like cswap's: an unanswered restart notice now switches when its countdown
  ends (`restart_on_timeout` defaults to true, `grace_seconds` to 15). Existing installs
  move to the new defaults once; a value set later is kept.
- *Not now* (was *Later (10 min)*) no longer asks again every 10 minutes. ccswap switches
  quietly the next time you close the browser.

### Fixed
- On GNOME, an unanswered notice no longer leads to a second zenity dialog. A critical
  notification never expires there, so ccswap's own deadline counts as "unanswered".

## [0.1.1] - 2026-12-14

### Fixed
- `ccswap sync` / `switch` in a terminal no longer prints the finished steps twice: the live
  spinner stops before the result line.

### Changed
- `LICENSE` is plain MIT (GitHub now detects it); cswap's licence and the list of adapted parts
  live in `NOTICE`, which ships in the package too.
- The README shows a demo GIF and a screenshot of the interactive screen.

## [0.1.0] - 2026-12-13

First release.

### Added

- Follows the active Claude Code account (`oauthAccount.accountUuid` in `~/.claude.json`,
  honouring `CLAUDE_CONFIG_DIR`) and switches the Claude in Chrome extension's sign-in to it.
- A switch swaps the profile's **claude.ai web login** (cookies on `claude.ai` and its
  subdomains, copied still encrypted, in one SQLite transaction with rollback) together with
  the extension's storage: the extension keeps its tokens in memory and silently signs back
  in from that web login. Other sites' cookies are never touched.
- Per-account snapshots (`0700` / `0600`, swapped by rename, interrupted swaps repaired on the
  next sync). An account with no snapshot gets a clean profile and the browser reopens on the
  claude.ai sign-in page (`open_sign_in`), so the one-time sign-in is a click away.
- Chromium browsers on Linux, macOS and Windows: Chrome (stable, beta, dev/canary), Chromium,
  Brave and Edge, with multiple profiles per browser. First run manages only the most recently
  used profile that has the extension.
- Reads which account a profile holds from the extension's LevelDB (log and tables).
- Graceful browser quit and relaunch with the last session restored, behind a desktop
  confirmation (*Restart now* / *Later*) on every platform; a timeout means "later".
- Background watcher with debounce, single-instance lock, retries and a rotating log file;
  service install for systemd (user), LaunchAgent and Task Scheduler.
- Commands: `list`, `status`, `sync`, `switch`, `watch`, `profiles`, `browsers`, `forget`,
  `pause`, `resume`, `config`, `service`, `doctor`; `--json` where it makes sense.
- Accounts can be named by number, email or cswap alias; reads cswap's account list (emails,
  ids, aliases only, never credentials) when cswap is installed.
- Coloured Rich output in the style of claude-swap (cswap), plain text when piped or with
  `NO_COLOR`, a live-spinner animation of the switch steps, and an interactive Textual screen
  (`ccswap` with no arguments).
