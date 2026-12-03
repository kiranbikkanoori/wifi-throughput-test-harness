"""
Dry backend: reachability checks + timers. No flash, tcpdump, RTT, or iperf.
"""

from __future__ import annotations

import json
import platform
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from tput_lab import console
from tput_lab.types import APP_OUT_KEYS, RunContext, StageResult

try:
    import paramiko
except ImportError:  # pragma: no cover
    paramiko = None  # type: ignore


DRY_FLASH_WAIT_SEC = 6.0
DRY_SNIFFER_WAIT_SEC = 4.0
DRY_IPERF_WAIT_SEC = 5.0


def _cfg(ctx: RunContext) -> dict[str, Any]:
    return ctx.cfg


def _resolve_commander(cfg: dict[str, Any]) -> Path | None:
    raw = Path(str(cfg.get("commander_path") or "").strip())
    if not raw:
        return None
    if raw.is_file():
        return raw
    for name in ("commander", "commander.exe"):
        cand = raw / name
        if cand.is_file():
            return cand
    return raw if raw.exists() else None


def _ip_args(cfg: dict[str, Any]) -> list[str]:
    return ["--ip", str(cfg.get("jlink_ip") or "")]


def _device_args(cfg: dict[str, Any]) -> list[str]:
    return [
        "--device",
        str(cfg.get("device") or "SiWG353M001ENT"),
        "--speed",
        str(cfg.get("speed") or "1000"),
    ]


def _run_cmd(cmd: list[str], *, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        timeout=timeout,
        capture_output=True,
        text=True,
        errors="replace",
    )


def _ssh_connect(cfg: dict[str, Any], *, which: str) -> Any:
    if paramiko is None:
        raise RuntimeError("paramiko not installed (pip3 install --user paramiko)")
    if which == "sniffer":
        host, user, password = cfg["sniffer_host"], cfg["sniffer_user"], cfg["sniffer_password"]
    else:
        host, user, password = cfg["iperf_host"], cfg["iperf_user"], cfg["iperf_password"]
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=str(host),
        port=22,
        username=str(user),
        password=str(password),
        timeout=20,
        allow_agent=False,
        look_for_keys=False,
    )
    return client


def _ssh_exec(client: Any, command: str, *, timeout: float = 40) -> tuple[int, str, str]:
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    code = stdout.channel.recv_exit_status()
    return code, out, err


def probe_jlink(cfg: dict[str, Any], commander: Path) -> tuple[bool, str]:
    """device info only — does not flash or reset."""
    cmd = [str(commander), "device", "info", *_device_args(cfg), *_ip_args(cfg)]
    try:
        cp = _run_cmd(cmd, timeout=90)
    except Exception as exc:
        return False, str(exc)
    text = ((cp.stdout or "") + (cp.stderr or "")).strip()
    ok = cp.returncode == 0
    return ok, text[-1500:] if text else f"exit={cp.returncode}"


def stage_artifacts(ctx: RunContext) -> StageResult:
    console.stage_start("Artifacts acquired")
    cfg = _cfg(ctx)
    key = APP_OUT_KEYS[ctx.tput_type]
    app = Path(str(cfg.get(key) or "").strip())
    nwp = Path(str(cfg.get("nwp_bin") or "").strip())
    missing: list[str] = []
    if not app.as_posix() or not app.exists():
        missing.append(f"{key} missing: {app or '(empty)'}")
    if not nwp.as_posix() or not nwp.exists():
        missing.append(f"nwp_bin missing: {nwp or '(empty)'}")
    if missing:
        msg = "; ".join(missing)
        console.plain(msg)
        return StageResult(stage="artifacts", ok=False, message=msg)
    console.plain(f"App .out: {app}")
    console.detail(f"NWP .bin: {nwp}")
    ctx.cfg["app_out"] = str(app)
    return StageResult(
        stage="artifacts",
        ok=True,
        message="Artifacts OK",
        data={"app_out": str(app), "nwp_bin": str(nwp)},
    )


def stage_environment(ctx: RunContext) -> StageResult:
    console.stage_start("Checking environment")
    console.plain(f"Python {sys.version.split()[0]} · {platform.system()} {platform.release()}")
    console.detail(f"CWD: {Path.cwd()}")
    console.detail(f"Session: {ctx.session_dir}")
    return StageResult(stage="environment", ok=True, message="Environment OK")


def stage_commander(ctx: RunContext) -> StageResult:
    console.stage_start("Checking Commander path and version")
    commander = _resolve_commander(_cfg(ctx))
    if commander is None or not commander.exists():
        return StageResult(
            stage="commander",
            ok=False,
            message=f"Commander not found: {_cfg(ctx).get('commander_path')}",
        )
    console.plain(f"Path: {commander}")
    try:
        cp = _run_cmd([str(commander), "--version"], timeout=30)
    except Exception as exc:
        return StageResult(stage="commander", ok=False, message=str(exc))
    ver = ((cp.stdout or "") + (cp.stderr or "")).strip().splitlines()
    line = ver[0] if ver else f"exit={cp.returncode}"
    console.plain(f"Version: {line}")
    if cp.returncode != 0:
        return StageResult(
            stage="commander",
            ok=False,
            message="commander --version failed",
            detail="\n".join(ver),
        )
    ctx.cfg["_commander"] = str(commander)
    return StageResult(stage="commander", ok=True, message="Commander OK", data={"version": line})


