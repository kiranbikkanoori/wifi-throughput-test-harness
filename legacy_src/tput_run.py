#!/usr/bin/env python3
"""
Throughput runner — AP SoftAP combos
------------------------------------
Uses CONFIG from tput_jlink_smoke.py.

Fill app_out_udp_tx / udp_rx / tcp_tx / tcp_rx paths, then:

  python3 tput_run.py --all                 # ALL_TPUT_TYPES (UDP then TCP)
  python3 tput_run.py --tcp-tx --flash
  python3 tput_run.py --tcp-rx --flash
  python3 tput_run.py --udp-tx --flash

--all skips a type if its .out is missing/empty in CONFIG, and continues.
--all flashes each type's application. NWP firmware is flashed only on the
first type that actually runs; later types skip NWP.

Per type after flash: start sniffer (and TX iperf server) while DUT is halted,
then reset via RTT connect and run tput. Flash is not mixed into capture.

One lab session = one folder under tput_smoke_output/runs/ and one .tar.gz.
Types land in ap_udp_tx/, ap_udp_rx/, ... inside that folder.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import sys
import tarfile
import threading
import time
from datetime import datetime
from pathlib import Path

import tput_jlink_smoke as smoke

try:
    import paramiko
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "paramiko is required for remote iperf/sniffer SSH.\n"
        "  pip3 install --user paramiko"
    ) from exc


TPUT_TYPES = ("udp_tx", "udp_rx", "tcp_tx", "tcp_rx")

# What --all actually runs (skip missing .out).
ALL_TPUT_TYPES = ("udp_tx", "udp_rx", "tcp_tx", "tcp_rx")

APP_OUT_KEYS = {
    "udp_tx": "app_out_udp_tx",
    "udp_rx": "app_out_udp_rx",
    "tcp_tx": "app_out_tcp_tx",
    "tcp_rx": "app_out_tcp_rx",
}


# =============================================================================
# SSH helpers
# =============================================================================


def ssh_connect(host: str, user: str, password: str, *, port: int = 22) -> paramiko.SSHClient:
    smoke.log_info(f"SSH connect {user}@{host}:{port}")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=host,
        port=port,
        username=user,
        password=password,
        timeout=20,
        allow_agent=False,
        look_for_keys=False,
    )
    smoke.log_ok(f"SSH OK {user}@{host}")
    return client


def ssh_exec(
    client: paramiko.SSHClient,
    command: str,
    *,
    timeout: float = 60,
    get_pty: bool = False,
) -> tuple[int, str, str]:
    smoke.log_info(f"SSH exec: {command}")
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout, get_pty=get_pty)
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    code = stdout.channel.recv_exit_status()
    if out.strip():
        smoke.log("--- remote stdout ---")
        smoke.log(out.rstrip())
    if err.strip():
        smoke.log("--- remote stderr ---")
        smoke.log(err.rstrip())
    smoke.log_info(f"SSH exit={code}")
    return code, out, err


# =============================================================================
# Marker parsing
# =============================================================================


TPUT_CFG_RE = re.compile(
    r"TPUT\|CFG\s+"
    r"MODE=(?P<mode>\S+)\s+"
    r"TYPE=(?P<type>\S+)\s+"
    r"SSID=(?P<ssid>\S+)\s+"
    r"CHAN=(?P<chan>\S+)\s+"
    r"SEC=(?P<sec>\S+)\s+"
    r"IP=(?P<ip>\S+)"
)

MBPS_RE = re.compile(
    r"Throughput achieved @\s+(?P<mbps>\d+\.\d+)\s+Mbps in\s+(?P<sec>\d+\.\d+)\s+sec",
    re.IGNORECASE,
)


class ApTputState:
    def __init__(self, tput_type: str) -> None:
        self.tput_type = tput_type  # udp_tx / udp_rx / ...
        self.label = tput_type.upper()  # UDP_TX
        self.lock = threading.Lock()
        self.cfg: dict = {}
        self.ap_started = False
        self.client_connected = False
        self.listening = False
        self.tput_started = False
        self.tput_finished = False
        self.tput_completed = False
        self.mbps: str | None = None
        self.duration_sec: str | None = None
        self.done = threading.Event()
        self.cfg_ready = threading.Event()
        # RX: start iperf client after DUT is listening
        self.iperf_client_go = threading.Event()
        # SoftAP up → bring up saved peer Wi-Fi profile on iperf host
        self.ap_ready = threading.Event()

    def on_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return

        m = TPUT_CFG_RE.search(text)
        if m:
            self.cfg = m.groupdict()
            smoke.log_ok(f"Parsed TPUT|CFG: {self.cfg}")
            self.cfg_ready.set()

        if "AP started" in text:
            self.ap_started = True
            smoke.log_ok("Marker: AP started")
            self.ap_ready.set()

        if "Remote Client connected" in text:
            self.client_connected = True
            smoke.log_ok("Marker: Remote Client connected")

        if "Listening on Local Port" in text:
            self.listening = True
            smoke.log_ok("Marker: Listening on Local Port")
            if self.tput_type.endswith("_rx"):
                self.iperf_client_go.set()

        start_key = f"{self.label} Throughput test start"
        finish_key = f"{self.label} Throughput test finished"
        if start_key in text:
            self.tput_started = True
            smoke.log_ok(f"Marker: {start_key}")
            if self.tput_type.endswith("_rx"):
                self.iperf_client_go.set()

        if finish_key in text:
            self.tput_finished = True
            smoke.log_ok(f"Marker: {finish_key}")

        mb = MBPS_RE.search(text)
        if mb:
            self.mbps = mb.group("mbps")
            self.duration_sec = mb.group("sec")
            smoke.log_ok(f"Marker: Throughput achieved @ {self.mbps} Mbps")

        if "Throughput test completed" in text:
            self.tput_completed = True
            smoke.log_ok("Marker: Throughput test completed")
            self.done.set()

        if self.mbps and self.tput_finished:
            self.done.set()


# =============================================================================
# Remote iperf / sniffer
# =============================================================================


class RemoteIperf:
    """Hold SSH session open for iperf server or client; capture stdout."""

    def __init__(self) -> None:
        self.client: paramiko.SSHClient | None = None
        self.channel: paramiko.Channel | None = None
        self._buf = bytearray()
        self._reader: threading.Thread | None = None
        self._stop_reader = threading.Event()
        self.pid: str = ""
        self.role = "server"

    def start(self, out_dir: Path, cmd: str, *, role: str = "server") -> None:
        cfg = smoke.CONFIG
        self.role = role
        self.client = ssh_connect(cfg["iperf_host"], cfg["iperf_user"], cfg["iperf_password"])
        smoke.log_step("I1", f"Start remote iperf ({role})")
        smoke.log_info(f"Command: {cmd}")

        ssh_exec(
            self.client,
            "bash -lc " + shlex.quote("killall -9 iperf 2>/dev/null || true"),
            timeout=20,
        )

        assert self.client.get_transport() is not None
        ch = self.client.get_transport().open_session()
        ch.get_pty()
        ch.exec_command(cmd)
        self.channel = ch
        self._stop_reader.clear()
        self._buf.clear()

        def _pump() -> None:
            assert self.channel is not None
            while not self._stop_reader.is_set():
                if self.channel.recv_ready():
                    chunk = self.channel.recv(4096)
                    if not chunk:
                        break
                    self._buf.extend(chunk)
                    sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                    sys.stdout.flush()
                elif self.channel.exit_status_ready():
                    break
                else:
                    time.sleep(0.2)

        self._reader = threading.Thread(target=_pump, daemon=True)
        self._reader.start()
        time.sleep(1.0)

        _, vout, _ = ssh_exec(
            self.client,
            "bash -lc " + shlex.quote("pgrep -ax iperf || true"),
            timeout=20,
        )
        alive = False
        for ln in (vout or "").splitlines():
            parts = ln.split()
            if len(parts) >= 2 and parts[1] == "iperf":
                alive = True
                self.pid = parts[0]
                break

        banner = self._buf.decode("utf-8", errors="replace")
        if role == "server" and "Server listening" in banner:
            smoke.log_ok("iperf banner: Server listening")
        if role == "client" and ("Client connecting" in banner or "connected with" in banner.lower()):
            smoke.log_ok("iperf client connected / connecting")

        if role == "server" and not alive:
            smoke.log_fail(
                f"iperf server did not stay up.\nOutput:\n{banner or '(none)'}\n"
                f"pgrep:\n{(vout or '').strip() or '(none)'}"
            )
            raise SystemExit(1)
        if alive:
            smoke.log_ok(f"iperf {role} running (pid={self.pid})")
        elif role == "client":
            # Client may be very short-lived; still OK if banner present
            smoke.log_warn("iperf client pid not seen yet — continuing (will capture session output)")

    def stop(self, out_dir: Path) -> None:
        smoke.log_step("I2", "Stop remote iperf + save log")
        self._stop_reader.set()
        if self.client is not None:
            ssh_exec(
                self.client,
                "bash -lc " + shlex.quote("killall -9 iperf 2>/dev/null || true"),
                timeout=20,
            )
        if self.channel is not None:
            try:
                self.channel.close()
            except Exception:
                pass
            if self._reader:
                self._reader.join(timeout=2)
            try:
                while self.channel is not None and self.channel.recv_ready():
                    self._buf.extend(self.channel.recv(4096))
            except Exception:
                pass
            self.channel = None
        if self.client is not None:
            self.client.close()
            self.client = None

        text = self._buf.decode("utf-8", errors="replace")
        # Canonical name for packaging
        path = out_dir / "iperf_linux.log"
        path.write_text(text, encoding="utf-8")
        # Legacy aliases
        (out_dir / "iperf.log").write_text(text, encoding="utf-8")
        (out_dir / "iperf_server.log").write_text(text, encoding="utf-8")
        if not text.strip():
            smoke.log_warn("iperf log is empty")
        else:
            smoke.log_ok(f"iperf (linux) log saved ({len(text)} bytes): {path}")


class RemoteSniffer:
    """Hold SSH+sudo tcpdump open for the whole run."""

    def __init__(self) -> None:
        self.client: paramiko.SSHClient | None = None
        self.channel: paramiko.Channel | None = None
        self.started = False
        self.pcap = "/tmp/tput_capture.pcap"
        self._banner = ""

    def start(self, channel: str) -> None:
        cfg = smoke.CONFIG
        iface = cfg["sniffer_iface"]
        self.pcap = cfg.get("sniffer_remote_pcap") or "/tmp/tput_capture.pcap"
        password = cfg["sniffer_password"]
        smoke.log_step("S1", f"Start sniffer on {iface} channel={channel}")
        self.client = ssh_connect(cfg["sniffer_host"], cfg["sniffer_user"], password)

        prep = (
            "killall tcpdump 2>/dev/null || true; "
            f"rm -f {shlex.quote(self.pcap)}; "
        )
        if channel.upper() != "NA" and channel.isdigit():
            prep += (
                f"iwconfig {shlex.quote(iface)} channel {shlex.quote(channel)} 2>/dev/null || "
                f"iw dev {shlex.quote(iface)} set channel {shlex.quote(channel)} 2>/dev/null || true; "
            )
        ssh_exec(
            self.client,
            f"echo {shlex.quote(password)} | sudo -S -p '' bash -lc {shlex.quote(prep)}",
            timeout=30,
            get_pty=True,
        )

        assert self.client.get_transport() is not None
        ch = self.client.get_transport().open_session()
        ch.get_pty()
        dump_cmd = (
            f"echo {shlex.quote(password)} | sudo -S -p '' "
            f"tcpdump -i {shlex.quote(iface)} -U -w {shlex.quote(self.pcap)}"
        )
        smoke.log_info(f"Remote tcpdump (held open): -i {iface} -w {self.pcap}")
        ch.exec_command(dump_cmd)
        self.channel = ch
        time.sleep(1.5)

        if ch.recv_ready():
            self._banner = ch.recv(4096).decode("utf-8", errors="replace")
            smoke.log(self._banner.rstrip())

        _, vout, _ = ssh_exec(
            self.client,
            "bash -lc " + shlex.quote("pgrep -ax tcpdump || true"),
            timeout=20,
        )
        alive = False
        for ln in (vout or "").splitlines():
            parts = ln.split()
            if len(parts) >= 2 and parts[1] == "tcpdump":
                alive = True
                smoke.log_ok(f"tcpdump running (pid={parts[0]})")
                break

        _, lout, _ = ssh_exec(
            self.client,
            f"echo {shlex.quote(password)} | sudo -S -p '' bash -lc "
            + shlex.quote(f"ls -la {self.pcap} 2>&1 || true"),
            timeout=20,
            get_pty=True,
        )
        if not alive or "No such file" in (lout or ""):
            smoke.log_fail(
                "Sniffer did not start properly.\n"
                f"banner:\n{self._banner or '(none)'}\n"
                f"pgrep:\n{(vout or '').strip() or '(none)'}\n"
                f"ls:\n{(lout or '').strip() or '(none)'}"
            )
            raise SystemExit(1)

        self.started = True
        smoke.log_ok(f"Sniffer capturing to {self.pcap}")

    def stop(self, out_dir: Path) -> None:
        if not self.client or not self.started:
            return
        cfg = smoke.CONFIG
        password = cfg["sniffer_password"]
        smoke.log_step("S2", "Stop sniffer + fetch pcap")

        if self.channel is not None:
            try:
                try:
                    self.channel.send("\x03")
                except Exception:
                    pass
                time.sleep(0.3)
                try:
                    self.channel.close()
                except Exception:
                    pass
            finally:
                self.channel = None

        ssh_exec(
            self.client,
            f"echo {shlex.quote(password)} | sudo -S -p '' bash -lc "
            + shlex.quote("killall -9 tcpdump 2>/dev/null || true"),
            timeout=20,
            get_pty=True,
        )
        time.sleep(0.5)
        ssh_exec(
            self.client,
            f"echo {shlex.quote(password)} | sudo -S -p '' bash -lc "
            + shlex.quote(f"chmod a+r {self.pcap} 2>/dev/null || true; ls -la {self.pcap}"),
            timeout=20,
            get_pty=True,
        )

        local = out_dir / "sniffer_capture.pcap"
        fetched_ok = False
        try:
            sftp = self.client.open_sftp()
            sftp.get(self.pcap, str(local))
            sftp.close()
            size = local.stat().st_size
            fetched_ok = True
            if size == 0:
                smoke.log_warn(f"pcap fetched but empty: {local}")
            else:
                smoke.log_ok(f"pcap saved ({size} bytes): {local.resolve()}")
        except Exception as exc:
            smoke.log_warn(f"Could not fetch pcap ({exc}). Left on sniffer at {self.pcap}")

        # Delete remote sniffer capture only after a successful local copy
        if fetched_ok:
            pcap_q = shlex.quote(self.pcap)
            inner = (
                f"rm -f {pcap_q} /tmp/tput_tcpdump.log; "
                f"ls {pcap_q} 2>&1 || echo REMOTE_PCAP_DELETED"
            )
            ssh_exec(
                self.client,
                f"echo {shlex.quote(password)} | sudo -S -p '' bash -lc {shlex.quote(inner)}",
                timeout=30,
                get_pty=True,
            )
            smoke.log_ok(f"Deleted remote sniffer file {self.pcap}")
        else:
            smoke.log_warn(f"Remote pcap NOT deleted (fetch failed): {self.pcap}")

        self.client.close()
        self.client = None
        self.started = False


# =============================================================================
# Run
# =============================================================================


def lookup_app_out(tput_type: str) -> tuple[str, Path | None]:
    """Return (CONFIG key, path) if the .out exists; path is None if missing/empty."""
    key = APP_OUT_KEYS[tput_type]
    raw = (smoke.CONFIG.get(key) or "").strip()
    if not raw:
        return key, None
    p = Path(raw)
    if not p.exists():
        return key, None
    return key, p


def select_app_out(tput_type: str) -> Path:
    key, p = lookup_app_out(tput_type)
    if p is None:
        raw = (smoke.CONFIG.get(key) or "").strip()
        if not raw:
            raise SystemExit(
                f"[FAIL] CONFIG['{key}'] is empty. Set the path for AP {tput_type.upper()} .out"
            )
        raise SystemExit(f"[FAIL] {key} not found: {raw}")
    smoke.CONFIG["app_out"] = str(p)
    smoke.CONFIG["rtt_blockaddress"] = ""  # re-resolve from this ELF
    smoke.log_ok(f"Using {key} = {p}")
    return p


def format_iperf_cmd(template: str, **kwargs: object) -> str:
    return template.format(**kwargs)


def is_tx_type(tput_type: str) -> bool:
    return tput_type.endswith("_tx")


def is_rx_type(tput_type: str) -> bool:
    return tput_type.endswith("_rx")


def iperf_server_template(tput_type: str) -> str:
    cfg = smoke.CONFIG
    if tput_type.startswith("tcp"):
        return cfg.get("iperf_tcp_server_cmd") or "iperf -s -i 1 -p {port}"
    return cfg.get("iperf_udp_server_cmd") or "iperf -s -i 1 -p {port} -u"


def iperf_client_template(tput_type: str) -> str:
    cfg = smoke.CONFIG
    if tput_type.startswith("tcp"):
        return cfg.get("iperf_tcp_client_cmd") or (
            "iperf -c {dut_ip} -p {port} -t {duration} -i 1"
        )
    return cfg.get("iperf_udp_client_cmd") or (
        "iperf -c {dut_ip} -u -p {port} -t {duration} -i 1 -b {rate}"
    )


def _peer_wifi_ssh() -> paramiko.SSHClient:
    cfg = smoke.CONFIG
    return ssh_connect(cfg["iperf_host"], cfg["iperf_user"], cfg["iperf_password"])


def _peer_wifi_settings() -> tuple[str, str, str]:
    """
    SSID / iface / expected IPv4 from CONFIG (not hardcoded).
    nmcli profile name on the peer must match wifi_ssid.
    """
    cfg = smoke.CONFIG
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


def make_session_dir(label: str = "ap_tput") -> Path:
    """One folder per lab session: output_dir/runs/<name>_<label>_<timestamp>/"""
    cfg = smoke.CONFIG
    base = Path(cfg.get("output_dir") or "./tput_smoke_output") / "runs"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = (cfg.get("run_name") or "").strip()
    parts = [p for p in (name, label, stamp) if p]
    session_dir = base / "_".join(parts)
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir


def type_artifact_dir(session_dir: Path, tput_type: str) -> Path:
    """Per-type subfolder inside the session (ap_udp_tx, ap_udp_rx, ...)."""
    out_dir = session_dir / f"ap_{tput_type}"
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
    if rtt_size < 200 and not state.cfg and not state.ap_started:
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
    if state.listening and is_rx_type(state.tput_type) and not state.mbps:
        return "Listening seen but no throughput result — check iperf_linux.log / peer Wi-Fi"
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

    cfg = smoke.CONFIG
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
        "app_out": smoke.CONFIG.get("app_out"),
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
        smoke.step_environment(out_dir)
        commander = smoke.resolve_commander()
        smoke.step_commander_version(commander)

        # Stage F: flash only. DUT stays halted so sniffer can arm before bring-up.
        if do_flash:
            smoke.flash_application(commander, log_path=flash_app_log)
            summary["flash_app_log"] = str(flash_app_log)
            if flash_nwp:
                smoke.flash_nwp_firmware(commander, log_path=flash_nwp_log)
                summary["flash_nwp_log"] = str(flash_nwp_log)
            else:
                smoke.log_info("NWP flash skipped (already programmed this --all / session)")
            smoke.PRELIM_FACTS["last_flash_ok"] = True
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
                iperf.start(out_dir, cmd, role="client")
                iperf_started = True
            except Exception as exc:
                smoke.log_warn(f"iperf client start failed: {exc}")

        wifi_watcher = threading.Thread(target=peer_wifi_watch, daemon=True)
        watcher = threading.Thread(target=iperf_rx_watch, daemon=True)
        wifi_watcher.start()
        watcher.start()

        timeout = int(cfg.get("run_timeout_seconds") or 180)
        smoke.log_step("R1", f"Reset + RTT capture + live parse (max {timeout}s)")
        idle = max(timeout, 60)
        rtt_block = smoke.resolve_rtt_blockaddress()
        summary["rtt_blockaddress"] = rtt_block
        rc = smoke.run_console_with_timeout(
            smoke._rtt_cmd(commander, idle_timeout=idle, noreset=False),
            log_path=log_path,
            seconds=timeout,
            on_line=state.on_line,
            stop_event=state.done,
        )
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
            smoke.log_ok(
                f"AP {tput_type.upper()} result: {state.mbps} Mbps "
                f"(duration {state.duration_sec}s)"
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
            raw = (smoke.CONFIG.get(key) or "").strip() or "(empty CONFIG path)"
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


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="AP throughput runner (UDP/TCP TX/RX)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--udp-tx", action="store_true", help="Run AP UDP_TX (Linux iperf -s -u)")
    g.add_argument("--udp-rx", action="store_true", help="Run AP UDP_RX (Linux iperf -c -u -b 100M)")
    g.add_argument("--tcp-tx", action="store_true", help="Run AP TCP_TX (Linux iperf -s)")
    g.add_argument("--tcp-rx", action="store_true", help="Run AP TCP_RX (Linux iperf -c)")
    g.add_argument(
        "--all",
        action="store_true",
        help=f"Run ALL_TPUT_TYPES in order ({', '.join(ALL_TPUT_TYPES)}); skip missing .out",
    )
    # back-compat
    g.add_argument("--run-ap-udp-tx", action="store_true", help=argparse.SUPPRESS)
    p.add_argument(
        "--flash",
        action="store_true",
        help="Flash application (and NWP on a single-type run) before that type",
    )
    p.add_argument("--no-sniffer", action="store_true", help="Skip remote sniffer")
    p.add_argument(
        "--no-peer-wifi",
        action="store_true",
        help="Skip nmcli connection up on iperf host after SoftAP is up",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    peer_wifi = not args.no_peer_wifi
    if args.all:
        return run_all(use_sniffer=not args.no_sniffer, peer_wifi=peer_wifi)

    if args.udp_tx or args.run_ap_udp_tx:
        t = "udp_tx"
    elif args.udp_rx:
        t = "udp_rx"
    elif args.tcp_tx:
        t = "tcp_tx"
    else:
        t = "tcp_rx"

    session_dir = make_session_dir(f"ap_{t}")
    smoke.log_info(f"Session folder: {session_dir.resolve()}")
    rc = run_ap_combo(
        t,
        do_flash=args.flash,
        flash_nwp=args.flash,
        use_sniffer=not args.no_sniffer,
        peer_wifi=peer_wifi,
        session_dir=session_dir,
    )
    try:
        tar_run_folder(session_dir)
    except Exception as exc:
        smoke.log_warn(f"Session tar failed: {exc}")
    smoke.log_ok(f"Session folder: {session_dir.resolve()}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
