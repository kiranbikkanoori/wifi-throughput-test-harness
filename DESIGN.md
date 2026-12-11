# SoftAP + STA Throughput Automation — Design Document

**Package:** `~/wifi-throughput-test-harness`  
**Scope:** SoftAP and station (STA) Wi‑Fi throughput lab automation (UDP/TCP × TX/RX)

Use this document when adding features: find the **concern**, the **module**, and the **extension point** before editing.

---

## 1. Purpose

Automate a throughput lab run end-to-end:

1. **Lab preflight** (once per invocation) — config host reachability  
2. Flash DUT application (and optionally NWP) via Silicon Labs Commander over network J‑Link  
3. Arm remote air sniffer (`tcpdump`)  
4. Reset DUT and capture RTT boot / throughput markers  
5. **AP only:** associate Linux peer Wi‑Fi (`nmcli`) once SoftAP is up  
6. Drive remote `iperf` (server for DUT TX, client for DUT RX)  
7. Collect logs + pcap into a per-session folder and `.tar.gz`

Two entry points share `config.py` after `select_mode("ap"|"sta")`:

| Entry | Role |
|-------|------|
| `run.py` | **Live** — preflight, flash, sniffer, RTT, peer Wi‑Fi (AP), iperf, package |
| `run_dry.py` | **Dry** — reachability + timers only |

Legacy monoliths live under `legacy_src/` (reference only; do not extend).

---

## 2. Lab topology (actors)

### SoftAP mode

```text
┌─────────────────────┐     Commander (--ip)      ┌──────────────────┐
│  Operator host      │ ─────────────────────────►│  DUT + J-Link    │
│  run.py / run_dry   │◄──── RTT console ─────────│  SoftAP + iperf  │
└─────────┬───────────┘                           └────────┬─────────┘
          │ SSH (paramiko)                                  │ Wi‑Fi SoftAP
          ├──────────────────► iperf peer host ─────────────┘
          │                    (nmcli + iperf)
          └──────────────────► sniffer host
                               (tcpdump → pcap)
```

### Station mode

```text
┌─────────────────────┐     Commander (--ip)      ┌──────────────────┐
│  Operator host      │ ─────────────────────────►│  DUT + J-Link    │
│  run.py / run_dry   │◄──── RTT console ─────────│  STA + iperf     │
└─────────┬───────────┘                           └────────┬─────────┘
          │ SSH                                            │ joins
          └──────────────────► Linux peer (eth) ─── AP ────┘
                               iperf + sniffer (wifi iface)
```

**Assumptions:**

- Direction naming is **DUT-centric**: `*_tx` = DUT transmits; `*_rx` = DUT receives  
- **AP:** SoftAP SSID matches `wifi_ssid`; peer has pre-created nmcli profile; DUT IP = `dut_ap_ip`  
- **STA:** External AP; Linux on same LAN via ethernet; harness uses `dut_ip`, `server_ip`, `dut_port`, `server_port` (CFG parse later)  
- Console transport default = RTT (`console_transport`); VCOM later  

---

## 3. Package layout

```text
wifi-throughput-test-harness/
├── DESIGN.md
├── README.md
├── config.py          ← COMMON + AP + STA + select_mode()
├── run.py             ← live CLI (--ap|--sta + type|--sanity|--suite)
├── run_dry.py         ← dry CLI
├── src/
│   ├── types.py
│   ├── stages.py      ← mode-aware stage_plan()
│   ├── backend_dry.py
│   ├── live_runner.py ← run_ap_combo / run_sta_combo / run_suite / run_sanity
│   ├── preflight.py   ← lab preflight (once per invocation)
│   ├── app_select.py
│   ├── jlink.py
│   ├── markers.py
│   ├── iperf_cmds.py
│   ├── remote_iperf.py
│   ├── remote_sniffer.py
│   ├── peer_wifi.py   ← AP only
│   ├── packaging.py
│   ├── console.py
│   └── …
├── legacy_src/
└── tput_smoke_output/
```

**Rule:** Lab-specific values stay in `config.py`. Modules read `config.CONFIG` after `select_mode()`.

---

## 4. Architecture overview

### 4.1 Config merge

```text
select_mode("ap"|"sta") → CONFIG = {**COMMON, **AP|STA, wifi_mode}
```

`CONFIG` is updated **in-place** so `jlink.CONFIG` aliases stay valid.

### 4.2 Two backends, mode-specific live paths

| Mode | Dry | Live |
|------|-----|------|
| AP | `stage_plan(..., wifi_mode="ap")` includes `peer_wifi` | `run_ap_combo` |
| STA | `stage_plan(..., wifi_mode="sta")` omits `peer_wifi` | `run_sta_combo` |

Dry and live may drift slightly; that is accepted until a live stage backend exists.

### 4.3 Lab preflight (once per invocation)

`src/preflight.py` → `run_lab_preflight()`:

1. Commander path exists  
2. J-Link IP reachable  
3. iperf host IP + SSH  
4. Sniffer host IP + SSH (deduped if same as iperf)  
5. Sniffer wireless iface present (if sniffer enabled)  

Latch: `_PREFLIGHT_PASSED` so `--sanity` / `--suite` do not re-check.

**Deferred:** flash once + parse CFG prints + cross-check SSID/IP.

### 4.4 Live timing — SoftAP

```text
1. Lab preflight (once)
2. Flash app (--halt)  [optional --flash on directed; always on sanity/suite]
3. Flash NWP (--noreset)  [once per suite]
4. Start sniffer (DUT still halted)
5. TX only: start Linux iperf server
6. Watchers: peer_wifi on "AP started"; RX iperf client on Listening
7. RTT connect WITH reset
8. On completed / Mbps → stop RTT
9. Stop iperf + sniffer; package
```

