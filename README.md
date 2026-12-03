# wifi-throughput-test-harness

Packaged SoftAP Wi‑Fi throughput lab automation (UDP/TCP TX/RX).

Legacy fallbacks live under `legacy_src/` (`tput_run.py`, `tput_jlink_smoke.py`).

## Layout

| Path | Purpose |
|------|---------|
| `config.py` | **Edit this** — Commander path, J-Link IP, `.out` / NWP paths, hosts, SSID, IPs |
| `run.py` | Live runner (flash, sniffer, RTT, iperf, peer Wi‑Fi, tar) |
| `run_dry.py` | Dry UX — probe/SSH checks + timers only |
| `src/` | Library modules (do not put lab IPs here) |
| `DESIGN.md` | Architecture + extension guide |

## Setup

```bash
cd wifi-throughput-test-harness
# edit config.py
pip3 install --user paramiko
```

On the iperf Linux peer, create an nmcli profile whose **name equals** `wifi_ssid`, with static `peer_server_ip` (e.g. `192.168.10.12/24`).

## Live run

```bash
python3 run.py --udp-tx --flash
python3 run.py --udp-rx --flash
python3 run.py --all                 # flash app each type; NWP once
python3 run.py --tcp-rx --flash --no-sniffer
python3 run.py --udp-tx --flash --no-peer-wifi
```

Artifacts: `config.output_dir` / `runs/<session>/` + one `.tar.gz` per session.

## Dry run

```bash
python3 run.py --help
python3 run_dry.py --udp-tx
python3 run_dry.py --all --quiet
```

Dry does **not** flash, start tcpdump, open RTT, or run iperf. It checks J-Link/`device info`, sniffer SSH+iface, and nmcli profile presence.

## Console

- `config.console_verbosity`: `"medium"` (default) or `"quiet"`
- `config.console_stream_live`: `False` (default) — flash/RTT/iperf/SSH bodies go to **log files only**; terminal shows stages + milestones + progress spinners
- `--quiet` / `--stream-live` on `run.py`
- During transfer: parallel progress line for **Throughput running** and **Linux iperf … running**
- Colors/spinner only when stdout is a TTY

## Modules (`src/`)

- `jlink.py` — Commander flash / RTT
- `remote_iperf.py`, `remote_sniffer.py`, `peer_wifi.py`
- `markers.py` — SoftAP / tput RTT markers
- `live_runner.py` — orchestration
- `console.py`, `stages.py`, `backend_dry.py` — dry UX

## Location

This package lives at `~/wifi-throughput-test-harness`.
Legacy scripts: `legacy_src/`.
