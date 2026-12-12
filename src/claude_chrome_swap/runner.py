"""One seam for running external commands, so every platform module is testable."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from typing import NamedTuple


class Result(NamedTuple):
    code: int
    out: str
    err: str


Runner = Callable[[list[str], float | None], Result]
Spawner = Callable[[list[str]], None]


def run(cmd: list[str], timeout: float | None = 30) -> Result:
    """Run ``cmd`` capturing output. Missing programs and timeouts become exit 127 / 124."""
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return Result(127, "", f"{cmd[0]}: not found")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else ""
        return Result(124, out, "timed out")
    except OSError as exc:
        return Result(126, "", str(exc))
    return Result(cp.returncode, cp.stdout or "", cp.stderr or "")


def spawn(cmd: list[str]) -> None:
    """Start a detached process (the browser) and do not wait for it."""
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)  # noqa: S603
