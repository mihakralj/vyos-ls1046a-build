# ASK2 Master Plan

**Version 2.46.1 · 2026-12-07**

This is the single ASK2 task list and execution order for the release line
(Linux `6.18.65`, VPP `25.10`, Debian 12). Feature plans own detailed designs
and runbooks; `ASK2-VENDOR-PARITY.md` owns current measurement scope, method
and verdicts. Completed work, historical diaries, rejected approaches and
dated snapshots live in [`archive/`](archive/README.md), not in the active
backlog.

**Full vendor feature parity is not yet reached.** Routed, NAT, single-tag
VLAN, PPPoE, bridge/IRB, CEETM QoS, telemetry/IPFIX and WGFP are shipped and
silicon-verified, but inline IPsec ESP, multicast, tunnels, QinQ and PPPoE
relay remain open (§1.2).

**Release quality and head-to-head parity against `we-are-mono/vyos` are
tracked in three independent milestones (§4.10):** (1) Release Quality &
Completeness, (2) Dataplane Parity & Head-to-Head Evidence, and (3) VPP
Zero-Copy Lead.

**Deferred R&D edge channel:** The opt-in Linux 7.x / VPP 26.10 / Debian 13
research proposal is maintained separately in
[`ASK2-EDGE-CHANNEL-PROPOSAL.md`](ASK2-EDGE-CHANNEL-PROPOSAL.md). Only two
lightweight items from it remain active on the 6.18 release line: the
`strongSwan 6.0.7` vs `6.1.0` CVE assessment and the weekly advisory upstream
patch-rot radar (`T-OA-B9`).

## 1. Current state

### 1.1 Working baseline

Branch state and boards (updated 2026-12-06):

| Board / Ref | Image / Revision | Role |
|---|---|---|
| `dpaa1` / `main` | `dpaa1` at `7c9f8d71`, `main` at `ef6ef094`; published ISO `2026.12.04-0524-rolling`, Linux `6.18.65-1-vyos`, VPP `25.10.0-65` | Release line. SGMII `#53` lane-reset fix (`08eda472`), non-TCP IPv6 per-address-pair frag guard (`8fd38128`) and standalone rig harnesses (`4936f307`) landed after `2026.12.04-0524-rolling` and await the next release candidate |
| `.185` (DUT1) | ASK2 VyOS rolling (`6.18.65-1-vyos`) | Primary ASK2 rig DUT on the generators' root-namespace ports (`eth3`/`eth4`); `eth0` management |
| `.106` (DUT2) | Mono OpenWrt `25.12.6` + vendor NXP ASK (`6.12.118`) | Live vendor ASK reference DUT on the generators' `n106` ports |

Dell1 `.112` and dell2 `.113` drive `eth3`/`eth4`. Both DUTs carry the same rig
addresses, so run a test against one DUT at a time; `pppoe10` works only on
`.185` (the PPPoE server listens on the root-namespace port).

**Shipped since the 2026-11-27 baseline:**
- `F-332` 4-core KeyGen RSS on ehash MISS + per-port TCP RSS punt, `F-333`
  QMan/BMan portal IRQ pinning (`IRQF_NOBALANCING`), `F-334` IPv4-options /
  IPv6 Hop-by-Hop punt, `F-335` BMan SGT fragment buffer release in WGFP,
  CEETM 11-bit token-rate ceiling guard, bridge netfilter hook guard, and
  `vyos-1x-063` 16-packet offload gate (`63f84dd2`).
- `F-336` QMan portal IRQ period `100 -> 40 µs` (`f8be3df1`), `vyos-1x-031`
  stop forcing RPS on ASK-engaged ports (`e5321aaf`), conntrack-age offload
  gate (`9f0f525a`) and flood-floor drop (`92567f30`).
- A448 batched flowtable GC walks (`6d7573f8`, common fix `165`), SerDes
  SGMII lane reset + link-stuck watchdog (`08eda472`, `#53`), non-TCP IPv6
  one-HW-fragmenting-flow-per-address-pair guard (`8fd38128`), and fan
  latched boot-ready approval fix (`04fb9dcd`).
- Full Best-of-5 ASK2 benchmark campaign (post-`globr` X710 generators)
  consolidated into `benchmarks/mono-gateway-performance.csv` (`26454dc0`)
  and published in [`benchmarks.md`](../benchmarks.md) (`ada855a2`).

**Closed Oct–Nov gates (evidence archived in
[`archive/ASK2-MASTER-PLAN-2026-12-06.md`](archive/ASK2-MASTER-PLAN-2026-12-06.md)
and [`archive/ASK2-MASTER-PLAN-2026-10-19.md`](archive/ASK2-MASTER-PLAN-2026-10-19.md)):**
G1 one-line `offload ipv4|ipv6` auto-flowtable (`vyos-1x-058`), G2 PPPoE-over-VLAN
quick hardware gate, G3 core wire-level route/neigh/MTU/MAC + `ASK_CMD_FLUSH_FLOWS`
revocation (`943610c1`, patch `155`), G4 kernel multi-table dispatch (`F-323`),
G5a/G5b full mixed-profile IRB (`F-324`, `irb_mixed_profile=1`) + `F-325`
`fman_memac` allmulti IPv6 ND fix, G7 Track 0 Suricata/NFQUEUE commit-time
bypass guard (`vyos-1x-062`), G8 `ask.max_flows` admission budget (`262144`
default), G10 CEETM Phases 0–3, 4a+A460, A458, 5a WRED, 5b WBFS + VyOS CLI
(`vyos-1x-061` + `25351a66`), T1–T5 teardown lifecycle cold-boot verification
(`75f93351`/`1a2bde72`) + T6 A3 operator decision, F-266 transit + `REUSE=2` +
NAT44 FIN (`943610c1`), A14 TTL/hlim/neigh, R4 UDP churn v4+v6, Telemetry
Phase 1-A YNL + RFC 7011 IPFIX MVP (`a4ac4ecd`/`58096891`), WGFP composite
`wg+nat+pp+vl` + 600 s soak, and T3871 `interface-mapping.json` upgrade check.

### 1.2 Feature-parity blockers

These rows describe missing hardware outcomes, not features the kernel cannot
forward in software. Vendor source support is not a live benchmark.

| Area | Status / remaining gap | Owner / gate |
|---|---|---|
| IPsec ESP | **OPEN:** Full FMan→CAAM→FMan (Tier 2) or `dpaa_steer`→CAAM QI (Tier 1.5) path absent; SA lifecycle, v4/v6 tunnel mode, supported suites, NAT-T, ESN/anti-replay, rekey/expiry, encrypted fragmentation, SEC rate control, and VyOS strongSwan `hw_offload` integration | T-M6-4 / G9 / T-OA-C2; IPsec plan |
| Multicast | **OPEN:** IPv4/IPv6 routed multicast and MDB-owned replication absent | T-M6-MC / G6 |
| Bridge | **OPEN TAIL:** B7b access↔trunk (`1e845e2d`), G5b mixed-profile IRB (`F-324`) and `F-325` closed on silicon. Remaining: PPPoE-session bridging, B7b paired parity/capacity, and QinQ | T-M6-2; bridge plan |
| Multi-table dispatch | **OPEN CONSUMER:** Kernel G4 (`F-323`) and G5b ETH-HXS coexistence (`F-324`) closed on `.185` (byte-exact `pcd-snapshot` S1→S0, 0 extra MURAM). Remaining: G9 ESP class consumer and full routed+VLAN+PPPoE+bridge soak | T-M6-DISPATCH / G4 |
| VLAN | **OPEN:** QinQ/802.1ad/stacked tags and DSCP→PCP absent; routed PCP≠0 fallback needs board proof | T-M6-VLAN2 / G12 |
| PPPoE | **OPEN TAIL:** Encap/decap, MTU-shrink fragmentation and over-VLAN quick gate (G2) closed. Remaining: relay, 10,000-cycle soak, pool exhaustion and paired parity | T-M6-SP4 / G2; PPPoE plan |
| Tunnels | **OPEN:** 6in4 and 4in6 absent; other modes require vendor datapath proof before scope expansion | T-M6-SP5 / G11 |
| QoS | **CLOSED** (Phases 0–3, 4a+A460, A458, 5a WRED, 5b WBFS, 11-bit rate bounds `63f84dd2`, and VyOS CLI `vyos-1x-061` + `25351a66` all PASS on `.185`). Optional deferred follow-up: Phase 4b (`QM_EXPT_RATE` / `PREEMPT_POLICE_PKT`) | `ASK2-QOS-CEETM-PLAN.md` |
| Parser safety | **MOSTLY CLOSED:** F-266 TCP FIN/RST + NAT44 FIN, A14 TTL/hlim 0/1, and `F-334` IPv4 options / IPv6 Hop-by-Hop punts closed. Remaining: IKE/NAT-T control separation for G9 | T-M6-SP3 |
| Fragments | **OPEN POLICY GATE:** Generic fragment-flow acceleration absent; MTU-shrink fragmentation does not implement reassembly | T-M6-FR (software policy gate, not an assumed vendor gap) |

IPsec suite breadth is not a promise to enable unsafe algorithms. Preserve the
CAAM A24a GCM refusal until independently resolved. IPsec transport mode, IP
reassembly, NAT46/64 and GRE-over-IPv6 are not established vendor hardware
parity requirements on this board. Wi-Fi, RTP/VoIP/socket 3-tuple acceleration
are excluded. MACVLAN/ICC/packet capture have no vendor `cdx` handler and are
not parity blockers. Optional coarse-flow work is separate (§4.4).

### 1.3 Distribution completeness against the NXP-vendor VyOS image

