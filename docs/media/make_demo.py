"""Regenerate the README media (demo.gif, tui.png, social-preview.png).

It runs the real ``ccswap`` code against a throw-away sandbox (fake HOME, fake Chrome
user-data dir, fake claude.json, fake process controller), captures the terminal output
through a pty, and renders it frame by frame with Pillow.  Nothing touches a real browser.

    python docs/media/make_demo.py            # all three
    python docs/media/make_demo.py demo tui   # just some

Needs (besides the project itself): ``pip install pillow pyte`` and ``ffmpeg`` on PATH.
See docs/media/README.md.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import io
import json
import os
import pty
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MEDIA = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

ALICE = ("aaaaaaaa-1111-4111-8111-111111111111", "alice@example.com")
BOB = ("bbbbbbbb-2222-4222-8222-222222222222", "bob@example.com")
WORK = ("cccccccc-3333-4333-8333-333333333333", "work@example.com")
CHROME_PID = 48213

# ------------------------------------------------------------------ sandbox


def sandbox_env(root: Path) -> dict[str, str]:
    return {
        "HOME": str(root / "home"),
        "USERPROFILE": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "home" / ".config"),
        "XDG_DATA_HOME": str(root / "home" / ".local" / "share"),
        "CLAUDE_CONFIG_DIR": str(root / "home" / ".claude"),
        "CCSWAP_STATE_DIR": str(root / "state"),
        "CCSWAP_USER_DATA_DIR": str(root / "chrome"),
        "CCSWAP_CLAUDE_JSON": str(root / "claude.json"),
        "CCSWAP_CSWAP_DIR": str(root / "cswap"),
        "CCSWAP_BROWSER_BIN": "/bin/true",
        "CCSWAP_DEMO_STATE": str(root / "chrome-running"),
    }


def _sign_in(ud: Path, acct: tuple[str, str]) -> None:
    from tests.helpers import cookie_row, make_cookie_db, make_store

    uuid, email = acct
    make_store(ud, "Default", uuid, f"tok-{email.split('@')[0]}")
    db = ud / "Default" / "Network" / "Cookies"
    db.unlink(missing_ok=True)
    make_cookie_db(db, [cookie_row(".claude.ai", "sessionKey", email.encode())])


def _active(root: Path, acct: tuple[str, str]) -> None:
    data = {"oauthAccount": {"accountUuid": acct[0], "emailAddress": acct[1]}}
    (root / "claude.json").write_text(json.dumps(data))


def build_sandbox(root: Path) -> None:
    """A machine where alice is signed in and bob has a saved sign-in."""
    from tests.helpers import local_state

    for key, value in sandbox_env(root).items():
        os.environ[key] = value
    for d in ("home", "chrome", "state", "cswap"):
        (root / d).mkdir(parents=True, exist_ok=True)
    accounts = {
        str(i): {"email": e, "uuid": u} for i, (u, e) in enumerate((ALICE, BOB, WORK), start=1)
    }
    seq = {"sequence": [1, 2, 3], "accounts": accounts}
    (root / "cswap" / "sequence.json").write_text(json.dumps(seq))
    ud = root / "chrome"
    local_state(ud, {"Default": "Personal"})
    (root / "chrome-running").write_text("1")
    _sign_in(ud, BOB)
    _active(root, BOB)
    quiet("sync", "--yes")  # manage the profile, remember bob
    _active(root, ALICE)
    quiet("sync", "--yes")  # park bob's sign-in, profile is now empty
    _sign_in(ud, ALICE)  # the user signs in as alice
    quiet("sync", "--yes")
    _active(root, ALICE)


# ------------------------------------------------------------------ the real CLI, patched


class DemoProcess:
    """ProcessController double: a pretend Chrome whose running flag lives in a file."""

    def __init__(self) -> None:
        self.flag = Path(os.environ["CCSWAP_DEMO_STATE"])

    def main_pid(self, browser: Any) -> int | None:
        return CHROME_PID if self.flag.exists() else None

    def quit(self, browser: Any, timeout: float = 30.0) -> bool:
        self.flag.unlink(missing_ok=True)
        return True

    def launch(self, browser: Any, profiles: Any, restore_session: bool = True, sign_in: Any = ()):
        self.flag.write_text("1")


REPORTER: dict[str, Any] = {}


def run_cli(argv: list[str], paced: bool = False) -> int:
    """``ccswap <argv>`` in this process with the fake browser; ``paced`` slows the spinner."""
    from claude_chrome_swap import cli, report
    from claude_chrome_swap.app import build_app
    from claude_chrome_swap.service.base import ServiceStatus
    from claude_chrome_swap.ui.progress import LiveReporter

    class Service:
        name = "systemd"

        def status(self) -> ServiceStatus:
            return ServiceStatus(True, True, "")

    class PacedReporter(LiveReporter):
        def step(self, text: str) -> None:
            super().step(text)
            time.sleep(0.85)

    report.get_backend = lambda os_name=None: Service()  # type: ignore[assignment]
    cli.build_app = lambda **kw: build_app(process=DemoProcess(), **kw)  # type: ignore[assignment]
    if paced:

        def make() -> PacedReporter:
            REPORTER["r"] = PacedReporter()
            return REPORTER["r"]

        cli.make_reporter = make  # type: ignore[assignment]
    return cli.main(argv)


def quiet(*argv: str) -> None:
    with contextlib.redirect_stdout(io.StringIO()):
        run_cli(list(argv))


# ------------------------------------------------------------------ terminal capture


def capture(argv: list[str], cols: int, rows: int, keys: list[tuple[float, bytes]] = ()) -> list:
    """Run ``make_demo.py --child argv`` in a pty; return [(seconds, bytes)] of its output."""
    env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor", PYTHONUNBUFFERED="1")
    env.pop("NO_COLOR", None)
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe(sys.executable, [sys.executable, str(Path(__file__)), "--child", *argv], env)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    events: list[tuple[float, bytes]] = []
    start = time.monotonic()
    pending = list(keys)
    while True:
        now = time.monotonic() - start
        if pending and now >= pending[0][0]:
            os.write(fd, pending.pop(0)[1])
        ready, _, _ = select.select([fd], [], [], 0.02)
        if ready:
            try:
                data = os.read(fd, 65536)
            except OSError:
                break
            if not data:
                break
            events.append((time.monotonic() - start, data))
    os.waitpid(pid, 0)
    return events


# ------------------------------------------------------------------ rendering

BG = (24, 24, 27)
FG = (224, 224, 228)
BAR = (39, 39, 44)
FONT_DIRS = [
    "~/.local/share/fonts/JetBrainsMono/JetBrainsMonoNerdFontMono-Regular.ttf",
    "~/.local/share/fonts/JetBrainsMono/JetBrainsMonoNerdFont-Regular.ttf",
    "/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]
BOLD_DIRS = [p.replace("Regular", "Bold") for p in FONT_DIRS]
NAMED = {
    "black": (24, 24, 27), "red": (240, 113, 120), "green": (140, 200, 120),
    "brown": (229, 192, 123), "blue": (97, 175, 239), "magenta": (198, 120, 221),
    "cyan": (86, 182, 194), "white": (200, 200, 205), "brightblack": (110, 110, 118),
    "brightred": (240, 113, 120), "brightgreen": (140, 200, 120), "brightbrown": (229, 192, 123),
    "brightblue": (97, 175, 239), "brightmagenta": (198, 120, 221),
    "brightcyan": (86, 182, 194), "brightwhite": (240, 240, 244),
}  # fmt: skip


# glyph -> (left, right, up, down) arms
BOX = {
    "\u2500": (1, 1, 0, 0), "\u2502": (0, 0, 1, 1), "\u256d": (0, 1, 0, 1),
    "\u256e": (1, 0, 0, 1), "\u2570": (0, 1, 1, 0), "\u256f": (1, 0, 1, 0),
}  # fmt: skip


def _font(paths: list[str], size: float) -> Any:
    from PIL import ImageFont

    for p in paths:
        p = os.path.expanduser(p)
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    raise SystemExit("no monospace font found; edit FONT_DIRS in make_demo.py")


def _rgb(name: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    if name == "default":
        return default
    if name in NAMED:
        return NAMED[name]
    with contextlib.suppress(ValueError):
        return (int(name[0:2], 16), int(name[2:4], 16), int(name[4:6], 16))
    return default


class Renderer:
    """Draws a pyte screen as an image: title bar + terminal grid."""

    def __init__(self, cols: int, rows: int, size: float = 13.5, title: str = "ccswap"):
        from PIL import Image, ImageDraw

        self.cols, self.rows, self.title = cols, rows, title
        self.reg = _font(FONT_DIRS, size)
        self.bold = _font(BOLD_DIRS, size)
        self.fallback = _font(["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"], size)
        self.cw = self.reg.getlength("M")
        self.lh = int(size * 1.45)
        self.pad = 26
        self.bar = 38
        self.w = int(self.cw * cols) + 2 * self.pad
        self.h = self.lh * rows + 2 * self.pad + self.bar - 8
        self._Image, self._Draw = Image, ImageDraw
        self._notdef = self.reg.getmask("￿").getbbox()
        self._own: dict[str, bool] = {}

    def _has(self, ch: str) -> bool:
        if ch not in self._own and "\u2800" <= ch <= "\u28ff":
            self._own[ch] = False  # braille spinner: the Nerd Font has no real glyphs for it
        if ch not in self._own:
            m = self.reg.getmask(ch)
            self._own[ch] = ch.isspace() or (m.getbbox() is not None and bytes(m) != self._notdef)
        return self._own[ch]

    def _box(self, d: Any, ch: str, px: float, py: float, fg: tuple[int, int, int]) -> None:
        """Box-drawing glyphs as exact 1px lines, so panel borders have no seams."""
        x0, x1 = int(px), int(px + self.cw)
        xm, ym = (x0 + x1) // 2, int(py + self.lh // 2)
        y0, y1 = int(py), int(py + self.lh)
        left, right, up, down = BOX[ch]
        if left:
            d.line([x0, ym, xm, ym], fill=fg)
        if right:
            d.line([xm, ym, x1, ym], fill=fg)
        if up:
            d.line([xm, y0, xm, ym], fill=fg)
        if down:
            d.line([xm, ym, xm, y1], fill=fg)

    def frame(self, screen: Any, cursor: bool = False) -> Any:
        img = self._Image.new("RGB", (self.w, self.h), BG)
        d = self._Draw.Draw(img)
        d.rectangle([0, 0, self.w, self.bar], fill=BAR)
        for i, c in enumerate(((255, 95, 86), (255, 189, 46), (39, 201, 63))):
            x = 22 + i * 22
            d.ellipse([x - 6, self.bar // 2 - 6, x + 6, self.bar // 2 + 6], fill=c)
        tw = self.reg.getlength(self.title)
        d.text(
            ((self.w - tw) / 2, self.bar // 2),
            self.title,
            font=self.reg,
            fill=(150, 150, 158),
            anchor="lm",
        )
        top = self.bar + self.pad - 8
        for y in range(self.rows):
            row = screen.buffer[y]
            for x in range(self.cols):
                ch = row[x]
                fg, bg = _rgb(ch.fg, FG), _rgb(ch.bg, BG)
                if ch.reverse:
                    fg, bg = bg, fg
                px, py = self.pad + x * self.cw, top + y * self.lh
                if bg != BG:
                    d.rectangle([px, py, px + self.cw + 0.5, py + self.lh], fill=bg)
                if ch.data in BOX:
                    self._box(d, ch.data, px, py, fg)
                elif ch.data.strip():
                    font = (
                        (self.bold if ch.bold else self.reg)
                        if self._has(ch.data)
                        else self.fallback
                    )
                    d.text((px, py + self.lh * 0.5), ch.data, font=font, fill=fg, anchor="lm")
        if cursor:
            cx, cy = self.pad + screen.cursor.x * self.cw, top + screen.cursor.y * self.lh
            d.rectangle([cx, cy + 3, cx + self.cw, cy + self.lh - 3], fill=(224, 224, 228))
        return img


def new_screen(cols: int, rows: int) -> tuple[Any, Any]:
    import pyte

    screen = pyte.Screen(cols, rows)
    return screen, pyte.Stream(screen)


# ------------------------------------------------------------------ demo.gif

COLS, ROWS = 118, 28
STEP = 0.08  # seconds per sampled frame


def build_timeline() -> list[tuple[float, bytes, bool]]:
    """[(virtual time, bytes to feed, cursor visible after)] for the whole recording."""
    box = Path(os.environ["CCSWAP_CLAUDE_JSON"]).parent
    t = 0.5
    tl: list[tuple[float, bytes, bool]] = []
    green, dim, reset = b"\x1b[38;2;140;200;120m", b"\x1b[38;2;130;130;140m", b"\x1b[0m"

    def type_line(text: str, color: bytes = b"") -> None:
        nonlocal t
        tl.append((t, green + b"$" + reset + b" ", True))
        t += 0.7
        for ch in text:
            tl.append((t, color + ch.encode() + (reset if color else b""), True))
            t += 0.04
        t += 0.35
        tl.append((t, b"\r\n", False))
        t += 0.1

    def run(argv: list[str], hold: float) -> None:
        nonlocal t
        type_line("ccswap " + " ".join(argv))
        events = capture(argv_for_child(argv), COLS, ROWS)
        for dt, data in events:
            tl.append((t + dt, data, False))
        t += events[-1][0] + hold

    # Claude Code moves to bob (what `cswap` does): the comment stands in for that command.
    type_line("# cswap switch bob@example.com", dim)
    _active(box, BOB)
    t += 0.6
    run(["status"], 2.4)
    run(["sync", "--yes"], 2.0)
    run(["status"], 4.0)
    return tl


def argv_for_child(argv: list[str]) -> list[str]:
    return ["--paced", *argv] if argv[0] in ("switch", "sync") else list(argv)


def sample(tl: list[tuple[float, bytes, bool]], cols: int, rows: int, r: Renderer, out: Path):
    """Feed the timeline into a terminal and write de-duplicated PNG frames + a concat list."""
    screen, stream = new_screen(cols, rows)
    end = tl[-1][0] + 0.2
    i, cursor, n, last, entries = 0, False, 0, None, []
    t = 0.0
    while t <= end:
        while i < len(tl) and tl[i][0] <= t:
            stream.feed(tl[i][1].decode("utf-8", "replace"))
            cursor = tl[i][2]
            i += 1
        img = r.frame(screen, cursor)
        raw = img.tobytes()
        if raw == last:
            entries[-1][1] += STEP
        else:
            path = out / f"f{n:04d}.png"
            img.save(path)
            entries.append([path, STEP])
            n += 1
            last = raw
        t += STEP
    return entries


def ffmpeg_gif(entries: list, dest: Path, width: int) -> None:
    lst = Path(entries[0][0]).parent / "frames.txt"
    lines = []
    for path, dur in entries:
        lines += [f"file '{path}'", f"duration {dur:.3f}"]
    lines.append(f"file '{entries[-1][0]}'")
    lst.write_text("\n".join(lines) + "\n")
    vf = f"scale={width}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=64:stats_mode=full[p];[b][p]paletteuse=dither=none"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst)]
    subprocess.run([*cmd, "-vf", vf, "-loop", "0", str(dest)], check=True)


def make_gif(work: Path) -> None:
    build_sandbox(work / "box")
    r = Renderer(COLS, ROWS)
    frames = work / "frames"
    frames.mkdir()
    entries = sample(build_timeline(), COLS, ROWS, r, frames)
    ffmpeg_gif(entries, MEDIA / "demo.gif", r.w)
    print(f"demo.gif: {r.w}x{r.h}, {sum(e[1] for e in entries):.1f}s, {len(entries)} frames")


# ------------------------------------------------------------------ tui.png


def make_tui(work: Path) -> None:
    """Textual's own screen render (the compositor), replayed through a terminal emulator."""
    import asyncio

    from rich.console import Console

    from claude_chrome_swap.app import build_app
    from claude_chrome_swap.ui.tui import TuiApp

    build_sandbox(work / "box")
    quiet("status")  # installs the fake service/process patches
    cols, rows = 110, 26
    tui = TuiApp(build_app(process=DemoProcess(), ask=False))
    out: dict[str, str] = {}

    async def go() -> None:
        async with tui.run_test(size=(cols, rows)) as pilot:
            await pilot.pause()
            await tui.workers.wait_for_complete()
            await pilot.press("s")  # "sync now": fills the activity log
            await pilot.pause()
            await tui.workers.wait_for_complete()
            await pilot.pause(0.5)
            console = Console(
                width=cols, height=rows, file=io.StringIO(), force_terminal=True,
                color_system="truecolor", record=True, legacy_windows=False, safe_box=False,
            )  # fmt: skip
            console.print(tui.screen._compositor.render_update(full=True))
            out["ansi"] = console.export_text(styles=True)

    with contextlib.redirect_stdout(io.StringIO()):
        asyncio.run(go())
    screen, stream = new_screen(cols, rows)
    stream.feed(out["ansi"].replace("\n", "\r\n"))
    img = Renderer(cols, rows, title="ccswap").frame(screen)
    img.save(MEDIA / "tui.png", optimize=True)
    print(f"tui.png: {img.size}")


