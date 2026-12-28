from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from claude_chrome_swap import EXT_ID, paths
from claude_chrome_swap.browsers import (
    SPEC_BY_ID,
    Browser,
    candidate_dirs,
    detect_browsers,
    find_executable,
)
from claude_chrome_swap.process import launch_command, looks_like_main_browser
from tests.helpers import UUID_A, UUID_B, make_store, set_home

# ---- state / claude / cswap paths


def test_state_dir_per_os(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    set_home(monkeypatch, str(tmp_path))
    assert paths.state_dir("linux", {}) == tmp_path / ".local/share/claude-chrome-swap"
    xdg = tmp_path / "xdg"
    assert paths.state_dir("linux", {"XDG_DATA_HOME": str(xdg)}) == xdg / "claude-chrome-swap"
    assert paths.state_dir("linux", {"XDG_DATA_HOME": "relative"}) == (
        tmp_path / ".local/share/claude-chrome-swap"
    )
    assert paths.state_dir("macos", {}) == (
        tmp_path / "Library/Application Support/claude-chrome-swap"
    )
    local = tmp_path / "AppData" / "Local"
    assert paths.state_dir("windows", {"LOCALAPPDATA": str(local)}) == local / "claude-chrome-swap"
    assert paths.state_dir("windows", {}) == tmp_path / "AppData/Local/claude-chrome-swap"


def test_state_dir_override_wins():
    assert paths.state_dir("linux", {"CCSWAP_STATE_DIR": "/x/y"}) == Path("/x/y")


def test_claude_json_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    set_home(monkeypatch, str(tmp_path))
    assert paths.claude_json_path({}) == tmp_path / ".claude.json"
    assert paths.claude_json_path({"CLAUDE_CONFIG_DIR": "/cfg"}) == Path("/cfg/.claude.json")
    both = {"CLAUDE_CONFIG_DIR": "/cfg", "CCSWAP_CLAUDE_JSON": "/o/c.json"}
    assert paths.claude_json_path(both) == Path("/o/c.json")


def test_cswap_root_per_os(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    set_home(monkeypatch, str(tmp_path))
    assert paths.cswap_backup_root("linux", {}) == tmp_path / ".local/share/claude-swap"
    data = tmp_path / "d"
    assert paths.cswap_backup_root("linux", {"XDG_DATA_HOME": str(data)}) == data / "claude-swap"
    assert paths.cswap_backup_root("macos", {}) == tmp_path / ".claude-swap-backup"
    assert paths.cswap_backup_root("windows", {}) == tmp_path / ".claude-swap-backup"


def test_current_os_follows_sys_platform(monkeypatch: pytest.MonkeyPatch):
    for plat, expect in [("win32", "windows"), ("darwin", "macos"), ("linux", "linux")]:
        monkeypatch.setattr(paths.sys, "platform", plat)
        assert paths.current_os() == expect


# ---- browser discovery per OS


def mkdirs(root: Path, *rels: str) -> None:
    for r in rels:
        (root / r).mkdir(parents=True, exist_ok=True)


def test_detect_linux(tmp_path: Path):
    mkdirs(
        tmp_path,
        ".config/google-chrome", ".config/google-chrome-beta", ".config/chromium",
        ".config/BraveSoftware/Brave-Browser", ".config/microsoft-edge",
        ".config/google-chrome-unstable", "snap/chromium/common/chromium",
        ".config/vivaldi", ".config/opera",
    )  # fmt: skip
    found = detect_browsers("linux", {}, tmp_path)
    assert [b.id for b in found] == [
        "chrome", "chrome-beta", "chrome-dev", "chromium", "brave", "edge",
        "vivaldi", "opera",
    ]  # fmt: skip
    assert found[0].user_data_dir == tmp_path / ".config/google-chrome"


def test_detect_linux_respects_xdg_config_home_and_snap_not_flatpak(tmp_path: Path):
    cfg = tmp_path / "cfg"
    mkdirs(tmp_path, "cfg/google-chrome", ".var/app/org.chromium.Chromium/config/chromium")
    found = detect_browsers("linux", {"XDG_CONFIG_HOME": str(cfg)}, tmp_path)
    # flatpak keeps a pid namespace of its own, so ccswap cannot signal it safely: not detected
    assert [b.id for b in found] == ["chrome"]
    only_snap = tmp_path / "h2"
    mkdirs(only_snap, "snap/chromium/common/chromium")
    assert detect_browsers("linux", {}, only_snap)[0].id == "chromium"


def test_detect_macos(tmp_path: Path):
    base = "Library/Application Support"
    mkdirs(
        tmp_path,
        f"{base}/Google/Chrome", f"{base}/Google/Chrome Beta", f"{base}/Google/Chrome Canary",
        f"{base}/Chromium", f"{base}/BraveSoftware/Brave-Browser", f"{base}/Microsoft Edge",
        f"{base}/Vivaldi", f"{base}/com.operasoftware.Opera", f"{base}/Arc/User Data",
    )  # fmt: skip
    found = detect_browsers("macos", {}, tmp_path)
    assert [b.id for b in found] == [
        "chrome", "chrome-beta", "chrome-canary", "chromium", "brave", "edge",
        "vivaldi", "opera", "arc",
    ]  # fmt: skip


def test_detect_windows(tmp_path: Path):
    local = tmp_path / "L"
    roaming = tmp_path / "R"
    mkdirs(
        local,
        "Google/Chrome/User Data", "Google/Chrome SxS/User Data", "Chromium/User Data",
        "BraveSoftware/Brave-Browser/User Data", "Microsoft/Edge/User Data",
        "Vivaldi/User Data",
        "Packages/TheBrowserCompany.Arc_ttt1ap7aakyb4/LocalCache/Local/Arc/User Data",
    )  # fmt: skip
    mkdirs(roaming, "Opera Software/Opera Stable")  # Opera profiles live in Roaming
    env = {"LOCALAPPDATA": str(local), "APPDATA": str(roaming)}
    found = detect_browsers("windows", env, tmp_path)
    assert [b.id for b in found] == [
        "chrome", "chrome-canary", "chromium", "brave", "edge", "vivaldi", "opera", "arc",
    ]  # fmt: skip
    assert found[0].user_data_dir == local / "Google/Chrome/User Data"
    opera = next(b for b in found if b.id == "opera")
    assert opera.user_data_dir == roaming / "Opera Software" / "Opera Stable"


def test_detect_windows_default_localappdata(tmp_path: Path):
    mkdirs(tmp_path, "AppData/Local/Google/Chrome/User Data")
    assert detect_browsers("windows", {}, tmp_path)[0].id == "chrome"


def test_detect_prefers_and_overrides(tmp_path: Path):
    mkdirs(tmp_path, ".config/google-chrome", ".config/chromium")
    assert detect_browsers("linux", {}, tmp_path, prefer="chromium")[0].id == "chromium"
    custom = tmp_path / "custom"
    found = detect_browsers(
        "linux", {"CCSWAP_USER_DATA_DIR": str(custom)}, tmp_path, prefer="brave"
    )
    assert [(b.id, b.user_data_dir) for b in found] == [("brave", custom)]
    found = detect_browsers("linux", {"CCSWAP_USER_DATA_DIR": str(custom)}, tmp_path)
    assert found[0].id == "chrome"


def test_detect_nothing(tmp_path: Path):
    assert detect_browsers("linux", {}, tmp_path) == []


def test_candidate_dirs_every_spec_has_a_dir_for_each_os(tmp_path: Path):
    for spec in SPEC_BY_ID.values():
        assert candidate_dirs(spec, "macos", {}, tmp_path)
        assert candidate_dirs(spec, "windows", {}, tmp_path)
    assert candidate_dirs(SPEC_BY_ID["chrome-canary"], "linux", {}, tmp_path) == []
    assert candidate_dirs(SPEC_BY_ID["arc"], "linux", {}, tmp_path) == []  # no Linux Arc


def test_new_browsers_candidate_dirs_per_os(tmp_path: Path):
    local = tmp_path / "L"
    roaming = tmp_path / "R"
    win = {"LOCALAPPDATA": str(local), "APPDATA": str(roaming)}
    app_support = tmp_path / "Library/Application Support"
    assert candidate_dirs(SPEC_BY_ID["vivaldi"], "linux", {}, tmp_path) == [
        tmp_path / ".config/vivaldi"
    ]
    assert candidate_dirs(SPEC_BY_ID["vivaldi"], "macos", {}, tmp_path) == [app_support / "Vivaldi"]
    assert candidate_dirs(SPEC_BY_ID["vivaldi"], "windows", win, tmp_path) == [
        local / "Vivaldi/User Data"
    ]
    assert candidate_dirs(SPEC_BY_ID["opera"], "linux", {}, tmp_path) == [
        tmp_path / ".config/opera"
    ]
    assert candidate_dirs(SPEC_BY_ID["opera"], "macos", {}, tmp_path) == [
        app_support / "com.operasoftware.Opera"
    ]
    # Opera's Windows user data is in Roaming AppData, not LocalAppData
    assert candidate_dirs(SPEC_BY_ID["opera"], "windows", win, tmp_path) == [
        roaming / "Opera Software/Opera Stable"
    ]
    assert candidate_dirs(SPEC_BY_ID["opera"], "windows", {}, tmp_path) == [
        tmp_path / "AppData/Roaming/Opera Software/Opera Stable"
    ]
    assert candidate_dirs(SPEC_BY_ID["arc"], "macos", {}, tmp_path) == [
        app_support / "Arc/User Data"
    ]
    assert candidate_dirs(SPEC_BY_ID["arc"], "windows", win, tmp_path) == [
        local / "Packages/TheBrowserCompany.Arc_ttt1ap7aakyb4/LocalCache/Local/Arc/User Data"
    ]


def test_new_browsers_profile_layout_matches_chrome(tmp_path: Path):
    # Default/Profile dirs holding Local Extension Settings/<id> and a cookie
    # database at Network/Cookies or Cookies, as in Chrome (Opera since v102).
    for bid in ("vivaldi", "opera", "arc"):
        ud = tmp_path / bid
        b = Browser(SPEC_BY_ID[bid], ud)
        (ud / "Default/Network").mkdir(parents=True)
        (ud / "Default/Network/Cookies").write_text("")
        store = ud / "Default/Local Extension Settings" / EXT_ID
        store.mkdir(parents=True)
        assert b.store_path("Default") == store
        assert b.cookies_path("Default") == ud / "Default/Network/Cookies"
        (ud / "Profile 1").mkdir(parents=True)
        (ud / "Profile 1/Cookies").write_text("")
        assert b.cookies_path("Profile 1") == ud / "Profile 1/Cookies"


# ---- executables and launch commands


@pytest.mark.skipif(sys.platform == "win32", reason="PATH lookup needs PATHEXT on Windows")
def test_find_executable_override_and_linux_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    b = Browser(SPEC_BY_ID["chrome"], tmp_path)
    assert find_executable(b, "linux", {"CCSWAP_BROWSER_BIN": "/opt/mychrome"}) == "/opt/mychrome"
    fake = tmp_path / "bin"
    fake.mkdir()
    exe = fake / "google-chrome-stable"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake))
    assert find_executable(b, "linux", {}) == str(exe)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert find_executable(b, "linux", {}) is None


