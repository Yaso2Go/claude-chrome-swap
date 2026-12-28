# claude-chrome-swap

Makes the Claude in Chrome extension follow Claude Code's active account. Read
`CONTRIBUTING.md` (setup, style) and README "How it works" first.

- **Sign-in:** the extension's tokens live in memory only. After a browser start it signs in
  again with the profile's claude.ai web login (cookies), so a switch swaps the extension
  storage and those cookies together, with the browser closed. Its storage also gives
  `accountUuid` and `mcpConnected` (a session is using the browser: wait).
- **Refused, do not retry:** copying the extension storage alone, on the theory that the
  OAuth tokens are kept there. It signs straight back into the old account. Notes that call
  it proven are replaced by this.
- **Live service:** a user service (`ccswap watch`) runs the installed tool on real browser
  profiles. Never test against it or a real profile; install from a release, not a checkout.
- **Tests:** `uv run pytest tests/test_<area>.py`
- **CI:** `.github/workflows` stays. macOS and Windows runs need GitHub Actions.
- **Public repository:** no personal data.
