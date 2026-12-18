# Hardware Offloading on the NXP LS1046A (`HW-OFFLOADING.md`)

> **Executive Summary:** Four 1.6 GHz Cortex-A72 cores cannot software-route 20 Gbit/s of small packets while running stateful firewalling, QoS, and BGP. Reaching wire speed on the LS1046A requires programming its on-die **DPAA1** packet engine. VyOS Frontier pairs a modernized mainline Linux DPAA1 driver (`AF_XDP` zero-copy + in-kernel FMan PCD + QMan CEETM) with **FDO** (FMan DPAA1 Offload, formerly ASK2; `fdo.ko`). Together they deliver `18.4 to 18.9 Gbit/s` bidirectional TCP and `6.08 Mpps` 64-byte forwarding on Linux `6.18+` and `7.x`.

For register-level silicon manuals, jump to [`arch/README.md`](arch/README.md), [`specs/fdo-rewrite-spec.md`](specs/fdo-rewrite-spec.md), and [`specs/fman-keygen-flow-key-spec.md`](specs/fman-keygen-flow-key-spec.md). Read on for how the silicon blocks fit together and why Frontier rebuilt the offload stack on mainline Linux.

---

# 1. DPAA1 & FDO Architecture at a Glance

Network engineers meeting an NXP Layerscape SoC run into four core hardware blocks plus one kernel module:
- **DPAA1 (Data Path Acceleration Architecture v1):** The hardware packet complex inside the LS1046A. Note that DPAA1 is unrelated to the later DPAA2 bus on LX2160A chips.
- **FMan (Frame Manager v3):** A `~700 MHz` RISC packet engine with `384 KiB` of MURAM. It parses headers, hashes flow keys, rewrites NAT/VLAN/PPPoE frames, and polices ingress rates.
- **QMan & BMan (Queue & Buffer Managers):** Hardware allocators managing `64` buffer pools, `24-bit` frame queues, per-CPU portals, and the **CEETM** hardware egress shaper.
- **CAAM (`SEC 5.4`):** Hardware crypto engine wired directly to QMan portal `DCP2`. It handles inline IPsec ESP encryption and `/dev/hwrng` entropy.
- **FDO (`fdo.ko`, formerly ASK2):** Frontier's kernel-native offload module ([`kernel/fdo/`](kernel/fdo/README.md)). It programs Linux `nf_flowtable`, `xfrmdev_ops`, and bridge state directly into FMan `210.10.1` `ehash` tables.

```mermaid
flowchart TB
  subgraph CORES ["4x ARM Cortex-A72 Cores (1.6 GHz)"]
    C0["Core 0"] --- C1["Core 1"] --- C2["Core 2"] --- C3["Core 3"]
  end

  subgraph QBMAN ["QMan (Queues & CEETM QoS) + BMan (Buffer Pools) + CAAM SEC"]
    PORTALS["Affine Per-Core Portals + DCP0 (FMan) + DCP2 (CAAM)"]
  end

  subgraph FMAN ["FMan v3 Packet Engine (Microcode 210.10.1, 384 KiB MURAM)"]
    direction LR
    M0["mEMAC5 (0xe8000): eth0"]
    M1["mEMAC6 (0xea000): eth1"]
    M2["mEMAC2 (0xe2000): eth2"]
    M3["mEMAC9 (0xf0000): eth3"]
    M4["mEMAC10 (0xf2000): eth4"]
  end

  subgraph PHY ["Front-Panel Transceivers (Left to Right)"]
    direction LR
    G0["Left 1G RJ45 (GPY115C :00)"]
    G1["Center 1G RJ45 (GPY115C :01)"]
    G2["Right 1G RJ45 (GPY115C :02)"]
    S1["Left 10G SFP+ (sfp-xfi0)"]
    S2["Right 10G SFP+ (sfp-xfi1)"]
  end

  M0 --- G0
  M1 --- G1
  M2 --- G2
  M3 --- S1
  M4 --- S2
  FMAN <-->|"128-bit Frame Descriptors"| PORTALS
  CORES <-->|"First-Packet Miss / Control Plane"| PORTALS
```