def test_find_executable_windows_program_files(tmp_path: Path):
    b = Browser(SPEC_BY_ID["edge"], tmp_path)
    exe = tmp_path / "PF" / "Microsoft/Edge/Application/msedge.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    assert find_executable(b, "windows", {"PROGRAMFILES": str(tmp_path / "PF")}) == str(exe)


def test_find_executable_windows_new_browsers(tmp_path: Path):
    pf = tmp_path / "PF"
    local = tmp_path / "L"
    vivaldi = pf / "Vivaldi/Application/vivaldi.exe"
    vivaldi.parent.mkdir(parents=True)
    vivaldi.write_text("")
    assert find_executable(
        Browser(SPEC_BY_ID["vivaldi"], tmp_path), "windows", {"PROGRAMFILES": str(pf)}
    ) == str(vivaldi)
    opera = local / "Programs/Opera/opera.exe"  # the default per-user install
    opera.parent.mkdir(parents=True)
    opera.write_text("")
    assert find_executable(
        Browser(SPEC_BY_ID["opera"], tmp_path), "windows", {"LOCALAPPDATA": str(local)}
    ) == str(opera)
    arc = local / "Microsoft/WindowsApps/Arc.exe"  # the MSIX execution alias
    arc.parent.mkdir(parents=True)
    arc.write_text("")
    assert find_executable(
        Browser(SPEC_BY_ID["arc"], tmp_path), "windows", {"LOCALAPPDATA": str(local)}
    ) == str(arc)


