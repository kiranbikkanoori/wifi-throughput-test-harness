"""iperf command templates."""
from __future__ import annotations

import config


def format_iperf_cmd(template: str, **kwargs: object) -> str:
    return template.format(**kwargs)


def is_tx_type(tput_type: str) -> bool:
    return tput_type.endswith("_tx")


def is_rx_type(tput_type: str) -> bool:
    return tput_type.endswith("_rx")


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
