"""The sync/switch/forget engine. Everything platform-specific is injected."""

from __future__ import annotations

import enum
import errno
import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from claude_chrome_swap import log as logmod
from claude_chrome_swap import profiles as profmod
from claude_chrome_swap.browsers import Browser
from claude_chrome_swap.cookies import (
    CookieError,
    CookieSet,
    db_locked,
    read_claude,
    replace_claude,
    web_login_status,
)
from claude_chrome_swap.cswap_bridge import load_cswap_accounts
from claude_chrome_swap.fsutil import atomic_write_text
from claude_chrome_swap.leveldb import read_latest
from claude_chrome_swap.lock import InstanceLock, LockState, lock_state, store_in_use
from claude_chrome_swap.process import ProcessController
from claude_chrome_swap.prompt import Decision, NoPrompter, Prompter
from claude_chrome_swap.snapshots import SnapshotStore
from claude_chrome_swap.state import State, StateStore, ref

ACCOUNT_KEY = "accountUuid"


def describe_os_error(exc: OSError) -> str:
    """A short, path-free reason for a failed copy or rename (no tuple dumps, no home dirs)."""
    if isinstance(exc, shutil.Error):
        errors = exc.args[0] if exc.args and isinstance(exc.args[0], list) else []
        first = str(errors[0][2]) if errors and len(errors[0]) > 2 else "copy failed"
        text = _short_reason(first)
        return f"{text} ({len(errors)} files)" if len(errors) > 1 else text
    if exc.errno in (errno.ENOSPC, errno.EFBIG):
        return "disk full"
    return _short_reason(exc.strerror or (str(exc.args[0]) if exc.args else type(exc).__name__))


def _short_reason(text: str) -> str:
    if "No space left" in text or "File too large" in text:
        return "disk full"
    return text.split(":")[0].split("'")[0].strip() or "copy failed"


class Status(enum.Enum):
    UP_TO_DATE = "up-to-date"
    SWITCHED = "switched"
    NO_ACCOUNT = "no-account"  # Claude Code uses an API key: nothing to follow
    NO_PROFILES = "no-profiles"
    PAUSED = "paused"
    POSTPONED = "postponed"
    DEFERRED = "deferred"  # "Not now": switches when the browser is next closed
    FAILED = "failed"
    BUSY = "busy"

    @property
    def retry(self) -> bool:
        return self in (Status.POSTPONED, Status.FAILED, Status.BUSY)


@dataclass
class SyncResult:
    status: Status
    message: str = ""
    target: str | None = None
    email: str | None = None
    outcomes: dict[str, str] = field(default_factory=dict)  # ref -> what happened


class Reporter(Protocol):
    def step(self, text: str) -> None: ...
    def done(self, text: str) -> None: ...
    def warn(self, text: str) -> None: ...


class NullReporter:
    def step(self, text: str) -> None: ...
    def done(self, text: str) -> None: ...
    def warn(self, text: str) -> None: ...


@dataclass(frozen=True)
class ProfileView:
    ref: str
    browser: str
    profile: str
    name: str
    current: str | None  # accountUuid the extension holds (None = signed out / unknown)
    known: bool  # read from the browser's own storage (not the fallback hold)
    saved: list[str]  # accounts with a saved sign-in
    managed: bool
    has_extension: bool
    awaiting: bool = False  # swapped to an account with no saved sign-in: sign in once
    web_login: str = "missing"  # claude.ai sessionKey cookie: present | expired | missing
    stale: tuple[str, ...] = ()  # saved accounts whose web login has expired or was not saved


def current_missing(browser: Browser, profile: str, known: bool, uuid: str | None) -> bool:
    return (not known) and uuid is not None and not browser.store_path(profile).exists()


