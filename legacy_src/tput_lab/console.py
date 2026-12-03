"""Operator console: staged lines, TTY colors, verbosity, progress spinner."""

from __future__ import annotations

import sys
import threading
import time
from typing import Literal

Verbosity = Literal["quiet", "medium"]

_RESET = "\033[0m"
_GREEN = "\033[32m"
_RED = "\033[31m"
_CYAN = "\033[36m"
_DIM = "\033[2m"

_verbosity: Verbosity = "medium"
_use_color = True


def configure(*, verbosity: str = "medium", force_color: bool | None = None) -> None:
    """force_color: None=auto (TTY), True/False override."""
    global _verbosity, _use_color
    v = (verbosity or "medium").strip().lower()
    _verbosity = "quiet" if v == "quiet" else "medium"
    if force_color is None:
        _use_color = sys.stdout.isatty()
    else:
        _use_color = bool(force_color)


def is_tty() -> bool:
    return sys.stdout.isatty()


def _paint(text: str, code: str) -> str:
    if not _use_color:
        return text
    return f"{code}{text}{_RESET}"


def _write(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def stage_start(title: str) -> None:
    _write(_paint(f">>> {title}", _CYAN))


def stage_ok(msg: str) -> None:
    _write(_paint(f"[OK] {msg}", _GREEN))
    _write("")  # blank line before next >>> stage


def stage_fail(msg: str) -> None:
    _write(_paint(f"[FAIL] {msg}", _RED))
    _write("")


def stage_skip(msg: str) -> None:
    _write(_paint(f"[SKIP] {msg}", _DIM) if _use_color else f"[SKIP] {msg}")
    _write("")


def detail(msg: str) -> None:
    """Extra lines — hidden in quiet mode."""
    if _verbosity == "quiet":
        return
    _write(_paint(msg, _DIM) if _use_color else msg)


def plain(msg: str) -> None:
    """Always print (paths/IPs the operator asked for), no color."""
    _write(msg)


def progress_wait(label: str, seconds: float) -> None:
    """
    Show in-progress wait. ASCII spinner on TTY; plain sleep message otherwise.
    Reusable for dry timers and later real flash/iperf waits.
    """
    seconds = max(0.0, float(seconds))
    if seconds <= 0:
        return

    if not _use_color or not is_tty():
        plain(f"{label} (waiting {seconds:.0f}s)...")
        time.sleep(seconds)
        return

    stop = threading.Event()
    frames = "|/-\\"

    def spin() -> None:
        i = 0
        start = time.time()
        while not stop.wait(0.1):
            elapsed = time.time() - start
            frame = frames[i % len(frames)]
            sys.stdout.write(
                f"\r{_CYAN}{label} {frame} {_RESET}"
                f"({elapsed:.0f}/{seconds:.0f}s)   "
            )
            sys.stdout.flush()
            i += 1

    t = threading.Thread(target=spin, daemon=True)
    t.start()
    try:
        time.sleep(seconds)
    finally:
        stop.set()
        t.join(timeout=1.0)
        sys.stdout.write("\r" + " " * 60 + "\r")
        sys.stdout.flush()
