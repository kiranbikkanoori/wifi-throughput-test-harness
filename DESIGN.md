# SoftAP Throughput Automation — Design Document

**Status:** Draft for review (no code changes yet)  
**Package:** `~/wifi-throughput-test-harness`  
**Scope:** SoftAP Wi‑Fi throughput lab automation (UDP/TCP × TX/RX)

Use this document when adding features: find the **concern**, the **module**, and the **extension point** before editing.

---

## 1. Purpose

Automate a SoftAP throughput lab run end-to-end:

1. Flash DUT application (and optionally NWP) via Silicon Labs Commander over network J‑Link  
2. Arm remote air sniffer (`tcpdump`)  
3. Reset DUT and capture RTT boot / SoftAP / throughput markers  
4. Associate Linux peer Wi‑Fi (`nmcli`) once SoftAP is up  
5. Drive remote `iperf` (server for DUT TX, client for DUT RX)  
6. Collect logs + pcap into a per-session folder and `.tar.gz`

Two entry points share `config.py`:

| Entry | Role |
|-------|------|
| `run.py` | **Live** — flash, sniffer, RTT, peer Wi‑Fi, iperf, package |
| `run_dry.py` | **Dry** — reachability + timers only (rehearses UX / stage plan) |

Legacy monoliths live under `legacy_src/` (reference only; do not extend).

---

## 2. Lab topology (actors)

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

**Assumptions baked into the design:**

- SoftAP SSID in firmware matches `config.wifi_ssid`  
- Peer has a **pre-created** nmcli profile whose **name equals** `wifi_ssid`, with static `peer_server_ip`  
- DUT SoftAP IP is `dut_ap_ip`  
- Direction naming is **DUT-centric**: `*_tx` = DUT transmits; `*_rx` = DUT receives  

---

## 3. Package layout

```text
wifi-throughput-test-harness/
├── DESIGN.md          ← this file
├── README.md          ← operator quick start
├── config.py          ← ALL lab paths/IPs/secrets/options (edit here)
├── run.py             ← live CLI
├── run_dry.py         ← dry CLI
├── src/               ← library (no lab IPs)
│   ├── types.py       ← TputType, StageId, RunContext
│   ├── stages.py      ← stage_plan() + run_stage_plan()  [dry today]
│   ├── backend_dry.py ← dry StageHandlers
│   ├── live_runner.py ← live orchestration (threaded, not stage-plan)
│   ├── app_select.py  ← per-type .out selection
│   ├── jlink.py       ← Commander flash / RTT / ELF RTT symbol
│   ├── markers.py     ← ApTputState RTT line parser
│   ├── iperf_cmds.py  ← TX/RX templates from CONFIG
│   ├── remote_iperf.py
│   ├── remote_sniffer.py
│   ├── peer_wifi.py
│   ├── ssh_util.py
│   ├── packaging.py   ← session dirs, finalize logs, tar, diagnose
│   ├── console.py     ← operator UX (stages, spinner, Mbps banner)
│   └── logutil.py     ← thin bridge to console for live modules
├── legacy_src/        ← frozen originals
└── tput_smoke_output/ ← default artifacts (git-ignored locally)
```

**Rule:** Lab-specific values stay in `config.py`. Modules under `src/` read `config.CONFIG`; they must not hardcode IPs/SSIDs/paths.

---

## 4. Architecture overview

### 4.1 Two backends, one conceptual pipeline

The **intended** stage sequence is defined once in `src/stages.py` → `stage_plan()`:

```text
artifacts → environment → commander → flash_app → flash_nwp
  → [sniffer?] → dut_reach → [peer_wifi?]
  → iperf_server (TX) | iperf_client (RX)
  → tput_result → package
```

| Mode | How stages run |
|------|----------------|
| **Dry** | `run_dry.py` builds `RunContext`, calls `run_stage_plan(ctx, dry_handlers())` |
| **Live** | `run.py` → `live_runner.run_ap_combo()` — **procedural + threads**; same *logical* order, not the stage runner |

