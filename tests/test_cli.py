"""CLI smoke tests against a fake machine (no network, no real browser)."""

from __future__ import annotations

import json
import signal
import sys
from pathlib import Path

import pytest

from claude_chrome_swap import cli
from claude_chrome_swap.runner import Result
from claude_chrome_swap.service.base import ServiceStatus
from claude_chrome_swap.session import profiles_in_session
from tests.helpers import UUID_A, UUID_B, local_state, make_store, set_home


class Machine:
    def __init__(self, root: Path, mp: pytest.MonkeyPatch):
        self.root = root
        self.ud = root / "ud"
        self.sd = root / "state"
        self.cj = root / "claude.json"
        self.cswap = root / "cswap"
        set_home(mp, str(root))
        mp.setenv("CCSWAP_STATE_DIR", str(self.sd))
        mp.setenv("CCSWAP_USER_DATA_DIR", str(self.ud))
        mp.setenv("CCSWAP_CLAUDE_JSON", str(self.cj))
        mp.setenv("CCSWAP_CSWAP_DIR", str(self.cswap))
        mp.setenv("CCSWAP_BROWSER_BIN", "/bin/true")
        mp.delenv("CLAUDE_CONFIG_DIR", raising=False)
        self.ud.mkdir()

    def active(self, uuid: str | None, email: str = "you@example.com") -> None:
        data = {"oauthAccount": {"accountUuid": uuid, "emailAddress": email}} if uuid else {}
        self.cj.write_text(json.dumps(data))

    def cswap_accounts(self) -> None:
        self.cswap.mkdir(exist_ok=True)
        (self.cswap / "sequence.json").write_text(
            json.dumps(
                {
                    "sequence": [1, 2],
                    "accounts": {
                        "1": {"email": "you@example.com", "uuid": UUID_A, "alias": "work"},
                        "2": {"email": "me@example.org", "uuid": UUID_B},
                    },
                }
            )  # fmt: skip
        )

    def run(self, *argv: str) -> int:
        return cli.main(list(argv))


