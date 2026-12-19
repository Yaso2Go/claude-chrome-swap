# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Troubleshooting page (`TROUBLESHOOTING.md`), linked from the README: the cases people hit,
  each with the `ccswap doctor` output that shows it and the fix (signed out after a first
  switch, Chrome not reopening or reopening without the last session, a desktop prompt that
  does not appear, and which of several profiles ccswap manages).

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
