# Security policy

## What is sensitive here

ccswap stores a copy of the Claude in Chrome extension's sign-in (OAuth tokens) for each
account so it can restore it later. That is the one thing worth protecting.

- Snapshots live in the state directory under `snapshots/`, directories `0700` and files
  `0600` on Linux and macOS. On Windows they inherit your profile folder's permissions.
- Token values are never printed or logged. ccswap makes no network requests and has no
  telemetry.
- ccswap never reads cswap's credentials, only account emails, ids and aliases.

## Reporting a vulnerability

Please do **not** open a public issue for a security problem.

Use GitHub's private vulnerability reporting: open the repository's **Security** tab and
choose **Report a vulnerability**. If that is not available, open an issue that says only
"security contact request" (no details) and the maintainer will reach out through GitHub.

You can expect an acknowledgement within a few days and a fix or a clear answer as soon
as it can be made. Please give a reasonable time before publishing details.

## Supported versions

Only the latest release receives fixes.

## If you think a sign-in leaked

Sign the extension out of Claude (claude.ai, Settings, sign out of other sessions), run
`ccswap forget <account>` for the affected account, and delete the state directory if
needed.
