"""Textual pilot tests for the interactive screen (fakes only: no browser, no network)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from claude_chrome_swap import report
from claude_chrome_swap.app import App as Core
from claude_chrome_swap.app import build_app
from claude_chrome_swap.service.base import ServiceStatus
from claude_chrome_swap.ui.tui import TuiApp
from claude_chrome_swap.ui.tui_modals import ConfirmModal, PickModal
from tests.conftest import World
from tests.helpers import UUID_A, UUID_B

SIZE = (120, 40)


class FakeService:
    name = "fake"

    def status(self) -> ServiceStatus:
        return ServiceStatus(True, True, "")


@pytest.fixture
def core(world: World, monkeypatch: pytest.MonkeyPatch) -> Core:
    monkeypatch.setattr(report, "get_backend", lambda os_name=None: FakeService())
    env = {
        "HOME": str(world.root),
        "CCSWAP_STATE_DIR": str(world.sd),
        "CCSWAP_CLAUDE_JSON": str(world.claude_json),
        "CCSWAP_CSWAP_DIR": str(world.root / "cswap"),
    }
    return build_app(
        env=env, os_name="linux", browsers=[world.browser], process=world.proc, ask=False
    )


@pytest.fixture
def two_profiles(world: World) -> World:
    world.profile("Default", UUID_A)
    world.profile("Profile 1", UUID_B)
    world.manage("Default", "Profile 1", holds={"Default": UUID_A, "Profile 1": UUID_B})
    world.active(UUID_A)
    return world


def run_tui(core: Core, scenario: Callable[[TuiApp, Any], Awaitable[None]]) -> TuiApp:
    app = TuiApp(core)

    async def main() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await settle(app, pilot)
            await scenario(app, pilot)
            if app.is_running:
                captured["log"] = log_text(app)

    captured: dict[str, str] = {}
    asyncio.run(main())
    app.captured_log = captured.get("log", "")  # type: ignore[attr-defined]
    return app


async def settle(app: TuiApp, pilot: Any) -> None:
    await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()


def log_text(app: TuiApp) -> str:
    return "\n".join(line.text for line in app.query_one("#log").lines)


def logged(app: TuiApp) -> str:
    return app.captured_log  # type: ignore[attr-defined]


def test_grid_shows_accounts_and_profiles(core: Core, two_profiles: World) -> None:
    seen: dict[str, Any] = {}

    async def scenario(app: TuiApp, pilot: Any) -> None:
        grid = app.query_one("#grid")
        seen["rows"] = grid.row_count
        seen["cols"] = len(grid.columns)
        seen["brand"] = str(app.query_one("#brand").render())
        seen["status"] = str(app.query_one("#status").render())

    run_tui(core, scenario)
    assert seen["rows"] == 2  # both accounts are known (one active, one held by a profile)
    assert seen["cols"] == 3  # account column + two profiles
    assert "ccswap" in seen["brand"]
    assert "you@example.com" in seen["status"]
    assert "watcher on" in seen["status"]
    assert "service running" in seen["status"]


def test_empty_state_without_profiles(core: Core, world: World) -> None:
    world.active(UUID_A)
    seen: dict[str, Any] = {}

    async def scenario(app: TuiApp, pilot: Any) -> None:
        seen["grid"] = app.query_one("#grid").display
        seen["hint"] = str(app.query_one("#empty").render())

    run_tui(core, scenario)
    assert seen["grid"] is False
    assert "Press a to add one" in seen["hint"]


def test_s_syncs_to_the_active_account(core: Core, two_profiles: World) -> None:
    two_profiles.active(UUID_B, "me@example.org")

    async def scenario(app: TuiApp, pilot: Any) -> None:
        await pilot.press("s")
        await settle(app, pilot)

    app = run_tui(core, scenario)
    state = two_profiles.store.load()
    assert state.holds["chrome/Default"] == UUID_B
    assert state.holds["chrome/Profile 1"] == UUID_B
    text = logged(app)
    assert "Saving sign-in" in text
    assert "extension now follows me@example.org" in text
    assert two_profiles.prompter.asked == []  # the key press is the consent: no desktop prompt


def test_s_reports_failure_when_the_browser_will_not_close(core: Core, two_profiles: World) -> None:
    two_profiles.proc.running = True
    two_profiles.proc.quit_ok = False
    two_profiles.active(UUID_B)

    async def scenario(app: TuiApp, pilot: Any) -> None:
        await pilot.press("s")
        await settle(app, pilot)
        assert app.busy is False

    app = run_tui(core, scenario)
    assert "did not close in time" in logged(app)


def test_p_pauses_and_resumes(core: Core, two_profiles: World) -> None:
    seen: list[bool] = []

    async def scenario(app: TuiApp, pilot: Any) -> None:
        await pilot.press("p")
        await settle(app, pilot)
        seen.append(two_profiles.store.load().paused)
        assert "paused" in str(app.query_one("#status").render())
        await pilot.press("p")
        await settle(app, pilot)
        seen.append(two_profiles.store.load().paused)

    run_tui(core, scenario)
    assert seen == [True, False]


def test_r_removes_and_a_adds_a_profile(core: Core, two_profiles: World) -> None:
    async def scenario(app: TuiApp, pilot: Any) -> None:
        await pilot.press("r")
        await pilot.pause()
        assert isinstance(app.screen, PickModal)
        await pilot.press("down", "enter")  # second option: Profile 1
        await settle(app, pilot)
        assert two_profiles.store.load().profiles == ["chrome/Default"]
        assert app.query_one("#grid").row_count >= 1

        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, PickModal)
        await pilot.press("enter")
        await settle(app, pilot)
        assert "chrome/Profile 1" in two_profiles.store.load().profiles

    run_tui(core, scenario)


def test_a_with_nothing_to_add_does_not_open_a_dialog(core: Core, two_profiles: World) -> None:
    async def scenario(app: TuiApp, pilot: Any) -> None:
        await pilot.press("a")
        await pilot.pause()
        assert not isinstance(app.screen, PickModal)

    run_tui(core, scenario)


def test_escape_cancels_a_dialog(core: Core, two_profiles: World) -> None:
    async def scenario(app: TuiApp, pilot: Any) -> None:
        await pilot.press("r")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, PickModal)

    run_tui(core, scenario)
    assert two_profiles.store.load().profiles == ["chrome/Default", "chrome/Profile 1"]


def test_f_forgets_the_selected_account_after_confirming(core: Core, two_profiles: World) -> None:
    store = two_profiles.browser.store_path("Default")
    two_profiles.snaps.save("chrome", "Default", UUID_A, store)
    two_profiles.snaps.save("chrome", "Default", UUID_B, store)

    async def scenario(app: TuiApp, pilot: Any) -> None:
        assert app.data is not None and app.data.rows[0].uuid == UUID_A  # active account first
        await pilot.press("f")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        await pilot.press("y")
        await settle(app, pilot)

    app = run_tui(core, scenario)
    assert not two_profiles.snaps.has("chrome", "Default", UUID_A)
    assert two_profiles.snaps.has("chrome", "Default", UUID_B)
    assert "removed 1 saved sign-in" in logged(app)


def test_f_cancelled_keeps_the_sign_in(core: Core, two_profiles: World) -> None:
    store = two_profiles.browser.store_path("Default")
    two_profiles.snaps.save("chrome", "Default", UUID_A, store)

    async def scenario(app: TuiApp, pilot: Any) -> None:
        await pilot.press("f")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)
        await pilot.press("n")
        await settle(app, pilot)

    run_tui(core, scenario)
    assert two_profiles.snaps.has("chrome", "Default", UUID_A)


def test_q_quits(core: Core, two_profiles: World) -> None:
    async def scenario(app: TuiApp, pilot: Any) -> None:
        await pilot.press("q")
        await pilot.pause()

    app = run_tui(core, scenario)
    assert not app.is_running
