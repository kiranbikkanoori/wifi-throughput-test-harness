# wifi-throughput-test-harness

SoftAP **and** station (STA) Wi‑Fi throughput lab automation (UDP/TCP TX/RX).

Legacy fallbacks live under `legacy_src/` (`tput_run.py`, `tput_jlink_smoke.py`).

## Layout

| Path | Purpose |
|------|---------|
| `config.py` | **Edit this** — `COMMON` / `AP` / `STA` sections (Commander, hosts, IPs, `.out` paths) |
| `run.py` | Live runner (lab preflight, flash, sniffer, RTT, iperf, peer Wi‑Fi for AP, tar) |
| `run_dry.py` | Dry UX — probe/SSH checks + timers only |
| `src/` | Library modules (do not put lab IPs here) |
| `DESIGN.md` | Architecture + extension guide |

## Setup

```bash
cd wifi-throughput-test-harness
# edit config.py — COMMON, then AP and/or STA overlays
pip3 install --user paramiko
```

**AP mode:** on the iperf Linux peer, create an nmcli profile whose **name equals** `wifi_ssid`, with static `peer_server_ip`.

**STA mode:** DUT joins an external AP; Linux peer is on that LAN via **ethernet**. Same host can be iperf + sniffer (`sniffer_host` == `iperf_host`). Set `dut_ip`, `server_ip`, `dut_port`, `server_port`, and wireless `sniffer_iface`.

## Live run

Mode is required (`--ap` or `--sta`), then a type or suite:

```bash
python3 run.py --ap --udp-tx --flash
python3 run.py --sta --udp-rx --flash
python3 run.py --ap --sanity              # UDP/TCP × TX/RX
python3 run.py --sta --sanity --flash
python3 run.py --ap --suite               # same four types; NWP once
python3 run.py --sta --suite --no-sniffer
python3 run.py --ap --tcp-rx --flash --no-peer-wifi
```

Each live invocation runs **lab preflight** once (commander path, J‑Link IP, iperf/sniffer SSH, sniffer iface) before the first test.

Artifacts: `config.output_dir` / `runs/<session>/` + one `.tar.gz` per session.

## Dry run

```bash
python3 run.py --help
python3 run_dry.py --ap --udp-tx
python3 run_dry.py --sta --sanity --quiet
python3 run_dry.py --ap --suite --no-sniffer
```

Dry does **not** flash, start tcpdump, open RTT, or run iperf. It checks J-Link/`device info`, sniffer SSH+iface, and (AP) nmcli profile presence.

## Console

- `COMMON["console_verbosity"]`: `"medium"` (default) or `"quiet"`
- `COMMON["console_stream_live"]`: `False` (default) — flash/RTT/iperf/SSH bodies go to **log files only**
- `COMMON["console_transport"]`: `"rtt"` (default; VCOM later)
- `--quiet` / `--stream-live` on `run.py`

## Modules (`src/`)

- `preflight.py` — lab preflight (once per invocation)
- `jlink.py` — Commander flash / RTT
- `remote_iperf.py`, `remote_sniffer.py`, `peer_wifi.py` (AP associate only)
- `markers.py` — RTT marker parser
- `live_runner.py` — `run_ap_combo` / `run_sta_combo` / `run_sanity` / `run_suite`
- `console.py`, `stages.py`, `backend_dry.py` — dry UX

## Location

This package lives at `~/wifi-throughput-test-harness`.
Legacy scripts: `legacy_src/`.