Basis: static comparison on 2026-12-06 of published artifacts (neither ISO was
booted for this inventory): this repository `ef6ef094` (`2026.12.04-0524-rolling`,
minisign verified) vs `we-are-mono/vyos` `3221e508` (`2026.12.03-2339-mono`,
SHA256 sidecar verified, vendor ASK `mono-1.7.2` `ff512e35`).

| Area | Remaining gap | Owner / gate |
|---|---|---|
| NAT64 / SIIT | The image ships the VyOS `nat64` handler (`check_kmod(['jool'])`), but `jool`, `jool_siit`, `joold` and modules are stripped in `bin/ci-setup-vyos1x.sh` / `bin/ci-build-packages.sh`. VPP `nat64_plugin.so` is a separate path. (The §1.2 NAT46/NAT64 exclusion is hardware offload only, not this software CLI.) | T-OA-A1 |
| RTSP conntrack helper | `system conntrack modules rtsp` has no `nf_conntrack_rtsp` / `nf_nat_rtsp` in the image (same stripping) | T-OA-A2 |
| NetFlow | `system_flow-accounting.py` `apply()` starts `ipt_netflow`, but `vyos-ipt-netflow` / `ipt_NETFLOW` is absent (`ask-ipfix-exporter` is a separate exporter). Must first pass a Linux `6.18.65` compile-feasibility gate | T-OA-A3 |
| Handlers without backends | No CI check ties shipped VyOS CLI handlers to the kernel modules and binaries they require | T-OA-A4, T-OA-B1, T-OA-B2 |
| Required packages not enforced | `accel-ppp-ng` build/cache failure made fatal in `bin/ci-build-packages.sh`; extend the same hard gate to Jool, `nat-rtsp`, `ipt-netflow` (if feasible), `ask.ko`, VPP and `ask-ipfix-exporter` | T-OA-B1 |
| Upstream test coverage and freshness | `bin/ci-setup-vyos1x.sh` replaces `nose2` `make test` with `true`; `vyos-1x` base is pinned at `908f67c4` (171 commits behind vendor image at comparison); `vyos-build` follows a moving input | T-OA-B3, T-OA-B4, T-OA-B5 |
| Qualification of the exact ISO | No board acceptance suite runs against the published ISO hash before release; `08eda472` (`#53` SGMII fix) landed after `2026.12.04-0524-rolling` | T-OA-B6, T-OA-D1 |

Not gaps: remaining package differences between the two ISOs are tooling and
platform packages (ours adds `ask-ipfix-exporter` and cloud subpackages; the
vendor image adds debugging tools), not missing VyOS features.

## 2. Binding architecture

The maintained silicon/API authorities are
`arch/fman-microcode-210-programming-reference.md`, `arch/fman-fe-ehash.md`,
`arch/fman-pcd-api-reference.md`, `specs/fman-keygen-flow-key-spec.md` and
`DUAL-DATAPLANE.md`. Historical register dumps in the archive are not current
programming recipes. Resolve contradictions before touching code.

- Single image; S0 kernel/RSS at boot, S1 ASK per interface and IP family,
  S2 VPP overlay. ASK↔VPP transitions pass through S0 with a per-interface
  mutex. No build-time dataplane selection.
- The only engage leaves are `set interfaces ethernet ethN offload ipv4|ipv6`.
  VLAN/NAT/PPPoE/bridge are automatic parts of an eligible engaged port;
  PPPoE engages its source-interface port. Global kill switches include
  `vlan_offload`, `pppoe_offload`, `nat44_offload`, `nat66_offload`,
  `ipv6_hw_frag` and `bridge_offload`; bridge defaults on. No per-feature CLI.
- Kernel flowtable/tc, XFRM, switchdev FDB/MDB and route/neighbour state own
  objects. ASK is a hardware cache/translation layer, never a second
  CMM/FCI/askd control plane. Debugfs is diagnostic, not production control.
- Ehash is the production flow-scale mechanism. Preserve direct RCCB dispatch,
  per-egress no-confirm TX FQs, owned FE workspace (`FmPortSetFESupport`,
  `contextOffsetInWS=0`) and resource budgets. CC-tree is not a proven
  replacement classifier.
- Keep the shipped routed 50-byte dual-lane GEC key unless measured evidence
  justifies change. The historical EKFC-only 14-byte model is not today's
  routed recipe. Bridge B7a uses its distinct 16-byte L2 key. Raw CRC-64 uses
  reflected polynomial `0xC96C5795D7870F42`, seed `~0ULL`, no final complement.
- Normalize ingest into typed intent and use one action compiler: validate
  ordering, offsets, record size and resources before publishing. Keep owner
  cookie/generation, atomic publication and idempotent delete/flush under the
  shared lifecycle lock. Stale DESTROY cannot delete a newer record.
- Unsupported actions, unresolved neighbours, exhausted resources and failed
  readback return framework-appropriate fallback errors before `in_hw`.
  Never accept a rewrite as a no-op or call fallback successful after hardware
  has already modified/consumed a frame.
- RX is order-0/4 KiB; ASK configuration allows MTU 1280–9000 after Option B
  removed the `0177` MAC buffer-size clamp. This range is not blanket
  validation: selected jumbo FE observations and open current-image gates are
  documented in `ASK2-JUMBO-MTU-PLAN.md`. CPU SG reassembly is distinct from
  the FE-hit path; WGFP's sink releases non-contiguous descriptors (`F-335`),
  not evidence of WireGuard jumbo safety. Change MTU only disengaged, match
  endpoints, restore 1500 on exit/abort. Do not revive order-1 pools.
- MTU-shrink fragmentation retains F-262's owned frag-info and RX triple:
  params misc `|=0x40000000`, RCMNE `0x0e`, RFENE `0x22`, readback and reverse
  restoration. `ask.ipv6_hw_frag=1` is the default (`d5b0d358`) for vendor
  PPPoE IPv6 line-rate parity, with `ask_v6frag_*` (`8fd38128`) limiting
  non-TCP HW-fragmenting IPv6 flows to one per egress address pair;
  `ask.ipv6_hw_frag=0` remains the RFC 8200 / software-PMTUD opt-out, executing
  serialized (`ask_killswitch_mutex`), fenced (`nf_flow_table_fence_begin`/`end`),
  synchronous fail-closed SW (`nf_flow_table_revoke_match` via patch `155`) +
  HW withdrawal (blocking re-enable with `-EBUSY` until settled).
- Per-flow MURAM allocation is zero in the production ehash path. Do not
  revive archived allocators or CC-tree scale-out without a measured need.
- IPsec starts AES-CBC-SHA256; AES-CTR-SHA256 is a later suite. GCM remains
  refused for CAAM A24a until independently resolved. XFRM owns
  keys/lifetimes; no secrets in diagnostics.

## 3. Execution order

Work may proceed in parallel only where it does not bypass a named dependency.
Each silicon step needs its own reviewed change, CI image and cold-boot gate
under §6.

| Priority | Work | Current status & exit / dependency |
|---|---|---|
| 1 | **Release blockers & distribution completeness** (§1.3; §4.10 Milestone 1: A, B, D1–D3, D5, F2, G1) | **Active.** Ship and soak SGMII `#53` (`08eda472`, T-OA-D1); restore Jool/RTSP and gate `ipt_NETFLOW` 6.18.65 feasibility (A1–A4); enforce required-package, post-ISO manifest, restored `vyos-1x` unit tests, pinned inputs and exact-ISO qualification (B1–B7); assess `strongSwan 6.0.7` CVEs + weekly advisory patch-rot radar (B9); complete upgrade/rollback (D2), S0/S1/S2 transitions (D3) and 24 h release soak (D5). |
| 2 | **Open safety tails** (G3/G7 tails, IPv6 frag-ID check, wedges D4) | **Core G3, T1–T6, G7 Track 0, WGFP 600 s soak CLOSED.** Remaining: G3 request-to-containment leakage measurement, failed-delete fault test and restart persistence (§3.1.1); 2-flow silicon check for `8fd38128` IPv6 frag-ID guard; re-test IPsec NAT-T/IPv6/frag-ESP on the F-338 image (root cause fixed, plain ESP verified) and check the 1-in-57 WGFP spread+P6 FMan wedge against the same root cause (T-OA-D4, §5). |
| 3 | **Existing-path acceptance tails** | **16×6 matrix, Dual-TRex NDR/PDR, flow scaling, NAT44 FIN, R4, G8, G10 QoS, telemetry Phase 1-A/IPFIX, and T3871 upgrade CLOSED.** Remaining: PPPoE A8 (10k-cycle soak, pool exhaustion, paired parity), T-M6-A4 fault injection, bridge B2/capacity/B7b parity, 5-port eth0/eth1/eth2 hardening (§4.2), T3871 fresh-USB-install check, and full jumbo acceptance (`ASK2-JUMBO-MTU-PLAN.md`). |
| 4 | **Dataplane parity & head-to-head evidence** (§4.10 Milestone 2: C, F1, G2) | Complete vendor-scope matrix (`T-OA-C1`); implement inline IPsec (`T-OA-C2` / G9: Tier 1.5 `dpaa_steer`+CAAM QI or Tier 2 FMan→CAAM→FMan + strongSwan `hw_offload`) after D4; close remaining §1.2 gaps (`T-OA-C3`: G6 multicast, G11 tunnels, G12 QinQ/DSCP→PCP, PPPoE relay, T-M6-FR) per C1 scope; run same-rig head-to-head campaign against `we-are-mono/vyos` ISO (`T-OA-F1`). |
| 5 | **VPP zero-copy lead** (§4.5; §4.10 Milestone 3: E1–E3) | Independent track. P2 (`4023`) and P4 (`4024`) verified on DUT2. Complete P5 per-NAPI batched flush (`>=3.0 Gbit/s` + TRex S2 NDR), P6 multi-worker decision, and P7 `vyos-1x-010` fold + cold-boot CI ISO gate. |
| 6 | **Consolidation, scaling & optional breadth** (§4.3, §4.7, §4.8) | Phase 2 source cleanup (`ask_vlan_cc.c` residual shims, fixup folding, boot key selftest `-EPROTO`), remaining `ASK2-FLOW-SCALING-PLAN.md` fast-admission work, optional G7 Track 1/2 Suricata shunting (after §3.1.1 contract), optional G10 Phase 4b (`QM_EXPT_RATE`), and deferred R&D edge channel (`ASK2-EDGE-CHANNEL-PROPOSAL.md`). |

