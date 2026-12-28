"""The background service leaves a browser alone while a Claude session is using it."""

from __future__ import annotations

from pathlib import Path

import pytest

from claude_chrome_swap import cli, session
from claude_chrome_swap.app import App, build_app
from claude_chrome_swap.engine import Status
from claude_chrome_swap.lock import LockState
from claude_chrome_swap.session import profiles_in_session
from claude_chrome_swap.watcher import RETRY_SECONDS, Watcher
from tests.helpers import UUID_A, UUID_B, make_batch, write_log, write_table

FLAG = "mcpConnected"  # the extension's own name for it, not the constant under test


class Service:
    """A running browser on account A, a Claude session in it, Claude Code moved to B."""

    def __init__(self, world, monkeypatch: pytest.MonkeyPatch):
        self.world = world
        self.store = world.profile("Default", UUID_A, "tok-A")
        world.manage("Default", holds={"Default": UUID_A})
        world.proc.running = True
        world.active(UUID_B, "b@example.com")
        self.open = {self.store}
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(
            session, "lock_state", lambda s: LockState.HELD if s in self.open else LockState.FREE
        )
        world.engine.in_session = profiles_in_session
        self.now = 0.0
        self.watcher = Watcher(world.engine, world.store, world.reader.read, clock=lambda: self.now)
        self.seq = 10
        self.connect(True)

    def connect(self, connected: bool, store: Path | None = None) -> None:
        self.write("true" if connected else "false", store)

    def write(self, value: str, store: Path | None = None) -> Path:
        self.seq += 1
        path = (store or self.store) / f"{self.seq:06d}.log"
        write_log(path, [make_batch(self.seq, [(FLAG, value)])])
        return path

    def ccswap(self, *argv: str) -> int:
        """Run a ccswap command on this machine."""
        w = self.world
        app = App({}, "linux", w.sd, w.claude_json, w.store, w.snaps, [w.browser], w.proc,
                  w.reader, w.engine)  # fmt: skip
        w.engine.in_session = None
        self.monkeypatch.setattr(cli, "build_app", lambda **_: app)
        return cli.main(list(argv))

    def first_sync(self):
        """The account change is confirmed on the second read."""
        assert self.watcher.tick() is None
        return self.watcher.tick()

    @property
    def quits(self) -> int:
        return sum(1 for c in self.world.proc.calls if c[0] == "quit")

    @property
    def holds(self) -> str:
        return self.world.store.load().holds["chrome/Default"]


@pytest.fixture
def service(world, monkeypatch: pytest.MonkeyPatch) -> Service:
    return Service(world, monkeypatch)


def test_a_session_is_never_interrupted_and_the_switch_comes_after_it(service: Service):
    first = service.first_sync()
    assert first.status is Status.BUSY and "Default" in first.message
    for _ in range(50):  # however long it lasts
        service.now += RETRY_SECONDS
        assert service.watcher.tick().status is Status.BUSY
    assert service.quits == 0 and service.holds == UUID_A
    assert service.world.prompter.asked == []
    service.connect(False)
    assert service.watcher.tick() is None  # not before the next retry
    service.now += RETRY_SECONDS
    assert service.watcher.tick().status is Status.SWITCHED
    assert service.quits == 1 and service.holds == UUID_B
    assert len(service.world.prompter.asked) == 1


def test_closing_the_browser_ends_the_wait(service: Service):
    service.first_sync()
    service.world.proc.running = False
    service.now += RETRY_SECONDS
    assert service.watcher.tick().status is Status.SWITCHED
    assert service.quits == 0


def test_a_session_that_starts_during_the_notice_stops_the_restart(
    service: Service, monkeypatch: pytest.MonkeyPatch
):
    service.connect(False)
    confirm = service.world.engine.prompter.confirm

    def answer(*args):
        service.connect(True)
        return confirm(*args)

    monkeypatch.setattr(service.world.engine.prompter, "confirm", answer)
    assert service.first_sync().status is Status.BUSY
    assert service.quits == 0


def test_a_session_in_an_unmanaged_profile_counts(service: Service):
    service.connect(False)
    other = service.world.profile("Profile 1", UUID_A, "tok-A")
    service.open.add(other)
    service.connect(True, other)
    assert profiles_in_session(service.world.browser) == ["Profile 1"]
    assert service.first_sync().status is Status.BUSY


def test_a_flag_that_cannot_be_read_counts_as_a_session(
    service: Service, monkeypatch: pytest.MonkeyPatch
):
    service.connect(False)
    real = Path.read_bytes

    def fail(self: Path) -> bytes:
        if self.suffix == ".log":
            raise OSError(5, "Input/output error")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", fail)
    assert profiles_in_session(service.world.browser) == ["Default"]