# ------------------------------------------------------------------ social-preview.png


def make_social() -> None:
    from PIL import Image, ImageDraw

    W, H = 1280, 640
    img = Image.new("RGB", (W, H), (17, 17, 20))
    d = ImageDraw.Draw(img)
    word = _font(BOLD_DIRS, 56)
    sans = _font(["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"], 30)
    mono_b = _font(BOLD_DIRS, 20)
    accent = (217, 119, 87)
    x = 100
    d.rectangle([x, 150, x + 56, 156], fill=accent)
    d.text((x, 214), "claude-chrome-swap", font=word, fill=(244, 244, 246), anchor="ls")
    d.text((x, 290), "Claude in Chrome follows your", font=sans, fill=(190, 190, 198), anchor="ls")
    d.text((x, 332), "cswap account switch.", font=sans, fill=(190, 190, 198), anchor="ls")
    install = "uv tool install claude-chrome-swap"
    chip_w = 66 + int(d.textlength(install, font=mono_b))
    d.rounded_rectangle(
        [x, 388, x + chip_w, 436], radius=8, fill=(34, 34, 40), outline=(60, 60, 68)
    )
    d.text((x + 20, 412), "$", font=mono_b, fill=(140, 200, 120), anchor="lm")
    d.text((x + 46, 412), install, font=mono_b, fill=(244, 244, 246), anchor="lm")
    # terminal snippet
    bx, by, bw, bh = 770, 140, 410, 330
    d.rounded_rectangle(
        [bx, by, bx + bw, by + bh], radius=12, fill=(24, 24, 27), outline=(60, 60, 68)
    )
    d.rounded_rectangle([bx, by, bx + bw, by + 36], radius=12, fill=(39, 39, 44))
    d.rectangle([bx + 1, by + 20, bx + bw - 1, by + 36], fill=(39, 39, 44))
    for i, c in enumerate(((255, 95, 86), (255, 189, 46), (39, 201, 63))):
        cx = bx + 22 + i * 20
        d.ellipse([cx - 6, by + 12, cx + 6, by + 24], fill=c)
    m = _font(FONT_DIRS, 17)
    ok, dim, fg = (140, 200, 120), (130, 130, 140), (224, 224, 228)
    lines = [
        [("$ ", ok), ("cswap switch bob@example.com", fg)],
        [("$ ", ok), ("ccswap sync", fg)],
        [("\u2713 ", ok), ("Closing Google Chrome", dim)],
        [("\u2713 ", ok), ("Saving sign-in for alice@\u2026", dim)],
        [("\u2713 ", ok), ("Restoring sign-in for bob@\u2026", dim)],
        [("\u2713 ", ok), ("Reopening Google Chrome", dim)],
        [("\u2713 ", ok), ("extension now follows", fg)],
        [("  ", fg), ("bob@example.com", fg)],
    ]
    y = by + 68
    for line in lines:
        px = bx + 24
        for text, col in line:
            d.text((px, y), text, font=m, fill=col, anchor="lm")
            px += m.getlength(text)
        y += 29
    img.save(MEDIA / "social-preview.png", optimize=True)
    print(f"social-preview.png: {img.size}")


# ------------------------------------------------------------------ entry


def child(argv: list[str]) -> int:
    paced = "--paced" in argv
    argv = [a for a in argv if a != "--paced"]
    return run_cli(argv, paced=paced)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        return child(sys.argv[2:])
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", nargs="*", choices=["demo", "tui", "social"])
    ap.add_argument("--keep", action="store_true", help="keep the scratch sandbox")
    args = ap.parse_args()
    what = args.what or ["demo", "tui", "social"]
    work = Path(tempfile.mkdtemp(prefix="ccswap-media-"))
    try:
        if "demo" in what:
            make_gif(work / "demo")
        if "tui" in what:
            make_tui(work / "tui")
        if "social" in what:
            make_social()
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
