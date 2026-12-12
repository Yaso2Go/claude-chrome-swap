# Contributing

Thanks for helping. This is a small tool; keeping it small and boring is a goal.

## Dev setup

You need Python 3.10+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Yaso2Go/claude-chrome-swap
cd claude-chrome-swap
uv venv
uv pip install -e '.[dev]'
```

## Checks (CI runs the same on Linux, macOS and Windows, Python 3.10 to 3.13)

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

`uv run ruff format .` fixes formatting. Tests use fakes only: no network, no real
browser, no real home directory. Never point a test at your own browser profile.

## Style

- Small, focused modules (aim for under 400 lines). Platform code sits behind small
  interfaces (`ProcessController`, `Prompter`, `ServiceBackend`) so the engine can be
  tested with fakes.
- All terminal output goes through `claude_chrome_swap/ui/`; the rest returns plain data.
- Never print or log token values. Snapshot directories are `0700`, files `0600`.
- No personal data in code, tests or docs: use `you@example.com` and made-up UUIDs.
- Think about Windows and macOS in every test: path separators, `fcntl` vs `msvcrt`,
  symlinks and `chmod` do not behave the same. Skip POSIX-only tests with
  `pytest.mark.skipif(sys.platform == "win32", ...)` and set the home directory with
  `tests.helpers.set_home` (Windows reads `USERPROFILE`, not `HOME`).

## Adding a browser

Browsers are data: add a `BrowserSpec` in `browsers.py` with its user-data directory per
OS, its Linux binary names, macOS app name and Windows executable and install path. Then
add the case to `tests/test_platform_paths.py`. Any Chromium browser that can install the
Claude in Chrome extension works.

## Adding a platform or service backend

Implement `ServiceBackend` (`render`, `install`, `uninstall`, `status`) in
`claude_chrome_swap/service/`, register it in `service/__init__.py`, and test the
generated file content without touching the real system (see
`tests/test_watcher_service_state.py`). Process control and the restart prompt live in
`process.py` and `prompt.py`.

## Pull requests

- One focused change per pull request, with a test.
- Update `CHANGELOG.md` under "Unreleased".
- Be kind: see the [Code of Conduct](CODE_OF_CONDUCT.md).

Security problems: do not open a public issue, see [SECURITY.md](SECURITY.md).
