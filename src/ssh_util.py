"""SSH helpers for remote iperf / sniffer / peer Wi-Fi."""
from __future__ import annotations

try:
    import paramiko
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "paramiko is required for remote iperf/sniffer SSH.\n"
        "  pip3 install --user paramiko"
    ) from exc

from src import console
from src import logutil as log


def ssh_connect(host: str, user: str, password: str, *, port: int = 22) -> paramiko.SSHClient:
    log.log_info(f"SSH connect {user}@{host}:{port}")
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
    log.log_ok(f"SSH OK {user}@{host}")
    return client


def ssh_exec(
    client: paramiko.SSHClient,
    command: str,
    *,
    timeout: float = 60,
    get_pty: bool = False,
) -> tuple[int, str, str]:
    # Full command / remote dumps only when console_stream_live
    if console.stream_live_enabled():
        log.log_info(f"SSH exec: {command}")
    else:
        console.detail(f"SSH exec: {command[:80]}…" if len(command) > 80 else f"SSH exec: {command}")
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout, get_pty=get_pty)
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    code = stdout.channel.recv_exit_status()
    if console.stream_live_enabled():
        if out.strip():
            log.log("--- remote stdout ---")
            log.log(out.rstrip())
        if err.strip():
            log.log("--- remote stderr ---")
            log.log(err.rstrip())
        log.log_info(f"SSH exit={code}")
    return code, out, err