@pytest.fixture
def m(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    return Machine(tmp_path, monkeypatch)


def test_version(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("ccswap ")


def test_help_lists_every_subcommand(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    for name in ["list", "status", "sync", "switch", "watch", "profiles", "browsers", "forget",
                 "pause", "resume", "config", "service", "doctor", "completion"]:  # fmt: skip
        assert name in out
    assert "realiti4/claude-swap" in out


def test_no_args_without_tty_prints_help(m: Machine, capsys: pytest.CaptureFixture[str]):
    assert m.run() == 0
    assert "usage: ccswap" in capsys.readouterr().out


def test_unknown_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc:
        cli.main(["frobnicate"])
    assert exc.value.code == 2


def test_status_json_schema(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "Person 1"})
    m.active(UUID_B, "b@example.com")
    assert m.run("status", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {
        "version",
        "active",
        "paused",
        "first_sync_pending",
        "service",
        "browsers",
        "profiles",
    }
    assert data["active"] == {"uuid": UUID_B, "email": "b@example.com"}
    assert set(data["service"]) == {"installed", "running", "detail"}
    assert data["browsers"][0].keys() == {"id", "name", "running", "pid"}
    assert data["paused"] is False and data["first_sync_pending"] is True
    assert [p["ref"] for p in data["profiles"]] == ["chrome/Default"]  # the first-sync preview


def test_status_plain_text(m: Machine, capsys: pytest.CaptureFixture[str]):
    m.active(None)
    assert m.run("status") == 0
    out = capsys.readouterr().out
    assert "API key / not signed in" in out and "none managed" in out


def test_sync_switch_and_list_flow(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A, "tok-A")
    local_state(m.ud, {"Default": "Person 1"})
    m.cswap_accounts()
    m.active(UUID_B, "me@example.org")
    assert m.run("sync", "--yes") == 0
    out = capsys.readouterr().out
    assert "extension now follows me@example.org" in out and "no saved sign-in" in out
    # back to A via alias, without touching Claude Code (manual mode)
    make_store(m.ud, "Default", UUID_B, "tok-B")
    assert m.run("switch", "work", "--yes") == 0
    assert "tok-A" in b"".join(
        p.read_bytes() for p in (m.ud / "Default/Local Extension Settings").rglob("*.log")
    ).decode("latin1")
    capsys.readouterr()
    assert m.run("sync", "--yes") == 0
    assert "following your manual switch" in capsys.readouterr().out
    assert m.run("list", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["uuid"] for r in rows] == [UUID_A, UUID_B]
    assert rows[0]["alias"] == "work" and rows[1]["active"] is True
    assert rows[0]["profiles"] == [
        {"ref": "chrome/Default", "name": "Person 1", "state": "signed in"}
    ]
    assert rows[1]["profiles"][0]["state"] == "saved"
    assert m.run("list") == 0
    text = capsys.readouterr().out
    assert "work" in text and "active" in text and "chrome/Default" in text


def test_switch_by_number_and_unknown_account(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_B)
    local_state(m.ud, {"Default": "Person 1"})
    m.cswap_accounts()
    m.active(UUID_B)
    assert m.run("switch", "1", "--yes") == 0
    assert m.run("switch", "nobody@example.com", "--yes") == 2
    assert "no account matches" in capsys.readouterr().err


def test_sync_with_api_key_is_a_clean_noop(m: Machine, capsys: pytest.CaptureFixture[str]):
    m.active(None)
    assert m.run("sync", "--yes") == 0
    assert "API key" in capsys.readouterr().out


def test_profiles_add_remove_and_errors(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A)
    make_store(m.ud, "Profile 1", UUID_B)
    (m.ud / "Profile 2").mkdir()
    local_state(m.ud, {"Default": "Person 1", "Profile 1": "Work", "Profile 2": "Spare"})
    assert m.run("profiles", "add", "Work") == 0
    assert m.run("profiles", "--json") == 0
    capsys.readouterr()
    assert m.run("profiles", "--json") == 0
    rows = {r["dir"]: r for r in json.loads(capsys.readouterr().out)}
    assert rows["Profile 1"]["managed"] and not rows["Default"]["managed"]
    assert rows["Profile 2"]["has_extension"] is False
    assert m.run("profiles", "add", "Profile 2") == 2  # extension not installed there
    assert m.run("profiles", "add", "missing") == 2
    assert m.run("profiles", "add") == 2
    assert m.run("profiles", "remove", "Profile 1") == 0
    st = json.loads((m.sd / "state.json").read_text())
    assert st["profiles"] == [] and st["initialized"] is True
    assert m.run("profiles") == 0
    assert "chrome/Default" in capsys.readouterr().out


def test_browsers_json_and_text(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "Person 1"})
    assert m.run("browsers", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["id"] == "chrome" and data[0]["executable"] == "/bin/true"
    assert data[0]["profiles_with_extension"][0]["dir"] == "Default"
    assert m.run("browsers") == 0
    assert "Google Chrome" in capsys.readouterr().out


def test_forget(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "Person 1"})
    m.active(UUID_B)
    m.run("sync", "--yes")
    snap = m.sd / "snapshots/chrome/Default" / UUID_A
    assert snap.is_dir()
    capsys.readouterr()
    assert m.run("forget", UUID_A, "--yes") == 0
    assert "removed 1 saved sign-in" in capsys.readouterr().out
    assert not snap.exists()
    assert m.run("forget", "ghost@example.com", "--yes") == 2


def test_pause_resume_and_config(m: Machine, capsys: pytest.CaptureFixture[str]):
    assert m.run("pause") == 0
    assert json.loads((m.sd / "state.json").read_text())["paused"] is True
    assert m.run("resume") == 0
    assert json.loads((m.sd / "state.json").read_text())["paused"] is False
    assert m.run("config", "set", "grace_seconds", "45") == 0
    assert "grace_seconds = 45" in capsys.readouterr().out
    assert m.run("config", "set", "prompt", "false") == 0
    assert m.run("config", "set", "nope", "1") == 2
    assert m.run("config", "set", "grace_seconds", "abc") == 2
    assert m.run("config", "set", "prompt") == 2
    assert m.run("config") == 0
    assert "prompt = false" in capsys.readouterr().out


def test_doctor(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "Person 1"})
    m.active(UUID_A)
    assert m.run("doctor", "--json") == 0
    checks = json.loads(capsys.readouterr().out)
    assert {"name", "status", "detail"} == set(checks[0])
    names = {c["name"] for c in checks}
    assert {"browser found", "active account", "snapshot permissions", "cswap detected"} <= names
    assert m.run("doctor") == 0
    assert "browser found" in capsys.readouterr().out


def test_doctor_fails_without_browser(m: Machine, monkeypatch: pytest.MonkeyPatch,
                                      capsys: pytest.CaptureFixture[str]):  # fmt: skip
    monkeypatch.delenv("CCSWAP_USER_DATA_DIR")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(m.root / "nowhere"))
    monkeypatch.setenv("LOCALAPPDATA", str(m.root / "nowhere"))
    set_home(monkeypatch, str(m.root / "emptyhome"))
    assert m.run("doctor") == 1
    assert "no Chromium browser" in capsys.readouterr().out


