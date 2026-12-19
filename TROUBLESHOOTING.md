# Troubleshooting

Most problems show up in this one command. Run it first:

```bash
ccswap doctor
```

The lines are prefixed with the check result: `✓` is ok, `!` is a warning,
`✗` is a failure and `-` is information. `ccswap doctor` exits with code 1
only when a line is a failure; warnings still exit with code 0, so read the
lines, not just the exit code.

Each case below shows the `ccswap doctor` output that points at it and the
fix. Other commands that help while you work through a case are
`ccswap status`, `ccswap list`, `ccswap profiles`, `ccswap browsers`,
`ccswap config` and `ccswap service logs`. Account names in the examples
(`you@example.com`, `me@example.org`) are placeholders, and profile names
are examples: yours will differ.

- [Claude in Chrome shows signed out after a switch](#1-claude-in-chrome-shows-signed-out-after-a-switch)
- [Chrome did not reopen, or reopened without the last session](#2-chrome-did-not-reopen-or-reopened-without-the-last-session)
- [The desktop prompt does not appear](#3-the-desktop-prompt-does-not-appear)
- [Several Chrome profiles: only some follow the account](#4-several-chrome-profiles-only-some-follow-the-account)

## 1. Claude in Chrome shows signed out after a switch

This is expected on the first use of an account in a profile. ccswap has no
saved sign-in for that account in that profile yet, so the switch clears the
profile and leaves it signed out until you sign in once. Sign in to claude.ai
first, then to the extension: the extension keeps its tokens in memory only
and signs back in from the profile's claude.ai web login, so both halves are
needed. The sign-in is saved the next time you switch away from that account,
and from then on it is restored automatically.

`ccswap doctor` shows the missing or expired web login, and flags any saved
sign-in whose web login is expired or was never saved:

```
! chrome/Default claude.ai: web login missing: sign in to claude.ai in this profile
! chrome/Default snapshots: stale (web login expired or not saved): you@example.com; sign in again once after switching to them
```

If the claude.ai web login has expired, the first line reads instead:

```
! chrome/Default claude.ai: web login expired: sign in to claude.ai again
```

`ccswap list` shows the same state as `waiting for sign-in` for that profile,
and `ccswap status` shows `[awaiting sign-in]` with `claude.ai web login:
missing`.

Fix:

1. In that profile, sign in to claude.ai as the account Claude Code is using
   (`ccswap status` shows it as `claude code`). When the switch reopens the
   browser, it opens the claude.ai sign-in page in that profile already,
   unless you turned it off with `ccswap config set open_sign_in false`. If
   no page opened, go to `https://claude.ai/login` and check `ccswap config`.
2. Open the Claude in Chrome extension in that profile and sign in to the
   same account.
3. Carry on as normal. The next switch away from this account saves both the
   claude.ai web login and the extension sign-in, and later switches restore
   them.
4. If doctor also flags a snapshot as stale, that saved sign-in has an
   expired or missing web login. After you switch to that account, sign in
   to claude.ai in that profile once as well; it is then re-saved on the next
   switch away.

## 2. Chrome did not reopen, or reopened without the last session

ccswap only relaunches a browser that it closed itself. If the browser was
already closed when you ran `ccswap sync` or the account changed, the files
are swapped in place and no window opens: open the browser yourself. If
ccswap did close a running browser, it relaunches the profiles that were
open, with the last session restored when `restore_session` is on (the
default).

First check the executable line. If ccswap cannot find the browser to launch,
doctor says:

```
! Google Chrome executable: not found; restarts will fail
```

The browser name differs for other browsers. The swap itself can still
succeed in this state; the sync then ends with a message like `signed in, but
could not reopen Google Chrome: ...`. Open the browser manually and fix the
lookup:

1. Install the browser, or put its binary on `PATH` for the user running
   ccswap. On Linux ccswap looks for the usual binary names, on macOS for the
   app in `/Applications` or `~/Applications`, and on Windows for the normal
   install locations and `PATH`.
2. Or point ccswap at it explicitly and re-check:

   ```bash
   export CCSWAP_BROWSER_BIN=/path/to/the/browser
   ccswap doctor
   ```

   If the background service does the switching, run `ccswap service install`
   again from that shell so the service picks the variable up too. Doctor
   warns under `service environment` when the installed service sees
   different settings from your shell.

If doctor finds the executable but the browser came back without your last
session, check the config. Doctor does not print config values:

```bash
ccswap config
```

```
restore_session = true
```

With `restore_session = false` ccswap launches the browser without
`--restore-last-session`, so Chrome starts fresh. Turn it back on with:

```bash
ccswap config set restore_session true
```

A different message means the browser never closed, so nothing was switched
or reopened: `Google Chrome did not close in time`. On Windows, doctor
always prints this reminder (Chrome and Edge can keep running in the
background after the last window closes):

```
! background apps: turn off 'Continue running background apps when the browser is closed' (and Edge startup boost) or ccswap must end the idle background process
```

Turning those browser settings off avoids the long close. See the same case
in the FAQ in [README.md](README.md).

## 3. The desktop prompt does not appear

Before a restart, ccswap asks with a desktop prompt ("Restart now" /
"Later"). Only an explicit "Restart now" counts as yes: not answering, or a
prompt that cannot be shown, postpones the switch and ccswap asks again in
10 minutes, so a running browser stays on the old account. The prompt checks
below are the ones `ccswap doctor` runs on Linux (macOS uses a dialog and
Windows a PowerShell popup, and doctor runs no prompt check for either).

No prompt tool is installed at all:

```
! desktop prompt: notify-send missing; restarts will not ask first
```

With a display present, ccswap then restarts the browser without asking.
Install zenity, or a `notify-send` with action buttons plus a running
notification daemon, if you want to be asked. Or make the no-ask behaviour
explicit with `ccswap config set prompt false`.

No display (headless or SSH session, or a service started before the
graphical session):

```
! desktop prompt: prompt unavailable: no display for prompts (DISPLAY, WAYLAND_DISPLAY and DBUS_SESSION_BUS_ADDRESS are all unset); a running browser will not be restarted until you answer a prompt. Restart the service from a desktop session or run `ccswap config set prompt false`
```

`DISPLAY`, `WAYLAND_DISPLAY` and `DBUS_SESSION_BUS_ADDRESS` are all unset in
the process running the watcher, so no prompt can appear. Log in to a desktop
session and run `ccswap service install` again from there: on Linux the
service imports those variables into the systemd user manager and belongs to
the graphical session. If you really run headless, set
`ccswap config set prompt false` to restart without asking, or
`ccswap config set restart_on_timeout true` to restart when nobody answers
within the grace period.

`notify-send` without action buttons, and no zenity:

```
! desktop prompt: prompt unavailable: notify-send has no action buttons and zenity is missing, so every prompt would mean 'later'; install zenity or run `ccswap config set prompt false`
```

Install zenity (doctor checks for it by name) or a `notify-send` build that
supports actions, or turn the prompt off as above.

No notification daemon running is the one case doctor cannot fully see: it
checks that the tools and a display exist, not that a daemon answers.
`notify-send` then fails at switch time, ccswap falls back to zenity if one
is installed, and otherwise postpones and logs this line. Look for it with
`ccswap service logs`:

```
prompt unavailable: notify-send failed and zenity is missing; install zenity or run `ccswap config set prompt false`
```

Start the desktop session (and its notification daemon), install zenity as a
fallback, or turn the prompt off.

## 4. Several Chrome profiles: only some follow the account

ccswap manages the profiles listed as managed, and only switches those. On
first run it manages just the most recently used profile that has the
extension, so other profiles keep whatever account they were on. Doctor
shows both the managed set and how many profiles have the extension:

```
✓ Google Chrome extension: installed in 2 profile(s)
✓ managed profiles: chrome/Default
```

`ccswap profiles` shows every profile and marks the managed ones with `●`:

```
$ ccswap profiles
● chrome/Default         Personal             extension
  chrome/Profile 1       Work                 extension
```

Fix:

1. Make sure the extension is installed in the profile (`ccswap browsers`
   lists the profiles that have it, with `● managed` next to the managed
   ones). Install Claude in Chrome in that profile first if it is missing;
   doctor reports a browser with no extension under `other browsers` as
   ignored, or warns that Claude in Chrome is not installed when no browser
   has it.
2. Add the profile by its directory name, its display name, or
   `<browser>/<profile dir>` when a name matches profiles in several
   browsers:

   ```bash
   ccswap profiles add "Profile 1"
   ccswap profiles
   ```

3. Remove a profile again with `ccswap profiles remove "Profile 1"`. Its
   saved sign-ins are kept; it just stops following the account.

If doctor warns like this, no profile is managed yet, so run step 2 for a
profile that has the extension:

```
! managed profiles: none (run `ccswap profiles add NAME`)
```

## Something else

If you hit something not on this list, open an issue with the output of
`ccswap doctor` (it contains no tokens or cookies), plus `ccswap --version`
and the relevant lines from `ccswap service logs`. Never paste the contents
of the snapshot directory, cookies or token values: doctor never prints
those, and an issue does not need them. Security problems go through
[SECURITY.md](SECURITY.md), not a public issue.
