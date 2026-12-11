"""Select per-type application .out paths."""
from __future__ import annotations

from pathlib import Path

import config
from src import logutil as smoke
from src.types import APP_OUT_KEYS, TputType


def lookup_app_out(tput_type: str) -> tuple[str, Path | None]:
    key = APP_OUT_KEYS[tput_type]
    raw = (config.CONFIG.get(key) or "").strip()
    if not raw:
        return key, None
    p = Path(raw)
    if not p.exists():
        return key, None
    return key, p


def select_app_out(tput_type: str) -> Path:
    key, p = lookup_app_out(tput_type)
    if p is None:
        raw = (config.CONFIG.get(key) or "").strip()
        if not raw:
            mode = str(config.CONFIG.get("wifi_mode") or "ap").upper()
            raise SystemExit(
                f"[FAIL] CONFIG['{key}'] is empty. "
                f"Set the path for {mode} {tput_type.upper()} .out"
            )
        raise SystemExit(f"[FAIL] {key} not found: {raw}")
    config.CONFIG["app_out"] = str(p)
    config.CONFIG["rtt_blockaddress"] = ""
    smoke.log_ok(f"Using {key} = {p}")
    return p