def test_service_commands_use_the_backend(m: Machine, monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]):  # fmt: skip
    calls: list[str] = []

    class Fake:
        name = "fake service"

        def install(self, command, state_dir, env=None):
            calls.append("install")
            assert command[1:] == ["-m", "claude_chrome_swap", "watch"]
            return "installed fake"

        def uninstall(self):
            calls.append("uninstall")
            return "removed the service"

        def status(self):
            return ServiceStatus(True, False, "inactive")

    monkeypatch.setattr(cli, "get_backend", lambda os_name=None: Fake())
    assert m.run("service", "install") == 0
    assert m.run("service", "uninstall") == 0
    assert calls == ["install", "uninstall"]
    assert m.run("service", "status") == 1
    assert "installed, not running" in capsys.readouterr().out
    assert m.run("service", "logs") == 0


def test_service_install_error_is_reported(m: Machine, monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]):  # fmt: skip
    class Bad:
        name = "bad"

        def install(self, command, state_dir, env=None):
            raise RuntimeError("systemctl failed")

    monkeypatch.setattr(cli, "get_backend", lambda os_name=None: Bad())
    assert m.run("service", "install") == 1
    assert "systemctl failed" in capsys.readouterr().err


def test_service_logs_tail_the_log_file(m: Machine, capsys: pytest.CaptureFixture[str]):
    m.active(None)
    m.run("sync", "--yes")  # writes a line to the rotating log? not required; write directly
    (m.sd / "ccswap.log").write_text("\n".join(f"line {i}" for i in range(100)))
    assert m.run("service", "logs", "-n", "3") == 0
    assert capsys.readouterr().out.strip().splitlines()[-3:] == ["line 97", "line 98", "line 99"]


def test_watch_stops_on_signal(m: Machine, monkeypatch: pytest.MonkeyPatch):
    seen: dict = {}
    handlers: dict = {}
    monkeypatch.setattr(cli.signal, "signal", handlers.__setitem__)

    class FakeWatcher:
        def __init__(self, engine, store, active, housekeeping=None):
            seen["waits"] = engine.in_session is profiles_in_session

        def run(self, should_stop):
            seen["before"] = should_stop()
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            seen["after"] = should_stop()
            return 0

    monkeypatch.setattr(cli, "Watcher", FakeWatcher)
    assert m.run("watch") == 0
    assert seen == {"waits": True, "before": False, "after": True}
    assert handlers[signal.SIGINT] is handlers[signal.SIGTERM]


def test_no_personal_data_in_json_output(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A, "tok-secret-value")
    local_state(m.ud, {"Default": "Person 1"})
    m.active(UUID_B)
    m.run("sync", "--yes")
    capsys.readouterr()
    for argv in (["status", "--json"], ["list", "--json"], ["browsers", "--json"], ["doctor"]):
        m.run(*argv)
    assert "tok-secret-value" not in capsys.readouterr().out
    log = (m.sd / "ccswap.log").read_text()
    assert "tok-secret-value" not in log


