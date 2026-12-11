"""RTT / SoftAP marker parsing for AP throughput runs."""
from __future__ import annotations

import re
import threading

from src import console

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

CLIENT_MAC_RE = re.compile(
    r"Remote Client connected:\s*(?P<mac>.+)$",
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
        self.client_mac: str | None = None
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
        # Parallel progress: set when transfer is underway
        self.tput_busy = threading.Event()

    def on_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return

        m = TPUT_CFG_RE.search(text)
        if m:
            self.cfg = m.groupdict()
            mode = (self.cfg.get("mode") or "AP").upper()
            console.milestone(
                f"{mode} cfg · SSID={self.cfg.get('ssid')} CHAN={self.cfg.get('chan')} "
                f"IP={self.cfg.get('ip')} TYPE={self.cfg.get('type')}"
            )
            self.cfg_ready.set()

        if "AP started" in text:
            self.ap_started = True
            console.milestone("AP interface up")
            self.ap_ready.set()

        if "Remote Client connected" in text:
            self.client_connected = True
            mm = CLIENT_MAC_RE.search(text)
            self.client_mac = (mm.group("mac").strip() if mm else text)
            console.milestone(f"Client connected · {self.client_mac}")

        if "Listening on Local Port" in text:
            self.listening = True
            console.milestone("DUT listening (server ready)")
            if self.tput_type.endswith("_rx"):
                self.iperf_client_go.set()

        start_key = f"{self.label} Throughput test start"
        finish_key = f"{self.label} Throughput test finished"
        if start_key in text:
            self.tput_started = True
            self.tput_busy.set()
            console.milestone(f"{start_key}")
            if self.tput_type.endswith("_rx"):
                self.iperf_client_go.set()

        if finish_key in text:
            self.tput_finished = True
            console.milestone(finish_key)

        mb = MBPS_RE.search(text)
        if mb:
            self.mbps = mb.group("mbps")
            self.duration_sec = mb.group("sec")
            console.throughput_result(
                f"{self.label}: {self.mbps} Mbps  ({self.duration_sec}s)"
            )

        if "Throughput test completed" in text:
            self.tput_completed = True
            console.milestone("Throughput test completed")
            self.done.set()

        if self.mbps and self.tput_finished:
            self.done.set()