### 3.1 Vendor-gap status and dependency map

```mermaid
flowchart TD
    G1["G1 auto-flowtable (CLOSED)"] --> G7["G7 Suricata Track 1/2 (Track 0 CLOSED)"]
    G3["G3 core revocation (CLOSED; tail open)"] --> G4["G4 dispatch kernel (CLOSED; ESP consumer open)"]
    G3 --> G6["G6 multicast (OPEN)"]
    G3 --> G7
    G4 --> G5b["G5b mixed-profile IRB (CLOSED)"]
    G5b -. "bridge replication only" .-> G6
    G4 --> G9["G9 IPsec ESP Tier 2 (OPEN)"]
    G4 --> G11["G11 tunnels 6in4/4in6 (OPEN)"]
    G2["G2 PPPoE-over-VLAN (quick gate CLOSED; soak/relay OPEN)"] --> G12["G12 QinQ and DSCP-to-PCP (OPEN)"]
    G8["G8 max_flows budget (CLOSED)"]
    G10["G10 CEETM QoS Phases 0-5b + CLI (CLOSED; 4b optional)"]
```

| Step | Work | Status | Remaining gate / owner |
|---|---|---|---|
| G1 | R10 one-line `offload ipv4\|ipv6` auto-flowtable + FTP/SIP/PPTP exclusions (`vyos-1x-058`) | **CLOSED** (`2026-10-30`) | Kept under `T-OA-G1` regression gate |
| G2 | PPPoE over VLAN (`F-272`) | **Quick HW gate CLOSED** (`9.20–9.34 Gbit/s`) | Paired parity, 10k-cycle soak, pool exhaustion, relay (`ASK2-PPPOE-OFFLOAD-PLAN.md`) |
| G3 | R11 dependency retirement + `ASK_CMD_FLUSH_FLOWS` NAT-preserving SW+HW revocation (`943610c1`, patch `155`) | **Core wire-level CLOSED** (`0/0` stale wire pkts on blackhole, `a14-neigh` PASS, MTU/MAC/rule PASS) | Leakage measurement, failed-delete fault test, restart persistence (§3.1.1) |
| G4 | Multi-table per-port dispatch (`F-323`: top-down secondary schemes `31` down, CCOBASE rows `1..3`, 0 extra MURAM) | **Kernel + G5b CLOSED** (`ff05607c`, byte-exact S1→S0) | G9 ESP class consumer and full routed+VLAN+PPPoE+bridge soak |
| G5 | Bridge IRB (G5a routed→`br0`, G5b full mixed-profile IRB `F-324` + `irb_mixed_profile=1`, `F-325` `fman_memac` allmulti fix) | **G5a + G5b + F-325 CLOSED** on `.185` | PPPoE-session bridging, B7b paired parity/capacity (`ASK2-BRIDGE-OFFLOAD-PLAN.md`) |
| G6 | Multicast (IPv4/IPv6 routed MFC + MDB-owned replication) | **OPEN** | Per-stream learning, separate table/ageing, MAC `01:00:5e`/`33:33`, join/leave/retire + replication count (`T-M6-MC`) |
| G7 | Suricata inspection guard (Track 0) & optional flow shunting (Track 1/2) | **Track 0 CLOSED** (`vyos-1x-062`, live `A1–A3`/`B1–B3` PASS) | Track 1/2 disabled until E1 + explicit approval/revocation contract (`ASK2-SURICATA-OFFLOAD-PLAN.md`) |
| G8 | R9 admission budget (`ask.max_flows` default `262144`) | **CLOSED** (`2026-11-25`, 0 evictions on overflow) | Kept under `T-OA-G2` scaling gate |
| G9 | Inline IPsec ESP (AES-CBC-SHA256 first; GCM refused for CAAM A24a) | **OPEN** (blocked on `T-OA-D4` wedge) | Tier 1.5 (`dpaa_steer`+CAAM QI) vs Tier 2 (`FMan→CAAM→FMan`) + strongSwan `hw_offload` (`T-OA-C2`, `ASK2-IPSEC-OFFLOAD-PLAN.md`) |
| G10 | CEETM QoS Phases 0–3, 4a+A460, A458, 5a WRED, 5b WBFS, 11-bit rate bounds (`63f84dd2`) + VyOS CLI (`vyos-1x-061` + `25351a66`) | **CLOSED** on `.185` | Optional deferred: Phase 4b (`QM_EXPT_RATE` / `PREEMPT_POLICE_PKT`); kept under `T-OA-G1`/`G2` |
| G11 | Tunnels 6in4 and 4in6 | **OPEN** (conditional on `T-OA-C1`) | Encap/decap wire bytes, TTL/hlim, route/neigh, fallback (`T-M6-SP5`) |
| G12 | QinQ / 802.1ad and DSCP→PCP | **OPEN** (conditional on `T-OA-C1`) | Stacked-tag wire capture + HW hit; routed PCP≠0 fallback proof (`T-M6-VLAN2`) |
| G13 | R7 step 2 degraded mode (auto disengage/re-engage on sync timeout) | **DEFERRED** | Only if F-271 counters show a recoverable sync-timeout class |
| G14 | R6 PPPoE concentrator MAC in key (last 6 of 56 bytes) | **DEFERRED** | Only if WAN-segment spoofing threat is taken into scope |

### 3.1.1 Safety-first work contracts

1. **Policy revocation and containment.** Define owner, connection incarnation,
   namespace/zone, NAT mapping, policy epoch, direction and generation. On a
   policy change, stop new admission and fence REPLACE and deferred replay.
   Distinguish a request, `CONTAINED` by independently proven bidirectional
   quarantine, `RETIRED` after both records and in-flight work are settled, and
   `UNRESOLVED` on failure or uncertainty. Persist the fence, quarantine and
   unresolved ownership across relevant restarts until reconciliation or a
   proven reset. A conntrack deletion intentionally terminates a session and
   loses its NAT mapping; it is not hardware acknowledgement. Core G3
   route/neigh/MTU/MAC and `ASK_CMD_FLUSH_FLOWS` wire-level revocation passed
   cold boot (`943610c1`, patch `155`); request-to-containment leakage
   measurement, failed-delete fault test, and restart persistence remain open.
2. **Lifecycle and release hold.** T1–T5 closed on cold boot (`75f93351` /
   `1a2bde72`) and T6 closed by A3 operator decision (explicit release-note
   limitation: natural SYNC timeout is not live-triggered). Any future change
   to FE/QMan/DPAA/CAAM teardown keeps failing host models first, then bounded
   cold-boot silicon gates, never reclaiming or re-admitting uncertain owners.
3. **IPv6 fragment identity.** Concurrent oversize flows can reuse fragment
   IDs in FMan microcode and corrupt reassembly (§2, PPPoE plan). `d5b0d358`
   and `1a2bde72` keep `ask.ipv6_hw_frag=1` default with synchronous
   fail-closed `1->0` withdrawal, and `8fd38128` limits non-TCP HW-fragmenting
   IPv6 flows to one per egress address pair (`ask_v6frag_*` in `ask_flow.c`;
   TCP exempt via MSS clamping). **Still open:** 2-flow silicon verification of
   `8fd38128` (§5).
4. **WireGuard safety.** Core WGFP-v2 safety fixes (`dpaa_wgfp.threaded=1`,
   `wireguard.wgfp_rx_fast=2`, `F-322`, `F-335`, `WGFP_STUCK`,
   `dpaa_wgfp_port_quiesce`, `dpaa_wgfp_policy_revoke`) and cold-boot 600 s
   soak passed (`75f93351`). **Still open:** root-causing the historical
   1-in-57 FMan wedge under saturated spread+P6 before default-on spread
   (`T-OA-D4`, §5).
5. **Telemetry and inspection honesty.** YNL cached stats and
   `ask-ipfix-exporter` Phase 1-A are live-verified, including 8 per-cause
   software-fallback counters; sFlow 1-in-N packet sampling remains out of
   scope (Phase 0 Q2 = NO). G7 Track 0 (`vyos-1x-062`) blocks silent bypass of
   passive Suricata or forward-hook NFQUEUE unless explicitly overridden.
   Prefix shunting leaves approved remainders uninspected and makes no
   full-flow detection claim.
6. **Shaper and flood safety.** G10 CEETM shaping, WRED and WBFS are closed
   on silicon (`ASK2-QOS-CEETM-PLAN.md`), while true `cake`/sojourn-AQM stays
   in SW via the SW-qdisc guard. For flood resilience, measure admission
   pressure, established-flow survival, punt load, queue drops and management
   latency under approved recovery plans. Never flood-test the ingress policer
   (§6).

### 3.2 G3 retirement audit (current status)