### 4.5 Live timing — STA

```text
1. Lab preflight (once)
2. Flash app / NWP (same policy)
3. Start sniffer on wireless iface (same Linux host OK)
4. TX only: start Linux iperf server on server_port
5. RX watcher: iperf client → dut_ip:dut_port after Listening
6. RTT reset (DUT joins AP, then starts tput)
7. Stop on throughput markers; package
```

No nmcli peer Wi‑Fi stage in STA.

### 4.6 CLI

```text
python3 run.py (--ap|--sta) (--udp-tx|--udp-rx|--tcp-tx|--tcp-rx|--sanity|--suite) [flags]
```

| Flag | Meaning |
|------|---------|
| `--sanity` | UDP/TCP × TX/RX |
| `--suite` | Same four types (replaces bare `--all`) |
| `--flash` | Directed single-type flash (sanity/suite always flash) |
| `--no-peer-wifi` | AP only |

### 4.7 Marker-driven control plane

Shared success/stop markers (AP and STA orchestration):

| Marker / pattern | Effect |
|------------------|--------|
| `TPUT\|CFG …` | Fill `cfg` (parse/cross-check later for STA fields) |
| `AP started` | AP only → peer Wi‑Fi watcher |
| `Listening on Local Port` | RX → `iperf_client_go` |
| `{TYPE} Throughput test start/finished` | Progress / RX go |
| `Throughput achieved @ X Mbps…` | Capture Mbps |
| `Throughput test completed` | `done` → close RTT |

**Firmware (STA apps):** print SSID, security, DUT MAC, DUT IP, server IP (TX+RX), ports — harness cross-check later.

---

## 5. Module responsibilities

| Concern | Primary module(s) |
|---------|-------------------|
| Mode merge | `config.select_mode` |
| CLI | `run.py`, `run_dry.py` |
| Lab preflight | `src/preflight.py` |
| SoftAP live | `live_runner.run_ap_combo` |
| STA live | `live_runner.run_sta_combo` |
| Suites | `live_runner.run_sanity` / `run_suite` |
| iperf IPs/ports | `iperf_cmds` (`dut_ip_from_cfg`, `server_listen_port`, …) |
| Peer nmcli | `peer_wifi.py` (AP only) |
| Packaging labels | `packaging.type_artifact_dir(..., wifi_mode=)` |

---

## 6. Configuration surface (`config.py`)

| Dict | Keys |
|------|------|
| `COMMON` | commander, jlink, device, nwp, RTT, output, verbosity, `console_transport`, iperf cmd templates, timeouts |
| `AP` | SoftAP `.out`s, iperf/sniffer hosts, `wifi_ssid`, `dut_ap_ip`, `peer_server_ip`, peer wifi iface |
| `STA` | STA `.out`s, `dut_ip`, `server_ip`, `dut_port`, `server_port`, sniffer (often same host), `sniffer_iface` |

**Security note:** Passwords live in plaintext in `config.py`.

---

## 7. Artifacts

```text
{output_dir}/runs/[run_name_]<ap|sta>_<type|sanity|tput>[_dry]_YYYYMMDD_HHMMSS/
  <ap|sta>_<type>/
    flash_app.log / flash_nwp.log
    rtt_capture_<ap|sta>_<type>.log
    application_rtt.log
    iperf_linux.log
    peer_wifi_connect.log   ← AP only
    sniffer_capture.pcap
    run_summary.json
  session_summary.json      ← sanity/suite (per-type ok, mbps, duration_sec)
{same}.tar.gz
```

`session_summary.json` `results` example:

```json
"udp_tx": { "ok": true, "status": "ok", "mbps": "55.58", "duration_sec": "30.000",
            "failure_reason": null }
```

---

## 8. Extension guide

### 8.1 Config-only knob

Edit the right dict (`COMMON` / `AP` / `STA`); keep keys stable for callers.

### 8.2 New suite membership

Extend `SANITY_TPUT_TYPES` or add a new tuple + CLI flag; reuse `run_suite`.

### 8.3 CFG cross-check (planned)

Flash/boot once in preflight, parse CFG line, compare to `dut_ip` / SSID / ports; fail fast.

### 8.4 VCOM console (planned)

Branch on `console_transport` in jlink/live_runner; default remains RTT.

### 8.5 Failure intelligence (planned)

Detect “connect failed” / “server not found” in RTT and abort early.

---

## 9. Current capabilities vs gaps

### Supported

- SoftAP and STA modes  
- Four types + `--sanity` + `--suite`  
- Lab preflight v1 (IP/SSH/iface) once per invocation  
- Optional sniffer; AP peer Wi‑Fi  
- Session tar  

### Gaps / deferred

| Gap | Notes |
|-----|-------|
| CFG print cross-check | Later preflight stage |
| VCOM | `console_transport` reserved |
| Connect-failed early abort | Timeout only today |
| Live on `run_stage_plan` | Dry/live can drift |
| Mbps golden thresholds | Success = markers seen |
| Unit tests | None in package |

---

## 10. Quick reference — live call graph

```text
run.py
  └─ select_mode(ap|sta)
       ├─ run_sanity / run_suite
       │    └─ preflight once → run_ap_combo | run_sta_combo (preflight skipped)
       └─ directed → preflight → run_ap_combo | run_sta_combo → tar
run_dry.py
  └─ select_mode → stages.run_stage_plan(backend_dry)
```

---

*Keep this map updated when modes or CLI change.*