Look at where FMan and QMan sit in that diagram. They sit **between the physical transceivers and the four CPU cores**.

When a new TCP or UDP flow arrives, FMan punts its opening packets up through an affine QMan portal. Linux `nftables` checks firewall policy and creates a conntrack state entry. Once the flow carries `16` packets, `fdo.ko` writes an external-hash (`ehash`) record into DMA memory. Every later packet of that flow enters FMan, gets its MAC/IP/port/VLAN/PPPoE headers rewritten in silicon, crosses QMan CEETM shaping, and leaves on the egress MAC. The CPU cores sit at **1 to 3% load**.

For a deep walk-through of Frame Descriptors, affine portals, and the three-driver split (`fsl_dpaa_mac`, `fsl_dpa`, `fsl_dpaa_eth`), read [`plans/NETWORKING-DEEP-DIVE.md`](plans/NETWORKING-DEEP-DIVE.md).

---

# 2. Comparing the Three DPAA1 Software Lineages

Teams shipping software on the LS1046A have chosen three distinct designs. Each choice makes sense for the constraints its authors faced:

| Stack Lineage | Kernel & Microcode | Control-Plane Model | Architectural Trade-Off |
| :--- | :--- | :--- | :--- |
| **Upstream Mainline DPAA1** (stock Linux `4.1`..`6.x`) | Mainline `dpaa_eth` + open-source FMan microcode `106.4.18` | Standard Linux stack (`RSS` hashing only) | Easy upstream maintenance, zero hardware flow offload or CEETM QoS (`106.4.18` lacks `210.10.1` `ehash` opcodes). |
| **Vendor NXP ASK** (`we-are-mono/ASK` on OpenWrt `lf-6.12` & OPNsense FreeBSD) | Vendor LSDK `sdk_dpaa` + `cdx.ko` + proprietary microcode `210.10.1` | Userspace `cmm`/`fci` daemon (classic 1.x) or `ask_flowtable` (`mono-1.2+`) driving `cdx.ko` | Proven telecom pedigree and cross-OS reach (including FreeBSD `pf`), paid for by maintaining detached LSDK driver forks (`lf-5.4` -> `lf-6.12`). |
| **VyOS Frontier (`FDO` + Modernized Mainline DPAA1)** | Mainline Linux `6.18+` / `7.x` `dpaa_eth` + in-kernel `fman_pcd` + `fdo.ko` + microcode `210.10.1` | Direct Linux `nf_flowtable`, `xfrmdev_ops`, `tc`, and switchdev hooks + YNL (`fdo`) | Zero userspace offload daemon, native `page_pool` and `AF_XDP` zero-copy coexistence with VPP (`S2`), and clean rebasing onto Linux `7.x`. |

### Why Frontier Chose a Clean-Room Mainline Rebuild

Vendor NXP ASK solved a real problem back on Linux `5.4`. Native kernel hardware `nf_flowtable` callbacks were still young, so pairing an out-of-tree `sdk_dpaa` driver with `cdx.ko` and a userspace Conntrack Monitor (`cmm`) was the pragmatic path to market. Mono's GPL v2.0 release of [`we-are-mono/ASK`](https://github.com/we-are-mono/ASK) and forward-ports to `lf-6.12` (OpenWrt) and FreeBSD (OPNsense `26.1`) gave the whole LS1046A community a proven reference oracle.

Then upstream VyOS `1.5.x` jumped from Linux `6.6` to **`6.18+`** (and **`7.x`** on `trixie`). Carrying a detached `266`-file LSDK `sdk_dpaa` fork across modern kernels stopped paying rent. Mainline Linux had standardized `page_pool`, zero-copy `AF_XDP`, native `nf_flow_table_offload`, and `xfrmdev_ops`. Worse, running two incompatible DPAA1 drivers would break Frontier's single-image design, where any port switches live between Linux (`S0`), FDO hardware offload (`S1`), and VPP `AF_XDP` (`S2`).

