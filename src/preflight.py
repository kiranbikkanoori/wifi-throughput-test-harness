"""Lab preflight — once-per-invocation reachability checks before live tests."""
from __future__ import annotations

import socket
import subprocess
from pathlib import Path
from typing import Any

import config

from src import console

try:
    import paramiko
except ImportError:  # pragma: no cover
    paramiko = None  # type: ignore

# Process-local: skip re-runs within --sanity / --suite / multi-type loops
_PREFLIGHT_PASSED = False
_PREFLIGHT_RESULT: dict[str, Any] | None = None


def reset_preflight_state() -> None:
    """Test helper — clear the once-per-invocation latch."""
    global _PREFLIGHT_PASSED, _PREFLIGHT_RESULT
    _PREFLIGHT_PASSED = False
    _PREFLIGHT_RESULT = None


def preflight_already_passed() -> bool:
    return _PREFLIGHT_PASSED


def _check_commander(cfg: dict[str, Any]) -> tuple[bool, str]:
    raw = Path(str(cfg.get("commander_path") or "").strip())
    if not raw:
        return False, "commander_path empty"
    if raw.is_file():
        return True, f"commander ok: {raw}"
    for name in ("commander", "commander.exe"):
        cand = raw / name
        if cand.is_file():
            return True, f"commander ok: {cand}"
    if raw.exists():
        return True, f"commander path exists: {raw}"
    return False, f"commander_path not found: {raw}"


def _host_reachable(host: str, *, timeout: float = 2.0) -> tuple[bool, str]:
    host = (host or "").strip()
    if not host:
        return False, "host empty"
    # Prefer ICMP when available; fall back to TCP/22
    try:
        r = subprocess.run(
            ["ping", "-c", "1", "-W", "2", host],
            capture_output=True,
            text=True,
            timeout=timeout + 2,
        )
        if r.returncode == 0:
            return True, f"{host} reachable (ping)"
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        with socket.create_connection((host, 22), timeout=timeout):
            return True, f"{host} reachable (tcp/22)"
    except OSError as exc:
        return False, f"{host} not reachable: {exc}"


def _ssh_ok(host: str, user: str, password: str, *, label: str) -> tuple[bool, str]:
    if paramiko is None:
        return False, "paramiko not installed (pip3 install --user paramiko)"
    host = (host or "").strip()
    if not host:
        return False, f"{label}: host empty"
    try:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            hostname=host,
            port=22,
            username=str(user),
            password=str(password),
            timeout=15,
            allow_agent=False,
            look_for_keys=False,
        )
        client.close()
        return True, f"{label} SSH ok ({host})"
    except Exception as exc:
        return False, f"{label} SSH failed ({host}): {exc}"


def _sniffer_iface_ok(
    host: str, user: str, password: str, iface: str
) -> tuple[bool, str]:
    if paramiko is None:
        return False, "paramiko not installed"
    iface = (iface or "").strip()
    if not iface:
        return False, "sniffer_iface empty"
    try:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            hostname=host,
            port=22,
            username=str(user),
            password=str(password),
            timeout=15,
            allow_agent=False,
            look_for_keys=False,
        )
        cmd = f"ip link show {iface} >/dev/null 2>&1 || iwconfig {iface} >/dev/null 2>&1"
        _stdin, stdout, stderr = client.exec_command(cmd, timeout=20)
        code = stdout.channel.recv_exit_status()
        client.close()
        if code == 0:
            return True, f"sniffer iface {iface!r} present on {host}"
        return False, f"sniffer iface {iface!r} missing on {host}"
    except Exception as exc:
        return False, f"sniffer iface check failed: {exc}"


def run_lab_preflight(
    *,
    use_sniffer: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """
    Lab preflight v1: commander path, J-Link IP, iperf SSH, sniffer SSH/iface.
    Runs once per process unless force=True. Raises SystemExit on failure.
    """
    global _PREFLIGHT_PASSED, _PREFLIGHT_RESULT

    if _PREFLIGHT_PASSED and not force:
        console.stage_ok("Lab preflight already passed this session — skip")
        assert _PREFLIGHT_RESULT is not None
        return _PREFLIGHT_RESULT

    cfg = config.CONFIG
    mode = str(cfg.get("wifi_mode") or "ap").upper()
    console.stage_start(f"Lab preflight ({mode})")
    checks: list[dict[str, Any]] = []

    def _record(name: str, ok: bool, message: str) -> None:
        checks.append({"check": name, "ok": ok, "message": message})
        if ok:
            console.stage_ok(f"{name}: {message}")
        else:
            console.stage_fail(f"{name}: {message}")

    ok, msg = _check_commander(cfg)
    _record("commander", ok, msg)

    jlink = str(cfg.get("jlink_ip") or "").strip()
    ok, msg = _host_reachable(jlink)
    _record("jlink_ip", ok, msg)

    iperf_host = str(cfg.get("iperf_host") or "").strip()
    ok, msg = _host_reachable(iperf_host)
    _record("iperf_host_ip", ok, msg)

    ok, msg = _ssh_ok(
        iperf_host,
        str(cfg.get("iperf_user") or ""),
        str(cfg.get("iperf_password") or ""),
        label="iperf",
    )
    _record("iperf_ssh", ok, msg)

    sniffer_host = str(cfg.get("sniffer_host") or "").strip()
    same_as_iperf = sniffer_host == iperf_host and bool(sniffer_host)

    if use_sniffer:
        if same_as_iperf:
            _record("sniffer_host_ip", True, f"{sniffer_host} same as iperf — skip duplicate ping")
            # Reuse SSH success if iperf SSH passed
            iperf_ssh_ok = next(
                (c["ok"] for c in checks if c["check"] == "iperf_ssh"), False
            )
            _record(
                "sniffer_ssh",
                iperf_ssh_ok,
                "same host as iperf" if iperf_ssh_ok else "iperf SSH failed — sniffer blocked",
            )
        else:
            ok, msg = _host_reachable(sniffer_host)
            _record("sniffer_host_ip", ok, msg)
            ok, msg = _ssh_ok(
                sniffer_host,
                str(cfg.get("sniffer_user") or ""),
                str(cfg.get("sniffer_password") or ""),
                label="sniffer",
            )
            _record("sniffer_ssh", ok, msg)

        # Iface check (uses sniffer credentials)
        sniffer_ssh_ok = next(
            (c["ok"] for c in checks if c["check"] == "sniffer_ssh"), False
        )
        if sniffer_ssh_ok:
            ok, msg = _sniffer_iface_ok(
                sniffer_host,
                str(cfg.get("sniffer_user") or ""),
                str(cfg.get("sniffer_password") or ""),
                str(cfg.get("sniffer_iface") or ""),
            )
            _record("sniffer_iface", ok, msg)
        else:
            _record("sniffer_iface", False, "skipped — sniffer SSH failed")
    else:
        _record("sniffer", True, "skipped (--no-sniffer)")

    failed = [c for c in checks if not c["ok"]]
    result = {
        "ok": not failed,
        "mode": cfg.get("wifi_mode"),
        "checks": checks,
        "failed": [c["check"] for c in failed],
    }

    if failed:
        names = ", ".join(c["check"] for c in failed)
        raise SystemExit(
            f"[FAIL] Lab preflight failed: {names}. "
            "Fix config / lab connectivity before running tests."
        )

    _PREFLIGHT_PASSED = True
    _PREFLIGHT_RESULT = result
    console.stage_ok("Lab preflight passed")
    return result
