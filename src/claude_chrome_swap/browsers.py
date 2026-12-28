"""Chromium browsers ccswap knows about and where their user data lives per OS."""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from claude_chrome_swap import EXT_ID, paths


@dataclass(frozen=True)
class BrowserSpec:
    id: str
    name: str
    mac_app: str
    # Linux dirs: ("cfg", ...) is under XDG_CONFIG_HOME, ("home", ...) under $HOME.
    linux_dirs: tuple[tuple[str, ...], ...]
    mac_dir: tuple[str, ...]
    win_dir: tuple[str, ...]  # under %LOCALAPPDATA% (%APPDATA% when win_roaming)
    linux_bins: tuple[str, ...]
    win_exe: str  # process / file name on Windows
    win_install: tuple[str, ...]  # path below Program Files / LocalAppData
    win_roaming: bool = False  # user data under %APPDATA% (Roaming), not LocalAppData


SPECS: tuple[BrowserSpec, ...] = (
    BrowserSpec(
        "chrome",
        "Google Chrome",
        "Google Chrome",
        (("cfg", "google-chrome"),),
        ("Google", "Chrome"),
        ("Google", "Chrome", "User Data"),
        ("google-chrome", "google-chrome-stable", "chrome"),
        "chrome.exe",
        ("Google", "Chrome", "Application", "chrome.exe"),
    ),
    BrowserSpec(
        "chrome-beta",
        "Google Chrome Beta",
        "Google Chrome Beta",
        (("cfg", "google-chrome-beta"),),
        ("Google", "Chrome Beta"),
        ("Google", "Chrome Beta", "User Data"),
        ("google-chrome-beta",),
        "chrome.exe",
        ("Google", "Chrome Beta", "Application", "chrome.exe"),
    ),
    BrowserSpec(
        "chrome-dev",
        "Google Chrome Dev",
        "Google Chrome Dev",
        (("cfg", "google-chrome-unstable"),),
        ("Google", "Chrome Dev"),
        ("Google", "Chrome Dev", "User Data"),
        ("google-chrome-unstable",),
        "chrome.exe",
        ("Google", "Chrome Dev", "Application", "chrome.exe"),
    ),
    BrowserSpec(
        "chrome-canary",
        "Google Chrome Canary",
        "Google Chrome Canary",
        (),
        ("Google", "Chrome Canary"),
        ("Google", "Chrome SxS", "User Data"),
        (),
        "chrome.exe",
        ("Google", "Chrome SxS", "Application", "chrome.exe"),
    ),
    BrowserSpec(
        "chromium",
        "Chromium",
        "Chromium",
        (
            ("cfg", "chromium"),
            ("home", "snap", "chromium", "common", "chromium"),
        ),
        ("Chromium",),
        ("Chromium", "User Data"),
        ("chromium", "chromium-browser"),
        "chrome.exe",
        ("Chromium", "Application", "chrome.exe"),
    ),
    BrowserSpec(
        "brave",
        "Brave",
        "Brave Browser",
        (("cfg", "BraveSoftware", "Brave-Browser"),),
        ("BraveSoftware", "Brave-Browser"),
        ("BraveSoftware", "Brave-Browser", "User Data"),
        ("brave-browser", "brave"),
        "brave.exe",
        ("BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
    ),
    BrowserSpec(
        "edge",
        "Microsoft Edge",
        "Microsoft Edge",
        (("cfg", "microsoft-edge"),),
        ("Microsoft Edge",),
        ("Microsoft", "Edge", "User Data"),
        ("microsoft-edge", "microsoft-edge-stable"),
        "msedge.exe",
        ("Microsoft", "Edge", "Application", "msedge.exe"),
    ),
    # Vivaldi: the same Default / Profile layout and Local State as Chrome everywhere.
    BrowserSpec(
        "vivaldi",
        "Vivaldi",
        "Vivaldi",
        (("cfg", "vivaldi"),),
        ("Vivaldi",),
        ("Vivaldi", "User Data"),
        ("vivaldi", "vivaldi-stable"),
        "vivaldi.exe",
        ("Vivaldi", "Application", "vivaldi.exe"),
    ),
    # Opera: since v102 its Default profile sits inside the user-data dir below, like
    # Chrome (older installs kept the profile files in that dir itself, with no
    # Default subdir). On Windows the user data is in Roaming AppData; only the
    # cache lives in LocalAppData. The default (per-user) install is under
    # LocalAppData\Programs\Opera; an all-users install under Program Files\Opera
    # is found via PATH or CCSWAP_BROWSER_BIN instead.
    BrowserSpec(
        "opera",
        "Opera",
        "Opera",
        (("cfg", "opera"),),
        ("com.operasoftware.Opera",),
        ("Opera Software", "Opera Stable"),
        ("opera", "opera-stable"),
        "opera.exe",
        ("Programs", "Opera", "opera.exe"),
        win_roaming=True,
    ),
    # Arc: no Linux build. On Windows it ships as an MSIX package, so its User Data
    # lives under Packages/<package family>/LocalCache/... (the family name, publisher
    # hash included, is stable across installs); Arc.exe is reachable through the
    # %LOCALAPPDATA%\Microsoft\WindowsApps execution alias.
    BrowserSpec(
        "arc",
        "Arc",
        "Arc",
        (),
        ("Arc", "User Data"),
        (
            "Packages",
            "TheBrowserCompany.Arc_ttt1ap7aakyb4",
            "LocalCache",
            "Local",
            "Arc",
            "User Data",
        ),
        (),
        "Arc.exe",
        ("Microsoft", "WindowsApps", "Arc.exe"),
    ),
)
SPEC_BY_ID = {s.id: s for s in SPECS}


@dataclass(frozen=True)
class Browser:
    spec: BrowserSpec
    user_data_dir: Path

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def name(self) -> str:
        return self.spec.name

    def profile_path(self, profile: str) -> Path:
        return self.user_data_dir / profile

    def store_path(self, profile: str) -> Path:
        """The extension's chrome.storage.local LevelDB directory for ``profile``."""
        return self.user_data_dir / profile / "Local Extension Settings" / EXT_ID

    def cookies_path(self, profile: str) -> Path | None:
        """The profile's cookie database (``Network/Cookies`` or ``Cookies``), if it exists."""
        from claude_chrome_swap.cookies import find_db

        return find_db(self.user_data_dir / profile)

    def extension_path(self, profile: str) -> Path:
        return self.user_data_dir / profile / "Extensions" / EXT_ID


def candidate_dirs(
    spec: BrowserSpec, os_name: str, env: Mapping[str, str], home: Path
) -> list[Path]:
    if os_name == "macos":
        return [home / "Library" / "Application Support" / Path(*spec.mac_dir)]
    if os_name == "windows":
        if spec.win_roaming:  # Opera: profile data roams, the cache stays local
            roaming = env.get("APPDATA")
            base = Path(roaming) if roaming else home / "AppData" / "Roaming"
            return [base / Path(*spec.win_dir)]
        local = env.get("LOCALAPPDATA")
        base = Path(local) if local else home / "AppData" / "Local"
        return [base / Path(*spec.win_dir)]
    xdg = env.get("XDG_CONFIG_HOME")
    cfg = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".config"
    out = []
    for parts in spec.linux_dirs:
        root = cfg if parts[0] == "cfg" else home
        out.append(root.joinpath(*parts[1:]))
    return out


def detect_browsers(
    os_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    prefer: str = "auto",
) -> list[Browser]:
    """Browsers whose user data dir exists, in SPECS order (preferred one first).

    ``CCSWAP_USER_DATA_DIR`` pins a single browser to a custom directory (tests, portable
    installs); its id comes from ``prefer`` when that names a known browser, else 'chrome'.
    """
    e = os.environ if env is None else env
    os_name = os_name or paths.current_os()
    home = home or Path.home()
    override = e.get("CCSWAP_USER_DATA_DIR")
    if override:
        spec = SPEC_BY_ID.get(prefer, SPEC_BY_ID["chrome"])
        return [Browser(spec, Path(override))]
    found: list[Browser] = []
    for spec in SPECS:
        for d in candidate_dirs(spec, os_name, e, home):
            if d.is_dir():
                found.append(Browser(spec, d))
                break
    if prefer in SPEC_BY_ID:
        found.sort(key=lambda b: b.id != prefer)
    return found


MAC_SYSTEM_APPS = Path("/Applications")  # module-level so tests can point it elsewhere


def find_executable(
    browser: Browser,
    os_name: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Path of the browser executable ($CCSWAP_BROWSER_BIN wins), or None."""
    e = os.environ if env is None else env
    os_name = os_name or paths.current_os()
    override = e.get("CCSWAP_BROWSER_BIN")
    if override:
        return override
    spec = browser.spec
    if os_name == "windows":
        roots = [e.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        for root in roots:
            if root and (Path(root) / Path(*spec.win_install)).is_file():
                return str(Path(root) / Path(*spec.win_install))
        return shutil.which(spec.win_exe)
    if os_name == "macos":
        for apps in (MAC_SYSTEM_APPS, Path.home() / "Applications"):
            app = apps / f"{spec.mac_app}.app" / "Contents" / "MacOS" / spec.mac_app
            if app.is_file():
                return str(app)
        return None
    for name in spec.linux_bins:
        hit = shutil.which(name)
        if hit:
            return hit
    return None
