#!/usr/bin/env python3
"""
Dry-run UX rehearsal — reachability + timers only (no flash/iperf/RTT/tcpdump).

  cd wifi-throughput-test-harness
  python3 run_dry.py --udp-tx
  python3 run_dry.py --all --no-sniffer
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from src import console
from src.app_select import lookup_app_out
from src.backend_dry import dry_handlers
from src.stages import run_stage_plan, stage_plan
from src.types import ALL_TPUT_TYPES, RunContext, TputType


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
    tput_type: TputType,
    *,
    session_dir: Path,
    use_sniffer: bool,
    use_peer_wifi: bool,
    flash_nwp: bool,
) -> int:
    type_dir = session_dir / f"ap_{tput_type}"
    type_dir.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(
        tput_type=tput_type,
        cfg=dict(config.CONFIG),
        session_dir=session_dir,
        type_dir=type_dir,
        use_sniffer=use_sniffer,
        use_peer_wifi=use_peer_wifi,
        flash_nwp=flash_nwp,
    )
    run_stage_plan(ctx, dry_handlers())
    summary = {
        "mode": "AP",
        "dry_run": True,
        "type": ctx.label,
        "ok": not ctx.abort,
        "stage_plan": stage_plan(
            tput_type, use_sniffer=use_sniffer, use_peer_wifi=use_peer_wifi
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


def run_all(*, use_sniffer: bool, use_peer_wifi: bool) -> int:
    session_dir = make_session_dir("ap_tput_dry")
    console.plain("=== DRY --all ===")
    console.plain(f"Session: {session_dir.resolve()}")
    results: list[tuple[str, str]] = []
    ran = 0
    worst = 0
    for tput_type in ALL_TPUT_TYPES:
        key, path = lookup_app_out(tput_type)
        if path is None:
            raw = (config.CONFIG.get(key) or "").strip() or "(empty)"
            console.stage_skip(f"{tput_type.upper()}: .out not present ({key}={raw})")
            results.append((tput_type, "skipped_missing_out"))
            continue
        console.stage_ok(f"{tput_type.upper()}: found {path}")
        ran += 1
        rc = run_one(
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
        "session": "all",
        "results": {n: s for n, s in results},
        "session_dir": str(session_dir.resolve()),
        "ok": ran > 0 and worst == 0,
    }
    path = session_dir / "session_summary.json"
    path.write_text(json.dumps(session_summary, indent=2), encoding="utf-8")
    console.plain(f"Session summary: {path}")
    return 2 if ran == 0 else worst


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Dry-run AP throughput UX")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--udp-tx", action="store_true")
    g.add_argument("--udp-rx", action="store_true")
    g.add_argument("--tcp-tx", action="store_true")
    g.add_argument("--tcp-rx", action="store_true")
    g.add_argument("--all", action="store_true")
    p.add_argument("--no-sniffer", action="store_true")
    p.add_argument("--no-peer-wifi", action="store_true")
    p.add_argument("--quiet", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    verbosity = "quiet" if args.quiet else str(config.CONFIG.get("console_verbosity") or "medium")
    console.configure(verbosity=verbosity)
    use_sniffer = not args.no_sniffer
    use_peer_wifi = not args.no_peer_wifi
    if args.all:
        return run_all(use_sniffer=use_sniffer, use_peer_wifi=use_peer_wifi)
    if args.udp_tx:
        t: TputType = "udp_tx"
    elif args.udp_rx:
        t = "udp_rx"
    elif args.tcp_tx:
        t = "tcp_tx"
    else:
        t = "tcp_rx"
    session_dir = make_session_dir(f"ap_{t}_dry")
    console.plain(f"Session: {session_dir.resolve()}")
    return run_one(
        t,
        session_dir=session_dir,
        use_sniffer=use_sniffer,
        use_peer_wifi=use_peer_wifi,
        flash_nwp=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
