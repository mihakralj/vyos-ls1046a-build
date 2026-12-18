# VyOS Frontier Master Plan

**Version 3.4.0 · 2026-12-17**

VyOS Frontier is this repository's only build: VyOS on the newest stable
Linux kernel and networking stack, with hardware offload where the silicon
has it, developed as continuous research. FDO (formerly ASK2; the out-of-tree
`fdo.ko` plus the in-kernel FMan PCD subsystem on the NXP LS1046A board) is
its first and reference hardware backend.

This is the single task list and execution order. Feature plans own detailed
designs and runbooks. Completed work, historical diaries, rejected approaches
and dated snapshots live in [`archive/`](archive/README.md), not in the active
backlog.

**FDO capability today:** routed, NAT, single-tag VLAN, PPPoE, bridge/IRB,
CEETM QoS, telemetry/IPFIX, WGFP and inline IPsec ESP (W1-1..W1-7, default on)
are shipped and silicon-verified; multicast, 6in4/4in6 tunnels, QinQ/DSCP→PCP
and PPPoE-session bridging remain open (§1.2). The ordered program that closes
the vendor feature-parity gap is §3.3.

**Frontier today:** the published snapshot `2026.12.07-2151-frontier` runs Linux `6.18.65`, VPP `25.10` and Debian 12. Frontier now ships two channels from two branches (§4.12): `rolling` (Debian 12, upstream VyOS's kernel and package versions at build time, published through `main`) and `trixie` (Debian 13, Linux 7.4, the newest packages). The port analysis for both, VPP 26.10 and the newest userland is in §1.4.

## Direction

Mono ships and supports the stable VyOS image for the Mono Gateway, built on
NXP's vendor ASK (`we-are-mono/vyos`). This repository therefore carries no
conservative release line and does not compete with that image. It works at
the frontier:

1. **One build line.** Every published ISO is a Frontier snapshot. There is no
   separate stable line and no opt-in edge channel. The previous qualified
   snapshot is the rollback target. Users who need a slower-moving image use
   Mono's image, upstream VyOS or another VyOS build.
2. **Newest upstream, upstream first.** Track the newest stable Linux (7.3.x
   initially; test 7.4-rcN and adopt 7.4 when released), VPP 26.10,
   strongSwan 6.1, FRR 10.8 once tagged and the newest netfilter and BPF
   userland; evaluate Debian 13 as a whole base.
   Prefer upstream mechanisms and offer our fixes upstream (§4.10).
3. **More than one board.** The LS1046A board stays the reference
   platform. Other hardware-accelerated routers are candidates (§4.10
   Workstream P): Banana Pi BPI-R4 (MediaTek MT7988A, packet-processing
   engine), SolidRun ClearFog CX LX2K (NXP LX2160A, DPAA2) and x86-64 with
   Intel E810 (AF_XDP zero-copy and DPDK; the CPU still routes). None is owned
   or qualified yet.
4. **VyView.** An integrated read-only GUI shows every Frontier feature:
   per-port dataplane, hardware-hit and fallback counters, routing, VPN, QoS
   and versions. Configuration stays in the VyOS CLI and API (§4.10
   Workstream U).
5. **Research does not relax safety.** Fail-closed builds, manifests,
   provenance and exact-ISO qualification (§4.11), the binding architecture
   (§2), the safety contracts (§3.1.1) and the experiment rules (§6) are
   unchanged. What changes is the goal: capability and currency, including the
   vendor NXP ASK feature set (item 6), not the vendor image's throughput figures.
6. **Vendor feature parity is a goal; the vendor stack stays the oracle.** The
   FDO backend closes the vendor NXP ASK capability set (§1.2) in the order of
   §3.3, each feature through the §4.6.5 contract, or closes it with an
   evidenced no-go. A board running vendor NXP ASK (none is installed now, §1.1),
   the `we-are-mono/vyos` ISO and the NXP SDK remain evidence sources and
   reference benchmarks (§4.1). Matching their throughput figures is not a
   goal, and parity never relaxes item 5.

## 1. Current state

### 1.1 Working baseline

Branch state and boards (updated 2026-12-15):

| Board / Ref | Image / Revision | Role |
|---|---|---|
| `main` | `2dc9b959`, published as `2026.12.13-1716-rolling` (Linux `6.18.67`) | Published snapshot. Contains the release merge `1448fb87` and, after it, the IPsec SA engine, XFRM hooks and outbound steering (all off by default, host-tested only), netfilter `175`/`176` and DNS RPZ filtering. Earlier content: the SGMII lane reset (`08eda472`), the IPsec wedge fix `F-338`, strongSwan `6.1.0` and OpenSSH `10.6p2` |
| `rolling` (was `dpaa1`) | Branch tip; last qualified candidate image `2026.12.10-0229-frontier` (Linux `6.18.67-1-vyos`, VPP `25.10.0-68`) | Source of the -rolling channel; merges to `main` publish. The candidate's qualification tests do not cover the IPsec commits after `1448fb87` |
| `trixie` | Pushed branch, worktree `/mnt/builds/ask2-review/trixie` (ASK2 in this historical record = FDO) | Linux `7.4-rc6` and Debian 13; the -trixie channel next to -rolling (§4.12) |
| `.185` (DUT1) | `2026.12.10-0229-frontier` | Reference DUT on the generators' root-namespace ports (`eth3`/`eth4`); `eth0` management |
| `.106` (DUT2) | `2026.12.10-0229-frontier` | Second DUT on the generators' `n106` ports; VPP work. It ran Mono OpenWrt with vendor NXP ASK `1.7.1` until it was reinstalled, so no board runs the vendor stack now |

Dell1 `.112` and dell2 `.113` drive `eth3`/`eth4`. Both DUTs carry the same rig
addresses. The `n106` namespace keeps them apart, so both can be tested at the
same time; `pppoe10` works only on `.185` (the PPPoE server listens on the
root-namespace port).

**On `dpaa1` since the published snapshot (in `2026.12.10-0229-frontier`):**
- **Kernel `6.18.67`** (`8a634ed5`), with the XSK detach retry `F-275` ported and two use-after-free errors in it fixed (`eaf13962`).
- **VPP on DPAA1 ports:** a QMan portal is polled only by its own CPU (`d150e776`, `f54dcca1`), an XDP redirect is flushed at the frame (`dc101d99`), a port's NAPI stays enabled while the port is down (`abf34239`), and the ports run in zero-copy or not at all (`61593500`). Each of the first and the last fixed a kernel crash seen on DUT2.
- **SerDes:** XFI lane recovery, flap-storm detection and removal of patch 4005 (PR `#55`, `2098bec9`), plus a port restart no longer counts as a flap (`cfb1d032`). GitHub `#53`, `#54`.
- **FDO:** full-table walks pause and run at nice 0 (A448, `c96c44c7`); wireless netdevs are declined, which leaked a `wlan0` reference (`e5d56ef5`, patch `4026` in `d1660985`).
- **VyOS:** no commit-lock deadlock when a VTI goes down (`vyos-1x-068`), bond members keep `offload ipv4`/`ipv6` (`81ef37f9`), VPP is refused on an FDO port and on flowtable members (`ece0b669`), the MCP-enabled HTTP API package ships again (`affab376`), and the fan daemon no longer blocks commits (`bfbe4ad9`, `3a0c722a`).

**Shipped since the 2026-11-27 baseline:**
- `F-332` 4-core KeyGen RSS on ehash MISS + per-port TCP RSS punt, `F-333`
  QMan/BMan portal IRQ pinning (`IRQF_NOBALANCING`), `F-334` IPv4-options /
  IPv6 Hop-by-Hop punt, `F-335` BMan SGT fragment buffer release in WGFP,
  CEETM 11-bit token-rate ceiling guard, bridge netfilter hook guard, and
  `vyos-1x-063` 16-packet offload gate (`63f84dd2`).
- `F-336` QMan portal IRQ period `100 -> 40 µs` (`f8be3df1`), `vyos-1x-031`
  stop forcing RPS on FDO-engaged ports (`e5321aaf`), conntrack-age offload
  gate (`9f0f525a`) and flood-floor drop (`92567f30`).
- A448 batched flowtable GC walks (`6d7573f8`, common fix `165`), SerDes
  SGMII lane reset + link-stuck watchdog (`08eda472`, `#53`), non-TCP IPv6
  one-HW-fragmenting-flow-per-address-pair guard (`8fd38128`), and fan
  latched boot-ready approval fix (`04fb9dcd`).
- Full Best-of-5 FDO benchmark campaign (post-`globr` X710 generators)
  consolidated into `benchmarks/mono-gateway-performance.csv` (`26454dc0`)
  and published in [`benchmarks.md`](../benchmarks.md) (`ada855a2`).

**Closed Oct–Nov gates (evidence archived in
[`archive/ASK2-MASTER-PLAN-2026-12-06.md`](archive/ASK2-MASTER-PLAN-2026-12-06.md) (ASK2 in this historical record = FDO)
and [`archive/ASK2-MASTER-PLAN-2026-10-19.md`](archive/ASK2-MASTER-PLAN-2026-10-19.md) (ASK2 in this historical record = FDO):**
G1 one-line `offload ipv4|ipv6` auto-flowtable (`vyos-1x-058`), G2 PPPoE-over-VLAN
quick hardware gate, G3 core wire-level route/neigh/MTU/MAC + `FDO_CMD_FLUSH_FLOWS` (ASK2 in this historical record: `ASK_CMD_FLUSH_FLOWS`)
revocation (`943610c1`, patch `155`), G4 kernel multi-table dispatch (`F-323`),
G5a/G5b full mixed-profile IRB (`F-324`, `irb_mixed_profile=1`) + `F-325`
`fman_memac` allmulti IPv6 ND fix, G7 Track 0 Suricata/NFQUEUE commit-time
bypass guard (`vyos-1x-062`), G8 `fdo.max_flows` admission budget (`262144`
default), G10 CEETM Phases 0–3, 4a+A460, A458, 5a WRED, 5b WBFS + VyOS CLI
(`vyos-1x-061` + `25351a66`), T1–T5 teardown lifecycle cold-boot verification
(`75f93351`/`1a2bde72`) + T6 A3 operator decision, F-266 transit + `REUSE=2` +
NAT44 FIN (`943610c1`), A14 TTL/hlim/neigh, R4 UDP churn v4+v6, Telemetry
Phase 1-A YNL + RFC 7011 IPFIX MVP (`a4ac4ecd`/`58096891`), WGFP composite
`wg+nat+pp+vl` + 600 s soak, and T3871 `interface-mapping.json` upgrade check.

### 1.2 FDO capability gaps

These rows describe missing hardware outcomes on the FDO backend, not
features the kernel cannot forward in software. The vendor NXP ASK stack is the
oracle for what this silicon can do; vendor source support is not a live
benchmark.

| Area | Status / remaining gap | Owner / gate |
|---|---|---|
| IPsec ESP | **CLOSED:** Full FMan→SEC→FMan fast path (W1-1..W1-7) silicon-verified on cold DUT2 on both `rolling` (`6.18.68-1-vyos`, `e321ff57`) and `trixie` (`7.4.0-rc7-1-vyos`, `50a6a53e`): 39/39 tests + paired 4.14–4.16 Gbit/s at 3.2–3.4 % CPU vs 0.84–0.85 Gbit/s SW at 45–63 % CPU; `fdo.ipsec=1` and `fdo.ipsec_steer=1` enabled by default. Covers AES-GCM/CTR/CBC/3DES + HMACs, ESN, IPv4 NAT-T UDP 4500, IPv4/IPv6 outer & inner (`esp6`), post-SEC O/H fragmentation (`F-342`), SEC policer (`F-344`) and W1-4 IKE/NAT-T control separation. AES-CCM stays gated behind `fdo.ipsec_ccm_test=0` and outer-IPv6 NAT-T falls back to SW. Post-parity follow-ups: VTI steering and RFC 9611 per-CPU SAs | T-M6-4 / G9 / T-OA-C2; §3.3 wave 1; IPsec plan |
| Multicast | **OPEN:** IPv4/IPv6 routed multicast and MDB-owned replication absent (design in `specs/wave3-new-classes-design.md`) | T-M6-MC / G6 |
| Bridge | **OPEN TAIL:** B7b access↔trunk (`1e845e2d`), G5b mixed-profile IRB (`F-324`) and `F-325` closed on silicon. Remaining: PPPoE-session bridging, B7b paired parity/capacity, and QinQ | T-M6-2; bridge plan |
| Multi-table dispatch | **OPEN SOAK:** Kernel G4 (`F-323`), G5b ETH-HXS coexistence (`F-324`) and G9 ESP class consumer (W1-5/W1-7) closed on silicon. Remaining: full 24 h routed+VLAN+PPPoE+bridge+ESP soak (`W4-1`) | T-M6-DISPATCH / G4 |
| VLAN | **OPEN:** QinQ/802.1ad/stacked tags and DSCP→PCP absent (design in `specs/wave3-new-classes-design.md`); routed PCP≠0 fallback closed (`P0-3`) | T-M6-VLAN2 / G12 |
| PPPoE | **OPEN TAIL:** Encap/decap, MTU-shrink fragmentation and over-VLAN quick gate (G2) closed. Remaining: 10,000-cycle soak, pool exhaustion and paired parity (PPPoE relay has no Linux/VyOS owner; slated for evidenced no-go) | T-M6-SP4 / G2; PPPoE plan |
| Tunnels | **OPEN:** 6in4 and 4in6 absent (design in `specs/wave3-new-classes-design.md`); transit ESP/GRE/IPIP/6in4 closed as defer/no-go (`specs/p0-7-transit-tunnels-decision.md`) | T-M6-SP5 / G11 |
| QoS | **CLOSED** (Phases 0–3, 4a+A460, A458, 5a WRED, 5b WBFS, 11-bit rate bounds `63f84dd2`, and VyOS CLI `vyos-1x-061` + `25351a66` all PASS on `.185`). Optional deferred follow-up: Phase 4b (`QM_EXPT_RATE` / `PREEMPT_POLICE_PKT`) | `FDO-QOS-CEETM-PLAN.md` |
| Parser safety | **CLOSED:** F-266 TCP FIN/RST + NAT44 FIN (`P0-1`), A14 TTL/hlim 0/1, `F-334` IPv4 options / IPv6 Hop-by-Hop punts, and W1-4 IKE/NAT-T control separation all verified on cold silicon | T-M6-SP3; §3.3 W1-4 |
| Fragments | **OPEN POLICY GATE:** Generic fragment-flow acceleration absent; MTU-shrink fragmentation does not implement reassembly | T-M6-FR (software policy gate, not an assumed vendor gap) |

IPsec suite breadth is not a promise to enable unsafe algorithms. In
SEC's IPsec protocol path, GCM stays refused until the corrected descriptor
passes here (A24a, IPsec plan §2b). IPsec transport mode, IP
reassembly, NAT46/64 and GRE-over-IPv6 are not established vendor hardware
capabilities on this board. Wi-Fi, RTP/VoIP/socket 3-tuple acceleration
are excluded. MACVLAN/ICC/packet capture have no vendor `cdx` handler and are
out of scope. Optional coarse-flow work is separate (§4.4).

### 1.3 Distribution completeness

Frontier keeps the rule that no shipped VyOS CLI handler lacks its backend. The published `2026.12.07-2151-frontier` meets it: its signed release manifest lists `jool`, `nat-rtsp` and `vyos-ipt-netflow` and reports no handler with a missing kernel module. The board gates A1 to A3 passed on `2026.12.08-1039-frontier` (§4.11). The comparison of 2026-12-06 with the `we-are-mono/vyos` ISO found these gaps in the older `2026.12.04-0524-rolling`; it is kept in [`archive/ASK2-MASTER-PLAN-2026-12-06-v2.46.0.md`](archive/ASK2-MASTER-PLAN-2026-12-06-v2.46.0.md) (ASK2 in this historical record = FDO).

| Area | Remaining gap | Owner / gate |
|---|---|---|
| Inputs that are checked, not stored | VPP, FRR and the network tools come from package feeds that keep only the newest build. A build stops when one differs from `versions.lock` (VPP had changed from `25.10.0-65` to `25.10.0-68` without a commit here), but an older build cannot be fetched again | T-FR-C1 |
| Upstream CLI smoke tests | A full run on the candidate is in progress on DUT2 | T-OA-A5 |
| Qualification of the exact ISO | The published snapshot has no qualification record. The first one is for `2026.12.10-0229-frontier` | T-OA-B6 |
| Out-of-tree modules on Frontier kernels | Jool, `nf_conntrack_rtsp`/`nf_nat_rtsp`, `ipt_NETFLOW` and the accel-ppp-ng kernel parts are built and signed for the pinned 6.18 kernel only; each must build against 7.3.x and 7.4 or carry a classified failure | T-FR-N4 |

Not gaps: remaining package differences between the two ISOs are tooling and
platform packages (ours adds `fdo-ipfix-exporter` and cloud subpackages; the
vendor image adds debugging tools), not missing VyOS features.

### 1.4 Frontier version baseline

Basis (2026-12-06, "Shipped" column updated to `2026.12.07-2151-frontier`): static analysis only. Upstream tags and commits were read
through GitHub (`git.kernel.org`, `git.netfilter.org` and `packages.vyos.net`
were not reachable from the analysis host; `deb.debian.org` was). Shipped
versions come from release manifests and, for packages they do not list, the
dpkg status of `2026.12.04-0524-rolling`. No board was
booted and no full kernel or VPP build was run. These rows are porting risks to
prove, not measured failures. The original analysis is preserved in
[`archive/ASK2-EDGE-CHANNEL-PROPOSAL.md`](archive/ASK2-EDGE-CHANNEL-PROPOSAL.md) (ASK2 in this historical record = FDO).

| Component | Shipped (step 0) | Newest stable | Preview | Frontier target |
|---|---|---|---|---|
| Linux | 6.18.65 (candidate: 6.18.67) | 7.3.8 (`5c986616`, 2026-12-06) | 7.4-rc5 (`fe6ff8d5`, 2026-11-29) | 7.3.x first (K1–K5), then 7.4-rcN test builds, then 7.4 |
| VPP | 25.10.0-65 (candidate: 25.10.0-68; `stable/2510` plus the VyOS patches, now 40) | 26.10 (`4acb3202`, 2026-10-28) | `master` | `stable/2610` |
| DPDK (VPP-bundled) | 25.07 (`dpdk.mk` of `stable/2510`) | 26.11 (`b848f8e1`, 2026-11-26) | none | 26.07 with VPP 26.10; 26.11 by explicit override only |
| FRR | 10.7.1 | 10.7.1 (latest tag) | `stable/10.8` branch, no tag yet; `master` is 10.9.0-dev | `stable/10.8` once tagged; `master` as a non-default variant |
| strongSwan | 6.1.0-2+vyos0 | 6.1.0 (`b43f6bfe`, 2026-09-06) | none | reached (T-FR-N2) |
| libbpf / libxdp (xdp-tools) | 1.7.0~exp1 / 1.3.1 | 1.8.0 / 1.6.3 | none | newest stable |
| wireguard-tools | 1.0.20260223 | 1.0.20260223 | none | reached |
| iproute2 | 6.18.0 | Debian sid 7.3.0 (upstream tag not checked) | none | newest that builds |
| nftables / libnftnl / conntrack | 1.0.9 / 1.2.6 / 1.4.7 | Debian sid 1.1.7 / 1.3.2 / 1.4.9 (upstream tags not checked) | none | Debian sid versions |
| vyos-1x | `f307bdf3` (2026-12-03) | `rolling` | none | `rolling` HEAD |
| systemd / glibc / OpenSSL / Python | 252.39 / 2.36 / 3.0.22 (+vyos1) / 3.11 (Debian 12) | systemd 262.2; OpenSSL 4.1.1; Debian 13: 257 / 2.41 / 3.5.9 / 3.13 | systemd v263-rc2 | base OS only, not bumped one by one (T-FR-B1) |

Findings that shape §4.10:

1. **Upstream VyOS has not moved to 7.x.** `vyos-build` `rolling` pins kernel
   6.18.67, as `dpaa1` does, and `debian_distribution = "bookworm"` (Dockerfile
   `bookworm-slim`), and builds VPP from `stable/2510`. Every port below is ours;
   there is no upstream VyOS CI to lean on. `versions.lock` is the only kernel
   pin (T-FR-C2): CI writes it into the pinned vyos-build `defaults.toml`, and
   the daily `sync-versions-lock.yml` only reports upstream drift.
2. **Kernel patch replay (seven common fixes: `130 135 140 145 150 155 165`,
   applied in order with `git apply --3way` to the six upstream files they
   touch).** 6.18.65: 7 of 7. 7.3.8: 6 of 7; fix `155` (direct dst and revoke)
   rejects 8 of its 24 hunks (header 1, `nf_flow_table_core.c` 5,
   `nf_flow_table_ip.c` 1, `nf_flow_table_offload.c` 1). 7.4-rc5: 6 of 7; `155`
   rejects 9 (`nf_flow_table_core.c` 6). The board patch `series` and the
   count-gated fixups in `bin/kernel-fixups/` were not replayed (the stack needs
   a full tree), so this is a lower bound on the work, not an estimate.
3. **`flow_offload_tuple.out.hw_ifidx` is gone in 7.3.8 and absent in 7.4-rc5.**
   `fdo_flow_cookie_pppoe()` and the revocation matchers in
   `kernel/fdo/oot-modules/fdo/fdo_flow_offload.c` use it as the physical egress
   index. Upstream now keeps one `out.ifidx`; renaming the member would compile
   and change the meaning. A syntax probe on the real structure bodies passes on
   6.18.65 and fails on 7.3.8.
4. **7.3.8 → 7.4-rc5 deltas in FDO paths.** `nf_flow_table_ip.c` 165 changed
   lines; the flow tuple gains `encap_proto`; `nf_flow_table_cleanup()` is scoped
   to the device's network namespace (`nf_flow_table_core.c`);
   `xdp_sock_drv.h` changes how `xsk_buff_set_size()` and the frags flag are
   handled; `dpaa_eth.c` has 17 changed lines, all allocation-helper conversions;
   `fman.c`, CAAM `qi.c` and `nf_flow_table_offload.c` are identical.
5. **Upstream churn in the paths FDO depends on since 6.18 (mainline commits
   after the 6.18 tag, 2025-11-30 → 2026-12-06):** `net/xdp` 65, `nf_flow_table_ip.c`
   30, `phylink.c` 23, `drivers/net/wireguard` 23, CAAM 21, `nf_flow_table_core.c`
   14, `nf_flow_table_offload.c` 9, `nf_flow_table.h` 7, FMan 6, DPAA 5,
   `pcs-lynx.c` 5, `mxl-gpy.c` 4, QBMan 4. The watch list for T-FR-C4.
6. **WireGuard fastpath (WGFP) uses the old arm64 NEON API.**
   `kernel/common/files/drivers/net/wireguard/fastpath.c` is the only FDO file
   that calls `kernel_neon_begin()` and `kernel_neon_end()`.
   In 6.18.65 they take no argument; in 7.3.8 and 7.4-rc5 they take a
   `struct user_fpsimd_state *`, and `asm/simd.h` adds `scoped_ksimd()`. A
   syntax probe on the real declarations passes the no-argument call on 6.18.65
   and fails on 7.3.8 and 7.4-rc5, so this is a compile failure, not a silent
   change. The same file also declares the library assembly routines privately:
   7.3.8 keeps its `u32 len` for `poly1305_blocks_arm64()` and
   `poly1305_blocks_neon()` and `int bytes` for `chacha_4block_xor_neon()`;
   7.4-rc5 changes all three to `size_t` (assembly file unchanged). A mismatched
   private prototype does not fail the build.
7. **Toolchain.** The kernel's minimum GCC stays 8.1, so the Debian 12 GCC 12 is
   enough. Between 6.18 and 7.4-rc5 the minimum LLVM goes from 15.0.0 to 17.0.1
   and rustc from 1.78.0 to 1.85.0, which matters only for a clang or Rust build.
8. **VPP 26.10.** All 40 VyOS patches are rebased (T-FR-V1 has the result and what VyOS must change). The `af_xdp` plugin changes by 687 lines in `device.c`, 290 in `input.c` and 236 in `output.c`, and adds busy-poll (`SO_PREFER_BUSY_POLL`), multi-buffer receive state and XDP-program detach handling. New plugins include `soft-rss`, `sfdp_services`, `npol` and `ip6_dad_autoremove`. The `VPP-AFXDP-ZC-FULLSPEED.md` P2–P4 analysis was written against the 25.10 code.
9. **strongSwan 6.1.0.** Its NEWS lists 11 CVE fixes (including a libcharon
   use-after-free on IKEv2 rekey collisions) that the 6.0.7 entry does not, and
   no later 6.0.x tag exists. IKEv1 is disabled by default (`vyos-1x` `rolling`
   already warns about it, T9320). It adds `XFRM_MSG_MIGRATE_STATE` support on
   Linux 7.2 and later. The VyOS reachability audit is in
   `STRONGSWAN-6.0.7-CVE-AUDIT.md` (§5).
10. **Reusable infrastructure.** `.github/workflows/patch-rot-check.yml` (weekly,
    kernel check advisory; watch-list radar added under T-OA-B9), the `kunit`
    and `kasan` workflow inputs
    (`kernel/fdo/kernel-config/90-kunit.config` enables `PROVE_LOCKING` and RCU
    checks; `kernel/fdo/kasan-config/91-kasan.config`), `bin/test-fixups.sh`,
    `bin/kernel-roundtrip.sh` and the VyOS `scripts/package-build/*/package.toml`
    pattern already used for VPP, strongSwan, FRR, libyang and libbpf.

## 2. Binding architecture

The maintained silicon/API authorities are
`arch/fman-microcode-210-programming-reference.md`, `arch/fman-fe-ehash.md`,
`arch/fman-pcd-api-reference.md`, `specs/fman-keygen-flow-key-spec.md` and
`DUAL-DATAPLANE.md`. Historical register dumps in the archive are not current
programming recipes. Resolve contradictions before touching code.

- Single image; S0 kernel/RSS at boot, S1 FDO per interface and IP family,
  S2 VPP overlay. FDO↔VPP transitions pass through S0 with a per-interface
  mutex. No build-time dataplane selection.
- The only engage leaves are `set interfaces ethernet ethN offload ipv4|ipv6`.
  VLAN/NAT/PPPoE/bridge are automatic parts of an eligible engaged port;
  PPPoE engages its source-interface port. Global kill switches include
  `vlan_offload`, `pppoe_offload`, `nat44_offload`, `nat66_offload`,
  `ipv6_hw_frag` and `bridge_offload`; bridge defaults on. No per-feature CLI.
- Kernel flowtable/tc, XFRM, switchdev FDB/MDB and route/neighbour state own
  objects. FDO is a hardware cache/translation layer, never a second
  vendor NXP ASK (CMM/FCI/askd) control plane. Debugfs is diagnostic, not production control.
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
- RX is order-0/4 KiB; FDO configuration allows MTU 1280–9000 after Option B
  removed the `0177` MAC buffer-size clamp. This range is not blanket
  validation: selected jumbo FE observations and open current-image gates are
  documented in `FDO-JUMBO-MTU-PLAN.md`. CPU SG reassembly is distinct from
  the FE-hit path; WGFP's sink releases non-contiguous descriptors (`F-335`),
  not evidence of WireGuard jumbo safety. Change MTU only disengaged, match
  endpoints, restore 1500 on exit/abort. Do not revive order-1 pools.
- MTU-shrink fragmentation retains F-262's owned frag-info and RX triple:
  params misc `|=0x40000000`, RCMNE `0x0e`, RFENE `0x22`, readback and reverse
  restoration. `fdo.ipv6_hw_frag=1` is the default (`d5b0d358`) for vendor
  PPPoE IPv6 line-rate parity, with `fdo_v6frag_*` (`8fd38128`) limiting
  non-TCP HW-fragmenting IPv6 flows to one per egress address pair;
  `fdo.ipv6_hw_frag=0` remains the RFC 8200 / software-PMTUD opt-out, executing
  serialized (`fdo_killswitch_mutex`), fenced (`nf_flow_table_fence_begin`/`end`),
  synchronous fail-closed SW (`nf_flow_table_revoke_match` via patch `155`) +
  HW withdrawal (blocking re-enable with `-EBUSY` until settled).
- Per-flow MURAM allocation is zero in the production ehash path. Do not
  revive archived allocators or CC-tree scale-out without a measured need.
- IPsec: XFRM owns keys, sequence numbers and lifetimes; no secrets in
  diagnostics. A fast path on the CPU starts with AES-GCM. SEC's IPsec
  protocol path starts with AES-CBC-SHA256 and refuses GCM until the
  corrected descriptor passes here (A24a, IPsec plan §2b).

### 2.1 Frontier platform principles

- **Backend-neutral control plane.** On every platform the kernel
  (flowtable/tc, XFRM, switchdev, route/neighbour) owns state and a hardware
  backend is a cache below it, as FDO is above. The VyOS engage leaf
  `offload ipv4|ipv6`, the fallback-reason vocabulary and the capability
  report are the same on every backend. Prefer upstream offload where a
  platform has it (`nf_flowtable` hardware offload, XDP and AF_XDP,
  switchdev); an out-of-tree engine such as FDO is justified only where
  upstream has no path to the silicon.
- **Board support is a layer.** Board-specific DTB, U-Boot environment, SerDes
  and PHY patches, fan and thermal control and board kernel fragments stay
  apart from the Frontier core (common kernel configuration and patches,
  packages, VyView, CI gates), so another board is a new board directory, not
  a fork. Branches are `rolling`, `trixie` and `main`.
- **Capability honesty.** Each backend reports per feature whether it is
  active, supported but idle, or unsupported on this board, and why a flow
  fell back. `fdo-check`, YNL and VyView show exactly that.
- **VyView is read-only by construction.** It has no configuration, image,
  reboot, reset or save endpoint; it reads through an allowlist, and it
  redacts secrets with the policy of the MCP server's read-only mode
  (`_READ_ONLY_OP_VERBS` in `data/vyos-1x-files/src/services/api/mcp/tools.py`
  and `redaction.py`, patch `vyos-1x-041`). Diagnostics never carry secrets
  (§2, §3.1.1 item 5).

## 3. Execution order

Work may proceed in parallel only where it does not bypass a named dependency.
Each silicon step needs its own reviewed change, CI image and cold-boot gate
under §6. On the board, Frontier layers change one at a time (§4.10 board
ladder); CI may build several in parallel.

The table below is the single easy-wins-first execution order across all open
Frontier, FDO, VPP, Trixie, platform, and deferred workstreams—progressing from
host/policy closures and already-landed checks through medium gates, new silicon
classes, and hardware-blocked/deferred work while respecting every named
dependency. IPsec parity (`W1-1..W1-7`) is **CLOSED** on `rolling` (`e321ff57`)
and `trixie` (`50a6a53e`). Detailed per-item waves, ladder steps, and quality
gates remain in `§3.3` (FDO parity waves), `§4.10` (per-layer ladder), and
`§4.11` (quality gates).

| # | Tier | Pending task & IDs | Prerequisite | Exit gate & owner |
|---|---|---|---|---|
| 1 | `Easy (Host / Board Check)` | **`W2-5` (`T-M6-FR`) — Close fragment handling as software policy:** **Disposition & A11 harness landed** (`specs/w2-5-fragment-policy.md`, `tests/fdo_fragment_policy.py` host-verified and wired into `bin/ci-lead-regression-gate.sh`). Remaining: run the A11 software fragment battery live on engaged DUT1 ports. | `None` | A11 software battery passes on engaged ports (`§3.3 W2-5`, `§4.6.4 T-M6-FR`). |
| 2 | `Easy (CI / Audit)` | **`TX-9` & `TX-1` — Trixie doc/script cleanup and reproducible manifest check:** remove remaining non-archive `bookworm`/`deb12`/`6.18` assumptions (`TX-9`); run two clean builds from one `trixie` commit and verify identical `.release-manifest.json` package lists (`TX-1`). | `None` | `rg` clean outside archive; identical `.release-manifest.json` package lists across two builds (`§4.12 TX-1`, `TX-9`). |
| 3 | `Easy (CI / Audit)` | **`T-FR-C1`, `T-FR-C2` & `T-FR-N5` — Pinning, resolver & weekly `vyos-1x` refresh hygiene:** **`T-FR-C2` `-rcN`/hash resolver & `T-FR-C1` `FEED_ARCHIVE_DIR` local-archive staging landed** (`kernel/common/scripts/sync-kernel-version.sh`, `bin/ci-pick-packages.sh`, `tests/test_kernel_resolver.py`). Remaining: populate runner `FEED_ARCHIVE_DIR` (`T-FR-C1`) and maintain weekly `vyos-1x` refresh cadence (`T-FR-N5`). | `None` | Rebuildable locked feeds; single resolver passes `-rcN`/hash checks; weekly `patch-rot-check.yml` and `ci-setup-vyos1x.sh` green (`§1.3`, `§4.10 C1/C2/N5`). |
| 4 | `Easy (Host / CI)` | **`T-FR-U1` & `T-FR-P1` — VyView read-only design & multi-board layering refactor:** **CLOSED (host-verified).** `T-FR-U1` architecture, threat model, data-source map, `T-FR-U3` checklist (`specs/vyview-readonly-contract.md`), and write-rejection/fail-closed redaction tests (`tests/test_vyview_readonly_contract.py`) landed; `T-FR-P1` (`boards/ls1046a/board.env`, `--board` parameterization in `bin/ci-verify-iso-manifest.py` and `bin/ci-build-iso.sh`, `tests/test_board_layering.py`) landed and wired into `bin/ci-lead-regression-gate.sh`. | `None` | Threat model, data-source map, and write-rejection tests pass; LS1046A build unchanged (`§2.1`, `§4.10 P1/U1`, `specs/frontier-board-layering-plan.md`). |
| 5 | `Easy (Board Check)` | **Already-coded VPP MTU & PQ board smoke tails (`vyos-1x-069`, `T-FR-PQ1`, `T-FR-PQ4`, `T-FR-PQ3`):** board-verify already-landed `data/vyos-1x-069-vpp-dpaa-mtu-limit.patch` (`>1766` MTU guard, `tests/vpp_dpaa_mtu.py`) on DUT2; test configured hybrid SSH KEX list against an external OpenSSH 10.x client (`T-FR-PQ1`); run SFTP and certificate smoke tests on OpenSSH `10.6p2` (`T-FR-PQ4`); run WGFP drift and soak gate with a PSK-keyed peer for `vyos-1x-082` (`T-FR-PQ3`). | `None` | DUT2 MTU guard verified; hybrid SSH KEX (`ssh -vv`), SFTP/cert smoke, and WGFP PSK drift/soak pass (`§4.5`, `§4.10 PQ1/PQ3/PQ4`, `§5`). |
| 6 | `Easy (Board Check)` | **`P0-4` follow-up — 10G RX FIFO boot-time A/B at 9k:** measure `fsl_dpaa_fman_port.fsl_fm_rx10g_fifo_kb` 80 vs 112 KiB (patch `0179`, boot-time only, zero code change) on `vlan-port-9k` bidir (`RIG_PARITY=1 RIG_JUMBO_ROW=vlan-port-9k REPS=3`) to evaluate the `-2.4%..-3.5%` mEMAC `rdrp` residual. | `None` | Residual within run-to-run variance, or a new localization recorded (`§3.3 P0-4`, `§4.1 A6`, `§5`, `FDO-JUMBO-MTU-PLAN.md`). |
| 7 | `Easy (Board Check)` | **Step-0 `rolling` exact-ISO qualification & publish to `main` (`T-OA-G1`, `T-OA-A5`, `T-OA-D1`, `T-OA-D2`, `T-OA-D5`, `T-OA-B5`, `T-OA-B6`, `T-OA-F3`):** finish `T-OA-G1` (`fdo-check`, `offload-quick` 20/20) and `T-OA-A5` (112-file CLI smoketests) on the exact `rolling` candidate; finish `T-OA-D1`/`D5` 48 h soak (`bin/testrig-mixed-soak.sh`), external copper `ASF-10G-T` SFP+ link verification (`#54` gate), and operator `T-OA-D2` fresh USB-to-eMMC install; confirm `T-OA-B5` (`vyos-1x` `f307bdf3`), emit `T-OA-B6` exact-ISO record via `bin/qualify-iso.py`, attach to `T-OA-F3` evidence bundle, and merge to `main`. | `None` (runs parallel to `#6`) | `bin/qualify-iso.py` record + `T-OA-F3` bundle complete and merged to `main` (`§1.3`, `§4.11 A5/B5/B6/D1/D2/D5/F3/G1`). |
| 8 | `Easy (CI / Audit)` | **`T-FR-V1` & `T-FR-V2` — VPP 26.10 CI package build & DPDK 26.07 verification:** run CI package build with `BUILD_VPP_2610=1` (all 41 patches already rebased in `data/vpp-2610-patches/` on `trixie`, `vyos-1x-083` plugins wired) plus VPP unit/smoke tests (`T-FR-V1`); verify bundled DPDK 26.07 loads cleanly with AF_XDP unchanged (`T-FR-V2`). | `#3` (`T-FR-C1`) | VPP 26.10 package build, unit/smoke tests, and DPDK 26.07 plugin load pass (`§4.10 V1`, `V2`). |
| 9 | `Easy (CI / Audit)` | **`TX-2`, `TX-4`, `TX-3` & `T-FR-B1` — Trixie build-host independence, Debian 13 defaults & smoketests:** run full from-scratch `bin/ci-bootstrap-trixie-chroot.sh --rebuild` + ISO build (`TX-2`); diff `sysctl -a`, file caps, users/groups, and enabled units vs `rolling` (`TX-4`); run full `bin/testrig-smoketest.sh` on `trixie`, fix `trixie`-only deltas (`TX-3`), and close the `T-FR-B1` Debian 13 go/no-go memo. | `#2` | Clean chroot rebuild + ISO pass; defaults diff accounted; smoketest delta clean; `T-FR-B1` memo closed (`§4.10 B1`, `§4.12 TX-2..TX-4`). |
| 10 | `Medium (Board Gate)` | **`T-FR-V3` & `T-OA-E1`–`E3` (`T-OA-D3` S2 repeat) — VPP 26.10 AF_XDP board qualification:** repeat P2–P4 on VPP 26.10 on cold DUT2 with `LIBXDP_SKIP_DISPATCHER=1` (`T-FR-V3`, auditing pool-drift/ERN, lockdep, CPU hotplug, `fdo_align.c`, and no-program refill stop on detach); then run `T-OA-E1` (P5 per-NAPI batched flush D8, `>=3.0 Gbit/s` 60 s + TRex S2 NDR), `T-OA-E2` (P6 multi-worker decision with `T-FR-V4` `soft-rss` A/B), and `T-OA-E3` (P7 `vyos-1x-010` fold + cold-boot ISO gate + `T-OA-D3` S2 transition repeat; promote `specs/vpp-dpaa1-ls1046a-spec.md`). | `#5` (MTU guard), `#8` (`T-FR-V1`/`V2`) | P2–P4, P5–P7 (`T-OA-E1`–`E3`), and `T-OA-D3` S2 pass on VPP 26.10; spec promoted (`§4.5`, `§4.10 V3/V4`, `§4.11 D3/E1–E3`, `VPP-AFXDP-ZC-FULLSPEED.md`, `specs/t-fr-v4-vpp-2610-feature-spikes.md`). |
| 11 | `Medium (Board Gate)` | **`TX-7` (`7.4-rcN`), `TX-8`, `TX-10` & `TX-5` — Initial `-trixie` qualification, publish & WGFP delta:** complete initial `-trixie` qualification on `7.4-rc6`/`rc7` (`TX-7` `bin/qualify-iso.py` silicon matrix & 48 h soak); test `add system image` upgrades and `-rolling` <-> `-trixie` channel switches in both directions (`TX-8`, publish gate); verify `version-trixie.json` + `vyos-1x-077` feed switching on first `-trixie` publish (`TX-10`); run same-board A/B measurement of `trixie` vs `rolling` WGFP encryption throughput to explain or accept the 4–7% delta (`TX-5`). | `#7`, `#9`, `#10` | `TX-7` `bin/qualify-iso.py` record complete; `TX-8` upgrade/switch both ways, `TX-10` feed isolation, and `TX-5` A/B closed (`§4.12 TX-5`, `TX-7`, `TX-8`, `TX-10`). |
| 12 | `Medium (Port / Feature)` | **`T-FR-N2`, `T-FR-PQ2` & `T-FR-PQ5` — IPsec/DMVPN & OpenSSL 3.5+ currency:** **`T-FR-PQ5` CLOSED** (`specs/pq5-openssl-35-evaluation.md`: defer OpenSSL 3.5+ backport on Debian 12 `rolling`, deliver `X25519MLKEM768` TLS via Debian 13 `trixie`). Remaining: rebase VyOS DMVPN patches for strongSwan `6.1.0`, test DMVPN, IKEv1 interop, reduced-MTU `IKE_INTERMEDIATE` frag, handshake/rekey CPU cost, and CAAM non-interference (`T-FR-N2`, `T-FR-PQ2`); exercise `XFRM_MSG_MIGRATE_STATE` on `trixie` (`7.4-rcN` / `7.2+`, `T-FR-K7` Spike 2). | `#9` (`T-FR-B1`) | DMVPN/IKEv1/PQ2 interop + migration pass; `T-FR-PQ5` backport or deferral memo closed (`§4.10 N2`, `PQ2`, `PQ5`, `specs/t-fr-k7-kernel-feature-spikes.md`). |
| 13 | `Medium (Port / Feature)` | **`T-FR-P2`, `T-FR-U2` & `T-FR-U3` (gate setup) — Backend capability schema & VyView panels:** **`T-FR-P2` schema/validator, `fdo-check --capability-json`, & `T-FR-U3` checklist landed** (`data/vyos-1x-files/python/vyos/frontier_capability.py`, `board/scripts/fdo-check`, `tests/test_capability_schema.py`, `specs/vyview-readonly-contract.md` §4). Remaining: VyOS op-mode/VPP adapters and `T-FR-U2` VyView overview/feature panels (`github.com/mihakralj/vyview`). | `#4` (`T-FR-U1`/`P1`), `#7` | Capability schema + VyView panels match CLI/YNL/FRR/swanctl; `T-FR-U3` checklist active (`§2.1`, `§4.10 P2/U2/U3`, `specs/frontier-backend-capability-schema.md`). |
| 14 | `Medium (Board Gate)` | **`TX-6` (`T-FR-K6`), `T-FR-C5`, `T-FR-Q3`, `T-FR-PQ6` (cadence) & `7.4` `TX-7` re-run — Linux 7.4 final transition:** move `trixie` from `7.4-rcN` to Linux `7.4` final (`TX-6` / `T-FR-K6`, not a publish gate), re-run `bin/test-fixups.sh`, `bin/kernel-roundtrip.sh verify`, and `T-FR-PQ6` Kconfig/signing audit; run `T-FR-C5` debug-flavor (KUnit/lockdep/KASAN/KFENCE/UBSAN) S0/S1 runs; re-test known defects `T-FR-Q3` (SGMII `#53`, `F-338` `qm_set_memory()` preservation, IPv6 frag-ID) and re-run `TX-7` gates on 7.4 final. | `#10`, `#11` | `bin/test-fixups.sh`, `bin/kernel-roundtrip.sh verify`, `T-FR-PQ6`, `T-FR-C5` S0/S1, `T-FR-Q3`, and 7.4 `TX-7` pass (`§4.10 C5/K6/PQ6/Q3`, `§4.12 TX-6/TX-7`). |
| 15 | `Medium (Port / Feature)` | **`T-FR-N1`, `T-FR-N3` & `T-FR-N4` — Networking userland bumps & OOT kmods on `7.3.x`/`7.4`:** bump networking tools one package per build (`libbpf` 1.8.0, `libxdp` 1.6.3, `bpftool` 7.8.1, `iproute2`/`ethtool`, `T-FR-N1`); build FRR `stable/10.8` once tagged and verify route churn against G3 revocation (`T-FR-N3`); verify netfilter tools (`nftables` 1.1.x, `libnftnl` 1.3.x, `conntrack-tools` 1.4.9) and build/verify OOT kmods (`jool`, `nat-rtsp`, `ipt_NETFLOW`, `accel-ppp-ng`) against `7.3.x` and `7.4` headers (`T-FR-N4`). | `#3`, `#14` (for `7.4` final headers) | Userland parsers/VPP attach intact; FRR 10.8 + G3 revocation pass; netfilter & OOT kmods pass on `7.3.x`/`7.4` (`§1.3`, `§4.10 N1/N3/N4`). |
| 16 | `Medium (Board Gate)` | **`W2-3`, `W2-2` & `W2-4` — Wave 2 bridge de-risk & existing-path tails (DUT1):** `W2-3` cold-boot de-risk gate for short non-IP bridge frames (one EtherType at a time, pings before load, sacrificial port; unblocks `W3-4`); `W2-2` bridge B2/capacity on debugfs image and B7b paired parity/capacity; `W2-4` 10G remote-carrier invalidation (if rig can drive carrier drop, else record untestable limitation). | `#7` | No FE hit-path freeze (`W2-3`); B2/B7b pass (`W2-2`); carrier retirement or limitation recorded (`W2-4`) (`§3.3 W2-2..W2-4`, `§4.6.4 T-M6-2`, `FDO-BRIDGE-OFFLOAD-PLAN.md`). |
| 17 | `Medium (Board Gate)` | **`P0-6` tail, `T-M7-P5`, `T-M7-2 S2` & `P0-5` (`eth0`) — Fault-injection expansion & 5-port hardening:** **`P0-6` host rollback model & debug-only `fault_sa_alloc_nth`/`fault_fq_alloc_nth` landed** (`kernel/fdo/oot-modules/fdo/fdo_xfrm.c`, `ci-build.sh` production guard, `tests/test_p0_6_alloc_fault_model.py`). Remaining: board-verify on `kunit=true` image; run `T-M7-P5` (`eth1` routed TCP/UDP HIT/load once peer confirmed, 5-port simultaneous churn, identical-tuple cross-ingress isolation); evaluate `T-M7-2 S2` (`0x05` `PREEMPTIVE_CHECKS_ON_PKT` on plain routed records with owned frag-info + regression gate); run opt-in `P0-5 eth0` LAST with serial capture, tested rollback, and explicit operator approval. | `#7` | Allocation fault rollbacks clean; 5-port & `S2` gates pass; `eth0` LAST opt-in verified (`§3.3 P0-5/P0-6`, `§4.2`). |
| 18 | `Medium (Board Gate)` | **`W2-1` — PPPoE A8 10,000-cycle soak, pool exhaustion & paired parity:** run fragment-pool exhaustion, paired parity, and unattended ~4-day `RUN_ON=dell2 MODE=mix CYCLES=10000 bin/testrig-pppoe-churn.sh` after cold boot (`10000/10000`, `pcd-snapshot diff` clean). | `#7` | `10000/10000` soak, pool exhaustion, paired parity, and clean `pcd-snapshot diff` (`§3.3 W2-1`, `§4.6.4 T-M6-SP4`, `FDO-PPPOE-OFFLOAD-PLAN.md`). |
| 19 | `Hard (Silicon / Safety)` | **`T-OA-D4` — Root-cause WGFP spread+P6 1-in-57 FMan wedge:** **Forensic analysis & `F-338` regression guard landed** (`specs/t-oa-d4-wgfp-wedge-diagnosis.md`, `tests/test_t_oa_d4_wgfp_wedge_guard.py` wired into `bin/ci-lead-regression-gate.sh`, independently reviewed). Remaining: run >= 60 cold-boot saturated WGFP spread+P6 cycles on post-`F-338` `rolling` (`6.18.68+`) and `trixie` (`7.4-rc7+`) with serial capture (`sercap.py`) before enabling default-on spread. | `None` (active defect on current kernels; re-tested on 7.4 in `#14`) | Root cause captured, fixed, and verified across stress runs (`§3.1.1 #4`, `§4.7`, `§4.11 D4`, `§5`, `FDO-WIREGUARD-FASTPATH-PLAN.md`). |
| 20 | `Hard (New Offload Class)` | **IPsec `§2g` post-parity & SEC QoS decode (`FDO-IPSEC-OFFLOAD-PLAN.md` §2/§2g):** **SEC QoS decode & RFC 9611 per-CPU SA safety landed** (`board/scripts/caam-check` §5c `SCFG_SNPCNFGCR`/`SCFG_QOS1`/`SCFG_QOS2` decode, `kernel/fdo/oot-modules/fdo/fdo_xfrm.c` `if_id`/`pcpu_num` tracking + fail-closed multi-pcpu/fallback inbound matcher, `tests/test_ipsec_p2g_vti_pcpu.py`, independently reviewed). Remaining: bidirectional VTI `xfrmi` flowtable resolution (`nf_flow_route` + `4035`/`4036`) and cold-DUT2 verification (`W1-1..W1-7` parity already closed). | `#7`, `#13` (for `T-FR-U3` panel) | VTI bidir steering, per-CPU SAs, SEC QoS decode, and VyView panel pass (`§1.2`, `§3.1 G9`, `§4.6.4 T-M6-4`, `FDO-IPSEC-OFFLOAD-PLAN.md` §2, §2g). |
| 21 | `Hard (New Offload Class)` | **`W3-1` (`G12`) — DSCP→PCP offload:** **Spec, 64-entry map compiler, per-port conflict fallback & `0x42` bit-30 host tests landed** (`specs/w3-1-dscp-pcp-spec.md`, `tests/test_w3_1_dscp_pcp.py`). Remaining: capture wire PCP per DSCP class and stacked-frame bit-30 target on cold DUT1, then wire per-egress-port MURAM map write into `fdo.ko`/`fman_pcd.c`. | `#13`, `#16` (`W2-2`) | Wire PCP per DSCP class verified in HW; conflicting maps fall back cleanly (`§3.3 W3-1`, `§4.6.4 T-M6-VLAN2`, `specs/w3-1-dscp-pcp-spec.md`). |
| 22 | `Hard (New Offload Class)` | **`W3-2` (`G12`) — QinQ / 802.1ad stacked VLAN offload:** **Spec & multi-tag `0x42` encoder/single-tag-identity/PPPoE-over-QinQ refusal host tests landed** (`specs/w3-2-qinq-8021ad-spec.md`, `tests/test_w3_2_qinq.py`). Remaining: verify `FMPR_PxCTPID` `0x88A8` recognition and G4 `VLAN1`+`VLAN2` key extraction on cold DUT1, then wire routed 802.1Q-in-802.1Q -> 802.1ad-in-802.1Q -> QinQ bridging. | `#21` | Stacked-tag wire capture + HW hit; single-tag records byte-identical (`§3.3 W3-2`, `§4.6.4 T-M6-VLAN2`, `specs/w3-2-qinq-8021ad-spec.md`). |
| 23 | `Hard (New Offload Class)` | **`W3-4` — PPPoE-session bridging & PPPoE relay disposition:** **PPPoE relay (`0x45`) CLOSED as evidenced no-go** (`specs/w3-4-pppoe-bridge-and-relay.md`); **PPPoE-session bridging (`0x8864`) implemented behind opt-in `fdo.bridge_pppoe_session=0`** in `kernel/fdo/oot-modules/fdo/fdo_bridge.c` (`0x8863` discovery unconditionally refused, `tests/test_w3_4_pppoe_bridge.py`). Remaining: cold-boot `W2-3` pass on sacrificial port, then `bridge_pppoe_session=1` session-lifecycle board gate. | `#13`, `#16` (`W2-3`) | PPPoE-session bridging lifecycle passes; PPPoE relay disposition recorded (`§3.3 W3-4`, `specs/w3-4-pppoe-bridge-and-relay.md`). |
| 24 | `Hard (New Offload Class)` | **`W3-3` (`G11`) — 6in4 then 4in6 tunnels:** **Spec, 1984 B soft-parser arena validator & `0x44` outer-template/fallback host tests landed** (`specs/w3-3-tunnels-6in4-4in6-spec.md`, `tests/test_w3_3_tunnels.py`). Remaining: wire `T-M6-SP1`/`SP2` soft-parser arena + `INSERT_L3_HDR` (`0x44`) / `REMOVE_FIRST_IP_HDR` (`0x19`) on `struct flow_offload_tunnel` (`trixie` `7.4`) and verify 6in4 (`sit`) then 4in6 (`ip6_tnl`) on cold DUT1. | `#7`, `#13` | Encap/decap wire bytes, TTL/hlim, neighbour flush, and dynamic-DF fallback pass (`§3.3 W3-3`, `§4.6.4 T-M6-SP1/SP2/SP5`, `specs/w3-3-tunnels-6in4-4in6-spec.md`, `specs/t-fr-k7-kernel-feature-spikes.md`). |
| 25 | `Hard (New Offload Class)` | **`W3-5` (`G6`) — Multicast offload (`REPLICATE_PKT` `0x02`):** **Spec, bounded replication-group model (`FDO_MC_MAX_LISTENERS=16`), multicast MAC derivation & port-down/`table_full` host tests landed** (`specs/w3-5-multicast-replicate-spec.md`, `tests/test_w3_5_multicast.py`). Remaining: implement 3-tuple table + `REPLICATE_PKT` listener chains + INV0 SYNC in `fdo.ko`/`fman_pcd.c` and verify IPv4 routed MFC -> IPv6 routed MFC -> bridge MDB on cold DUT1. | `#13`; `#16` (`W2-2` for bridge MDB) | Join/leave/retire, replication count, zero duplicates, port down, churn, and exhaustion pass (`§3.3 W3-5`, `§4.6.4 T-M6-MC`, `specs/w3-5-multicast-replicate-spec.md`). |
| 26 | `Hard (Silicon / Safety)` | **`W4-2` — M3-3f FMan port recovery (`fman_pcd_port_recover()`):** `tests/fman_port_recover_offset.py` host repro done; get independent review and Ask first approval (MURAM writes), derive the pool base from the port's owned allocation checked against index bytes 1–3, make `F-211` fail safe on `F-274` `-EBUSY`, and verify Tier 0/Tier 1 on sacrificial `eth3` after cold boot. | `#17` (`P0-6`), `#21`–`#25` (per `§3.3` Wave 3 -> Wave 4 order) | `+0x58` depletion counter cleared and forwarding returns, or `-EAGAIN` with port disabled; never false success (`§3.3 W4-2`, `§5`). |
| 27 | `Hard (Soak / Platform)` | **`W4-1` (`T-M6-DISPATCH`), `T-OA-G2` & `T-FR-Q1`/`Q2`/`Q4` — 24 h combined soak & full scale/QoS evidence:** run 24 h combined dispatch soak (`routed + VLAN + PPPoE + bridge + ESP` on one board: zero errors, MURAM/FQ/BMan flat, `pcd-snapshot` S1→S0 byte-exact); run `T-OA-G2` 262k flow-scaling & QoS ladder covering `§4.1` `A2 / A13 / A6` targets (8,000-session bidir PDR, install rate `>=2,370/s`, first insert `<2.6 s`, per-flow engage `<100 ms`, `>=16.0 Gbit/s` VLAN↔port bidir stretch) under `T-FR-Q2` regression thresholds; publish `T-FR-Q1`/`Q4` qualification & rollback record. | `#18`–`#26` | 24 h soak clean; `T-OA-G2` targets under `T-FR-Q2` met; `T-FR-Q1`/`Q4` record published (`§3.3 W4-1`, `§4.1`, `§4.10 Q1/Q2/Q4`, `§4.11 G2`). |
| 28 | `Blocked (Hardware)` | **`T-FR-P3` — Qualify candidate hardware platforms:** investigate and qualify Banana Pi BPI-R4 (MT7988A PPE), SolidRun ClearFog CX LX2K (LX2160A DPAA2), and x86-64/Intel E810 (AF_XDP/DPDK) using `boards/<id>/board.env`, upstream `nf_flowtable`/XDP/switchdev first, and per-board `qualify-iso.py` gates. | `#13` (`T-FR-P1`/`P2`) + operator hardware | Named board, hardware available, buildable image, and per-board `qualify-iso.py` gates pass (`§2.1`, `§4.10 P3`, `specs/frontier-board-layering-plan.md`). |
| 29 | `Deferred / Optional` | **Deferred / optional optimizations & consolidation (`CC-ACL` Phase 2, `§4.3`, `§4.7`, `§4.8`, `G3` recovery, `G7`, `G10`, `T-OA-F1`, `T-M6-5`, `G13`, `G14`):** `CC-ACL` Phase 2 items 4–5 (`nft ingress flags offload` + shared-table/engage-disengage checks); `§4.3` Phase 2 consolidation (`fdo_vlan_cc.c` shim removal, fixup folding `F_199`/`F_201`/`F_222`/`F_224`/`F_227`/`F_242`, `F_236`/`F_238`/`F_239–F_251` audit, 100 ms neigh poller removal, port-owned disengage replacing `conntrack -F`, boot key selftest `-EPROTO`, LOC budgets `fdo.ko <= 9.5k`, kernel PCD `<= 15k`) & `§4.7` `ynl-gen-c`, `T-M8-5` structural reindent + external operator validation via `FDO-ISO-BUILD-AND-INSTALL.md`, and DMA pools before increasing bridge caps (`~9 KiB` per record from page rounding); `§4.8` line-rate generalizations & `FDO-FLOW-SCALING-PLAN.md` (`dpaa_steer` substrate, `IPsec on dpaa_steer` fallback, zero-copy sink-to-stack hand-off, `qman_enqueue_orp()`, load-aware sink placement, and `S0`/`S1`/`S3`/`S4`/`S5(2)`/`S6`/`S8` (`PRIME=0` fast admission & `30 s vs 120 s` flowtable timeout decision; `S2` & `S7` are closed)); `G3` / `P0-8` upstream same-boot recovery after an unproven delete (classifier bypass + recovery contract, not parity yet); optional `G7` Track 1/2 Suricata flow shunting (gated on `E1` + `FDO-SURICATA-OFFLOAD-PLAN.md` safety contract); optional `G10` Phase 4b (`QM_EXPT_RATE` / `PREEMPT_POLICE_PKT`); optional `T-OA-F1` same-rig reference benchmark vs `we-are-mono/vyos` ISO; conditional/deferred `T-M6-5` CC-tree scale-out, `T-M6-T3/MV` wildcard/MACVLAN, `G13` R7 degraded mode, `G14` R6 PPPoE concentrator MAC in key. | `#27` for dataplane changes; `§4.3` cleanups may fold ahead of kernel rebases | Per-item exit gates in owning specs/sections (`§3.1 G3/G13/G14`, `§4.3`, `§4.4`, `§4.7`, `§4.8`, `§4.11 F1`, `CC-ACL-OFFLOAD-PLAN.md`, `FDO-SURICATA-OFFLOAD-PLAN.md`, `FDO-QOS-CEETM-PLAN.md`, `FDO-FLOW-SCALING-PLAN.md`). |

### 3.1 FDO capability status and dependency map

```mermaid
flowchart TD
    G1["G1 auto-flowtable (CLOSED)"] --> G7["G7 Suricata Track 1/2 (Track 0 CLOSED)"]
    G3["G3 core revocation (CLOSED; recovery tail open)"] --> G4["G4 dispatch kernel + ESP (CLOSED; soak open)"]
    G3 --> G6["G6 multicast (OPEN)"]
    G3 --> G7
    G4 --> G5b["G5b mixed-profile IRB (CLOSED)"]
    G5b -. "bridge replication only" .-> G6
    G4 --> G9["G9 IPsec ESP Tier 2 (CLOSED)"]
    G4 --> G11["G11 tunnels 6in4/4in6 (OPEN)"]
    G2["G2 PPPoE-over-VLAN (quick gate CLOSED; soak/relay OPEN)"] --> G12["G12 QinQ and DSCP-to-PCP (OPEN)"]
    G8["G8 max_flows budget (CLOSED)"]
    G10["G10 CEETM QoS Phases 0-5b + CLI (CLOSED; 4b optional)"]
```

| Step | Work | Status | Remaining gate / owner |
|---|---|---|---|
| G1 | R10 one-line `offload ipv4\|ipv6` auto-flowtable + FTP/SIP/PPTP exclusions (`vyos-1x-058`) | **CLOSED** (`2026-10-30`) | Kept under `T-OA-G1` regression gate |
| G2 | PPPoE over VLAN (`F-272`) | **Quick HW gate CLOSED** (`9.20–9.34 Gbit/s`) | Paired parity, 10k-cycle soak, pool exhaustion, relay (`FDO-PPPOE-OFFLOAD-PLAN.md`) |
| G3 | R11 dependency retirement + `FDO_CMD_FLUSH_FLOWS` NAT-preserving SW+HW revocation (`943610c1`, patch `155`) | **CLOSED** (`0/0` stale wire pkts on blackhole, `a14-neigh` PASS, MTU/MAC/rule PASS; P0-8: bidirectional leakage 0, failed-delete UNRESOLVED fence and restart persistence board-verified) | Same-boot recovery after an unproven delete (upstream NXP ASK recovery contract, not parity yet) |
| G4 | Multi-table per-port dispatch (`F-323`: top-down secondary schemes `31` down, CCOBASE rows `1..3`, 0 extra MURAM) | **Kernel + G5b + G9 ESP CLOSED** (`ff05607c`, `1612f19d`, byte-exact S1→S0) | Full 24 h routed+VLAN+PPPoE+bridge+ESP soak (`W4-1`) |
| G5 | Bridge IRB (G5a routed→`br0`, G5b full mixed-profile IRB `F-324` + `irb_mixed_profile=1`, `F-325` `fman_memac` allmulti fix) | **G5a + G5b + F-325 CLOSED** on `.185` | PPPoE-session bridging, B7b paired parity/capacity (`FDO-BRIDGE-OFFLOAD-PLAN.md`) |
| G6 | Multicast (IPv4/IPv6 routed MFC + MDB-owned replication) | **OPEN** | Per-stream learning, separate table/ageing, MAC `01:00:5e`/`33:33`, join/leave/retire + replication count (`T-M6-MC`) |
| G7 | Suricata inspection guard (Track 0) & optional flow shunting (Track 1/2) | **Track 0 CLOSED** (`vyos-1x-062`, live `A1–A3`/`B1–B3` PASS) | Track 1/2 disabled until E1 + explicit approval/revocation contract (`FDO-SURICATA-OFFLOAD-PLAN.md`) |
| G8 | R9 admission budget (`fdo.max_flows` default `262144`) | **CLOSED** (`2026-11-25`, 0 evictions on overflow) | Kept under `T-OA-G2` scaling gate |
| G9 | IPsec ESP fast path, FMan→SEC→FMan | **CLOSED** (`rolling` `e321ff57`, `trixie` `50a6a53e`; `fdo.ipsec=1`, `fdo.ipsec_steer=1` default) | W1-1..W1-7 cold-DUT2 verified on both `6.18.68-1-vyos` and `7.4.0-rc7-1-vyos` (39/39 tests + paired 4.14–4.16 Gbit/s at 3.2–3.4 % CPU vs 0.84–0.85 Gbit/s SW at 45–63 % CPU). Post-parity: VTI steering and RFC 9611 per-CPU SAs (`FDO-IPSEC-OFFLOAD-PLAN.md` §2g) |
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
   route/neigh/MTU/MAC and `FDO_CMD_FLUSH_FLOWS` wire-level revocation passed
   cold boot (`943610c1`, patch `155`); request-to-containment leakage
   (both directions), the failed-delete fault test and restart persistence
   across a flowtable recreate passed on silicon (P0-8).
2. **Lifecycle and publish hold.** T1–T5 closed on cold boot (`75f93351` /
   `1a2bde72`) and T6 closed by A3 operator decision (explicit release-note
   limitation: natural SYNC timeout is not live-triggered). Any future change
   to FE/QMan/DPAA/CAAM teardown keeps failing host models first, then bounded
   cold-boot silicon gates, never reclaiming or re-admitting uncertain owners.
3. **IPv6 fragment identity.** Concurrent oversize flows can reuse fragment
   IDs in FMan microcode and corrupt reassembly (§2, PPPoE plan). `d5b0d358`
   and `1a2bde72` keep `fdo.ipv6_hw_frag=1` default with synchronous
   fail-closed `1->0` withdrawal, and `8fd38128` limits non-TCP HW-fragmenting
   IPv6 flows to one per egress address pair (`fdo_v6frag_*` in `fdo_flow.c`;
   TCP exempt via MSS clamping). **Still open:** 2-flow silicon verification of
   `8fd38128` (§5).
4. **WireGuard safety.** Core WGFP-v2 safety fixes (`dpaa_wgfp.threaded=1`,
   `wireguard.wgfp_rx_fast=2`, `F-322`, `F-335`, `WGFP_STUCK`,
   `dpaa_wgfp_port_quiesce`, `dpaa_wgfp_policy_revoke`) and cold-boot 600 s
   soak passed (`75f93351`). **Still open:** root-causing the historical
   1-in-57 FMan wedge under saturated spread+P6 before default-on spread
   (`T-OA-D4`, §5).
5. **Telemetry and inspection honesty.** YNL cached stats and
   `fdo-ipfix-exporter` Phase 1-A are live-verified, including 8 per-cause
   software-fallback counters; sFlow 1-in-N packet sampling remains out of
   scope (Phase 0 Q2 = NO). G7 Track 0 (`vyos-1x-062`) blocks silent bypass of
   passive Suricata or forward-hook NFQUEUE unless explicitly overridden.
   Prefix shunting leaves approved remainders uninspected and makes no
   full-flow detection claim.
6. **Shaper and flood safety.** G10 CEETM shaping, WRED and WBFS are closed
   on silicon (`FDO-QOS-CEETM-PLAN.md`), while true `cake`/sojourn-AQM stays
   in SW via the SW-qdisc guard. For flood resilience, measure admission
   pressure, established-flow survival, punt load, queue drops and management
   latency under approved recovery plans. Never flood-test the ingress policer
   (§6).

### 3.2 G3 retirement audit (current status)

| Event | Stale state | Retired by | Status |
|---|---|---|---|
| Route add, replace or delete | Egress port, next hop | `fdo_fib_event` (`nf_flow_table_revoke_match` + HW retire; patch `155` `dst_cache`/`dst_cookie`) | **Cold-boot wire-verified** (`943610c1`) |
| Policy-rule add or delete | Routing decision | `fdo_fib_event` (`FIB_EVENT_RULE_*`) | **HW-verified** |
| Neighbour MAC change or failure | `next_hop_mac` | `NETEVENT_NEIGH_UPDATE` (A14 rebuild) | **Cold-boot verified** v4+v6 |
| Device down/unregister, PPPoE down | Everything / SID | `nf_flow_table_cleanup` / `fdo_pppoe_netdev_event` | **Covered** |
| Port / VLAN vif / `ppp` MTU or MAC change | F-262 MTU / `egress_mac` | `NETDEV_CHANGEMTU` / `NETDEV_CHANGEADDR` | **HW-verified** (`1612`, `ff05607c`) |
| Bridge join/leave, FDB move/age, VLAN/STP | Role, egress port, VLAN | `CHANGEUPPER`, switchdev FDB & blocking notifiers | **Cold-boot verified** (G5a/G5b) |
| Explicit policy flush (`FDO_CMD_FLUSH_FLOWS`) | Accepted flow | `fdo_flow_policy_revoke()` (global fence + `nf_flow_table_revoke_all` + HW retire) | **Cold-boot verified** (`943610c1`); leakage and restart persistence closed (P0-8) |
| Kill switches (`nat44/66_offload`, `ipv6_hw_frag`, `pppoe_offload`, disengage) | Class records | `fdo_killswitch_mutex` + `nf_flow_table_fence_begin`/`end` synchronous withdrawal | **Cold-boot live-load verified** (`1a2bde72`) |
| Carrier loss without admin down | None (drops like SW) | None needed | **Parity** |

On a new kernel series these rows are re-proved, not inherited: T-FR-K2 ports
the revocation code and T-FR-K4 repeats the board checks (§4.10).

### 3.3 Feature-parity closure program

This is the order in which the §1.2 gaps and the production-safety tails close.
A gap closes when it passes §4.6.5 on a cold boot, or when it is closed with an
evidenced no-go. Waves overlap only where they use different boards: DUT2 runs
wave 1 (IPsec; VPP work on DUT2 yields to it), DUT1 runs waves 0, 2 and 3. The
generators are shared, so throughput never runs on both DUTs at once. Desk and
host work (marked *host*) needs no board and starts now.

```mermaid
flowchart LR
    W0["Wave 0: safety floor, fault injection, C1 map"] --> W1["Wave 1: IPsec G9 (DUT2)"]
    W0 --> W2["Wave 2: existing-path tails (DUT1)"]
    W2 --> W3["Wave 3: new classes G12, G11, PPPoE relay, G6"]
    W1 --> W4["Wave 4: combined dispatch soak, port recovery"]
    W3 --> W4
```

**What is next, in order:** (1) Wave 0 (`P0-1`–`P0-4`, `P0-7` scope decision, `P0-8`, `P0-5` `eth1`/`eth2`) and **Wave 1 (IPsec G9, `W1-0`–`W1-7`) are closed** on both `rolling` and `trixie`. (2) Remaining Wave 0 tails: `P0-6` injection before DDR/MURAM/FQ/SA allocation, `P0-4` follow-up RX FIFO A/B (80 vs 112 KiB), and opt-in `P0-5` `eth0`. (3) Execute **Wave 2** existing-path tails on DUT1 (`W2-1`–`W2-5`), then **Wave 3** new classes (`W3-1`–`W3-5`, silicon design in `specs/wave3-new-classes-design.md`) and **Wave 4** (`W4-1` 24 h combined soak and `W4-2` port recovery).

**Wave 0: safety floor and enablers.** No new capability is built on a floor
with an open regression.

| ID | Item | Next action | Gate |
|---|---|---|---|
| P0-1 | **CLOSED:** A14 safety regression (§5) | Cold DUT1 (`2026.12.13-1707-trixie`, `7.4.0-rc6-1-vyos`): 7/7 cases passed. IPv4/IPv6 neighbour replacement had zero stale-MAC packets in the guarded blackout; TTL/hop-limit 0 and 1 each returned five ICMP errors, hop-2 probes left with hop 1, and routed FIN tests closed 100/100 connections per family across two reused source ports. The NAT44 gate closed with the established server-initiated FIN order: 100/100 cycles completed, both reused source ports had `[HW_OFFLOAD]` conntrack events, and neither endpoint capture contained a reset. Temporary NAT state was removed, FE records drained, MURAM was unchanged, and `fdo-check` reported zero failures. Earlier client-initiated half-close failures were from a non-gate probe and do not establish a dataplane defect. The newer ISO is not yet qualified on DUT1 | 7/7 on a cold boot; IPv4 and IPv6 |
| P0-2 | **CLOSED:** IPv6 fragment-ID guard `8fd38128` | Cold-booted DUT1 (`2026.12.13-1707-trixie`, `7.4.0-rc6-1-vyos`): corrected `tests/fdo_ipv6_fragment_guard.py::test_fragment_id_pair_guard` passed. The first flow's own ehash packet-counter delta met `COUNT`; the second same-pair flow stayed in software fallback; all 16 datagrams arrived intact exactly once. Post-test `fdo-check`: 43/45 OK, 2 expected link/address warnings, 0 failures; 0 hardware-backed flows and MURAM use 59020 bytes (baseline) | Second flow stays in software and counts as an admission fallback; first flow's own ehash packet counter advances by `COUNT`; all datagrams intact and delivered once |
| P0-3 | **CLOSED:** Routed PCP≠0 fallback (G12 precondition) | Cold DUT1 (`2026.12.16-0323-trixie`, `7.4.0-rc6-1-vyos`). That ISO was dispatched as production but ships the KUnit/lockdep kernel (`+b2026.12.160308`) of the preceding KUnit run, because the kernel cache key omits the `KUNIT`/`KASAN` flags and `kernel/fdo/*-config`; the sources are identical, so the functional result stands, but it is not a production-kernel run: `tests/fdo_vlan_pcp.py::test_routed_vlan_pcp_fallback` passed. Each probe was attributed by the pre-flowtable ingress counter plus the FDO ehash delta. No-flowtable PCP 0–7: one packet each through FORWARD, the exact `skb->priority` bucket, 0 hardware hits, wire PCP equal to source PCP. PCP-0 control: 2/2 FDO hardware hits, wire PCP 0. Established PCP 1–7 on the PCP-0 tuple: 7/7 left FDO and FORWARD (software flowtable), 0 hardware hits, wire PCP 1–7 correct. Fresh PCP 1–7 (5 probes each): 2 via FORWARD with matching priority, 3 via software flowtable, 0 hardware hits, all 5 wire PCP correct. This board-verifies patches `180`/`181` and shows that FDO does not forward PCP≠0 packets with a PCP-0 record. Teardown restored `ip_forward_update_priority=1`; no test VLAN, nft table or conntrack entry remained; `fdo-check` 43/45 OK, 2 expected warnings, 0 failures, 0 hardware-backed flows. The earlier warm-board conflicts came from accounting that missed software-flowtable packets | Source and egress capture per PCP value; preserve priority or prove a clean software fallback, account for every probe, and leave no stale record |
| P0-4 | **CLOSED (localized):** F-308 re-measure | Unpaired by operator decision (no vendor board; DUT2 runs FDO): cold DUT1, production `2026.12.16-0421-trixie` (`7.4.0-rc6-1-vyos`, no KUnit/lockdep/KASAN), `RIG_PARITY=1 RIG_JUMBO_ROW=vlan-port-9k REPS=3` against the recorded vendor `15.1`/`14.9` Gbit/s. Bidir `vlanport-v4` 14.576/14.541/14.583 (mean 14.57, −3.5 %), `vlanport-v6` 14.539/14.540/14.528 (mean 14.54, −2.4 %); spread ≤0.3 %, so the residual is real and the per-flow egress FQ sets did not move it. Unidir cells are at line rate (9.87–9.90). Localization (one extra bidir cell, BMI stats enabled via `FMBM_RSTC`/`FMBM_TSTC` `0x80000000` on `0x10`/`0x11`/`0x30`/`0x31` and restored to `0`): the loss is entirely mEMAC RX FIFO drops, eth3 `rdrp` +76,042 and eth4 +72,142 against 142,808 TCP retransmits; `rfrc + rdrp` equals the generator's TX count; BMI `rfdc`/`rfldec`/`rodc`/`rbdc` and TX `tfdc` are 0. This is not the MTU-1500 BMan out-of-buffer mechanism. Follow-up: A/B `fsl_dpaa_fman_port.fsl_fm_rx10g_fifo_kb` 80 versus 112 (patch `0179`, boot-time only) at 9k | Residual within run-to-run variance, or a new localization |
| P0-5 | F-122 repeat-engage on `eth1`/`eth2`, then `eth0` | **`eth1` and `eth2` PASS** on cold DUT1 (`2026.12.16-0421-trixie`, production): `bin/testrig-port-loop.sh` (now accepts `eth1`/`eth2` with a link-local `PEER`; the link partners are DUT2's `eth1`/`eth2`) ran idempotent engage ×3, MTU 1280/2500/3600/1500, link down/up ×3 and 100 disengage/engage cycles with ping running on `eth1` (`0x0d`) and `eth2` (`0x09`). Both ports had 0 failures: MURAM 59020 throughout, `pcd-snapshot diff` matched the engaged baseline, 0 kernel errors, `fdo-check` 43/45 OK, 0 FAIL. Remaining: `eth0`, which stays last and opt-in (serial capture, tested rollback, explicit operator approval, §4.2); routed traffic on the 1G ports is a §4.2 item, not this gate | §4.2 per-port list |
| P0-6 | T-M6-A4 fault injection (*host*, then image) | **FE install refusal board-verified** on DUT2 (`2026.12.16-0204-rolling` KUnit image, `6.18.68-1-vyos`, cold boot), twice: `tests/fdo_fe_install_fault_board.py` armed `fault_fe_add_tcp` for `eth3` (`0x10`) and TCP dport 5397, ran one TCP flow, and saw exactly one refusal and one `REPLACE rollback ... -11`. No record predated the refusal; the flowtable retry published 66 ms later (the shot was spent). The knob read back 0, `fallback.hw-error` rose by one, `unresolved-flows` stayed 0, MURAM was byte-identical (59020 used), and all 74,055,680 bytes arrived with a matching SHA-256. `fault_cookie_nth=1` (global, every allocation fails) also passed on the same boot: no record appeared while armed, `hw-error` rose by 10 for the refused retries, 74,186,752 bytes arrived intact, and MURAM, `num-flows` and `unresolved-flows` returned to baseline with no new kernel errors; no retry installed within the 3 s after disarm. Remaining: new injection points before DDR/MURAM/FQ/SA allocation. Cookie allocation and one-shot TCP FE installation refusal are debug-image-only and host-tested. `fault_fe_add_tcp` matches ingress FMan port and TCP destination port before FE publication. A separate TCP delete fault is host-tested for P0-8. Still need isolated injection before DDR/MURAM/FQ/SA allocation. Imported `flowtable_failslab.py` is CDX-only | The refusal publishes no FE record. Check that rollback removes the staged FDO flow and shadow hardware cookie without an FE delete, software still forwards, and MURAM is unchanged. The generation is released on DESTROY; account separately for offload of the other direction and later retries |
| P0-7 | **CLOSED (scope):** T-OA-C1 vendor capability map (*host*) | Map done (`FDO-VENDOR-PARITY.md` "Vendor release capability map"): every `mono-1.7.2` feature maps to a §1.2 row or evidenced no-goal; G11/G12 datapaths and kernel owners recorded; PPPoE relay, PPPoE-session bridging, 802.1ad and DSCP→PCP are beyond vendor parity. Transit ESP/GRE/IPIP/6in4 scope decision recorded as defer/no-go for FDO v1 (`specs/p0-7-transit-tunnels-decision.md`, `3003db3e`). Optional remaining: vendor-board wire captures when a vendor board is available | `FDO-VENDOR-PARITY.md` lists every row; G11 and G12 unblocked |
| P0-8 | **CLOSED:** G3 tail | **Failed-delete fault and restart persistence board-verified** on DUT2 (`2026.12.16-0204-rolling` KUnit image, `6.18.68-1-vyos`): `tests/fdo_fe_delete_fault_board.py` offloaded one TCP flow on `eth3` (`0x10`), dport 5411, armed `fault_fe_delete_tcp` (readback `1053987`, then `0`) and called `flush-flows`. The flush returned `-EBUSY` in 1.68 s; `revoke-state` went IDLE→UNRESOLVED (4), `unresolved-flows` 0→3, the log reported `orphans=1`, and the orphan pinned `fdo.ko` (refcnt 13→14). The orphaned record kept forwarding (81,421 hardware packets on the retained record after the request): this is the expected exposure, not containment. A fresh flow stayed in software (0 offloaded samples, 49 MB intact). A VyOS firewall commit recreated `vyos_filter` (handle 70→86) in 10.4 s; afterwards the state stayed UNRESOLVED with 3 unresolved, refcnt 14, a fresh flow again stayed in software, and a second flush again returned `-EBUSY` (`orphans=1`). The victim flow's bytes arrived intact. **Request-to-containment leakage** on cold DUT1 (`2026.12.16-0421-trixie`, production): `bin/testrig-policy-leak.py` now also sends a 2 kpps reverse stream stamped with dell2's send time, so both records are measured on one clock. `flush` (nft drop + `flush-flows`) and `commit` (VyOS firewall commit, the production path) each passed 3/3 for IPv4 and IPv6 with 0 leaked packets in either direction more than 5 ms after the request returned; the exposure window is the request itself (`flush` 0.97–0.99 s, about 18k forward packets at 20 kpps; `commit` 3.6–3.8 s, about 39k). The positive controls (nft insert only) leaked in both directions (forward about 171.5k; reverse 84 for IPv4 and 6,199 for IPv6). The injection proves containment only; NXP ASK's recovery contract additionally requires same-boot classifier bypass and recovery after an unproven delete, so this is not full recovery parity | §3.1.1 item 1; host fault coverage does not replace the board gate |

For the P0-8 fault run, use a `kunit=true` image and an isolated rig with
exactly one established TCP flow at the selected ingress FMan port and
destination port, no other traffic. Arm only just before the target
withdrawal; the first matching withdrawal of that direction consumes the
shot. Verify the knob reads back `0`; expect an orphan and `UNRESOLVED`
with the admission fence held, not a retired record or zero wire leakage.
The record can still forward. Measure, then cold-boot before any further
experiment; do not disengage or unregister the port or unload FDO after
the shot. `tests/fdo_fe_orphan.py` checks the failed-delete reply and
admission fence on the host. The hook does not inject a FMan SYNC fault.

Run the P0-6 installation refusal separately, with the delete knob disarmed.
Arm `fault_fe_add_tcp` with `(ingress hwport << 16) | TCP dport` for one
test flow on distinct ingress and egress interfaces. Verify the nonzero armed
value before traffic, then confirm readback `0` and the matching refusal and
rollback logs for the same cookie. Disarm the owned shot on exit if it was
not consumed. Measure the refused direction before a later retry; a
conntrack-wide `[HW_OFFLOAD]` flag alone cannot distinguish the two directions.

**Wave 1: IPsec ESP, G9 (DUT2).** Steps run in order and each passes on a cold
boot before the next starts (T-OA-C2; IPsec plan §3a–§3c).

| ID | Step | Gate |
|---|---|---|
| W1-0 | **Passed: host and cold-board fallback verified.** `fdo_xfrm_params()` admits only the initial board-test suite, AES-CBC with HMAC-SHA-256-128; GCM remains refused pending W1-1g, and CCM/other suites need their own qualification. The 25 host cases verify `-EOPNOTSUPP` and explicit packet-offload refusal. On cold DUT2 (`2026.12.16-1146-rolling`, `6.18.68-1-vyos`), `tests/fdo_ipsec_gcm_fallback.py` passed. A real IKEv2 AES-128-GCM-16 child negotiated with strongSwan `hw_offload = auto` on DUT2 and a strongSwan 6.1 software peer; DUT strongSwan logged packet- and crypto-offload refusal and installed the working SA in software. All 250 paced 1,200-byte probes returned, receive-side XFRM error counters stayed unchanged, and both endpoints' SAD/SPD and IKE listeners were empty at teardown. DUT2 was cold-booted back to its default IPsec-off configuration |
| W1-1 | **CBC interoperability, rekey, expiry, replay/reordering, 10-minute load, resource release and key audit passed; only the other suites remain.** On cold-booted DUT2 (`2026.12.16-1146-rolling`, `6.18.68-1-vyos`), `/proc/net/xfrm_stat` was present with `CONFIG_XFRM_STATISTICS=y`; CI's post-merge override is needed because the upstream networking fragment disables it. With `fdo.ipsec=1`, `fdo.ipsec_ports=0x20000` (eth4), and steering off, `tests/fdo_ipsec_ike_cbc.py` negotiated AES-CBC-128 with HMAC-SHA-256-128 between strongSwan 6.0.7 on DUT2 and strongSwan 6.1.0 on dell2. DUT2 packet-offloaded both SA directions (Phase 1 CPU path with SEC); the peer stayed in software. All 2,500 paced 1,200-byte probes returned at 50 probes/s. Both peers showed old/new inbound SA overlap and retirement on rekey, followed by traffic on the replacement SAs. Receive-side XFRM error counters did not change; both SADs and SPDs were empty after shutdown. In a separate cold run with only eth3 offering ESP offload (`fdo.ipsec_ports=0x10000`), `tests/fdo_ipsec_expiry.py` confirmed packet-offloaded CBC SAs disappeared from XFRM on their 10-second hard-add timers, one per direction, without traffic, policies or explicit delete. No SEC teardown warning was logged; this does not prove resource reclamation. On the KASAN image `2026.12.16-1849-rolling`, cold-booted DUT2, `tests/ipsec_offload_transform_interop.py` then passed three gates on one boot: both SAs expired on their 20-second timers under live traffic; with a 32-packet window, duplicated and late frames were refused exactly as RFC 4303 requires and in-window reordering was accepted (with the window off, the test fails); and 10 minutes of bidirectional TCP (27 million ESP packets) had no refused frame, no SEC fault and flat slab memory. The peer must not pace ESP with `fq`: it reorders frames beyond the window. 500 SA add/delete cycles left the SAD empty and slab memory flat, and no raw AES or HMAC key was found in dmesg, the journal or CAAM debugfs. Kprobes on the same boot matched every frame queue, DMA buffer and job-ring reference with its release: 402 idle SAs and 10 that carried the traffic above left nothing behind, no call failed, and the 402 SAs reused four FQIDs; an SA held on purpose was reported. The driver holds only the SEC-encrypted split key, and neither that copy nor the plain one appeared in the same 16 sources | CBC with HMAC-SHA-256-128 is complete. Refused-suite negotiation and fallback remain separate (W1-0). Then AES-CTR and the other HMAC suites, one at a time, each checked the same way and added to the allow-list only after it passes. Then remove `0134` |
| W1-1g | **Passed on cold-booted DUT2.** Test-only `fdo.ipsec_gcm_test` gate (`32da5aea` / `trixie` `2b3e538d`, CI `49937292465`, cold DUT2 KASAN `2026.12.17-0002-rolling`, `6.18.68-1-vyos`). Production default refusal (`ipsec_gcm_test=0`) passed `tests/fdo_ipsec_gcm_fallback.py` (`1/1`). Separate cold boot with `fdo.ipsec=1 ipsec_ports=0x20000 ipsec_steer=1 ipsec_gcm_test=1`: non-AES-128-GCM-16 AEAD suites refused; `100/100` bidirectional pings passed; **10-minute (600 s) single-SA bidirectional ceiling soak** (`--bidir -P 2`) carried 87.46 GB / 65,248,584 outbound steered ESP frames (`0xa1100101`, ~1.17 Gbit/s wire, CPU SA delta 77 frames, peer `seq=0x3ecd15b` exact match) + 63.44 GB / 50,500,267 inbound SEC-decap ESP frames (`0xa1100102`, ~846 Mbit/s wire, DUT2 `seq=0x3091b3a` exact match with peer TX) = 150.90 GB / 115.75M ESP frames (~2.01 Gbit/s wire) with `0` ICV/replay/SEC/O/H/XFRM errors on both sides; **120-second 3-concurrent-SA bidirectional ceiling test** (`--bidir -P 2` across 3 distinct tunnel pairs / 6 offloaded SAs) scaled to 3.93 Gbit/s payload aggregate (`3.18 Gbit/s` steered outbound + `754 Mbit/s` inbound SEC decap) with CAAM `ob_rq_encrypted=102,676,963 == sum(peer RX)`, `ib_rq_decrypted=61,412,915 == sum(DUT2 RX)`, `fault_detail=0`, `qi_congested=0`, `ipsec_steer_errors=0`, peer `XfrmInStateProtoError=0`, all 6 SAs `failed 0 replay 0`, flat slab and clean `dmesg`. Side finding isolated via kretprobe (not a SEC/GCM error): `nf_flow_offload_ip_hook()` (`NF_INET_INGRESS`) passed untrimmed 46 B Ethernet-padded 40 B TCP ACKs directly to `nf_flow_xmit_xfrm()` -> `caam_esp_output()` (`esp_inner_len(46)==40 != 46 -> -EINVAL`, 19 `XfrmOutStateProtoError` drops on 3-SA startup; fixed in `nf_flow_table_ip.c`). DUT2 cleaned and cold-booted back to default IPsec-off | Cold boot. Zero ICV failures in both directions (peer `XfrmInStateProtoError` and SA integrity counters, the DUT's SEC decap errors) at one SA's ceiling for 10 minutes, then with three concurrent SAs. AES-128-GCM-16 now eligible for the allow-list; CCM still gated separately |
| W1-2 | **Passed (bench and real driver on cold-booted DUT2).** `F-339` (`b983419c` / `trixie` `69743b77`) writes NXP's O/H advanced-offload settings (`fman_port_oh_adv_offload()`: `OP_FIX_EN`, `FMBM_OFSDM` `0x010ee3e8`, `FMBM_OFSEM` `0x06600000`, parameter-page discard mask) before enabling O/H port `0x05`, reads them back, and counts O/H discards (`FMBM_OFFC`) in `ipsec_steer_errors`. Bench (`ohfault.ko`, cold DUT2): 224 refused frames of 7 kinds dropped and counted, 0 buffers leaked, every good frame passed, clean teardown. Real `fdo.ko` driver (`steerfault.ko`, cold DUT2 KASAN images `2026.12.16-2158-rolling` and `2026.12.16-2240-rolling`, `6.18.68-1-vyos`, `fqid=0x2fe`, `bpid=5`): 5,048 injected SEC-refused frames across all 6 error statuses (`0x2000000a`, `0x20000083`, `0x20000084`, `0x2000001c`, `0x50000008`, `0x40000008`) dropped and counted (`ipsec_steer_errors` 0→5,048), 0 leaked to the wire, BMan pool `5` returned to `2,048/2,048` (`ecsr 00000000`) | The O/H port drops and counts frames with a SEC error (`A1` = 2) and every buffer returns; `pcd-snapshot` clean after teardown. Proved on bench and real driver |
| W1-3 | **Passed for TCP outbound steering (`fdo.ipsec_steer=1`, off by default) on cold-booted DUT2.** First run (`2026.12.16-2158-rolling`) exposed two bugs, both fixed in `f826b4ab` (`rolling`) / `61ab6ce7` (`trixie`): (1) `esp_sa.c` now inserts a `JUMP` with `CALM` (`0xa1001001`) after the 14-byte Ethernet header `SEQ LOAD` before the IPsec protocol command (SEC RM 7.10; previously 2–8 % of CPU packets got outer `tot_len=20` and hardware flows stalled); (2) `fdo_xfrm_flow()` steers TCP only because FMan fragments non-DF packets above the record MTU before SEC (non-TCP and non-DF TCP above tunnel MTU defer to W1-6). Verified without bench `descwait` on cold-booted DUT2 KASAN `2026.12.16-2240-rolling` (`6.18.68-1-vyos`, `fdo.ipsec=1 fdo.ipsec_steer=1 fdo.ipsec_ports=0x20000`, AES-CBC-128 + HMAC-SHA-256-128): ICID silicon readback confirmed `0x3f` on all active FMan Rx/Tx ports (`0x09`/`0x0c`/`0x0d`/`0x10`/`0x11`, `0x29`/`0x2c`/`0x2d`/`0x30`/`0x31`) and all QMan software portals `0..9` (`0x0` on O/H `0x02..0x07`); CPU-path 2,000 paced 1,200B pings 2,000/2,000 OK (`0` bad length/checksum, `XfrmOutStateProtoError` 0); full-size non-DF UDP over tunnel MTU (1,000 × 1,460B and 2,000 × 1,450B `[OFFLOAD]` without `[HW_OFFLOAD]`) stayed on the CPU path and arrived 100% intact (`XfrmInStateModeError` 0); single-flow TCP 1.74 Gbit/s (1,685,339 ESP frames, 0.027% CPU-sent) and 4-stream TCP 1.73 Gbit/s (1,670,522 ESP frames, 0.011% CPU-sent) had `0` bad length/checksum, `0` repeated and `0` missing sequence numbers (`76` and `5` handover-late frames vs 32-packet replay window, none after handover); next-hop MAC change under steered TCP load switched cleanly in both directions (`3` MAC runs across 262,859 frames, `0` repeated/bad); rekey under load (`0xa1030010` → `0xa1030020`, `reqid 110`, 1.75 Gbit/s, 951,020 + 1,084,906 frames) had `0` repeated/missing/late frames, `0` teardown warnings and `0` `ipsec_steer_errors` growth; forced egress tail drop (`steerfault` `burst=1 status=0`, 2,048 valid 1,014B frames under 9.43 Gbit/s `eth4` saturation) passed all 2,048 through O/H `0x05` (`ipsec_steer_errors` delta `0`), delivered 1,603 on wire (idle control `200/200`) with 445 egress tail-dropped on `0x2b9`/`cgrid 14`, `0` KASAN/ERN errors and pool `5` back to `2,048/2,048`. Known gap: TCP sent without DF above tunnel MTU still breaks until W1-6 | One flow, then rekey, MAC change, non-DF fragments and load; `ipsec_steer_errors` 0 outside fault injection; ICIDs equal; no repeated sequence number; pool back to 2,048 under forced egress tail drop. `trixie` board run pending |
| W1-4 | **Passed on cold-booted DUT2.** `tests/fdo_ipsec_ike_natt_separation.py` (4/4) on cold DUT2 (`2026.12.16-2240-rolling`, `6.18.68-1-vyos`, `eth3`/`eth4` engaged, 0 inbound ESP records): IPv4 and IPv6 UDP 500 IKE (20×240 B + 20×1,200 B), UDP 4500 non-ESP-marker `0x00000000` IKE (20×240 B + 20×1,200 B), UDP 4500 1-byte `0xff` NAT-T keepalives (50 frames, 60 B wire-padded on v4), UDP 4500 non-zero-SPI NAT-T ESP (20) and raw proto 50 ESP (20) all reached kernel sockets 100% byte-exact with 0 RX errors and 0 routed ehash hits, both idle and under concurrent 400 Mbit/s hardware-offloaded routed traffic; a real `UDP_ENCAP_ESPINUDP` socket + nft input counter observed all 40 frames entering the kernel, delivered 20/20 non-ESP-marker IKE intact and consumed 20/20 `0xff` keepalives with 0 `XfrmIn*` error deltas. Post-test `fdo-check` 43/45 OK, 0 FAIL | UDP 500/4500 IKE, NAT keepalives and non-ESP-marker frames reach the kernel on an engaged WAN port before any inbound ESP record exists; kept as a regression gate for W1-5 and W1-6 |
| W1-5 | **Passed on cold-booted DUT2.** Inbound ESP fast path (`WAN HXS 12 -> SEC -> O/H 0x05 -> LAN`, `1612f19d`, CI `49961725825`, cold DUT2 `2026.12.17-0244-rolling`, `6.18.68-1-vyos`, `fdo.ipsec=1 ipsec_steer=1 ipsec_ports=0x20000` on `eth4`/`0x11`, AES-128-GCM-16 promoted to production allow-list, `0134` removed): 49 B all-GEC WAN HXS 12 ESP class (`esp_cls=1`, `ekfc=0`), 18 B CAAM private 802.1Q SA provenance shim (`CALM`-fenced, `PDBOPTS_TECN` ECN decap), O/H `0x05` 50 B flow table keyed on `vlan_tag` (`1..4094`) with inline `FDO_VLANF_POP`, shared frame-mode `to_cp` CGR (`128` frames), `netif_rx()` DQRR handoff, fail-closed 5-step teardown + FMan SYNC + duplicate-SA `-EEXIST` guard, board patch `4035` (`xfrm_flowtable_fwd_check()` + acquire/release `xfrm_fwd_policy_epoch()`), and fix `177` (NF_INET_INGRESS XFRM guard + padding trim). Cold DUT2 proof: 20/20 pings passed (`esp_spc=20`, inbound SA CPU pkts `0`, 0 errors); single-SA full-HW bidir AES-128-GCM-16 TCP hit **3.69 Gbit/s** (`2.51 Gbit/s` outbound + `1.18 Gbit/s` inbound, `dell2` `pfifo_fast`, `0` `ipsec_steer_errors` delta, `esp_spc == ib_rq_decrypted == 837,809`, `XfrmOutStateProtoError=0`, LAN `0x0800` with `0` VLAN leaks); inbound UDP O/H `0x05` HIT `100/100` (`270 B` exact wire frames, `270 B/pkt` conntrack delta after `-4 B` shim subtraction); A280/A287 provenance (`0/20` cross-SA `SPI_B` forgeries leaked, `0/20` plaintext WAN forgeries leaked, `XfrmInTmplMismatch` `0->40`, `10/10` genuine `SA_A` HW hits with `0` SW forward, `10/10` custom-src-MAC CPU misses preserving `02:53:00:12:34:aa`, `0/10` A287 outbound-root forgeries leaked); W1-4 IKE/NAT-T regression with HXS 12 active (`20/20` UDP 500, `20/20` UDP 4500 non-ESP IKE, `20/20` `0xff` keepalives, `0` `esp_spc` delta); `dir fwd` delete immediately flushed O/H `0x05` flows; CCM refused; AES-CBC-128+HMAC-SHA-256-128 bidir hit `1.78 Gbit/s` at **0.75% DUT2 CPU** (`0` inbound retr); teardown cleanly reused `SEC FQ 0x384`, `tag 1`, `to_cp 0x381`, zero `dmesg` warnings, BMan pool 5 returned to `4,096/4,096` (`ecsr=0x00000000`). Mirrored to `trixie` (`6ce6af36`, Linux 7.4 patches `4036`/`178`, CI `49974297250`, cold DUT2 `2026.12.17-0416-trixie`, `7.4.0-rc7-1-vyos`: 20/20 pings, 3.72 Gbit/s full-HW bidir GCM TCP, `ipsec_steer_errors=0`, `0/30` A280 cleartext forgeries leaked with `XfrmInTmplMismatch=30`, teardown pool 5 `4,096/4,096`) | First silicon hit in an O/H port table; a decrypted flow matches only under the SA and policy that admitted it. Closes the G4 ESP consumer |
| W1-6 | **Passed on cold-booted DUT2 (`rolling` and `trixie`).** Implemented in `4dfd8172` + `659e8092` (`rolling`) and `2f6ba8c8` + `d86dfb80` (`trixie`): `W1-6a` (`F-342`) post-SEC O/H fragmentation (`FMAN_PCD_VLANF_FRAG_DISABLE` + `FMAN_PCD_VLANF_OH_FRAG`, lifting TCP-only steering to TCP+UDP with DF=1 PMTUD punt and unified 1902 B WAN MTU cap), `W1-6b` ESN (`PDBOPTS_ESP_ESN`, 64-bit seq), `W1-6c` (`F-343`) IPv4 NAT-T UDP 4500 encap/decap + inbound FE with W1-4 IKE/keepalive separation (outer-IPv6 NAT-T refused to SW in `e321ff57`), `W1-6d` `esp6` outer/inner (`4in6`/`6in4`/`6in6`, patch `170` outer-family route lookup, RFC 8200 no-O/H-frag), `W1-6e` widened suite allow-list (GCM/CTR/CBC/3DES + HMACs; CCM stays gated behind `fdo.ipsec_ccm_test=0`), and `W1-6f` (`F-344`) slot-254 packet-mode SEC policer (`qm sec_rate`) + devlink trap policer ID 2. Host gates (46 pytest cases) and all portable DUT2 suites passed on cold DUT2 (`6.18.68-1-vyos` and `7.4.0-rc7-1-vyos`) | One variable per image; T-M6-IP2 rows |
| W1-7 | **Passed on cold-booted DUT2 (`rolling` `e321ff57`, `trixie` `50a6a53e`).** Full W1-4 + W1-6a..W1-6f matrix passed (39/39 tests) plus paired throughput/CPU on both `rolling` (`6.18.68-1-vyos`) and `trixie` (`7.4.0-rc7-1-vyos`): 4.14–4.16 Gbit/s at 3.2–3.4 % CPU vs 0.84–0.85 Gbit/s SW at 45–63 % CPU. `fdo.ipsec` and `fdo.ipsec_steer` flipped to default on (`fdo.ipsec_ccm_test=false`; unengaged ports stay gated by `fdo_hw_port_family_mask()`) | IPsec plan §3c step 15; paired throughput and CPU |

Beyond parity, after W1-7: VTI steering in both directions and RFC 9611
per-CPU SAs (IPsec plan §2g items 1–2).

**Wave 2: existing-path tails (DUT1).**

| ID | Item | Gate |
|---|---|---|
| W2-1 | PPPoE A8: 10,000-cycle churn soak (about 34 s per cycle, so about four days unattended), pool exhaustion, paired parity | `FDO-PPPOE-OFFLOAD-PLAN.md` acceptance rows |
| W2-2 | Bridge B2/capacity (debugfs image) and B7b paired parity/capacity | `FDO-BRIDGE-OFFLOAD-PLAN.md` |
| W2-3 | Short non-IP bridge frames: a new cold-boot de-risk gate, one EtherType at a time, pings before load, on a sacrificial port. Bridge offload stays v4/v6-only until it passes | No FE hit-path freeze; prerequisite for PPPoE-session bridging (W3-4) |
| W2-4 | 10G remote-carrier invalidation: needs a carrier drop the rig can drive (a switch port shutdown or an operator SFP pull) | Bridge records retire on remote carrier loss, or the limitation is recorded as untestable on this rig |
| W2-5 | T-M6-FR fragment policy. Recommendation: close as software policy (fragments punt; no hardware reassembly), with the vendor reassembly module recorded as a no-go until a measured need appears. Run the A11 software battery on engaged ports | First/non-first, out-of-order, overlap, tiny, timeout, exhaustion and firewall/NAT safety pass in software |

**Wave 3: new classes (DUT1).** Silicon cross-check and pre-implementation design
landed in `specs/wave3-new-classes-design.md` (`3003db3e` / `trixie` `747a3376`);
`fdo.ko` implementation and cold-boot verification remain open. Each lands on a
sacrificial port first.

| ID | Item | Kernel owner | Gate |
|---|---|---|---|
| W3-1 | G12 DSCP→PCP | VLAN `egress-qos-map` plus the DSCP-to-priority mapping | PCP on the wire per DSCP class, in hardware |
| W3-2 | G12 QinQ / 802.1ad: stacked tags in key and actions, routed first, then QinQ bridging | VyOS `vif-s`/`vif-c` netdevs | Stacked-tag wire capture plus hardware hit; single-tag records byte-identical |
| W3-3 | G11 6in4, then 4in6: one tunnel type at a time, through the owned soft-parser arena (T-M6-SP1/SP2) and typed encap/decap actions | `sit` / `ip6tnl` netdevs | Encap/decap wire bytes, TTL/hop-limit, route/neighbour change, unsupported nesting falls back |
| W3-4 | PPPoE-session bridging, then PPPoE relay (`REPLACE_PPPOE_HDR` 0x45, its own match type) | Bridge FDB; relay needs a kernel or VyOS owner first. Without one, relay closes as an evidenced no-go | W2-3 passed; session lifecycle rows |
| W3-5 | G6 multicast: a bounded replication group (`REPLICATE_PKT` or a fan-out FQ set), never N unicast records; IPv4 then IPv6, routed then MDB | Kernel mroute, switchdev MDB | Join/leave/retire, replication count, no duplicates, port down, churn, exhaustion |

**Wave 4: integration and recovery.**

| ID | Item | Gate |
|---|---|---|
| W4-1 | T-M6-DISPATCH combined soak: routed + VLAN + PPPoE + bridge + ESP on one board, 24 h | Zero kernel errors; MURAM/FQ/BMan flat; `pcd-snapshot` S1→S0 byte-exact afterwards |
| W4-2 | M3-3f port recovery. The code exists as `fman_pcd_port_recover()` (patch `0163`) but F-291 refuses it in production (`-EOPNOTSUPP`): it derives the pool base as index offset − `tnums`×512, while the real pool offset sits in index bytes 1–3; in the documented layout that starts the clear 256 bytes late, and in other layouts it can write outside the owned allocation. **Host repro done:** `tests/fman_port_recover_offset.py` (`3003db3e`, wired into `bin/ci-lead-regression-gate.sh`) reproduces the offset error and verifies the F-291 fence. Remaining: take the pool from the port's owned allocation and check it against the index bytes; make the F-211 caller fail safe on F-274's `-EBUSY`; then Tier 0 and Tier 1 on sacrificial `eth3` after a cold boot. Ask first (MURAM writes) and get an independent review | The depletion counter (+0x58) reads back as cleared and forwarding returns, or the call returns `-EAGAIN` and leaves the port disabled; never a false success |

## 4. Open work program

### 4.1 Measurement and correctness

- **Frontier deltas (`T-FR-Q2`):** each ladder step is measured against the
  previous snapshot on the same DUT, rig and boot type, with the loss
  criterion and regression threshold declared first.
- **Reference benchmarks (`T-OA-F1`, optional):** the `.106` OpenWrt reference
  comparison is complete in `benchmarks.md` and
  `benchmarks/mono-gateway-performance.csv`. A same-rig run against the
  published `we-are-mono/vyos` ISO stays useful as a reference point, not as a
  goal. Preserve raw data; no jitter or outlier trimming.
- **A2 / A13 / scale & A6 residuals:** connection rate with held sessions,
  8,000-session bidirectional PDR, install rate (target `>=2,370/s`, first
  insert `<2.6 s`, per-flow engage `<100 ms`), residual bidirectional
  retransmits and VLAN↔port MAC RX FIFO loss (stretch target `>=16.0 Gbit/s`
  VLAN↔port bidirectional).
- **A15:** 30-minute mixed-feature soak on the Frontier snapshot (superseded
  by the 24 h soak in `T-OA-D5`), zero kernel errors, flat resources.

### 4.2 Five-port and plain-forward hardening

- **T-M7-2 S2:** emit `PREEMPTIVE_CHECKS_ON_PKT(0x05)` on every plain routed
  record, not only MTU-shrink records, only with owned frag-info and a measured
  regression gate.
- **T-M7-P5 (remaining):** `eth1` routed TCP/UDP HIT/load (needs a confirmed
  traffic peer on `eth1`), then `eth0` with serial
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

- Physically remove residual `fdo_vlan_cc.c` teardown/stat shims
  (`fdo_vlan_cc_teardown_port`/`fdo_vlan_cc_agg_stats` and Kbuild/genl/debugfs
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
- CI budgets: `fdo.ko <= 9.5k` LOC excluding tests, kernel PCD `<= 15k` LOC.

### 4.4 Deferred classifier work

**T-M6-5** CC-tree scale-out is deferred, not a parity prerequisite. `cc_test`
is retired and no CC-tree HIT is proven; increasing static-key constants alone
does nothing after CR-007. If a bounded coarse-policy requirement justifies
reopening, first build a new silicon classifier oracle and restore the deleted
ingest path behind it. Do not displace ehash.

### 4.5 VPP zero-copy follow-up

Separate from the FDO backend; owner `VPP-AFXDP-ZC-FULLSPEED.md`. P2 (RX correctness, patch `4023`), P3 (wakeups and portal ownership, patches `4027`–`4029`) and P4 (TX confirmation, patch `4024`) passed on DUT2. With both ports in VPP the candidate forwards 5.4 to 9.3 Gbit/s TCP, and 100 FDO↔VPP cycles pass (T-OA-D3).

Open:

- P3/P4 residuals: pool-drift and ERN audit, lockdep, CPU hotplug, `fdo_align.c` coordination.
- **MTU check:** `data/vyos-1x-069-vpp-dpaa-mtu-limit.patch` and `tests/vpp_dpaa_mtu.py` landed on both `rolling` (`69385d57`, refreshed `7e0e05c5`) and `trixie` (`8882adee`, `37852460`) and are wired into `bin/ci-lead-regression-gate.sh`; board verification still open.
- **P5 / T-M4-4e:** per-NAPI batched flush (D8), 60 s throughput gate and TRex S2 NDR.
- **P6:** multi-worker decision (D9).
- **P7 / T-M4-5a/4g:** cold-boot CI ISO gate.

Tracked as `T-OA-E1`–`E3` in §4.11. These results are for VPP 25.10; the source review of the rewritten `af_xdp` plugin is done (`T-FR-V3`), and P5–P7 continue on VPP 26.10 after the P2 to P4 gates are repeated there.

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

Feature gaps are enumerated in §1.2; distribution gaps in §1.3 and §4.11.
Detailed bridge, PPPoE and IPsec runbooks are subordinate to this plan.

#### 4.6.4 Program tasks and gates

- **T-M6-A1:** current MTU/performance/lifecycle battery plus FE record-byte
  identity for canonical-intent lowering.
- **T-M6-A4:** force resource failures before allocation/publication; no
  partial cookie/record, no `in_hw`, flat MURAM and correct SW forwarding.
  Requires FDO-specific fault injection or a `failslab`-instrumented image
  (imported `flowtable_failslab.py` is CDX-only).
- **T-M6-SP1/SP2:** reusable parser compiler/artifact and typed owned
  load/readback/attach/detach/free API. Full arena budget `1984` bytes;
  bounds/refcounts and byte-exact restoration required. Vendor `$ccbase+0x30`,
  `0x4C0000`/`0x500002` and port binding must resolve FDO-owned objects, never
  be copied as runtime literals.
- **T-M6-SP3:** IKE/NAT-T control packets remain visible to the kernel before
  ESP offload. (F-266 TCP FIN/RST + NAT44 FIN, A14 TTL/hlim 0/1, and `F-334`
  IPv4 options / IPv6 Hop-by-Hop punts are closed.)
- **T-M6-SP4 / A8:** PPPoE 10,000 session cycles, pool exhaustion, soak, relay
  and paired parity (`FDO-PPPOE-OFFLOAD-PLAN.md`).
- **T-M6-4 / IP1 / IP2 / A9:** build an XFRM-owned ESP fast path;
  FMan→SEC→FMan (`FDO-IPSEC-OFFLOAD-PLAN.md` §2c, §2e, §2f). Remaining
  Tier 1 measurements: IPv6 ESP and SEC QoS register decode. Add/delete/update/lifetime/rekey,
  tunnel v4/v6, inbound/outbound, ESN, anti-replay, NAT-T, PMTU/fragments,
  peer interoperability, bad-auth/replay, reboot and disable fallback all gate
  it. Only the FMan→SEC→FMan variant advertises `NETIF_F_HW_ESP`, last, and
  uses strongSwan `hw_offload`. Task: `T-OA-C2` (§4.11).
- **T-M6-2 / A7:** current-image bridge B2/capacity (needs debugfs image),
  B7b paired parity and PPPoE-session bridging (`FDO-BRIDGE-OFFLOAD-PLAN.md`).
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
- **T-M6-QOS / A12:** Phases 0–5b + VyOS CLI closed (`FDO-QOS-CEETM-PLAN.md`).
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
6. `fdo-check`, flow/counter/support-bundle visibility without secrets or
   production debugfs control. Advertise capabilities only after these pass.

#### 4.6.6 Global requirements

Keep separate match types and appropriate tables; one key-length constant per
type, checked against live extraction. Reserve before publication, teardown in
reverse, fail closed, read back every unreporting write and preserve
per-port/family isolation. No unbounded resources or speculative changes to
known-good encodings. TCP control, expiry, IKE/control, unsupported
fragments/extensions/actions and unresolved neighbours must not be silently
consumed.

### 4.7 Productization

- **genl per-op policies (`20784423`):** shipped (`GENL_ADMIN_PERM`,
  `.netnsok = false`); optional `ynl-gen-c` generation from `fdo.yaml` remains
  a future cleanup. Counter semantics: YNL serves a polled snapshot (up to
  ~2.3 s behind silicon), `last-seen-ns` is the poll time that saw growth,
  counters reset on re-create, `max-flows=0` means unlimited.
- **Preview & T-M8-5:** upstream-format series packaging, remaining structural
  reindent preserving required initializers, and external operator validation
  using `FDO-ISO-BUILD-AND-INSTALL.md`. KUnit stays opt-in (`kunit`), never a
  production default.
- **WireGuard:** `wg+nat+pp+vl` composite WAN path is silicon-verified at
  `4.50–4.68 Gbit/s`. Remaining: WGFP spread+P6 wedge resolution (`T-OA-D4`)
  before default-on spread (`FDO-WIREGUARD-FASTPATH-PLAN.md`).
- **Suricata:** Track 0 guard closed (`vyos-1x-062`); optional Track 1/2 flow
  shunting requires E1 and completing
  [decisions and safety contract](FDO-SURICATA-OFFLOAD-PLAN.md#decisions-and-safety-contract)
  before any code.
- **Memory:** consider DMA pools before increasing bridge caps (~9 KiB per
  record from page rounding). Preserve memory/resource accounting and
  collision-chain gates.

### 4.8 Line-rate generalizations

Proposals after the safety gates they depend on (each requires its own owner
and gate):

1. **Shared steer-to-consumer substrate (`dpaa_steer`).** Generalize
   `dpaa_wgfp.c` (per-CPU WQ6 sink FQ with 512 KiB tail drop, zero-skb drain,
   no-confirm TX FQ table, flow learning/aging/revocation) into a multi-consumer
   layer in `fsl_dpa` for WireGuard TX/RX, IPsec, and inline IPS.
   Gate: WireGuard unchanged + two concurrent consumers with zero cross-delivery.
2. **IPsec on `dpaa_steer`.** The sink builds the ESP packet, then either
   CAAM QI or the CPU's AES instructions encrypt it. This is the fallback;
   full FMan→SEC→FMan offload comes first. Owner:
   `FDO-IPSEC-OFFLOAD-PLAN.md` §2b, §2c.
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
6. **Remaining scaling items (`FDO-FLOW-SCALING-PLAN.md`).** S0/S1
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
are preserved in [`archive/ASK2-MASTER-PLAN-2026-12-06.md`](archive/ASK2-MASTER-PLAN-2026-12-06.md) (ASK2 in this historical record = FDO).

### 4.10 Frontier program

The Frontier program replaces the former opt-in edge channel: there is one
build line, no stable-versus-edge promotion, and no separate `versions.edge.lock`.
All published images are Frontier snapshots; test builds are CI artifacts until
their exact inputs and qualification are recorded. The prior qualified
snapshot is the rollback target. The detailed static porting analysis is
preserved verbatim in [`archive/ASK2-EDGE-CHANNEL-PROPOSAL.md`](archive/ASK2-EDGE-CHANNEL-PROPOSAL.md) (ASK2 in this historical record = FDO);
the current owners and gates are below.

**Operating rules**

1. **One authoritative pin set.** `versions.lock` names all resolved inputs by
   immutable revision. `sync-versions-lock.yml`, `defaults.toml`, package
   builders and CI must not silently overwrite or resolve a different kernel
   pin. The kernel pin meets this (T-FR-C2). Feed packages are checked
   against the lock, not stored (T-FR-C1).
2. **One variable per board run.** Build several candidates in CI if useful,
   but each DUT step changes only one layer from the last passing combination.
   Keep the last good revision and manifest per layer for bisection.
3. **Fail closed.** Any partial patch application, missing required package,
   silently dropped Kconfig symbol or conflicting pin resolution fails that
   build. There is no bootstrap mode for a Frontier image.
4. **Upstream first; safety unchanged.** Prefer upstream fixes and retire a
   local patch when upstream supersedes it. Agents do not touch hardware;
   operators install images. Keep the spec/live-vendor and independent
   review gates for silicon-facing changes (§3.1.1 and §6).
5. **Preview is a test input, not a second product line.** Kernel `-rcN` and
   non-tagged package revisions may be built for evaluation, but are never
   represented as qualified until their own gates pass. No `-edge` naming,
   parallel lock or promotion-to-stable process.

**Reference-board ladder.** Qualify the strongSwan 6.1.0 security update
(T-FR-N2) and the vyos-1x-only post-quantum changes (T-FR-PQ1 to PQ3) as
separate userland changes after recording step 0 and before step 1; do not
bundle them with the kernel or with each other. Each numbered step then changes one
layer from the last passing combination. Declare the number of cold/warm boots
and regression threshold before running them.

| Step | Change from previous passing snapshot | Gate |
|---|---|---|
| 0 | Baseline: Linux 6.18.67, VPP 25.10, Debian 12 (candidate `2026.12.10-0229-frontier`) | Exact-ISO qualification and baseline numbers/variance recorded (Q1, Q2) |
| 1 | Linux 7.3.x atop the step-0 baseline with separately qualified strongSwan 6.1.0; no other userland change (K1–K5) | Full patch replay, port, build and module-signing gate; then S0 boot/all five links and S1 matrix (K1–K5) |
| 2 | Newer userland tools, one package per build (N1) | Parser tests, VyOS command output and VPP attach unchanged |
| 3 | VPP 26.10 (V1–V3) | VyOS package builds, P2/P4 pass and AF_XDP assumptions re-audited |
| 4 | FRR 10.8 when tagged, netfilter/BPF tools (N3–N4); retain the separately qualified strongSwan 6.1.0 update (N2) | Area smoke tests, then repeat S1 |
| 5 | Linux 7.4-rcN test builds, then 7.4 (K6) | Replay, build and S0 smoke for each selected candidate |
| 6 | Debian 13 base decision (B1) | Go/no-go memo only after steps 1–4 are green |

**Frontier exit criteria for a new kernel series:** a reproducible ISO boots
on the LS1046A with every port linked after declared cold and warm cycles;
the complete kernel patch stack applies with no partial patches or silent
config drops; S1, WGFP and AF_XDP gates pass; P2/P4 pass on the selected VPP;
all image inputs are in the signed manifest; the debug build has no untriaged
lockdep/KASAN/KFENCE reports; and the rollback snapshot is identified. A
candidate not meeting these criteria remains an unqualified CI artifact, not a
Frontier release claim.

#### Workstream C: pinning, patch health and debug builds

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-C1 | **Single Frontier pin contract.** Status: kernel (`KERNEL_*`, `FRONTIER_KERNEL_SERIES`), vyos-build and strongSwan are pinned in `versions.lock` (T-FR-C2); the release manifest records kernel, repo, vyos-build and vyos-1x revisions plus `openssh-server`, `wireguard-tools`, `nftables`, `libnftnl11`, `conntrack`, `iproute2`, `libbpf1` and `libxdp1` next to the earlier key packages. VPP, FRR, iproute2, nftables, libnftnl, conntrack, ethtool, libbpf and libxdp are listed in `FEED_PACKAGE_PINS`, and `bin/ci-verify-iso-manifest.py` fails the build on any other version (checked against the package lists of `2151`, refused for VPP, and `0229`, accepted). Open: the other Debian packages follow the Debian 12 updates, and no copy of the feed packages is kept, so an old lock cannot be rebuilt after the feed moves. Make `versions.lock` the sole pin set for kernel, VPP, FRR, strongSwan, libbpf, xdp-tools, iproute2, nftables and `vyos-1x`; record every resolved revision in the release manifest. No edge lock or parallel stable pin. | Two builds from the same lock produce the same package manifest; negative test proves no hidden pin source | none |
| T-FR-C2 | **One resolver and deliberate upstream sync.** Status: kernel pin done. `sync-kernel-version.sh` resolves env, then `versions.lock`, never a vyos-build `defaults.toml`; `bin/ci-setup-vyos-build.sh` writes the pin into the pinned vyos-build `defaults.toml` (fails if a field is missing), so `build-vyos-image` and `bin/ci-build-packages.sh` agree; `sync-versions-lock.yml` only reports drift (`--fetch --check`, read-only). Open: `-rcN` pins, source commit/hash verification. Replace competing `defaults.toml`, `sync-kernel-version.sh`, package-builder and DTB fallbacks with one authoritative resolver; accept `-rcN`, verify source commit/hash and stop the daily sync from reverting a Frontier kernel pin. | Every consumer resolves the same kernel revision; disagreement fails; stable and `-rcN` pins resolve reproducibly | C1 |
| T-FR-C3 | **Fail-closed kernel patching.** Status: done in the build. A patch that fails both `git apply --3way` and `patch -p1` now fails the build (it used to continue partially patched); `kernel/common/scripts/check-kconfig-intent.py` runs after the final `olddefconfig` and names every fragment or post-defconfig `scripts/config` request missing from `.config`. Its first run against `2026.12.07-1006-frontier` found 19 requests that no shipped kernel ever had (no such symbol on arm64: `FSL_QMAN`, `FSL_BMAN`, `FSL_PAMU`, `USB_FSL_MPH_DR_OF`; `THERMAL_GOV_POWER_ALLOCATOR` needs `ENERGY_MODEL`; NFS/SUNRPC under VyOS `NETWORK_FILESYSTEMS=n`; `USB_STORAGE`, `BLK_DEV_SD`, `EXT4_FS`, `JBD2`, `FS_MBCACHE`, `TCP_CONG_BBR` stay VyOS modules); they were removed, so the built `.config` is unchanged. Make any partial patch failure fatal and verify configured Kconfig symbols survive `olddefconfig`. | A forced reject and dropped-symbol test each fail with the responsible patch/symbol named | C1 |
| T-FR-C4 | **Upstream radar and patch replay.** Status: done. `patch-rot-check.yml` replays the real kernel stack with `bin/kernel-replay.sh` (CI staging plus the `REPLACEMENT` block: `git apply --3way` loop and every count-gated fixup) on the pinned kernel as a hard gate and on the newest `FRONTIER_KERNEL_SERIES` stable tag (advisory), and replays the VyOS VPP set with `bin/vpp-patch-replay.sh` on `stable/2510`, `stable/2610` and `master` (advisory); vyos-1x/vyos-build rolling probes and the watch-list radar already ran. A deliberate bad patch fails the replay by name. Extend the weekly report to replay every kernel patch group and fixup, all 37 VPP patches against `stable/2610` and `master`, and VyOS patches against rolling; watch the affected flowtable, XDP, DPAA, FMan, QBMan, CAAM, WireGuard and arm64 SIMD paths. | Weekly per-patch report names rejects and watched-file changes; an intentional conflict is caught | C1 |
| T-FR-C5 | **Frontier debug flavor.** Compose KUnit/lockdep and KASAN; evaluate KFENCE, UBSAN bounds, `DEBUG_ATOMIC_SLEEP`, SLUB debug and kmemleak. Correctness only, never for performance claims. | S0 and S1 run with no untriaged report; each report is classified | C3, K1 |
| T-FR-C6 | **Scorecard and bisect ladder.** Status: `bin/frontier-scorecard.py` appends each gate result to `plans/frontier-scorecard.jsonl` with every layer from the image's release manifest; `last-good` gives the last passing combination per gate and `delta` names the layers changed since a gate last passed (one changed layer is reported as the localized cause). Record the last-good revision per layer, ladder step, image SHA and delta from the prior passing combination. | A failing step is localized to one layer using the scorecard | C1 |

#### Workstream K: Linux 7.x and FDO kernel backend

**Not on `rolling`.** The `trixie` branch does this work together with Debian 13 (T-FR-B1). The rows below stay as its requirements. Their replay status was measured on `dpaa1` before the branch started.

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-K1 | **7.3.x port inventory.** Status: stacked replay on 7.3.8 (`bin/kernel-replay.sh`) rejects 4 of 122 patches: vyos-build `0001-linkstate-ip-device-attribute`, `120-perf-libperf-asm-headers-srctree`, `155-nf-flow-offload-direct-dst-and-revoke`, `4015-wireguard-dpaa-fastpath-lab`; 8 more apply only via fallback; fixups not reached. The same replay on 6.18.65 passes (1 fallback). Replay board `series`, common patches and every `bin/kernel-fixups/F_*.py`; compare resolved `.config`; compile the kernel/DTB and modules that are not blocked by known FDO API changes. Classify each rejection and record the `fdo.ko` compile blockers without treating them as successful build results. | Complete replay and blocker report; no unclassified patch reject or config drop; known blockers assigned to K2/K5 | C2–C4 |
| T-FR-K2 | **Flowtable and revocation port.** Port fixes `140`–`165` and `fdo_flow_offload.c`. Redesign physical-versus-logical interface lookup where `out.hw_ifidx` disappeared; do not rename the member. Preserve admission fences, NAT-preserving revocation and deferred lifetime; classify each rejected `155` hunk and verify `tun_num` policy. Update netns-scoped withdrawal tests. Independent review of ownership/lifetime changes is required. | Host revocation/withdrawal tests pass; independent review; board G3/global flush and T2 disengage gates match 6.18 behavior | K1 |
| T-FR-K3 | **Build and S0 bring-up on 7.3.x.** After K2/K5, build the complete Image, DTB, modules and `fdo.ko` against that tree's `Module.symvers`; verify signing, then boot from eMMC/USB. Check all five ports, SGMII reset/watchdog, `fsl,lane-macs` and CAAM self-tests; review upstream changes touching FDO/board-patched files. | Zero partial patches/config drops; complete signed build; declared cold and warm cycles link all five ports; clean `dmesg`; review records overlapping upstream changes | K1, K2, K5 |
| T-FR-K4 | **S1 qualification on 7.3.x.** `fdo-check`, quick offload matrix, A14 v4/v6, 100-cycle port loop, PPPoE mix/kill, bridge and QoS; WGFP 600 s soak; AF_XDP P2/P4; paired performance against prior snapshot with Q2 thresholds. | Existing pass criteria; no regression beyond baseline variance; MURAM/FQ/BMan flat; zero kernel errors; WGFP drift exact; AF_XDP gates pass | K2, K3, K5 |
| T-FR-K5 | **WGFP and AF_XDP source port.** Port `fastpath.c` to the arm64 NEON API with explicit state or `scoped_ksimd()` on every exit; sync private assembly prototypes; audit the DPAA AF_XDP pool against 7.3/7.4 XSK API and re-check related fixup counts. | API updates and XSK audit are complete, with host/static checks; board soak and P2/P4 are part of K4 | K1 |
| T-FR-K6 | **7.4 candidate cadence.** After K4, replay and build each selected 7.4-rcN within seven days; board-smoke every second candidate or immediately after a watched-file change; then track current stable 7.x.y. | Each candidate has replay/build result and scorecard record; Frontier exit criteria hold | K4, C4 |
| T-FR-K7 | **Upstream-feature spikes.** Status: **memos landed** in `specs/t-fr-k7-kernel-feature-spikes.md` (`3003db3e`). Evaluates flowtable tunnel descriptors against tunnel gaps, `XFRM_MSG_MIGRATE_STATE` against IPsec, and AF_XDP busy-poll against DPAA NAPI behavior (VPP `soft-rss` is in `T-FR-V4`). | One short go/no-go memo per spike; no dataplane code before a positive decision | K4 |

#### Workstream V: VPP 26.10 and DPDK

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-V1 | **Rebase VyOS VPP patches to `stable/2610`.** Status: **packaged on `trixie` (`8882adee`), CI/board test open.** All 41 patches imported to `data/vpp-2610-patches/` on `trixie`, `VPP_REF`/`VPP_COMMIT` pinned in `versions.lock`, `bin/ci-build-vpp.sh` added (opt-in `BUILD_VPP_2610=1`), `vyos-1x-083-vpp-2610-plugins.patch` enables `tap_plugin.so`, `ipip_plugin.so` and `policer_plugin.so` in `startup.conf.j2`, and `tests/vpp_2610_packaging.py` is wired into the regression gate. Open: CI package build (`BUILD_VPP_2610=1`), VPP unit tests, and board smoke tests. | Package build and VyOS VPP smoke tests pass; offer useful rebases upstream | C4 |
| T-FR-V2 | **DPDK pin.** Use DPDK 26.07 bundled with VPP 26.10; test 26.11 only through explicit version override and verified tarball hash. | Plugin loads and AF_XDP path is unchanged, or a specific regression is recorded | V1 |
| T-FR-V3 | **AF_XDP plugin re-audit.** Status: **source review done, board gates open.** Chunk layout (MTU limit 1766), refill threshold, wakeups, `no_syscall_lock` and `af_xdp_create_v3` are unchanged; multi-buffer and busy polling are off by default and stay off on DPAA1. Two changes matter. VPP now attaches our program behind the libxdp dispatcher; set `LIBXDP_SKIP_DISPATCHER=1` for VPP in the first board test to keep direct loading. `delete interface af_xdp` now frees fill-ring buffers while the DPAA driver can still take them; VyOS never uses it (it restarts VPP), and the driver should stop refilling without a program before anything does. Scope: re-check P2/P4 assumptions against the 26.10 `device.c`, `input.c` and `output.c` changes: refill threshold, `NEED_WAKEUP`, unaligned chunks, `no_syscall_lock`, busy-poll, multi-buffer and program detach. Repeat P2/P4 and P5–P7 gates. | Assumptions confirmed or docs corrected; P2/P4 pass; P5–P7 results measured on 26.10 | V1, K5, N1 |
| T-FR-V4 | **26.10 feature spikes.** Status: **memos landed** in `specs/t-fr-v4-vpp-2610-feature-spikes.md` (`3003db3e`). Assesses `soft-rss`, `sfdp_services`, `npol` and `ip6_dad_autoremove`. | One measured or reasoned go/no-go memo per feature | V3 |

#### Workstream N: networking userland and VyOS refresh

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-N1 | **Tool bumps, one package per build.** libbpf 1.8.0, xdp-tools/libxdp 1.6.3, wireguard-tools 1.0.20260223, newest-buildable iproute2/ethtool, bpftool 7.8.1; supply the static libraries needed by VPP `af_xdp`. | Image builds; `fdo-check`, hardware-tool and op-mode parsers unchanged or covered by tests; VPP attaches | C1 |
| T-FR-N2 | **strongSwan 6.1.0.** Status: in the ISO since `28bbad77`; IKEv2/VTI with hybrid `x25519`+ML-KEM-768 on IKE and on rekeyed ESP SAs, and the 065 IKEv1 warning, verified on `2026.12.07-1006-frontier` against dell2 (strongSwan 6.1.0, OpenSSL 3.6.5). Open: DMVPN, IKEv1 interop, `XFRM_MSG_MIGRATE_STATE`. Rebase VyOS DMVPN patches and Debian packaging; verify IKEv1 default change; test IKEv1/IKEv2, DMVPN, VTI and interoperability. Verify `XFRM_MSG_MIGRATE_STATE` on Linux 7.2+. This security update is ahead of the layer ladder. | VyOS IPsec/DMVPN smoke tests pass; migration exercised on supported kernel; IKE behavior recorded | C1; K3 for migration |
| T-FR-N3 | **FRR 10.8 and newer variants.** Build `stable/10.8` once tagged; evaluate `master` separately, not as the default. Check route churn against offloaded-flow revocation. | BGP/OSPF/IS-IS/BFD/VRF smoke tests; G3 and neighbor revocation intact | C1 |
| T-FR-N4 | **Netfilter tools and out-of-tree modules.** nftables 1.1.x, libnftnl 1.3.x, conntrack-tools 1.4.9 with matching dependencies; build Jool, RTSP modules, `ipt_NETFLOW` and accel-ppp-ng kernel parts against 7.3.x and 7.4 headers. | Firewall/NAT smoke tests and generated rules pass; Python bindings import; each module builds or has a classified failure | K1 |
| T-FR-N5 | **Weekly `vyos-1x` refresh.** Refresh from rolling through patch roundtrip, fixup and restored-test gates; record pinned base age. | Refresh passes `patch-rot-check.yml` and `ci-setup-vyos1x.sh` gates | C1 |

#### Workstream B: base operating system

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-B1 | **Debian 13 whole-base spike.** Status: in progress on the `trixie` branch, together with Linux 7.x. Check arm64 build container/live-build, `vyos-1x` on Python 3.13, OpenSSL `+vyos1`, vyatta-bash, strongSwan and OCaml/Go tools; record what it does to PQ4 and PQ5 (OpenSSH 10.x and OpenSSL 3.5 come with the base). Do not independently bump systemd 262 or OpenSSL 4.x. | Build/boot evidence and a go/no-go memo with blocking packages; selective package bumps remain the fallback | K4, V3, N2 |

#### Workstream PQ: post-quantum cryptography

Goal: protect long-lived confidentiality (harvest-now-decrypt-later) first and
authenticity second, using hybrid key exchange so a flaw in a new primitive
cannot weaken the classical protection. The published snapshot ships OpenSSH
10.6p2 and strongSwan 6.1.0 with ML-KEM; OpenSSL is still 3.0.x from Debian 12.
PQ1, PQ2 and PQ4 were checked on a board (see their rows). The other rows are
hypotheses to verify against the pinned sources before work starts.

| Surface | Current state | Target |
|---|---|---|
| SSH key exchange | OpenSSH 10.6p2 offers `mlkem768x25519-sha256` first; `service ssh key-exchange` accepts the hybrid names and warns on a list without one (patch 066) | Reached; keep a hybrid first in every configuration |
| IPsec IKEv2 | `additional-key-exchange` in IKE and ESP groups (patch 067); `x25519` plus `ke1_mlkem768` negotiated on the board | Reached for IKEv2 |
| WireGuard | Noise handshake is not post-quantum; `preshared-key` exists but is optional | Documented and optionally enforced pre-shared key |
| TLS (API, web, nginx) | OpenSSL 3.0.x (`+vyos1`); no ML-KEM | OpenSSL 3.5 or newer for `X25519MLKEM768` and ML-DSA |
| Kernel signing | Module signing and MOK are classical | Decide after checking the selected kernel tree's Kconfig |
| Image and boot signing | MOK and minisign, both classical | Decision memo only |

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-PQ1 | **SSH hybrid key exchange in VyOS.** Status: implemented by vyos-1x patch 066 (PQ names in `service ssh key-exchange`, warning on a list without a hybrid); on `2026.12.07-1006-frontier` the default list puts `mlkem768x25519-sha256` first and a list without a hybrid commits with the warning; a configured list with a hybrid against an external OpenSSH 10.x client is still to check. `vyos-1x` patch adding `sntrup761x25519-sha512@openssh.com` to the `service ssh key-exchange` list and validating that any configured list keeps one hybrid entry; apply `git apply --3way --check` against the pinned `vyos-1x`. | Default and configured lists negotiate a hybrid against a current OpenSSH client (`ssh -vv` shows the KEX); a list without a hybrid is rejected or warned | C1, N5 |
| T-FR-PQ2 | **IPsec hybrid key exchange.** Status: vyos-1x patch 067 adds `additional-key-exchange` (rendered as `ke1_mlkem*`) to IKE and ESP groups, and strongSwan `6.1.0-2+vyos0` ships the `ml` plugin. On `2026.12.07-1006-frontier` an IKEv2 VTI peer with `dh-group 31` + `additional-key-exchange mlkem768` against dell2 (strongSwan 6.1.0 `openssl` plugin, OpenSSL 3.6.5) negotiated `CURVE_25519/KE1_ML_KEM_768` on the IKE SA, on a forced IKE rekey and on the rekeyed child SA (the IKE_AUTH child carries no KE by design), and carried 786/649 Mbit/s. Open: non-strongSwan peer, reduced-MTU IKE_INTERMEDIATE fragmentation, handshake and rekey cost, CAAM interaction, DMVPN. `vyos-1x` patch adding additional-key-exchange nodes (`ke1` to `ke7`) to IKE and ESP groups and rendering them in `swanctl.conf`; keep stand-alone groups 33/34/35 working. Measure IKE_INTERMEDIATE fragmentation across a 1500 and a reduced-MTU path, handshake time and rekey CPU on the A72 cores, and confirm ML-KEM does not interact with CAAM offload. Interoperate with a second strongSwan 6.x peer and a non-strongSwan peer. | Tunnel establishes and rekeys with `x25519` plus ML-KEM-768; fallback to classical only when explicitly configured; handshake cost recorded; VyOS IPsec and DMVPN smoke tests unchanged | N2 |
| T-FR-PQ3 | **WireGuard pre-shared key policy.** Status: **CLI/policy & host tests landed (`69385d57`).** Added `data/vyos-1x-082-wireguard-psk-policy.patch` (`require-preshared-key` + commit-time warning/enforcement), `specs/wireguard-pq-psk.md`, and `tests/wireguard_psk_policy.py` (wired into `bin/ci-lead-regression-gate.sh`). Open: board WGFP drift and soak gate with a PSK-keyed peer. | Peer with PSK passes the WGFP drift and soak gates; peer without PSK produces the declared warning | K4 for the WGFP check |
| T-FR-PQ4 | **OpenSSH with ML-KEM.** Status: `bin/ci-build-openssh.sh` (OpenSSH 10.6p2 on bookworm), vyos-1x patch 066 and the ISO gates are in `2026.12.07-0628-frontier`; on the board `sshd -T` lists `mlkem768x25519-sha256` first and the board's own client negotiates it (an OpenSSH 9.2 client gets `sntrup761x25519-sha512`). On `2026.12.07-1006-frontier`, service ssh key-exchange with no hybrid commits with the 066 warning. SFTP and certificate smoke tests pending. Package OpenSSH 9.9 or newer (10.x preferred, where the ML-KEM hybrid is the default) as a CI package build modelled on `bin/ci-build-strongswan.sh`, with a hard gate that the built `ssh -Q kex` lists `mlkem768x25519-sha256`. Check the VyOS `ssh` handler, PAM and `sshd_config` rendering against the new version. | Package installs in the ISO; negotiated KEX is `mlkem768x25519-sha256`; login, SFTP and certificate smoke tests pass | C1 |
| T-FR-PQ5 | **OpenSSL 3.5 or newer.** Evaluate a backport of OpenSSL 3.5 LTS onto Debian 12 against the `+vyos1` delta and every libssl consumer (Python `ssl`, nginx, curl, strongSwan, OpenSSH, FRR, vyos-http-api). If dependency churn is high, defer to the Debian 13 spike and record the blockers. Do not move to OpenSSL 4.x independently. | Either a package set that builds and passes TLS and API smoke tests with `X25519MLKEM768` negotiated, or a memo naming blocking packages | C1, B1 |
| T-FR-PQ6 | **Kernel signature and Kconfig audit.** Status: **done** for Linux 6.18 and 7.4-rc6 in `specs/pq6-kernel-signing-kconfig-audit.md` (`69385d57`). Repeat on future kernel series. | Memo per kernel series listing present symbols and the decision; no silent config drop | K1 |
| T-FR-PQ7 | **Signing and boot-chain roadmap.** Status: **done** in `specs/pq7-boot-chain-signing-roadmap.md` (`69385d57`). No boot-chain change without operator approval. | Go/no-go memo; no change to the board boot chain without operator approval | PQ6 |
| T-FR-PQ8 | **Crypto inventory and enforcement.** Status: **implemented & host-tested (`69385d57`).** `bin/ci_crypto_inventory.py` is wired into `bin/ci-verify-iso-manifest.py` to record `crypto_inventory` in release manifests and enforce PQ defaults (`tests/test_crypto_inventory.py` in `bin/ci-lead-regression-gate.sh`). | Check fails when a default drops its hybrid; manifest names versions of OpenSSH, OpenSSL, strongSwan and the `ml` plugin | PQ1, PQ2 |

Sequencing: PQ1 to PQ3 are `vyos-1x` or documentation changes that work on
Debian 12 and carry over to Debian 13, so they go first. PQ4 and PQ5 are
package backports that B1 may make unnecessary; run B1 before committing to
a large OpenSSL backport. PQ6 and PQ7 follow the kernel ladder. Nothing here
changes the dataplane, so no silicon gate applies, but board verification of
any IPsec or WireGuard change names the interface used and keeps eth0 out of
the experiment.

#### Workstream P: additional hardware backends

All systems below are **candidates, not supported platforms**. No board time
or compatibility claim is implied; each requires hardware access and a
backend-specific qualification record.

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-P1 | **Separate board support from Frontier core.** Status: **plan landed** in `specs/frontier-board-layering-plan.md` (`3003db3e`); repo refactoring open. Identify board DTB, boot chain, SerDes/PHY, fan/thermal and kernel fragments; keep those in a board-specific layer while kernel/package/CLI/GUI/CI work stays common. | LS1046A build still passes; a second board can select its own support layer without copying the core | none |
| T-FR-P2 | **Backend capability contract.** Status: **schema landed** in `specs/frontier-backend-capability-schema.md` (`3003db3e`); implementation open. Document per-platform support, active/idle/unsupported states, fallback reasons, counters and ownership boundaries. Start with upstream `nf_flowtable`, XDP/AF_XDP and switchdev where available; add an out-of-tree backend only where required by silicon. | One backend-independent capability schema and fallback contract; FDO remains behaviorally unchanged | P1 |
| T-FR-P3 | **Qualify a candidate platform.** First investigate Banana Pi BPI-R4/MediaTek MT7988A PPE; then SolidRun ClearFog CX LX2K/NXP LX2160A DPAA2; and x86-64/Intel E810 AF_XDP/DPDK. Confirm actual kernel drivers, build support and hardware ownership before selecting a first port. | Named board, available hardware, buildable image and board-specific boot/network/offload gates before any support claim | P1, P2 |

#### Workstream U: VyView read-only GUI

VyView is the integrated, read-only view for Frontier features. Configuration
remains in the VyOS CLI/API; it must not expose configuration changes,
firmware install, reboot, reset or save operations. Every feature release
includes the relevant operational view or explicitly reports that the feature
is unsupported on that board.

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-U1 | **Read-only architecture and data contract.** Use documented read paths (YNL, op-mode/HTTP API allowlist, FRR, swanctl, tc and existing telemetry); redact secrets; do not create a second control plane or use production debugfs as a control surface. | Threat model, data-source map and read-only tests; attempts to invoke write operations are rejected | none |
| T-FR-U2 | **Frontier overview and feature panels.** Show per-port dataplane (kernel/FDO/VPP), supported-but-idle vs unsupported, hardware-hit/fallback reasons, route/BGP state, IPsec SA/rekey status, QoS drops, package/kernel versions and health. Never claim a hardware hit from configuration alone. | Values match CLI/YNL/FRR/swanctl and counters on the same image; unsupported and stale data are visibly distinguished | U1 |
| T-FR-U3 | **Feature ships with its view.** Add a VyView status panel and data-source test to each new Frontier feature's acceptance checklist; avoid exposing secrets or mutating controls. | Feature acceptance includes its operational view or a documented unsupported state | U1, U2 |

#### Workstream Q: qualification and rollback

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-Q1 | **Tiered gates.** CI on every change: build, replay and host tests. Board per ladder step: S0 boot/links, `fdo-check`, quick offload matrix and debug-flavor boot. Weekly on newest qualified image: 24 h mixed soak, cold/warm cycles, upgrade and rollback to last passing snapshot. | Per-image record has SHA256, boot type and tier results (§6) | C1, C6 |
| T-FR-Q2 | **Paired performance between Frontier snapshots.** Same DUT, rig and boot type; declare loss criterion and regression threshold from baseline variance first; keep raw data; separate single-stream and multistream WireGuard. | Scorecard has deltas per cell; regression has an owner; no figure without criterion | C6, K4 |
| T-FR-Q3 | **Re-test known defects on new kernels.** Reproduce SGMII link loss, WGFP spread+P6 wedge and IPv6 frag-ID issue, and confirm the `F-338` IPsec wedge fix still applies (the `qm_set_memory()` clean must survive the rebase); preserve serial/counter captures. | Each is marked reproduced, not reproduced in N runs, or not run, with evidence; negative result is not misreported as closure | K3, K4 |
| T-FR-Q4 | **Qualified snapshot and rollback gate.** Publish a snapshot only after the Frontier exit criteria above pass; retain its signed manifest and a named previous qualified rollback image. No component is promoted between channels because there is one channel. | Qualification record per published image; rollback target remains available and identifiable | Q1–Q3 |

The candidate-version table and static porting findings are in §1.4. Work on
these rows is Frontier work, not an optional parallel channel.

### 4.11 Frontier quality, completeness and evidence gates

The quality gates below apply to every published Frontier snapshot. They are
the release-engineering floor, not a separate stable line or a promise to
match the vendor image. Board runs belong to the coordinating session and the
operator (§6).

- **Completeness:** every shipped VyOS CLI handler has its backend in the
  image, or has an explicit compiled-feasibility disposition; required-package
  and post-ISO manifest gates fail incomplete builds.
- **Qualification:** `vyos-1x` tests, pinned inputs, SGMII `#53`,
  upgrade/rollback, S0/S1/S2 transitions and the 24 h soak pass on the exact
  image hash before a publish claim.
- **Evidence:** every public performance or capability claim traces to its
  image, run, metric and stated loss criterion. Reference-board comparisons
  are measurements, not release objectives.
- **VPP:** P5–P7 are qualified on the current VPP package; the spec and plan
  agree with measurements.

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
    F2["F2: Claim hygiene"] --> M1["Frontier quality gates"]
    B6 --> M1
    B7["B7: Provenance"] --> M1
    D4["D4: Close wedges"] --> C["C1-C3: Vendor scope, IPsec G9, remaining §1.2"]
    M1 --> F1["F1: Optional reference benchmark vs we-are-mono/vyos"]
    C --> F1
    G2["G2: Scale & QoS evidence"] --> F1
    F1 --> M2["Reference evidence"]
    E["E1-E3: VPP AF_XDP P5-P7"] --> M3["VPP qualification"]
```

#### Workstream A: stock-VyOS completeness

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-A1 | **Jool (NAT64/SIIT).** **CI/build IMPLEMENTED & locally built+signed+verified on `6.18.65-1-vyos`** (`bin/ci-build-oot-kmods.sh`, unstripped in `bin/ci-setup-vyos1x.sh`, cached/required in `bin/ci-build-packages.sh`, `bin/ci-pick-packages.sh`, `--custom-package jool` in `bin/ci-build-iso.sh`). **Board gate PASSED** on `2026.12.08-1039-frontier` (DUT1, warm): `set nat64 source rule 100` (prefix `64:ff9b::/96`, pool `10.99.2.185` ports `61000-61999`) commits and loads `jool` (netfilter instance); ICMP, TCP and UDP from dell1 (`fd99:1::112`) to `64:ff9b::a63:271` reach dell2 as `10.99.2.185` (TCP sport `61553`); `fdo-check` 0 FAIL, no kernel errors | Board: `modprobe jool` loads, `set nat64` commits, v6→v4 TCP/UDP/ICMP translate; on an engaged port NAT64 stays in SW with no bad HW record and clean `fdo-check` | none |
| T-OA-A2 | **RTSP helper.** **CI/build IMPLEMENTED & locally built+signed+verified on `6.18.65-1-vyos`** (`bin/ci-build-oot-kmods.sh`, unstripped in `bin/ci-setup-vyos1x.sh`, `--custom-package nat-rtsp`). **Board gate PASSED** on `2026.12.08-1039-frontier` (DUT1, warm): with `system conntrack modules rtsp` and a masquerade out of eth4, a SETUP from dell1 got `helper=rtsp` on the control connection, expectations for UDP `40000`/`40001` on the NAT address, and dell2 media sent to `10.99.2.185:40000` reached dell1. The connection stayed unoffloaded with the firewall offload rule active. **Port-554 decision: no exclusion needed** (`nft_flow_offload_eval()` skips any conntrack with a helper extension, and VyOS attaches `rtsp_tcp` at `tcp dport 554` in `VYOS_CT_HELPER`; without the module there is no helper to protect) | Board: helper binds on RTSP SETUP and negotiated media works through NAT; port-554 decision proven on an engaged port | none |
| T-OA-A3 | **NetFlow (`ipt_NETFLOW`).** **Gate 0 PASSED & CI/build + commit-time warning IMPLEMENTED:** `ipt_NETFLOW.ko` + `libip*t_NETFLOW.so` built, signed and SKID/serial-verified against `6.18.65-1-vyos` (`bin/ci-build-oot-kmods.sh`, `--custom-package vyos-ipt-netflow`); commit-time offload-bypass warning added (`vyos-1x-064-netflow-offload-warning.patch`, `fdo_inspection_guard.py`, host-tested). **Board gate PASSED** on `2026.12.08-1039-frontier` (DUT1, warm): `set system flow-accounting netflow` (v9, server dell2:2055, interface eth3) printed the offload-bypass warning for eth3, loaded `ipt_NETFLOW` (`-A PREROUTING -i eth3 -j NETFLOW`), counted the 20 test pings and dell2 received v9 exports from `10.99.2.185` | Board: `set system flow-accounting netflow` commits, `ipt_NETFLOW` loads, collector receives SW flows, and commit-time warning fires on an engaged port | none |
| T-OA-A4 | **Derive required backends from handlers.** **IMPLEMENTED & host-tested:** `bin/ci-verify-iso-manifest.py` statically AST-scans shipped `usr/libexec/vyos/conf_mode/*.py` for `check_kmod`/`verify_kmod`/`load_kmod` and verifies every non-excluded module exists in the ISO (`tests/test_milestone1_gates.py`) | CI report; deliberately stripped dependency fails build naming handler & kmod | none |
| T-OA-A5 | **Upstream CLI smoketests on the exact ISO.** Qualification schema and expected-failure validator implemented in `bin/qualify-iso.py`. A first run on `2026.12.08-1039-frontier` (DUT1) failed mostly because of the bench configuration and led to fixes `e5d56ef5`, `affab376`, `628dae1f`, `81ef37f9` and `bfbe4ad9`. `bin/testrig-smoketest.sh` now runs the tests on a plain router configuration, repeats a failed file once and restores the configuration. **Full run in progress** on `2026.12.10-0229-frontier` (DUT2, 112 files). Expected failures on this hardware: `test_interfaces_ethernet.py` (RFS, ring buffer) and `test_load-balancing_haproxy.py` (IPv6 address on a port without a cable) | Pass/fail list published with the snapshot; no unreviewed failure | A1–A3, B6 |

#### Workstream B: image contract and CI

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-B1 | **Required-package gate.** **IMPLEMENTED & negative-tested:** `accel-ppp-ng` and `jool`/`nat-rtsp`/`vyos-ipt-netflow` build/cache failures are fatal in `bin/ci-build-packages.sh`, and `bin/ci-check-required-packages.sh` (wired into `bin/ci-pick-packages.sh`) fails naming any missing or corrupt `.deb` (`tests/test_milestone1_gates.py`) | Negative test passing for all 7 required `.deb`s; verified in the published snapshot and the candidate | A1–A3 |
| T-OA-B2 | **Post-ISO manifest assertion.** **IMPLEMENTED & host-tested:** `bin/ci-verify-iso-manifest.py` runs inside `bin/ci-build-iso.sh` before artifact move/publish, asserting installed packages/modules/handlers and emitting `.packages.txt`, `.modules.txt`, `.dpkg-status`, and `.release-manifest.json` (`auto-build.yml` uploads & publishes all) | Deliberately incomplete ISO fails before publication; manifest attached to snapshot | A4, B1 |
| T-OA-B3 | **Restore upstream `vyos-1x` unit tests.** **IMPLEMENTED in `bin/ci-setup-vyos1x.sh`:** replaced `true` stub with `unshare --net bash -ec "ip link set lo up && PYTHONPATH=python/ python3 -m nose2 -v"` so port-8080 probes run in an isolated netns. **CI gate PASSED:** 432 tests ran in the build of `2026.12.10-0229-frontier` | Tests execute in CI and gate publication; a failing test aborts packaging | none |
| T-OA-B4 | **Pin inputs and record them.** **IMPLEMENTED:** `VYOS_BUILD_COMMIT=22325421cc64772cae9f358593874641d4bffcf2` pinned in `versions.lock` and consumed by both `build_iso` and `publish` in `.github/workflows/auto-build.yml`; resolved revisions recorded in `.release-manifest.json` | Two builds from the same inputs produce the same package manifest | none |
| T-OA-B5 | **Upstream `vyos-1x` refresh cadence.** **REBASED (`908f67c4` → `f307bdf3`, +175 commits to `rolling` HEAD):** retired superseded patches `015` (T9638 `lscpu --json`) and `060` (T9635 native `kdump` auto default); shifted FDO interface migrations to `36-to-37`/`37-to-38` behind upstream T6513 (`35-to-36`, run idempotently in `37-to-38`); refreshed `010`, `031` (fixed `test_configd_inspect` `Config()` in `verify`), `059`, and `system_hardware_fan.py`; updated `Makefile` pylint CLI disable override for Trixie pylint 3.x. Base commit and `base_age_days` recorded automatically in `.release-manifest.json`; pinned + rolling checks active in `patch-rot-check.yml`. **CI + B6 board gate open.** | A refresh passes patch roundtrip, host gates and B6; base age recorded at each release | B3, B4 |
| T-OA-B6 | **Exact-image qualification.** **Tooling IMPLEMENTED & host-tested (`bin/qualify-iso.py`):** generates SHA256-bound qualification templates and enforces cold-boot + PASS across `fdo-check`, `offload-quick`, A5, D1–D3 and G1. **Board gate in progress** on `2026.12.10-0229-frontier` | One record per published snapshot: image SHA256, rig, boot type and results (§6) | A5, D1–D3, G1 |
| T-OA-B7 | **Provenance.** **IMPLEMENTED & host-tested:** `bin/ci-build-iso.sh` emits `.iso.sha256` and minisign-signed `.release-manifest.json.minisig`, `auto-build.yml` publishes them, and `README.md` publishes key ID `982AD6F93125C828`, public key, and clean-machine verification commands | Clean machine verifies an ISO using only `README.md` | none |
| T-OA-B8 | **Fix stale harness test.** **CLOSED:** updated `test_runner_uses_flattened_paths_and_collects_by_default` in `tests/_harness_tests.py` to expect `-B` and `PYTHONDONTWRITEBYTECODE=1` emitted by `tests/run_test.py` | Host harness passes (`pytest -p pytester -q --noconftest tests/_harness_tests.py`) | none |
| T-OA-B9 | **strongSwan `6.1.0` security bump & weekly advisory patch-rot radar.** **IMPLEMENTED & locally built (`6.1.0-2+vyos0`):** `bin/ci-build-strongswan.sh` builds pinned `debian/6.1.0-2` (`1dd7e0f9c3e2`) + rebased VyOS DMVPN/VICI/ML-KEM patches (`data/strongswan-patches/0001..0005`) + `python3-vici`, enforced as `>= 6.1.0-` in `bin/ci-check-required-packages.sh` and `bin/ci-verify-iso-manifest.py`, with IKEv1 disabled by default and `vyos-1x-065-strongswan-610-ikev1-warning.patch` updating `vpn_ipsec.py` warnings (`plans/STRONGSWAN-6.0.7-CVE-AUDIT.md`); weekly advisory watch-list radar + fixup gate added to `.github/workflows/patch-rot-check.yml`. **Board gate passed except DMVPN:** IKEv2/VTI with hybrid `x25519`+ML-KEM-768 on IKE and on rekeyed ESP SAs, and the 065 IKEv1 warning, verified on `2026.12.07-1006-frontier` against dell2 (strongSwan 6.1.0, OpenSSL 3.6.5); `systemctl --failed` is empty (`strongswan-starter` dropped, `b1a5fe7f`) | Next CI ISO ships `strongswan 6.1.0-2+vyos0` (enforced by B1/B2) and passes IPsec IKEv2 + IKEv1-warning check on DUT1 | none |

#### Workstream C: offload scope

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-C1 | **Vendor-reference capability map.** Map vendor NXP ASK `mono-1.7.2` capabilities (`docs/flowtable/README.md` and per-feature docs) to §1.2 or an evidenced non-goal (transit ESP, GRE, IPIP, 6in4, stacked VLAN, multicast limits, PPPoE session bridging/relay, fragment flows), with the vendor datapath and the kernel owner of each. This scopes the §3.3 parity program; a row closes by implementation or by an evidenced no-go. | Mapping and evidence in `FDO-VENDOR-PARITY.md`; every §1.2 row has a vendor datapath and kernel owner, or a no-go | none |
| T-OA-C2 | **IPsec fast path (G9): FMan→SEC→FMan.** **CLOSED** on both `rolling` (`e321ff57`, `6.18.68-1-vyos`) and `trixie` (`50a6a53e`, `7.4.0-rc7-1-vyos`). Cold-DUT2 W1-1..W1-7 gates passed (39/39 tests + paired 4.14–4.16 Gbit/s at 3.2–3.4 % CPU vs 0.84–0.85 Gbit/s SW at 45–63 % CPU); `fdo.ipsec=1` and `fdo.ipsec_steer=1` default on. Post-parity: VTI steering and RFC 9611 per-CPU SAs | Each step passes on a cold boot before the next starts; paired throughput and CPU load; strongSwan negotiates `hw_offload` | D4 |
| T-OA-C3 | **Vendor feature parity.** Execute the §3.3 waves through the §4.6.5 acceptance contract. Open gaps do not block Frontier qualification. | Each §1.2 row passes §4.6.5 or is closed with an evidenced no-go | C1 |

#### Workstream D: reliability and lifecycle

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-D1 | **SGMII link loss (GitHub `#53`).** 1G RJ45 ports (`eth0`–`eth2`) lost link after warm reboot / 16–24 h uptime. The fix `08eda472` (RX/TX lane reset, link-stuck watchdog, `fsl,lane-macs`) is in the published snapshot; its long-run check is open. **Reboot cycles PASSED** on `2026.12.08-1039-frontier` with `bin/testrig-reboot-links.sh` (N=20 declared first): 20 warm and 20 cold boots, eth0 up at 1G and eth3/eth4 at 10G every time, SerDes `link_resets=0` on every lane, no kernel errors besides the known OH-port `fman_port_probe` message. eth1/eth2 have no cable on DUT1, so the other two SGMII ports are unverified. **`#54` verified** on `2026.12.10-0134-frontier` (DUT2, cold boot): with the far end's link off, eth3 shows no carrier, and it returns with the far end, with 0 lane resets. **Running:** the 48 h soak with a warm reboot at half time on `2026.12.10-0229-frontier`, which has PR `#55` (XFI lanes watched, flap-storm reset, patch 4005 removed, GitHub `#54`); DUT1, cold boot, started 2026-12-10 04:33 UTC, `bin/testrig-mixed-soak.sh`. **Gate before `main`:** 4005 was added for a copper ASF-10G-T module that showed no link without it; a tester with that module must confirm link on pre-release `2026.12.10-0229-frontier` (delete the pre-release and its tag afterwards). A fallback limited to copper modules is prepared and compiled, not board-tested; it is used only if the module shows no link | N cold + N warm reboot cycles (N declared first, min 20) on all 5 ports with link up every time, plus `>=48 h` soak including a warm reboot; record boot type, image SHA and watchdog counters | none |
| T-OA-D2 | **Upgrade, rollback and installed-eMMC acceptance.** Fresh USB install to eMMC, upgrade via `add system image`, rollback to previous qualified Frontier snapshot; config, `/config/interface-mapping.json`, offload config and `fdo-check` survive each boot (operator installs images, §6). **Upgrade and rollback PASSED** on `2026.12.08-1039-frontier`: `add system image` from `2026.12.07-2030-frontier`, then default-boot back to 2030 and forward to 1039 (warm reboots); the 85 config commands are identical on both images, `/config/interface-mapping.json` is unchanged, 16 offload lines kept, `fdo-check` 0 FAIL and eth0/eth3/eth4 up on every boot. Remaining: the fresh USB install to eMMC (operator) | Pass on the exact image | none |
| T-OA-D3 | **Dataplane state transitions under traffic.** Exercise `S0→S1→S0` and `S1→S0→S2→S0→S1` under traffic with per-interface mutex; validator keeps rejecting FDO+VPP on one port (repeat S2 leg after E3) | 100-cycle loop, byte-exact `pcd-snapshot diff` at S0, MURAM/FQ/BMan flat, 0 kernel errors. **S0↔S1 PASSED** on `2026.12.08-1039-frontier` with `bin/testrig-dataplane-cycle.sh`: 100 cycles on eth3 under 2 Gbit/s iperf3, `pcd-snapshot diff` byte-clean at every S0, MURAM exact at both ends (S1 59020, S0 50199), FE ehash hits in every S1, eth3 bpool 1923-4051 with no trend, 0 new kernel errors. **S1→S0→S2→S0→S1 PASSED** on `2026.12.09-2155-frontier` (DUT2, cold boot, `VPP=1`): 100 cycles, 0 failures, MURAM exact, FDO+VPP on one port refused in both directions, 18 of 1000 pings through VPP lost. `nf_flow_table_offload: alloc failed err=-12` appears while VPP owns the port or just after the hand-back; the flow stays in software and memory is flat. **Repeated on `2026.12.10-0229-frontier`** (DUT2, cold boot), which adds patches 4028 and 4029 and PR `#55`: 99 cycles passed, MURAM exact, 20 of 1000 pings through VPP lost, no new kernel errors, `fdo-check` 0 FAIL at the end. Cycle 55 was reported as failed (`no-hw-hits`), but it was a wrong reading: a route change replaced both flows between the two counter readings and they were back in hardware 1 ms later. The script now samples again (`418a1cf9`) | none |
| T-OA-D4 | **Frontier safety blockers.** IPsec DPAA wedge **CLOSED** by `F-338`: `qm_set_memory()` zeroed QMan FQD/PFDR memory through a cacheable mapping without a cache clean on arm64 (upstream regression `97777078d695`), and write-backs after `INIT_PFDR` erased PFDR free-list nodes; on `2026.12.07-0628-frontier` plain, NAT-T, IPv6 and un-clamped fragmented ESP each wedged 0/10 cold-boot cycles (30/30 unpaced runs) with 0 zeroed nodes per boot, against 5/10 for plain ESP before. Keep the `qm_set_memory()` clean across kernel rebases (T-FR-Q3); close WGFP spread+P6 1-in-57 FMan wedge (§5) before default-on spread | Each §5 row closed, or affected feature stays default-off and outside claims | none |
| T-OA-D5 | **Qualified-snapshot soak.** **Running** on `2026.12.10-0229-frontier` as part of the D1 soak (48 h, DUT1, cold boot). Mixed-profile soak (routed v4/v6, NAT, VLAN, PPPoE, WireGuard, bridge) `>=24 h` on a Frontier candidate with periodic `fdo-check` | 0 kernel errors, MURAM/BMan drift flat, no link loss | D1 |

#### Workstream E: VPP / AF_XDP qualification

P2–P4 passed on VPP 25.10. On VPP 26.10 these are new qualification
gates, not inherited results (`VPP-AFXDP-ZC-FULLSPEED.md`, T-FR-V3).

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-E1 | **P5 / T-M4-4e.** Per-NAPI batched flush (D8); single stream `>=3.0 Gbit/s` for 60 s; TRex S2 NDR | Measured on the qualified VPP 26.10 snapshot with loss criterion declared; raw data kept | T-FR-V3 |
| T-OA-E2 | **P6 multi-worker decision (D9).** Record decision; if S2 stays single-queue by construction, state it in the snapshot notes | Decision recorded with measurement | E1 |
| T-OA-E3 | **P7 / T-M4-5a/4g.** Fold into `vyos-1x-010-vpp-platform-bus.patch` and add cold-boot image gate; promote `specs/vpp-dpaa1-ls1046a-spec.md` from DRAFT. Done: `plans/VPP.md` rewritten; the 2.47 M figure removed from the public documents, because it counted VPP polls, not packets | Cold-boot image gate passes; spec and plan agree with measurements | E1, E2 |

#### Workstream F: evidence and claims

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-F1 | **Optional reference benchmark vs `we-are-mono/vyos` ISO.** Boot the published vendor ISO (SHA256 verified) and a Frontier snapshot on the same DUT/rig; run 16×6 `iperf3`, TRex NDR/PDR, 64 B flow-scaling ladder, WireGuard, PPPoE, VLAN, bridge and completeness battery. Method in `FDO-VENDOR-PARITY.md`; raw data kept, no trimming; operator installs images (§6). This is an evidence source, not a feature-parity target. | Paired results per cell under one stated loss criterion; gaps inform research but do not block Frontier qualification | A, B6, D1, G1 |
| T-OA-F2 | **Claim hygiene.** **(a), (b), (c) DONE in `README.md`** (`0.0044%` loss at `303,104` flows under `<=0.01%` criterion; best-of-5/3 selection rule + separate single-stream `1.32/3.24` vs 4-stream `4.70/4.77` WireGuard; `fdo.ko` accurately described as out-of-tree + in-kernel FMan PCD). **(d) DONE on `2026.12.10-0229-frontier`** (DUT1: the six kill switches are on, `offload_delay_ms` is 0, `max_flows` is 262144, RPS is off. `CLI-AND-TOOLS.md` was wrong about RPS and the factory delay and did not mention the 16-packet limit; corrected). **Standing rule:** (e) never cite vendor deployment-scale claims as evidence | Every public figure traces to a run with criterion and selection rule; README and plans match the exact ISO | none |
| T-OA-F3 | **Frontier evidence bundle.** **CI wiring IMPLEMENTED** in `bin/ci-build-iso.sh` and `.github/workflows/auto-build.yml` (publishes `.iso`, `.minisig`, `.sha256`, `.release-manifest.json`, `.release-manifest.json.minisig`, `.packages.txt`, `.modules.txt`, `.dpkg-status`). Attach B6 qualification record and optional F1 reference table once generated | Bundle attached to each published snapshot | B2, B6, B7, F2 |

#### Workstream G: regression and performance evidence

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-G1 | **Regression gates.** **Host gate IMPLEMENTED & PASSING (`bin/ci-lead-regression-gate.sh`):** runs `bin/test-fixups.sh`, G7 Track 0, G10 QoS CLI, SGMII CDR, auto-flowtable (`058`) & NetFlow (`064`) checks, syntax checks, `test_milestone1_gates.py`, fan and harness pytest suites. Board smoke (`fdo-check`, offload-quick 20/20 in hardware) passed on `2026.12.08-1039-frontier`. **Open:** repeat on `2026.12.10-0229-frontier` | Runs in B6 on the exact image; regression blocks publication | none |
| T-OA-G2 | **Scale and QoS evidence on candidate images.** Re-run flow-scaling ladder (`262,144` directions default vs vendor `32,768`) and QoS phases under F2 criteria | No regression vs `FDO-FLOW-SCALING-PLAN.md` and `FDO-QOS-CEETM-PLAN.md`; optional reference results included in F1 | none |

### 4.12 Two channels: rolling and trixie

Frontier publishes two channels side by side so users can compare them. `rolling` builds exactly what upstream VyOS rolling has at build time: Debian 12, its kernel (within `KERNEL_SERIES`), its package versions and vyos-1x rolling HEAD, plus board support and FDO. `main` publishes it. `trixie` builds the newest of everything: Debian 13, Linux 7.4, strongSwan, OpenSSH, squid and wireguard-tools from source. Images are `vyos-<date>-<HHMM>-rolling-arm64.iso` and `vyos-<date>-<HHMM>-trixie-arm64.iso`. A fix that applies to both goes to both branches.

Kernel: `trixie` stays on the pinned `7.4-rc6` until Linux 7.4 is released, then moves to `7.4` and its stable updates. -trixie publishes and qualifies on `7.4-rc6`; the move to 7.4 final re-runs the gates.

Publish gates for -trixie, the same as -rolling: the link-flap fix verified on a board, a 48-hour soak on the candidate image, smoketests with no failure beyond the known ones, plus TX-3 and one channel switch -rolling to -trixie to -rolling (TX-8). The other TX items are follow-ups and do not hold a publish.

| ID | Work | Done when |
|---|---|---|
| TX-1 | **Reproducible inputs.** `versions.lock` pins the kernel, vyos-build, strongSwan, OpenSSH, wireguard-tools, `FEED_PACKAGE_PINS` and optional `DEBIAN_SNAPSHOT` mirror pins (`8882adee`), enforced in `bin/ci-verify-iso-manifest.py` and propagated in `bin/ci-set-version.sh`. Open: verify two builds from one commit produce identical manifests | Two builds from one commit give the same package list |
| TX-2 | **Build host independence.** `bin/ci-bootstrap-trixie-chroot.sh` updated with `--rebuild`, `--check`, mount-safety guard, `locale-gen` and snapshot support (`8882adee`). Open: run a full from-scratch recreate + ISO build verification | A script builds that tree from scratch, and a build from the recreated tree passes |
| TX-3 | **Full VyOS smoketests.** Every file that fails on `trixie` but passes on `rolling` is fixed. Files that fail on both are tracked in §5 | Smoketest summary on the exact image, compared file by file with `rolling` |
| TX-4 | **Debian 13 defaults.** Settings and permissions that Debian 13 moved between packages (found so far: sysctl protections, `ping` capability, HAProxy reload, group IDs, login records) | `sysctl -a`, file capabilities, users and groups and enabled units match `rolling` except for listed, intended differences |
| TX-5 | **WireGuard speed.** WGFP encrypting is 4 to 7 % slower than on `rolling` (different boards). Measure both images on the same board, then find the cause | Same-board difference within run-to-run noise, or an explained and accepted difference |
| TX-6 | **Kernel 7.4 final.** Move from `7.4-rc6` to `7.4`, re-run fixups and roundtrip. Not a publish gate: -trixie publishes on `7.4-rc6`, unlabelled | `bin/test-fixups.sh` and `bin/kernel-roundtrip.sh verify` pass on 7.4 |
| TX-7 | **Silicon qualification.** The same evidence as a `rolling` release: offload-quick 20/20 in hardware, WireGuard rounds with zero unconfirmed transmits, 48-hour mixed run with a reboot, cold-boot churn, PPPoE churn, IPsec bulk test, `fdo-check` | `bin/qualify-iso.py` record complete for the exact image |
| TX-8 | **Upgrade path and channel switch.** `add system image` from the published snapshot, and between channels in both directions, keeps config, users, keys, DHCP leases, `/config` group ownership (vyos-1x 074) and the boot environment; the update check offers only newer versions (077) | Upgrade, rollback and both switch directions tested on a board |
| TX-10 | **One feed per channel.** `version.json` on `main` serves -rolling; `version-trixie.json` on `trixie`, written by the trixie publish job, serves -trixie. vyos-1x 077 maps either configured feed to the running image's train, so a channel switch also switches feeds. Implemented; verify on the first trixie publish | A -rolling install is offered only -rolling builds and a -trixie install only -trixie builds |
| TX-9 | **Clean-up.** Stale 6.18 defaults/fixtures updated to 7.4 in `kernel/common/scripts/{common,fetch-kernel}.sh`, `bin/canonical-bootstrap.sh`, and `tests/test_milestone1_gates.py` (`8882adee`). Open: remaining agent files, specs and scripts assuming Debian 12 or Linux 6.18 | `rg` for `bookworm`, `deb12` and `6.18` outside the archive finds only intended history |

### 4.13 Beyond-parity differentiators and silicon-headroom program

Features that exist in **neither upstream `vyos-1x` nor NXP ASK (`we-are-mono/ASK`)** today, grounded in LS1046A FMan silicon records, `moshevds/fman-emulator`, and cross-checks against `SinceVIC20/opnsense-src`. None of these rows blocks current Frontier qualification (§4.11) or Wave 3 vendor-parity closure (§3.3). Every silicon-facing row follows §3.1.1 and §6 (qdrant gate, failing check first, one variable per cold-boot run on DUT1/DUT2, never `eth0`, forward + inverse teardown verified byte-exact).

```mermaid
flowchart TD
    X1["X1: fman-emulator CI harness"] --> X8["X8: Soft-parser CoPP + chained policers"]
    X1 --> X14["X14: Soft-parser VXLAN/Geneve/SRv6/WG steering"]
    X1 --> X16["X16: Bounded IRAM extensions (opt-in)"]
    X2["X2: NATPT 0x51/0x52 1-flow probe"] --> X2B["X2b: Jool HW NAT64/464XLAT (conditional)"]
    X3["X3: nft ingress flags offload DDoS drop"] --> X8
    X4["X4: Vendor-neutral system acceleration + schema v1"] --> X5["X5: Unified HW dropmon + silicon observability"]
    X6["X6: 10G RX FIFO/tasks/DMAs + PHY/eMMC/SFP audit"] --> X7["X7: Slow-path L4CV + KeyGen skb->hash"]
    W35["W3-5: REPLICATE_PKT multicast"] --> X9["X9: Per-flow wire-speed mirror / tap"]
    K2["T-FR-K2: Linux 7.4 netns cleanup"] --> X10["X10: Multi-VRF HW flow offload"]
    K2 --> X13["X13: MOBIKE XFRM_MSG_MIGRATE_STATE"]
    W31["W3-1: DSCP->PCP"] --> X11["X11: Per-flow 0x05 police + DSCP remark"]
```

#### Tier 1: Quick wins, zero-microcode probes and board headroom

| ID | Work and execution details | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-X1 | **Pre-silicon FMan CI harness (`fman-emulator`).** Clarify OSS licence with `moshevds/fman-emulator` before CI/vendoring. Add host CI suite (`tests/fman_emu_ci.py` in `patch-rot-check.yml`) using `Ls1046a("mono-gateway-dk")` / `Fman(profile="mono-gateway-dk")` to replay Frontier's 50-byte GEC/EKFC KeyGen schemes (`F-259`), soft-parser arena bytecode (`F-266`, 6in4/4in6, CoPP), and FMPL policer profiles with `scramble=True` and `slice=(lo, hi)` concurrency interleaving. Treat emulator output as a pre-silicon filter; cold-boot DUT gates remain authoritative. | Host CI passes; intentional bad GEC, keysize or soft-parser mutation fails the suite by name | Licence check |
| T-FR-X2 | **Hardware NAT64 / 464XLAT (`NATPT_4to6` `0x51` / `NATPT_6to4` `0x52` + Jool).** Phase A (probe): run qdrant gate on microcode `210.10.1` `0x51`/`0x52` (w10408 class region); cold-boot DUT1 and insert one IPv6→IPv4 and one IPv4→IPv6 record via debugfs `fe_flow`; capture wire frames on dell1/dell2 to verify header conversion, L3/L4 checksums and counters. Close as evidenced no-go if `0x51`/`0x52` are stubbed. Phase B (conditional): hook Jool's session table into `fdo.ko` with full route/neighbour/session revocation so IPv6-only networks get wire-speed NAT64/464XLAT. | Phase A: cold-boot wire-capture go/no-go memo. Phase B: bidirectional NAT64/464XLAT HW hit + revocation + clean `fdo-check` | T-OA-A1 |
| T-FR-X3 | **`nft ingress flags offload` static DDoS blackhole.** Complete `plans/CC-ACL-OFFLOAD-PLAN.md` items 4–5 on top of the HW-verified `tc-flower` EXIT-terminal drop path (`0196`–`0200`, `F-252`, `F-259`). Verify `nft` netdev-hook `ingress` chain `flags offload` exact-5-tuple `drop` rules lower without extra driver shims; test shared-table precedence (active flow record vs static drop record), engage/disengage, and fail-closed `-EOPNOTSUPP` on CIDR/prefix masks. | Cold-boot DUT1: matched tuple 0/50 delivered, mismatched 50/50, `nft delete rule` restores delivery, MURAM flat | None |
| T-FR-X4 | **Vendor-neutral `system acceleration` CLI and capability schema (`T-FR-P2`).** Generalize upstream VyOS's Intel-QAT-only `system acceleration` / `show acceleration` (`vyos-1x`) onto `specs/frontier-backend-capability-schema.md` (v1 JSON). Unify FDO/DPAA1 (`fdo` YNL), CAAM/SEC (`/proc/crypto` + `xfrm` HW SA stats), VPP AF_XDP/DPDK, and future MT7988A PPE / DPAA2 under one CLI, JSON API, Prometheus exporter and VyView overview panel (`T-FR-U2`). | `show acceleration --json` validates against schema v1 on DUT1/DUT2; counters match YNL, `swanctl` and VPP API | T-FR-P2, T-FR-U1 |
| T-FR-X5 | **Unified hardware drop-monitor and silicon observability.** Enable `devlink-trap` hardware drop telemetry and flip `dropmon { hw=on }` in `hsflowd.conf.j2` (upstream hardcodes `hw=off`); fold FDO YNL `fallback_reasons`, RFC 7011 silicon IPFIX, CEETM WRED drops, CAAM SA error counters, and SFP DOM / SerDes lane health (`sfp-check`) into one Prometheus + VyView pipeline; implement `monoledd` load-driven RGBW LED daemon (`plans/LED-DAEMON.md`). | Live DUT1 check: HW drop reasons, IPFIX, CEETM drops and SFP DOM visible in CLI + VyView with zero dataplane regression | T-FR-X4, T-FR-U2 |
| T-FR-X6 | **LS1046A board & FMan RX resource hardening (`SinceVIC20/opnsense-src` cross-checks).** Execute one variable per cold-boot A/B run on DUT1: (1) audit 10G RX FIFO (48 KB → up to 72 KB), FMan tasks (`14 → 28`) and open DMAs (`8 → 16`, ref `908880e9210`/`57ba486c7e8`) against the 384 KiB MURAM budget (preserving the 64 KiB PCD arena) to close the A6 bidirectional RX FIFO loss residual (§5); (2) test disabling GPY115C copper EEE advertisement (`c82a05cd9e2`) and negotiated vs forced 1000baseT (`1ca25e63c73`) on `eth0`–`eth2`; (3) audit Linux `sdhci-esdhc` eMMC HS200 clock/retry handling (`c5619b68d73`); (4) verify `phylink` 1G SFP SGMII/1000BASE-X auto-selection (`72fcc11576d`). | Per-item cold-boot A/B record; keep only changes with measured gain, flat MURAM/BMan and zero new kernel errors | None |

#### Tier 2: High-impact silicon and kernel differentiators (zero microcode edits)

| ID | Work and execution details | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-X7 | **Slow-path hardware offload reuse (`L4CV` checksum + KeyGen symmetric `skb->hash`).** In mainline `dpaa_eth.c` RX path, set `skb->ip_summed = CHECKSUM_UNNECESSARY` strictly when FMan parser FD status confirms L4 checksum validation (`L4CV`, ref `SinceVIC20` `134bb243fef`), and feed KeyGen's symmetric hash into `skb_set_hash(..., PKT_HASH_TYPE_L4)` so *non-offloaded* software flows (CAKE, Suricata, VRF, tunnels, local traffic) skip CPU L4 checksum and spread evenly across all 4 A72 cores. Audit small-frame BMan buffer pinning (`62bec0c8162`) under socket-heavy loads. | Cold-boot A/B CPU & throughput gain on SW-forwarded/local traffic; malformed-L4-checksum negative test must NOT set `CHECKSUM_UNNECESSARY` | T-FR-X6 |
| T-FR-X8 | **Soft-parser Control-Plane Policing (CoPP) and chained FMPL policers.** Using the owned 1,984 B soft-parser arena (`T-M6-SP1`, `F-266` PEN-cycle loader), classify router-bound control traffic (BGP/179, OSPF/89, BFD/3784, IKE/500+4500, SSH/22, ND/ARP) into priority CPU FQs, drop malformed headers before Arm, and chain per-protocol → aggregate FMPL profiles (up to 64 steps via `GNIA`/`YNIA`/`RNIA`). Expose VyOS `firewall` / CoPP CLI. Never flood-test policers on `eth0`. | Cold-boot DUT1: BGP/SSH/BFD remain lossless under bounded non-control saturation; clean teardown matches S0 `pcd-snapshot diff` | T-M6-SP1, T-FR-X1 |
| T-FR-X9 | **On-demand per-flow wire-speed mirroring / live tap (`REPLICATE_PKT` `0x02`).** Reuse the Wave 3 `W3-5` `REPLICATE_PKT` DDR listener chain to attach/detach a second capture listener (CPU capture FQ or mirror port) to one active offloaded ehash flow atomically with `FMFP_EXTC` INV0 SYNC. Expose `monitor traffic offload flow <id> [to-interface <ethN>]`. | Cold-boot DUT1: single 10G flow mirrored cleanly while parallel offloaded flows stay at 0% loss; detach leaves BMan/MURAM flat | W3-5 |
| T-FR-X10 | **Multi-VRF and netns-aware hardware flow offload.** Build on Linux 7.4's netns-scoped `nf_flow_table_cleanup()` (`T-FR-K2`) and per-port/VLAN ehash tables to admit VRF-enslaved interfaces (explicitly declined by NXP ASK, `we-are-mono/ASK`), scoping FIB/neighbour revocation per VRF routing table. | Cold-boot DUT1: two VRFs with overlapping `10.0.0.0/24` subnets accelerate concurrently in HW with zero cross-VRF leakage and independent revocation | T-FR-K2 |
| T-FR-X11 | **Per-flow micro-policing and DSCP remarking (`PREEMPTIVE_CHECKS` `0x05`).** Wire unused `0x05` fields (`POLICE` + `pp_no` into 256 FMPL profiles, `dscp_match`/`new_dscp`) into the canonical FE record builder alongside `W3-1` DSCP→PCP and CEETM WBFS + frame-mode WRED. Enforce mutual-exclusion guard with `F-328` `DSCP_FQ_MAP_ENABLE` where incompatible. | Wire-captured DSCP remark + per-flow rate cap on DUT1; zero regression on unmarked flows | W3-1, G10 |
| T-FR-X12 | **Suricata Inline Prefix-IPS with hardware shunt (Tracks 1–2).** Execute `plans/FDO-SURICATA-OFFLOAD-PLAN.md` Tracks 1 (passive prefix IDS) and 2 (inline NFQUEUE prefix inspection with explicit verdict-gated shunt to FMan HW): reserved mark sanitization, fail-open/fail-closed policy, ruleset-reload revocation, and coverage reporting in `show offload config` + VyView. | Cold-boot DUT1: T1 malicious-prefix drop, approved-flow handoff to HW, and T4/T5 mark-forgery negative tests pass | G7 Track 0 |
| T-FR-X13 | **Zero-drop roaming IPsec hardware offload (`XFRM_MSG_MIGRATE_STATE`).** On `trixie` (Linux 7.4 + strongSwan 6.x, `specs/t-fr-k7-kernel-feature-spikes.md` Spike 2), enable `CONFIG_XFRM_MIGRATE=y` and handle `xfrm_state_migrate()` in `fdo_xfrm.c` to atomically rebuild the CAAM shared descriptor + FMan ehash outer IP/NAT-T tuple (or withdraw cleanly to SW until rekey). | Cold-boot DUT2: MOBIKE outer-IP roam completes with zero SA teardown and continuous HW ESP counters | T-FR-K3, T-FR-N2, G9 |

#### Tier 3: Advanced silicon and bounded microcode extensions

| ID | Work and execution details | Gate / exit | Depends on |
|---|---|---|---|
| T-FR-X14 | **Soft-parser inner-header steering (VXLAN / Geneve / SRv6 / WireGuard).** Use the 1,984 B soft-parser arena + `LCV` (`specs/fdo-soft-parser-lcv-scheme-select.md`) to extract inner entropy (VNI/inner 5-tuple/SRv6/WG message type) for balanced 4-core RSS and clean WG handshake vs transport separation. Pre-validate bytecode in `fman-emulator` (`T-FR-X1`) before cold-boot DUT test. | Cold-boot DUT1: 4-core RSS balance on VXLAN/Geneve/WG; zero regression on routed/VLAN/PPPoE/ESP classes | T-FR-X1, T-M6-SP1 |
| T-FR-X15 | **IEEE 1588 PTP hardware timestamping (FMan PHC).** Wire `SIOCSHWTSTAMP` and FMan `TMR_*` PHC clock ops in mainline `dpaa_eth.c`, package/configure `linuxptp` (`ptp4l`/`phc2sys`) in VyOS, and surface PTP lock/offset in VyView. | Sub-microsecond `ptp4l` lock between DUT1 and peer on `eth3`/`eth4` | None |
| T-FR-X16 | **Hardware-stamped flow aging & bounded runtime microcode extensions.** Step 1 (host-only probe, zero IRAM edits): test `TIMESTAMP_EN` + big-endian MURAM timestamp slot (per `SinceVIC20` `85b2b907e67`) + slot 19 CC aging to eliminate O(N) software GC polling stalls at 50k–262k flows. Step 2 (optional, requires explicit operator sign-off + legal review + `fman-emulator` pre-silicon fuzz): use the proven `0117` / `fsl,firmware-extra` expect-gated word-diff loader in the ~3,533 free IRAM words (~13.8 KiB) for one routine at a time — (a) DF-preserving `INSERT_L3_HDR`, (b) true silicon 1-in-N sFlow packet sampling (`REPLICATE_PKT` + modulo counter), (c) autonomous FMan-paced BFD echo keepalives via FPM 600 MHz line timers (`FMFP_TSP` + `0x58`/`0x5c`). Never rewrite NXP hot paths or redistribute modified NXP binaries. | Step 1: cold-boot DUT1 non-zero BE timestamps at `record+272` + flat GC CPU at 64k+ flows. Step 2: `fman-emulator` `scramble`/`slice` pass, independent review, expect-gated IRAM verify, cold-boot S0/S1 + recovery | T-FR-X1, operator sign-off |

**Confirmed silicon non-goals (do not re-open on LS1046A):**
- Hardware CAKE, CoDel sojourn-time AQM, or CEETM ECN marking (FMan has no QMan queue-depth/sojourn visibility; CEETM CCGR drops only; use software `cake` ≤1–1.5 Gbit/s and CEETM WBFS + frame-mode WRED for 2.5G–10G).
- Masked, CIDR, prefix or range hardware ACLs in microcode `210.10.1` (no masked CC match-table walker; exact-match ehash only).
- FMan TSO/LRO and AF_XDP `SO_PREFER_BUSY_POLL` on DPAA1 (`specs/t-fr-k7-kernel-feature-spikes.md`).

## 5. Open defects and limitations

This register covers defects against the published baseline and known Frontier
porting risks. Historical resolved items are in
`archive/ASK2-MASTER-PLAN-2026-12-06.md` (ASK2 in this historical record = FDO); static 7.x and VPP 26.10 analysis is
preserved in `archive/ASK2-EDGE-CHANNEL-PROPOSAL.md` (ASK2 in this historical record = FDO) and summarized in §1.4.

| Item | Remaining issue / next gate |
|---|---|
| Linux 7.3.x FDO patch port | Stacked replay of the full CI stack on 7.3.8 rejects 4 of 122 patches (vyos-build `0001`, `120`, `155`, `4015`) and `flow_offload_tuple.out.hw_ifidx` is removed; fixups not reached; no build or boot was run. Next gate: T-FR-K1/K2 |
| WGFP arm64 SIMD API on Linux 7.x | `kernel_neon_begin()` / `kernel_neon_end()` now require explicit FPSIMD state or scoped API; private assembly prototypes also differ on 7.4-rc5. Static compile probe only, not a full build. Next gate: T-FR-K5 |
| VPP 26.10 patch and AF_XDP port | All 40 VyOS patches are rebased; the `af_xdp` plugin changed substantially and has been reviewed in source only (T-FR-V3). No package build or board test. Next gate: T-FR-V1 (packages), T-FR-V3 |
| SGMII 1G link loss after warm reboot (GitHub `#53`, `eth0`–`eth2`, SerDes 1 / GPY115C) | Link dropped after warm reboot and ~16–24 h uptime. Fix `08eda472` is in the published snapshot; 20 warm and 20 cold boots passed on `2026.12.08-1039-frontier`. `eth1`/`eth2` have no cable on the rig. Next gate: the 48 h soak (T-OA-D1) |
| SFP+ port shows link without a partner (GitHub `#54`) | Caused by patch 4005, which the published snapshot still has. Removed on `rolling`; verified on DUT2. Next gate: a copper ASF-10G-T module must still link (T-OA-D1), then merge to `main` |
| VPP on DPAA1 ports can panic the kernel (published snapshot) | Two causes, both fixed on `rolling` and tested on DUT2: VPP's wakeup polled another CPU's QMan portal (`d150e776`), and a refused zero-copy attach fell back to copy mode without a lock (`61593500`). Until the merge, do not use VPP on the published snapshot for production traffic |
| VPP accepts an MTU the port cannot receive | With default buffers a VPP port receives frames up to 1792 bytes (MTU 1766). Guard patch `data/vyos-1x-069-vpp-dpaa-mtu-limit.patch` + host tests landed on `rolling` (`69385d57`, refreshed `7e0e05c5`) and `trixie` (`8882adee`, `37852460`); board verification pending (§4.5) |
| `strongSwan 6.0.7` vs `6.1.0` CVE exposure | **Remediated (`plans/STRONGSWAN-6.0.7-CVE-AUDIT.md`):** bumped to `strongswan 6.1.0-2+vyos0` (`bin/ci-build-strongswan.sh`, IKEv1 disabled by default, `vyos-1x-065` warning, `6.1.0-` enforced by B1/B2); in the published snapshot. IKEv2/VTI with hybrid `x25519`+ML-KEM-768 on IKE and on rekeyed ESP SAs, and the 065 IKEv1 warning, verified on `2026.12.07-1006-frontier` against dell2 (strongSwan 6.1.0, OpenSSL 3.6.5). Next gate: DMVPN |
| WGFP spread + P6 FMan wedge (`.106`) | Under saturated WireGuard spread + P6 (`wgfp_rx_fast=2`), ~1 in 57 runs wedges FMan globally (`fmfp_extc=0x80000000`, `ehash_sync_wedged`, cold power-cycle required) and ~1 in 56 black-holes one stream. Blocks default-on spread + P6. Next gate: `sercap.py` serial FPM capture under T-OA-D4 |
| IPv6 fragment-ID reuse (`8fd38128`) | Non-TCP oversize IPv6 flows are limited to one HW-fragmenting flow per egress address pair (`fdo_v6frag_*` in `fdo_flow.c`; TCP exempt via MSS clamping); `ipv6_hw_frag=0` opt-out stays. 2-flow silicon verification **CLOSED** on cold DUT1 (`P0-2`) |
| F-308 `vlan-port-9k` bidir residual | `fdo_align_gate()` holds margin `256` above MTU 3000 to avoid SG drops (MTU 1500 `vlan-port` wins `+23.7%`/`+20.9%` at margin `260`); at MTU 9000, `vlan-port-9k` bidir trails DUT2 by `-3.5%`/`-2.9%` (`14.5/14.5` vs `15.1/14.9`). The intermittent 9k bidirectional collapse is closed: the cause is the FQD tail drop on the single shared egress FQ locking out cross-direction ACKs, and the per-flow egress FQ sets (`fdo.egress_fqs=16` default, F-316 `ICS_CRED` `0x4000`) give 18.5 Gbit/s BBR P8 with no zero-seconds (cold boot, DUT1). Next gate: re-measure the residual with the FQ sets (§3.3 P0-4). Tracked in `FDO-JUMBO-MTU-PLAN.md` |
| PPPoE 10k churn completion | `CYCLES=30 MODE=mix` and `CYCLES=20 MODE=mix|kill` pass after `be246329`/`55f26a73`; full 10,000-cycle soak still to complete (T-M6-SP4) |
| Short non-IP bridge frames | Historical FE hit-path freeze; restrict bridge offload to v4/v6 until a new cold-boot de-risk gate passes |
| 10G link-down invalidation | Bridge remote-carrier test is limited by the known carrier gap; do not claim it passed |
| F-076 / `eth4` debugfs direct arm | Unsupported `hit-engage`/`hit-disengage` can leave RX deaf; production YNL did not reproduce; diagnostic-only |
| FMan port recovery (M3-3f) | `fman_pcd_port_recover()` (`0163`) has a MURAM pool-offset error and no quiescence contract; F-291 refuses it and `fe_disengage_full` with `-EOPNOTSUPP`, so a deaf port still needs a cold boot. Next gate: §3.3 W4-2 |
| CR-007 / `fdo_vlan_cc.c` residual cleanup | Remove residual `fdo_vlan_cc.c` teardown/stat shims and dead bookkeeping in Phase 2 consolidation (§4.3) |
| F-122 repeat-engage lifecycle confirm | Idempotence code exists; confirm repeat engage across remaining ports (`eth0`/`eth1`/`eth2`, §4.2) |
| VPP ZC refill under flood | Flood can freeze refill and drain pool; separate VPP track (`VPP-AFXDP-ZC-FULLSPEED.md`, T-OA-E1–E3) |
| A448 nice -20 latency (`fdo_ctrl_wq`) | **Fixed by `c96c44c7`, verified on `2026.12.08-1039-frontier` (cold boot, DUT1); A14 neighbour-change regression CLOSED (`P0-1`).** The board runs `preempt=none`, so a non-yielding walk held its CPU at any priority, and at nice -20 a yield point does not let a woken task in. `fdo_flow_walk_resched()` pauses every 1024 flows under `fdo_flow_lifecycle_lock`, which every production unlink holds; the neighbour collect and all `__fdo_flow_flush_matching_status()` walks use it; the neighbour and dev/FDB/FIB/PPPoE work items run on the nice-0 `fdo_walk_wq`. First ladder after a cold boot: nice -20 probe max 16.0/12.5/19.0/11.6 ms, 0 waits over 50 ms (was 113.6 ms). Ten forced full neighbour walks over 131,072 flows: 135-196 ms on-CPU each with 100-131 yields at nice 0, probe max 19.86 ms. Cost: a walk now takes ~140 ms on-CPU instead of ~114 ms, and flow inserts and removals wait for it. Nice-0 upstream nf work (flowtable GC, rhashtable resize) still causes 10-28 ms waits |
| VyOS `vti-up-down` commit deadlock (upstream, present in `rolling`) | One commit deleting `vpn ipsec` and its VTI while the SA is up: `vpn_ipsec.py` stops strongSwan synchronously, charon's `vti-up-down` down hook calls `wait_for_commit_lock()`, and both wait until the 90 s stop timeout; strongSwan is killed and left failed with stale ESP states and `if_id` policies. Fixed in `data/vyos-1x-068`: down events skip the commit-lock wait (they read no config; the up/down DB has its own lock). DUT A/B on `2026.12.07-2030-frontier`: patched hook stops strongSwan in under 1 s with 0 states and 0 policies left; original hook 93 s, SIGKILL, unit failed, 2 states and 3 policies left. CI run 47930310328 built vyos-1x with it (6 debs cached). Next: report upstream (user's call) |
| A6 residuals | Residual bidirectional retransmits and VLAN↔port MAC RX FIFO loss (`>=16.0 Gbit/s` stretch target) |

## 6. Experiment and gate rules

- Register/spec/live-vendor cross-check before FMan/PCD/kernel-fixup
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
- Keep UAPI/`fdo.yaml` and decoding synchronized; `fdo-check` is the
  read-only production health contract, not a debug-milestone scoreboard.
- Any `fman_pcd.c`/`dpaa_eth.c` change retains the pass-through regression
  monitor as well as current HW-forwarding gates.
- IPv6 software/pre-HIT tests are capped at `<=100 Mbit/s`; use VyOS-configured
  DUT ULAs, not temporary raw addresses lost on commit.
- Operator installs images. Agents publish URL only, never run `add system
  image`/`install image`. Refresh both `latest.iso` and `latest.iso.minisig`;
  the operator URL is in `.agents/local.md`.

## 7. Environment and evidence

Current rig: dell1 `.112` → DUT `eth3`/`eth4` → dell2 `.113`;
`bin/testrig-combo-matrix.sh` and `bin/testrig-offload-quick.sh`.
Qualification runs: `bin/testrig-reboot-links.sh` (D1),
`bin/testrig-dataplane-cycle.sh` (D3), `bin/testrig-mixed-soak.sh` (D1, D5) and
`bin/testrig-smoketest.sh` (A5, runs on the DUT). Results go to
`plans/frontier-scorecard.jsonl`.
Use `FDO-VENDOR-PARITY.md` for the current paired method and
`FDO-PERFORMANCE-TEST-HARNESS.md` for operational detail. Do not mix the
archived 40-second dual-client baseline with the current 30-second `--bidir`
campaign. Old HELGA/heidi/LXC topology is historical only.

## 8. Document ownership and archive

| Document | Owns |
|---|---|
| `benchmarks.md` | Published current FDO (formerly ASK2) benchmark results and `benchmarks/mono-gateway-performance.csv` |
| `FDO-VENDOR-PARITY.md` | Optional vendor-reference comparison scope, evidence and method; not a Frontier acceptance target |
| VyView (planned; §4.10 U) | Integrated read-only status GUI for Frontier features; CLI/API remain the configuration surfaces |
| `archive/ASK2-EDGE-CHANNEL-PROPOSAL.md` | Verbatim 2026-12-06 static Frontier porting analysis (Linux 7.x, VPP 26.10, Debian 13; ASK2 in this historical record = FDO); current tasks in §4.10 |
| `archive/ASK2-MASTER-PLAN-2026-12-06-v2.46.0.md` | Exact v2.46.0 master-plan snapshot before Frontier rewrite (ASK2 in this historical record = FDO) |
| `STRONGSWAN-6.0.7-CVE-AUDIT.md` | Reachability audit of strongSwan `6.1.0` CVEs against shipped VyOS `6.0.7` (`T-OA-B9`, follow-up T-FR-N2) |
| `VPP.md` | VPP on this board: configuration, limits, checks and known issues |
| `FDO-BRIDGE-OFFLOAD-PLAN.md` | Remaining bridge design and runbook |
| `FDO-PPPOE-OFFLOAD-PLAN.md` | Remaining PPPoE acceptance and feature gaps |
| `FDO-IPSEC-OFFLOAD-PLAN.md` | Tier 1/1.5/2 runbook; must satisfy this plan's scope/architecture |
| `FDO-SURICATA-OFFLOAD-PLAN.md` | Inspection modes, Track 0 guard and proposed Track 1/2 safety contract |
| `FDO-SILICON-TELEMETRY-PLAN.md` | Silicon counters, YNL telemetry, RFC 7011 IPFIX exporter and sFlow capability gate |
| `FDO-QOS-CEETM-PLAN.md` | G10 CEETM QoS Phases 0–5b + VyOS CLI (closed) and optional Phase 4b |
| `FDO-FLOW-SCALING-PLAN.md` | R9 capacity evidence, shipped scaling fixes and remaining S0/S1/S3–S8 items |
| `FDO-PERF-MATRIX-PLAN.md` | FDO capability matrix and system-metric battery |
| `TREX-NDR-PERF-PLAN.md` | TRex NDR runner (`bin/testrig-trex-ndr.sh`) and S0/S1/S2 NDR matrix |
| `FDO-JUMBO-MTU-PLAN.md` | MTU 1280–9000 enablement, F-308 guard, F-316 CGR and jumbo acceptance gates |
| `VPP-AFXDP-ZC-FULLSPEED.md` | VPP AF_XDP zero-copy follow-up (P2–P4 verified on DUT2; P5–P7 open) |
| `OFFLOAD-CAPABILITY-PLAN.md` | Vendor vs FDO mechanism for each remaining capability |
| `CC-ACL-OFFLOAD-PLAN.md` | Static ACL backend (open Phase 2 drop ACL; not a Frontier qualification blocker) |
| `DUAL-DATAPLANE.md`, `specs/fdo-vlan-cli-grammar.md` §9 | Runtime/CLI contract |
| `specs/reference/nxp-ask-fmc/` | Vendor source oracle, never runtime config |
| `arch/fman-function-inventory.md` | Function/stub inventory |
| `TA-2026-07-18-002-patch-architecture.md` | Canonical patch process |
| `archive/README.md` | Historical documents and relocation map |

Pre-cleanup master snapshots (ASK2 in this historical record = FDO) are preserved verbatim at:
- `archive/ASK2-MASTER-PLAN-2026-12-06-v2.46.0.md` (ASK2 in this historical record: v2.46.0, commit `deb4ceef`:
  the last plan before the Frontier direction)
- `archive/ASK2-MASTER-PLAN-2026-12-06.md` (ASK2 in this historical record: v2.45.0, commit `7c9f8d71`: closed
  Oct–Nov gates, Nov 9 G4 probe table, F-266/A14 transit diaries, T1–T6
  narratives, resolved §5 rows, and original §1.4/§4.11 edge text)
- `archive/ASK2-MASTER-PLAN-2026-10-19.md`, `archive/ASK2-MASTER-PLAN-2026-10-15.md` (ASK2 in this historical record = FDO),
  and `archive/ASK2-MASTER-PLAN-2026-10-09.md` (ASK2 in this historical record = FDO). Register layouts, offsets,
  commands, dates and rejected hypotheses remain there verbatim.

When a gate closes, move its detailed evidence to the archive, remove the
completed task from this plan and update the owner/index.
Retain only the minimum current baseline needed to interpret unfinished work.
