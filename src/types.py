"""Shared types for throughput lab stage plans."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal

WifiMode = Literal["ap", "sta"]

TputType = Literal["udp_tx", "udp_rx", "tcp_tx", "tcp_rx"]

ALL_TPUT_TYPES: tuple[TputType, ...] = ("udp_tx", "udp_rx", "tcp_tx", "tcp_rx")

# Sanity suite: UDP/TCP × TX/RX
SANITY_TPUT_TYPES: tuple[TputType, ...] = ("udp_tx", "udp_rx", "tcp_tx", "tcp_rx")
APP_OUT_KEYS: dict[TputType, str] = {
    "udp_tx": "app_out_udp_tx",
    "udp_rx": "app_out_udp_rx",
    "tcp_tx": "app_out_tcp_tx",
    "tcp_rx": "app_out_tcp_rx",
}

StageId = Literal[
    "artifacts",
    "environment",
    "commander",
    "flash_app",
    "flash_nwp",
    "sniffer",
    "dut_reach",
    "peer_wifi",
    "iperf_server",
    "iperf_client",
    "tput_result",
    "package",
]


@dataclass
class StageResult:
    stage: str
    ok: bool
    skipped: bool = False
    message: str = ""
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunContext:
    tput_type: TputType
    cfg: dict[str, Any]
    session_dir: Any  # Path
    type_dir: Any  # Path
    use_sniffer: bool = True
    use_peer_wifi: bool = True
    flash_nwp: bool = True
    wifi_mode: WifiMode = "ap"
    # Filled as stages run
    results: list[StageResult] = field(default_factory=list)
    abort: bool = False

    @property
    def is_tx(self) -> bool:
        return self.tput_type.endswith("_tx")

    @property
    def is_rx(self) -> bool:
        return self.tput_type.endswith("_rx")

    @property
    def is_sta(self) -> bool:
        return self.wifi_mode == "sta"

    @property
    def label(self) -> str:
        return self.tput_type.upper()

    @property
    def mode_label(self) -> str:
        return self.wifi_mode.upper()


StageHandler = Callable[[RunContext], StageResult]