| Event | Stale state | Retired by | Status |
|---|---|---|---|
| Route add, replace or delete | Egress port, next hop | `ask_fib_event` (`nf_flow_table_revoke_match` + HW retire; patch `155` `dst_cache`/`dst_cookie`) | **Cold-boot wire-verified** (`943610c1`) |
| Policy-rule add or delete | Routing decision | `ask_fib_event` (`FIB_EVENT_RULE_*`) | **HW-verified** |
| Neighbour MAC change or failure | `next_hop_mac` | `NETEVENT_NEIGH_UPDATE` (A14 rebuild) | **Cold-boot verified** v4+v6 |
| Device down/unregister, PPPoE down | Everything / SID | `nf_flow_table_cleanup` / `ask_pppoe_netdev_event` | **Covered** |
| Port / VLAN vif / `ppp` MTU or MAC change | F-262 MTU / `egress_mac` | `NETDEV_CHANGEMTU` / `NETDEV_CHANGEADDR` | **HW-verified** (`1612`, `ff05607c`) |
| Bridge join/leave, FDB move/age, VLAN/STP | Role, egress port, VLAN | `CHANGEUPPER`, switchdev FDB & blocking notifiers | **Cold-boot verified** (G5a/G5b) |
| Explicit policy flush (`ASK_CMD_FLUSH_FLOWS`) | Accepted flow | `ask_flow_policy_revoke()` (global fence + `nf_flow_table_revoke_all` + HW retire) | **Cold-boot verified** (`943610c1`); leakage & restart persistence open |
| Kill switches (`nat44/66_offload`, `ipv6_hw_frag`, `pppoe_offload`, disengage) | Class records | `ask_killswitch_mutex` + `nf_flow_table_fence_begin`/`end` synchronous withdrawal | **Cold-boot live-load verified** (`1a2bde72`) |
| Carrier loss without admin down | None (drops like SW) | None needed | **Parity** |

## 4. Open work program

### 4.1 Measurement and correctness

- **Vendor comparison (`T-OA-F1`):** `.106` OpenWrt reference comparison is
  complete in `benchmarks.md` and `benchmarks/mono-gateway-performance.csv`.
  The remaining head-to-head comparison is same-rig against the published
  `we-are-mono/vyos` ISO (`T-OA-F1`). Preserve raw data; no jitter or outlier
  trimming.
- **A2 / A13 / scale & A6 residuals:** connection rate with held sessions,
  8,000-session bidirectional PDR, install rate (target `>=2,370/s`, first
  insert `<2.6 s`, per-flow engage `<100 ms`), residual bidirectional
  retransmits and VLAN↔port MAC RX FIFO loss (stretch target `>=16.0 Gbit/s`
  VLAN↔port bidirectional).
- **A15:** 30-minute mixed-feature soak on the release candidate (superseded
  by the 24 h release soak in `T-OA-D5`), zero kernel errors, flat resources.

### 4.2 Five-port and plain-forward hardening

- **T-M7-2 S2:** emit `PREEMPTIVE_CHECKS_ON_PKT(0x05)` on every plain routed
  record, not only MTU-shrink records, only with owned frag-info and a measured
  regression gate.
- **T-M7-P5 (remaining):** `eth1` routed TCP/UDP HIT/load (needs a peer on
  `eth1`; `eth1`/`eth2` are unwired on `.185`), then `eth0` with serial
  recovery; all-five simultaneous trafficked churn; identical-tuple
  cross-ingress isolation. `eth0` is LAST and remains opt-in/high-risk.
- Per-port acceptance for `eth3` and `eth4` is DONE. Left for `eth0`/`eth1`/`eth2`:
  own RX PCD range and distinct TX FQ/channel, correct TTL/L2/checksums/owner
  and HW counters, both directions, MTU `1280/1500/2500/3600`, neighbour
  change, down/up, remove/reapply, cold boot, 100-cycle churn restoring S0
  PCD/MURAM/FQ baseline. 1G ports need wire rate without one-core saturation;
  concurrent 1G traffic must not regress `eth3↔eth4`.
- Port map (RX/TX/channel): `eth2 0x09/0x29/0x803`, `eth0 0x0c/0x2c/0x806`,
  `eth1 0x0d/0x2d/0x807`, `eth3 0x10/0x30/0x800`, `eth4 0x11/0x31/0x801`.
  Never engage `eth0` with SSH as the only recovery.

### 4.3 Phase 2 consolidation

Verify each candidate against today's tree before deleting/folding; old fixup
ranges are not blanket removal instructions.

- Physically remove residual `ask_vlan_cc.c` teardown/stat shims
  (`ask_vlan_cc_teardown_port`/`ask_vlan_cc_agg_stats` and Kbuild/genl/debugfs
  hooks), commented frees, duplicate `fe_buffer_setup`, legacy `offload_engage`
  and netdev-TX proxy counters that cannot distinguish HW/SW.
- Fold production `F_199`/`F_201`/`F_222`/`F_224`/`F_227`/`F_242` into owning
  canonical commits; verify round trip before exporting. Never hand-edit
  generated kernel patch hunks or export a fixup-mutated derived tree.
- Audit `F_236`/`F_238`/`F_239–F_251` individually for diagnostic-only removal
  or one debug Kconfig. Preserve active parser/selftest dependencies.
- Remove the duplicate 100 ms neighbour poller and cookie-pointer spelunking
  only after replacement tests prove route/session/NAT behavior.
- Replace disengage's global `conntrack -F` with port-owned teardown only
  after proving flowtable cannot immediately re-arm and unrelated NAT sessions
  survive. Preserve CR-003 fail-closed commit behavior.
- Add the missing boot key selftest/refusal gate: `-EPROTO` until
  `fman_pcd_key_selftest()` passes; experimental override only
  `fman_pcd.force_unverified=1`.
- CI budgets: `ask.ko <= 9.5k` LOC excluding tests, kernel PCD `<= 15k` LOC.

### 4.4 Deferred classifier work

**T-M6-5** CC-tree scale-out is deferred, not a parity prerequisite. `cc_test`
is retired and no CC-tree HIT is proven; increasing static-key constants alone
does nothing after CR-007. If a bounded coarse-policy requirement justifies
reopening, first build a new silicon classifier oracle and restore the deleted
ingest path behind it. Do not displace ehash.

### 4.5 VPP zero-copy follow-up

Separate from ASK2 vendor parity; owner `VPP-AFXDP-ZC-FULLSPEED.md`. P2 RX
correctness (patch `4023`) and P4 TX ZC confirmation + wakeup IPI (patch
`4024`) passed on DUT2 (ping 10/10 and 5× attach/detach). Remaining open
items: P3/P4 residuals (cold-start RX wakeup, pool-drift/ERN audit, lockdep,
`ask_align.c` coordination); **P5 / T-M4-4e** per-NAPI batched flush (D8) and
throughput `>= 3.0 Gbit/s` + TRex S2 NDR; **P6** multi-worker decision (D9);
**P7 / T-M4-5a/4g** fold into `vyos-1x-010-vpp-platform-bus.patch` and
cold-boot CI ISO gate. Tracked as Milestone 3 (`T-OA-E1`–`E3`) in §4.10.

### 4.6 Feature implementation and acceptance

#### 4.6.1 Kernel authority and fail-closed ownership

Flowtable/tc owns routed/NAT/VLAN objects; XFRM owns SAs; switchdev/bridge
owns FDB/MDB; route/neighbour callbacks own nexthops. Ingest adapters normalize
owner, cookie, generation, typed match/actions, ingress/egress and resolved TX
FQ before allocation. Resource/preflight failure must leave no cookie, record,
MURAM change or `in_hw`. No CMM/FCI/XML runtime control.

#### 4.6.2 Shared action compiler

Use one compiler for TTL/hop-limit, address/port/checksum, VLAN/L2,
enqueue/policer/replicate/CAAM actions. Compute typed offsets, validate
256/320-byte format limits, reserve bounded DDR/MURAM/FQ resources, read back
unreporting writes, then publish atomically. Preserve generations and exact
reverse teardown across every feature.

#### 4.6.3 Remaining capability owners

Feature gaps are enumerated in §1.2; distribution gaps in §1.3 and §4.10.
Detailed bridge, PPPoE and IPsec runbooks are subordinate to this plan.

#### 4.6.4 Program tasks and gates

- **T-M6-A1:** current MTU/performance/lifecycle battery plus FE record-byte
  identity for canonical-intent lowering.
- **T-M6-A4:** force resource failures before allocation/publication; no
  partial cookie/record, no `in_hw`, flat MURAM and correct SW forwarding.
  Requires ASK2-specific fault injection or a `failslab`-instrumented image
  (imported `flowtable_failslab.py` is CDX-only).
- **T-M6-SP1/SP2:** reusable parser compiler/artifact and typed owned
  load/readback/attach/detach/free API. Full arena budget `1984` bytes;
  bounds/refcounts and byte-exact restoration required. Vendor `$ccbase+0x30`,
  `0x4C0000`/`0x500002` and port binding must resolve ASK-owned objects, never
  be copied as runtime literals.
- **T-M6-SP3:** IKE/NAT-T control packets remain visible to the kernel before
  ESP offload. (F-266 TCP FIN/RST + NAT44 FIN, A14 TTL/hlim 0/1, and `F-334`
  IPv4 options / IPv6 Hop-by-Hop punts are closed.)
- **T-M6-SP4 / A8:** PPPoE 10,000 session cycles, pool exhaustion, soak, relay
  and paired parity (`ASK2-PPPOE-OFFLOAD-PLAN.md`).
- **T-M6-4 / IP1 / IP2 / A9:** build XFRM-owned inline ESP (Tier 1.5
  `dpaa_steer`→CAAM QI or Tier 2 `ehash→OH/SEC→TX`) with AES-CBC-SHA256 first
  (CAAM A24a GCM refusal stays until independently resolved). Remaining Tier 1
  measurements: routed gateway forwarding, IPv6 ESP, and SEC QoS register
  decode (`ASK2-IPSEC-OFFLOAD-PLAN.md`). Add/delete/update/lifetime/rekey,
  tunnel v4/v6, inbound/outbound, ESN, anti-replay, NAT-T, PMTU/fragments,
  peer interoperability, bad-auth/replay, reboot and disable fallback all gate
  `NETIF_F_HW_ESP`, advertised LAST. VyOS strongSwan `hw_offload` integration
  and SW fallback are `T-OA-C2` (§4.10).
