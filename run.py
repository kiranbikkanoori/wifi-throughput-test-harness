#!/usr/bin/env python3
"""
Live SoftAP throughput runner (packaged).

Edit config.py for paths/IPs. Fallback originals remain at repo root:
  tput_run.py / tput_jlink_smoke.py

  cd wifi-throughput-test-harness
  python3 run.py --udp-tx --flash
  python3 run.py --all
  python3 run.py --tcp-rx --flash --no-peer-wifi
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from src import console
from src.live_runner import run_all, run_ap_combo
from src.packaging import make_session_dir, tar_run_folder
from src.types import TputType


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="AP throughput runner (live)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--udp-tx", action="store_true")
    g.add_argument("--udp-rx", action="store_true")
    g.add_argument("--tcp-tx", action="store_true")
    g.add_argument("--tcp-rx", action="store_true")
    g.add_argument("--all", action="store_true")
    p.add_argument("--flash", action="store_true")
    p.add_argument("--no-sniffer", action="store_true")
    p.add_argument("--no-peer-wifi", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument(
        "--stream-live",
        action="store_true",
        help="Also dump Commander/iperf/SSH bodies to the terminal (default: log files only)",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    verbosity = "quiet" if args.quiet else str(config.CONFIG.get("console_verbosity") or "medium")
    console.configure(verbosity=verbosity)
    if args.stream_live:
        config.CONFIG["console_stream_live"] = True

    peer_wifi = not args.no_peer_wifi
    use_sniffer = not args.no_sniffer

    if args.all:
        return run_all(use_sniffer=use_sniffer, peer_wifi=peer_wifi)

    if args.udp_tx:
        t: TputType = "udp_tx"
    elif args.udp_rx:
        t = "udp_rx"
    elif args.tcp_tx:
        t = "tcp_tx"
    else:
        t = "tcp_rx"

    session_dir = make_session_dir(f"ap_{t}")
    console.plain(f"Session folder: {session_dir.resolve()}")
    rc = run_ap_combo(
        t,
        do_flash=args.flash,
        flash_nwp=args.flash,
        use_sniffer=use_sniffer,
        peer_wifi=peer_wifi,
        session_dir=session_dir,
    )
    try:
        tar_run_folder(session_dir)
    except Exception as exc:
        console.plain(f"[WARN] Session tar failed: {exc}")
    console.stage_ok(f"Session folder: {session_dir.resolve()}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
