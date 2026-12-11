"""
Lab configuration — edit this file for paths, IPs, SSIDs, and run options.

Layout:
  COMMON  — shared probe, NWP, artifacts, UX
  AP      — SoftAP mode overlay
  STA     — station mode overlay

Call select_mode("ap"|"sta") before a run (run.py / run_dry.py do this).
Modules read config.CONFIG after the merge.
"""

from __future__ import annotations

from typing import Literal

WifiMode = Literal["ap", "sta"]

COMMON = {
    # --- Commander / DUT probe ---
    "commander_path": r"/home/kibikkan/chip_setup/commander",
    "jlink_ip": "10.207.20.187",
    "device": "SiWG353M001ENT",
    "speed": "1000",
    "nwp_bin": r"/mnt/c/debug/nwp_fw_flash.bin",
    "nwp_address": "0x11200000",

    # RTT (default console transport; vcom later)
    "console_transport": "rtt",
    "rtt_noreset": True,
    "rtt_blockaddress": "",
    "rtt_idle_timeout_seconds": 3600,
    "endmarker": "",

    # Artifacts
    "output_dir": r"./tput_smoke_output",
    "run_name": "",

    # Operator console: "quiet" | "medium"
    "console_verbosity": "medium",
    # If True, dump Commander flash/RTT, iperf, and SSH bodies to the terminal.
    "console_stream_live": False,

    "run_timeout_seconds": 180,
    "iperf_duration_sec": 30,
    "iperf_udp_client_rate": "100M",
    "iperf_udp_server_cmd": "iperf -s -i 1 -p {port} -u",
    "iperf_udp_client_cmd": "iperf -c {dut_ip} -u -p {port} -t {duration} -i 1 -b {rate}",
    "iperf_tcp_server_cmd": "iperf -s -i 1 -p {port}",
    "iperf_tcp_client_cmd": "iperf -c {dut_ip} -p {port} -t {duration} -i 1",
}

AP = {
    # Per-throughput SoftAP app binaries
    "app_out_udp_tx": r"/mnt/c/debug/bin_files/ap_tput_soc_udp_tx.out",
    "app_out_udp_rx": r"/mnt/c/debug/bin_files/ap_tput_soc_udp_rx.out",
    "app_out_tcp_tx": r"/mnt/c/debug/bin_files/ap_tput_soc_tcp_tx.out",
    "app_out_tcp_rx": r"/mnt/c/debug/bin_files/ap_tput_soc_tcp_rx.out",
    "app_out": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc.out",

    # Remote iperf peer (often Wi-Fi associated to DUT SoftAP)
    "iperf_host": "10.207.19.216",
    "iperf_user": "kiran",
    "iperf_password": "test123",
    "iperf_port": 5005,

    # Sniffer (may be a separate host)
    "sniffer_host": "10.207.20.57",
    "sniffer_user": "test",
    "sniffer_password": "test123",
    "sniffer_iface": "wlp0s20f3",
    "sniffer_remote_pcap": "/tmp/tput_capture.pcap",
    "sniffer_channel": "11",

    # SoftAP / peer Wi-Fi (nmcli profile name must match wifi_ssid)
    "wifi_channel": "11",
    "wifi_ssid": "EVEREST_SOCKET_AP",
    "dut_ap_ip": "192.168.10.10",
    "peer_server_ip": "192.168.10.12",
    "peer_wifi_iface": "wlp0s20f3",
    "peer_wifi_connect": True,
}

STA = {
    # Per-throughput STA app binaries (edit paths for your STA .out files)
    "app_out_udp_tx": r"/mnt/c/debug/bin_files/sta_tput_soc_udp_tx.out",
    "app_out_udp_rx": r"/mnt/c/debug/bin_files/sta_tput_soc_udp_rx.out",
    "app_out_tcp_tx": r"/mnt/c/debug/bin_files/sta_tput_soc_tcp_tx.out",
    "app_out_tcp_rx": r"/mnt/c/debug/bin_files/sta_tput_soc_tcp_rx.out",
    "app_out": r"/mnt/c/debug/bin_files/sta_tput_soc_udp_tx.out",

    # Linux peer on ethernet to the same AP LAN (iperf + sniffer on this host)
    "iperf_host": "10.207.19.216",
    "iperf_user": "kiran",
    "iperf_password": "test123",

    # IPs / ports used by harness now (CFG parse/cross-check later)
    "dut_ip": "192.168.10.10",
    "server_ip": "192.168.10.12",
    "dut_port": 5005,
    "server_port": 5005,
    # Aliases so shared helpers can fall back consistently
    "iperf_port": 5005,

    # Sniffer on the same Linux box; wireless iface for tcpdump only
    "sniffer_host": "10.207.19.216",
    "sniffer_user": "kiran",
    "sniffer_password": "test123",
    "sniffer_iface": "wlp0s20f3",
    "sniffer_remote_pcap": "/tmp/tput_capture_sta.pcap",
    "sniffer_channel": "11",
    "wifi_channel": "11",
}

# Mutable runtime config — select_mode() replaces contents in-place so
# modules that hold a reference to CONFIG (e.g. jlink.CONFIG) stay current.
CONFIG: dict = {**COMMON, **AP, "wifi_mode": "ap"}


def select_mode(mode: WifiMode) -> dict:
    """Merge COMMON + AP|STA into CONFIG (in-place). Returns CONFIG."""
    if mode not in ("ap", "sta"):
        raise ValueError(f"wifi mode must be 'ap' or 'sta', got {mode!r}")
    overlay = AP if mode == "ap" else STA
    merged = {**COMMON, **overlay, "wifi_mode": mode}
    CONFIG.clear()
    CONFIG.update(merged)
    return CONFIG


def current_mode() -> WifiMode:
    m = str(CONFIG.get("wifi_mode") or "ap").lower()
    return "sta" if m == "sta" else "ap"