- **T-M6-2 / A7:** current-image bridge B2/capacity (needs debugfs image),
  B7b paired parity and PPPoE-session bridging (`ASK2-BRIDGE-OFFLOAD-PLAN.md`).
- **T-M6-DISPATCH:** G4 kernel (`F-323`) and G5b ETH-HXS (`F-324`) closed on
  `.185` via direct KG scheme selection (`$nia = 0x480300 | id`, CCOBASE rows
  `1..3`, no LCV change). Remaining: G9 ESP class consumer and full
  routed+VLAN+PPPoE+bridge coexistence soak.
- **T-M6-MC / A10:** MDB/mroute-owned v4/v6 group objects with bounded
  `REPLICATE_PKT` / egress resources; join/leave, source-specific groups where
  supported, TTL/hop-limit, port down, churn, exhaustion and no duplicates.
- **T-M6-VLAN2:** QinQ/802.1ad/stacked tag semantics and DSCP→PCP; validate
  routed PCP≠0 fallback first.
- **T-M6-SP5 / TN / A11:** 6in4 and 4in6 via kernel tunnel netdev/intent;
  encap/decap wire bytes, TTL/hop-limit, route/neighbour changes and
  unsupported nesting fallback.
- **T-M6-QOS / A12:** Phases 0–5b + VyOS CLI closed (`ASK2-QOS-CEETM-PLAN.md`).
  Optional deferred follow-up: Phase 4b (`QM_EXPT_RATE` exception policer /
  `PREEMPT_POLICE_PKT`).
- **T-M6-FR / A11:** validate software handling of first/non-first,
  out-of-order, overlap/tiny fragments, IPv6 extensions, timeout/exhaustion
  and firewall/NAT safety.
- **T-M6-T3 / MV (conditional, not parity blockers):** only a concrete kernel
  wildcard-flow or MACVLAN requirement can activate these; never truncate an
  extracted key or infer wildcard semantics from `nf_flowtable`.

#### 4.6.5 Per-feature acceptance contract

No feature is complete until wire capture proves semantics and HW bypass,
kernel ownership/counters/lifetime are coherent, unsupported cases forward
correctly in software, and all of these pass:

1. Create/replace/delete/flush, neighbour/route change, down/up, config
   removal, unload and reboot.
2. Concurrent REPLACE/DESTROY/clear/disengage under DEBUG_LIST/lockdep;
   no stale generation, double free, poison or deadlock.
3. Forced DDR/MURAM/FQ/SA/replication exhaustion; no partial publication and
   snapshot/resource return to baseline.
4. Same-rig vendor comparison, SW control, per-core CPU/errors/MTU and no
   existing-path regression; required kernel control packets stay visible.
5. Firewall/NAT/XFRM/STP/VLAN safety and malformed-packet fallback.
6. `ask-check`, flow/counter/support-bundle visibility without secrets or
   production debugfs control. Advertise capabilities only after these pass.

#### 4.6.6 Global requirements

Keep separate match types and appropriate tables; one key-length constant per
type, checked against live extraction. Reserve before publication, teardown in
reverse, fail closed, read back every unreporting write and preserve
per-port/family isolation. No unbounded resources or speculative changes to
known-good encodings. TCP control, expiry, IKE/control, unsupported
fragments/extensions/actions and unresolved neighbours must not be silently
consumed.

### 4.7 Productization and beyond-vendor work

- **genl per-op policies (`20784423`):** shipped (`GENL_ADMIN_PERM`,
  `.netnsok = false`); optional `ynl-gen-c` generation from `ask.yaml` remains
  a future cleanup. Counter semantics: YNL serves a polled snapshot (up to
  ~2.3 s behind silicon), `last-seen-ns` is the poll time that saw growth,
  counters reset on re-create, `max-flows=0` means unlimited.
- **Preview & T-M8-5:** upstream-format series packaging, remaining structural
  reindent preserving required initializers, and external operator validation
  using `ASK-ISO-BUILD-AND-INSTALL.md`. KUnit stays opt-in (`kunit`), never a
  production default.
- **WireGuard:** `wg+nat+pp+vl` composite WAN path is silicon-verified at
  `4.50–4.68 Gbit/s`. Remaining: WGFP spread+P6 wedge resolution (`T-OA-D4`)
  before default-on spread (`ASK2-WIREGUARD-FASTPATH-PLAN.md`).
