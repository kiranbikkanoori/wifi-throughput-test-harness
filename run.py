#!/usr/bin/env python3
"""
Live SoftAP / STA throughput runner.

Edit config.py (COMMON / AP / STA). Examples:

  python3 run.py --ap --udp-tx --flash
  python3 run.py --sta --sanity --flash
  python3 run.py --ap --suite
  python3 run.py --sta --udp-rx --flash --no-sniffer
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
from src.live_runner import run_combo, run_sanity, run_suite
from src.packaging import make_session_dir, tar_run_folder
from src.types import ALL_TPUT_TYPES, TputType, WifiMode


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="SoftAP / STA throughput runner (live)",
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ap", action="store_true", help="SoftAP mode")
    mode.add_argument("--sta", action="store_true", help="Station mode")

    sel = p.add_mutually_exclusive_group(required=True)
    sel.add_argument("--udp-tx", action="store_true")
    sel.add_argument("--udp-rx", action="store_true")
    sel.add_argument("--tcp-tx", action="store_true")
    sel.add_argument("--tcp-rx", action="store_true")
    sel.add_argument(
        "--sanity",
        action="store_true",
        help="UDP/TCP TX + RX for the selected mode",
    )
    sel.add_argument(
        "--suite",
        action="store_true",
        help="All four types (UDP/TCP × TX/RX) for the selected mode",
    )

    p.add_argument("--flash", action="store_true")
    p.add_argument("--no-sniffer", action="store_true")
    p.add_argument(
        "--no-peer-wifi",
        action="store_true",
        help="AP mode only: skip nmcli peer associate (ignored for --sta)",
    )
    p.add_argument("--quiet", action="store_true")
    p.add_argument(
        "--stream-live",
        action="store_true",
        help="Also dump Commander/iperf/SSH bodies to the terminal (default: log files only)",
    )
    return p.parse_args()


def _wifi_mode(args: argparse.Namespace) -> WifiMode:
    return "sta" if args.sta else "ap"


def _tput_type(args: argparse.Namespace) -> TputType | None:
    if args.udp_tx:
        return "udp_tx"
    if args.udp_rx:
        return "udp_rx"
    if args.tcp_tx:
        return "tcp_tx"
    if args.tcp_rx:
        return "tcp_rx"
    return None


def main() -> int:
    args = parse_args()
    wifi_mode = _wifi_mode(args)
    config.select_mode(wifi_mode)

    verbosity = "quiet" if args.quiet else str(config.CONFIG.get("console_verbosity") or "medium")
    console.configure(verbosity=verbosity)
    if args.stream_live:
        config.CONFIG["console_stream_live"] = True

    peer_wifi = (not args.no_peer_wifi) and wifi_mode == "ap"
    use_sniffer = not args.no_sniffer
    prefix = "sta" if wifi_mode == "sta" else "ap"

    if args.sanity:
        # Sanity/suite always flash each type (NWP once), like former --all
        return run_sanity(
            wifi_mode,
            use_sniffer=use_sniffer,
            peer_wifi=peer_wifi,
            do_flash=True,
        )

    if args.suite:
        return run_suite(
            wifi_mode,
            ALL_TPUT_TYPES,
            use_sniffer=use_sniffer,
            peer_wifi=peer_wifi,
            do_flash=True,
            session_label=f"{prefix}_tput",
        )

    t = _tput_type(args)
    assert t is not None

    # Directed single-type: honor --flash; still run lab preflight once
    session_dir = make_session_dir(f"{prefix}_{t}")
    console.plain(f"Session folder: {session_dir.resolve()}")
    rc = run_combo(
        wifi_mode,
        t,
        do_flash=args.flash,
        flash_nwp=args.flash,
        use_sniffer=use_sniffer,
        peer_wifi=peer_wifi,
        session_dir=session_dir,
        run_preflight=True,
    )
    try:
        tar_run_folder(session_dir)
    except Exception as exc:
        console.plain(f"[WARN] Session tar failed: {exc}")
    console.stage_ok(f"Session folder: {session_dir.resolve()}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
