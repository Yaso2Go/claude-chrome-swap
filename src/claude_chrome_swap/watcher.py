"""Follow Claude Code's active account and sync the extension when it changes."""

from __future__ import annotations

import time
from collections.abc import Callable

from claude_chrome_swap import log as logmod
from claude_chrome_swap.engine import Engine, Status, SyncResult
from claude_chrome_swap.lock import InstanceLock
from claude_chrome_swap.state import StateStore

RETRY_SECONDS = 600
# Exiting 0 (not an error) keeps systemd/launchd from respawning a duplicate forever,
# while a real crash (exit 1) is still restarted.
ALREADY_RUNNING_EXIT = 0
DEBOUNCE_READS = 2
_UNSET = object()


class Watcher:
    """One ``tick()`` per poll. Time and sleeping are injected so tests run instantly."""

    def __init__(
        self,
        engine: Engine,
        store: StateStore,
        active: Callable[[], tuple[str | None, str | None]],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        debounce: int = DEBOUNCE_READS,
        retry_seconds: float = RETRY_SECONDS,
        housekeeping: Callable[[], object] | None = None,
    ):
        self.housekeeping = housekeeping
        self.engine = engine
        self.store = store
        self.active = active
        self.clock = clock
        self.sleep = sleep
        self.debounce = debounce
        self.retry_seconds = retry_seconds
        self.log = logmod.get_logger()
        self._confirmed: object = _UNSET
        self._pending: object = _UNSET
        self._count = 0
        self.retry_at: float | None = None
        self._owed = False  # a change was seen while paused; sync once when resumed

    def _sync(self) -> SyncResult:
        try:
            res = self.engine.sync()
        except Exception as exc:  # a raise must not end the retries
            self.log.exception("sync raised")
            res = SyncResult(Status.FAILED, f"sync failed: {exc}")
        self.log.info("sync: %s %s", res.status.value, res.message)
        self.retry_at = self.clock() + self.retry_seconds if res.status.retry else None
        self._owed = res.status is Status.PAUSED
        return res

    def tick(self) -> SyncResult | None:
        """Read the account once; sync if it settled on a new value or a retry is due."""
        uuid, _ = self.active()
        now = self.clock()
        if uuid == self._confirmed:
            self._pending, self._count = _UNSET, 0
            if self._owed and not self.store.load().paused:
                return self._sync()
            if self.retry_at is not None and now >= self.retry_at:
                return self._sync()
            return None
        if uuid == self._pending:
            self._count += 1
        else:
            self._pending, self._count = uuid, 1
        if self._count < self.debounce:
            return None
        self._confirmed, self._pending, self._count = uuid, _UNSET, 0
        self.log.info("active account changed")
        return self._sync()

    def run(self, should_stop: Callable[[], bool] = lambda: False) -> int:
        with InstanceLock(self.store.dir / "watch.lock") as got:
            if not got:
                self.log.warning("another ccswap watcher is already running; exiting")
                return ALREADY_RUNNING_EXIT
            self.log.info("watching Claude Code's active account")
            next_housekeeping = 0.0
            while not should_stop():
                if self.housekeeping and self.clock() >= next_housekeeping:
                    next_housekeeping = self.clock() + 3600
                    try:
                        self.housekeeping()
                    except Exception:
                        self.log.exception("housekeeping failed")
                try:
                    self.tick()
                except Exception:  # keep the service alive whatever happens
                    self.log.exception("watcher tick failed")
                poll = int(self.store.load().config.get("poll_seconds", 3))
                self.sleep(max(1, poll))
        return 0