**Important asymmetry (extension implication):**  
Adding a stage to `stage_plan()` + `backend_dry.py` does **not** automatically change live behavior. Live must be updated in `live_runner.py` (and helpers) separately until a live stage backend exists.

### 4.2 Live run timing (critical)

Live ordering is deliberate so air capture and TX servers are ready before DUT bring-up:

```text
1. Environment + Commander version
2. Flash app (--halt)  [optional --flash]
3. Flash NWP (--noreset)  [optional; once per --all]
4. Start sniffer (DUT still halted)
5. TX only: start Linux iperf server
6. Start watcher threads:
     - peer_wifi_watch  waits for "AP started"
     - iperf_rx_watch   waits for Listening / RX start (RX only)
7. RTT connect WITHOUT --noreset  → resets DUT, streams markers
8. On "Throughput test completed" (or Mbps + finished) → stop RTT
9. Stop iperf + sniffer; finalize logs; write run_summary.json
10. Tar session folder (CLI / --all)
```

### 4.3 Direction roles

| Type | DUT role | Linux peer | Trigger to start peer traffic |
|------|----------|------------|-------------------------------|
| `udp_tx` / `tcp_tx` | Client → peer | **Server** before RTT | Armed before reset |
| `udp_rx` / `tcp_rx` | Server | **Client** after Listening | RTT markers set `iperf_client_go` |

Templates: `src/iperf_cmds.py` + keys in `config.py` (`iperf_*_cmd`).

### 4.4 Marker-driven control plane

`src/markers.py` → `ApTputState.on_line()` parses RTT lines and sets events:

| Marker / pattern | Effect |
|------------------|--------|
| `TPUT\|CFG MODE=… TYPE=… SSID=… CHAN=… SEC=… IP=…` | Fill `cfg`; milestone |
| `AP started` | `ap_ready` → peer Wi‑Fi watcher |
| `Remote Client connected` | Client connected milestone |
| `Listening on Local Port` | RX: `iperf_client_go` |
| `{TYPE} Throughput test start` | `tput_busy`; RX also `iperf_client_go` |
| `Throughput achieved @ X Mbps in Y sec` | Capture Mbps |
| `Throughput test completed` / Mbps+finished | `done` → close RTT early |

**Firmware contract:** Changing SoftAP log strings requires updating `markers.py` (and often `diagnose_run_failure()`).

---

## 5. Module responsibilities (where to edit)

| Concern | Primary module(s) | Notes |
|---------|-------------------|-------|
| CLI flags | `run.py`, `run_dry.py` | Keep flags mirrored where behavior is shared |
| Paths / IPs / durations / SSID | `config.py` only | |
| New throughput type (`udp_tx`… style) | `types.py`, `app_select.py`, `config.py`, both CLIs, `live_runner` / dry | Also iperf templates + markers label |
| Stage order (dry) | `stages.py` | |
| Dry stage behavior | `backend_dry.py` | |
| Live orchestration | `live_runner.py` | Flash/sniffer/RTT/watchers/cleanup |
| Flash / RTT / ELF `_SEGGER_RTT` | `jlink.py` | |
| RTT string parsing | `markers.py` | |
| iperf command strings | `iperf_cmds.py` + `config.py` | |
| Remote iperf SSH session | `remote_iperf.py` | |
| tcpdump / pcap fetch | `remote_sniffer.py` | |
| nmcli associate | `peer_wifi.py` | Profile must pre-exist |
| SSH connect/exec | `ssh_util.py` | |
| Session dirs / tar / failure text | `packaging.py` | |
| Console UX | `console.py` | |
| Per-type `.out` selection | `app_select.py` | Sets `CONFIG["app_out"]` |

---

## 6. Configuration surface (`config.py`)

Grouped by concern:

