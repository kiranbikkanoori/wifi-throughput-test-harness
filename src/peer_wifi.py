"""Peer Wi-Fi nmcli associate helpers."""
from __future__ import annotations

import re
import shlex
import time
from pathlib import Path

import config
import paramiko

from src import logutil as smoke
from src.ssh_util import ssh_connect, ssh_exec

def _peer_wifi_ssh() -> paramiko.SSHClient:
    cfg = config.CONFIG
    return ssh_connect(cfg["iperf_host"], cfg["iperf_user"], cfg["iperf_password"])


def _peer_wifi_settings() -> tuple[str, str, str]:
    """
    SSID / iface / expected IPv4 from CONFIG (not hardcoded).
    nmcli profile name on the peer must match wifi_ssid.
    """
    cfg = config.CONFIG
    ssid = str(cfg.get("wifi_ssid") or "").strip()
    iface = str(cfg.get("peer_wifi_iface") or "wlp0s20f3").strip()
    expect_ip = str(cfg.get("peer_server_ip") or "").strip()
    if not ssid:
        raise RuntimeError("CONFIG wifi_ssid empty — cannot nmcli connect")
    if not iface:
        raise RuntimeError("CONFIG peer_wifi_iface empty")
    if not expect_ip:
        raise RuntimeError("CONFIG peer_server_ip empty — needed to verify static IP")
    return ssid, iface, expect_ip


def peer_wifi_disconnect(
    client: paramiko.SSHClient,
    *,
    iface: str,
) -> tuple[int, str]:
    """
    Drop whatever is active on the Wi-Fi iface only (never touches ethernet).
    Reusable: STA runs / SoftAP re-associate / cleanup.
    """
    iface_q = shlex.quote(iface)
    # Read active connection name on this device, disconnect device, then down that con.
    cmd = (
        f"ACT=$(nmcli -t -f GENERAL.CONNECTION device show {iface_q} 2>/dev/null "
        f"| cut -d: -f2- | head -n1); "
        f"echo ACTIVE_BEFORE:$ACT; "
        f"nmcli device disconnect {iface_q} 2>/dev/null || true; "
        f"if [ -n \"$ACT\" ] && [ \"$ACT\" != '--' ]; then "
        f"  nmcli connection down \"$ACT\" 2>/dev/null || true; "
        f"fi; "
        f"echo DISCONNECT_DONE; "
        f"nmcli -t -f GENERAL.STATE,GENERAL.CONNECTION device show {iface_q} || true"
    )
    smoke.log_step("W0", f"Peer Wi-Fi disconnect iface={iface}")
    code, stdout, stderr = ssh_exec(client, "bash -lc " + shlex.quote(cmd), timeout=40)
    return code, (stdout + stderr).strip()


def peer_wifi_connect(
    client: paramiko.SSHClient,
    *,
    ssid: str,
    iface: str,
    wait_sec: int = 45,
) -> tuple[int, str]:
    """
    Activate the already-saved nmcli profile named ssid on iface.
    Does not create the profile or change IP settings.
    """
    ssid_q = shlex.quote(ssid)
    iface_q = shlex.quote(iface)
    cmd = (
        f"nmcli device wifi rescan ifname {iface_q} 2>/dev/null || true; "
        f"sleep 2; "
        f"nmcli -w {int(wait_sec)} connection up {ssid_q} ifname {iface_q}; "
        f"echo UP_EXIT:$?; "
        f"ip -4 -o addr show dev {iface_q} || true; "
        f"nmcli -t -f GENERAL.STATE,GENERAL.CONNECTION device show {iface_q} || true"
    )
    smoke.log_step("W1", f"Peer Wi-Fi connect profile={ssid!r} iface={iface}")
    code, stdout, stderr = ssh_exec(
        client, "bash -lc " + shlex.quote(cmd), timeout=wait_sec + 30
    )
    return code, (stdout + stderr).strip()


def peer_wifi_verify_ip(text: str, *, expect_ip: str, iface: str) -> bool:
    """True if iface got expect_ip (e.g. 192.168.10.12) in ip/nmcli output."""
    # ip -o addr lines look like: 3: wlp0s20f3    inet 192.168.10.12/24 ...
    if re.search(
        rf"\b{re.escape(iface)}\b.*\binet\s+{re.escape(expect_ip)}(?:/\d+)?\b",
        text,
    ):
        return True
    if re.search(rf"\binet\s+{re.escape(expect_ip)}(?:/\d+)?\b", text):
        return True
    return False


def peer_wifi_associate(out_dir: Path | None = None) -> dict:
    """
    Full peer associate for SoftAP runs (reusable entry point):
      1) disconnect anything on peer_wifi_iface
      2) nmcli connection up <wifi_ssid> ifname <peer_wifi_iface>
      3) require peer_server_ip on that iface

    Profile must already exist on iperf_host (static IP configured once by hand).
    SSID comes from CONFIG['wifi_ssid'] — change SoftAP SSID in CONFIG (and
    matching nmcli profile name on the NUC), not in this function.
    """
    ssid, iface, expect_ip = _peer_wifi_settings()
    result: dict = {
        "ssid": ssid,
        "iface": iface,
        "expect_ip": expect_ip,
        "ok": False,
    }
    client = _peer_wifi_ssh()
    chunks: list[str] = []
    try:
        _c0, t0 = peer_wifi_disconnect(client, iface=iface)
        chunks.append("=== disconnect ===\n" + t0)

        time.sleep(1)

        _c1, t1 = peer_wifi_connect(client, ssid=ssid, iface=iface)
        chunks.append("=== connect ===\n" + t1)

        text = "\n".join(chunks)
        activated = (
            "successfully activated" in t1.lower()
            or "UP_EXIT:0" in t1
            or "GENERAL.STATE:100 (connected)" in t1
        )
        ip_ok = peer_wifi_verify_ip(t1, expect_ip=expect_ip, iface=iface)
        result["activated"] = bool(activated)
        result["ip_ok"] = bool(ip_ok)
        result["ok"] = bool(activated and ip_ok)
        result["output"] = text[-4000:]

        if out_dir is not None:
            log_path = out_dir / "peer_wifi_connect.log"
            log_path.write_text(text + "\n", encoding="utf-8")
            result["log"] = str(log_path)

        if result["ok"]:
            smoke.log_ok(
                f"Peer Wi-Fi associated: {ssid} on {iface} with {expect_ip}"
            )
        elif activated and not ip_ok:
            smoke.log_warn(
                f"Peer associated to {ssid} but IP is not {expect_ip} — "
                "check nmcli profile ipv4.addresses / peer_server_ip"
            )
        else:
            smoke.log_warn(
                f"Peer Wi-Fi associate failed for {ssid!r} on {iface}. "
                "Profile name must match CONFIG wifi_ssid; SoftAP must be up."
            )
        return result
    finally:
        try:
            client.close()
        except Exception:
            pass


# Back-compat alias used by the SoftAP watcher
def peer_wifi_connect_once(out_dir: Path) -> dict:
    return peer_wifi_associate(out_dir)
