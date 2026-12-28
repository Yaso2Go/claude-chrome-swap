# claude-chrome-swap (`ccswap`)

**Keep Claude in Chrome signed in as the same account Claude Code is using.**

> Inspired by and built to work alongside **claude-swap (cswap)** by realiti4 — <https://github.com/realiti4/claude-swap>

[![CI](https://github.com/Yaso2Go/claude-chrome-swap/actions/workflows/ci.yml/badge.svg)](https://github.com/Yaso2Go/claude-chrome-swap/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/claude-chrome-swap.svg)](https://pypi.org/project/claude-chrome-swap/)
[![Python](https://img.shields.io/pypi/pyversions/claude-chrome-swap.svg)](https://pypi.org/project/claude-chrome-swap/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

![Terminal recording: ccswap status, then ccswap sync quits Chrome, saves alice's sign-in, restores bob's and reopens Chrome, then status shows bob](https://raw.githubusercontent.com/Yaso2Go/claude-chrome-swap/main/docs/media/demo.gif)

The [Claude in Chrome](https://chromewebstore.google.com/detail/fcoeoabgfenejglbffodgkkbkcdhcgfn)
extension only reaches Claude Code sessions that are signed in to the **same claude.ai
account** as the extension. If you rotate Claude Code accounts with
[cswap](https://github.com/realiti4/claude-swap) (or `/login`), you have to sign the
extension out and in again on every switch.

`ccswap` removes that chore: when the active Claude Code account changes, the browser
extension is switched to that account too.

```
$ ccswap list
Accounts:
  1: you@example.com (work)  ● active
     ├ chrome/Default (Personal)  signed in
     └ chrome/Profile 1 (Work)    saved

  2: me@example.org
     ├ chrome/Default (Personal)  saved
     └ chrome/Profile 1 (Work)    -
```

> **Not affiliated with Anthropic.** "Claude", "Claude Code" and "Claude in Chrome" are
> trademarks of Anthropic. This is an independent community tool.

<!-- Demo GIF / terminal screenshots go here once recorded. -->

## Install

Python 3.10 or newer. On Linux, macOS and Windows.

```bash
uv tool install claude-chrome-swap
# or
pipx install claude-chrome-swap
```

The latest development version: `uv tool install git+https://github.com/Yaso2Go/claude-chrome-swap`.

Both `ccswap` and `claude-chrome-swap` are installed.

## Quick start

```bash
ccswap doctor            # is a browser, the extension and a profile found?
ccswap profiles          # which profiles have Claude in Chrome (add one: ccswap profiles add "Profile 1")
ccswap sync              # make the browser match the account Claude Code is using now
ccswap service install   # keep it in sync automatically from now on (starts at login)
ccswap                   # the interactive screen
```

The first time an account is used, the profile has no saved sign-in for it yet: sign in to
**claude.ai and to the extension, once**. Both are captured the next time you switch away,
and from then on switching is automatic. To make that one sign-in quick, the browser reopens
with the claude.ai sign-in page already open in that profile (`ccswap config set open_sign_in
false` turns this off).

![The ccswap interactive screen: accounts x profiles grid, saved sign-ins and an activity log](https://raw.githubusercontent.com/Yaso2Go/claude-chrome-swap/main/docs/media/tui.png)

Everything it does:

| Command | What it does |
|---|---|
| `ccswap` | Interactive screen: accounts x profiles, saved sign-ins, service state. Keys: `s` sync, `p` pause/resume, `a`/`r` add/remove profile, `f` forget, `q` quit |
| `ccswap list` | Known accounts, which one is active, where each is signed in or saved |
| `ccswap status [--json]` | One-screen summary |
| `ccswap sync [-y]` | Make the browser match the active Claude Code account now |
| `ccswap switch <num\|email\|alias>` | Put the extension on an account without touching Claude Code |
| `ccswap watch` | The foreground watcher (what the service runs) |
| `ccswap profiles [add\|remove NAME]` | Choose which browser profiles follow the account |
| `ccswap browsers` | Detected browsers and their profiles that have the extension |
| `ccswap forget <account>` | Delete the saved sign-ins of an account |
| `ccswap pause` / `resume` | Stop / start following account changes |
| `ccswap config [set KEY VALUE]` | `grace_seconds`, `prompt`, `browser`, `poll_seconds`, `restore_session`, `open_sign_in`, `restart_on_timeout`, `wait_for_session` |
| `ccswap service install\|uninstall\|status\|logs` | Background service |
| `ccswap completion bash\|zsh\|fish` | Print a shell completion script (see below) |
| `ccswap doctor` | Check that everything is set up |

Accounts can be named by number (see `ccswap list`), email address or cswap alias.
If cswap is installed, ccswap reads only the emails, ids and aliases from its account
list, never its credentials.

Output is coloured on a terminal and plain text when piped. Set `NO_COLOR=1` to turn
colour off. `CCSWAP_THEME=light` switches the interactive screen to a light palette.

### Shell completions

`ccswap completion <shell>` prints a completion script; install it once:

```bash
ccswap completion bash >> ~/.bashrc   # bash: then restart the shell or `source ~/.bashrc`
ccswap completion zsh > "${fpath[1]}/_ccswap"   # zsh: then `autoload -Uz compinit && compinit`
ccswap completion fish > ~/.config/fish/completions/ccswap.fish   # fish
```

After that, `ccswap <TAB>` completes commands, and `ccswap switch <TAB>` (and
`ccswap forget <TAB>`) completes account numbers, emails and cswap aliases. Account
candidates come from `ccswap list --json` at completion time, so they are always
the accounts `ccswap switch` accepts; no extra dependency is needed.

## How it works

```
  cswap / /login                ccswap watch (every ~3 s)
  rewrites ~/.claude.json  -->  reads oauthAccount.accountUuid
                                       |
                          changed on 2 reads in a row?
                                       |
              notice: "Chrome restarts in 15 s" (or Not now)
                                       |
   1. quit the browser  -->  2. save this profile's extension storage and claude.ai
                                 cookies as a snapshot
                                       |
   4. reopen the browser,   <--  3. install the snapshot of the new account
      last session restored         (or none: clear both, sign in once, captured next time)
```

- The active Claude Code account is `oauthAccount.accountUuid` in `~/.claude.json`
  (or `$CLAUDE_CONFIG_DIR/.claude.json`). With an API-key login there is nothing to follow.
- The extension keeps its sign-in in `chrome.storage.local`, a LevelDB directory per
  profile: `<User Data>/<Profile>/Local Extension Settings/fcoeoabgfenejglbffodgkkbkcdhcgfn/`.
  One profile holds one account. ccswap reads which one from the newest write to the
  `accountUuid` key.
- The extension keeps its tokens in memory only. After every browser start it signs back in
  silently with the profile's **claude.ai web login** (the `sessionKey` cookie on
  `claude.ai`). So the real per-account credential is the extension's storage **plus** the
  profile's claude.ai cookies, and a switch swaps both. Without the cookies the extension
  would sign straight back in as the old account.
- Only cookies on `claude.ai` and its subdomains are touched. `claude.com`,
  `platform.claude.com` (Console) and `anthropic.com` logins are left alone. Cookie rows are
  copied exactly as the browser stored them (encrypted); ccswap never decrypts anything.
- Chrome keeps both databases open while it runs, so the browser is closed for a moment,
  the files are swapped in one step (the cookie rows in a single SQLite transaction, with
  the row count checked and the old rows put back on any failure), and the browser comes
  back with your tabs.
- A snapshot only works in the same browser install and keyring it was saved from (cookie
  values are encrypted with a per-install key; ccswap cannot detect a mismatch). A hot journal left
  by a crashed browser is recovered automatically by SQLite; no retry is needed.
- A profile with no snapshot for the new account gets its claude.ai cookies and extension
  storage cleared, so you sign in fresh instead of staying on the old account.
- `ccswap status` and `ccswap doctor` show per profile whether the claude.ai web login is
  present, expired or missing, and flag a snapshot whose web login expired as stale.
- Saved sign-ins live under the ccswap state directory in
  `snapshots/<browser>/<profile>/<account>/` (the extension storage plus `ccswap-cookies.json`).
- First run manages only the most recently used profile that has the extension; add the
  others with `ccswap profiles add`.

## Supported platforms

| | Linux | macOS | Windows |
|---|---|---|---|
| Browsers | Chrome (stable, beta, dev), Chromium, Brave, Edge, Vivaldi, Opera (also snap Chromium; flatpak browsers are not supported, their process ids live in a sandbox) | Chrome (+ Beta, Canary), Chromium, Brave, Edge, Vivaldi, Opera, Arc | Chrome (+ Beta, SxS), Chromium, Brave, Edge, Vivaldi, Opera, Arc |
| Close browser | `SIGTERM` to the main process | `osascript quit app`, fallback `SIGTERM` | `taskkill /PID` (no `/F`) |
| Restart prompt | `notify-send`, else `zenity` | `osascript display dialog` | PowerShell `Popup` |
| Service | systemd user unit | LaunchAgent | Task Scheduler (logon task, no time limit, runs on battery, restarts on failure) |
| State directory | `~/.local/share/claude-chrome-swap` | `~/Library/Application Support/claude-chrome-swap` | `%LOCALAPPDATA%\claude-chrome-swap` |

Vivaldi and Arc use the same profile layout as Chrome (`Default` / `Profile N` with
`Local Extension Settings` and `Network/Cookies` or `Cookies`). Opera does too since
v102, when its `Default` profile moved inside its user-data folder; older Opera
installs kept the profile files in that folder itself and are not recognised. On
Windows, Opera's user data lives in `%APPDATA%` (Roaming) rather than
`%LOCALAPPDATA%`, and Arc's lives in its MSIX package folder under
`%LOCALAPPDATA%\Packages\...`. Arc has no Linux build.

Linux is the platform it was proven on. macOS and Windows are covered by unit tests
and CI but have had far less real-world use: bug reports are very welcome.

## Troubleshooting

Start with `ccswap doctor`. The cases people hit, each with the `ccswap
doctor` output that shows it and the fix, are collected in
[TROUBLESHOOTING.md](TROUBLESHOOTING.md):

- Claude in Chrome shows signed out after a switch (first use of that account
  in this profile: sign in to claude.ai and the extension once).
- Chrome did not reopen, or reopened without the last session.
- The desktop prompt does not appear (no notification daemon, headless
  session).
- Several Chrome profiles: which ones ccswap manages (`ccswap profiles`).

If you hit something not on that list, open an issue with `ccswap doctor`
output (it contains no tokens or cookies).

## FAQ

**Why does Chrome restart?**
The extension's storage and the claude.ai cookies are databases that Chrome holds open
and locked while it runs. They can only be swapped safely when the browser is closed. ccswap
shows a notice first (*Restart now* / *Not now*). If you ignore it, the browser restarts when
the countdown ends; *Not now* switches the next time you close the browser yourself, with
no further questions. Either way the browser reopens with your last session restored. To
skip the notice, run `ccswap config set prompt false`.

**Why can't it reuse cswap's login?**
Claude Code and the Claude in Chrome extension sign in through different OAuth clients
with different scopes, so a Claude Code token cannot be used by the extension, and
ccswap does not try. What it does is remember the extension's own sign-in per account
and swap it.

**What does a switch change?**
In that profile: the extension's storage and the claude.ai web login, both to the new
account. Console / claude.com / anthropic.com logins and every other site are untouched.

**Do I have to sign in for every account?**
Once per account and profile: sign in to claude.ai, then to the extension. After that the
saved sign-in is restored on every switch.

**Which accounts does it know?**
Every account with a saved sign-in, the active Claude Code account, and (when cswap is
installed) the accounts in cswap's list.

**Can it follow several profiles or browsers?**
Yes. `ccswap profiles add NAME` for each profile that has the extension.

**It says "no saved sign-in yet".**
That account has not been used in this profile since ccswap was installed. Sign in to
claude.ai and to the extension once; both are saved when you next switch away.

**Does `ccswap switch` last?**
Only until Claude Code's own account changes. The choice is remembered (also across
watcher restarts); when Claude Code moves to another account the extension follows it
again. `ccswap switch` to Claude Code's current account ends the manual choice at once.

**Windows: the browser "did not close in time".**
Chrome and Edge can keep running in the background after the last window is closed
("Continue running background apps when Google Chrome is closed", Edge "Startup boost").
ccswap asks politely first, then closes the whole process tree, and as a last resort ends
the idle background process. Turning those settings off avoids it; `ccswap doctor` reminds
you on Windows.

**The prompt: what happens if I don't answer?**
The switch goes ahead: not answering within the grace period (15 s,
`ccswap config set grace_seconds N`) restarts the browser, the way cswap switches without
asking. *Not now*, closing the notification, missing action support or a failing tool all
mean "not now": ccswap never asks again for that change. It switches quietly the next time
the browser is closed. This is the same on Linux, macOS and Windows. To make an unanswered
prompt mean "not now" instead, run `ccswap config set restart_on_timeout false` (the dialog
text then says so). With no prompt tool installed at all it restarts without
asking; if `notify-send` has no action buttons and `zenity` is missing, `ccswap doctor`
says "prompt unavailable": install zenity or run `ccswap config set prompt false`.

**The switch waits while Claude is using the browser.** A restart would cut off a Claude
session in that browser, so the service leaves it alone and tries again every 10 minutes. It
switches at the first try that finds no session, or finds the browser closed. A session in any
profile counts, and so does one whose storage ccswap cannot read. With several browsers, the ones after a
browser in use wait too. To switch at once, run `ccswap sync` or `ccswap switch`: those don't
wait, though they stop without closing the browser if a storage lock cannot be checked. To turn this off, run `ccswap config set wait_for_session false`. ccswap looks only at
the moment of the switch, so a session that is reconnecting just then can still be cut off.

**The service uses a different Claude config folder.**
`ccswap service install` copies `CLAUDE_CONFIG_DIR`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and
any `CCSWAP_*` variable from your shell into the service. `ccswap doctor` warns when they
no longer match; run `ccswap service install` again.

**How do I stop it?**
`ccswap pause`, or `ccswap service uninstall`. Saved sign-ins stay until you run
`ccswap forget <account>` or delete the state directory.

## Security

Saved sign-ins contain the extension's **OAuth tokens** and your **claude.ai session
cookies**. The cookies stay encrypted with the browser's own key, so they only work in the
same browser install, but treat the state directory like an SSH key.

- The `snapshots/` directory is created `0700` and files `0600` on Linux and macOS; on
  Windows they inherit the permissions of your profile folder. `ccswap doctor` flags
  loose permissions.
- Files are written atomically (copied to a temporary name, then renamed).
- Token and cookie values are never printed or logged. `ccswap forget ACCOUNT` deletes that
  account's snapshots, cookies included. Unlabelled copies (kept when a store could not be tied to an account) and
  crash leftovers still hold tokens: `ccswap doctor` lists them and
  `ccswap forget --purge` deletes them; copies older than 30 days are pruned automatically.
- Logs and `state.json` contain your account emails; they stay on your machine in the state
  directory.
- A switch swaps the sign-in by renames only: a crash or a full disk leaves the old copy
  in place and the next sync repairs what was interrupted. The browser is always reopened.
- ccswap reads the browser's storage directly; it makes no network requests.
- Nothing is sent anywhere. There is no telemetry.

To report a vulnerability see [SECURITY.md](SECURITY.md).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). Short version:

```bash
uv venv && uv pip install -e '.[dev]'
uv run ruff check . && uv run ruff format --check . && uv run pytest
```

## Credits

Inspired by and built to work alongside
[claude-swap (cswap)](https://github.com/realiti4/claude-swap) by **realiti4**
(MIT licensed). The look and feel of ccswap (colours, `●` / `├ └` glyphs, the command
list layout, the interactive screen) follows cswap's on purpose so the two feel like one
family, and a few small snippets are adapted from it; [NOTICE](NOTICE) lists them and
carries cswap's licence.

Built with [Rich](https://github.com/Textualize/rich), [Textual](https://github.com/Textualize/textual)
and [psutil](https://github.com/giampaolo/psutil).

## License

[MIT](LICENSE) © 2026 Yassin Rakha. Not affiliated with Anthropic.
