"""Live SoftAP / STA throughput orchestration."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Sequence

import config
from src import console
from src import jlink
from src import logutil as smoke
from src.app_select import lookup_app_out, select_app_out
from src.iperf_cmds import (
    dut_ip_from_cfg,
    format_iperf_cmd,
    iperf_client_template,
    iperf_format_kwargs,
    iperf_server_template,
    is_rx_type,
    is_tx_type,
    peer_ip_from_cfg,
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
from src.preflight import run_lab_preflight
from src.remote_iperf import RemoteIperf
from src.remote_sniffer import RemoteSniffer
from src.types import ALL_TPUT_TYPES, SANITY_TPUT_TYPES, TputType, WifiMode

TPUT_TYPES = ALL_TPUT_TYPES


def _mode_prefix(wifi_mode: WifiMode) -> str:
    return "sta" if wifi_mode == "sta" else "ap"


def run_ap_combo(
    tput_type: str,
    *,
    do_flash: bool,
    flash_nwp: bool,
    use_sniffer: bool,
    peer_wifi: bool,
    session_dir: Path,
    run_preflight: bool = True,
) -> int:
    """SoftAP live path (peer Wi-Fi associate after AP started)."""
    if tput_type not in TPUT_TYPES:
        smoke.log_fail(f"Unknown tput type: {tput_type}")
        return 2

    if run_preflight:
        run_lab_preflight(use_sniffer=use_sniffer)

    cfg = config.CONFIG
    select_app_out(tput_type)
    out_dir = type_artifact_dir(session_dir, tput_type, wifi_mode="ap")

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

    fmt_kw = iperf_format_kwargs(tput_type)
    dut_ip = str(fmt_kw["dut_ip"])

    try:
        jlink.step_environment(out_dir)
        commander = jlink.resolve_commander()
        jlink.step_commander_version(commander)

        if do_flash:
            jlink.flash_application(commander, log_path=flash_app_log)
            summary["flash_app_log"] = str(flash_app_log)
            if flash_nwp:
                jlink.flash_nwp_firmware(commander, log_path=flash_nwp_log)
                summary["flash_nwp_log"] = str(flash_nwp_log)
            else:
                smoke.log_info("NWP flash skipped (already programmed this --suite / session)")
            jlink.PRELIM_FACTS["last_flash_ok"] = True
            summary["flash_ok"] = True
        else:
            smoke.log_info("Application flash skipped")
            summary["flash_ok"] = False
            summary["flash_note"] = "skipped (--flash not set)"

        if use_sniffer:
            chan = str(cfg.get("wifi_channel") or cfg.get("sniffer_channel") or "").strip()
            if not chan:
                raise SystemExit("[FAIL] wifi_channel empty")
            sniffer.start(chan)
        else:
            smoke.log_info("Sniffer skipped (--no-sniffer)")

        if is_tx_type(tput_type):
            cmd = format_iperf_cmd(iperf_server_template(tput_type), **fmt_kw)
            console.stage_start("Starting Linux iperf server")
            console.plain(
                f"Host: {cfg.get('iperf_host')} · peer IP: {peer_ip_from_cfg(cfg)}"
            )
            console.detail(f"Command: {cmd}")
            iperf.start(out_dir, cmd, role="server")
            iperf_started = True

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
            ip = (state.cfg.get("ip") or dut_ip).strip()
            rx_kw = iperf_format_kwargs(tput_type, dut_ip_override=ip)
            cmd = format_iperf_cmd(iperf_client_template(tput_type), **rx_kw)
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

        prog_stop = threading.Event()

        def _progress() -> None:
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
        summary["ok"] = False
        summary["flash_ok"] = summary.get("flash_ok")
        summary["failure_reason"] = (
            summary.get("failure_reason") or f"aborted during run: {exc}"
        )
        if flash_app_log.exists():
            summary["flash_app_log"] = str(flash_app_log)
        if flash_nwp_log.exists():
            summary["flash_nwp_log"] = str(flash_nwp_log)
        smoke.log_warn(str(summary["failure_reason"]))
        abort_code = int(exc.code) if isinstance(exc.code, int) else 2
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


def run_sta_combo(
    tput_type: str,
    *,
    do_flash: bool,
    flash_nwp: bool,
    use_sniffer: bool,
    session_dir: Path,
    run_preflight: bool = True,
) -> int:
    """
    STA live path: no peer Wi-Fi nmcli.
    TX: Linux iperf server before RTT reset.
    RX: Linux iperf client after Listening / tput start → dut_ip:dut_port.
    """
    if tput_type not in TPUT_TYPES:
        smoke.log_fail(f"Unknown tput type: {tput_type}")
        return 2

    if run_preflight:
        run_lab_preflight(use_sniffer=use_sniffer)

    cfg = config.CONFIG
    select_app_out(tput_type)
    out_dir = type_artifact_dir(session_dir, tput_type, wifi_mode="sta")

    smoke.log(f"=== STA {tput_type.upper()} run ===")
    smoke.log_info(f"Artifacts: {out_dir.resolve()}")
    smoke.log_info(
        f"DUT IP={dut_ip_from_cfg(cfg)} · server IP={peer_ip_from_cfg(cfg)} "
        f"· dut_port={cfg.get('dut_port')} · server_port={cfg.get('server_port')}"
    )

    state = ApTputState(tput_type)
    iperf = RemoteIperf()
    sniffer = RemoteSniffer()
    summary: dict = {
        "mode": "STA",
        "type": tput_type.upper(),
        "ok": False,
        "do_flash": do_flash,
        "flash_nwp": bool(do_flash and flash_nwp),
        "use_sniffer": use_sniffer,
        "peer_wifi": False,
        "app_out": config.CONFIG.get("app_out"),
        "dut_ip": dut_ip_from_cfg(cfg),
        "server_ip": peer_ip_from_cfg(cfg),
        "dut_port": cfg.get("dut_port"),
        "server_port": cfg.get("server_port"),
    }
    iperf_started = False
    log_path = out_dir / f"rtt_capture_sta_{tput_type}.log"
    flash_app_log = out_dir / "flash_app.log"
    flash_nwp_log = out_dir / "flash_nwp.log"

    fmt_kw = iperf_format_kwargs(tput_type)
    dut_ip = str(fmt_kw["dut_ip"])

    try:
        jlink.step_environment(out_dir)
        commander = jlink.resolve_commander()
        jlink.step_commander_version(commander)

        if do_flash:
            jlink.flash_application(commander, log_path=flash_app_log)
            summary["flash_app_log"] = str(flash_app_log)
            if flash_nwp:
                jlink.flash_nwp_firmware(commander, log_path=flash_nwp_log)
                summary["flash_nwp_log"] = str(flash_nwp_log)
            else:
                smoke.log_info("NWP flash skipped (already programmed this --suite / session)")
            jlink.PRELIM_FACTS["last_flash_ok"] = True
            summary["flash_ok"] = True
        else:
            smoke.log_info("Application flash skipped")
            summary["flash_ok"] = False
            summary["flash_note"] = "skipped (--flash not set)"

        if use_sniffer:
            chan = str(cfg.get("wifi_channel") or cfg.get("sniffer_channel") or "").strip()
            if not chan:
                raise SystemExit("[FAIL] wifi_channel / sniffer_channel empty")
            sniffer.start(chan)
        else:
            smoke.log_info("Sniffer skipped (--no-sniffer)")

        # TX: arm Linux server before DUT reset (DUT connects to server_ip:server_port)
        if is_tx_type(tput_type):
            cmd = format_iperf_cmd(iperf_server_template(tput_type), **fmt_kw)
            console.stage_start("Starting Linux iperf server (STA TX)")
            console.plain(
                f"Host: {cfg.get('iperf_host')} · server IP: {peer_ip_from_cfg(cfg)} "
                f"· port: {fmt_kw['port']}"
            )
            console.detail(f"Command: {cmd}")
            iperf.start(out_dir, cmd, role="server")
            iperf_started = True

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
            ip = (state.cfg.get("ip") or dut_ip).strip()
            rx_kw = iperf_format_kwargs(tput_type, dut_ip_override=ip)
            cmd = format_iperf_cmd(iperf_client_template(tput_type), **rx_kw)
            try:
                console.plain(f"Starting Linux iperf client → {ip}:{rx_kw['port']}")
                console.detail(f"Command: {cmd}")
                iperf.start(out_dir, cmd, role="client")
                iperf_started = True
                state.tput_busy.set()
            except Exception as exc:
                smoke.log_warn(f"iperf client start failed: {exc}")

        watcher = threading.Thread(target=iperf_rx_watch, daemon=True)
        watcher.start()

        timeout = int(cfg.get("run_timeout_seconds") or 180)
        console.stage_start(
            f"Reset + RTT capture (milestones only; full log → {log_path.name})"
        )
        idle = max(timeout, 60)
        rtt_block = jlink.resolve_rtt_blockaddress()
        summary["rtt_blockaddress"] = rtt_block

        prog_stop = threading.Event()

        def _progress() -> None:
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
        watcher.join(timeout=5)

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
            console.stage_ok(
                f"STA {tput_type.upper()} finished: {state.mbps} Mbps "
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
        summary["ok"] = False
        summary["flash_ok"] = summary.get("flash_ok")
        summary["failure_reason"] = (
            summary.get("failure_reason") or f"aborted during run: {exc}"
        )
        if flash_app_log.exists():
            summary["flash_app_log"] = str(flash_app_log)
        if flash_nwp_log.exists():
            summary["flash_nwp_log"] = str(flash_nwp_log)
        smoke.log_warn(str(summary["failure_reason"]))
        abort_code = int(exc.code) if isinstance(exc.code, int) else 2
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

    smoke.log_step("PKG", f"Collect logs for STA {tput_type.upper()}")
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


def run_combo(
    wifi_mode: WifiMode,
    tput_type: str,
    *,
    do_flash: bool,
    flash_nwp: bool,
    use_sniffer: bool,
    peer_wifi: bool,
    session_dir: Path,
    run_preflight: bool = True,
) -> int:
    if wifi_mode == "sta":
        return run_sta_combo(
            tput_type,
            do_flash=do_flash,
            flash_nwp=flash_nwp,
            use_sniffer=use_sniffer,
            session_dir=session_dir,
            run_preflight=run_preflight,
        )
    return run_ap_combo(
        tput_type,
        do_flash=do_flash,
        flash_nwp=flash_nwp,
        use_sniffer=use_sniffer,
        peer_wifi=peer_wifi,
        session_dir=session_dir,
        run_preflight=run_preflight,
    )


def _load_type_run_summary(
    session_dir: Path, wifi_mode: WifiMode, tput_type: str
) -> dict:
    """Read per-type run_summary.json written by run_*_combo (may be missing)."""
    type_dir = type_artifact_dir(session_dir, tput_type, wifi_mode=wifi_mode)
    path = type_dir / "run_summary.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _suite_result_entry(
    tput_type: str,
    *,
    rc: int | None = None,
    skipped: str | None = None,
    run_summary: dict | None = None,
) -> dict:
    """One suite results[] row with throughput fields when available."""
    if skipped:
        return {
            "ok": False,
            "status": skipped,
            "mbps": None,
            "duration_sec": None,
            "failure_reason": skipped,
        }
    summary = run_summary or {}
    mbps = summary.get("mbps")
    duration = summary.get("duration_sec")
    ok = bool(summary.get("ok")) if "ok" in summary else (rc == 0)
    if rc is not None and rc != 0:
        ok = False
    entry: dict = {
        "ok": ok,
        "status": "ok" if ok else "fail",
        "mbps": mbps,
        "duration_sec": duration,
        "failure_reason": summary.get("failure_reason"),
    }
    if rc is not None and rc != 0 and not entry["failure_reason"]:
        entry["failure_reason"] = f"fail rc={rc}"
    return entry


def _format_suite_result_line(tput_type: str, entry: dict) -> str:
    label = tput_type.upper()
    mbps = entry.get("mbps")
    duration = entry.get("duration_sec")
    if entry.get("status") == "skipped_missing_out":
        return f"{label}: skipped (missing .out)"
    if mbps is not None:
        dur = f" ({duration}s)" if duration is not None else ""
        tag = "OK" if entry.get("ok") else "FAIL"
        return f"{label}: {mbps} Mbps{dur}  {tag}"
    if entry.get("ok"):
        return f"{label}: OK (no Mbps marker)"
    reason = entry.get("failure_reason") or entry.get("status") or "fail"
    return f"{label}: FAIL — {reason}"


def run_suite(
    wifi_mode: WifiMode,
    types: Sequence[TputType],
    *,
    use_sniffer: bool,
    peer_wifi: bool,
    do_flash: bool = True,
    session_label: str | None = None,
) -> int:
    """
    Run multiple types in one session.
    Lab preflight once; NWP flash only on the first type that runs.
    Final session_summary.json includes per-type mbps / duration.
    """
    prefix = _mode_prefix(wifi_mode)
    label = session_label or f"{prefix}_tput"
    session_dir = make_session_dir(label)
    type_names = ", ".join(t.upper() for t in types)
    smoke.log(f"=== {wifi_mode.upper()} suite ({type_names}) ===")
    smoke.log_info(f"Session folder: {session_dir.resolve()}")

    # Single preflight for the whole suite
    run_lab_preflight(use_sniffer=use_sniffer)

    results: dict[str, dict] = {}
    ran = 0
    worst = 0

    for tput_type in types:
        key, path = lookup_app_out(tput_type)
        if path is None:
            raw = (config.CONFIG.get(key) or "").strip() or "(empty CONFIG path)"
            smoke.log_warn(
                f"Skip {wifi_mode.upper()} {tput_type.upper()}: "
                f".out is not present ({key}={raw})"
            )
            results[tput_type] = _suite_result_entry(
                tput_type, skipped="skipped_missing_out"
            )
            continue

        smoke.log_ok(f"{wifi_mode.upper()} {tput_type.upper()}: found {path}")
        ran += 1
        try:
            rc = run_combo(
                wifi_mode,
                tput_type,
                do_flash=do_flash,
                flash_nwp=(ran == 1),
                use_sniffer=use_sniffer,
                peer_wifi=peer_wifi,
                session_dir=session_dir,
                run_preflight=False,
            )
        except SystemExit as exc:
            smoke.log_warn(f"{wifi_mode.upper()} {tput_type.upper()} aborted: {exc}")
            rc = int(exc.code) if isinstance(exc.code, int) else 2
        except Exception as exc:
            smoke.log_warn(f"{wifi_mode.upper()} {tput_type.upper()} failed: {exc}")
            rc = 2

        type_summary = _load_type_run_summary(session_dir, wifi_mode, tput_type)
        results[tput_type] = _suite_result_entry(
            tput_type, rc=rc, run_summary=type_summary
        )
        if rc:
            worst = rc if worst == 0 else worst

    session_summary = {
        "mode": wifi_mode.upper(),
        "session": label,
        "types": list(types),
        "results": results,
        "session_dir": str(session_dir.resolve()),
        "ok": ran > 0 and worst == 0,
    }
    summary_path = session_dir / "session_summary.json"
    summary_path.write_text(json.dumps(session_summary, indent=2), encoding="utf-8")

    smoke.log(f"=== {wifi_mode.upper()} suite summary ===")
    for name, entry in results.items():
        line = _format_suite_result_line(name, entry)
        if entry.get("ok") and entry.get("mbps") is not None:
            console.stage_ok(line)
        elif entry.get("ok"):
            smoke.log_info(f"  {line}")
        else:
            smoke.log_warn(f"  {line}")

    if ran == 0:
        smoke.log_fail("Nothing to run — no matching .out files present")
        return 2

    try:
        tar_path = tar_run_folder(session_dir)
        session_summary["tarball"] = str(tar_path.resolve())
        summary_path.write_text(json.dumps(session_summary, indent=2), encoding="utf-8")
    except Exception as exc:
        smoke.log_warn(f"Session tar failed: {exc}")

    smoke.log_ok(f"Session folder: {session_dir.resolve()}")
    return worst


def run_sanity(
    wifi_mode: WifiMode,
    *,
    use_sniffer: bool,
    peer_wifi: bool,
    do_flash: bool = True,
) -> int:
    """UDP/TCP × TX/RX for the selected mode."""
    return run_suite(
        wifi_mode,
        SANITY_TPUT_TYPES,
        use_sniffer=use_sniffer,
        peer_wifi=peer_wifi,
        do_flash=do_flash,
        session_label=f"{_mode_prefix(wifi_mode)}_sanity",
    )


def run_all(*, use_sniffer: bool, peer_wifi: bool) -> int:
    """Back-compat: SoftAP full suite (prefer run_suite(--ap --suite))."""
    return run_suite(
        "ap",
        ALL_TPUT_TYPES,
        use_sniffer=use_sniffer,
        peer_wifi=peer_wifi,
        do_flash=True,
        session_label="ap_tput",
    )