@pytest.mark.skipif(sys.platform == "win32", reason="PATH lookup needs PATHEXT on Windows")
def test_find_executable_linux_new_browsers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("vivaldi-stable", "opera"):
        exe = fake / name
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake))
    assert find_executable(Browser(SPEC_BY_ID["vivaldi"], tmp_path), "linux", {}) == str(
        fake / "vivaldi-stable"
    )
    assert find_executable(Browser(SPEC_BY_ID["opera"], tmp_path), "linux", {}) == str(
        fake / "opera"
    )
    assert find_executable(Browser(SPEC_BY_ID["arc"], tmp_path), "linux", {}) is None


def test_looks_like_main_browser_new_browsers():
    assert looks_like_main_browser("Vivaldi", "/usr/bin/vivaldi", ["vivaldi"])
    assert looks_like_main_browser("Opera", "/usr/bin/opera", ["opera"])
    assert looks_like_main_browser("Arc", "/Applications/Arc.app/Contents/MacOS/Arc", ["Arc"])
    helper = ["vivaldi", "--type=gpu-process"]
    assert not looks_like_main_browser("Vivaldi", "/usr/bin/vivaldi", helper)


def test_launch_command_default_and_custom_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    set_home(monkeypatch, str(tmp_path))
    default = tmp_path / ".config" / "google-chrome"
    env = {"CCSWAP_BROWSER_BIN": "/bin/chrome", "CCSWAP_BROWSER_ARGS": "--foo --bar=1"}
    cmd = launch_command(Browser(SPEC_BY_ID["chrome"], default), "Profile 1", "linux", env)
    assert cmd == [
        "/bin/chrome", "--foo", "--bar=1", "--profile-directory=Profile 1", "--restore-last-session",
    ]  # fmt: skip
    custom = tmp_path / "elsewhere"
    cmd = launch_command(Browser(SPEC_BY_ID["chrome"], custom), "Default", "linux", env, False)
    assert f"--user-data-dir={custom}" in cmd and "--restore-last-session" not in cmd


