"""Live AP SoftAP throughput orchestration (ported from tput_run.py)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import config
from src import console
from src import jlink
from src import logutil as smoke
from src.app_select import lookup_app_out, select_app_out
from src.iperf_cmds import (
    format_iperf_cmd,
    iperf_client_template,
    iperf_server_template,
    is_rx_type,
    is_tx_type,
)
from src.markers import ApTputState
from src.packaging import (
    diagnose_run_failure,
    finalize_local_logs,
    make_session_dir,
    tar_run_folder,
    type_artifact_dir,
)
from src.peer_wifi import peer_wifi_connect_once
from src.remote_iperf import RemoteIperf
from src.remote_sniffer import RemoteSniffer
from src.types import ALL_TPUT_TYPES

TPUT_TYPES = ALL_TPUT_TYPES

def run_ap_combo(
    tput_type: str,
    *,
    do_flash: bool,
    flash_nwp: bool,
    use_sniffer: bool,
    peer_wifi: bool,
    session_dir: Path,
) -> int:
    if tput_type not in TPUT_TYPES:
        smoke.log_fail(f"Unknown tput type: {tput_type}")
        return 2

    cfg = config.CONFIG
    select_app_out(tput_type)
    out_dir = type_artifact_dir(session_dir, tput_type)

    smoke.log(f"=== AP {tput_type.upper()} run ===")
    smoke.log_info(f"Artifacts: {out_dir.resolve()}")

    state = ApTputState(tput_type)
    iperf = RemoteIperf()
    sniffer = RemoteSniffer()
    summary: dict = {
        "mode": "AP",
        "type": tput_type.upper(),
        "ok": False,
        "do_flash": do_flash,
        "flash_nwp": bool(do_flash and flash_nwp),
        "use_sniffer": use_sniffer,
        "peer_wifi": peer_wifi,
        "app_out": config.CONFIG.get("app_out"),
    }
    iperf_started = False
    log_path = out_dir / f"rtt_capture_ap_{tput_type}.log"
    flash_app_log = out_dir / "flash_app.log"
    flash_nwp_log = out_dir / "flash_nwp.log"

    port = int(cfg.get("iperf_port") or 5005)
    duration = int(cfg.get("iperf_duration_sec") or 30)
    dut_ip = str(cfg.get("dut_ap_ip") or "192.168.10.10")
    rate = str(cfg.get("iperf_udp_client_rate") or "100M")
    fmt_kw = dict(port=port, dut_ip=dut_ip, duration=duration, rate=rate)

    try:
        jlink.step_environment(out_dir)
        commander = jlink.resolve_commander()
        jlink.step_commander_version(commander)

        # Stage F: flash only. DUT stays halted so sniffer can arm before bring-up.
        if do_flash:
            jlink.flash_application(commander, log_path=flash_app_log)
            summary["flash_app_log"] = str(flash_app_log)
            if flash_nwp:
                jlink.flash_nwp_firmware(commander, log_path=flash_nwp_log)
                summary["flash_nwp_log"] = str(flash_nwp_log)
            else:
                smoke.log_info("NWP flash skipped (already programmed this --all / session)")
            jlink.PRELIM_FACTS["last_flash_ok"] = True
            summary["flash_ok"] = True
        else:
            smoke.log_info("Application flash skipped")
            summary["flash_ok"] = False
            summary["flash_note"] = "skipped (--flash not set)"

        # Stage S: sniffer + TX iperf while DUT is still halted (or still on old image).
        if use_sniffer:
            chan = str(cfg.get("wifi_channel") or cfg.get("sniffer_channel") or "").strip()
            if not chan:
                raise SystemExit("[FAIL] wifi_channel empty")
            sniffer.start(chan)
        else:
            smoke.log_info("Sniffer skipped (--no-sniffer)")

        # TX: Linux is iperf server (UDP: -u; TCP: plain TCP)
        if is_tx_type(tput_type):
            cmd = format_iperf_cmd(iperf_server_template(tput_type), **fmt_kw)
            console.stage_start("Starting Linux iperf server")
            console.plain(f"Host: {cfg.get('iperf_host')} · peer IP: {cfg.get('peer_server_ip')}")
            console.detail(f"Command: {cmd}")
            iperf.start(out_dir, cmd, role="server")
            iperf_started = True

        # Stage T: RTT connect resets the DUT (boot prints + tput).
        # After SoftAP is up: nmcli connection up (saved static profile).
        # RX: start iperf client on Listening marker.
        def peer_wifi_watch() -> None:
            if not peer_wifi:
                smoke.log_info("Peer Wi-Fi connect skipped")
                return
            if not bool(cfg.get("peer_wifi_connect", True)):
                smoke.log_info("Peer Wi-Fi connect disabled in CONFIG")
                return
            timeout = int(cfg.get("run_timeout_seconds") or 180)
            if not state.ap_ready.wait(timeout=timeout):
                smoke.log_warn("Timed out waiting for 'AP started' — no peer Wi-Fi connect")
                summary["peer_wifi"] = {"ok": False, "error": "ap_started_timeout"}
                return
            # Small settle so SoftAP beacons are on air before associate
            time.sleep(2)
            try:
                summary["peer_wifi"] = peer_wifi_connect_once(out_dir)
            except Exception as exc:
                smoke.log_warn(f"Peer Wi-Fi connect failed: {exc}")
                summary["peer_wifi"] = {"ok": False, "error": str(exc)}

        def iperf_rx_watch() -> None:
            nonlocal iperf_started
            if not is_rx_type(tput_type):
                return
            timeout = int(cfg.get("run_timeout_seconds") or 180)
            if not state.iperf_client_go.wait(timeout=timeout):
                smoke.log_warn(
                    f"Timed out waiting for DUT Listening / {tput_type.upper()} start "
                    "— no iperf client"
                )
                return
            # Prefer IP from TPUT|CFG if present
            ip = (state.cfg.get("ip") or dut_ip).strip()
            cmd = format_iperf_cmd(
                iperf_client_template(tput_type),
                port=port,
                dut_ip=ip,
                duration=duration,
                rate=rate,
            )
            try:
                console.plain(f"Starting Linux iperf client → {ip}")
                console.detail(f"Command: {cmd}")
                iperf.start(out_dir, cmd, role="client")
                iperf_started = True
                state.tput_busy.set()
            except Exception as exc:
                smoke.log_warn(f"iperf client start failed: {exc}")

        wifi_watcher = threading.Thread(target=peer_wifi_watch, daemon=True)
        watcher = threading.Thread(target=iperf_rx_watch, daemon=True)
        wifi_watcher.start()
        watcher.start()

        timeout = int(cfg.get("run_timeout_seconds") or 180)
        console.stage_start(
            f"Reset + RTT capture (milestones only; full log → {log_path.name})"
        )
        idle = max(timeout, 60)
        rtt_block = jlink.resolve_rtt_blockaddress()
        summary["rtt_blockaddress"] = rtt_block

        # Parallel progress: DUT throughput + Linux iperf (raw streams stay in files)
        prog_stop = threading.Event()

        def _progress() -> None:
            # Wait until transfer looks busy, then spin until tput done
            state.tput_busy.wait(timeout=timeout)
            if state.done.is_set():
                return
            role = "server" if is_tx_type(tput_type) else "client"
            console.progress_until(
                prog_stop,
                ["Throughput running", f"Linux iperf {role} running"],
            )

        prog_thread = threading.Thread(target=_progress, daemon=True)
        prog_thread.start()
        if is_tx_type(tput_type) and iperf_started:
            state.tput_busy.set()

        try:
            rc = jlink.run_console_with_timeout(
                jlink._rtt_cmd(commander, idle_timeout=idle, noreset=False),
                log_path=log_path,
                seconds=timeout,
                on_line=state.on_line,
                stop_event=state.done,
                echo=None,
            )
        finally:
            prog_stop.set()
            state.done.set()
            prog_thread.join(timeout=1.0)

        smoke.log_info(f"RTT commander exit≈{rc}")
        wifi_watcher.join(timeout=5)
        watcher.join(timeout=5)

        cfg_chan = (state.cfg.get("chan") or "").strip()
        used_chan = str(cfg.get("wifi_channel") or cfg.get("sniffer_channel") or "").strip()
        if cfg_chan and cfg_chan.upper() != "NA" and used_chan and cfg_chan != used_chan:
            smoke.log_warn(
                f"TPUT|CFG CHAN={cfg_chan} != CONFIG wifi_channel={used_chan}"
            )

        ok = bool(state.mbps or state.tput_completed)
        failure_reason = diagnose_run_failure(
            do_flash=do_flash,
            state=state,
            rtt_log=log_path,
            summary_ok=ok,
        )
        summary.update(
            {
                "cfg": state.cfg,
                "ap_started": state.ap_started,
                "client_connected": state.client_connected,
                "listening": state.listening,
                "tput_started": state.tput_started,
                "tput_finished": state.tput_finished,
                "tput_completed": state.tput_completed,
                "mbps": state.mbps,
                "duration_sec": state.duration_sec,
                "rtt_log": str(log_path),
                "rtt_log_bytes": log_path.stat().st_size if log_path.exists() else 0,
                "ok": ok,
                "failure_reason": failure_reason,
            }
        )
        if summary["ok"]:
            # Mbps already highlighted via console.throughput_result in markers
            console.stage_ok(
                f"AP {tput_type.upper()} finished: {state.mbps} Mbps "
                f"({state.duration_sec}s)"
            )
        else:
            smoke.log_warn(failure_reason or "Did not see throughput result markers")

        if iperf_started or iperf.client is not None or iperf.channel is not None:
            try:
                iperf.stop(out_dir)
                iperf_started = False
            except Exception as exc:
                smoke.log_warn(f"iperf stop: {exc}")
        try:
            sniffer.stop(out_dir)
        except Exception as exc:
            smoke.log_warn(f"Sniffer stop: {exc}")

    except SystemExit as exc:
        # Keep artifacts even when flash/probe aborts mid-run
        summary["ok"] = False
        summary["flash_ok"] = summary.get("flash_ok")
        summary["failure_reason"] = (
            summary.get("failure_reason")
            or f"aborted during run: {exc}"
        )
        if flash_app_log.exists():
            summary["flash_app_log"] = str(flash_app_log)
        if flash_nwp_log.exists():
            summary["flash_nwp_log"] = str(flash_nwp_log)
        smoke.log_warn(str(summary["failure_reason"]))
        abort_code = int(exc.code) if isinstance(exc.code, int) else 2
        # fall through to finally + packaging
        summary["_abort_code"] = abort_code
    except Exception as exc:
        summary["ok"] = False
        summary["failure_reason"] = f"exception: {exc}"
        smoke.log_warn(str(summary["failure_reason"]))
        summary["_abort_code"] = 2
    finally:
        try:
            if iperf.client is not None or iperf.channel is not None:
                iperf.stop(out_dir)
        except Exception as exc:
            smoke.log_warn(f"iperf stop (finally): {exc}")
        try:
            if sniffer.started or sniffer.client is not None:
                sniffer.stop(out_dir)
        except Exception as exc:
            smoke.log_warn(f"Sniffer stop (finally): {exc}")

    # Normalize names + per-type summary (tarball is created once per session)
    smoke.log_step("PKG", f"Collect logs for AP {tput_type.upper()}")
    artifact_paths = finalize_local_logs(out_dir, tput_type=tput_type, rtt_src=log_path)
    summary["artifacts"] = artifact_paths
    summary["type_dir"] = str(out_dir.resolve())
    summary["session_dir"] = str(session_dir.resolve())
    summary_path = out_dir / "run_summary.json"
    abort_code = summary.pop("_abort_code", None)
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    smoke.log_ok(f"Type summary: {summary_path}")
    if abort_code is not None:
        return int(abort_code)
    return 0 if summary.get("ok") else 2


def run_all(*, use_sniffer: bool, peer_wifi: bool) -> int:
    """Run ALL_TPUT_TYPES into one session folder; one tar at the end."""
    session_dir = make_session_dir("ap_tput")
    smoke.log(f"=== --all ({', '.join(t.upper() for t in ALL_TPUT_TYPES)}) ===")
    smoke.log_info(f"Session folder: {session_dir.resolve()}")
    smoke.log_info(
        "--all: flash app each type; NWP only on the first type that runs; "
        "sniffer starts after flash, before RTT reset; one tar for the session"
    )
    results: list[tuple[str, str]] = []
    ran = 0
    worst = 0

    for tput_type in ALL_TPUT_TYPES:
        key, path = lookup_app_out(tput_type)
        if path is None:
            raw = (config.CONFIG.get(key) or "").strip() or "(empty CONFIG path)"
            smoke.log_warn(
                f"Skip AP {tput_type.upper()}: .out is not present ({key}={raw})"
            )
            results.append((tput_type, "skipped_missing_out"))
            continue

        smoke.log_ok(f"AP {tput_type.upper()}: found {path}")
        ran += 1
        try:
            rc = run_ap_combo(
                tput_type,
                do_flash=True,
                flash_nwp=(ran == 1),
                use_sniffer=use_sniffer,
                peer_wifi=peer_wifi,
                session_dir=session_dir,
            )
        except SystemExit as exc:
            smoke.log_warn(f"AP {tput_type.upper()} aborted: {exc}")
            rc = int(exc.code) if isinstance(exc.code, int) else 2
        except Exception as exc:
            smoke.log_warn(f"AP {tput_type.upper()} failed: {exc}")
            rc = 2
        results.append((tput_type, "ok" if rc == 0 else f"fail rc={rc}"))
        if rc:
            worst = rc if worst == 0 else worst

    session_summary = {
        "mode": "AP",
        "session": "all",
        "types": ALL_TPUT_TYPES,
        "results": {name: status for name, status in results},
        "session_dir": str(session_dir.resolve()),
        "ok": ran > 0 and worst == 0,
    }
    summary_path = session_dir / "session_summary.json"
    summary_path.write_text(json.dumps(session_summary, indent=2), encoding="utf-8")

    smoke.log("=== --all summary ===")
    for name, status in results:
        smoke.log_info(f"  {name.upper()}: {status}")

    if ran == 0:
        smoke.log_fail("Nothing to run — no ALL_TPUT_TYPES .out files present")
        return 2

    try:
        tar_path = tar_run_folder(session_dir)
        session_summary["tarball"] = str(tar_path.resolve())
        summary_path.write_text(json.dumps(session_summary, indent=2), encoding="utf-8")
    except Exception as exc:
        smoke.log_warn(f"Session tar failed: {exc}")

    smoke.log_ok(f"Session folder: {session_dir.resolve()}")
    return worst
