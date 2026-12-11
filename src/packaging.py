"""Session dirs, log finalize, tar, failure diagnosis."""
from __future__ import annotations

import shutil
import tarfile
from datetime import datetime
from pathlib import Path

import config

from src import logutil as smoke
from src.markers import ApTputState
from src.iperf_cmds import is_rx_type

def make_session_dir(label: str = "ap_tput") -> Path:
    """One folder per lab session: output_dir/runs/<name>_<label>_<timestamp>/"""
    cfg = config.CONFIG
    base = Path(cfg.get("output_dir") or "./tput_smoke_output") / "runs"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = (cfg.get("run_name") or "").strip()
    parts = [p for p in (name, label, stamp) if p]
    session_dir = base / "_".join(parts)
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir


def type_artifact_dir(
    session_dir: Path,
    tput_type: str,
    *,
    wifi_mode: str = "ap",
) -> Path:
    """Per-type subfolder inside the session (ap_udp_tx, sta_udp_rx, ...)."""
    prefix = "sta" if str(wifi_mode).lower() == "sta" else "ap"
    out_dir = session_dir / f"{prefix}_{tput_type}"
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def finalize_local_logs(out_dir: Path, *, tput_type: str, rtt_src: Path) -> dict[str, str]:
    """
    Normalize names for packaging:
      application_rtt.log  — DUT / Commander RTT
      iperf_linux.log      — remote iperf client or server
      sniffer_capture.pcap — air capture (if present)
      flash_app.log / flash_nwp.log — Commander flash (if --flash)
      run_summary.json
    """
    paths: dict[str, str] = {}
    app_log = out_dir / "application_rtt.log"
    if rtt_src.exists():
        shutil.copy2(rtt_src, app_log)
        paths["application_rtt"] = str(app_log)
        smoke.log_ok(f"Application RTT log: {app_log.name}")
    else:
        smoke.log_warn(f"RTT log missing: {rtt_src}")

    iperf = out_dir / "iperf_linux.log"
    if not iperf.exists():
        for alt in ("iperf.log", "iperf_server.log"):
            cand = out_dir / alt
            if cand.exists() and cand.stat().st_size:
                shutil.copy2(cand, iperf)
                break
    if iperf.exists():
        paths["iperf_linux"] = str(iperf)
        smoke.log_ok(f"Linux iperf log: {iperf.name} ({iperf.stat().st_size} bytes)")
    else:
        smoke.log_warn("Linux iperf log missing")

    pcap = out_dir / "sniffer_capture.pcap"
    if pcap.exists() and pcap.stat().st_size:
        paths["sniffer_pcap"] = str(pcap)
        smoke.log_ok(f"Sniffer pcap: {pcap.name} ({pcap.stat().st_size} bytes)")
    else:
        smoke.log_warn("Sniffer pcap missing or empty (ok if --no-sniffer)")

    for name in ("flash_app.log", "flash_nwp.log"):
        p = out_dir / name
        if p.exists() and p.stat().st_size:
            paths[name.replace(".log", "")] = str(p)

    return paths


def diagnose_run_failure(
    *,
    do_flash: bool,
    state: ApTputState,
    rtt_log: Path,
    summary_ok: bool,
) -> str | None:
    """Human-readable failure_reason for run_summary.json (None if ok)."""
    if summary_ok:
        return None

    rtt_text = ""
    if rtt_log.exists():
        try:
            rtt_text = rtt_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            rtt_text = ""
    rtt_size = rtt_log.stat().st_size if rtt_log.exists() else 0
    low = rtt_text.lower()

    if "control block could not be found" in low or "rtt control block" in low:
        return (
            "RTT control block not found — chip image likely does not match "
            f"this .out's _SEGGER_RTT. Re-run with --flash for {state.label}."
        )
    if rtt_size < 200 and not state.cfg and not state.ap_started and not state.tput_started:
        if not do_flash:
            return (
                "RTT almost empty and --flash was NOT used. Chip may still be "
                "running a different .out (wrong RTT address). Re-run with --flash."
            )
        return (
            "RTT almost empty after flash — check flash_app.log and probe lock; "
            "Commander may have failed to attach RTT."
        )
    if state.ap_started and is_rx_type(state.tput_type) and not state.listening:
        return "AP started but never saw Listening / RX start — iperf client not started"
    if is_rx_type(state.tput_type) and not state.listening and not state.tput_started:
        return "RX run never saw Listening / throughput start — iperf client not started"
    if state.listening and is_rx_type(state.tput_type) and not state.mbps:
        return "Listening seen but no throughput result — check iperf_linux.log / peer connectivity"
    if state.tput_started and not state.mbps:
        return "Throughput start seen but no Mbps result line"
    return "Throughput markers missing — see application_rtt.log and run_summary flags"


def tar_run_folder(out_dir: Path) -> Path:
    """Create runs/<folder>.tar.gz beside the run folder."""
    tar_path = out_dir.parent / f"{out_dir.name}.tar.gz"
    smoke.log_step("P", f"Package run artifacts → {tar_path.name}")
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(out_dir, arcname=out_dir.name)
    smoke.log_ok(f"Tarball: {tar_path.resolve()} ({tar_path.stat().st_size} bytes)")
    return tar_path
