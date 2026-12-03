#!/usr/bin/env python3
"""
Throughput automation - Phase 0 / prelim checks
-----------------------------------------------
Plain Python script (not an AI skill). Uses Simplicity Commander 1.24 only:
  - device / adapter probe (kit IP, VCOM supported, unique ID, ...)
  - flash / device reset
  - VCOM: commander vcom connect   (optional; keep for later)
  - RTT:  commander rtt connect    (same stream Ozone shows)

Default run is a PRELIM check: prove Commander, probe IP, and log path work.
Results are saved under output_dir for later automation (DUT IP scrape, etc.).

  python tput_jlink_smoke.py                      # prelim (probe + short RTT check)
  python tput_jlink_smoke.py --flash
  python tput_jlink_smoke.py --rtt                # timed RTT capture
  python tput_jlink_smoke.py --rtt-follow         # keep RTT open until Ctrl+C
  python tput_jlink_smoke.py --rtt-follow --reset-after-rtt
      # open RTT and let Commander reset on connect (catch boot prints)
  python tput_jlink_smoke.py --vcom               # VCOM (when enabled)
  python tput_jlink_smoke.py --all
  python tput_jlink_smoke.py --print-app-guide    # dump RTT print requirements for app agents
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

# =============================================================================
# APP RTT PRINT GUIDE (for firmware agents — keep minimal)
# =============================================================================
# Runner will parse these. Existing start/finish/Mbps prints stay as-is.
# Do NOT print passphrase/PSK. Do not spam loops.
#
# --- AP mode (ap_throughput app.c) ---
# After AP is up (near "AP started"), print ONCE:
#   TPUT|CFG MODE=AP TYPE=<UDP_TX|UDP_RX|TCP_TX|TCP_RX> SSID=<ap_ssid> CHAN=<n> SEC=<sec_int> IP=<ap_ip>
# Fields:
#   SSID, SEC, CHAN  — from AP profile / sl_net_default_values.h (runtime read, no hardcode)
#   IP               — use the AP/server address already in app.c for AP mode
#                      DO NOT call print_sl_ip_address() in AP mode
#   TYPE             — existing THROUGHPUT_TYPE string
#
# --- STA mode (station throughput app.c) ---
#   DUT IP           — use print_sl_ip_address() (STA only), after address is known
#   Channel/security — use existing scan-result prints (SSID, MAC, RSSI, CHAN, SEC);
#                      automation matches configured SSID from defaults against scan lines
# Optional one-liner after connect+IP:
#   TPUT|CFG MODE=STA TYPE=<...> SSID=<configured_ssid> IP=<dut_ip>
#
# Existing markers the runner already plans to use (do not remove):
#   AP started | Remote Client connected | Listening on Local Port
#   *_Throughput test start/finished | Throughput achieved @ | Throughput test completed
# =============================================================================

APP_PRINT_GUIDE = """
================================================================================
Throughput app — minimal RTT prints (guide for firmware changes)
================================================================================

AP MODE (ap_throughput)
-----------------------
Do NOT use print_sl_ip_address() for AP IP.

After AP is up (near existing "AP started"), print ONCE a single line:

  TPUT|CFG MODE=AP TYPE=<UDP_TX|UDP_RX|TCP_TX|TCP_RX> SSID=<ap_ssid> CHAN=<n> SEC=<sec_int> IP=<ap_ip>

  SSID, SEC, CHAN : from AP profile / sl_net_default_values.h (read at runtime)
  IP              : AP/server address already present in app.c for AP mode
  TYPE            : existing THROUGHPUT_TYPE name string

Do not print passphrase, encryption dumps, or credential APIs.
Keep existing prints (AP started, listen/start/finish, Throughput achieved @, ...).

STA MODE (station throughput)
-----------------------------
  DUT IP     : use print_sl_ip_address() ONLY in station mode (after IP known)
  Channel etc: use existing scan-result prints (channel, SSID, MAC, RSSI, security);
               automation matches configured SSID from defaults to those lines
  Optional   : TPUT|CFG MODE=STA TYPE=<...> SSID=<configured_ssid> IP=<dut_ip>