def test_launch_command_none_without_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    b = Browser(SPEC_BY_ID["chrome"], tmp_path)
    assert launch_command(b, "Default", "linux", {}) is None


# ---- profile discovery

from claude_chrome_swap import profiles as profmod  # noqa: E402


def make_user_data(tmp_path: Path) -> Browser:
    ud = tmp_path / "ud"
    ud.mkdir()
    make_store(ud, "Default", UUID_A)
    make_store(ud, "Profile 2", None)
    (ud / "Profile 3").mkdir()  # no extension
    (ud / "Crashpad").mkdir()
    state = {
        "profile": {
            "info_cache": {
                "Default": {"name": "Person 1", "user_name": "p1@example.com"},
                "Profile 2": {"name": "Work", "user_name": ""},
                "Profile 3": {"name": "Spare"},
            },
            "last_active_profiles": ["Profile 2", "Gone"],
            "last_used": "Default",
        }
    }
    (ud / "Local State").write_text(json.dumps(state))
    return Browser(SPEC_BY_ID["chrome"], ud)


def test_discover_profiles(tmp_path: Path):
    b = make_user_data(tmp_path)
    found = {p.dir: p for p in profmod.discover_profiles(b)}
    assert set(found) == {"Default", "Profile 2", "Profile 3"}
    assert found["Default"].name == "Person 1" and found["Default"].user_name == "p1@example.com"
    assert found["Profile 2"].has_extension and not found["Profile 3"].has_extension
    assert [p.dir for p in profmod.profiles_with_extension(b)] == ["Default", "Profile 2"]


