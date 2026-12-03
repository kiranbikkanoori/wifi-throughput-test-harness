# Throughput automation — design notes (draft)

Status: design only. No app code changes yet.  
Scope of this pass: **AP mode** example  
`.../snippets/ap_throughput/app.c`  
(Station-mode apps are separate binaries; inventory those later the same way.)

---

## 1. What this AP app already prints (usable by the runner)

All via `printf` → RTT (iostream_rtt). Strings below are the **exact substrings** to match unless noted.

### Boot / AP bring-up

| Phase | Print (substring) | Notes |
|-------|-------------------|--------|
| Config banner | `THROUGHPUT_TYPE :` + `UDP_TX`/`UDP_RX`/`TCP_TX`/`TCP_RX`/... | Compile-time type; good sanity check vs selected `.out` |
| AP init fail | `Wi-Fi AP initialization failed: 0x` | Abort run |
| AP init ok | `Wi-Fi AP initialization success` | |
| AP up fail | `Failed to bring Wi-Fi AP interface up: 0x` | Abort |
| AP up | `AP started` | SoftAP is up; peer can join |
| Wait loop | `waiting for client to connect with AP` | Every 1s until client joins |
| Client join | `Remote Client connected:` + MAC | **Peer associated** |
| Client leave | `Remote Client disconnected:` + MAC | |

**Not printed today (to add — see guide in `tput_jlink_smoke.py` / `--print-app-guide`):**  
AP: one line `TPUT|CFG MODE=AP ... SSID CHAN SEC IP` from profile/defaults;  
AP IP from address already in `app.c` — **not** `print_sl_ip_address`.  
STA: IP via `print_sl_ip_address`; channel/security from existing scan prints matched to configured SSID.  
Do not print passphrase.

### Socket / server ready (RX paths — start remote iperf **client** after these)

| Type | Marker | Meaning for automation |
|------|--------|-------------------------|
| TCP_RX | `Listening on Local Port :` + port | TCP server listening — **start iperf client** |
| TCP_RX | `TCP_RX Throughput test start` | Accept done; transfer underway (client already connected) |
| UDP_RX | `Listening on Local Port` + port | UDP socket bound — **start iperf client** (note: slightly different text vs TCP, no `: ` spacing consistency) |
| UDP_RX | `UDP_RX Throughput test start` | Recv loop started |

### TX paths (DUT is client — remote must already be **server**)

| Type | Marker | Meaning |
|------|--------|---------|
| TCP_TX | `Socket connected to TCP server` | Connected to `SERVER_IP`:`SERVER_PORT` |
| TCP_TX | `TCP_TX Throughput test start` | Send loop started |
| UDP_TX | `UDP_TX Throughput test start` | Send loop started (no explicit “connected” for UDP) |

Hardcoded in app today: `SERVER_IP "192.168.10.12"`, ports `5005`, timeout `TEST_TIMEOUT 30000` ms.

### Completion / result

| Marker | Meaning |
|--------|---------|
| `TCP_RX Throughput test finished` / `TCP_TX...` / `UDP_RX...` / `UDP_TX...` | Per-type transfer done |
| `Total bytes received :` / `Total bytes sent :` | Volume |
| `Throughput achieved @` … `Mbps in` … `sec successfully` | **Primary result line** (parse Mbps + duration) |
| `Throughput test completed` | Switch finished; app idles in `while(true)` |
| `Invalid Throughput test` | Bad `THROUGHPUT_TYPE` |

### Errors (abort / retry policy TBD)

- Socket create/bind/listen/accept/connect/recv/send failures with `bsd error:`
- `Remote client closed connection` (TCP_RX)
- Invalid / unsupported IP address prints (TX)

---

## 2. Event → action map (AP mode) — for the future runner

```text
flash + RTT open (--blockaddress from ELF)
  → wait "AP started"
  → start sniffer on AP channel (channel still from config until app prints it)
  → [TX] ensure iperf server already up on Linux (SERVER_IP:SERVER_PORT)
  → wait "Remote Client connected"   # peer associated
  → [RX] wait "Listening on Local Port" → start iperf client immediately
  → [TX] wait "* Throughput test start" (optional; server already running)
  → wait "Throughput achieved @"  OR  "* Throughput test finished"
  → wait "Throughput test completed" (optional endmarker)
  → stop sniffer, save RTT log, next run / tar
```

**Detect live:** yes — runner should line-match as RTT streams (not only post-process).  
Smoke script today only streams + optional Commander `--endmarker`; does **not** yet drive iperf from markers.

---

## 3. Gaps (add prints later — do not change app yet)

Prefer stable, unique prefixes (e.g. `TPUT|`) so matching is easy:

| Need | Suggested print (proposal only) | Why |
|------|----------------------------------|-----|
| Mode | `TPUT\|MODE=AP` | vs STA binaries |
| Type | already have `THROUGHPUT_TYPE :` | OK |
| SSID / channel / AP IP | `TPUT\|SSID=... CHAN=... IP=...` | sniffer + docs; IP if not from config |
| Peer ready | already `Remote Client connected` | OK for AP |
| Server ready | already `Listening on Local Port` | OK for RX; unify TCP/UDP wording later |
| Tput done | already `Throughput achieved @` | OK; optional `TPUT\|DONE mbps=...` for easier parse |
| STA join / scan / 0x10003 / 0x1008 | N/A in this AP file | Needed in **station** `app.c` when we inventory that |

---

## 4. Compile-time knobs (not in RTT unless we print them)

From `app.c` / `wifi_throughput_config.h`:

- `THROUGHPUT_TYPE` — one binary per type today (`UDP_TX` default in header)
- `SERVER_IP`, `LISTENING_PORT`, `SERVER_PORT`, `TEST_TIMEOUT`, `BYTES_TO_SEND` / `BYTES_TO_RECEIVE`
- SoftAP SSID/cred in `sl_net_default_values.h`

Automation config must mirror these (or we later make app print them once at boot).

---

## 5. Design decisions to lock next (questions for engineer)

1. **Match strategy:** substring on existing English strings (faster, no app change) vs introduce `TPUT|` tags (cleaner long-term)?  
2. **Primary “done” marker:** `Throughput achieved @` vs `Throughput test completed`?  
3. **RX trigger for iperf:** `Listening on Local Port` (earliest) vs `*_RX Throughput test start` (after accept for TCP)?  
4. **Station inventory:** which path is the STA `app.c` to read next?  
5. **Path converter Win↔Linux:** defer until CONFIG schema is fixed (agreed).

---

## 6. Proposed work order (after this design is agreed)

1. Lock markers for AP using **existing** strings where possible.  
2. Inventory STA throughput `app.c` the same way.  
3. CONFIG schema + artifact/tar layout.  
4. CLI runner v1: one AP combo (e.g. AP UDP_TX) with live RTT matcher + stub iperf/sniffer.  
5. Only then add missing app prints / path converter / GUI.

---

## 7. Runner status (`tput_run.py`)

```bash
python3 tput_run.py --udp-tx [--flash] [--no-sniffer]
python3 tput_run.py --udp-rx [--flash] [--no-sniffer]   # iperf -c … -b 100M after Listening
# --tcp-tx / --tcp-rx / --all → later
```

CONFIG: `app_out_udp_tx|udp_rx|tcp_tx|tcp_rx`, `iperf_udp_*`, `wifi_channel`, hosts.

**Manual prereq:** NUC auto-joins SoftAP. Sniffer before flash on `wifi_channel`.  
**End-game:** script edits app config (channel/SSID/IPs) so inputs stay in sync.