We retired the legacy `sdk_dpaa`, `cdx.ko`, and `cmm` tree altogether (`arch/nxp-ask-vs-fdo-module-comparison.md`) and built two clean layers on mainline Linux:
1. **Modernized mainline `dpaa_eth` + in-tree `fman_pcd` & `qman_ceetm`** (`kernel/common/patches/board/`): one shared kernel binary providing `ndo_xsk_wakeup` zero-copy `AF_XDP`, FMan Parse/Classify/Distribute (`KeyGen`, `CC`, `HM`, `Policer`, `FE-VM ehash`), and QMan CEETM shaping.
2. **Out-of-tree `fdo.ko`** ([`kernel/fdo/`](kernel/fdo/README.md)): a compact RCU and `rhashtable` kernel module with zero userspace daemon. It programs FMan `210.10.1` straight from Linux hooks and exports counters over Generic Netlink (`ynl --family fdo`).

---

# 3. What Ships on Silicon Today

Every feature below ships in one Frontier ISO. Detailed contracts live in [`plans/DUAL-DATAPLANE.md`](plans/DUAL-DATAPLANE.md), [`specs/fdo-rewrite-spec.md`](specs/fdo-rewrite-spec.md), and [`specs/dpaa1-afxdp-modernization-spec.md`](specs/dpaa1-afxdp-modernization-spec.md); cold-boot numbers live in [`benchmarks.md`](benchmarks.md):

- **Wire-speed L3 routing & NAT (`S1` FDO):** IPv4 and IPv6 TCP/UDP routing, NAT44, NAT66, and DNAT hit `9.42 / 9.29 Gbit/s` one-way (`18.4 / 18.1 Gbit/s` bidirectional at MTU 1500; `18.8 Gbit/s` at MTU 9000). Small-packet rate reaches `6.08 Mpps` (IPv4) and `6.40 Mpps` (IPv6) at 64 B.
- **Single-pass VLAN, PPPoE & L2 Bridge offload:** FMan handles 802.1Q VLAN pop/push/translate, PPPoE encap/decap, stacked `NAT + PPPoE + VLAN` (`9.34 Gbit/s` up/down), and L2 bridge MAC-pair forwarding (`18.2 Gbit/s` bidirectional).
- **Inline IPsec ESP & WireGuard Fast Path (`WGFP`):** Tunnel-mode IPsec ESP crosses QMan `DCP2` and CAAM SEC without CPU forwarding (`4.14 to 4.16 Gbit/s`, [`plans/FDO-IPSEC-OFFLOAD-PLAN.md`](plans/FDO-IPSEC-OFFLOAD-PLAN.md)). `WGFP` pairs `sk_buff`-free DPAA1 queues with 4-core ARM64 NEON SIMD (`4.70 to 4.77 Gbit/s`, [`plans/FDO-WIREGUARD-FASTPATH-PLAN.md`](plans/FDO-WIREGUARD-FASTPATH-PLAN.md)).
- **QMan CEETM Hardware QoS & FMan Policer:** Hardware egress shaping runs at `9.42 Gbit/s` with frame-mode WRED (`0.43 ms` loaded latency), 8-CQ WBFS fair queuing, and `srTCM`/`trTCM` ingress policing ([`plans/FDO-QOS-CEETM-PLAN.md`](plans/FDO-QOS-CEETM-PLAN.md)).
- **300k-Flow DDR Scaling & IPFIX Telemetry:** DDR-backed `ehash` tables hold `303,104` active flows at `3 Mpps` with `0.0044%` loss ([`plans/FDO-FLOW-SCALING-PLAN.md`](plans/FDO-FLOW-SCALING-PLAN.md)). `fdo-ipfix-exporter` streams RFC 7011 counters with `0.000%` drift ([`plans/FDO-SILICON-TELEMETRY-PLAN.md`](plans/FDO-SILICON-TELEMETRY-PLAN.md)).
- **Coexisting `AF_XDP` Zero-Copy for VPP (`S2`):** XSK-backed BMan pools and dedicated QMan channels let FD.io VPP forward `5.4 to 9.3 Gbit/s` TCP on `eth3`/`eth4` on one core while `eth0`..`eth2` stay in Linux or FDO ([`plans/VPP.md`](plans/VPP.md)).

For open milestones beyond vendor parity, see **[`plans/FDO-MASTER-PLAN.md`](plans/FDO-MASTER-PLAN.md)**.