def stage_flash_app(ctx: RunContext) -> StageResult:
    console.stage_start("Started flashing Application (dry — probe only)")
    cfg = _cfg(ctx)
    app = cfg.get("app_out") or cfg.get(APP_OUT_KEYS[ctx.tput_type])
    jlink = cfg.get("jlink_ip")
    console.plain(f".out: {app}")
    console.plain(f"DUT / J-Link IP: {jlink}")
    commander = Path(str(cfg.get("_commander") or ""))
    if not commander.exists():
        return StageResult(stage="flash_app", ok=False, message="Commander path not set")
    ok, detail = probe_jlink(cfg, commander)
    if not ok:
        return StageResult(
            stage="flash_app",
            ok=False,
            message="J-Link / DUT not reachable (device info failed)",
            detail=detail,
        )
    console.detail("device info OK — not flashing")
    console.progress_wait("Flashing in progress (dry)", DRY_FLASH_WAIT_SEC)
    ctx.cfg["_jlink_ok"] = True
    return StageResult(stage="flash_app", ok=True, message="Application flash dry-PASS (probe OK)")


def stage_flash_nwp(ctx: RunContext) -> StageResult:
    if not ctx.flash_nwp:
        return StageResult(
            stage="flash_nwp",
            ok=True,
            skipped=True,
            message="NWP flash skipped (already done this session)",
        )
    console.stage_start("Started flashing NWP FW (dry — timer only)")
    cfg = _cfg(ctx)
    console.plain(f".bin: {cfg.get('nwp_bin')}")
    console.plain(f"DUT / J-Link IP: {cfg.get('jlink_ip')}")
    if not cfg.get("_jlink_ok"):
        return StageResult(stage="flash_nwp", ok=False, message="J-Link not confirmed reachable")
    console.progress_wait("NWP FW flash in progress (dry)", DRY_FLASH_WAIT_SEC)
    return StageResult(stage="flash_nwp", ok=True, message="NWP flash dry-PASS")


def stage_sniffer(ctx: RunContext) -> StageResult:
    console.stage_start("Starting sniffer (dry — reachability only)")
    cfg = _cfg(ctx)
    host = str(cfg.get("sniffer_host") or "")
    iface = str(cfg.get("sniffer_iface") or "")
    chan = str(cfg.get("wifi_channel") or cfg.get("sniffer_channel") or "")
    console.plain(f"Linux sniffer IP: {host}")
    console.plain(f"Wireless interface: {iface}")
    console.plain(f"Channel: {chan}")
    try:
        client = _ssh_connect(cfg, which="sniffer")
    except Exception as exc:
        return StageResult(
            stage="sniffer",
            ok=False,
            message=f"Cannot SSH sniffer host {host}: {exc}",
        )
    try:
        code, out, err = _ssh_exec(
            client,
            "bash -lc "
            + shlex.quote(
                f"ip -o link show dev {shlex.quote(iface)} 2>&1 || "
                f"nmcli -t device | grep -F {shlex.quote(iface)} || true"
            ),
            timeout=30,
        )
        text = (out + err).strip()
        if iface not in text:
            return StageResult(
                stage="sniffer",
                ok=False,
                message=f"Interface {iface} not found on {host}",
                detail=text or f"ssh exit={code}",
            )
        console.detail(text.splitlines()[0] if text else "iface check OK")
    finally:
        try:
            client.close()
        except Exception:
            pass
    console.progress_wait("Sniffer settle (dry)", DRY_SNIFFER_WAIT_SEC)
    return StageResult(stage="sniffer", ok=True, message="Sniffer host/iface dry-PASS")


def stage_dut_reach(ctx: RunContext) -> StageResult:
    console.stage_start("DUT reachability")
    cfg = _cfg(ctx)
    if cfg.get("_jlink_ok"):
        console.plain(f"DUT reachable via J-Link {cfg.get('jlink_ip')} (from flash probe)")
        return StageResult(stage="dut_reach", ok=True, message="DUT reachable")
    commander = Path(str(cfg.get("_commander") or ""))
    if not commander.exists():
        return StageResult(stage="dut_reach", ok=False, message="No commander for DUT probe")
    ok, detail = probe_jlink(cfg, commander)
    if not ok:
        return StageResult(
            stage="dut_reach",
            ok=False,
            message="DUT not reachable",
            detail=detail,
        )
    console.plain(f"DUT reachable via J-Link {cfg.get('jlink_ip')}")
    return StageResult(stage="dut_reach", ok=True, message="DUT reachable")