def test_result_type_used_by_runner():
    assert Result(0, "a", "b").out == "a"


def test_status_and_list_flag_a_profile_waiting_for_sign_in(m: Machine, capsys):
    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "Person 1"})
    m.active(UUID_B)
    m.run("sync", "--yes")  # no saved sign-in for B: the store is cleared
    capsys.readouterr()
    m.run("status", "--json")
    prof = json.loads(capsys.readouterr().out)["profiles"][0]
    assert prof["state"] == "awaiting sign-in"
    m.run("list", "--json")
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["profiles"][0]["state"] == "waiting for sign-in"


def test_bare_ccswap_prints_help_when_not_a_terminal(
    m: Machine, capsys: pytest.CaptureFixture[str]
):
    assert m.run() == 0
    assert "Commands:" in capsys.readouterr().out


def test_bare_ccswap_opens_the_screen_on_a_terminal(m: Machine, monkeypatch: pytest.MonkeyPatch):
    import sys

    from claude_chrome_swap.ui import tui

    opened: list[object] = []
    monkeypatch.setattr(tui, "run_tui", lambda core: opened.append(core) or 0)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    assert m.run() == 0
    assert len(opened) == 1


def test_forget_purge_deletes_unlabelled_copies(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "Person 1"})
    m.active(UUID_B)
    m.run("sync", "--yes")
    aside = m.sd / "snapshots/chrome/Default/_unlabelled-1"
    aside.mkdir()
    (aside / "000003.log").write_text("tok")
    assert m.run("forget") == 2  # nothing to do without an account or --purge
    assert m.run("doctor") in (0, 1)
    assert "unlabelled copies" in capsys.readouterr().out
    assert m.run("forget", UUID_A, "--yes") == 0
    assert "unlabelled copy" in capsys.readouterr().out and aside.exists()
    assert m.run("forget", "--purge") == 0
    assert not aside.exists()


def test_sync_switch_and_forget_have_json_output(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A, "tok-A")
    local_state(m.ud, {"Default": "Person 1"})
    m.cswap_accounts()
    m.active(UUID_B, "me@example.org")
    assert m.run("sync", "--yes", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "switched" and data["ok"] is True and data["email"] == "me@example.org"
    assert m.run("forget", "work", "--yes", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["removed"] == 1 and out["purged"] is None
    assert m.run("switch", "nobody@example.com", "--yes", "--json") == 2


def test_status_before_the_first_sync_previews_what_will_be_managed(
    m: Machine, capsys: pytest.CaptureFixture[str]
):
    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "Person 1"})
    m.active(UUID_A)
    assert m.run("status") == 0
    out = capsys.readouterr().out
    assert "will be managed on the first sync" in out and "chrome/Default" in out
    assert not (m.sd / "state.json").exists()  # a preview saves nothing


def test_log_follow_prints_new_whole_lines(tmp_path: Path):
    from claude_chrome_swap import log as logmod

    path = tmp_path / "ccswap.log"
    path.write_text("old\n")
    seen: list[str] = []
    steps = iter(["new one\npart", "ial\n", None])

    def sleep(_s: float) -> None:
        nxt = next(steps, None)
        if nxt:
            with open(path, "a") as fh:
                fh.write(nxt)

    ticks = {"n": 0}

    def stop() -> bool:
        ticks["n"] += 1
        return ticks["n"] > 4

    logmod.follow(path, seen.append, sleep=sleep, should_stop=stop)
    assert seen == ["new one", "partial"]


def test_refresh_browsers_adds_a_newly_installed_browser(m: Machine, monkeypatch):
    from claude_chrome_swap import app as appmod
    from claude_chrome_swap.browsers import SPEC_BY_ID, Browser

    app = appmod.build_app(browsers=[], ask=False)
    assert app.browsers == []
    extra = Browser(SPEC_BY_ID["chrome"], m.ud)
    monkeypatch.setattr(appmod, "detect_for", lambda *a: [extra])
    assert appmod.refresh_browsers(app) == ["chrome"]
    assert app.engine.browsers["chrome"] is extra and appmod.refresh_browsers(app) == []