class Engine:
    def __init__(
        self,
        store: StateStore,
        snapshots: SnapshotStore,
        browsers: list[Browser],
        process: ProcessController,
        active: Callable[[], tuple[str | None, str | None]],
        prompter: Prompter | None = None,
        reporter: Reporter | None = None,
    ):
        self.store = store
        self.snapshots = snapshots
        self.browsers = {b.id: b for b in browsers}
        self.process = process
        self.active = active
        self.prompter: Prompter = prompter or NoPrompter()
        self.reporter: Reporter = reporter or NullReporter()
        # set by the background service only: the profiles a Claude session is using
        self.in_session: Callable[[Browser], list[str]] | None = None
        self.log = logmod.get_logger()

    # ------------------------------------------------------------ reading
    def holder(self, browser: Browser, profile: str, state: State) -> tuple[bool, str | None]:
        """(known, accountUuid) the extension holds in ``profile``."""
        store = browser.store_path(profile)
        known, uuid = read_latest(store, ACCOUNT_KEY)
        if known:
            return True, uuid
        return False, state.holds.get(ref(browser.id, profile))

    def preview_state(self) -> State:
        """The state with the first-run choice applied in memory only (nothing is saved), so
        status, lists and doctor show what the first sync will manage."""
        state = self.store.load()
        self.ensure_initialized(state)
        return state

    def ensure_initialized(self, state: State) -> bool:
        """First run: manage the profiles whose extension is signed in. True if it changed."""
        if state.initialized:
            return False
        for browser in self.browsers.values():
            chosen = profmod.default_managed(browser)
            if not chosen:
                continue
            for p in chosen:
                r = ref(browser.id, p)
                state.profiles.append(r)
                _, uuid = self.holder(browser, p, state)
                if uuid:
                    state.holds[r] = uuid
            break
        state.initialized = True
        return True

    def views(self, state: State | None = None) -> list[ProfileView]:
        state = state or self.preview_state()
        out: list[ProfileView] = []
        for browser in self.browsers.values():
            for prof in profmod.discover_profiles(browser):
                r = ref(browser.id, prof.dir)
                known, uuid = self.holder(browser, prof.dir, state)
                out.append(
                    ProfileView(
                        ref=r,
                        browser=browser.id,
                        profile=prof.dir,
                        name=prof.name,
                        current=uuid,
                        known=known,
                        saved=self.snapshots.accounts_for(browser.id, prof.dir),
                        managed=r in state.profiles,
                        has_extension=prof.has_extension,
                        awaiting=current_missing(browser, prof.dir, known, uuid),
                        web_login=web_login_status(browser.cookies_path(prof.dir)),
                        stale=self._stale(browser.id, prof.dir),
                    )
                )
        return out

    def _stale(self, browser: str, profile: str) -> tuple[str, ...]:
        out = []
        for acct in self.snapshots.accounts_for(browser, profile):
            cookies = self.snapshots.cookies_of(browser, profile, acct)
            if cookies is None or cookies.web_login() != "present":
                out.append(acct)
        return tuple(out)

    # ------------------------------------------------------------ sync
    def _needs_swap(self, state: State, browser: Browser, target: str) -> list[str]:
        todo = []
        for prof in state.profiles_of(browser.id):
            if not browser.profile_path(prof).is_dir():
                continue
            known, cur = self.holder(browser, prof, state)
            if cur == target:
                self._heal_interrupted(browser, prof, cur)
                state.holds[ref(browser.id, prof)] = target
                continue
            nothing_to_install = not self.snapshots.has(browser.id, prof, target)
            if cur is None and known and nothing_to_install and not self._web_login(browser, prof):
                # explicitly signed out, no web login and nothing to install: as good as it gets
                state.holds[ref(browser.id, prof)] = target
                continue
            if (
                not browser.store_path(prof).exists()
                and nothing_to_install
                and not self._web_login(browser, prof)
            ):
                state.holds[ref(browser.id, prof)] = target
                continue
            todo.append(prof)
        return todo

    @staticmethod
    def _web_login(browser: Browser, profile: str) -> bool:
        """True when the profile still has claude.ai cookies (the extension would use them)."""
        return web_login_status(browser.cookies_path(profile)) != "missing"

    def _learn_emails(self, state: State) -> None:
        """Name accounts cswap knows (email only), so progress lines never show a bare uuid."""
        try:
            known = load_cswap_accounts()
        except Exception:  # cswap's files are someone else's format: never fail a sync on them
            self.log.debug("could not read cswap's account list", exc_info=True)
            return
        for acct in known:
            if acct.email and acct.uuid not in state.emails:
                state.emails[acct.uuid] = acct.email

    @staticmethod
    def _who(state: State, uuid: str) -> str:
        return state.emails.get(uuid) or uuid

    def swap_profile(
        self, state: State, browser: Browser, profile: str, target: str, tag: str = ""
    ) -> str:
        """Browser must be closed. Save the current sign-in, install the target's.

        ``tag`` is appended to the progress lines (the profile name when several swap).
        """
        store = browser.store_path(profile)
        known, current = self.holder(browser, profile, state)
        r = ref(browser.id, profile)
        if current == target:
            self._heal_interrupted(browser, profile, current)
            state.holds[r] = target
            return "already signed in"
        db = browser.cookies_path(profile)
        mine = self._read_cookies(db, profile)  # the claude.ai web login now in the profile
        interrupted = self._journal().get(r)
        if interrupted and current == interrupted.get("from") and current:
            # a previous swap died after the cookies were replaced but before the store was:
            # the cookies in the profile are the target's, not this account's. Keep the
            # snapshot's own cookies (saved before that swap started) instead.
            self.log.warning("%s: an interrupted switch was detected; kept saved cookies", profile)
            mine = self.snapshots.cookies_of(browser.id, profile, current)
        self._journal_set(r, None)
        mine = self._keep_good_login(browser, profile, current, mine)
        if store.exists():
            if current and not known and self.snapshots.has(browser.id, profile, current):
                # the label came from our own bookkeeping, not from the store: never let it
                # overwrite a snapshot that may be the only copy of that account's sign-in
                self.log.warning("store of %s unreadable; kept the old snapshot", profile)
                self.snapshots.save_aside(browser.id, profile, store, mine)
            elif current and mine is not None and mine.web_login() == "missing":
                # the extension names an account but the profile has no claude.ai login, so
                # the extension could never sign back in from it: there is nothing to keep,
                # and a snapshot here would pass a signed-out state off as a saved sign-in
                self.log.info("%s: no claude.ai login for %s; nothing to save", profile, current)
            elif current:
                self.reporter.step(f"Saving sign-in for {self._who(state, current)}{tag}")
                self.snapshots.save(browser.id, profile, current, store, mine)
            else:
                self.snapshots.save_aside(browser.id, profile, store, mine)
        elif mine is not None and len(mine):
            # no extension store, but a claude.ai web login that is about to be replaced
            with tempfile.TemporaryDirectory() as empty:
                self.snapshots.save_aside(browser.id, profile, Path(empty), mine)
        who = self._who(state, target)
        saved = self.snapshots.has(browser.id, profile, target)
        if saved:
            self.reporter.step(f"Restoring sign-in for {who}{tag}")
        else:
            self.reporter.step(f"Clearing sign-in, sign in once as {who}{tag}")
        wanted = self.snapshots.cookies_of(browser.id, profile, target) if saved else None
        if db is not None:
            # the web login first (one transaction); the store swap below rolls it back on failure
            self._journal_set(r, {"from": current or "", "to": target})
            try:
                replace_claude(db, wanted)
            except BaseException:
                self._journal_set(r, None)  # nothing changed (rolled back): no interrupted switch
                raise
        try:
            if self.snapshots.restore(browser.id, profile, target, store):
                result = "restored saved sign-in"
            else:
                shutil.rmtree(store, ignore_errors=True)
                result = "no saved sign-in yet: sign in to claude.ai and the extension once"
        except BaseException:
            if db is not None and mine is not None:
                try:
                    replace_claude(db, mine)
                except OSError as exc:
                    self.log.error("could not put the web login back: %s", describe_os_error(exc))
            self._journal_set(r, None)
            raise
        self._journal_set(r, None)
        state.holds[r] = target
        if db is None and wanted is not None and len(wanted):
            result += " (no cookie database here: the saved claude.ai web login was not restored)"
        return result

    def _heal_interrupted(self, browser: Browser, profile: str, account: str | None) -> None:
        """The store already holds ``account`` but an interrupted switch left another
        account's cookies in the profile: put this account's saved cookies back."""
        r = ref(browser.id, profile)
        entry = self._journal().get(r)
        if not entry or not account or entry.get("from") != account:
            return
        db = browser.cookies_path(profile)
        saved = self.snapshots.cookies_of(browser.id, profile, account)
        if db is not None and saved is not None:
            try:
                replace_claude(db, saved)
            except OSError as exc:
                self.log.error("could not repair the web login: %s", describe_os_error(exc))
                return
        self._journal_set(r, None)

    def _journal_path(self) -> Path:
        return self.store.dir / "swap-journal.json"

    def _journal(self) -> dict[str, dict[str, str]]:
        """Swaps whose cookie half was committed but whose store half may not have been."""
        try:
            data = json.loads(self._journal_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _journal_set(self, r: str, entry: dict[str, str] | None) -> None:
        data = self._journal()
        if entry is None and r not in data:
            return
        if entry is None:
            data.pop(r, None)
        else:
            data[r] = entry
        try:
            if data:
                atomic_write_text(self._journal_path(), json.dumps(data))
            else:
                self._journal_path().unlink(missing_ok=True)
        except OSError as exc:
            self.log.warning("could not update the swap journal: %s", describe_os_error(exc))

    def _keep_good_login(
        self, browser: Browser, profile: str, current: str | None, mine: CookieSet | None
    ) -> CookieSet | None:
        """Never replace a saved web login with an empty or signed-out one."""
        if not current or (mine is not None and mine.web_login() != "missing"):
            return mine
        old = self.snapshots.cookies_of(browser.id, profile, current)
        if old is not None and old.web_login() == "present":
            self.log.warning("%s: no web login in the profile; kept the saved cookies", profile)
            return old
        return mine

    def _read_cookies(self, db: Path | None, profile: str) -> CookieSet | None:
        if db is None:
            self.log.info("%s: no cookie database; only the extension is switched", profile)
            return None
        try:
            return read_claude(db)
        except CookieError:
            # a hot journal from a crashed browser blocks read-only access; the browser is
            # closed here, so a read-write open recovers it
            return read_claude(db, recover=True)

    def sync(
        self,
        target: tuple[str, str | None] | None = None,
        force: bool = False,
        when_closed: bool = False,
    ) -> SyncResult:
        """Make every managed profile hold the active (or given) account.

        ``target`` = (accountUuid, email) overrides Claude Code's account (manual switch);
        ``force`` ignores the pause flag; ``when_closed`` only switches a browser that is
        not running (DEFERRED otherwise), without asking.
        """
        lock = InstanceLock(self.store.dir / "sync.lock")
        with lock as got:
            if not got:
                return SyncResult(Status.BUSY, "another ccswap sync is running")
            return self._sync_locked(target, force, when_closed)

    def _resolve_target(
        self, state: State, target: tuple[str, str | None] | None
    ) -> tuple[str | None, str | None, str | None]:
        """(accountUuid, email, Claude Code's own account) the profiles should follow.

        An explicit ``target`` (``ccswap switch``) is remembered as ``manual_target`` and
        honoured until Claude Code's account changes; after that the watcher follows it again.
        """
        claude_uuid, claude_email = self.active()
        if target is not None:
            same = target[0] == claude_uuid
            state.manual_target = (
                None if same else {"uuid": target[0], "email": target[1], "claude": claude_uuid}
            )
            self._save(state)
            return target[0], target[1], claude_uuid
        manual = state.manual_target
        if manual:
            if manual.get("claude") == claude_uuid and manual.get("uuid"):
                return str(manual["uuid"]), manual.get("email"), claude_uuid
            state.manual_target = None  # Claude Code moved on: follow it again
            self._save(state)
        return claude_uuid, claude_email, claude_uuid

    def _sync_locked(
        self, target: tuple[str, str | None] | None, force: bool, when_closed: bool = False
    ) -> SyncResult:
        self.snapshots.recover()
        state = self.store.load()
        if state.paused and not force:
            return SyncResult(Status.PAUSED, "paused")
        explicit = target is not None
        uuid, email, claude_uuid = self._resolve_target(state, target)
        if not uuid:
            return SyncResult(
                Status.NO_ACCOUNT, "Claude Code is using an API key; nothing to follow"
            )
        if email and state.emails.get(uuid) != email:
            state.emails[uuid] = email
        self._learn_emails(state)
        self.ensure_initialized(state)
        label = email or state.emails.get(uuid) or uuid
        if not state.profiles:
            self._save(state)
            return SyncResult(
                Status.NO_PROFILES, "no profile with the extension is managed", uuid, label
            )

        result = SyncResult(Status.UP_TO_DATE, f"already signed in as {label}", uuid, label)
        for bid in state.browsers():
            browser = self.browsers.get(bid)
            if browser is None:
                continue
            todo = self._needs_swap(state, browser, uuid)
            if not todo:
                continue
            recheck = None if explicit else claude_uuid
            fail = self._switch_browser(
                state, browser, todo, uuid, label, result, recheck, when_closed
            )
            if fail is not None:
                self._save(state)
                fail.target, fail.email = uuid, label
                return fail
            result.status = Status.SWITCHED
            result.message = f"extension now follows {label}"
        try:
            self._save(state)
        except OSError as exc:
            reason = describe_os_error(exc)
            self.log.error("could not save state: %s", reason)
            result.status = Status.FAILED
            result.message = f"{result.message}; but could not save state: {reason}"
        return result

    def _save(self, state: State) -> None:
        """Save only what a sync owns, on top of the latest state.json: anything the user
        changed during a long sync (pause, config, profiles) is kept."""
        self.store.update(lambda fresh: fresh.merge_engine_fields(state))

    def _account_moved(self, expected: str | None) -> bool:
        """True when Claude Code's active account is no longer the one we set out to follow."""
        return self.active()[0] != expected

    def _swap_all(
        self, state: State, browser: Browser, todo: list[str], target: str, label: str,
        result: SyncResult,
    ) -> SyncResult | None:  # fmt: skip
        for prof in todo:
            tag = f" ({prof})" if len(todo) > 1 else ""
            if not browser.profile_path(prof).is_dir():
                self.log.warning("profile %s vanished; skipped", prof)
                continue
            if store_in_use(browser.store_path(prof)):
                self.log.warning("%s: storage still locked; not touching it", prof)
                return SyncResult(Status.BUSY, f"{browser.name} still has {prof} open")
            if db_locked(browser.cookies_path(prof)):
                self.log.warning("%s: cookie database locked; not touching it", prof)
                done = ", ".join(result.outcomes) or "none"
                return SyncResult(
                    Status.BUSY,
                    f"{browser.name} still has the cookies of {prof} locked "
                    f"(profiles already switched: {done})",
                )
            outcome = self.swap_profile(state, browser, prof, target, tag)
            result.outcomes[ref(browser.id, prof)] = outcome
            self.log.info("%s: %s (%s)", prof, outcome, label)
        return None

    def _held(self, state: State, browser: Browser) -> SyncResult | None:
        """BUSY while a Claude session is using ``browser``; the watcher tries again later."""
        if self.in_session is None or not state.config.get("wait_for_session", True):
            return None
        profiles = self.in_session(browser)
        if not profiles:
            return None
        used = ", ".join(profiles)
        return SyncResult(Status.BUSY, f"a Claude session is using {browser.name} ({used})")

    def _switch_browser(
        self,
        state: State,
        browser: Browser,
        todo: list[str],
        target: str,
        label: str,
        result: SyncResult,
        follow: str | None = None,
        when_closed: bool = False,
    ) -> SyncResult | None:
        """Close the browser (if open), swap ``todo`` profiles, reopen it. Always reopens.

        ``follow`` is Claude Code's account when the watcher is following it (None for an
        explicit ``switch``); the run is abandoned if it moves while the user is deciding.
        """
        pid = self.process.main_pid(browser)
        reopen: list[str] = []
        if pid is not None:
            grace = int(state.config.get("grace_seconds", 20))
            prompting = bool(state.config.get("prompt", True))
            later = f"not now: switches to {label} when {browser.name} is closed"
            if when_closed:
                return SyncResult(Status.DEFERRED, later)
            for prof in todo:
                if lock_state(browser.store_path(prof)) is LockState.UNKNOWN:
                    # the swap would refuse it after the restart, and again at every retry
                    return SyncResult(Status.BUSY, f"cannot check the lock on {prof}'s storage")
            if (held := self._held(state, browser)) is not None:
                return held
            if prompting and self.prompter.confirm(label, grace) is Decision.LATER:
                self.log.info("restart postponed by user")
                return SyncResult(Status.DEFERRED, later)
            if follow is not None and self._account_moved(follow):
                return SyncResult(Status.POSTPONED, "Claude Code's account changed; retrying")
            if follow is not None and self.store.load().paused:
                return SyncResult(Status.PAUSED, "paused while waiting for the answer")
            if (held := self._held(state, browser)) is not None:
                return held  # a session started while the notice was up
            reopen = profmod.open_profiles(browser)
            self.reporter.step(f"Closing {browser.name}")
            self.log.info("quitting %s (pid %s) to switch %s", browser.name, pid, ", ".join(todo))
            if not self.process.quit(browser):
                self.log.warning("%s did not exit in time", browser.name)
                return SyncResult(Status.FAILED, f"{browser.name} did not close in time")
        if self.process.main_pid(browser) is not None:
            # it (re)started between our check and now: never swap under a running browser
            return SyncResult(Status.BUSY, f"{browser.name} is running again")

        fail: SyncResult | None = None
        try:
            if follow is not None and pid is not None and self._account_moved(follow):
                fail = SyncResult(Status.POSTPONED, "Claude Code's account changed; retrying")
            else:
                fail = self._swap_all(state, browser, todo, target, label, result)
                if self.process.main_pid(browser) is not None and fail is None:
                    self.log.warning("%s started during the swap", browser.name)
                    fail = SyncResult(Status.BUSY, f"{browser.name} started during the switch")
        except OSError as exc:
            reason = describe_os_error(exc)
            self.log.error("swapping the sign-in failed: %s", reason)
            fail = SyncResult(Status.FAILED, f"could not switch the sign-in: {reason}")
        finally:
            try:
                self._save(state)
            except OSError as exc:
                self.log.error("could not save state: %s", describe_os_error(exc))
            relaunch_error = self._reopen(state, browser, reopen) if pid is not None else None
        if fail is not None:
            if relaunch_error:
                fail.message += f"; {relaunch_error}"
            return fail
        if relaunch_error:
            return SyncResult(Status.FAILED, f"signed in, but {relaunch_error}")
        return None

    def _reopen(self, state: State, browser: Browser, profiles: list[str]) -> str | None:
        """Relaunch after we closed it. Returns an error message or None."""
        if self.process.main_pid(browser) is not None:
            return None  # the user (or the browser itself) already brought it back
        sign_in = self._needs_sign_in(state, browser, profiles)
        page = " on the claude.ai sign-in page" if sign_in else ""
        self.reporter.step(f"Reopening {browser.name}{page}")
        try:
            self.process.launch(
                browser, profiles, bool(state.config.get("restore_session", True)), sign_in
            )
        except OSError as exc:  # FileNotFoundError is an OSError
            reason = describe_os_error(exc)
            self.log.warning("could not relaunch: %s", reason)
            return f"could not reopen {browser.name}: {reason}"
        self.log.info("%s restarted with the last session restored", browser.name)
        return None

    def _needs_sign_in(self, state: State, browser: Browser, profiles: list[str]) -> list[str]:
        """Profiles now held by an account with no saved sign-in (they open the sign-in page)."""
        if not state.config.get("open_sign_in", True):
            return []
        out = []
        for prof in profiles:
            held = state.holds.get(ref(browser.id, prof))
            if held and not self.snapshots.has(browser.id, prof, held):
                out.append(prof)
        return out

    # ------------------------------------------------------------ forget
    def forget(self, account_uuid: str) -> int:
        return self.snapshots.forget(account_uuid)

    def snapshot_dir(self, browser: str, profile: str, account: str) -> Path:
        return self.snapshots.path_for(browser, profile, account)
