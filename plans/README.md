# plans/

Live planning, operational, and reference documents for VyOS Frontier on the LS1046A board. Retired documents live in [`archive/`](archive/README.md), each paired with a `<name>.archive-note.md` note explaining what replaced it. New FDO work items go into [`FDO-MASTER-PLAN.md`](FDO-MASTER-PLAN.md) rather than new standalone plan files. Design contracts and specifications live in [`../specs/README.md`](../specs/README.md).

`FDO-MASTER-PLAN.md` is the single active task queue; open FDO capabilities sit in its §1.2, and `frontier-scorecard.jsonl` records board gate verdicts per image.

## FDO backend and Frontier hardware offload

| Document | Owns |
|---|---|
| [`FDO-MASTER-PLAN.md`](FDO-MASTER-PLAN.md) | **Authoritative VyOS Frontier task list:** one R&D build line, kernel and package porting, FDO capability work, candidate hardware backends, VyView, qualification gates, and defects. Start here. |
| [`DUAL-DATAPLANE.md`](DUAL-DATAPLANE.md) | Binding runtime contract: S0/S1/S2 state machine, `offload ipv4\|ipv6` CLI, per-port FDO and VPP mutual exclusion, teardown checklist, and open contract obligations. |
| [`OFFLOAD-CAPABILITY-PLAN.md`](OFFLOAD-CAPABILITY-PLAN.md) | Remaining offload capabilities: vendor mechanism vs FDO mechanism, with shipped capabilities summarized and historical details in [`archive/`](archive/README.md). |
| [`FDO-FLOW-SCALING-PLAN.md`](FDO-FLOW-SCALING-PLAN.md) | DDR external-hash scaling (`fdo.max_flows` default 262,144, tested to 303,104 flows at 3 Mpps) and pressure-aware elephant flow admission. |
| [`FDO-JUMBO-MTU-PLAN.md`](FDO-JUMBO-MTU-PLAN.md) | Jumbo frame acceptance up to MTU 9000 and RX buffer-pool / scatter-gather policy across offloaded ports. |
| [`FDO-QOS-CEETM-PLAN.md`](FDO-QOS-CEETM-PLAN.md) | Hardware QoS (`G10` / `T-M6-QOS`): QMan CEETM hierarchical egress shaping, DSCP and mark priority queues, WRED, WBFS, and ingress policer coexistence. |
| [`FDO-BRIDGE-OFFLOAD-PLAN.md`](FDO-BRIDGE-OFFLOAD-PLAN.md) | Remaining L2 bridge work: B7b, mixed-role multi-table dispatch (`F-323`), IRB, current-image repeats, and safety/resource gates. |
| [`FDO-PPPOE-OFFLOAD-PLAN.md`](FDO-PPPOE-OFFLOAD-PLAN.md) | Remaining PPPoE acceptance (`T-M6-SP4` / Gate A8): 10,000-cycle session churn, fragmentation exhaustion, PPPoE-over-VLAN fallback, and IPv6 fragment-ID limits. |
| [`FDO-IPSEC-OFFLOAD-PLAN.md`](FDO-IPSEC-OFFLOAD-PLAN.md) | IPsec ESP acceleration via CAAM (`T-M6-4`): Tier 1 kernel crypto verification and Tier 2 FMan-to-CAAM fast-path staging. |
| [`FDO-WIREGUARD-FASTPATH-PLAN.md`](FDO-WIREGUARD-FASTPATH-PLAN.md) | Active WireGuard fast-path plan (WGFP): remaining software-path checks, zero-skb stages P2b-2 through P5, and kill criteria. |
| [`FDO-WIREGUARD-ACCELERATION-RESEARCH.md`](FDO-WIREGUARD-ACCELERATION-RESEARCH.md) | WireGuard acceleration research on Cortex-A72 and DPAA1: why ChaCha20-Poly1305 bypasses CAAM in favor of ARM64 NEON SIMD plus zero-skb forwarding. |
| [`TAILSCALE-HEADSCALE-WGFP-PLAN.md`](TAILSCALE-HEADSCALE-WGFP-PLAN.md) | Pinned, dormant stock packages first; independent client and server delivery on both channels. Co-location, kernel WireGuard and opt-in WGFP have separate gates. |
| [`FDO-SILICON-TELEMETRY-PLAN.md`](FDO-SILICON-TELEMETRY-PLAN.md) | Silicon-native telemetry: IPFIX flow accounting from hardware ehash counters and sFlow sampling boundaries. |
| [`FDO-SURICATA-OFFLOAD-PLAN.md`](FDO-SURICATA-OFFLOAD-PLAN.md) | Suricata IDS inspection paired with conditional FDO flow offload approval, revocation, and fail-safe bypass rules. |
| [`CC-ACL-OFFLOAD-PLAN.md`](CC-ACL-OFFLOAD-PLAN.md) | Static ACL / ntuple / `tc-flower` hardware backend: settled ehash ntuple facts (`0194`) and open Phase 2 drop-ACL work. |
| [`FDO-VENDOR-PARITY.md`](FDO-VENDOR-PARITY.md) | Current FDO vs NXP ASK parity scope, paired 10x10 test method, open evidence requirements, and verdict contract. |
| [`FDO-VENDOR-ASK-REVIEW.md`](FDO-VENDOR-ASK-REVIEW.md) | Source review of vendor NXP ASK `mono-1.2.2` (flowtable adapter replacing CMM) and recommendations R1 through R14 for FDO. |
| VyView ([`vyview-readonly-contract.md`](../specs/vyview-readonly-contract.md)) | Read-only telemetry UI for Frontier operational state; delivery gates live in [`FDO-MASTER-PLAN.md`](FDO-MASTER-PLAN.md) §4.10 U. |