def test_open_profiles_order_and_filtering(tmp_path: Path):
    b = make_user_data(tmp_path)
    assert profmod.open_profiles(b) == ["Profile 2", "Default"]  # "Gone" has no dir
    empty = Browser(SPEC_BY_ID["chrome"], tmp_path / "none")
    assert profmod.open_profiles(empty) == ["Default"]


def test_resolve_profile_by_dir_or_display_name(tmp_path: Path):
    b = make_user_data(tmp_path)
    assert profmod.resolve_profile(b, "profile 2").dir == "Profile 2"  # type: ignore[union-attr]
    assert profmod.resolve_profile(b, "Work").dir == "Profile 2"  # type: ignore[union-attr]
    assert profmod.resolve_profile(b, "nope") is None


def test_default_managed_is_only_the_most_recently_used_with_extension(tmp_path: Path):
    b = make_user_data(tmp_path)
    # Profile 2 is last used and has the extension (signed out); Default is signed in
    assert profmod.default_managed(b) == ["Profile 2"]


def test_default_managed_falls_back_to_last_used_with_extension(tmp_path: Path):
    ud = tmp_path / "ud"
    make_store(ud, "Default", None)
    make_store(ud, "Profile 1", None)
    (ud / "Local State").write_text(
        json.dumps({"profile": {"last_active_profiles": ["Profile 1"], "last_used": "Default"}})
    )
    assert profmod.default_managed(Browser(SPEC_BY_ID["chrome"], ud)) == ["Profile 1"]


def test_default_managed_nothing_installed(tmp_path: Path):
    ud = tmp_path / "ud"
    (ud / "Default").mkdir(parents=True)
    assert profmod.default_managed(Browser(SPEC_BY_ID["chrome"], ud)) == []


def test_store_path_uses_extension_id(tmp_path: Path):
    b = Browser(SPEC_BY_ID["chrome"], tmp_path)
    assert b.store_path("Default") == tmp_path / "Default/Local Extension Settings" / EXT_ID
    assert UUID_B  # keep import used


def test_claude_json_prefers_the_legacy_config_file_like_claude_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    set_home(monkeypatch, str(tmp_path))
    legacy = tmp_path / ".claude" / ".config.json"
    legacy.parent.mkdir()
    assert paths.claude_json_path({}) == tmp_path / ".claude.json"  # absent
    legacy.write_text("")
    (tmp_path / ".claude.json").write_text("{}")
    assert paths.claude_json_path({}) == tmp_path / ".claude.json"  # empty legacy loses
    legacy.write_text("{}")
    assert paths.claude_json_path({}) == legacy  # non-empty legacy wins
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".config.json").write_text("{}")
    assert paths.claude_json_path({"CLAUDE_CONFIG_DIR": str(cfg)}) == cfg / ".config.json"
    explicit = {"CCSWAP_CLAUDE_JSON": "/o/c.json"}
    assert paths.claude_json_path(explicit) == Path("/o/c.json")