| Group | Keys |
|-------|------|
| Probe | `commander_path`, `jlink_ip`, `device`, `speed` |
| Binaries | `app_out_udp_tx/rx`, `app_out_tcp_tx/rx`, `app_out`, `nwp_bin`, `nwp_address` |
| RTT | `rtt_noreset`, `rtt_blockaddress`, `rtt_idle_timeout_seconds`, `endmarker` |
| Artifacts / UX | `output_dir`, `run_name`, `console_verbosity`, `console_stream_live` |
| iperf peer | `iperf_host/user/password/port`, `iperf_duration_sec`, cmd templates, `iperf_udp_client_rate` |
| Sniffer | `sniffer_host/user/password/iface`, `sniffer_remote_pcap`, `sniffer_channel` |
| SoftAP / peer | `wifi_channel`, `wifi_ssid`, `dut_ap_ip`, `peer_server_ip`, `peer_wifi_iface`, `peer_wifi_connect` |
| Timeouts | `run_timeout_seconds` |

**Security note:** Passwords currently live in plaintext in `config.py`. Any future secrets store should keep the same CONFIG keys so callers do not change.

---

## 7. Artifacts

Per session:

```text
{output_dir}/runs/[run_name_]ap_<type>[_dry]_YYYYMMDD_HHMMSS/
  ap_<type>/
    flash_app.log
    flash_nwp.log
    rtt_capture_ap_<type>.log
    application_rtt.log      ← normalized copy
    iperf_linux.log          ← canonical remote iperf
    iperf.log / iperf_server.log  ← aliases
    peer_wifi_connect.log
    sniffer_capture.pcap
    run_summary.json
  session_summary.json       ← --all only
{same}.tar.gz                ← live session package
```

`run_summary.json` (live) records flash flags, SoftAP cfg from RTT, milestone booleans, Mbps, `failure_reason`, and artifact paths. Dry summaries list stage results instead of Mbps.

---

## 8. Extension guide — how to add features

Use this checklist so new work lands in the right place.

### 8.1 Add a config-only knob (duration, rate, channel, SSID, host)

1. Add key + default to `config.py`  
2. Read it where the behavior already exists (usually already via `CONFIG.get`)  
3. Document in README / this §6  
4. No new module unless logic grows beyond a few lines  

### 8.2 Add a CLI flag that toggles an existing stage

Example: `--no-sniffer`, `--no-peer-wifi`, `--flash`

1. Add argparse flag in `run.py` and/or `run_dry.py`  
2. Pass into `run_ap_combo(...)` / `RunContext`  
3. Dry: `stage_plan(..., use_sniffer=…)` already gates optional stages  
4. Live: branch inside `live_runner.py` (sniffer/peer already gated)  

### 8.3 Add a new SoftAP throughput type (e.g. another binary variant)

1. Extend `TputType` + `ALL_TPUT_TYPES` + `APP_OUT_KEYS` in `types.py`  
2. Add `app_out_<type>` in `config.py`  
3. Wire CLI mutually exclusive flags in `run.py` / `run_dry.py`  
4. Confirm iperf templates still apply (UDP vs TCP via `startswith("tcp")`)  
5. Confirm firmware RTT strings match `{TYPE} Throughput test start/finished` (`markers.py` uses `tput_type.upper()`)  
6. Dry: usually works via stage plan once type is known  
7. Live: `run_ap_combo` / `run_all` already iterate `ALL_TPUT_TYPES`  

### 8.4 Add a new pipeline stage (e.g. pre-check, post-parse, power measure)

**Dry path (required for UX parity):**

1. Add id to `StageId` in `types.py`  
2. Insert into `stage_plan()` in `stages.py` (order matters)  
3. Implement `stage_<id>(ctx) -> StageResult` in `backend_dry.py`  
4. Register in `dry_handlers()`  

**Live path (required for real effect):**

1. Insert equivalent logic in `live_runner.run_ap_combo()` at the correct timing  
2. Prefer extracting a helper module if the stage is non-trivial  
3. Update `run_summary.json` fields and packaging if new artifacts appear  
4. Optionally later: introduce `backend_live.py` + `run_stage_plan` for live (see §10)  

### 8.5 Change RTT / SoftAP firmware log contract

1. Update regexes / string matches in `markers.py`  
2. Update `packaging.diagnose_run_failure()` strings  
3. Re-verify live success criteria (`state.mbps` or `state.tput_completed`)  