def test_a_flag_that_moves_to_another_file_during_the_read_is_not_lost(
    service: Service, monkeypatch: pytest.MonkeyPatch
):
    service.connect(False)
    log = service.write("true")
    real = Path.read_bytes

    def compacted(self: Path) -> bytes:
        if self == log and log.exists():
            write_table(log.with_suffix(".ldb"), [(FLAG, service.seq, 1, "true")])
            log.unlink()
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", compacted)
    assert profiles_in_session(service.world.browser) == ["Default"]
    assert not log.exists()


def _no_magic(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:-8] + bytes(8))


def _bad_block(path: Path) -> None:
    path.write_bytes(b"\xff" * 12 + path.read_bytes()[12:])


@pytest.mark.parametrize("damage", [_no_magic, _bad_block])
def test_a_damaged_table_counts_as_a_session(service: Service, damage):
    service.connect(False)
    table = service.store / "000099.ldb"
    write_table(table, [(FLAG, 99, 1, "false")])
    assert profiles_in_session(service.world.browser) == []
    damage(table)
    assert profiles_in_session(service.world.browser) == ["Default"]


def test_a_damaged_log_or_value_counts_as_a_session(service: Service):
    path = service.write("trXe")
    assert profiles_in_session(service.world.browser) == ["Default"]
    service.connect(False)
    assert profiles_in_session(service.world.browser) == []
    whole = path.read_bytes()
    path.write_bytes(whole[:6] + b"\x09" + whole[7:])  # no such record type
    assert profiles_in_session(service.world.browser) == ["Default"]
    write_log(path, [make_batch(1, [(FLAG, "false")])[:-3]])  # a whole record, a cut entry
    assert profiles_in_session(service.world.browser) == ["Default"]


def test_a_record_still_being_written_is_normal(service: Service):
    service.connect(False)
    path = service.write("false")
    path.write_bytes(path.read_bytes()[:-2])
    assert profiles_in_session(service.world.browser) == []


@pytest.mark.parametrize("flag", ["false", None])
def test_a_lock_that_cannot_be_tried_counts_as_a_session(
    world, monkeypatch: pytest.MonkeyPatch, flag: str | None
):
    lock_state = session.lock_state
    service = Service(world, monkeypatch)
    monkeypatch.setattr(session, "lock_state", lock_state)  # the real one
    for log in service.store.glob("0000[1-9]*.log"):
        log.unlink()
    if flag:
        service.write(flag)
    assert profiles_in_session(world.browser) == []
    (service.store / "LOCK").unlink()
    (service.store / "LOCK").mkdir()  # opening it fails on every system
    assert service.first_sync().status is Status.BUSY
    assert service.quits == 0


def test_an_unreadable_profile_list_counts_as_a_session(service: Service):
    service.connect(False)
    assert profiles_in_session(service.world.browser) == []
    local_state = service.world.browser.user_data_dir / "Local State"
    for text in ("{", "[]"):
        local_state.write_text(text)
        assert len(profiles_in_session(service.world.browser)) == 1
    local_state.unlink()
    assert service.first_sync().status is Status.BUSY
    assert service.quits == 0


@pytest.mark.parametrize("command", [["sync"], ["switch", UUID_B]])
def test_a_lock_that_cannot_be_tried_never_restarts_the_browser(
    service: Service, command: list[str]
):
    assert service.ccswap("config", "set", "wait_for_session", "false") == 0
    service.world.engine.in_session = profiles_in_session
    (service.store / "LOCK").unlink()
    (service.store / "LOCK").mkdir()
    assert service.first_sync().status is Status.BUSY
    assert service.ccswap(*command) != 0
    assert service.quits == 0 and service.holds == UUID_A
    assert service.world.prompter.asked == []


def test_only_the_background_service_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert build_app(env={}).engine.in_session is None


def test_a_flag_left_by_a_closed_profile_and_a_missing_flag_are_free(service: Service):
    service.open.clear()
    assert profiles_in_session(service.world.browser) == []
    fresh = service.world.profile("Profile 2", UUID_A, "tok-A")
    service.open.add(fresh)
    assert profiles_in_session(service.world.browser) == []


def test_a_new_account_or_a_way_back_ends_the_wait(service: Service):
    service.first_sync()
    service.world.active(UUID_A, "a@example.com")
    assert service.first_sync().status is Status.UP_TO_DATE
    service.now += RETRY_SECONDS
    assert service.watcher.tick() is None


def test_the_setting_turns_it_off(service: Service):
    assert service.ccswap("config", "set", "wait_for_session", "false") == 0
    service.world.engine.in_session = profiles_in_session
    assert service.first_sync().status is Status.SWITCHED


@pytest.mark.parametrize("command", [["sync"], ["switch", UUID_B]])
def test_a_command_does_not_wait(service: Service, command: list[str]):
    assert service.ccswap(*command) == 0
    assert service.quits == 1 and service.holds == UUID_B