## Performance harnesses and benchmark matrices

| Document | Owns |
|---|---|
| [`FDO-PERFORMANCE-TEST-HARNESS.md`](FDO-PERFORMANCE-TEST-HARNESS.md) | Reproducible throughput and CPU measurement procedure on the `dell1` to DUT to `dell2` rig (`bin/testrig-fdo-matrix.sh`). |
| [`FDO-PERF-MATRIX-PLAN.md`](FDO-PERF-MATRIX-PLAN.md) | Layer A multi-cell FDO performance matrix and system-metric battery across forwarding modes. |
| [`FDO-VENDOR-PERF-BATTERY.md`](FDO-VENDOR-PERF-BATTERY.md) | Head-to-head FDO vs vendor NXP ASK frame, flow, latency, and feature test suites (A through D). |
| [`TREX-NDR-PERF-PLAN.md`](TREX-NDR-PERF-PLAN.md) | TRex zero-loss NDR bitrate, packet-rate, and latency test plan across Linux kernel, FDO, and VPP dataplanes. |
| [`MONO-MATRIX-BENCHMARK-PLAN.md`](MONO-MATRIX-BENCHMARK-PLAN.md) | Comparative board benchmark matrix populating VyOS software forwarding vs hardware offload columns. |
| [`OFFLOAD-TEST-CATALOGUE.md`](OFFLOAD-TEST-CATALOGUE.md) | Hardware-offload functional test catalogue and regression matrix per capability. |

## VPP dataplane

| Document | Owns |
|---|---|
| [`VPP.md`](VPP.md) | VPP configuration, buffer/MTU limits, thermal sleep tuning, measured throughput, and health checks on the LS1046A board. |
| [`VPP-AFXDP-ZC-FULLSPEED.md`](VPP-AFXDP-ZC-FULLSPEED.md) | AF_XDP zero-copy repair and full-speed plan (`FDO-MASTER-PLAN.md` §4.5): stages P2 to P4 verified, P5 to P7 open. |

## Build, patches, security, and features

