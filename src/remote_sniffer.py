"""Remote tcpdump sniffer."""
from __future__ import annotations

import shlex
import time
from pathlib import Path

import config
import paramiko

from src import logutil as smoke
from src.ssh_util import ssh_connect, ssh_exec

class RemoteSniffer:
    """Hold SSH+sudo tcpdump open for the whole run."""

    def __init__(self) -> None:
        self.client: paramiko.SSHClient | None = None
        self.channel: paramiko.Channel | None = None
        self.started = False
        self.pcap = "/tmp/tput_capture.pcap"
        self._banner = ""

    def start(self, channel: str) -> None:
        cfg = config.CONFIG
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
        cfg = config.CONFIG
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