def test_first_run_manages_only_the_most_recently_used_profile(
    m: Machine, capsys: pytest.CaptureFixture[str]
):
    make_store(m.ud, "Default", UUID_A)
    make_store(m.ud, "Profile 1", UUID_B)  # signed in too, but not the last used
    local_state(m.ud, {"Default": "One", "Profile 1": "Two"}, last_used="Profile 1")
    m.active(UUID_A)
    assert m.run("status", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert [p["ref"] for p in data["profiles"]] == ["chrome/Profile 1"]


def test_status_shows_emails_not_uuids(m: Machine, capsys: pytest.CaptureFixture[str]):
    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "One"})
    m.cswap_accounts()  # knows UUID_A -> you@example.com
    m.active(UUID_B, "me@example.org")
    assert m.run("status", "--json") == 0
    (prof,) = json.loads(capsys.readouterr().out)["profiles"]
    assert prof["account"] == UUID_A and prof["email"] == "you@example.com"
    assert m.run("status") == 0
    out = capsys.readouterr().out
    assert "you@example.com" in out and UUID_A not in out


def test_status_reports_web_login_and_doctor_flags_a_missing_one(
    m: Machine, capsys: pytest.CaptureFixture[str]
):
    from tests.helpers import cookie_row, make_cookie_db

    make_store(m.ud, "Default", UUID_A)
    local_state(m.ud, {"Default": "One"})
    m.active(UUID_A)
    assert m.run("status", "--json") == 0
    assert json.loads(capsys.readouterr().out)["profiles"][0]["web_login"] == "missing"
    make_cookie_db(
        m.ud / "Default" / "Network" / "Cookies", [cookie_row(".claude.ai", "sessionKey", b"k")]
    )
    assert m.run("status", "--json") == 0
    assert json.loads(capsys.readouterr().out)["profiles"][0]["web_login"] == "present"
    assert m.run("status") == 0
    assert "web login: present" in capsys.readouterr().out
    assert m.run("doctor", "--json") == 0
    checks = {c["name"]: c for c in json.loads(capsys.readouterr().out)}
    assert checks["chrome/Default claude.ai"]["status"] == "ok"


@pytest.mark.skipif(
    sys.platform != "linux", reason="lays browsers out under XDG_CONFIG_HOME (Linux paths)"
)
def test_doctor_only_reports_browsers_that_have_the_extension(
    m: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.delenv("CCSWAP_USER_DATA_DIR")
    cfg = m.root / "cfg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    make_store(cfg / "google-chrome", "Default", UUID_A)
    local_state(cfg / "google-chrome", {"Default": "One"})
    (cfg / "chromium" / "Default").mkdir(parents=True)  # a browser without the extension
    m.active(UUID_A)
    assert m.run("doctor", "--json") == 0
    checks = json.loads(capsys.readouterr().out)
    names = [c["name"] for c in checks]
    assert "Google Chrome extension" in names
    assert not any(n.startswith("Chromium") for n in names)
    (other,) = [c for c in checks if c["name"] == "other browsers"]
    assert other["status"] == "info" and "Chromium" in other["detail"]
    assert not [c for c in checks if c["status"] == "warn" and "Chromium" in c["detail"]]
    assert m.run("doctor") == 0
    assert "other browsers" in capsys.readouterr().out


def test_finish_stops_the_live_steps_before_printing_the_result(monkeypatch):
    from claude_chrome_swap.engine import Status, SyncResult

    events: list[str] = []

    class Rec:
        def close(self) -> None:
            events.append("close")

    monkeypatch.setattr(cli.ui, "out", lambda *a, **k: events.append("out"))
    res = SyncResult(Status.SWITCHED, "extension now follows bob@example.com")
    assert cli._finish(res, False, Rec()) == 0
    assert events[:2] == ["close", "out"]
