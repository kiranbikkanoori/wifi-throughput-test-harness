"""
Lab configuration — edit this file for paths, IPs, SSIDs, and run options.
Used by run.py (live) and run_dry.py (dry UX).
"""

CONFIG = {
    # --- Commander / DUT probe ---
    "commander_path": r"/home/kibikkan/chip_setup/commander",
    "jlink_ip": "10.207.20.187",
    "device": "SiWG353M001ENT",
    "speed": "1000",

    # Per-throughput AP app binaries
    "app_out_udp_tx": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc_udp_tx.out",
    "app_out_udp_rx": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc_udp_rx.out",
    "app_out_tcp_tx": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc_tcp_tx.out",
    "app_out_tcp_rx": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc_tcp_rx_2.out",
    "app_out": r"/mnt/c/debug/bin_files/wifi_ap_throughput_siwx3xx_soc.out",
    "nwp_bin": r"/mnt/c/debug/nwp_fw_flash.bin",
    "nwp_address": "0x11200000",

    # RTT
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
    # Default False: those go to log files; console shows stages + milestones only.
    "console_stream_live": False,

    # --- Remote iperf peer ---
    "iperf_host": "10.207.19.216",
    "iperf_user": "kiran",
    "iperf_password": "test123",
    "iperf_port": 5005,
    "iperf_duration_sec": 30,
    "iperf_udp_server_cmd": "iperf -s -i 1 -p {port} -u",
    "iperf_udp_client_cmd": "iperf -c {dut_ip} -u -p {port} -t {duration} -i 1 -b {rate}",
    "iperf_udp_client_rate": "100M",
    "iperf_tcp_server_cmd": "iperf -s -i 1 -p {port}",
    "iperf_tcp_client_cmd": "iperf -c {dut_ip} -p {port} -t {duration} -i 1",

    # --- Sniffer ---
    "sniffer_host": "10.207.20.57",
    "sniffer_user": "test",
    "sniffer_password": "test123",
    "sniffer_iface": "wlp0s20f3",
    "sniffer_remote_pcap": "/tmp/tput_capture.pcap",
    "run_timeout_seconds": 180,

    # SoftAP / peer Wi-Fi (nmcli profile name must match wifi_ssid)
    "wifi_channel": "11",
    "wifi_ssid": "EVEREST_SOCKET_AP",
    "dut_ap_ip": "192.168.10.10",
    "peer_server_ip": "192.168.10.12",
    "peer_wifi_iface": "wlp0s20f3",
    "peer_wifi_connect": True,
    "sniffer_channel": "11",
}
