#!/usr/bin/env python3
"""
Dry-run throughput UX rehearsal.
--------------------------------
Does NOT flash, capture, RTT-connect, or start iperf.
Uses tput_lab stage plans + DryBackend reachability checks.

Does not modify tput_run.py — lab live path stays as-is.

  python3 tput_run_dry.py --udp-tx
  python3 tput_run_dry.py --udp-rx --no-sniffer
  python3 tput_run_dry.py --all
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import tput_jlink_smoke as smoke

from tput_lab import console
from tput_lab.backend_dry import dry_handlers
from tput_lab.stages import run_stage_plan, stage_plan
from tput_lab.types import ALL_TPUT_TYPES, APP_OUT_KEYS, RunContext, TputType

# Overlay only — do not edit smoke.CONFIG in place for unrelated keys if avoidable.
DRY_CONFIG_OVERLAY = {
    "console_verbosity": "medium",  # "quiet" | "medium"
}


def merged_config() -> dict:
    cfg = dict(smoke.CONFIG)
    cfg.update(DRY_CONFIG_OVERLAY)
    return cfg


def make_session_dir(label: str = "ap_tput_dry") -> Path:
    cfg = merged_config()
    base = Path(cfg.get("output_dir") or "./tput_smoke_output") / "runs"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = (cfg.get("run_name") or "").strip()
    parts = [p for p in (name, label, stamp) if p]
    session_dir = base / "_".join(parts)
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir


def lookup_app_out(cfg: dict, tput_type: TputType) -> tuple[str, Path | None]:
    key = APP_OUT_KEYS[tput_type]
    raw = (cfg.get(key) or "").strip()
    if not raw:
        return key, None
    p = Path(raw)
    return key, p if p.exists() else None


def run_one(
    tput_type: TputType,
    *,
    session_dir: Path,
    use_sniffer: bool,
    use_peer_wifi: bool,
    flash_nwp: bool,
) -> int:
    cfg = merged_config()
    type_dir = session_dir / f"ap_{tput_type}"
    type_dir.mkdir(parents=True, exist_ok=True)

    ctx = RunContext(
        tput_type=tput_type,
        cfg=cfg,
        session_dir=session_dir,
        type_dir=type_dir,
        use_sniffer=use_sniffer,
        use_peer_wifi=use_peer_wifi,
        flash_nwp=flash_nwp,
    )
    run_stage_plan(ctx, dry_handlers())

    # Refresh type summary with final result list (includes last stage)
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
    (type_dir / "run_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return 0 if not ctx.abort else 2


def run_all(*, use_sniffer: bool, use_peer_wifi: bool) -> int:
    session_dir = make_session_dir("ap_tput_dry")
    console.plain(f"=== DRY --all ===")
    console.plain(f"Session: {session_dir.resolve()}")
    cfg = merged_config()
    results: list[tuple[str, str]] = []
    ran = 0
    worst = 0

    for tput_type in ALL_TPUT_TYPES:
        key, path = lookup_app_out(cfg, tput_type)
        if path is None:
            raw = (cfg.get(key) or "").strip() or "(empty)"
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
        "types": list(ALL_TPUT_TYPES),
        "results": {n: s for n, s in results},
        "session_dir": str(session_dir.resolve()),
        "ok": ran > 0 and worst == 0,
    }
    path = session_dir / "session_summary.json"
    path.write_text(json.dumps(session_summary, indent=2), encoding="utf-8")
    console.plain("=== DRY --all summary ===")
    for n, s in results:
        console.plain(f"  {n.upper()}: {s}")
    console.plain(f"Session summary: {path}")
    if ran == 0:
        console.stage_fail("Nothing to run — no .out files present")
        return 2
    return worst


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Dry-run AP throughput UX (no flash/iperf/RTT)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--udp-tx", action="store_true")
    g.add_argument("--udp-rx", action="store_true")
    g.add_argument("--tcp-tx", action="store_true")
    g.add_argument("--tcp-rx", action="store_true")
    g.add_argument("--all", action="store_true")
    p.add_argument("--no-sniffer", action="store_true")
    p.add_argument("--no-peer-wifi", action="store_true")
    p.add_argument(
        "--quiet",
        action="store_true",
        help="console_verbosity=quiet (stage lines only)",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    verbosity = "quiet" if args.quiet else DRY_CONFIG_OVERLAY.get("console_verbosity", "medium")
    console.configure(verbosity=str(verbosity))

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
