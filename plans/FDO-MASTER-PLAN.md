# VyOS Frontier Master Plan

**Version 4.2.0 · 2026-12-29**

VyOS Frontier is this repository's build line: VyOS on the newest stable Linux
kernel and networking stack, with hardware offload where the silicon has it.
FDO (FMan DPAA1 Offload: `fdo.ko` plus the in-kernel FMan PCD subsystem on the
NXP LS1046A board) is the reference hardware backend.

This document is the active backlog of **remaining gaps, open defects, and
planned new features**. Achieved milestones, historical test diaries, and
superseded plans live in [`archive/`](archive/README.md).

## Current Baseline

Two channels publish side by side from two branches. The first paired release,
[`2026.12.23-2024-frontier`](https://github.com/hw-offload/vyos-ls1046a-build/releases/tag/2026.12.23-2024-frontier),
carries one image of each:

- **`rolling`** (publishes through `main`): Debian 12, upstream VyOS kernel
  (`6.18.x`) and package versions at build time, plus board support and FDO.
- **`trixie`**: Debian 13, Linux `7.4.0` final, and newest userland
  (`strongSwan 6.1.0`, `OpenSSH 10.6p2`, `wireguard-tools`, `VPP 26.10` track).

**Shipped and silicon-verified on FDO (LS1046A):** routed IPv4/IPv6, NAT44/NAT66,
single-tag 802.1Q VLAN (push/pop/translate, PCP≠0 SW fallback), PPPoE
encap/decap/over-VLAN + MTU-shrink fragmentation, bridge L2 (`B7a`/`B7b`) and
mixed-profile IRB (`F-324`/`F-325`), CEETM QoS (Phases 0–5b + WRED + WBFS +
VyOS CLI), silicon telemetry/IPFIX (Phase 1-A YNL + RFC 7011), WireGuard
fastpath (`wg+nat+pp+vl`), inline IPsec ESP (`W1-1`–`W1-7` full FMan→SEC→FMan
with AES-GCM/CTR/CBC/3DES, ESN, IPv4 NAT-T, `esp6`, post-SEC O/H fragmentation
`F-342`, SEC policer `F-344`, default on), Suricata Track 0 bypass guard,
`tc-flower` exact-match drop ACL, `monoledd` status LED daemon, and `F-338`
QMan cache-clean fix.

**In both branches, board proof pending.** `rolling` and `trixie` carry the same
`F-350`–`F-359` fixups, with FDO sources adapted to each kernel. The new
offloads are default off; only the routed two-tag push (`W3-2a`) has been seen
working on a cold board. These fixes passed host checks only:

| Fix | What it changes | Board check still needed |
|---|---|---|
| `F-352` drain | A second `INV0` SYNC after the verified detach replaces the single `FMBM_RST.BSY` poll before the punt profile and RSS scheme are freed | With `W3-7` (P2) |
| Inner-tag containment (`W3-2a`) | Flows entering on a VLAN with another VLAN above it, or on a bridge PVID, stay in software and cannot hit single-tag records | Spec §1.1, with P3 |
| `F-359` | Counts finished nftables commits, so an accelerated WireGuard peer must pass new INPUT rules again; a failed delete is held as `WGFP_STUCK` | New INPUT rule against an accelerated peer |
| `F-343` NAT-T delete | Settles a failed delete before its slot is reused (use-after-free) and removes outbound roots left by a WAN MTU change | SA churn and MTU change on a NAT-T tunnel |
| All-members rule (`vyos-1x-094`, `vyos-1x-096`) | A bridge or bond is offloaded only if every member port is | Mixed-member bridge and bond |

---

## 1. Binding Architecture and Safety Contracts

Authoritative silicon and API references:
[`arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md),
[`arch/fman-fe-ehash.md`](../arch/fman-fe-ehash.md),
[`arch/fman-pcd-api-reference.md`](../arch/fman-pcd-api-reference.md),
[`specs/fman-keygen-flow-key-spec.md`](../specs/fman-keygen-flow-key-spec.md),
and [`DUAL-DATAPLANE.md`](DUAL-DATAPLANE.md).

### 1.1 Dataplane and Silicon Invariants
- **Single image, runtime dataplane:** S0 kernel/RSS at boot, S1 FDO per
  interface and IP family (`set interfaces ethernet ethN offload ipv4|ipv6`),
  S2 VPP AF_XDP overlay. FDO↔VPP transitions pass through S0 under a
  per-interface mutex. No build-time dataplane switch.
- **Kernel authority:** Linux flowtable/tc, XFRM, switchdev FDB/MDB, and
  route/neighbour state own all objects. FDO is a fail-closed hardware cache,
  never a second CMM/FCI control plane. Debugfs is diagnostic only.
- **Ehash & key contracts:** Production routed key is the 50-byte dual-lane GEC
  key (`F-259`); bridge `B7a` uses its 16-byte L2 key. Raw CRC-64 uses
  reflected polynomial `0xC96C5795D7870F42`, seed `~0ULL`, no final complement.
  Per-flow MURAM allocation is zero.
- **MTU & fragmentation:** RX pools are order-0 / 4 KiB; MTU 1280–9000 is
  permitted (change only while disengaged; restore 1500 on test exit).
  MTU-shrink fragmentation retains `F-262` owned frag-info and the RX triple
  (`misc |= 0x40000000`, `FMBM_RCMNE = 0x0e`, `FMBM_RFENE = 0x22`) with
  readback and reverse restoration.
- **Port map (RX / TX / channel):** `eth2 0x09/0x29/0x803`,
  `eth0 0x0c/0x2c/0x806`, `eth1 0x0d/0x2d/0x807`, `eth3 0x10/0x30/0x800`,
  `eth4 0x11/0x31/0x801`. Never touch `eth0` in dataplane experiments.
- **Platform layering & VyView:** Board DTB/boot/SerDes/thermal files stay in
  `boards/<board>/` (`T-FR-P1`). Capability reporting uses the backend-neutral
  JSON v1 schema (`T-FR-P2`). VyView is strictly read-only with secret
  redaction (`T-FR-U1`).

### 1.2 Per-Feature Acceptance and Experiment Rules
Every silicon-facing change must pass the qdrant gate (`>=3` focused queries +
microcode/KeyGen cross-check), independent safety review, and cold-boot DUT
verification (one variable/key/flow/packet class per run; pings before load;
forward + inverse teardown leaving `pcd-snapshot diff` byte-exact to S0 and
MURAM/FQ/BMan flat; MURAM accessed strictly via iomem helpers within owned
allocations). Operator installs images; agents publish the URL + `.minisig`
only (except `deploy-dut`).

---

## 2. Remaining Gaps

### 2.1 FDO Silicon and Feature-Parity Gaps

**Vendor parity target:** NXP ASK `we-are-mono/ASK` `mono-1.7.4` + 67 commits
(HEAD `87950f7e`). The evidence map is
[`FDO-VENDOR-PARITY.md`](FDO-VENDOR-PARITY.md). Parity is reached when every
row of the table below is closed; rows marked *beyond parity* in the second
table do not count toward it.

```mermaid
flowchart LR
    H["P1 W2-6 hold-offs: closed on both channels (DUT matrix passed)"] --> PP["P2 W3-7 punt policer: gated, board proof pending"]
    PP --> Q["P3 W3-2a 802.1Q-in-802.1Q: opt-in, board verification pending"]
    Q --> T["P4 W1-8 ESP transport"]
    T --> TN["P5 W3-3 6in4/4in6"]
    TN --> MC["P6 W3-5 multicast"]
    MC --> TR["P7 W3-6 transit tunnels"]
    TR --> R["P8 W4-2/W4-3 recovery"]
    EV["Evidence: W2-1, W2-2, scale/CPS, 64B/IMIX, W4-1"] -.-> R
```

**Parity priorities and status.** The P1 candidate checks the original and
resolved FDO ingress and preserves supported bridge and bond paths. Both
channels passed the focused host suite, including the Trixie port of the
conntrack-zone and WGFP holds. The exact-candidate DUT matrix passed on both
channels (Rolling `2026.12.21-1516` on DUT1, Trixie `2026.12.21-1447` on DUT2,
cold-booted), so P1 is closed. P2's gated F-352 policer is on both channels,
default off; its punt-path silicon gate remains open. P3's routed two-tag push
is proven on a cold-booted DUT1; it stays default off because the routed key
does not see the inner tag. P4, P5, P6 and P8 are implemented on both channels,
default off, without board proof.
P7 remains deferred under its decision memo.

| Prio | ID | Capability | Current State | Remaining Gate |
|---|---|---|---|---|
| P1 | `W2-6` | VRF / receive-handler / xfrm-policy / conntrack-zone hold-offs on shipped fast paths | Closed. FDO checks logical, lower and resolved ingress, including VLANs identified by the tuple VID, and keeps bridge and bond paths only with a matching master. Exact-candidate DUT matrix on `eth3`/`eth4`, both channels cold-booted: routed and VLAN in hardware (9.2–9.4 Gbit/s); VLAN-in-VRF and non-default zone fall back to software and recover to hardware after release; mid-flow VRF attach/release retires and re-offloads every cycle; B7 bridge in hardware (9.4 Gbit/s one-way, 18.0–18.4 Gbit/s bidirectional, v4/v6, reversible PCD); WGFP falls back under inbound XFRM, VRF and macvlan and recovers after removal; active-backup bond in hardware both directions, eth4 clean after release; `fdo-check` READY (44/46 OK, two unrelated carrier warnings) | Carry equivalent holds into P5 before enable. Any VRF or bond cycling test must first install main-table `unreachable` guards for the test subnets: without them, flows created mid-release follow the default route to `eth0` and FDO offloads that leak in hardware |
| P2 | `W3-7` | CPU exception (punt) policer (`QM_EXPT_RATE`, devlink `punt` trap policer) | Gated F-352 policer is on both channels; host and fixup checks passed. A `rolling` image was cold-booted on DUT1, and both channels report `punt_rate_enable=N`; `devlink trap policer show` lists only SEC policer 2, not punt policer 1, so the punt path remains unvalidated and production enable is rejected. For the board test, the load-time module option `punt_rate_validate=1` (default off, logged as lab only) arms the policer. Defaults are PIR 195,312 pps (the vendor exception rate), CIR 97,656 pps, CBS 1,024 and PBS 2,048 packets. The policer meters every routed ehash MISS, so PIR also caps software forwarding per ingress port (about 2.3 Gbit/s at 1500 bytes). The fix installs and verifies the per-port profile and programs the root/class MISS rows before publication, not after engage. Teardown runs a second `INV0` SYNC after the verified detach; a failed SYNC keeps the profile and RSS scheme. Runtime destroy retains an uncertain profile and blocks slot reuse. F-278 suppresses supported FMan sysfs unbind; PCD release can otherwise not veto devres teardown and is only reachable during immediate action-registration failure before consumers exist. Parser-direct control punts bypass the ehash MISS policer. | With `punt_rate_validate=1` and a PIR of a few packets per second, cold-test the exact MISS-to-PLCR-to-RSS path with single pings, the SYNC drain (a completed `INV0` SYNC after verified detach, before the profile and RSS scheme are released) and re-engage on `eth3`/`eth4`. Verify no-PMR ownership, bounded rate/counters, per-port isolation, non-head misses, and unchanged F-329/F-344. Measure offloaded, software-forwarded and new-connection rates with the policer off and at its defaults before any default-on decision. Then add devlink control. Never flood-test the ingress policer |
| P3 | `W3-2a` (`G12`) | Two stacked 802.1Q tags, key is port + 5-tuple without the tag (`specs/w3-2-qinq-8021ad-spec.md`) | `F_350.py` (`0x42` `num_hdrs=2`, 16 B param) and routed `fdo.ko` support landed on both channels behind the default-off `qinq_offload` flag; cold DUT1: routed push hits hardware with both tags on the wire, a plain bridge keeps both tags, two-tag ingress stays software. Containment on both channels (host-checked): a flow entering on a VLAN with a second VLAN above it, or on a bridge PVID, stays in software, because a stacked frame could otherwise match a single-tag record with the same outer VID and 5-tuple | Verify on a cold board that a VLAN with a second VLAN above it stays in software and that linking one retires live records (spec §1.1); then decide on default enable. No `FMPR_PxCTPID` change needed for parity |
| P4 | `W1-8` | ESP transport mode (vendor `cdx/ask_flowtable_ipsec.c`, `docs/flowtable/ipsec.md:265`) | Implemented on both channels, default off (`ipsec_transport=1`): legacy-protocol PDBs, S/G outbound, in-place inbound ([`w1-8-esp-transport-spec.md`](../specs/w1-8-esp-transport-spec.md)); IPv4 options and IPv6 extension headers refused until K2; board proof K1-K5 pending | Transport encap/decap PDBs with the frame's own IP header length (options included), inbound `xfrm*_transport_finish()` equivalence, cold-device B IPv4 then IPv6 |
| P5 | `W3-3` (`G11`) | 6in4 (`sit`) and 4in6 (`ip6_tnl` ipip6) (`specs/w3-3-tunnels-6in4-4in6-spec.md`) | Encap-only offload implemented on both channels, default off (`tunnel_offload`): `fdo.ko` gate, underlay neighbour follow, MTU rule and revocation, `F-358` `0x44` emitter; decap stays software (D2). Both channels carry the D1 delivery patch (`fixes/186`: `DEV_PATH_TUNNEL` hop, `TUNNEL_ENCAP` entry; on 7.4 also 4in6 in the software flowtable), checked in qemu by `tests/flowtable-tunnel-e2e` | Board proof B1-B6 on cold device A (`sit` then `ip6tnl`); decap after `F-266` proof and an SP slot |
| P6 | `W3-5` (`G6`) | Routed IPv4/IPv6 MFC and bridged MDB multicast, at most 8 listeners (`specs/w3-5-multicast-replicate-spec.md`) | Routed MFC offload implemented on both channels, default off (`fdo.mc_offload`): `F-355` `OWNER_MC` roots in the ROUTED table with `REPLICATE_PKT` (`0x02`) chains of up to 8 members, chain swap + INV0 SYNC, no MURAM writes; bridged MDB tracked only; host, ASan/UBSan and KUnit `fdo_mc` tests pass; silicon unproven | Board proofs P1-P8 (spec A10) on cold device A, eth3 only: IPv4 MFC → IPv6 MFC; bridged MDB after P6 |
| P7 | `W3-6` | Transit ESP v4/v6 and GRE, IPIP, 6in4 over IPv4, untranslated, keyed on address pair + protocol (vendor `docs/flowtable/transit.md`, cdx `transit`, patch 174) | **Deferred by [`specs/p0-7-transit-tunnels-decision.md`](../specs/p0-7-transit-tunnels-decision.md)** (upstream `nf_flowtable` offloads TCP/UDP only; vendor relies on an out-of-tree hook). `fdo_flow_offload.c` admits ports-bearing TCP/UDP only (`:2252`). Until re-opened this is a recorded parity exception | Re-open only under the memo's trigger (a) or (b). Trigger (b) needs both a silicon-qualified `W3-5` 3-tuple table and an operator workload that software forwarding cannot carry; then cold device A one protocol at a time (ESP, GRE, IPIP, 6in4) |
| P8 | `W4-2` / `W4-3` | Datapath restart and same-boot recovery after an unproven delete | `F-356` opt-in port recovery and `fe_orphan_readmit` implemented on both channels, default off, host fault tests pass; cold-board proof (spec §8) pending | `W4-2` gate below; `W4-3`: retire and readmit after an unproven delete without a cold boot, flat MURAM/FQ/BMan |

**Parity evidence gaps** (feature present, measured proof missing):
`W2-1` PPPoE 10k churn and paired parity, `W2-2` B7b paired parity/capacity,
connection/session scale and CPS, 64-byte and IMIX sweeps, `W4-1` 24 h soak.
No board runs vendor ASK, so vendor comparisons are against source and
archived runs (P0-7 live capture stays open).

**Other silicon gaps, hardening, and beyond-parity work:**

| ID | Area / Gap | Current State | Remaining Gate |
|---|---|---|---|
| `P0-4` (tail) | 10G RX FIFO A/B at 9k (`vlan-port-9k` `-2.4%..-3.5%` mEMAC `rdrp` residual) | Localized to mEMAC RX FIFO drops | Cold-boot A/B `fsl_fm_rx10g_fifo_kb` 80 vs 112 KiB (boot-time only, patch `0179`) |
| `P0-5` (`eth0`) | Repeat-engage on management port `eth0` (`eth1`/`eth2` closed) | Opt-in, LAST | Serial capture, tested rollback, explicit operator approval |
| `P0-6` (tail) | Pre-allocation fault injection for DDR/MURAM/FQ/SA | Host rollback model & debug-only `fault_sa_alloc_nth`/`fault_fq_alloc_nth` landed | Board-verify on `kunit=true` image; zero partial record, flat MURAM |
| `W2-1` | PPPoE A8 soak & parity (`FDO-PPPOE-OFFLOAD-PLAN.md`) | Short churn & over-VLAN quick gate closed | 10,000-cycle unattended churn (`testrig-pppoe-churn.sh`), pool exhaustion, paired parity |
| `W2-2` | Bridge B2/capacity & B7b paired parity (`FDO-BRIDGE-OFFLOAD-PLAN.md`) | B7a/B7b & IRB closed | B2/capacity on debugfs image; B7b paired parity/capacity |
| `W2-3` | Short non-IP bridge frames de-risk (*beyond parity*: vendor keeps non-IP EtherTypes in software) | Bridge restricted to v4/v6 | Cold-boot sacrificial-port gate (1 EtherType at a time, pings first); unblocks `W3-4` |
| `W2-4` | 10G remote-carrier bridge invalidation | Rig lacks automated carrier drop | Drive switch port shutdown or SFP pull; verify record retirement or document rig limit |
| `W2-5` (`T-M6-FR`) | Fragment handling software policy | Spec (`specs/w2-5-fragment-policy.md`) & A11 host suite landed | Run A11 software fragment battery live on engaged device A ports |
| `W3-1` (`G12`) | DSCP→PCP offload (`specs/w3-1-dscp-pcp-spec.md`) (*beyond parity*: removed from vendor `mono-1.7.x`) | Spec with approved decisions (§3.7), host tests, `F_350.py` (`0x42` bit 30), `F_354.py` FMan-global 8-byte map owner API (shadow + replay, byte readback, single owner port) and `fdo.ko` owner-port + homogeneity check landed; default off | Cold-device A board proof (spec §3.5): map readback, wire PCP per class, 2-tag behaviour, replay after table recreate |
| `W3-2b` (`G12`) | 802.1ad S-tag (*beyond parity*: vendor declines 802.1ad) | Shares `W3-2a` code | After `W3-2a`: cold-device A `FMPR_PxCTPID` (`0x88A8`) + G4 `VLAN1`/`VLAN2` key extraction; routed then bridged 802.1ad |
| `W3-4` | PPPoE-session bridging (`specs/w3-4-pppoe-bridge-and-relay.md`) (*beyond parity*: vendor keeps session frames in software) | PPPoE relay (`0x45`) closed as no-go; `0x8864` bridging landed behind `fdo.bridge_pppoe_session=0` | Pass `W2-3`, then cold-device A `bridge_pppoe_session=1` lifecycle gate |
| `W4-1` | `T-M6-DISPATCH` 24 h combined soak | Individual classes verified | 24 h routed + VLAN + PPPoE + bridge + ESP soak; flat MURAM/FQ/BMan; S1→S0 `pcd-snapshot diff` byte-exact |
| `W4-2` | `M3-3f` FMan port recovery (`fman_pcd_port_recover`) (parity row P8) | `F-356` implemented on both channels, default off (`specs/w4-port-recovery-spec.md`, D1-D5 approved); host harness `bin/test-fman-port-recover.py` | Cold-board proof on `eth3` per spec §8 (injected depletion, five same-boot cycles, two cold boots), then default-on in a separate commit |
| IPsec `§2g` | VTI steering & RFC 9611 per-CPU SAs (`FDO-IPSEC-OFFLOAD-PLAN.md` §2g) | `caam-check` §5c SEC QoS decode + `fdo_xfrm.c` `if_id`/`pcpu_num` fail-closed inbound matcher landed; outbound VTI flows carry their SA (`fixes/4100`, `fdo.ipsec_vti`, default off) | Cold-device B verification of outbound VTI; inbound VTI steering |
| `T-M7-P5` / `S2` | 5-port hardening & plain-routed `0x05` | `eth3`/`eth4` done; `eth1`/`eth2` engage done | `eth1` routed HIT/load, 5-port simultaneous churn, cross-ingress isolation; evaluate `0x05` on plain routed records |
| Phase 2 cleanup | Code consolidation & boot key selftest | Residual shims remain | Delete dead `fdo_vlan_cc.c` shims; fold `F_199`/`F_201`/`F_222`/`F_224`/`F_227`/`F_242`; audit `F_236`–`F_251`; boot `fman_pcd_key_selftest()` `-EPROTO` gate; keep `fdo.ko <= 9.5k` / PCD `<= 15k` LOC |

### 2.2 Distribution, Channel, VPP, and Qualification Gaps

**Release qualification (`2026.12.23-2024`).** Both exact ISOs passed all seven
gates and were promoted as the first paired release
([notes](../release-candidates/2026.12.23-2024.md)):

| Gate | `rolling` (6.18.70, DUT1) | `trixie` (7.4.0, DUT2) |
|---|---|---|
| `fdo-check` | READY, cold boot | READY, cold boot |
| `G1-lead-gate` | 400 passed | 405 passed |
| `offload-quick` | 20/20 in hardware | 20/20 in hardware |
| `A5-smoketests` | 105 passed, 9 reviewed hardware exceptions | same, `TX-3` parity OK |
| `D1-sgmii` with `D5` 2.5 h parallel soak | 20 warm + 20 cold; soak 8/8 | 20 warm + 20 cold; soak 10/10 |
| `D2-upgrade-rollback` | upgrade, rollback, return; USB install signed off | same, plus channel switches (`TX-8`) |
| `D3-transitions` | S0/S1 100/100; with VPP 20/20 | S0/S1 100/100; with VPP 20/20 |

A5 passed after four fixes: the 802.3ad speed-0 log (patch 185), local NetFlow
collectors (`vyos-1x-086`), the RADIUS IPv6 client (`vyos-1x-087`) and VLANs on
a VPP XDP port (`vyos-1x-088`).

This record covers those two ISOs only. Later builds need their own gates. The
2.5 h soak (`DURATION=9000 REBOOT=1`) must exceed the 7440 s conntrack timeout
that retires offloaded flows. A 12 h extended soak is also required after a
kernel version, FDO/FMan/PCD, SerDes/device-tree or `vyos-1x` pin change, and
at least monthly.

| Track / IDs | Remaining Work | Exit Gate |
|---|---|---|
| **Next paired release** (`T-OA-A5`, `B5`, `B6`, `D1`, `D2`, `D5`, `F3`, `G1`) | Qualify a pair built after the Tailscale, `F-350`–`F-359` and VPN changes: all seven gates, the 12 h extended soak, and the board checks for the fixes listed under Current Baseline. External `ASF-10G-T` copper SFP+ link check (`#54`) | Exact-ISO `bin/qualify-iso.py` records and reviewed release notes merged to `main` |
| **`trixie` channel & Linux 7.4** (`TX-1`–`TX-10`, `T-FR-B1`, `C5`, `K6`, `Q3`) | Done: `TX-3` smoketest parity, `TX-8` channel switch, `TX-10` feeds, 7.4 final. Offline part done: `TX-1` (functionally reproducible, not bit-for-bit) and `TX-4` ([report](TRIXIE-TX4-TX1-REPORT.md)). Remaining: the report's board comparison and preemption decision (`TX-4`); scratch chroot rebuild (`TX-2`); same-board WGFP 4–7% delta A/B (`TX-5`); debug-flavor `C5` + `Q3` defect re-tests (`TX-6`); silicon qualification beyond the release gates (`TX-7`); stale `bookworm`/`6.18` cleanup (`TX-9`) | `TX-6` clean on Linux 7.4 final; `TX-7` recorded |
| **VPP 26.10 AF_XDP ZC** (`T-FR-V1`–`V4`, `T-OA-E1`–`E3`, `vyos-1x-069`) | Build `BUILD_VPP_2610=1` + DPDK 26.07 (`V1`/`V2`); board-verify `vyos-1x-069` `>1766` MTU guard; repeat P2–P4 on VPP 26.10 cold device B (`V3`); complete P5 batched flush `>=3.0 Gbit/s` + TRex S2 NDR (`E1`), P6 multi-worker / `soft-rss` decision (`E2`/`V4`), and P7 cold-boot ISO gate + `T-OA-D3` S2 repeat (`E3`) | `VPP-AFXDP-ZC-FULLSPEED.md` P5–P7 pass; promote `specs/vpp-dpaa1-ls1046a-spec.md` |
| **Userland & OOT kmods on 7.4** (`T-FR-C1`, `N1`–`N5`) | Populate runner `FEED_ARCHIVE_DIR` (`C1`); bump `libbpf`/`libxdp`/`bpftool`/`iproute2` (`N1`); strongSwan 6.1.0 DMVPN rebase & interop (`N2`); FRR `stable/10.8` + G3 churn (`N3`); build/verify `jool`, `nat-rtsp`, `ipt_NETFLOW`, `accel-ppp-ng` on `7.4` (`N4`); weekly `vyos-1x` cadence (`N5`) | All packages and OOT kmods build and pass smoke gates on `7.4` |
| **Post-quantum crypto board tails** (`T-FR-PQ1`–`PQ4`) | Verify configured hybrid SSH KEX against external OpenSSH 10.x (`PQ1`); SFTP/cert smoke on OpenSSH 10.6p2 (`PQ4`); reduced-MTU `IKE_INTERMEDIATE` frag, non-strongSwan peer, handshake cost & DMVPN (`PQ2`); WGFP drift/soak with PSK peer (`PQ3`) | All four board checks pass (`PQ5`–`PQ8` closed) |
| **DNS RPZ filtering** (`DNS-FORWARDING-FILTERING-PLAN.md`) | Complete T9806 dual-channel image qualification: D0–D1+ board tests, installed CLI/API authorization, fault recovery, capacity/scale | Dual-channel qualification record complete |

### 2.3 Open Defects and Known Limitations

| Defect / Limitation | Current State / Next Gate |
|---|---|
| **WGFP spread + P6 1-in-57 FMan wedge (`T-OA-D4`)** | Forensic analysis (`specs/t-oa-d4-wgfp-wedge-diagnosis.md`) & `F-338` guard landed; blocks default-on spread until `>=60` cold-boot saturated cycles pass with `sercap.py` serial capture on post-`F-338` `rolling` and `trixie` |
| **SGMII `#53` & copper `ASF-10G-T` `#54`** | SGMII: 20 warm + 20 cold boots and the 2.5 h `D5` soak passed on both channels; the 12 h extended run, which catches time-dependent SGMII faults, is open. The external `ASF-10G-T` copper link check is open |
| **`F-308` `vlan-port-9k` bidir `-2.4%..-3.5%` residual** | 9k collapse fixed by `F-316`; remaining mEMAC `rdrp` loss awaiting `P0-4` 80 vs 112 KiB RX FIFO A/B (`FDO-JUMBO-MTU-PLAN.md`) |
| **`M3-3f` port recovery (`fman_pcd_port_recover`)** | Default refused (`F-291`, `-EOPNOTSUPP`); `F-356` lab opt-in `fe_port_recover=1` recovers from the owned allocation behind ownership, applicability and quiescence checks, not yet board-proven |
| **VRF / receive-handler / zone hold-offs (`W2-6`)** | Closed on both channels: exact-candidate DUT matrix passed (see §2.1) |
| **No production CPU punt policer (`W3-7`)** | Only the SEC path is policed (`F-344`). The gated F-352 candidate covers ehash misses, not parser-direct punts; cold verification and devlink control remain open |
| **VPP ZC refill under flood & MTU `>1766`** | Refill freeze tracked in `VPP-AFXDP-ZC-FULLSPEED.md` (`T-OA-E1`–`E3`); `vyos-1x-069` MTU guard awaiting device B check |
| **Short non-IP bridge frames & 10G remote-carrier drop** | Bridge restricted to v4/v6 until `W2-3`; carrier invalidation awaiting `W2-4` |
| **`W3-1` DSCP→PCP map unproven on silicon** | `F_354.py` owns the 8-byte FMan-global map at `fe_int_buf_off + 0x8000` (single owner port, byte write/readback, replay on internal-buffer init); the `DSCP >> 3` index and the 2-tag rewrite target are vendor-source facts not yet captured on a cold device A (`specs/w3-1-dscp-pcp-spec.md` §3.5); QinQ with bit 30 stays refused |

---

## 3. Planned New Features

### 3.1 Standalone Feature Programs

| Feature / Track | Plan / Spec | Scope & Exit Gate |
|---|---|---|
| **Tailscale & Headscale** | [`TAILSCALE-HEADSCALE-WGFP-PLAN.md`](TAILSCALE-HEADSCALE-WGFP-PLAN.md) | On both channels, host- and QEMU-tested: Tailscale `1.106.6+frontier4` and Headscale `0.29.9` built from source and shipped inert (2A–2C); kernel backend with the ML-KEM-768 hybrid handshake, fail-closed `ts_acl`, shared UDP port, MagicDNS and TSMP (3a–3d); opt-in `vpn tailscale dataplane wgfp enable` (Phase 4). Remaining: 2D/2E, all DUT checks, cold-DUT WGFP soak and exact-ISO qualification. WGFP stays off by default until P6 / `T-OA-D4` acceptance |
| **VyView Read-Only GUI (`T-FR-U2`, `U3`)** | [`specs/vyview-readonly-contract.md`](../specs/vyview-readonly-contract.md) | Integrated read-only overview & per-feature panels (`github.com/hw-offload/vyview`): per-port dataplane, HW-hit/fallback reasons, BGP/routes, IPsec SAs, QoS drops, versions. Every new Frontier feature ships with its panel or explicit unsupported state |
| **Multi-Board Platforms (`T-FR-P2` tail, `T-FR-P3`)** | [`specs/frontier-board-layering-plan.md`](../specs/frontier-board-layering-plan.md), [`specs/frontier-backend-capability-schema.md`](../specs/frontier-backend-capability-schema.md) | Complete VPP/op-mode adapters for capability schema v1 (`T-FR-P2`); evaluate and qualify first non-LS1046A candidate board (`T-FR-P3`: Banana Pi BPI-R4 MT7988A PPE → SolidRun ClearFog CX LX2K DPAA2 → x86-64 Intel E810 AF_XDP/DPDK) |
| **Line-Rate Generalizations & Flow Scaling** | [`FDO-FLOW-SCALING-PLAN.md`](FDO-FLOW-SCALING-PLAN.md), [`FDO-QOS-CEETM-PLAN.md`](FDO-QOS-CEETM-PLAN.md) | Shared `dpaa_steer` multi-consumer substrate, zero-copy sink-to-stack handoff, QMan ORP (`qman_enqueue_orp`) single-flow spreading, load-aware sink placement, and flow scaling `S0`/`S1` (`PRIME=0` fast admission)/`S3`–`S8`. CEETM Phase 4b exception policer is parity row `W3-7` |

### 3.2 Beyond-Parity Differentiators (`T-FR-X1`–`T-FR-X16`)

Capabilities present in neither upstream `vyos-1x` nor NXP ASK (`we-are-mono/ASK`), grounded in LS1046A FMan silicon, `moshevds/fman-emulator`, and `SinceVIC20/opnsense-src` cross-checks. None blocks current Frontier qualification or Wave 3 parity.

The feature roadmap continues at P9–P23: `T-FR-X2`–`T-FR-X16`, one priority
per item in the order below. `T-FR-X1` is test infrastructure, not a feature
priority. The P numbers are not a delivery schedule; the dependencies below
still apply.

```mermaid
flowchart TD
    X1["X1: fman-emulator CI"] --> X8["X8: Soft-parser CoPP"]
    X1 --> X14["X14: Inner-header steering"]
    X1 --> X16["X16: HW aging & IRAM opt-in"]
    X2["X2: NATPT 0x51/0x52 probe"] --> X2B["X2b: Jool HW NAT64 (cond.)"]
    X3["X3: nft ingress flags offload"] --> X8
    X4["X4: show system acceleration"] --> X5["X5: Unified HW dropmon"]
    X6["X6: RX FIFO/PHY/eMMC/SFP audit"] --> X7["X7: Slow-path L4CV + hash"]
    W35["W3-5: REPLICATE_PKT"] --> X9["X9: Per-flow wire-speed mirror"]
    K2["Linux 7.4 netns"] --> X10["X10: Multi-VRF HW offload"]
    K2 --> X13["X13: MOBIKE XFRM migrate"]
    W31["W3-1: DSCP->PCP"] --> X11["X11: Per-flow 0x05 police/remark"]
```

**Tier 1 — Quick wins, zero-microcode probes, and board headroom**
- **`T-FR-X1` Pre-silicon FMan CI harness (`fman-emulator`):** After OSS licence check, add host CI suite replaying 50 B GEC/EKFC schemes, soft-parser bytecode, and FMPL profiles with `scramble=True`/`slice`.
- **`T-FR-X2` Hardware NAT64 / 464XLAT (`0x51`/`0x52` + Jool):** 1-flow cold-device A probe of `NATPT_4to6`/`NATPT_6to4`; if silicon works, wire Jool HW session hook (else close as evidenced no-go). Status: probe implemented on both channels, default-off (`F-357` emitter, debug-only `/sys/kernel/debug/fdo/natpt`, `bin/fdo-natpt-probe.py`); board proof pending.
- **`T-FR-X3` `nft ingress flags offload` static DDoS blackhole:** **`F_351.py` landed** (fixes IPv6 exact-mask check, fails closed on unsupported `used_keys`/control flags/portless L4, widens cookie to 64-bit, handles `FLOW_CLS_STATS`). Remaining: cold-device A `nft` netdev-hook `ingress` `flags offload` drop & shared-table verification (`plans/CC-ACL-OFFLOAD-PLAN.md` items 4–5).
- **`T-FR-X4` Vendor-neutral `system acceleration` CLI & schema (P11):** **`show system acceleration` (`summary`/`capabilities`/`json`) landed** on top of `frontier_capability.py` + `fdo-check --capability-json`. The installed CLI merges the CAAM and VPP probes by default on both channels, and `show system acceleration json` returns a valid document on both DUTs. Remaining: check the VPP and CAAM values with a port in VPP and an active IPsec tunnel.
- **`T-FR-X5` Unified HW drop-monitor & silicon observability:** `monoledd` shipped. `frontier-telemetry` (JSON and Prometheus text) and the passive `dpaa_counters` (`F-353`) are on both channels. Remaining: check the counters on a loaded board, `devlink-trap`, `dropmon { hw=on }` in `hsflowd.conf.j2`, and the VyView panel.
- **`T-FR-X6` LS1046A board & FMan RX hardening:** Cold-boot A/B cross-checks from `SinceVIC20/opnsense-src` (10G RX FIFO/tasks/DMAs within 384 KiB MURAM, GPY115C EEE, `sdhci-esdhc` HS200, `phylink` 1G SFP).

**Tier 2 — High-impact silicon and kernel differentiators (zero microcode edits)**
- **`T-FR-X7` Slow-path HW offload reuse:** Propagate FMan `L4CV` (`CHECKSUM_UNNECESSARY`) and KeyGen symmetric `skb->hash` into mainline `dpaa_eth.c` for software-forwarded/CAKE/Suricata/VRF traffic (with malformed-checksum negative test).
- **`T-FR-X8` Soft-parser Control-Plane Policing (CoPP) + chained FMPL policers:** Classify BGP/OSPF/BFD/IKE/SSH/ND/ARP in the 1,984 B soft-parser arena into priority CPU FQs + chained FMPL profiles.
- **`T-FR-X9` On-demand per-flow wire-speed mirroring / live tap:** Reuse `W3-5` `REPLICATE_PKT` (`0x02`) + INV0 SYNC (`monitor traffic offload flow <id>`).
- **`T-FR-X10` Multi-VRF & netns-aware HW flow offload:** Build on Linux 7.4 netns-scoped `nf_flow_table_cleanup()` to accelerate VRF-enslaved interfaces with isolated FIB/neighbour revocation.
- **`T-FR-X11` Per-flow micro-policing & DSCP remarking:** Wire `PREEMPTIVE_CHECKS` (`0x05`) `POLICE` + `dscp_match`/`new_dscp` alongside `W3-1` and CEETM.
- **`T-FR-X12` Suricata Inline Prefix-IPS with HW shunt (`FDO-SURICATA-OFFLOAD-PLAN.md` Tracks 1–2):** Verdict-gated NFQUEUE prefix inspection with mark sanitization, fail-open/closed policy, and ruleset-reload revocation.
- **`T-FR-X13` Zero-drop roaming IPsec HW offload (`XFRM_MSG_MIGRATE_STATE`):** Handle `xfrm_state_migrate()` on Linux 7.4 + strongSwan 6.x for MOBIKE roaming without SA teardown.

**Tier 3 — Advanced silicon and bounded microcode extensions**
- **`T-FR-X14` Soft-parser inner-header steering:** Extract VXLAN/Geneve/SRv6/WireGuard inner entropy via 1,984 B soft-parser arena + `LCV` for 4-core RSS balance.
- **`T-FR-X15` IEEE 1588 PTP hardware timestamping:** Wire `SIOCSHWTSTAMP` + FMan `TMR_*` PHC in `dpaa_eth.c` and package `linuxptp` (`ptp4l`/`phc2sys`).
- **`T-FR-X16` HW-stamped flow aging & optional IRAM extensions:** Step 1 (zero IRAM edits): `TIMESTAMP_EN` + BE MURAM timestamp (`record+272`) + slot 19 CC aging. Step 2 (opt-in, operator sign-off + legal review + `fman-emulator` fuzz): expect-gated `0117` word-diff routines in ~3,533 free IRAM words (DF-preserving `0x44`, 1-in-N sFlow sampling, autonomous BFD echo keepalives).

---

## 4. Execution Order

### Next gates: scan findings and promotion

The first paired release is published. The gates below apply to the next
candidate pair. CodeRabbit runs once per release, on the final `rolling`
candidate; the other scans run on every candidate build.

| Order | Gate | Pass condition |
|---|---|---|
| 1 | FDO admission (`W2-6`) | Done: VLAN-in-VRF falls back to software as designed, bond ingress and egress run in hardware, and B7 and WGFP did not regress. The mid-flow VRF stall was a harness leak to `eth0`, not an FDO defect |
| 2 | Interface rename and recovery | Reject a saved config that changed after preview; propagate partial rollback failure; preserve unresolved references and failed return renames for recovery. Cover each confirmed failure with a focused regression test |
| 3 | Release integrity | Reject reused channel-specific and Frontier tags even without an Actions artifact. Match the main scan to the qualified candidate's manifest inputs even if upstream moves. Test standalone scan-helper imports, manifest-backed qualification records and both channel update feeds |
| 4 | Remaining scan findings | Verify Secure Boot display selects the actual signer even when a CA appears first; leave signature enforcement unchanged. Fix confirmed findings on both applicable channels and record evidence for any false positives |
| 5 | Exact-revision scans and ISO qualification | Complete CodeRabbit and static scans on the fixed branch heads with no unresolved actionable findings; verify SARIF and alert provenance. Build signed candidates from those inputs and bind the seven required DUT gates to each ISO's SHA256: `fdo-check`, `G1-lead-gate`, `offload-quick`, `A5-smoketests`, `D1-sgmii` with `D5` soak, `D2-upgrade-rollback`, and `D3-transitions`. Require an accessible, passing Sonar gate for the exact `main` verification and matching candidate inputs before promotion; branch scans without Sonar do not substitute for it |

### Remaining workstreams

1. **Immediate board & release gates:** Qualify the next pair (all seven gates and the 12 h soak), prove the fixes listed under Current Baseline, `P0-4` 9k RX FIFO A/B, and already-coded board checks (`vyos-1x-069` VPP MTU, `T-FR-PQ1`–`PQ4`, `T-FR-X3` `nft ingress flags offload`, `T-FR-X4` `show system acceleration`, `W2-5` A11 fragment battery).
2. **`trixie` & VPP 26.10 qualification:** `TX-2` and the `TX-4` board comparison → `T-FR-V1`–`V3` & `T-OA-E1`–`E3` (VPP 26.10 P2–P7) → `TX-5`/`TX-7` → Linux `7.4` defect re-tests (`TX-6`, `T-FR-C5`, `Q3`, `N1`–`N4`).
3. **Vendor parity and reliability:** With `W2-6` (P1) closed on both channels, qualify the gated `W3-7` punt policer (P2) and opt-in `W3-2a` 802.1Q-in-802.1Q (P3) on cold silicon. Then `W1-8` ESP transport mode → `W3-3` 6in4/4in6 → `W3-5` multicast → `W4-2`/`W4-3` recovery. `W3-6` transit tunnels (P7) stay deferred and do not hold up recovery. Run alongside: `T-OA-D4` 60-cycle WGFP post-`F-338` soak, parity evidence (`W2-1` PPPoE 10k soak, `W2-2` B7b, scale/CPS, 64 B/IMIX), `W2-4`, IPsec `§2g` VTI outbound steering, and `W4-1` 24 h soak.
4. **Beyond-parity silicon:** `W3-1` DSCP→PCP cold-board proof, `W3-2b` 802.1ad, `W2-3` non-IP de-risk → `W3-4` PPPoE-session bridging.
5. **New feature programs:** Tailscale + Headscale DUT qualification (`TAILSCALE-HEADSCALE-WGFP-PLAN.md`), VyView panels (`T-FR-U2`/`U3`), DNS RPZ qualification (`DNS-FORWARDING-FILTERING-PLAN.md`), `T-FR-X1`/`X2`/`X5`–`X16` differentiators, and first non-LS1046A board port (`T-FR-P3`).

---

## 5. Confirmed Silicon Non-Goals and Deferred Work

Do not reopen on LS1046A without new silicon evidence:
- Hardware CAKE, CoDel sojourn-time AQM, or CEETM ECN marking (FMan lacks QMan queue-depth visibility; use SW `cake` `<=1.5 Gbit/s` and CEETM WBFS + frame-mode WRED for `2.5G`–`10G`).
- Masked, CIDR, prefix, or range hardware ACLs in microcode `210.10.1` (exact-match ehash only; `T-M6-5` CC-tree scale-out deferred).
- FMan TSO/LRO and AF_XDP `SO_PREFER_BUSY_POLL` on DPAA1.
- PPPoE relay (`0x45`, no Linux/VyOS owner), generic HW IP reassembly, and 1-in-N silicon sFlow packet sampling (outside `T-FR-X16` Step 2). Transit ESP/GRE/IPIP/6in4 is a scope deferral, not a silicon non-goal: vendor ships it, so it stays visible as parity row `W3-6` under the re-open trigger in `specs/p0-7-transit-tunnels-decision.md`.

---

## 6. Document Ownership and Archive

| Document | Owns |
|---|---|
| [`TAILSCALE-HEADSCALE-WGFP-PLAN.md`](TAILSCALE-HEADSCALE-WGFP-PLAN.md) | Stock Tailscale and Headscale integration, experimental kernel backend and WGFP admission gates |
| [`DNS-FORWARDING-FILTERING-PLAN.md`](DNS-FORWARDING-FILTERING-PLAN.md) | T9806 DNS RPZ filtering qualification |
| [`FDO-IPSEC-OFFLOAD-PLAN.md`](FDO-IPSEC-OFFLOAD-PLAN.md) | IPsec ESP architecture and `§2g` VTI / per-CPU SA follow-ups |
| [`FDO-BRIDGE-OFFLOAD-PLAN.md`](FDO-BRIDGE-OFFLOAD-PLAN.md), [`FDO-PPPOE-OFFLOAD-PLAN.md`](FDO-PPPOE-OFFLOAD-PLAN.md) | Wave 2/3 bridge and PPPoE acceptance runbooks |
| [`FDO-SURICATA-OFFLOAD-PLAN.md`](FDO-SURICATA-OFFLOAD-PLAN.md) | Suricata Tracks 1–2 inline prefix-IPS + HW shunt (`T-FR-X12`) |
| [`FDO-SILICON-TELEMETRY-PLAN.md`](FDO-SILICON-TELEMETRY-PLAN.md) | YNL/IPFIX telemetry and Phase 2 mirroring/dropmon (`T-FR-X5`, `X9`) |
| [`FDO-FLOW-SCALING-PLAN.md`](FDO-FLOW-SCALING-PLAN.md), [`FDO-JUMBO-MTU-PLAN.md`](FDO-JUMBO-MTU-PLAN.md), [`FDO-QOS-CEETM-PLAN.md`](FDO-QOS-CEETM-PLAN.md) | Scaling `S0`–`S8`, 9k jumbo residual, CEETM Phase 4b punt policer (`W3-7`) |
| [`VPP-AFXDP-ZC-FULLSPEED.md`](VPP-AFXDP-ZC-FULLSPEED.md), [`VPP.md`](VPP.md) | VPP AF_XDP zero-copy P5–P7 and board limits |
| [`CC-ACL-OFFLOAD-PLAN.md`](CC-ACL-OFFLOAD-PLAN.md) | Static `tc-flower` / `nft ingress flags offload` ACL (`T-FR-X3`) |
| [`LED-DAEMON.md`](LED-DAEMON.md) | `led` CLI and `monoledd` status LED daemon |
| [`specs/w3-1-dscp-pcp-spec.md`](../specs/w3-1-dscp-pcp-spec.md) .. [`specs/w3-5-multicast-replicate-spec.md`](../specs/w3-5-multicast-replicate-spec.md) | Wave 3 silicon contracts and host test vectors |
| [`benchmarks.md`](../benchmarks.md), [`FDO-VENDOR-PARITY.md`](FDO-VENDOR-PARITY.md), [`TREX-NDR-PERF-PLAN.md`](TREX-NDR-PERF-PLAN.md) | Published benchmarks, vendor parity map, TRex NDR |
| [`archive/README.md`](archive/README.md) | Historical master-plan snapshots (`v2.45.0`, `v2.46.0`, etc.) and closed diaries |
