#!/usr/bin/env python3
"""
Dry-run UX rehearsal — reachability + timers only (no flash/iperf/RTT/tcpdump).

  python3 run_dry.py --ap --udp-tx
  python3 run_dry.py --sta --sanity --no-sniffer
  python3 run_dry.py --ap --suite
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from src import console
from src.app_select import lookup_app_out
from src.backend_dry import dry_handlers
from src.stages import run_stage_plan, stage_plan
from src.types import (
    ALL_TPUT_TYPES,
    SANITY_TPUT_TYPES,
    RunContext,
    TputType,
    WifiMode,
)


def make_session_dir(label: str = "ap_tput_dry") -> Path:
    cfg = config.CONFIG
    base = Path(cfg.get("output_dir") or "./tput_smoke_output") / "runs"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = (cfg.get("run_name") or "").strip()
    parts = [p for p in (name, label, stamp) if p]
    session_dir = base / "_".join(parts)
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir


def run_one(
    wifi_mode: WifiMode,
    tput_type: TputType,
    *,
    session_dir: Path,
    use_sniffer: bool,
    use_peer_wifi: bool,
    flash_nwp: bool,
) -> int:
    prefix = "sta" if wifi_mode == "sta" else "ap"
    type_dir = session_dir / f"{prefix}_{tput_type}"
    type_dir.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(
        tput_type=tput_type,
        cfg=dict(config.CONFIG),
        session_dir=session_dir,
        type_dir=type_dir,
        use_sniffer=use_sniffer,
        use_peer_wifi=use_peer_wifi and wifi_mode == "ap",
        flash_nwp=flash_nwp,
        wifi_mode=wifi_mode,
    )
    run_stage_plan(ctx, dry_handlers())
    summary = {
        "mode": wifi_mode.upper(),
        "dry_run": True,
        "type": ctx.label,
        "ok": not ctx.abort,
        "stage_plan": stage_plan(
            tput_type,
            use_sniffer=use_sniffer,
            use_peer_wifi=ctx.use_peer_wifi,
            wifi_mode=wifi_mode,
        ),
        "stages": [
            {
                "stage": r.stage,
                "ok": r.ok,
                "skipped": r.skipped,
                "message": r.message,
            }
            for r in ctx.results
        ],
        "session_dir": str(session_dir.resolve()),
        "type_dir": str(type_dir.resolve()),
    }
    (type_dir / "run_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return 0 if not ctx.abort else 2


def run_types(
    wifi_mode: WifiMode,
    types: Sequence[TputType],
    *,
    use_sniffer: bool,
    use_peer_wifi: bool,
    session_label: str,
) -> int:
    session_dir = make_session_dir(session_label)
    console.plain(f"=== DRY {wifi_mode.upper()} {session_label} ===")
    console.plain(f"Session: {session_dir.resolve()}")
    results: list[tuple[str, str]] = []
    ran = 0
    worst = 0
    for tput_type in types:
        key, path = lookup_app_out(tput_type)
        if path is None:
            raw = (config.CONFIG.get(key) or "").strip() or "(empty)"
            console.stage_skip(f"{tput_type.upper()}: .out not present ({key}={raw})")
            results.append((tput_type, "skipped_missing_out"))
            continue
        console.stage_ok(f"{tput_type.upper()}: found {path}")
        ran += 1
        rc = run_one(
            wifi_mode,
            tput_type,
            session_dir=session_dir,
            use_sniffer=use_sniffer,
            use_peer_wifi=use_peer_wifi,
            flash_nwp=(ran == 1),
        )
        results.append((tput_type, "ok" if rc == 0 else f"fail rc={rc}"))
        if rc:
            worst = rc if worst == 0 else worst
    session_summary = {
        "dry_run": True,
        "mode": wifi_mode.upper(),
        "session": session_label,
        "results": {n: s for n, s in results},
        "session_dir": str(session_dir.resolve()),
        "ok": ran > 0 and worst == 0,
    }
    path = session_dir / "session_summary.json"
    path.write_text(json.dumps(session_summary, indent=2), encoding="utf-8")
    console.plain(f"Session summary: {path}")
    return 2 if ran == 0 else worst


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Dry-run SoftAP / STA throughput UX")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ap", action="store_true")
    mode.add_argument("--sta", action="store_true")

    sel = p.add_mutually_exclusive_group(required=True)
    sel.add_argument("--udp-tx", action="store_true")
    sel.add_argument("--udp-rx", action="store_true")
    sel.add_argument("--tcp-tx", action="store_true")
    sel.add_argument("--tcp-rx", action="store_true")
    sel.add_argument("--sanity", action="store_true")
    sel.add_argument("--suite", action="store_true")

    p.add_argument("--no-sniffer", action="store_true")
    p.add_argument("--no-peer-wifi", action="store_true")
    p.add_argument("--quiet", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    wifi_mode: WifiMode = "sta" if args.sta else "ap"
    config.select_mode(wifi_mode)

    verbosity = "quiet" if args.quiet else str(config.CONFIG.get("console_verbosity") or "medium")
    console.configure(verbosity=verbosity)
    use_sniffer = not args.no_sniffer
    use_peer_wifi = (not args.no_peer_wifi) and wifi_mode == "ap"
    prefix = "sta" if wifi_mode == "sta" else "ap"

    if args.sanity:
        return run_types(
            wifi_mode,
            SANITY_TPUT_TYPES,
            use_sniffer=use_sniffer,
            use_peer_wifi=use_peer_wifi,
            session_label=f"{prefix}_sanity_dry",
        )
    if args.suite:
        return run_types(
            wifi_mode,
            ALL_TPUT_TYPES,
            use_sniffer=use_sniffer,
            use_peer_wifi=use_peer_wifi,
            session_label=f"{prefix}_tput_dry",
        )

    if args.udp_tx:
        t: TputType = "udp_tx"
    elif args.udp_rx:
        t = "udp_rx"
    elif args.tcp_tx:
        t = "tcp_tx"
    else:
        t = "tcp_rx"

    session_dir = make_session_dir(f"{prefix}_{t}_dry")
    console.plain(f"Session: {session_dir.resolve()}")
    return run_one(
        wifi_mode,
        t,
        session_dir=session_dir,
        use_sniffer=use_sniffer,
        use_peer_wifi=use_peer_wifi,
        flash_nwp=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
