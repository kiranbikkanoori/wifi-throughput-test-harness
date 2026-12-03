"""Logging bridge used by live modules (maps to console + plain prints)."""

from __future__ import annotations

from src import console


def log(msg: str = "") -> None:
    console.plain(msg)


def log_step(num: int | str, title: str) -> None:
    console.stage_start(f"STEP {num}: {title}")


def log_ok(msg: str) -> None:
    console.stage_ok(msg)


def log_fail(msg: str) -> None:
    console.stage_fail(msg)


def log_info(msg: str) -> None:
    console.plain(f"[INFO] {msg}")


def log_warn(msg: str) -> None:
    console.plain(f"[WARN] {msg}")