def stage_peer_wifi(ctx: RunContext) -> StageResult:
    console.stage_start("Peer Wi-Fi profile check (dry — no connect)")
    cfg = _cfg(ctx)
    ssid = str(cfg.get("wifi_ssid") or "")
    iface = str(cfg.get("peer_wifi_iface") or "")
    host = str(cfg.get("iperf_host") or "")
    console.plain(f"iperf host: {host} · iface: {iface} · profile/SSID: {ssid}")
    try:
        client = _ssh_connect(cfg, which="iperf")
    except Exception as exc:
        return StageResult(
            stage="peer_wifi",
            ok=False,
            message=f"Cannot SSH iperf host {host}: {exc}",
        )
    try:
        code, out, err = _ssh_exec(
            client,
            "bash -lc "
            + shlex.quote(f"nmcli -t -f NAME connection show | grep -Fx {shlex.quote(ssid)}"),
            timeout=30,
        )
        text = (out + err).strip()
        if code != 0 or ssid not in text:
            return StageResult(
                stage="peer_wifi",
                ok=False,
                message=f"nmcli profile {ssid!r} not found on {host}",
                detail=text,
            )
    finally:
        try:
            client.close()
        except Exception:
            pass
    return StageResult(stage="peer_wifi", ok=True, message=f"Peer profile {ssid!r} present")


def _iperf_cmd(ctx: RunContext, *, role: str) -> str:
    cfg = _cfg(ctx)
    port = int(cfg.get("iperf_port") or 5005)
    duration = int(cfg.get("iperf_duration_sec") or 30)
    dut_ip = str(cfg.get("dut_ap_ip") or "192.168.10.10")
    rate = str(cfg.get("iperf_udp_client_rate") or "100M")
    is_tcp = ctx.tput_type.startswith("tcp")
    if role == "server":
        if is_tcp:
            tmpl = cfg.get("iperf_tcp_server_cmd") or "iperf -s -i 1 -p {port}"
        else:
            tmpl = cfg.get("iperf_udp_server_cmd") or "iperf -s -i 1 -p {port} -u"
    else:
        if is_tcp:
            tmpl = cfg.get("iperf_tcp_client_cmd") or (
                "iperf -c {dut_ip} -p {port} -t {duration} -i 1"
            )
        else:
            tmpl = cfg.get("iperf_udp_client_cmd") or (
                "iperf -c {dut_ip} -u -p {port} -t {duration} -i 1 -b {rate}"
            )
    return str(tmpl).format(port=port, dut_ip=dut_ip, duration=duration, rate=rate)


def stage_iperf_server(ctx: RunContext) -> StageResult:
    console.stage_start("Starting iperf server on Linux peer (dry)")
    cfg = _cfg(ctx)
    cmd = _iperf_cmd(ctx, role="server")
    console.plain(f"Host IP: {cfg.get('iperf_host')} · expect Wi-Fi IP: {cfg.get('peer_server_ip')}")
    console.plain(f"Command: {cmd}")
    console.progress_wait("Iperf server running (dry)", DRY_IPERF_WAIT_SEC)
    return StageResult(stage="iperf_server", ok=True, message="Iperf server dry-PASS", data={"cmd": cmd})


def stage_iperf_client(ctx: RunContext) -> StageResult:
    console.stage_start("Starting iperf client on Linux peer (dry)")
    cfg = _cfg(ctx)
    cmd = _iperf_cmd(ctx, role="client")
    console.plain(f"Target DUT IP: {cfg.get('dut_ap_ip')}")
    console.plain(f"Command: {cmd}")
    console.progress_wait("Iperf client running (dry)", DRY_IPERF_WAIT_SEC)
    return StageResult(stage="iperf_client", ok=True, message="Iperf client dry-PASS", data={"cmd": cmd})


def stage_tput_result(ctx: RunContext) -> StageResult:
    console.stage_start("Throughput finished (dry)")
    console.plain(f"Type: {ctx.label} · Mbps: (dry — not measured)")
    return StageResult(
        stage="tput_result",
        ok=True,
        message=f"{ctx.label} dry complete (no Mbps)",
    )


def stage_package(ctx: RunContext) -> StageResult:
    console.stage_start("Package dry summary")
    summary = {
        "mode": "AP",
        "dry_run": True,
        "type": ctx.label,
        "ok": not ctx.abort and all(r.ok or r.skipped for r in ctx.results),
        "stages": [
            {
                "stage": r.stage,
                "ok": r.ok,
                "skipped": r.skipped,
                "message": r.message,
            }
            for r in ctx.results
        ],
        "session_dir": str(ctx.session_dir),
        "type_dir": str(ctx.type_dir),
    }
    # Include this stage after write
    path = Path(ctx.type_dir) / "run_summary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    console.plain(f"Summary: {path}")
    return StageResult(
        stage="package",
        ok=True,
        message="Dry summary written",
        data={"summary": str(path)},
    )


def dry_handlers() -> dict[str, Any]:
    return {
        "artifacts": stage_artifacts,
        "environment": stage_environment,
        "commander": stage_commander,
        "flash_app": stage_flash_app,
        "flash_nwp": stage_flash_nwp,
        "sniffer": stage_sniffer,
        "dut_reach": stage_dut_reach,
        "peer_wifi": stage_peer_wifi,
        "iperf_server": stage_iperf_server,
        "iperf_client": stage_iperf_client,
        "tput_result": stage_tput_result,
        "package": stage_package,
    }
