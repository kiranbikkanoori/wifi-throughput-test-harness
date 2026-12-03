"""Remote iperf (held SSH session)."""
from __future__ import annotations

import shlex
import sys
import threading
import time
from pathlib import Path

import config
import paramiko

from src import logutil as smoke
from src.ssh_util import ssh_connect, ssh_exec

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
        cfg = config.CONFIG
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
            from src import console as cons

            echo = cons.stream_live_enabled()
            assert self.channel is not None
            while not self._stop_reader.is_set():
                if self.channel.recv_ready():
                    chunk = self.channel.recv(4096)
                    if not chunk:
                        break
                    self._buf.extend(chunk)
                    if echo:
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