### 8.6 Change remote peer behavior (iperf flags, nmcli, tcpdump)

| Change | Module |
|--------|--------|
| Command template only | `config.py` |
| Start/stop/session lifecycle | `remote_iperf.py` / `remote_sniffer.py` |
| Associate / IP verify | `peer_wifi.py` |
| SSH plumbing | `ssh_util.py` |

### 8.7 Change flash / RTT attach behavior

Edit `jlink.py` only. Keep `live_runner` calling the same public helpers (`flash_application`, `flash_nwp_firmware`, `run_console_with_timeout`, `resolve_rtt_blockaddress`).

### 8.8 New artifact or packaging rule

Edit `packaging.py` (`finalize_local_logs`, `tar_run_folder`, `diagnose_run_failure`). Ensure live `finally` / cleanup still produces the file before finalize.

### 8.9 Console / verbosity

Edit `console.py`. Live modules should prefer milestones + log files; raw dumps gated by `console_stream_live`.

---

## 9. Current capabilities vs gaps

### Supported today

- SoftAP mode only (`mode: "AP"` in summaries)  
- Four types: UDP/TCP × TX/RX  
- Live + dry CLIs  
- Optional sniffer / peer Wi‑Fi  
- `--all` with per-type app flash and NWP once  
- Session tar (live)  
- Failure diagnosis heuristics from RTT emptiness / markers  

### Explicit non-goals / gaps (candidates for future work)

| Gap | Notes |
|-----|-------|
| Live not on `run_stage_plan` | Dry/live can drift; unifying would be a structural refactor |
| STA / other Wi‑Fi modes | Not implemented; would need new markers + peer role + stage plan |
| Secrets outside `config.py` | Passwords in plaintext |
| Automated pass/fail vs Mbps threshold | Success is “markers seen”, not golden Mbps |
| Parallel multi-DUT | Single J‑Link / single session model |
| Unit tests | No automated test suite in package |
| `run_dry` session dir helper | Duplicates `packaging.make_session_dir` slightly |

---

## 10. Recommended evolution (optional; not scheduled)

Ordered by leverage if this package grows:

1. **Live stage backend** — `backend_live.py` implementing the same `StageId` handlers; `live_runner` becomes thin. Prevents dry/live drift.  
2. **Extract shared CLI** — common argparse for type selection / sniffer / peer flags.  
3. **Config schema validation** — fail fast on missing keys before flash.  
4. **Mbps gate** — optional `min_mbps_<type>` in CONFIG + summary field.  
5. **Secrets** — env vars or local untracked override file still mapped into CONFIG.  

Do **not** start with these unless a concrete feature needs them.

---

## 11. Decision checklist before coding a feature

Answer before writing code:

1. Is this SoftAP-only or a new Wi‑Fi mode?  
2. Config-only vs new stage vs new remote helper?  
3. Does dry UX need to show it? (update `stages` + `backend_dry`)  
4. Does live need different timing than dry? (document in §4.2 style)  
5. New firmware markers? (update `markers.py` + diagnosis)  
6. New artifacts? (update `packaging.py` + summary schema)  
7. Does `--all` need special casing (e.g. flash once)?  

Update **this design doc** (§5–§9) in the same change set as the feature so the map stays accurate.

---

## 12. Quick reference — live call graph

```text
run.py
  └─ live_runner.run_ap_combo / run_all
       ├─ app_select.select_app_out
       ├─ packaging.type_artifact_dir
       ├─ jlink.step_environment / resolve_commander / flash_* / run_console_with_timeout
       ├─ remote_sniffer.RemoteSniffer.start/stop
       ├─ remote_iperf.RemoteIperf.start/stop
       ├─ peer_wifi.peer_wifi_connect_once          (thread)
       ├─ markers.ApTputState.on_line               (RTT callback)
       └─ packaging.finalize_local_logs + run_summary.json
run_dry.py
  └─ stages.run_stage_plan(ctx, backend_dry.dry_handlers())
```

---

*End of draft. Review before any structural or feature changes.*