| Document | Owns |
|---|---|
| [`FDO-ISO-BUILD-AND-INSTALL.md`](FDO-ISO-BUILD-AND-INSTALL.md) | Building the single LS1046A ISO in CI, staging on the `lxc200` HTTP relay, and upgrading a live board via `add system image`. |
| [`DEV-LOOP.md`](DEV-LOOP.md) | Native TFTP kernel/DTB iteration loop for throwaway lab experiments (production board images come from CI). |
| [`TA-2026-07-18-002-patch-architecture.md`](TA-2026-07-18-002-patch-architecture.md) | Kernel patch architecture: three-layer audit, persistent canonical branch, risk tiers, and §17 compile/KUnit tripwires. |
| [`FDO-RENAMING-PLAN.md`](FDO-RENAMING-PLAN.md) | FDO (formerly ASK2) naming migration: collision inventory, compatibility rules, and namespace audit gates. |
| [`DNS-FORWARDING-FILTERING-PLAN.md`](DNS-FORWARDING-FILTERING-PLAN.md) | `T9806`: Python implementation and dual-channel qualification for native PowerDNS Recursor blocklists ([spec](../specs/dns-forwarding-filtering-spec.md)). |
| [`TRIXIE-TX4-TX1-REPORT.md`](TRIXIE-TX4-TX1-REPORT.md) | `TX-4` trixie vs rolling image diff (sysctl, capabilities, setuid, systemd units, packages, kernel config) and `TX-1` same-source reproducibility check. |
| [`STRONGSWAN-6.0.7-CVE-AUDIT.md`](STRONGSWAN-6.0.7-CVE-AUDIT.md) | `T-OA-B9`: strongSwan 6.0.7 vs 6.1.0 CVE reachability audit for VyOS IPsec configurations. |
| [`USERLAND-N1-N3-PREP.md`](USERLAND-N1-N3-PREP.md) | `N1`/`N3` preparation: `libbpf`/`libxdp`/`bpftool`/`iproute2` and FRR `stable/10.8` sources, patch apply matrix, consumer risks, and required CI/board proof. |
| [`CHANGELOG.md`](CHANGELOG.md) | Chronological build and release changelog (newest first). |

## Hardware, boot, and porting reference

| Document | Owns |
|---|---|
| [`BOOT-PROCESS.md`](BOOT-PROCESS.md) | Seamless `/boot/vyos.env` boot chain, U-Boot environment variables, memory map, clock tree, and MTD layout. |
| [`MONO-EFI-FIRMWARE.md`](MONO-EFI-FIRMWARE.md) | Proposal: firmware strategy, specification and plan for UEFI boot of VyOS, OpenWrt and OPNsense, alone or sharing one board. |
| [`UNIFIED-INSTALL-PLAN.md`](UNIFIED-INSTALL-PLAN.md) | Proposal: one signed installer for VyOS, OpenWrt and OPNsense on the Mono Gateway, with shared firmware-zone, manifest and rollback rules. |
| [`FIRMWARE.md`](FIRMWARE.md) | SPI NOR and eMMC factory firmware recovery and update procedure. |
| [`LED-DAEMON.md`](LED-DAEMON.md) | LP5812 RGBW status LED daemon and CLI control (`led`). |
| [`NETWORKING-DEEP-DIVE.md`](NETWORKING-DEEP-DIVE.md) | LS1046A FMan, BMan, QMan portals, VPP AF_XDP, and FDO packet-walk comparison. |
| [`PORTING.md`](PORTING.md) | Porting mainline VyOS ARM64 to NXP LS1046A: kernel config, DPAA1 drivers, SFP+ quirks, and device tree fixes. |
| [`BSD-PORT-ANALYSIS.md`](BSD-PORT-ANALYSIS.md) | Engineering effort analysis for porting FDO and DPAA1 drivers to FreeBSD, OpenBSD, and NetBSD. |
