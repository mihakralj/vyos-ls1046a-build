# LS1046A board Performance Matrix — VyOS Benchmark Plan

Companion plan for populating the VyOS columns (`VyOS CPU path` and `VyOS HW offload (ASK2)`) of the public [LS1046A board Performance Matrix](https://mono-opnsense.sincevic20.com/performance/).

## 1. Local CSV Files & Current Coverage

- **Upstream baseline (untouched):** [`benchmarks/mono-gateway-performance-upstream.csv`](../benchmarks/mono-gateway-performance-upstream.csv) — verbatim copy fetched from `https://mono-opnsense.sincevic20.com/performance/mono-gateway-performance.csv` (236 data rows, UTF-8 BOM, CRLF).
- **VyOS working copy (ready for `Load CSV`):** [`benchmarks/mono-gateway-performance-vyos.csv`](../benchmarks/mono-gateway-performance-vyos.csv) — exact same schema, all OPNsense/OpenWRT/existing VyOS CPU cells preserved, and **67/236 VyOS HW (ASK2) cells** populated from verified measurements ([`benchmarks.md`](../benchmarks.md), `2026.11.27`, `Linux 6.18.65-1-vyos`, plus P6 multi-tunnel WG):
  - **34 newly filled** ASK2 cells (`NAT66`, `Port forward`, `PPPoE IPv6`, `NAT + PPPoE + VLAN`, `WireGuard + NAT + PPPoE + VLAN`, `VLAN translate`, `Routed IPv6 VLAN-to-VLAN`, `WireGuard over IPv6 1T`, `Bridge IPv4`, `Bridge IPv6`, `64B NDR`, `64B unpaced`, `1518B Mpps`, `Concurrent states Max`, `WG IPv4 2T/4T Both`).
  - **25 refreshed** ASK2 cells (Jumbo 9k `15.5 → 18.8` / `16.8`, `64B` `4.71/6.06 → 4.95/6.08`, `512B` `3.06 → 3.68/3.73`, `WG 1T` aligned to shipping WGFP-v2 `4.70/4.73/4.60`, `WG 2T/4T` replaced stale `4/2` placeholders with P6 `4.29/2.22/3.10` and `4.37/3.83/3.88`, plus minor 1500 B updates to match one coherent `6.18.65-1-vyos` build).
  - **8 unchanged** ASK2 cells.
- **Current coverage:** `VyOS CPU path` = **57 / 236**, `VyOS HW offload (ASK2)` = **67 / 236**.

### Notable Row Semantics & Discrepancies
- **`WireGuard IPv4, 1 tunnel`:** Upstream had `5.32 / 5.20 / 5.13` from an earlier build; updated to the verified shipping WGFP-v2 numbers (`4.70 / 4.73 / 4.60`) from `benchmarks.md`.
- **`Jumbo frames, 9k MTU`:** Upstream grouped `VLAN to port, bridge` in a single row (`15.5`). Under `6.18.65-1-vyos`, `bridge-9k` reaches **`18.9` Gbps** while `vlan-port-9k` is **`14.6` Gbps** (gated at F-308 margin 256); the combined cell holds their mean (`16.8`), and `Routed, NAT, VLAN` holds the mean of `18.7 / 18.8 / 18.8` = **`18.8`**. Footnote `d` can be retired when submitting.
- **`One way` rows:** On rows where `Up`, `Down`, and `Both` are already measured separately, `One way` is left blank (reserved for results whose direction was not split). Exceptions where `One way` *is* the sole row (`Traffic to and from the router`, `UDP · One way, no loss`) are explicitly scheduled below.
- **CPU vs HW column rule:** Features without ASK2 silicon offload (IPsec CAAM, OpenVPN, GRE/SIT/VXLAN/L2TP, Multicast, QinQ, NAT64/NPTv6, Suricata, DNS) populate **`VyOS CPU path` only**; never report software forwarding in the `VyOS HW offload (ASK2)` column.

---

## 2. Rig & Execution Rules

1. **Quiet rig only:** Do **not** run any wave while `pppoe-churn-10k` or any other dataplane soak is active on `dell1`/`dell2` + DUT1 (`eth3`/`eth4`).
2. **Independent execution:** Run all waves off `dell2` + `dell1` (`RUN_ON=dell2`, detached via `bin/soak-dell2.sh`) so the Azure build VM can deallocate safely.
3. **Cold boot before Wave 1:** Cold power-cycle DUT1 (`2026.11.29-2050-rolling` or newer `6.18.65-1-vyos`), confirm `ask-check` `0 FAIL` and `bin/testrig-gen-tune.sh check`.
4. **S0 / S1 pairing:** Within each wave, measure **S1 (ASK2 engaged)** and **S0 (ASK2 disengaged, CPU path)** back-to-back while the topology is configured to minimize DUT config churn. Record `REPS=3` (steady window `DUR=15 s`, `OMIT=3 s`) and report the mean per the matrix convention.
5. **HW proof gate:** Every `VyOS HW offload (ASK2)` number requires non-zero `fe_ehash_stats` / `wgfp` HW counter growth and low DUT CPU (<10% on non-WG rows; `0` kernel errors).

---

## 3. Execution Waves for All Missing VyOS Rows

```mermaid
flowchart LR
    W1["Wave 1<br/>Stream sub-rows &amp; Host path<br/>~25 min · 0 reconfig"]
    W2["Wave 2<br/>TRex PPS, Latency, CPS<br/>~45 min · 0 reconfig"]
    W3["Wave 3<br/>Shaper: CEETM HW vs fq_codel/FIFO<br/>~30 min"]
    W4["Wave 4<br/>WG 1T streams &amp; 2T/4T v4/v6<br/>~35 min"]
    W5["Wave 5<br/>Bridge v6 CPU &amp; VLAN-Bridge B7b<br/>~25 min · reboot after"]
    W6["Wave 6<br/>IPsec CAAM &amp; OpenVPN<br/>~45 min"]
    W7["Wave 7<br/>Multi-WAN, Tunnels, NAT64,<br/>Multicast, Suricata, DNS<br/>~60 min"]
    W8["Wave 8 (optional)<br/>LACP 2x1G RJ45<br/>requires cabling"]

    W1 --> W2 --> W3 --> W4 --> W5 --> W6 --> W7 --> W8
```

### Wave 1 — Zero-Reconfig Stream Sub-Rows, PPPoE IPv6 CPU & Host-Path Traffic (~25 min)
**Rig:** Existing 2×10G SFP+ DAC wiring (`dell1` ↔ `eth3`, `dell2` ↔ `eth4`), persistent DUT1 config.

| CSV Category | Missing Flows | Columns | How to Measure |
|---|---|---|---|
| `NAT44 (IPv4 NAT)` | `Up/Down · 1 stream`, `Up/Down · 8 streams` | S0 (`v1`) + S1 (`v2`) | `iperf3 -P 1` and `-P 8` over existing `nat-v4` path (`testrig-offload-quick.sh`) |
| `NAT66 (IPv6 NAT)` | `Up/Down · 1 stream`, `Up/Down · 8 streams` | S0 + S1 | `iperf3 -P 1` and `-P 8` over existing `nat-v6` path |
| `PPPoE` | `Up/Down · 1 stream` | S0 + S1 | `iperf3 -P 1` over existing `pppoe10` (DUT1 PPPoE address ↔ `dell2` test address) |
| `PPPoE IPv6` | `Up`, `Down`, `Both` | S0 (`v1` only; `v2` filled) | Disengage `ask`, run `pppoe-up-v6`/`pppoe-down-v6`/bidir via `testrig-offload-quick.sh` |
| `Routed IPv4, VLAN to VLAN` | `Up/Down · 1 stream`, `Up/Down · 8 streams` | S0 + S1 | `iperf3 -P 1` and `-P 8` over `eth3.10 ↔ eth4.20` |
| `Routed IPv6, VLAN to VLAN` | `Up/Down · 1 stream`, `Up/Down · 8 streams` | S0 + S1 | Same over IPv6 (VLAN 10 ↔ VLAN 20 prefixes) |
| `Port forward over PPPoE` | `Up/Down` (`all`, `1 stream`, `8 streams`), `Both` | S0 + S1 | Add 1 temporary DNAT rule on `pppoe10` forwarding to the `dell2` test address, run `iperf3`, remove rule |
| `Traffic to and from the router` | `TCP to router (1 & 8 streams)`, `TCP sent by router`, `Fragmented UDP, routed` | S0 (`v1`) + S1 (`v2` for frag UDP) | Run `iperf3 -s` / `-c` directly on DUT1's `eth3` address (1 & 8 streams); for `Fragmented UDP, routed`, send 2000 B UDP (`iperf3 -u -l 2000 -b 0`) across `eth3 → eth4` at MTU 1500 |

### Wave 2 — Packet Rate (Mpps), Latency, CPS & CPU State Limit (~45 min)
**Rig:** Existing 2×10G DACs, Dual-TRex v3.08 (`vfio-pci` on `dell1`/`dell2`), `bin/testrig-latprobe.py`, `bin/testrig-cps.py`.

| CSV Category | Missing Flows | Columns | How to Measure |
|---|---|---|---|
| `64-byte packets` | `Mpps · 256 flows` (S1); all 6 rows for S0 (`v1`) | S0 + S1 | Dual-TRex `testrig-trex-ndr.sh` with `SIZES="64" FLOWS="1 256 1024"` (both S1 and S0) |
| `64-byte packets, IPv6` | `Mpps` | S0 + S1 | TRex STL IPv6 64 B (62 B + 4 B FCS / min 64 B v6 header) bidirectional 1024-flow NDR/MRR |
| `128 / 256 / 1024-byte packets` | `Mpps` | S0 + S1 | Dual-TRex `SIZES="128 256 1024" FLOWS="1024"` (NDR + MRR, S0 + S1) |
| `512 / 1518-byte packets` | `Mpps` | S0 (`v1` only; `v2` filled) | Dual-TRex `SIZES="512 1518" FLOWS="1 1024"` with `ask` disengaged |
| `IMIX` | `Mpps` | S0 + S1 | Dual-TRex standard IMIX profile (`64B:7, 570B:4, 1518B:1`, 1024 flows, S0 + S1) |
| `UDP` | `One way, no loss` | S0 + S1 | Single-direction TRex NDR (`≤0.001%` loss, 1518 B & 64 B — record 1518 B Gbps per table unit) |
| `New connections` | `Per second, p99 0.73 ms`, `Per second, max` | S0 + S1 | `bin/testrig-cps.py` (TCP SYN/ACK CPS ramp on `dell1 → dell2` through DUT1; record max CPS and p99 connect latency) |
| `Concurrent states` | `Max` | S0 (`v1` only; `v2` = `303104`) | `bin/testrig-flow-ladder.sh` with `ask` disengaged to find CPU conntrack/forwarding lossless max |
| `Latency` | `Idle`, `Full load` | S0 + S1 | `bin/testrig-latprobe.py` (X710 hardware timestamps, µs): idle (no bulk) and under 90% NDR bulk load |

### Wave 3 — Firewall Services: Shaper (G10 CEETM HW vs Software `fq_codel`/FIFO) (~30 min)
**Rig:** Existing 2×10G DACs. Directly showcases shipped **G10 CEETM** hardware shaping.

| CSV Category | Missing Flows | Columns | How to Measure |
|---|---|---|---|
| `Shaper` | `Up`, `Down`, `Both` | S0 (`v1`) + S1 (`v2`) | Configure VyOS `qos policy shaper` on `eth3`/`eth4` (e.g. `bandwidth 9gbit` or matching OPNsense's shaper ceiling, plus 1 Gbps realistic ISP cap check): S0 = standard Linux HTB+`fq_codel`, S1 = `set qos policy shaper <name> offload` (G10 CEETM + WBFS/WRED). Measure `iperf3 -P 8` Up/Down/Both. |
| `Shaper` | `Latency, fq_codel (ms)`, `Latency, FIFO (ms)` | S0 (`v1`) + S1 (`v2`) | Under saturated shaper load (e.g. 95% of shaped rate), run ICMP/UDP latency probe (`ping -i 0.02 -c 200` / `testrig-latprobe.py`) comparing: S0 `fq_codel` vs S0 `pfifo` (`FIFO`), and S1 CEETM `random-detect` (WRED + WBFS) vs S1 CEETM tail-drop (`FIFO`). Record median/p95 in ms. |

### Wave 4 — WireGuard Multi-Tunnel & Stream Refresh on `6.18.65` (~35 min)
**Rig:** Existing 2×10G DACs, `bin/testrig-wireguard.sh` & `bin/testrig-wireguard-multi.sh`.

| CSV Category | Missing Flows | Columns | How to Measure |
|---|---|---|---|
| `WireGuard IPv4, 1 tunnel` | `Up/Down · 1 stream`, `Up/Down · 4 streams` | S0 (`v1`) + S1 (`v2`) | `STREAMS=1` and `STREAMS=4` via `testrig-wireguard.sh` (`WGFP=0` for S0, `WGFP=1` for S1) |
| `WireGuard IPv4, 2 tunnels` | `Up`, `Down`, `Both` (refresh Nov-09 P6) | S1 (`v2` refresh) | `TUNNELS=2 WGFP=1 bin/testrig-wireguard-multi.sh` on `6.18.65` |
| `WireGuard IPv4, 4 tunnels` | `Up`, `Down`, `Both` (refresh Nov-09 P6) | S1 (`v2` refresh) | `TUNNELS=4 WGFP=1 bin/testrig-wireguard-multi.sh` on `6.18.65` |
| `WireGuard over IPv6, 2 tunnels` | `Up`, `Down`, `Both` | S1 (`v2`; `v1` filled) | `OUTER=6 TUNNELS=2 WGFP=1 bin/testrig-wireguard-multi.sh` |
| `WireGuard over IPv6, 4 tunnels` | `Up`, `Down`, `Both` | S1 (`v2`; `v1` filled) | `OUTER=6 TUNNELS=4 WGFP=1 bin/testrig-wireguard-multi.sh` |

### Wave 5 — Bridge IPv6 CPU, 1-Stream Bridge & VLAN-Filtering Bridge B7b (~25 min)
**Rig:** Existing 2×10G DACs. **Reboot DUT1 cleanly after this wave** (temporary bridge tears down routed `eth3`/`eth4` addresses).

| CSV Category | Missing Flows | Columns | How to Measure |
|---|---|---|---|
| `Bridge IPv4` | `Up/Down · 1 stream` | S0 + S1 | `iperf3 -P 1` inside `testrig-ask2-bridge.sh` (`br0` on `eth3`+`eth4`, S0 and S1) |
| `Bridge IPv6` | `Up`, `Down`, `Both` (S0); `Up/Down · 1 stream` (S0 + S1) | S0 + S1 | Same bridge setup over IPv6 (`dell1` ↔ `dell2` bridge-subnet addresses), `iperf3 -P 1` and `-P 8` |
| `Bridge with VLAN members` | `Up`, `Down`, `Both` | S0 + S1 | VLAN-filtering `br0` with `eth3` access VID 30 (untagged PVID) ↔ `eth4` trunk VID 30 tagged (B7b topology), `iperf3 -P 8` Up/Down/Both + verify `fe_ehash_stats` `keysz=16` HW hits on S1 |

### Wave 6 — IPsec (CAAM Hardware Crypto) & OpenVPN (~45 min)
**Rig:** Existing 2×10G DACs. Note: VyOS uses Linux `xfrm` + **NXP CAAM hardware crypto** (`caam_jr` / `caam_qi`, verified via `/proc/crypto` and `/proc/interrupts`), not ASK2 FE-VM — record under **`VyOS CPU path`**.

| CSV Category | Missing Flows | Columns | How to Measure |
|---|---|---|---|
| `IPsec AES-GCM, 1 tunnel` | `Up/Down` (`all`, `1 stream`, `8 streams`), `Both` | `v1` (CAAM crypto) | StrongSwan / `ip xfrm` AES-128-GCM tunnel between DUT1 (`eth3`↔`dell1`) or DUT1↔`dell2` (peer on faster x86 `dell1` with AES-NI so DUT1 is the bottleneck); `iperf3 -P 1` & `-P 8`, Up/Down/Both |
| `IPsec AES-GCM, 4 tunnels` | `Up`, `Down`, `Both` | `v1` (CAAM crypto) | 4 parallel AES-128-GCM SAs across 4 subnets, 2 streams/tunnel (`-P 2` × 4) |
| `IPsec + NAT-T` | `Up/Down` (`all`, `1 stream`), `Both` | `v1` (CAAM crypto) | Same with UDP-4500 encapsulation (`encap espinudp`) |
| `IPsec IPv6` | `Up`, `Down`, `Both` | `v1` (CAAM crypto) | AES-128-GCM over IPv6 outer transport (DUT1 `eth3` ↔ `dell1` IPv6 addresses) |
| `IPsec AES-CBC + SHA` | `Up`, `Down`, `Both` | `v1` (CAAM crypto) | `aes128-sha256` ESP tunnel (verifies CAAM AEAD vs split cipher+HMAC path) |
| `OpenVPN, UDP` | `Up`, `Down`, `Both` | `v1` | VyOS `interfaces openvpn vtun0` UDP AES-128-GCM between DUT1 and `dell1` |
| `OpenVPN, DCO` | `Up`, `Down`, `Both` | `v1` *(if `ovpn-dco` shipped)* | Check `modinfo ovpn_dco_v2` / `ovpn` on DUT1; if absent, mark N/A |

### Wave 7 — Multi-WAN, Software Tunnels, QinQ, NAT64/NPTv6, Multicast & Services (~60 min)
**Rig:** Existing 2×10G DACs (multi-WAN simulated via 2 VLAN WANs on `eth3.10` + `eth3.30` towards `dell1`).

| CSV Category | Missing Flows | Columns | How to Measure |
|---|---|---|---|
| `Multi-WAN failover` | `Up`, `Down`, `Both` | S0 + S1 | VyOS `load-balancing wan` (or dual-route failover across `eth3.10` primary + `eth3.30` backup); measure throughput + verify ASK2 offloads active path |
| `Multi-WAN load balance` | `Up`, `Down`, `Both` | S0 + S1 | Equal-weight ECMP / `load-balancing wan` across `eth3.10` + `eth3.30`, `iperf3 -P 8` |
| `VLAN 802.1ad (QinQ)` | `Up`, `Down`, `Both` | `v1` only | `eth3` S-tag `802.1ad` 100 / C-tag 10 ↔ `eth4` S-tag 200 / C-tag 20; verify ASK2 stays clean SW fallback |
| `NAT64` | `Up`, `Down`, `Both` | `v1` only | VyOS `nat64` (Jool/Tayga if present in image; check `show version` / `jool` first) |
| `NPTv6` | `Up`, `Down`, `Both` | `v1` only | VyOS `nat nptv6` (inside /64 ↔ translated /64), `iperf3 -V -P 8` |
| `GRE`, `GIF (IPv6 in IPv4)`, `VXLAN`, `L2TP / PPTP` | `Up`, `Down`, `Both` each | `v1` only | Point-to-point VyOS tunnel (`tun0` GRE / SIT, `vxlan0`, `l2tp0`) between DUT1 and `dell1`, `iperf3 -P 8` |
| `Multicast routing` | `Up`, `Down`, `Both` | `v1` only | VyOS `protocols pim` / static `mroute` forwarding `239.99.0.1` (`dell1 → dell2`), `iperf3 -u -B 239.99.0.1` |
| `Suricata IDS` | `Up`, `Down`, `Both`, `One way · IDS on/off` | `v1` only | VyOS `service ids ddos-protection` / Suricata `AF_PACKET` passive capture on `eth3` (note: IDS is CPU path; disengage ASK2 so traffic isn't bypassed!) |
| `Suricata IPS (inline)` | `Up`, `Down`, `Both` | `v1` only | Suricata `NFQUEUE` inline on `eth3↔eth4` (S0 CPU path; record throughput ceiling) |
| `DNS resolver (Unbound)` | `Queries/s` | `v1` *(note PowerDNS)* | Enable VyOS `service dns forwarding` (PowerDNS Recursor) with cached local record, run `dnsperf` / `flame` from `dell1` → DUT1's `eth3` address (note engine is PowerDNS, not Unbound) |

### Wave 8 — Physical Wiring Needed / N/A Rows (Optional)
| CSV Category | Status | Notes |
|---|---|---|
| `LAGG / LACP, 2 × 1G` & `LAGG failover` | **Requires cabling** | Wire DUT1 RJ45 `eth1` + `eth2` (2× 1G) to a LACP-capable switch or 2-port 1G NIC on `dell1`/`dell2`, create VyOS `bonding bond0 mode 802.3ad`, measure Up/Down/Both + timed cable pull. |
| `CARP through the VIP` | **N/A on VyOS** | CARP is FreeBSD/OPNsense-only. Optionally measure **VRRP through the VIP** (2-node or single-master VRRP on `eth3`/`eth4`) and append as a custom row at the bottom of the CSV (`Load CSV` supports extra rows). |
| `Captive portal`, `Web proxy` | **N/A on VyOS** | Not built-in VyOS router services; leave blank. |

---

## 4. Updating & Uploading the CSV

After each completed wave:
1. Record raw logs and CSVs on `dell2:~/testrig/out/mono-matrix-wave<N>/`.
2. Update `benchmarks/mono-gateway-performance-vyos.csv` (preserving UTF-8 BOM, CRLF, and exact `Group,Category,Flow` keys).
3. Verify schema parity against `benchmarks/mono-gateway-performance-upstream.csv` (236 rows, 0 edits to OPNsense/OpenWRT columns).
4. Load `benchmarks/mono-gateway-performance-vyos.csv` into `https://mono-opnsense.sincevic20.com/performance/` via **Load CSV** to visually verify every cell before sending it back.