- **Suricata:** Track 0 guard closed (`vyos-1x-062`); optional Track 1/2 flow
  shunting requires E1 and completing
  [decisions and safety contract](ASK2-SURICATA-OFFLOAD-PLAN.md#decisions-and-safety-contract)
  before any code.
- **Memory:** consider DMA pools before increasing bridge caps (~9 KiB per
  record from page rounding). Preserve memory/resource accounting and
  collision-chain gates.

### 4.8 Line-rate generalizations

Proposals after release-blocking safety gates (each requires its own owner and
gate):

1. **Shared steer-to-consumer substrate (`dpaa_steer`).** Generalize
   `dpaa_wgfp.c` (per-CPU WQ6 sink FQ with 512 KiB tail drop, zero-skb drain,
   no-confirm TX FQ table, flow learning/aging/revocation) into a multi-consumer
   layer in `fsl_dpa` for WireGuard TX/RX, IPsec Tier 1.5, and inline IPS.
   Gate: WireGuard unchanged + two concurrent consumers with zero cross-delivery.
2. **IPsec Tier 1.5: sink → CAAM QI → egress.** Uses `dpaa_steer` + CAAM QI
   (patch `0134` `caam_qi_ext_consumer_register()`, unexercised so far) with
   response FQ to a second sink and egress table — no O/H port or FMan header
   manipulation required. Needs independent CAAM, buffer-ownership, ordering
   and lifecycle proof, plus CAAM A24a GCM resolution for AES-GCM suites.
   Owner: `ASK2-IPSEC-OFFLOAD-PLAN.md` (sequenced between Tier 1 and Tier 2).
3. **Zero-copy sink-to-stack hand-off.** Build skbs directly on DPAA buffers
   (as `contig_fd_to_skb()` does) to remove the ~1.5 KB copy on punts and
   WGFP P3 RX. Gate: `testrig-wgfp-soak.sh soak` flat BMan pools + P3 `down`
   gain.
4. **Generic order restoration (`qman_enqueue_orp()`).** Spread a single
   elephant flow across multiple cores with QMan ORP before egress. Gate:
   WireGuard G5 (`>=2.2 Gbit/s` single flow, `<0.1%` reject rate), only on a
   named single-flow need.
5. **Load-aware sink placement.** Use the 2 s silicon-counter aging pass to
   place newly admitted flows on the least-loaded sink.
6. **Remaining scaling items (`ASK2-FLOW-SCALING-PLAN.md`).** S0/S1
   wide-variety ladder baseline, S3/S4 lifecycle-lock narrowing and bucket
   caching, S5(2) in-place 6-byte MAC rewrite, S6 CLI/YNL admission counters
   (renumber patch above `063`), S8 fast admission (`PRIME=0`, `-EAGAIN` retry,
   single per-cookie record), and 30 s vs 120 s flowtable timeout decision.
7. **Release engineering (T3871).** Upgrade gate PASS (`2026-11-25`,
   `/config/interface-mapping.json` intact, 0 `hw-id` in `config.boot`);
   fresh-USB-install and rollback checks continue under `T-OA-D2`.

*Rejected/deferred from DPAA2 back-port review:* CC-tree/TCAM leaves (210.10.1
has no masked CC walker, FMan has no TCAM), Toeplitz/CRC32 software hash
alignment (KeyGen CRC-64 is already in buffer prepend and `skb->hash`),
lock-free control rings, QMan atomic FQs for handshake ordering, and sFlow
packet sampling (`REPLICATE_PKT` 0x02 has no 1-in-N selector).

### 4.9 Teardown safety status (T1–T6)

**CLOSED on cold boot (`2026.11.24-1847-rolling` `75f93351` and
`2026.11.25-0736-rolling` `1a2bde72`):** T1 (FE teardown ownership across
features a–f, `F-321`), T2 (FMan PCD disarm/arm order `F-310`/`F-311` +
live-load `nf_flow_table_fence_begin`/`end` disengage and `ipv6_hw_frag`
toggle), T3 (QMan portal MC timeout/wedge fence `F-319`), T4 (CAAM QI `F-318`
and DPAA `F-320` parent/FQ retention + `F-316` shared frame-mode offload CGR),
and T5 (`F-292`/`F-293` serialized first-port SYNC accounting). T6 (natural
SYNC timeout) is closed by operator decision (A3, 2026-11-21): injected-only
proof (`F-282`+`F-293`) accepted with an explicit release-note limitation that
natural-timeout recovery is not live-triggered. Full T1–T6 proof narratives
are preserved in `archive/ASK2-MASTER-PLAN-2026-12-06.md`.

### 4.10 Over and above the NXP-vendor VyOS image

Target: `we-are-mono/vyos` (`mono-1.7.2`). Progress is unbundled into **three
independent milestones** so shipping quality improvements and honest release
qualification are never blocked by multi-month dataplane features or VPP
research. Board runs belong to the coordinating session and the operator (§6).

- **Milestone 1 — Release Quality & Completeness (Workstreams A, B, D1–D3, D5, F2, F3, G1):**
  Every shipped VyOS CLI handler has its backend in the image (or an explicit
  compiled-feasibility disposition for `ipt_NETFLOW`), required-package and
  post-ISO manifest gates fail incomplete builds, `vyos-1x` unit tests and
  input pinning are restored, SGMII `#53` + upgrade/rollback + S0/S1/S2
  transitions + 24 h soak pass on one exact qualified ISO, and every README /
  plan claim matches the image.
- **Milestone 2 — Dataplane Parity & Head-to-Head Evidence (Workstreams C, D4, F1, G2):**
  Vendor-scope matrix (`C1`) decided, inline IPsec (`C2` / G9) and remaining
  §1.2 rows (`C3`) closed or evidenced non-goals, open wedges (`D4`) closed or
  default-off outside claims, and same-rig head-to-head campaign (`F1`) vs
  `we-are-mono/vyos` published with raw data and one stated loss criterion.
- **Milestone 3 — VPP Zero-Copy Lead (Workstream E):**
  VPP AF_XDP P5–P7 (`E1`–`E3`) qualified on the shipped ISO; spec and plan
  aligned with measurements.

```mermaid
flowchart TD
    A["A: Jool, RTSP, NetFlow feasibility (A1-A4)"] --> B2["B2: Post-ISO manifest gate"]
    B1["B1: Required-package gate"] --> B2
    B3["B3: vyos-1x tests"] --> B5["B5: Refresh cadence"]
    B4["B4: Pinned inputs"] --> B5
    B9["B9: strongSwan CVE + weekly radar"] --> B6
    D1["D1-D3, D5: SGMII, upgrade, transitions, 24h soak"] --> B6["B6: Exact-ISO qualification"]
    B2 --> B6
    A5["A5: Upstream CLI smoketests"] --> B6
    G1["G1: Lead regression gates"] --> B6
    F2["F2: Claim hygiene"] --> M1["Milestone 1: Release Quality & Completeness (F3)"]
    B6 --> M1
    B7["B7: Provenance"] --> M1
    D4["D4: Close wedges"] --> C["C1-C3: Vendor scope, IPsec G9, remaining §1.2"]
    M1 --> F1["F1: Same-rig head-to-head vs we-are-mono/vyos"]
    C --> F1
    G2["G2: Scale & QoS evidence"] --> F1
    F1 --> M2["Milestone 2: Dataplane Parity & Evidence"]
    E["E1-E3: VPP AF_XDP P5-P7"] --> M3["Milestone 3: VPP Zero-Copy Lead"]
```

#### Workstream A: stock-VyOS completeness (Milestone 1)

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-A1 | **Jool (NAT64/SIIT).** **CI/build IMPLEMENTED & locally built+signed+verified on `6.18.65-1-vyos`** (`bin/ci-build-oot-kmods.sh`, unstripped in `bin/ci-setup-vyos1x.sh`, cached/required in `bin/ci-build-packages.sh`, `bin/ci-pick-packages.sh`, `--custom-package jool` in `bin/ci-build-iso.sh`). **Board gate open:** verify on next CI ISO | Board: `modprobe jool` loads, `set nat64` commits, v6→v4 TCP/UDP/ICMP translate; on an engaged port NAT64 stays in SW with no bad HW record and clean `ask-check` | none |
| T-OA-A2 | **RTSP helper.** **CI/build IMPLEMENTED & locally built+signed+verified on `6.18.65-1-vyos`** (`bin/ci-build-oot-kmods.sh`, unstripped in `bin/ci-setup-vyos1x.sh`, `--custom-package nat-rtsp`). **Board gate open:** verify on next CI ISO and decide whether TCP 554 joins G1 auto-flowtable exclusions | Board: helper binds on RTSP SETUP and negotiated media works through NAT; port-554 decision proven on an engaged port | none |
| T-OA-A3 | **NetFlow (`ipt_NETFLOW`).** **Gate 0 PASSED & CI/build + commit-time warning IMPLEMENTED:** `ipt_NETFLOW.ko` + `libip*t_NETFLOW.so` built, signed and SKID/serial-verified against `6.18.65-1-vyos` (`bin/ci-build-oot-kmods.sh`, `--custom-package vyos-ipt-netflow`); commit-time offload-bypass warning added (`vyos-1x-064-netflow-offload-warning.patch`, `ask_inspection_guard.py`, host-tested). **Board gate open:** verify on next CI ISO | Board: `set system flow-accounting netflow` commits, `ipt_NETFLOW` loads, collector receives SW flows, and commit-time warning fires on an engaged port | none |
| T-OA-A4 | **Derive required backends from handlers.** **IMPLEMENTED & host-tested:** `bin/ci-verify-iso-manifest.py` statically AST-scans shipped `usr/libexec/vyos/conf_mode/*.py` for `check_kmod`/`verify_kmod`/`load_kmod` and verifies every non-excluded module exists in the ISO (`tests/test_milestone1_gates.py`) | CI report; deliberately stripped dependency fails build naming handler & kmod | none |
| T-OA-A5 | **Upstream CLI smoketests on the exact ISO.** Qualification schema and expected-failure validator implemented in `bin/qualify-iso.py`. **Board gate open:** run `vyos-1x` CLI smoketests on a booted board with the next CI ISO | Pass/fail list published with release; no unreviewed failure | A1–A3, B6 |

#### Workstream B: release contract and CI (Milestone 1)

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-B1 | **Required-package gate.** **IMPLEMENTED & negative-tested:** `accel-ppp-ng` and `jool`/`nat-rtsp`/`vyos-ipt-netflow` build/cache failures are fatal in `bin/ci-build-packages.sh`, and `bin/ci-check-required-packages.sh` (wired into `bin/ci-pick-packages.sh`) fails naming any missing or corrupt `.deb` (`tests/test_milestone1_gates.py`) | Negative test passing for all 7 required `.deb`s; next CI build verifies live | A1–A3 |
| T-OA-B2 | **Post-ISO manifest assertion.** **IMPLEMENTED & host-tested:** `bin/ci-verify-iso-manifest.py` runs inside `bin/ci-build-iso.sh` before artifact move/publish, asserting installed packages/modules/handlers and emitting `.packages.txt`, `.modules.txt`, `.dpkg-status`, and `.release-manifest.json` (`auto-build.yml` uploads & publishes all) | Deliberately incomplete ISO fails before publication; manifest attached to release | A4, B1 |
| T-OA-B3 | **Restore upstream `vyos-1x` unit tests.** **IMPLEMENTED in `bin/ci-setup-vyos1x.sh`:** replaced `true` stub with `unshare --net bash -ec "ip link set lo up && PYTHONPATH=python/ python3 -m nose2 -v"` so port-8080 probes run in an isolated netns. **CI gate open:** confirm green on next CI build | Tests execute in CI and gate publication; a failing test aborts packaging | none |
| T-OA-B4 | **Pin inputs and record them.** **IMPLEMENTED:** `VYOS_BUILD_COMMIT=22325421cc64772cae9f358593874641d4bffcf2` pinned in `versions.lock` and consumed by both `build_iso` and `publish` in `.github/workflows/auto-build.yml`; resolved revisions recorded in `.release-manifest.json` | Two builds from the same inputs produce the same package manifest | none |
| T-OA-B5 | **Upstream `vyos-1x` refresh cadence.** **REBASED (`908f67c4` → `f307bdf3`, +175 commits to `rolling` HEAD):** retired superseded patches `015` (T9638 `lscpu --json`) and `060` (T9635 native `kdump` auto default); shifted ASK2 interface migrations to `36-to-37`/`37-to-38` behind upstream T6513 (`35-to-36`, run idempotently in `37-to-38`); refreshed `010`, `031` (fixed `test_configd_inspect` `Config()` in `verify`), `059`, and `system_hardware_fan.py`; updated `Makefile` pylint CLI disable override for Trixie pylint 3.x. Base commit and `base_age_days` recorded automatically in `.release-manifest.json`; pinned + rolling checks active in `patch-rot-check.yml`. **CI + B6 board gate open.** | A refresh passes patch roundtrip, host gates and B6; base age recorded at each release | B3, B4 |
| T-OA-B6 | **Exact-ISO qualification.** **Tooling IMPLEMENTED & host-tested (`bin/qualify-iso.py`):** generates SHA256-bound qualification templates and enforces cold-boot + PASS across `ask-check`, `offload-quick`, A5, D1–D3 and G1. **Board gate open:** execute against the next CI ISO | One record per release: ISO SHA256, rig, boot type and results (§6) | A5, D1–D3, G1 |
| T-OA-B7 | **Provenance.** **IMPLEMENTED & host-tested:** `bin/ci-build-iso.sh` emits `.iso.sha256` and minisign-signed `.release-manifest.json.minisig`, `auto-build.yml` publishes them, and `README.md` publishes key ID `982AD6F93125C828`, public key, and clean-machine verification commands | Clean machine verifies an ISO using only `README.md` | none |
| T-OA-B8 | **Fix stale harness test.** **CLOSED:** updated `test_runner_uses_flattened_paths_and_collects_by_default` in `tests/_harness_tests.py` to expect `-B` and `PYTHONDONTWRITEBYTECODE=1` emitted by `tests/run_test.py` | Host harness passes (`pytest -p pytester -q --noconftest tests/_harness_tests.py`) | none |
| T-OA-B9 | **strongSwan `6.1.0` security bump & weekly advisory patch-rot radar.** **IMPLEMENTED & locally built (`6.1.0-2+vyos0`):** `bin/ci-build-strongswan.sh` builds pinned `debian/6.1.0-2` (`1dd7e0f9c3e2`) + rebased VyOS DMVPN/VICI/ML-KEM patches (`data/strongswan-patches/0001..0005`) + `python3-vici`, enforced as `>= 6.1.0-` in `bin/ci-check-required-packages.sh` and `bin/ci-verify-iso-manifest.py`, with IKEv1 disabled by default and `vyos-1x-065-strongswan-610-ikev1-warning.patch` updating `vpn_ipsec.py` warnings (`plans/STRONGSWAN-6.0.7-CVE-AUDIT.md`); weekly advisory watch-list radar + fixup gate added to `.github/workflows/patch-rot-check.yml`. **Board gate open:** verify IKEv2/VTI/DMVPN + IKEv1 warning on next CI ISO | Next CI ISO ships `strongswan 6.1.0-2+vyos0` (enforced by B1/B2) and passes IPsec IKEv2 + IKEv1-warning check on DUT1 | none |

#### Workstream C: offload scope (Milestone 2)

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-C1 | **Vendor-scope matrix.** Map every capability in vendor ASK `mono-1.7.2` (`docs/flowtable/README.md` and per-feature docs) to a §1.2 row and task ID, or an evidenced non-goal (transit ESP, GRE, IPIP, 6in4, stacked VLAN, multicast limits, PPPoE session bridging/relay, fragment flows) | No unmapped vendor capability; evidence in `ASK2-VENDOR-PARITY.md` | none |
| T-OA-C2 | **Inline IPsec in VyOS (G9 / Tier 1.5 + strongSwan integration).** Replace the `-EOPNOTSUPP` stub in `ask_xfrm_state_add()` (`kernel/ask/oot-modules/ask/ask_xfrm.c`) using either Tier 1.5 (`dpaa_steer` → CAAM QI `caam_qi_ext_consumer_register()`, §4.8 item 2) or Tier 2 (`FMan→CAAM→FMan`, G9) — record the architectural choice before coding. Add VyOS `hw_offload` swanctl template generation for eligible CHILD_SAs only. **Explicitly account for CAAM A24a:** AES-GCM remains refused in hardware (software fallback) until A24a is independently resolved, so initial HW offload covers tunnel-mode AES-CBC-SHA256 only | T-M6-4 gates pass; strongSwan negotiates `hw_offload`; ineligible/GCM SAs fall back cleanly to SW; peer interop; paired throughput vs `.106` and `F1`; `test_ipsec_offload_available` in `tests/ask2_offload.py` passes with xfail removed | D4 |
| T-OA-C3 | **Close remaining §1.2 rows to C1 scope.** Execute T-M6-MC, T-M6-VLAN2, T-M6-SP4, T-M6-SP5, T-M6-2 and T-M6-FR in §3.1 order until each ends in a §4.6.5 pass or evidenced non-goal | Every §1.2 row closed or excluded per C1 | C1 |

#### Workstream D: reliability and lifecycle (Milestone 1: D1–D3, D5; Milestone 2: D4)

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-D1 | **SGMII link loss (GitHub `#53`, open).** 1G RJ45 ports (`eth0`–`eth2`) lose link after warm reboot / 16–24 h uptime. Ship `08eda472` (RX/TX lane reset, link-stuck watchdog, `fsl,lane-macs`) in a release candidate and validate | On RC: N cold + N warm reboot cycles (N declared first, min 20) on all 5 ports with link up every time, plus `>=48 h` soak including a warm reboot; record boot type, image SHA and watchdog counters | none |
| T-OA-D2 | **Upgrade, rollback and installed-eMMC acceptance.** Fresh USB install to eMMC, upgrade via `add system image`, rollback to previous release; config, `/config/interface-mapping.json`, offload config and `ask-check` survive each boot (operator installs images, §6) | Pass on the exact ISO | none |
| T-OA-D3 | **Dataplane state transitions under traffic.** Exercise `S0→S1→S0` and `S1→S0→S2→S0→S1` under traffic with per-interface mutex; validator keeps rejecting ASK+VPP on one port (repeat S2 leg after E3) | 100-cycle loop, byte-exact `pcd-snapshot diff` at S0, MURAM/FQ/BMan flat, 0 kernel errors | none |
| T-OA-D4 | **Wedges as release blockers (Milestone 2).** IPsec DPAA wedge root-caused and fixed by `F-338` (§5); re-test NAT-T / IPv6 / fragmented ESP on cold boots before any inline-IPsec claim; close WGFP spread+P6 1-in-57 FMan wedge (§5) before default-on spread | Each §5 row closed, or affected feature stays default-off and outside claims | none |
| T-OA-D5 | **Release soak.** Mixed-profile soak (routed v4/v6, NAT, VLAN, PPPoE, WireGuard, bridge) `>=24 h` on RC with periodic `ask-check` | 0 kernel errors, MURAM/BMan drift flat, no link loss | D1 |

#### Workstream E: VPP / AF_XDP (Milestone 3)

Both images ship VPP 25.10, so VPP is parity until these pass on the shipped
ISO (`VPP-AFXDP-ZC-FULLSPEED.md`).

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-E1 | **P5 / T-M4-4e.** Per-NAPI batched flush (D8); single stream `>=3.0 Gbit/s` for 60 s; TRex S2 NDR | Measured on shipped ISO with loss criterion declared; raw data kept | none |
| T-OA-E2 | **P6 multi-worker decision (D9).** Record decision; if S2 stays single-queue by construction, state it in release notes | Decision recorded with measurement | E1 |
| T-OA-E3 | **P7 / T-M4-5a/4g.** Fold into `vyos-1x-010-vpp-platform-bus.patch` and add cold-boot CI ISO gate; promote `specs/vpp-dpaa1-ls1046a-spec.md` from DRAFT and label 2.47 Mpps unmeasured until measured; refresh or archive `plans/VPP.md` | Cold-boot ISO gate passes; spec and plan agree with measurements | E1, E2 |

#### Workstream F: evidence and claims (Milestone 1: F2, F3; Milestone 2: F1)

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-F1 | **Same-rig head-to-head vs `we-are-mono/vyos` ISO.** Boot published `we-are-mono/vyos` ISO (SHA256 verified) and ours on the same DUT/rig; run 16×6 `iperf3`, TRex NDR/PDR, 64 B flow-scaling ladder, WireGuard, PPPoE, VLAN, bridge, and completeness battery (NAT64, RTSP, NetFlow, QoS, IPsec). Method in `ASK2-VENDOR-PARITY.md`; raw data kept, no trimming; operator installs images (§6) | Paired verdict table per cell under one stated loss criterion; every cell below vendor has an owner task | A, B6, D1, G1 |
| T-OA-F2 | **Claim hygiene.** **(a), (b), (c) DONE in `README.md`** (`0.0044%` loss at `303,104` flows under `<=0.01%` criterion; best-of-5/3 selection rule + separate single-stream `1.32/3.24` vs 4-stream `4.70/4.77` WireGuard; `ask.ko` accurately described as out-of-tree + in-kernel FMan PCD). **Remaining:** (d) verify every documented offload default against `show offload config` on the next exact ISO; (e) never cite vendor deployment-scale claims as evidence | Every public figure traces to a run with criterion and selection rule; README and plans match the exact ISO | none |
| T-OA-F3 | **Release evidence bundle.** **CI wiring IMPLEMENTED** in `bin/ci-build-iso.sh` and `.github/workflows/auto-build.yml` (publishes `.iso`, `.minisig`, `.sha256`, `.release-manifest.json`, `.release-manifest.json.minisig`, `.packages.txt`, `.modules.txt`, `.dpkg-status`). Attach B6 qualification record + F1 table once generated | Bundle attached to release | B2, B6, B7, F2 |

#### Workstream G: keep and extend the lead (Milestone 1: G1; Milestone 2: G2)

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-G1 | **Lead regression gates.** **Host gate IMPLEMENTED & PASSING (`bin/ci-lead-regression-gate.sh`):** runs `bin/test-fixups.sh`, G7 Track 0, G10 QoS CLI, SGMII CDR, auto-flowtable (`058`) & NetFlow (`064`) checks, syntax checks, and Milestone 1 + fan + harness pytest suites. **Board smoke open:** run in B6 on the next exact ISO | Runs in B6 on the exact ISO; regression blocks publication | none |
| T-OA-G2 | **Scale and QoS evidence on RCs.** Re-run flow-scaling ladder (`262,144` directions default vs vendor `32,768`) and QoS phases under F2 criteria | No regression vs `ASK2-FLOW-SCALING-PLAN.md` and `ASK2-QOS-CEETM-PLAN.md`; included in F1 | none |

### 4.11 R&D edge channel (deferred)

Moved out of the release-line backlog to
[`ASK2-EDGE-CHANNEL-PROPOSAL.md`](ASK2-EDGE-CHANNEL-PROPOSAL.md). Do not start
7.x kernel, VPP 26.10 or Debian 13 porting work without explicit operator
opt-in; only `T-OA-B9` (strongSwan CVE assessment + weekly advisory patch-rot
radar) runs on the release line.

## 5. Open defects and limitations

Only genuinely open release-line defects and limitations remain here (resolved
items and edge-only 7.x / VPP 26.10 items live in
`archive/ASK2-MASTER-PLAN-2026-12-06.md` and `ASK2-EDGE-CHANNEL-PROPOSAL.md`).

| Item | Remaining issue / next gate |
|---|---|
| Image ships handlers without their backends (`2026.12.04-0524-rolling`) | `nat64` (`jool`), `flow-accounting netflow` (`ipt_NETFLOW`) and `conntrack modules rtsp` (`nf_conntrack_rtsp`/`nf_nat_rtsp`) lack shipped backends (§1.3). Next gate: T-OA-A1..A4, T-OA-B1..B2 |
| SGMII 1G link loss after warm reboot (GitHub `#53`, `eth0`–`eth2`, SerDes 1 / GPY115C) | Link drops after warm reboot and ~16–24 h uptime. Fix `08eda472` landed after `2026.12.04-0524-rolling` and lacks RC qualification. Next gate: T-OA-D1 |
| `strongSwan 6.0.7` vs `6.1.0` CVE exposure | **Remediated in CI/packaging (`plans/STRONGSWAN-6.0.7-CVE-AUDIT.md`):** bumped to `strongswan 6.1.0-2+vyos0` (`bin/ci-build-strongswan.sh`, IKEv1 disabled by default, `vyos-1x-065` warning, `6.1.0-` enforced by B1/B2). Next gate: IKEv2/VTI/DMVPN + IKEv1-warning check on next CI ISO |
| IPsec DPAA network wedge (all DPAA ports incl. `eth0`; `F-338`) | **Root cause fixed, variants to re-test.** `qm_set_memory()` zeroed the QMan FQD/PFDR windows through a cacheable mapping and cleaned the cache only on PPC (upstream regression `97777078d695`, v5.4); dirty zero lines written back after `INIT_PFDR` erased PFDR free-list nodes (11–17 per cold boot). A backlog deep enough to pop a zeroed node sets `PFDR_FP_HEAD=0` while `PFDR_FPC` stays large, so no error fires and every PFDR-needing enqueue stalls. Unpaced CAAM-JR ESP builds 120k–170k-frame TX-confirmation backlogs and reached it (plain IPv4 ESP 5/10 cold-boot cycles wedged; outcome predicted 10/10 from a pre-traffic free-list scan). `F-338` cleans the zeroed range to PoC on arm64 before `INIT_PFDR`: plain unpaced IPv4 ESP 0/10 cycles wedged (30/30 runs), 0 zeroed nodes on every cold boot. Next gate: 10 cold-boot cycles each for NAT-T (`encap espinudp 4500`), IPv6 ESP and un-clamped fragmented ESP |
| WGFP spread + P6 FMan wedge (`.106`) | Under saturated WireGuard spread + P6 (`wgfp_rx_fast=2`), ~1 in 57 runs wedges FMan globally (`fmfp_extc=0x80000000`, `ehash_sync_wedged`, cold power-cycle required) and ~1 in 56 black-holes one stream. Blocks default-on spread + P6. Next gate: `sercap.py` serial FPM capture under T-OA-D4 |
| IPv6 fragment-ID reuse (`8fd38128`) | Non-TCP oversize IPv6 flows are limited to one HW-fragmenting flow per egress address pair (`ask_v6frag_*` in `ask_flow.c`; TCP exempt via MSS clamping); `ipv6_hw_frag=0` opt-out stays. Next gate: 2-flow silicon verification check |
| F-308 `vlan-port-9k` bidir residual | `ask_align_gate()` holds margin `256` above MTU 3000 to avoid SG drops (MTU 1500 `vlan-port` wins `+23.7%`/`+20.9%` at margin `260`); at MTU 9000, `vlan-port-9k` bidir trails DUT2 by `-3.5%`/`-2.9%` (`14.5/14.5` vs `15.1/14.9`). Tracked in `ASK2-JUMBO-MTU-PLAN.md` |
| PPPoE 10k churn completion | `CYCLES=30 MODE=mix` and `CYCLES=20 MODE=mix|kill` pass after `be246329`/`55f26a73`; full 10,000-cycle soak still to complete (T-M6-SP4) |
| Short non-IP bridge frames | Historical FE hit-path freeze; restrict bridge offload to v4/v6 until a new cold-boot de-risk gate passes |
| 10G link-down invalidation | Bridge remote-carrier test is limited by the known carrier gap; do not claim it passed |
| F-076 / `eth4` debugfs direct arm | Unsupported `hit-engage`/`hit-disengage` can leave RX deaf; production YNL did not reproduce; diagnostic-only |
| CR-007 / `ask_vlan_cc.c` residual cleanup | Remove residual `ask_vlan_cc.c` teardown/stat shims and dead bookkeeping in Phase 2 consolidation (§4.3) |
| F-122 repeat-engage lifecycle confirm | Idempotence code exists; confirm repeat engage across remaining ports (`eth0`/`eth1`/`eth2`, §4.2) |
| VPP ZC refill under flood | Flood can freeze refill and drain pool; separate VPP track (`VPP-AFXDP-ZC-FULLSPEED.md`, Milestone 3) |
| A6 residuals | Residual bidirectional retransmits and VLAN↔port MAC RX FIFO loss (`>=16.0 Gbit/s` stretch target) |

## 6. Experiment and gate rules

- Qdrant/register/spec/live-vendor cross-check before FMan/PCD/kernel-fixup
  changes. Cold boot before silicon experiments; record boot type, image SHA,
  kernel, rig and exact conditions. One variable/key/flow/packet class.
- Begin new paths with pings, not floods. Never mutate `eth0` experiments;
  management testing requires serial capture and tested rollback.
- Forward and inverse land together. `pcd-snapshot capture/diff` must match
  warm S0 byte-exactly after teardown; MURAM/FQ/DDR return to baseline.
- MURAM is iomem: `memset_io`/`memcpy_toio`/`writel`/`readl`, zero after
  allocation; never write outside an owned allocation. Ehash buckets are DDR.
- Verify key length/layout and every unreporting write before engage or
  publication; preserve compile-time, KUnit and arm-time readback tripwires.
- Keep UAPI/`ask.yaml` and decoding synchronized; `ask-check` is the
  read-only production health contract, not a debug-milestone scoreboard.
- Any `fman_pcd.c`/`dpaa_eth.c` change retains the pass-through regression
  monitor as well as current HW-forwarding gates.
- IPv6 software/pre-HIT tests are capped at `<=100 Mbit/s`; use VyOS-configured
  DUT ULAs, not temporary raw addresses lost on commit.
- Operator installs images. Agents publish URL only, never run `add system
  image`/`install image`. Refresh both `latest.iso` and `latest.iso.minisig`;
  operator URL `http://192.168.1.137:8080/iso/latest.iso`.

## 7. Environment and evidence

Current rig: dell1 `.112` → DUT `eth3`/`eth4` → dell2 `.113`;
`bin/testrig-combo-matrix.sh` and `bin/testrig-offload-quick.sh`.
Use `ASK2-VENDOR-PARITY.md` for the current paired method and
`ASK2-PERFORMANCE-TEST-HARNESS.md` for operational detail. Do not mix the
archived 40-second dual-client baseline with the current 30-second `--bidir`
campaign. Old HELGA/heidi/LXC topology is historical only.

## 8. Document ownership and archive

| Document | Owns |
|---|---|
| `benchmarks.md` | Published current ASK2 benchmark results and `benchmarks/mono-gateway-performance.csv` |
| `ASK2-VENDOR-PARITY.md` | Current comparison scope, evidence and acceptance method |
| `ASK2-EDGE-CHANNEL-PROPOSAL.md` | Deferred opt-in R&D edge channel proposal (Linux 7.x, VPP 26.10, Debian 13) |
| `STRONGSWAN-6.0.7-CVE-AUDIT.md` | Reachability audit of strongSwan `6.1.0` CVEs against shipped VyOS `6.0.7` (`T-OA-B9`) |
| `ASK2-BRIDGE-OFFLOAD-PLAN.md` | Remaining bridge design and runbook |
| `ASK2-PPPOE-OFFLOAD-PLAN.md` | Remaining PPPoE acceptance and feature gaps |
| `ASK2-IPSEC-OFFLOAD-PLAN.md` | Tier 1/1.5/2 runbook; must satisfy this plan's scope/architecture |
| `ASK2-SURICATA-OFFLOAD-PLAN.md` | Inspection modes, Track 0 guard and proposed Track 1/2 safety contract |
| `ASK2-SILICON-TELEMETRY-PLAN.md` | Silicon counters, YNL telemetry, RFC 7011 IPFIX exporter and sFlow capability gate |
| `ASK2-QOS-CEETM-PLAN.md` | G10 CEETM QoS Phases 0–5b + VyOS CLI (closed) and optional Phase 4b |
| `ASK2-FLOW-SCALING-PLAN.md` | R9 capacity evidence, shipped scaling fixes and remaining S0/S1/S3–S8 items |
| `ASK2-PERF-MATRIX-PLAN.md` | ASK2 capability matrix and system-metric battery |
| `TREX-NDR-PERF-PLAN.md` | TRex NDR runner (`bin/testrig-trex-ndr.sh`) and S0/S1/S2 NDR matrix |
| `ASK2-JUMBO-MTU-PLAN.md` | MTU 1280–9000 enablement, F-308 guard, F-316 CGR and jumbo acceptance gates |
| `VPP-AFXDP-ZC-FULLSPEED.md` | VPP AF_XDP zero-copy follow-up (P2/P4 verified on DUT2; P5–P7 open) |
| `OFFLOAD-CAPABILITY-PLAN.md` | Vendor vs ASK2 mechanism for each remaining capability |
| `CC-ACL-OFFLOAD-PLAN.md` | Static ACL backend (open Phase 2 drop ACL; not a parity blocker) |
| `DUAL-DATAPLANE.md`, `specs/ask2-vlan-cli-grammar.md` §9 | Runtime/CLI contract |
| `specs/reference/nxp-ask-fmc/` | Vendor source oracle, never runtime config |
| `arch/fman-function-inventory.md` | Function/stub inventory |
| `TA-2026-07-18-002-patch-architecture.md` | Canonical patch process |
| `archive/README.md` | Historical documents and relocation map |

Pre-cleanup master snapshots are preserved verbatim at
`archive/ASK2-MASTER-PLAN-2026-12-06.md` (v2.45.0, commit `7c9f8d71`: closed
Oct–Nov gates, Nov 9 G4 probe table, F-266/A14 transit diaries, T1–T6
narratives, resolved §5 rows, and original §1.4/§4.11 edge text),
`archive/ASK2-MASTER-PLAN-2026-10-19.md`, `archive/ASK2-MASTER-PLAN-2026-10-15.md`,
and `archive/ASK2-MASTER-PLAN-2026-10-09.md`. Register layouts, offsets,
commands, dates and rejected hypotheses remain there verbatim.

When a gate closes, move its detailed evidence to the archive, remove the
completed task from this plan, update the owner/index and reconcile Qdrant.
Retain only the minimum current baseline needed to interpret unfinished work.