Done when AP RTT shows one TPUT|CFG MODE=AP ... SSID=... CHAN=... SEC=... IP=...
line without print_sl_ip_address.
================================================================================
"""

# =============================================================================
# CONFIG - edit these before running
# =============================================================================

CONFIG = {
    # Directory containing commander.exe, OR full path to commander.exe.
    # Pin Commander 1v24p0b11 / 1.24.0 (not an older Studio copy).
    "commander_path": r"/home/kibikkan/chip_setup/commander",
    # "commander_path": r"C:\work\Commander_win32_x64_1v24p0b11 1\Simplicity Commander",

    # J-Link / kit IP for Commander --ip
    "jlink_ip": "10.207.20.187",

    "device": "SiWG353M001ENT",
    "speed": "1000",

    # Per-throughput AP app binaries (fill these). Runner selects via --udp-tx/etc.
    # "app_out" is set at run-time to the chosen path (also used for RTT blockaddress).
    "app_out_udp_tx": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc_udp_tx.out",
    "app_out_udp_rx": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc_udp_rx.out",  # e.g. r"/mnt/c/debug/bin_files/wifi_ap_throughput_udp_rx.out"
    "app_out_tcp_tx": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc_tcp_tx.out",
    "app_out_tcp_rx": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc.out",
    # Active selection (updated by tput_run); keep a default for smoke --flash
    "app_out": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc.out",
    "nwp_bin": r"/mnt/c/debug/nwp_fw_flash.bin",
    "nwp_address": "0x11200000",

    # Which log backend to exercise in --prelim (rtt is your current path)
    # "rtt" | "vcom" | "both" | "none"
    "prelim_log_backend": "rtt",

    # Short connect window for prelim (just prove the channel works)
    "prelim_capture_seconds": 8,

    # Longer window for --rtt / --vcom / --all (ignored by --rtt-follow)
    "log_capture_seconds": 20,

    # Optional: stop console early when this string appears (Commander --endmarker).
    # Works for RTT. VCOM may ignore unknown options — endmarker only added for RTT.
    "endmarker": "",

    # RTT: do not reset when attaching (usually True; use --reset-after-rtt to reset later)
    "rtt_noreset": True,

    # RTT control block. Commander often cannot auto-find it on SiWx (Ozone can
    # because it loads the ELF). Leave empty to auto-read _SEGGER_RTT from app_out.
    # Manual override example for current wifi_ap_throughput build: "0x20057708"
    "rtt_blockaddress": "",

    # Idle timeout passed to commander rtt --timeout. For --rtt-follow use a large
    # value so quiet gaps do not kill the session (1s heartbeat logs are fine).
    "rtt_idle_timeout_seconds": 3600,

    "output_dir": r"./tput_smoke_output",
    # Optional label for tar / run folder (e.g. "lab1_boardA"). Empty => timestamp only.
    "run_name": "",

    # --- Remote hosts (used by tput_run.py / --run-ap-udp-tx) ---
    # Lab passwords in config for now; prefer SSH keys later.
    "iperf_host": "10.207.19.216",
    "iperf_user": "kiran",
    "iperf_password": "test123",
    # Must match app SERVER_IP / SERVER_PORT for AP UDP_TX (peer on DUT SoftAP).
    "iperf_bind_note": "Peer Wi-Fi IP should be app SERVER_IP (often 192.168.10.12)",
    "iperf_port": 5005,
    "iperf_duration_sec": 30,
    # Classic iperf (not iperf3). {dut_ip} {port} {duration} {rate} filled by runner.
    "iperf_udp_server_cmd": "iperf -s -i 1 -p {port} -u",
    "iperf_udp_client_cmd": "iperf -c {dut_ip} -u -p {port} -t {duration} -i 1 -b {rate}",
    "iperf_udp_client_rate": "100M",
    "iperf_tcp_server_cmd": "iperf -s -i 1 -p {port}",
    "iperf_tcp_client_cmd": "iperf -c {dut_ip} -p {port} -t {duration} -i 1",
    # Back-compat alias
    "iperf_server_cmd": "iperf -s -i 1 -p 5005 -u",


    "sniffer_host": "10.207.20.57",
    "sniffer_user": "test",
    "sniffer_password": "test123",
    "sniffer_iface": "wlp0s20f3",
    # Remote capture file path on sniffer host (pulled later / left there for now)
    "sniffer_remote_pcap": "/tmp/tput_capture.pcap",
    # How long to wait for whole AP UDP_TX run (client join + 30s test + margin)
    "run_timeout_seconds": 180,

    # --- Run inputs (must match what the flashed app was built with) ---
    # End-game: script will edit/read app config (channel, SSID, IPs) itself.
    # For now these are manual inputs — sniffer uses wifi_channel before flash.
    "wifi_channel": "11",       # SoftAP / sniffer channel
    "wifi_ssid": "EVEREST_SOCKET_AP",
    "dut_ap_ip": "192.168.10.10",
    "peer_server_ip": "192.168.10.12",  # app SERVER_IP / NUC static IP on SoftAP
    # Peer Wi-Fi (iperf_host): nmcli profile name must equal wifi_ssid (above).
    # Create profile once by hand with static peer_server_ip; runner does:
    #   device disconnect <iface> → connection up <wifi_ssid> ifname <iface> → verify IP.
    "peer_wifi_iface": "wlp0s20f3",
    "peer_wifi_connect": True,  # False or --no-peer-wifi to skip
    # Back-compat alias used by runner if wifi_channel unset
    "sniffer_channel": "11",
}

# Filled during prelim; written to prelim_summary.json for later stages
PRELIM_FACTS: dict = {}

# =============================================================================
# Helpers
# =============================================================================


def log(msg: str = "") -> None:
    print(msg, flush=True)


def log_step(num: int | str, title: str) -> None:
    log()
    log("=" * 72)
    log(f"STEP {num}: {title}")
    log("=" * 72)


def log_ok(msg: str) -> None:
    log(f"[OK] {msg}")


def log_fail(msg: str) -> None:
    log(f"[FAIL] {msg}")


def log_info(msg: str) -> None:
    log(f"[INFO] {msg}")


def log_warn(msg: str) -> None:
    log(f"[WARN] {msg}")


def is_windows() -> bool:
    return platform.system().lower().startswith("win")


def require_config(key: str) -> str:
    value = (CONFIG.get(key) or "").strip()
    if not value:
        raise SystemExit(
            f"[FAIL] CONFIG['{key}'] is empty. Edit the CONFIG block at the top."
        )
    return value


def resolve_commander() -> Path:
    raw = Path(require_config("commander_path"))
    if raw.is_dir():
        name = "commander.exe" if is_windows() else "commander"
        candidate = raw / name
        if not candidate.exists():
            raise SystemExit(
                f"[FAIL] {name} not found inside directory: {raw}\n"
                f"       Point commander_path at the folder that contains {name}, "
                f"or at {name} itself."
            )
        return candidate
    if not raw.exists():
        raise SystemExit(f"[FAIL] commander not found: {raw}")
    return raw


def resolve_existing(path_str: str, label: str) -> Path:
    path = Path(path_str)
    if not path.exists():
        raise SystemExit(f"[FAIL] {label} not found: {path}")
    return path


def run_cmd(
    cmd: list[str],
    *,
    timeout: float | None = 60,
    stream: bool = False,
    log_path: Path | None = None,
) -> subprocess.CompletedProcess:
    """
    stream=False: capture, print when done (short commands).
    stream=True: print live (flash). If log_path is set, also tee into that file.
    """
    pretty = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    log_info(f"Running{' (live)' if stream else ''}: {pretty}")
    if log_path is not None:
        log_info(f"Saving command log to: {log_path}")
        log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if stream and log_path is not None:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
            )
            chunks: list[str] = []
            assert proc.stdout is not None
            with log_path.open("w", encoding="utf-8", errors="replace") as fh:
                fh.write(f"$ {pretty}\n")
                for line in proc.stdout:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                    fh.write(line)
                    chunks.append(line)
                rc = proc.wait(timeout=timeout)
            text = "".join(chunks)
            cp = subprocess.CompletedProcess(cmd, rc, stdout=text, stderr="")
        elif stream:
            rc = subprocess.run(cmd, timeout=timeout).returncode
            cp = subprocess.CompletedProcess(cmd, rc, stdout="", stderr="")
        else:
            cp = subprocess.run(
                cmd,
                timeout=timeout,
                capture_output=True,
                text=True,
                errors="replace",
            )
            if log_path is not None:
                body = ""
                if cp.stdout:
                    body += cp.stdout
                if cp.stderr:
                    body += (("\n" if body else "") + cp.stderr)
                log_path.write_text(f"$ {pretty}\n{body}", encoding="utf-8")
    except FileNotFoundError as exc:
        log_fail(f"Executable not found: {exc}")
        raise SystemExit(1) from exc
    except subprocess.TimeoutExpired:
        log_fail(f"Command timed out after {timeout}s")
        raise SystemExit(1)

    if not stream:
        if cp.stdout:
            log("--- stdout ---")
            log(cp.stdout.rstrip())
        if cp.stderr:
            log("--- stderr ---")
            log(cp.stderr.rstrip())
    log_info(f"exit code = {cp.returncode}")
    return cp


def ip_args() -> list[str]:
    # Commander 1.24 wants --ip (not short -ip; -ip is parsed as -i -p)
    return ["--ip", require_config("jlink_ip")]


def device_args() -> list[str]:
    return [
        "--device",
        require_config("device"),
        "--speed",
        str(CONFIG.get("speed") or "1000"),
    ]


def pump_output(proc: subprocess.Popen, log_path: Path) -> None:
    assert proc.stdout is not None
    with log_path.open("w", encoding="utf-8", errors="replace") as fh:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            fh.write(line)


def run_console_with_timeout(
    cmd: list[str],
    *,
    log_path: Path,
    seconds: int | None,
    on_line: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
) -> int:
    """
    Run commander vcom/rtt connect; stream live.

    seconds=None  -> keep open until Ctrl+C / stop_event / child exits
    seconds=N     -> stop after N seconds (or earlier on stop_event)
    on_line       -> optional callback(str) per output line
    stop_event    -> if set, close console early (e.g. tput done)
    """
    pretty = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    if seconds is None:
        log_info(f"Running (live, hold open until Ctrl+C): {pretty}")
    else:
        log_info(f"Running (live, max {seconds}s): {pretty}")
    log_info(f"Saving capture to: {log_path}")

    creationflags = 0
    if is_windows() and hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]

    def pump() -> None:
        assert proc.stdout is not None
        with log_path.open("w", encoding="utf-8", errors="replace") as fh:
            for line in proc.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                fh.write(line)
                fh.flush()
                if on_line is not None:
                    try:
                        on_line(line)
                    except Exception as exc:
                        log_warn(f"on_line callback error: {exc}")

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
        creationflags=creationflags,
    )
    reader = threading.Thread(target=pump, daemon=True)
    reader.start()

    start = time.time()
    last_tick = -1
    try:
        while True:
            if proc.poll() is not None:
                break
            if stop_event is not None and stop_event.is_set():
                log_info("stop_event set — closing console early")
                break
            if seconds is not None and (time.time() - start) >= seconds:
                break
            elapsed = int(time.time() - start)
            if elapsed > 0 and elapsed % 10 == 0 and elapsed != last_tick:
                last_tick = elapsed
                if seconds is None:
                    log_info(f"RTT/VCOM still open... {elapsed}s (Ctrl+C to stop)")
                else:
                    log_info(f"console still running... {elapsed}/{seconds}s")
            time.sleep(0.2)
    except KeyboardInterrupt:
        log_info("Ctrl+C — closing console...")
    finally:
        stop_commander_process(proc)
        reader.join(timeout=2)

    size = log_path.stat().st_size if log_path.exists() else 0
    log_info(f"Capture size: {size} bytes")
    return proc.returncode if proc.returncode is not None else -1


def stop_commander_process(proc: subprocess.Popen) -> None:
    """Force-release the probe: terminate, then kill process tree on Windows."""
    if proc.poll() is not None:
        return
    log_info(f"Stopping Commander console (pid={proc.pid})...")
    try:
        proc.terminate()
        proc.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass
    except Exception:
        pass

    if is_windows():
        # Process tree kill — plain terminate often leaves commander.exe holding -ip
        log_warn("terminate timed out — taskkill /F /T on commander tree")
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except Exception as exc:
            log_warn(f"taskkill failed: {exc}")
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
        return

    log_warn("terminate timed out — kill()")
    try:
        proc.kill()
        proc.wait(timeout=5)
    except Exception as exc:
        log_warn(f"kill failed: {exc}")


def kill_stuck_commander_processes() -> None:
    """Emergency: kill leftover Commander/J-Link owners so --ip can connect again."""
    log_step("X", "Release probe — kill stuck Commander / J-Link processes")
    if is_windows():
        names = [
            "commander.exe",
            "MultiCommander.exe",
            "JLink.exe",
            "JLinkRTTClient.exe",
            "JLinkRTTLogger.exe",
        ]
        for name in names:
            log_info(f"taskkill /F /IM {name}")
            cp = subprocess.run(
                ["taskkill", "/F", "/IM", name],
                capture_output=True,
                text=True,
                errors="replace",
            )
            out = ((cp.stdout or "") + (cp.stderr or "")).strip()
            if out:
                log(out)
        log_ok("If still locked: power-cycle the Wireless Pro Kit (or unplug/replug eth).")
        return

    # Linux
    for name in ("commander", "JLinkExe", "JLinkRTTClient", "JLinkRTTLogger"):
        log_info(f"pkill -9 {name}")
        subprocess.run(["pkill", "-9", "-x", name], capture_output=True)
    log_ok("If still locked: power-cycle the Wireless Pro Kit.")

def read_text(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def extract_field(text: str, label: str) -> str | None:
    """Parse 'Label : value' lines from Commander output."""
    m = re.search(rf"^{re.escape(label)}\s*:\s*(.+)\s*$", text, re.MULTILINE)
    if not m:
        return None
    return m.group(1).strip()


def save_prelim_summary(out_dir: Path) -> Path:
    path = out_dir / "prelim_summary.json"
    path.write_text(json.dumps(PRELIM_FACTS, indent=2), encoding="utf-8")
    log_ok(f"Prelim facts saved: {path.resolve()}")
    return path


# =============================================================================
# Steps
# =============================================================================


def step_environment(out_dir: Path) -> None:
    log_step("P0", "Environment")
    log_info(f"Python: {sys.version.split()[0]}")
    log_info(f"OS: {platform.system()} {platform.release()} ({platform.machine()})")
    log_info(f"CWD: {Path.cwd()}")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_ok(f"Output dir ready: {out_dir.resolve()}")
    PRELIM_FACTS["python"] = sys.version.split()[0]
    PRELIM_FACTS["os"] = f"{platform.system()} {platform.release()}"
    PRELIM_FACTS["cwd"] = str(Path.cwd())


def step_commander_version(commander: Path) -> None:
    log_step("P1", "Commander path + version")
    log_ok(f"commander: {commander}")
    cp = run_cmd([str(commander), "--version"], timeout=30)
    if cp.returncode != 0:
        log_fail("commander --version failed")
        raise SystemExit(1)
    text = (cp.stdout or "") + (cp.stderr or "")
    PRELIM_FACTS["commander_path"] = str(commander)
    PRELIM_FACTS["commander_version_raw"] = text.strip()
    if "1.24" in text or "1v24" in text:
        log_ok("Version looks like 1.24.x (expected pin)")
        PRELIM_FACTS["commander_pin_ok"] = True
    else:
        log_warn("Did not see '1.24' in version output.")
        PRELIM_FACTS["commander_pin_ok"] = False


def step_probe(commander: Path, out_dir: Path) -> None:
    log_step("P2", "Prelim: probe + kit IP / device identity")
    log_info(
        "This is the foundation check: correct --ip, device responds, "
        "adapter reports VCOM/IP support. Later we can hang DUT-IP scrape "
        "and other checks off the same facts file."
    )

    expected_ip = require_config("jlink_ip")
    PRELIM_FACTS["jlink_ip_configured"] = expected_ip

    cp = run_cmd(
        [str(commander), "device", "info", *device_args(), *ip_args()],
        timeout=90,
    )
    if cp.returncode != 0:
        log_fail(
            "Cannot reach probe. Check jlink_ip, network, and that Commander GUI "
            "/ Ozone are not holding the adapter exclusively."
        )
        raise SystemExit(1)

    device_text = cp.stdout or ""
    (out_dir / "device_info.txt").write_text(device_text, encoding="utf-8")
    part = extract_field(device_text, "Part Number")
    unique_id = extract_field(device_text, "Unique ID")
    PRELIM_FACTS["part_number"] = part
    PRELIM_FACTS["unique_id"] = unique_id
    log_ok(f"device info OK — Part={part} UniqueID={unique_id}")

    cp = run_cmd([str(commander), "adapter", "probe", *ip_args()], timeout=60)
    if cp.returncode != 0:
        log_fail("adapter probe failed")
        raise SystemExit(1)

    adapter_text = cp.stdout or ""
    (out_dir / "adapter_probe.txt").write_text(adapter_text, encoding="utf-8")
    reported_ip = extract_field(adapter_text, "IP Address")
    vcom_supported = extract_field(adapter_text, "VCOM Supported")
    jlink_serial = extract_field(adapter_text, "J-Link Serial")
    kit_name = extract_field(adapter_text, "Kit Name")
    mac = extract_field(adapter_text, "MAC Address")

    PRELIM_FACTS["adapter_ip_reported"] = reported_ip
    PRELIM_FACTS["vcom_supported"] = vcom_supported
    PRELIM_FACTS["jlink_serial"] = jlink_serial
    PRELIM_FACTS["kit_name"] = kit_name
    PRELIM_FACTS["adapter_mac"] = mac

    if reported_ip and reported_ip != expected_ip:
        log_warn(
            f"Configured jlink_ip={expected_ip} but adapter reports IP Address={reported_ip}"
        )
    else:
        log_ok(f"Kit IP matches: {expected_ip}")

    log_ok(
        f"Adapter: kit={kit_name} jlink_sn={jlink_serial} "
        f"VCOM_Supported={vcom_supported} MAC={mac}"
    )
    log_info(
        "Hook point: later we can parse app logs / DHCP here and store DUT IP "
        "into prelim_summary.json for iperf/sniffer stages."
    )


def flash_application(commander: Path, *, log_path: Path | None = None) -> None:
    """Write the application .out and leave the DUT halted (no reset)."""
    log_step("F1", "Flash application (halt, no reset)")
    app = resolve_existing(require_config("app_out"), "app_out")
    log_info(f"App : {app}")
    cp = run_cmd(
        [str(commander), "flash", str(app), "--halt", *device_args(), *ip_args()],
        timeout=180,
        stream=True,
        log_path=log_path,
    )
    if cp.returncode != 0:
        log_fail("Application flash failed")
        raise SystemExit(1)
    log_ok("Application flash done (DUT halted)")


def flash_nwp_firmware(commander: Path, *, log_path: Path | None = None) -> None:
    """Write NWP firmware with --noreset (DUT stays halted if app was just flashed)."""
    log_step("F2", "Flash NWP firmware (no reset)")
    nwp = resolve_existing(require_config("nwp_bin"), "nwp_bin")
    nwp_addr = CONFIG.get("nwp_address") or "0x11200000"
    log_info(f"NWP : {nwp} @ {nwp_addr}")
    cp = run_cmd(
        [
            str(commander),
            "flash",
            str(nwp),
            "--noreset",
            "--address",
            str(nwp_addr),
            *device_args(),
            *ip_args(),
        ],
        timeout=180,
        stream=True,
        log_path=log_path,
    )
    if cp.returncode != 0:
        log_fail("NWP flash failed")
        raise SystemExit(1)
    log_ok("NWP flash done")


def device_reset(commander: Path, *, log_path: Path | None = None) -> None:
    log_step("F3", "Device reset")
    cp = run_cmd(
        [str(commander), "device", "reset", *ip_args()],
        timeout=60,
        stream=True,
        log_path=log_path,
    )
    if cp.returncode != 0:
        log_fail("Reset failed (expected: commander device reset --ip ...)")
        raise SystemExit(1)
    log_ok("Device reset done")


def step_flash(commander: Path) -> None:
    """Smoke CLI: app + NWP + reset in one go."""
    log_step("F", "Flash application + NWP + device reset")
    flash_application(commander)
    flash_nwp_firmware(commander)
    device_reset(commander)
    PRELIM_FACTS["last_flash_ok"] = True


def elf_symbol_address(elf_path: Path, symbol: str) -> str | None:
    """Return '0x........' for a global/local data symbol, or None."""
    try:
        data = elf_path.read_bytes()
    except OSError:
        return None
    if data[:4] != b"\x7fELF":
        return None

    import struct

    ei_class = data[4]  # 1=32-bit, 2=64-bit
    ei_data = data[5]  # 1=little, 2=big
    endian = "<" if ei_data == 1 else ">"
    try:
        if ei_class == 1:
            (
                _e_type,
                _e_machine,
                _e_version,
                _e_entry,
                _e_phoff,
                e_shoff,
                _e_flags,
                _e_ehsize,
                _e_phentsize,
                _e_phnum,
                e_shentsize,
                e_shnum,
                e_shstrndx,
            ) = struct.unpack_from(endian + "HHIIIIIHHHHHH", data, 16)
            sh_fmt = endian + "IIIIIIIIII"
            sh_size = 40
            sym_fmt = endian + "IIIBBH"
            sym_size = 16
            st_name_idx, st_value_idx = 0, 1
        elif ei_class == 2:
            (
                _e_type,
                _e_machine,
                _e_version,
                _e_entry,
                _e_phoff,
                e_shoff,
                _e_flags,
                _e_ehsize,
                _e_phentsize,
                _e_phnum,
                e_shentsize,
                e_shnum,
                e_shstrndx,
            ) = struct.unpack_from(endian + "HHIQQQIHHHHHH", data, 16)
            sh_fmt = endian + "IIQQQQIIQQ"
            sh_size = 64
            sym_fmt = endian + "IBBHQQ"
            sym_size = 24
            st_name_idx, st_value_idx = 0, 4
        else:
            return None
    except struct.error:
        return None

    if e_shentsize == 0 or e_shnum == 0:
        return None

    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        fields = struct.unpack_from(sh_fmt, data, off)
        # ELF32: name,type,flags,addr,offset,size,link,info,addralign,entsize
        # ELF64: name,type,flags,addr,offset,size,link,info,addralign,entsize
        sections.append(
            {
                "name_off": fields[0],
                "type": fields[1],
                "offset": fields[4],
                "size": fields[5],
                "link": fields[6],
                "entsize": fields[9],
            }
        )

    # Section header string table
    if e_shstrndx >= len(sections):
        return None
    shstr = sections[e_shstrndx]
    shstrtab = data[shstr["offset"] : shstr["offset"] + shstr["size"]]

    def sec_name(sec: dict) -> str:
        o = sec["name_off"]
        end = shstrtab.find(b"\x00", o)
        return shstrtab[o:end].decode("ascii", errors="replace") if end >= 0 else ""

    SHT_SYMTAB = 2
    for sec in sections:
        if sec["type"] != SHT_SYMTAB:
            continue
        if sec["link"] >= len(sections):
            continue
        strtab_sec = sections[sec["link"]]
        strtab = data[strtab_sec["offset"] : strtab_sec["offset"] + strtab_sec["size"]]
        entsize = sec["entsize"] or sym_size
        count = sec["size"] // entsize if entsize else 0
        for i in range(count):
            sym = struct.unpack_from(sym_fmt, data, sec["offset"] + i * entsize)
            name_off = sym[st_name_idx]
            value = sym[st_value_idx]
            end = strtab.find(b"\x00", name_off)
            if end < 0:
                continue
            name = strtab[name_off:end].decode("ascii", errors="replace")
            if name == symbol:
                return f"0x{value:08X}"
    return None


def resolve_rtt_blockaddress() -> str | None:
    """CONFIG override, else parse _SEGGER_RTT from app_out ELF (what Ozone uses)."""
    configured = (CONFIG.get("rtt_blockaddress") or "").strip()
    if configured:
        log_info(f"Using CONFIG rtt_blockaddress={configured}")
        return configured

    app = (CONFIG.get("app_out") or "").strip()
    if not app:
        log_warn("No rtt_blockaddress and no app_out — Commander must auto-find RTT")
        return None
    path = Path(app)
    if not path.exists():
        log_warn(f"app_out not found for RTT symbol lookup: {path}")
        return None

    addr = elf_symbol_address(path, "_SEGGER_RTT")
    if addr:
        log_ok(f"Resolved _SEGGER_RTT from {path.name} -> {addr}")
        PRELIM_FACTS["rtt_blockaddress"] = addr
        PRELIM_FACTS["rtt_blockaddress_source"] = str(path)
        return addr

    log_warn(
        f"Could not find _SEGGER_RTT in {path}. "
        "In Ozone/ELF set CONFIG['rtt_blockaddress'], or run: nm app.out | findstr SEGGER_RTT"
    )
    return None


def _rtt_cmd(
    commander: Path,
    *,
    idle_timeout: int | None = None,
    noreset: bool | None = None,
) -> list[str]:
    cmd = [
        str(commander),
        "rtt",
        "connect",
        *device_args(),
        *ip_args(),
    ]
    if noreset is None:
        noreset = bool(CONFIG.get("rtt_noreset", True))
    if noreset:
        cmd.append("--noreset")
    else:
        log_info("RTT connect will reset the target (no --noreset) to catch boot prints")
    block = resolve_rtt_blockaddress()
    if block:
        cmd.extend(["--blockaddress", block])
    else:
        log_warn(
            "No --blockaddress — Commander may fail with "
            "'RTT control block could not be found' (Ozone still works)."
        )
    endmarker = (CONFIG.get("endmarker") or "").strip()
    if endmarker:
        cmd.extend(["--endmarker", endmarker])
        log_info(f"RTT endmarker: {endmarker!r}")
    # RTT supports --timeout (idle / no-data). Do NOT pass it to vcom.
    if idle_timeout is None:
        idle_timeout = int(CONFIG.get("rtt_idle_timeout_seconds") or 3600)
    cmd.extend(["--timeout", str(max(idle_timeout, 5))])
    return cmd


def _vcom_cmd(commander: Path) -> list[str]:
    # vcom connect does NOT accept --timeout in Commander 1.24
    return [str(commander), "vcom", "connect", *ip_args()]


def _judge_rtt_capture(text: str) -> tuple[bool, str]:
    if "RTT successfully initialized" in text:
        # Strip commander status lines; leftover is likely app output
        appish = [
            ln
            for ln in text.splitlines()
            if ln.strip()
            and "RTT successfully" not in ln
            and "Setting debug interface" not in ln
            and "DONE" not in ln
            and "console still running" not in ln
        ]
        if appish:
            return True, f"RTT up + {len(appish)} app/log line(s)"
        return True, "RTT up (no app prints yet — OK for connect smoke)"
    if "ERROR" in text:
        return False, "RTT connect reported ERROR"
    return False, "RTT did not report successful init"


def _judge_vcom_capture(text: str) -> tuple[bool, str]:
    if "ERROR:" in text and "not recognized" in text:
        return False, "VCOM command rejected options / failed"
    if "ERROR:" in text:
        return False, "VCOM reported ERROR (is VCOM enabled on this kit/session?)"
    if text.strip():
        # Connection chatter or app data
        return True, "VCOM produced output"
    return False, "VCOM produced no output"


def step_rtt(
    commander: Path,
    out_dir: Path,
    *,
    seconds: int | None,
    tag: str,
    reset_on_connect: bool = False,
) -> None:
    dur = "hold open / Ctrl+C" if seconds is None else f"{seconds}s"
    log_step("L-RTT", f"RTT via Commander ({tag}, {dur})")
    log_info("Close Ozone / other J-Link owners before this step.")
    if reset_on_connect:
        log_info(
            "reset-on-connect: omit --noreset so Commander resets while opening RTT "
            "(catches boot prints; tests 'app finished before we connect' hypothesis)."
        )

    log_path = out_dir / f"rtt_capture_{tag}.log"
    idle = int(CONFIG.get("rtt_idle_timeout_seconds") or 3600)
    if seconds is not None:
        idle = max(seconds, 5)

    # reset_on_connect => allow Commander to reset as part of rtt connect
    noreset = False if reset_on_connect else None

    rc = run_console_with_timeout(
        _rtt_cmd(commander, idle_timeout=idle, noreset=noreset),
        log_path=log_path,
        seconds=seconds,
    )
    text = read_text(log_path)
    # Stable alias for latest capture
    (out_dir / "rtt_capture.log").write_text(text, encoding="utf-8")

    ok, reason = _judge_rtt_capture(text)
    PRELIM_FACTS[f"rtt_{tag}"] = {
        "ok": ok,
        "reason": reason,
        "bytes": len(text.encode("utf-8", errors="replace")),
        "log": str(log_path),
        "commander_exit": rc,
        "reset_on_connect": reset_on_connect,
    }
    if ok:
        log_ok(reason)
        log_ok(f"RTT capture: {log_path.resolve()}")
    else:
        log_warn(reason)
        log_warn(
            "If auto-find fails, set CONFIG['rtt_blockaddress']. "
            "Exit code from terminate is often non-zero — ignore if init OK."
        )


def step_vcom(commander: Path, out_dir: Path, *, seconds: int, tag: str) -> None:
    log_step("L-VCOM", f"VCOM via Commander ({tag}, {seconds}s)")
    log_info(
        "Kept for later when VCOM is enabled. No --timeout flag "
        "(Commander 1.24 rejects it on vcom connect)."
    )
    if str(PRELIM_FACTS.get("vcom_supported", "")).lower() == "false":
        log_warn("adapter probe reported VCOM Supported = False")

    log_path = out_dir / f"vcom_capture_{tag}.log"
    rc = run_console_with_timeout(
        _vcom_cmd(commander), log_path=log_path, seconds=seconds
    )
    text = read_text(log_path)
    if tag in ("full", "all"):
        (out_dir / "vcom_capture.log").write_text(text, encoding="utf-8")

    ok, reason = _judge_vcom_capture(text)
    PRELIM_FACTS[f"vcom_{tag}"] = {
        "ok": ok,
        "reason": reason,
        "bytes": len(text.encode("utf-8", errors="replace")),
        "log": str(log_path),
        "commander_exit": rc,
    }
    if ok:
        log_ok(reason)
        log_ok(f"VCOM capture: {log_path.resolve()}")
    else:
        log_warn(reason)
        log_info("VCOM option retained — re-test when VCOM is enabled on the kit.")


def step_prelim_log_backend(commander: Path, out_dir: Path) -> None:
    backend = (CONFIG.get("prelim_log_backend") or "rtt").strip().lower()
    seconds = int(CONFIG.get("prelim_capture_seconds") or 8)
    log_step("P3", f"Prelim log-path check (backend={backend}, {seconds}s)")

    if backend in ("none", "off", ""):
        log_info("prelim_log_backend=none — skipping RTT/VCOM connect check")
        return

    if backend in ("rtt", "both"):
        step_rtt(commander, out_dir, seconds=seconds, tag="prelim")
    if backend in ("vcom", "both"):
        step_vcom(commander, out_dir, seconds=seconds, tag="prelim")
    if backend not in ("rtt", "vcom", "both", "none", "off"):
        log_warn(f"Unknown prelim_log_backend={backend!r}; use rtt|vcom|both|none")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Prelim + smoke tests for Commander flash / VCOM / RTT"
    )
    p.add_argument(
        "--prelim",
        action="store_true",
        help="Run prelim only (default if no other action flags)",
    )
    p.add_argument("--flash", action="store_true", help="Flash app + NWP + device reset")
    p.add_argument("--vcom", action="store_true", help="Longer VCOM capture")
    p.add_argument("--rtt", action="store_true", help="Timed RTT capture (log_capture_seconds)")
    p.add_argument(
        "--rtt-follow",
        action="store_true",
        help="Open RTT and keep it open until Ctrl+C (best for 1s heartbeat logs)",
    )
    p.add_argument(
        "--reset-after-rtt",
        action="store_true",
        help=(
            "Open RTT without --noreset so Commander resets on connect "
            "(boot prints appear while RTT is already listening)"
        ),
    )
    p.add_argument("--all", action="store_true", help="Prelim + flash + vcom + timed rtt")
    p.add_argument("--skip-probe", action="store_true", help="Skip device/adapter probe")
    p.add_argument(
        "--skip-prelim-log",
        action="store_true",
        help="Skip short prelim RTT/VCOM connect (use with --rtt-follow to avoid double open)",
    )
    p.add_argument(
        "--release-probe",
        action="store_true",
        help="Kill stuck commander/J-Link processes holding the probe, then exit",
    )
    p.add_argument(
        "--print-app-guide",
        action="store_true",
        help="Print minimal RTT print requirements for AP/STA app agents, then exit",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    out_dir = Path(CONFIG.get("output_dir") or "./tput_smoke_output")

    if args.print_app_guide:
        print(APP_PRINT_GUIDE)
        return 0

    if args.release_probe:
        kill_stuck_commander_processes()
        return 0

    do_flash = args.flash or args.all
    do_vcom = args.vcom or args.all
    do_rtt = args.rtt or args.all
    do_rtt_follow = args.rtt_follow

    log("Throughput Commander prelim / smoke test")
    log(
        "Tips: --rtt-follow keeps RTT open; add --reset-after-rtt if app finishes "
        "before connect. Ctrl+C to stop follow mode. If probe stuck: --release-probe"
    )

    try:
        step_environment(out_dir)
        commander = resolve_commander()
        step_commander_version(commander)

        if not args.skip_probe:
            step_probe(commander, out_dir)
        else:
            log_warn("Skipping probe check (--skip-probe)")

        # Avoid opening RTT twice when user wants a long follow session
        if args.skip_prelim_log or do_rtt_follow:
            log_info("Skipping short prelim log-path check (follow/long RTT will open it)")
        else:
            step_prelim_log_backend(commander, out_dir)

        if do_flash:
            step_flash(commander)
        else:
            log_info("Flash skipped (pass --flash or --all)")

        full_seconds = int(CONFIG.get("log_capture_seconds") or 20)
        if do_vcom:
            step_vcom(commander, out_dir, seconds=full_seconds, tag="full")
        else:
            log_info("Long VCOM capture skipped (pass --vcom or --all); option kept for later")

        if do_rtt_follow:
            step_rtt(
                commander,
                out_dir,
                seconds=None,
                tag="follow",
                reset_on_connect=args.reset_after_rtt,
            )
        elif do_rtt:
            step_rtt(
                commander,
                out_dir,
                seconds=full_seconds,
                tag="full",
                reset_on_connect=args.reset_after_rtt,
            )
        else:
            log_info("Long RTT capture skipped (pass --rtt, --rtt-follow, or --all)")

        save_prelim_summary(out_dir)

    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 1
        try:
            save_prelim_summary(out_dir)
        except Exception:
            pass
        log()
        log_fail(f"Stopped with exit code {code}")
        return code

    log()
    log("=" * 72)
    log_ok("Done")
    log(f"Artifacts under: {out_dir.resolve()}")
    log("See prelim_summary.json for facts to reuse in later automation stages.")
    log("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
