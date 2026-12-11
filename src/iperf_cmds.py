"""iperf command templates."""
from __future__ import annotations

from typing import Any

import config


def format_iperf_cmd(template: str, **kwargs: object) -> str:
    return template.format(**kwargs)


def is_tx_type(tput_type: str) -> bool:
    return tput_type.endswith("_tx")


def is_rx_type(tput_type: str) -> bool:
    return tput_type.endswith("_rx")


def dut_ip_from_cfg(cfg: dict[str, Any] | None = None) -> str:
    """DUT IP: STA uses dut_ip; AP uses dut_ap_ip."""
    c = cfg if cfg is not None else config.CONFIG
    return str(c.get("dut_ip") or c.get("dut_ap_ip") or "").strip()


def peer_ip_from_cfg(cfg: dict[str, Any] | None = None) -> str:
    """Linux peer / server IP on the DUT LAN: STA server_ip; AP peer_server_ip."""
    c = cfg if cfg is not None else config.CONFIG
    return str(c.get("server_ip") or c.get("peer_server_ip") or "").strip()


def server_listen_port(cfg: dict[str, Any] | None = None) -> int:
    """Port Linux iperf server listens on (DUT TX connects here)."""
    c = cfg if cfg is not None else config.CONFIG
    return int(c.get("server_port") or c.get("iperf_port") or 5005)


def client_target_port(cfg: dict[str, Any] | None = None) -> int:
    """Port Linux iperf client connects to on the DUT (DUT RX listening)."""
    c = cfg if cfg is not None else config.CONFIG
    return int(c.get("dut_port") or c.get("iperf_port") or 5005)


def iperf_server_template(tput_type: str) -> str:
    cfg = config.CONFIG
    if tput_type.startswith("tcp"):
        return cfg.get("iperf_tcp_server_cmd") or "iperf -s -i 1 -p {port}"
    return cfg.get("iperf_udp_server_cmd") or "iperf -s -i 1 -p {port} -u"


def iperf_client_template(tput_type: str) -> str:
    cfg = config.CONFIG
    if tput_type.startswith("tcp"):
        return cfg.get("iperf_tcp_client_cmd") or (
            "iperf -c {dut_ip} -p {port} -t {duration} -i 1"
        )
    return cfg.get("iperf_udp_client_cmd") or (
        "iperf -c {dut_ip} -u -p {port} -t {duration} -i 1 -b {rate}"
    )


def iperf_format_kwargs(
    tput_type: str,
    *,
    cfg: dict[str, Any] | None = None,
    dut_ip_override: str | None = None,
) -> dict[str, object]:
    """Build format kwargs for TX server or RX client templates."""
    c = cfg if cfg is not None else config.CONFIG
    duration = int(c.get("iperf_duration_sec") or 30)
    rate = str(c.get("iperf_udp_client_rate") or "100M")
    dut_ip = (dut_ip_override or dut_ip_from_cfg(c)).strip()
    if is_tx_type(tput_type):
        port = server_listen_port(c)
    else:
        port = client_target_port(c)
    return dict(port=port, dut_ip=dut_ip, duration=duration, rate=rate)
