> Network addresses in this document are anonymized examples; replace them with local values before running commands.

# ASK2 Master Plan

**Version 2.45.0 · 2026-12-06**

This is the single ASK2 task list and execution order. Feature plans own
detailed designs and runbooks; `ASK2-VENDOR-PARITY.md` owns current measurement
scope, method and verdicts. The rewrite plan has been absorbed here.
Completed work, experiments, rejected approaches and dated results live in
[`archive/`](archive/README.md), not in the active backlog.

**Full vendor feature parity is not reached.** Throughput parity for existing
routed/NAT/VLAN paths cannot close IPsec, multicast, tunnels, QoS or the
remaining bridge/encapsulation gaps.

**The ASK2 image is not yet over and above the NXP-vendor VyOS image
(`we-are-mono/vyos`).** A static comparison of the published ISOs on 2026-12-06
found stock-VyOS features that image ships and ours does not (§1.3), plus
offload, reliability and evidence gaps. §4.10 defines "over and above" as
testable exit criteria and owns the tasks that reach it.

**R&D edge channel (opt-in, separate from the release line).** The release line
stays on kernel 6.18.65 and VPP 25.10. §1.4 records what the newest stable and
preview upstream components are and where the ASK2 patch stack already breaks
against them. §4.11 defines an `edge` channel that builds those components
(Linux 7.x stable and 7.4 release candidates, VPP 26.10, strongSwan 6.1, FRR 10.8,
newer netfilter and BPF userland) without touching the release pins. Edge
results never count toward the §4.10 claim, and nothing moves to the release
line except through T-EDGE-Q4.

## 1. Current state

### 1.1 Working baseline

Boards and images (updated 2026-11-27):

| Board | Image | Role |
|---|---|---|
| `device-a` (device A) | `2026.11.27-0330-rolling`, `6.18.65-1-vyos` (`380a10b3`, CI `45934489997`; F-316 CGR, F-318..F-326, T2 live-load disengage fence, Phase 1.1 YNL telemetry + RFC 7011 IPFIX, G10 CEETM Phases 1–5b `F-327`..`F-331` + VyOS CLI `vyos-1x-061` + `25351a66` `qos.py` fix, G7 Track 0 Suricata/NFQUEUE bypass guard `vyos-1x-062`; `tests/ask2_offload.py` `35 passed, 1 xfailed (G9 IPsec), 0 failed`; full 16×6 + Dual-TRex NDR/PDR/MRR + 64 B ladder/bisect/collapse published in [`benchmarks.md`](../benchmarks.md)) | Primary ASK2 rig DUT on the generators' root-namespace ports (`eth3`/`eth4`); `eth0` management |
| `device-b` (device B) | Mono OpenWrt 25.12.6 + vendor NXP ASK (`6.12.118`) | Vendor ASK reference DUT on the generators' `n106` ports (`device_b-612118-20261123-0256` best-of-3 reference) |

**Cold-boot 16×6 (96-cell) HW matrix on `device-a` (`2026.11.24-1847-rolling`, `REPS=1`, 2026-11-24):** all 96 cells matched the `2026.11.23-0813-rolling` best-of-3 baseline within `-1.85%` to `+0.5%` (95/96 within `±1.4%`), 0 new kernel errors, `ask-check` `47/49 OK` (`0 FAIL`). Compared against device B (`device_b-612118-20261123-0256`, best of 3):
- Unidirectional non-WG (1500 & 9k): line-rate tie (`±0.1%`), except `bridge` 1500 where device A leads by `+1.0%` to `+1.6%` (`9.37–9.41`/`9.27–9.28` vs `9.27–9.28`/`9.14–9.15`).
- Bidirectional non-WG: device A beats device B on 12 of 13 rows — `nat+ppp+vlan` (`+25.5%`/`+23.9%`, `16.1/15.7` vs `12.8/12.7`), `vlan-port` (`+23.7%`/`+20.9%`, `16.3/15.7` vs `13.2/13.0` via F-308 adaptive RX margin 260), `bridge` (`+4.5%`/`+5.4%`), `pppoe` (`+4.0%`/`+5.2%`), and `unicast`/`nat`/`vlan`/`bridge-9k`. Only `vlan-port-9k` bidir trails device B (`14.5/14.5` vs `15.1/14.9`, `-3.5%`/`-2.9%`, because `ask_align_gate()` holds margin 256 above MTU 3000 to avoid scatter-gather drops).
- WireGuard (`wireguard`, `wireguard6`, `wg+nat+pp+vl`): device A leads all 18 cells by `+32%` to `+517%` (`4.50–4.77` Gbit/s vs device B `0.75–3.58` Gbit/s).

Dell1 `.112` and dell2 `.113` drive eth3/eth4. Both DUTs carry the same rig
addresses, so run a test against one DUT at a time; `pppoe10` works only on
`device-a` (the PPPoE server listens on the root-namespace port).

Routed IPv4/IPv6, NAT44/NAT66/PAT, single-tag IPv4/IPv6 VLAN, PPPoE
encap/decap and MTU-shrink fragmentation exist. Bridge learned/static unicast
and B7a same-tagging have silicon acceptance and a current-image repeat. The
production YNL family serves per-record silicon counters and `get-flow`.

F-266 and A14 have later passing transit and TTL/neighbour evidence in §4.1;
NAT44 FIN and current-image regressions remain open. The earlier 2026-10-18
failures and their boot/image conditions remain in the evidence trail. Do not
infer scale acceptance or current deployed defaults from those historical runs.

The Dell-controlled paired 10×10 routed/NAT/VLAN campaign on `0551` is
`COMPLETE_WITH_ISSUES`: 17 of 24 cells PASS under the strict-mean rule. Six
failing cells are one-way deficits of 0.002–0.140%; the largest is VLAN↔port
IPv6 at −0.366% with an interval including zero. VLAN-translate IPv4 3→4 and
bidirectional VLAN↔port IPv6 are the two material deficits. Verdicts and raw
data: `ASK2-VENDOR-PARITY.md`. A same-session A/B (2026-10-19) showed no
image effect between `0551` and `2149`.

Gates closed since the 2026-10-15 snapshot. The evidence is in
`archive/ASK2-MASTER-PLAN-2026-10-19.md`:

| Gate | Closed | Residual caveat |
|---|---|---|
| Per-port disable/re-enable (no flowtable rearm after the last family is deleted) | `1941`/`2012`, 2026-10-16 | — |
| Factory default (`offload ipv4 ipv6` on eth1–eth4, flowtable `FT`) | fresh USB install of `2149` on `.145`, 2026-10-19 | Live (non-installed) boot and 1G forwarding through eth1 untested |
| Offload regression battery, 23 cells (20 base + 3 combo) | `2012`, 2026-10-16 | Smoke, not parity or soak |
| T-PARITY-10 bidirectional delta | Same-session A/B, 2026-10-19: rig/day drift, not image | Vendor comparison needs a restored NXP board |
| Bridge harness verdicts (nonzero exit on any failure) | 2026-10-16 | — |
| Bridge B6/B7a current-image repeat and 100-cycle soak | `2012` cold boot, 2026-10-17 | B2 and capacity need the debugfs image (`.149`) |
| PPPoE ASK2-side fragmentation | `2012`, 2026-10-17 | Vendor half, 10,000-cycle, exhaustion, soak open |
| IPsec Tier 1 (CAAM-backed host-terminated ESP, SW baseline, rekey, reboot-clean) | 2026-10-17 / 2026-10-21 (`device-a`/0729) | Routed gateway-forwarding benchmark, IPv6 ESP, and SEC QoS register decode remain open (`ASK2-IPSEC-OFFLOAD-PLAN.md`) |
| P4 per-port loop, eth3 and eth4 (idempotent engage, MTU 1280/2500/3600/1500, link flap ×3, 100-cycle disengage/engage churn, CLI remove/reapply ×10) | `device-a`/`2044`, 2026-10-21..23 | MURAM 52922, `pcd-snapshot diff` clean, 0 kernel errors; module unload refused by design (patch 0145 pins `ask.ko`) |
| P4 MTU > 1500 with offload engaged (F-270) | `device-a`/`2044`, 2026-10-23: MTU 1280-3600 steps, UDP sweep 1472-2400 incl. 1473, routed MTU-shrink | 9.2-9.7 Gbit/s; PPPoE-specific shrink case not rerun |
| P4 neighbour change under load, eth3 and eth4 sides, IPv4 and IPv6 | `device-a`/`2044`, 2026-10-22/23 | IPv6 needs a link-local on the port (see §5 ND finding, resolved); `fe80::185/64` now persistent in config on eth3/eth4. Re-run 2026-10-23 after fix: IPv6 plain and VLAN (eth3.10→eth4.20) IPv4+IPv6 all PASS: hw-hit before/after, MURAM 52922, 0 kernel errors, ask-check 36/36 |
| P4 concurrent eth3↔eth4 `--bidir`, cold boot with offload engaged | `device-a`/`1955`, 2026-10-22 | >= 0.97x single direction |
| T-M8-3 per-flow counters, YNL `get-flow` fix, KUnit all-green | Counters on `.145`/`2149`; `get-flow` fix on `1504`/`device-a`; KUnit (`ask_genl` 16/16) on `1845`/`.149`; 2026-10-19 | Per-op genl policies (§4.7) |

### 1.2 Feature-parity blockers

These rows describe missing hardware outcomes, not features the kernel
cannot forward in software. Vendor source support is not a live benchmark.

| Area | Remaining gap | Owner / gate |
|---|---|---|
| IPsec ESP | Full FMan→CAAM→FMan path absent; SA lifecycle, v4/v6 tunnel mode, supported suites, NAT-T, ESN/anti-replay, rekey/expiry, encrypted fragmentation and SEC rate control | T-M6-4 / IP1 / IP2; IPsec plan |
| Multicast | IPv4/IPv6 routed multicast and MDB-owned replication absent | T-M6-MC |
| Bridge | B7b access↔trunk (`2026-10-20`) and G5b full mixed-profile IRB (`F-324` + `ask.ko irb_mixed_profile=1`, `2026-11-24`, plus `F-325` `fman_memac` bridge-leave IPv6 ND fix) have cold-boot silicon gates on `device-a`. Remaining: PPPoE-session bridging, B7b paired parity/capacity, and QinQ | T-M6-2; bridge plan |
| Multi-table dispatch | Kernel G4 dispatch (`F-323`) and G5b ETH-HXS coexistence (`F-324`) cold-boot verified on `device-a` (`2026-11-24`, byte-exact `pcd-snapshot` S1→S0, 0 extra MURAM). Remaining: G9 ESP class consumer and full routed+VLAN+PPPoE+bridge coexistence soak | T-M6-DISPATCH; bridge plan |
| VLAN | QinQ/802.1ad/stacked tags and DSCP→PCP absent; routed PCP≠0 fallback needs board proof | T-M6-VLAN2 |
| PPPoE | PPPoE-over-VLAN quick hardware gate passed 2026-10-30 (G2); relay absent; current-image validation, churn, exhaustion and soak remain open | T-M6-SP4; PPPoE plan |
| Tunnels | 6in4 and 4in6 absent; other modes require vendor datapath proof before scope expansion | T-M6-SP5 / TN |
| QoS | G10 Phases 0–3, Phase 4a (`HWP->PLCR` + A460 `F-329`), A458, Phase 5a (`F-330` frame-mode WRED `TC_SETUP_QDISC_RED`), Phase 5b (`F-331` WBFS 8-CQ group + opt-in `ceetm_wbfs_hash` 5-tuple spreading + composed DSCP+WBFS+WRED "CAKE-Lite" stack), and **VyOS CLI rendering (`vyos-1x-061` + `25351a66` `qos.py` `ingress-policer` dependent fix, zero new XML)** for Phase 3 DSCP, Phase 5a `random-detect` WRED, and `ingress-policer` `clsact` + A460 L2 MTU coexistence all **PASS on `device-a`** (`2026.11.27-0124-rolling` `aebcb602`/`c49e0102` & `2026.11.27-0330-rolling` `25351a66`/`380a10b3`, `Q1–Q4` PASS). Deferred optional: Phase 4b (`QM_EXPT_RATE` exception policer / `PREEMPT_POLICE_PKT`) | T-M6-QOS |
| Parser safety | F-266 transit gate, TTL/hop-limit expiry punts, IKE/NAT-T control separation | T-M6-SP1 / SP2 / SP3 |
| Fragments | Generic fragment-flow acceleration absent; MTU-shrink fragmentation does not implement reassembly | T-M6-FR; software policy gate, not an assumed vendor gap |

IPsec suite breadth is not a promise to enable unsafe algorithms. Preserve
the CAAM A24a GCM refusal until independently resolved. IPsec transport mode,
IP reassembly, NAT46/64 and GRE-over-IPv6 are not established vendor hardware
parity requirements on this board. Wi-Fi, RTP/VoIP/socket 3-tuple acceleration
are excluded. MACVLAN/ICC/packet capture have no vendor cdx handler and are not
parity blockers. Optional coarse-flow work is separate (§4.6).

### 1.3 Distribution completeness against the NXP-vendor VyOS image

Basis: a static comparison on 2026-12-06 of the published artifacts. Neither ISO
was booted, so these rows are gaps to prove or disprove on a board, not measured
failures. Revisions compared: this repository `ef6ef094`; `we-are-mono/vyos`
`3221e508` (release `2026.12.03-2339-mono`, SHA256 sidecar verified); vendor ASK
`mono-1.7.2` (`ff512e35`); ours is `2026.12.04-0524-rolling` (minisign verified).

| Area | Remaining gap | Owner / gate |
|---|---|---|
| NAT64 / SIIT | The image ships the VyOS `nat64` handler, whose `verify()` runs `check_kmod(['jool'])` and then `jool`. `jool`, `jool_siit`, `joold` and the kernel modules are absent: `bin/ci-setup-vyos1x.sh` strips the `nat64` dependency block and `bin/ci-build-packages.sh` excludes the subpackages. The VPP `nat64_plugin.so` that ships is a separate path, not the backend of that CLI. The NAT46/NAT64 exclusion in §1.2 concerns hardware offload, not this software CLI | T-OA-A1 |
| RTSP conntrack helper | `system conntrack modules rtsp` has no `nf_conntrack_rtsp` / `nf_nat_rtsp` in the image (same stripping) | T-OA-A2 |
| NetFlow | `system_flow-accounting.py` `apply()` starts `ipt_netflow`, but `vyos-ipt-netflow` / `ipt_NETFLOW` is absent. `ask-ipfix-exporter` is a separate exporter and is not evidence that the stock `flow-accounting netflow` CLI works | T-OA-A3 |
| Handlers without backends, generally | No check ties the shipped CLI handlers to the modules and binaries they call, so a stripped dependency ships silently | T-OA-A4, T-OA-B1, T-OA-B2 |
| Required packages not enforced | `bin/ci-build-packages.sh` treats an accel-ppp build failure as a warning ("PPPoE/L2TP will be unavailable"). The latest image does contain accel-ppp, so the gap is the guarantee, not the content | T-OA-B1 |
| Upstream test coverage and freshness | `bin/ci-setup-vyos1x.sh` replaces the `nose2` `make test` target with `true`. The vyos-1x base is pinned at `908f67c4`; the NXP-vendor image's base was 171 commits ahead at comparison; `vyos-build` follows a moving input | T-OA-B3, T-OA-B4, T-OA-B5 |
| Qualification of the exact ISO | No board acceptance suite runs against the published ISO hash before release. The SGMII link-loss fix `08eda472` (2026-12-04 10:53 UTC) landed after the published ISO was built (05:30 UTC) and is unvalidated on a release | T-OA-B6, T-OA-D1 |

Not gaps: the other package differences between the two ISOs are tooling and
platform packages (ours adds `ask-ipfix-exporter` and cloud subpackages; the
vendor image adds debugging tools), not missing VyOS features.

### 1.4 R&D edge baseline (2026-12-06)

Basis: static analysis only. Upstream tags and commits were read through GitHub
(`git.kernel.org`, `git.netfilter.org` and `packages.vyos.net` were not reachable
from the analysis host; `deb.debian.org` was). Shipped versions come from the
dpkg status of `2026.12.04-0524-rolling`. No board was booted and no full kernel
or VPP build was run. These rows are porting risks to prove, not measured
failures.

| Component | Shipped (release line) | Newest stable | Preview | Edge pin (§4.11) |
|---|---|---|---|---|
| Linux | 6.18.65 | 7.3.8 (`5c986616`, 2026-12-06) | 7.4-rc5 (`fe6ff8d5`, 2026-11-29) | 7.3.x first (K1–K5), then 7.4-rcN, then 7.4 |
| VPP | 25.10.0-65 (`stable/2510` plus 37 VyOS patches) | 26.10 (`4acb3202`, 2026-10-28) | `master` | `stable/2610` |
| DPDK (VPP-bundled) | 25.07 (`dpdk.mk` of `stable/2510`) | 26.11 (`b848f8e1`, 2026-11-26) | none | 26.07 with VPP 26.10; 26.11 by explicit override only |
| FRR | 10.7.1 | 10.7.1 (latest tag) | `stable/10.8` branch, no tag yet; `master` is 10.9.0-dev | `stable/10.8` once tagged; `master` as a non-default variant |
| strongSwan | 6.0.7 | 6.1.0 (`b43f6bfe`, 2026-09-06) | none | 6.1.0 |
| libbpf / libxdp (xdp-tools) | 1.7.0~exp1 / 1.3.1 | 1.8.0 / 1.6.3 | none | newest stable |
| wireguard-tools | 1.0.20210914 | 1.0.20260223 | none | newest stable |
| iproute2 | 6.18.0 | Debian sid 7.3.0 (upstream tag not checked) | none | newest that builds |
| nftables / libnftnl / conntrack | 1.0.9 / 1.2.6 / 1.4.7 | Debian sid 1.1.7 / 1.3.2 / 1.4.9 (upstream tags not checked) | none | Debian sid versions |
| vyos-1x | `908f67c4`, 175 commits behind `rolling` | `rolling` (2026-12-03) | none | `rolling` HEAD |
| systemd / glibc / OpenSSL / Python | 252.39 / 2.36 / 3.0.22 (+vyos1) / 3.11 (Debian 12) | systemd 262.2; OpenSSL 4.1.1; Debian 13: 257 / 2.41 / 3.5.9 / 3.13 | systemd v263-rc2 | base OS only, not bumped one by one (T-EDGE-B1) |

Findings that shape §4.11:

1. **Upstream VyOS has not moved.** `vyos-build` `rolling` still pins kernel
   6.18.65 and `debian_distribution = "bookworm"` (Dockerfile
   `bookworm-slim`), and builds VPP from `stable/2510`. Every port below is ours;
   there is no upstream VyOS CI to lean on.
2. **Kernel patch replay (seven common fixes: `130 135 140 145 150 155 165`,
   applied in order with `git apply --3way` to the six upstream files they
   touch).** 6.18.65: 7 of 7. 7.3.8: 6 of 7; fix `155` (direct dst and revoke)
   rejects 8 of its 24 hunks (header 1, `nf_flow_table_core.c` 5,
   `nf_flow_table_ip.c` 1, `nf_flow_table_offload.c` 1). 7.4-rc5: 6 of 7; `155`
   rejects 9 (`nf_flow_table_core.c` 6). The board patch `series` and the
   count-gated fixups in `bin/kernel-fixups/` were not replayed (the stack needs
   a full tree), so this is a lower bound on the work, not an estimate.
3. **`flow_offload_tuple.out.hw_ifidx` is gone in 7.3.8 and absent in 7.4-rc5.**
   `ask_flow_cookie_pppoe()` and the revocation matchers in
   `kernel/ask/oot-modules/ask/ask_flow_offload.c` use it as the physical egress
   index. Upstream now keeps one `out.ifidx`; renaming the member would compile
   and change the meaning. A syntax probe on the real structure bodies passes on
   6.18.65 and fails on 7.3.8.
4. **7.3.8 → 7.4-rc5 deltas in ASK2 paths.** `nf_flow_table_ip.c` 165 changed
   lines; the flow tuple gains `encap_proto`; `nf_flow_table_cleanup()` is scoped
   to the device's network namespace (`nf_flow_table_core.c`);
   `xdp_sock_drv.h` changes how `xsk_buff_set_size()` and the frags flag are
   handled; `dpaa_eth.c` has 17 changed lines, all allocation-helper conversions;
   `fman.c`, CAAM `qi.c` and `nf_flow_table_offload.c` are identical.
5. **Upstream churn in the paths ASK2 depends on since 6.18 (mainline commits
   after the 6.18 tag, 2025-11-30 → 2026-12-06):** `net/xdp` 65, `nf_flow_table_ip.c`
   30, `phylink.c` 23, `drivers/net/wireguard` 23, CAAM 21, `nf_flow_table_core.c`
   14, `nf_flow_table_offload.c` 9, `nf_flow_table.h` 7, FMan 6, DPAA 5,
   `pcs-lynx.c` 5, `mxl-gpy.c` 4, QBMan 4. The watch list for T-EDGE-C4.
6. **WireGuard fastpath (WGFP) uses the old arm64 NEON API.**
   `kernel/common/files/drivers/net/wireguard/fastpath.c` is the only ASK2 file
   that calls `kernel_neon_begin()` and `kernel_neon_end()` (six call lines).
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
8. **VPP 26.10.** The 37 VyOS VPP patches apply 37 of 37 to `stable/2510` and 24
   of 37 to `v26.10` (sequential `git am --3way` on shallow clones; some failures
   may be cascades). Failing: `0008`–`0014` (linux-cp XFRM build, FIB resync, LCP
   resync, Debian 12 build, no-path routes, PPPoE), `0018` (policer moved from
   `src/vnet/policer` to `src/plugins/policer`), `0022` (systemd notify),
   `0024`, `0025`, `0030` (DET44), `0035`. The `af_xdp` plugin changes by
   687 lines in `device.c`, 290 in `input.c` and 236 in `output.c`, and adds
   busy-poll (`SO_PREFER_BUSY_POLL`), multi-buffer receive state and
   XDP-program detach handling. New plugins include `soft-rss`, `sfdp_services`,
   `npol` and `ip6_dad_autoremove`. The §4.5 P2–P4 analysis was written against
   the 25.10 code.
9. **strongSwan 6.1.0.** Its NEWS lists 11 CVE fixes (including a libcharon
   use-after-free on IKEv2 rekey collisions) that the 6.0.7 entry does not, and
   no later 6.0.x tag exists. IKEv1 is disabled by default (`vyos-1x` `rolling`
   already warns about it, T9320). It adds `XFRM_MSG_MIGRATE_STATE` support on
   Linux 7.2 and later. Whether 6.0.7 is exploitable in the VyOS configuration
   was not assessed.
10. **Reusable infrastructure.** `.github/workflows/patch-rot-check.yml` (weekly,
    kernel check advisory), the `kunit` and `kasan` workflow inputs
    (`kernel/ask/kernel-config/90-kunit.config` enables `PROVE_LOCKING` and RCU
    checks; `kernel/ask/kasan-config/91-kasan.config`), `bin/test-fixups.sh`,
    `bin/kernel-roundtrip.sh` and the VyOS `scripts/package-build/*/package.toml`
    pattern already used for VPP, strongSwan, FRR, libyang and libbpf.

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
- Ehash is the production flow-scale mechanism. Preserve direct RCCB
  dispatch, per-egress no-confirm TX FQs, owned FE workspace
  (`FmPortSetFESupport`, `contextOffsetInWS=0`) and resource budgets.
  CC-tree is not a proven replacement classifier.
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
  removed the 0177 MAC buffer-size clamp. This range is not blanket validation:
  selected jumbo FE observations and open current-image gates are documented in
  `ASK2-JUMBO-MTU-PLAN.md`. CPU SG reassembly is distinct from the FE-hit path;
  WGFP's sink releases non-contiguous descriptors, not evidence of WireGuard jumbo
  safety. Change MTU only disengaged, match endpoints, restore 1500 on exit/abort.
  Do not revive order-1 pools.
- MTU-shrink fragmentation retains F-262's owned frag-info and RX triple:
  params misc `|=0x40000000`, RCMNE `0x0e`, RFENE `0x22`, readback and reverse
  restoration. Commit `d5b0d358` (2026-11-23) restored `ask.ipv6_hw_frag=1` as
  the default for vendor NXP ASK PPPoE IPv6 line-rate parity (`9.23 Gbit/s` HW
  vs `5.23 Gbit/s` SW); `ask.ipv6_hw_frag=0` remains the RFC 8200 /
  software-PMTUD opt-out, and switching `1->0` performs serialized
  (`ask_killswitch_mutex`), synchronous fail-closed SW
  (`nf_flow_table_revoke_match` via patch `155`) + HW withdrawal (blocking
  re-enable with `-EBUSY` until disable settles; host-gated in
  `tests/ask_nat_frag_kill_switch.py` and `tests/ask_t1_lifetime.py`).
- Per-flow MURAM allocation is zero in the production ehash path. Do not
  revive archived allocators or CC-tree scale-out without a measured need.
- IPsec starts AES-CBC-SHA256; AES-CTR-SHA256 is a later suite. GCM remains
  refused for CAAM A24a. XFRM owns keys/lifetimes; no secrets in diagnostics.

## 3. Execution order

This order is safety-first, not a claim that every prerequisite has passed.
Existing evidence and the G identifiers below remain authoritative for their
individual gates; historical board/image results are not current-image proof.
Work may proceed in parallel only where it does not bypass a named dependency.

| Priority | Work | Exit / dependency |
|---|---|---|
| 1 | **Policy change and revocation** (G3, G7; §3.1.1) | **Cold-boot DUT verified for G3 & global flush (`2026.11.21-1724-rolling`, `943610c1`, patch `155`):** `ASK_CMD_FLUSH_FLOWS` NAT-preserving SW+HW revocation (`policy-epoch` bump, `revoke-state=2`, 0 retr), G3 wire-level blackhole route drop (`0/0` wire pkts on GEN2, closing `XMIT_DIRECT` stale-route forwarding), and `a14-neigh` v4/v6 (0 stale frames). **Still open:** persistence across restarts, request-to-containment leakage measurement, and G7 Suricata approval barrier. |
| 2 | **FE/QMan/DPAA/CAAM lifecycle** (T1–T6, §4.9) | **CLOSED on cold boot (`2026.11.24-1847-rolling` `75f93351` & `2026.11.25-0736-rolling` `1a2bde72`):** `testrig-port-loop.sh` 100-cycle churn PASS on BOTH `eth3` and `eth4` (`failures=0`, MURAM `58764`, `pcd-snapshot diff` `[OK]`, `0` kernel errors), PPPoE `CYCLES=20 MODE=mix` + `MODE=kill` PASS (`0` failures), WGFP 600 s soak PASS (`0` failures, exact 0-buffer BMan drift), T6 closed by operator decision (A3), and **T2 live-load disengage + `ask.ipv6_hw_frag 1→0→1` live toggle PASS** on cold-booted `2026.11.25-0736-rolling` (`1a2bde72`, `nf_flow_table_fence_begin()/synchronize_rcu()/nf_flow_table_fence_end()` in `ask_flow_port_withdraw()` and `ask_flow_v6_frag_flush_sync()`: 5 cycles under active `iperf3 -P 4 --bidir` + 3 IPv6 cycles, `0` `-EBUSY`, `testrig-ask2-bridge.sh MTUS="1500 9000"` PASS, `ask-check` `47/49 OK, 0 FAIL`). |
| 3 | **IPv6 fragment-ID safety and WireGuard exposure** (§3.1.1) | **Source + CI host gates + cold-boot WGFP 600 s soak PASS (`2026.11.24-1847-rolling`, `75f93351`):** `d5b0d358` restored `ask.ipv6_hw_frag=1` default (with `0` opt-out + synchronous SW/HW revocation under `ask_killswitch_mutex`, live-toggle verified `1a2bde72`); `dpaa_wgfp.threaded=1` and `wireguard.wgfp_rx_fast=2` (WGFP-v2 confirmed TX slots `F-322`, out-of-place DMA-safe `f->buf`, `WGFP_STUCK`, `dpaa_wgfp_port_quiesce`, `dpaa_wgfp_policy_revoke`). Cold-boot `testrig-wgfp-soak.sh soak` (`DUR=600`) passed `0` failures (`4.497 Gbit/s`, BMan `eth3 1361==1361` / `eth4 1393==1393`, `0` `xmit_fail`/`xmit_ern`, `fe_flow=0`, `pcd-snapshot diff` `[OK]`). **Still open:** long multi-hour spread+P6 soak against the historical 1-in-57 wedge (§5). |
| 4 | **Existing-path acceptance** | **Cold-boot DUT verified (`2026.11.21-1724-rolling`, `2026.11.24-1847-rolling`, `2026.11.25-0736-rolling`):** full 16×6 (96-cell) `REPS=1` matrix passed within `-1.85%`..`+0.5%` of `2026.11.23-0813-rolling` and beat device B on 12/13 non-WG bidir rows plus all 18 WG cells; `F-325` `fman_memac` allmulti IPv6 ND fix PASS; T2 live-load disengage + `testrig-ask2-bridge.sh MTUS="1500 9000"` PASS; `testrig-a14.sh` 7/7 incl. **NAT44 FIN (`NAT=1`)**; `testrig-port-loop.sh` 100-cycle churn PASS on `eth3` + `eth4`; **R4** `testrig-udp-churn.sh` PASS v4 + v6 (`N=500`, `0` live flows reaped over 150 s HOLD); **G8** `ask.max_flows` overflow PASS (`max_flows=200`, 100 HW / 20 SW, `0` evictions); PPPoE `CYCLES=20 MODE=mix` + `MODE=kill` PASS; **vyos-1x T3871 naming-store upgrade check** PASS (`/config/interface-mapping.json` present, `eth0`=`1ae8000`, `eth3`/`eth4`=SFP+, no `hw-id` in `config.boot`). **Still open:** PPPoE A8 (10,000-cycle soak / G2 parity), T-M6-A4 fault injection, bridge B2/capacity/B7b parity, T3871 fresh-USB-install check, and remaining scaling/matrix gates (`ASK2-FLOW-SCALING-PLAN.md`, `ASK2-PERF-MATRIX-PLAN.md`, `TREX-NDR-PERF-PLAN.md`). B7b passed the cold-boot 2026-10-20 silicon and regression gates on `.155`/0326, commit `1e845e2d`. |
| 5 | **Useful observability and shaping** | **Telemetry Phase 1-A CLOSED on cold boot (`2026.11.25-1626-rolling`, CI `45653691735`, `a4ac4ecd`+`58096891`) + RFC 7011 IPFIX MVP live-verified:** `first-seen-ns`, `nat-flags`/`nat-src-ip`/`nat-dst-ip`/`nat-sport`/`nat-dport`, nested `ASK_INFO_ATTR_FALLBACK` (8 per-cause SW-fallback counters), and VyOS CLI (`show offload flow`, `show offload config`, `show interfaces ... offload ask flows`) cold-boot verified across plain IPv4, NAT44, NAT66, and `nat44_offload=0` (`unsupported-action=8`, `ask-check` `47/49 OK, 0 FAIL`). `board/scripts/ask-ipfix-exporter.py` (`/usr/local/bin/ask-ipfix-exporter`) live-verified over UDP against a strict RFC 7011 collector (Templates `256`/`257`/`258`, NAT44 + NAT66, `0.000%` delta/total drift, `flowEndReason=3` EOF, `sampling=0` + fallback options). Phase 0 Q2 closed (**NO** — silicon sFlow packet sampling out of scope); Option A `nf_conntrack_acct=1` live-verified; F-315/`720ccfb5` batched stats scan and `ask_genl.c` per-op hardening (`20784423`) shipped (`ASK2-SILICON-TELEMETRY-PLAN.md`). Scope G10 CEETM shaper/FQ coexistence independently; implement after G4 where classifier coexistence requires it. Fairness/AQM is a separate outcome. |
| 6 | **Inspection and flood resilience** | **G7 Track 0 (D8) shipped and live-verified PASS on device A (`2026.11.27-0330-rolling`, `380a10b3`, CI `45934489997`; `vyos-1x-062`, `ask_inspection_guard.py`, `show_offload.py`, `bin/test-g7-track0-guard.py` `14/14`):** rejects silent bypass between passive `service suricata` (`A1–A3`) or forward-hook `firewall ... action queue` (`B1–B3`) and ASK2 HW offload / flowtables across all commit orderings unless explicit override (`allow-offload-bypass` / `allow-queue-offload-bypass`) is set, and surfaces active overrides in `show offload config`. Optional shunting (Track 1/2) still requires E1 + §3.1.1 contract. Measure and bound control-plane and established-flow survival under approved workloads; no ingress-policer flood. |
| 7 | **IPsec and demand-driven breadth** | Tier 1 reboot-clean passed (2026-10-21; routed/IPv6/SEC-QoS measurements remain); scoped Tier 1.5/Tier 2 only after shared safety gates; G4 production dispatch before mixed-profile features that actually require it. IRB, multicast, tunnels, QinQ and relay follow explicit deployment need and their own gates. |
| 8 | **Distribution completeness and release contract** (§1.3; §4.10 workstreams A, B) | Packaging and CI only: no dataplane or silicon change, so it bypasses no named dependency and runs in parallel with rows 1–7. Exit: Jool, RTSP and NetFlow present and board-verified on the exact ISO; required-package and image-manifest gates fail a deliberately incomplete build; no publication without exact-ISO qualification. |
| 9 | **Reliability, head-to-head evidence and claim reconciliation** (§4.10 workstreams D, F) | The SGMII link-loss soak (T-OA-D1) is a release blocker and is not gated by rows 1–7. The same-rig comparison against the NXP-vendor VyOS image follows row 4 and workstreams A and B. No "over and above" claim before the §4.10 exit criteria all pass on one qualified ISO. |
| 10 | **R&D edge channel** (§1.4, §4.11) | CI, porting and build-only work runs in parallel with rows 1–9. Edge board time never displaces T-OA-D1 to D4 or any release-blocking gate, and no edge result substitutes for a release gate. Exit: the §4.11 edge exit criteria; promotion to the release line only through T-EDGE-Q4. |

Current pps, scale, latency, soak and same-rig vendor comparisons follow the
relevant correctness gates; historical results are not substituted for current
acceptance. Phase 2 consolidation, VPP ZC and upstream preparation are separate
tracks and must not obscure safety blockers. Verify vendor-board availability
and rig configuration at execution time. Each silicon step needs its own reviewed
change, CI image and cold-boot gate under §6.

### 3.1 Vendor-gap implementation order and dependencies

The G rows retain the existing work and evidence, not a second priority order.
G1 and G2 have partial hardware evidence; G3 is not a complete policy-revocation
mechanism. G4 (`F-323`) and G5b (`F-324` + `ask.ko irb_mixed_profile=1`) have
cold-boot silicon validation on `device-a` (`6.18.65-1-vyos`); mixed routed/ESP (G9)
and B7b paired parity remain open. G6's routed single-OIF
work does not require G5, while bridge replication may. G10 preliminary egress
shaper/FQ scoping may proceed independently; retain G4 before implementation
where policer, RSS or other mixed-class coexistence needs dispatch. Prove the
actual dependency and how offload and ordinary TX FQs share the shaper.
G8's implemented budget still needs its acceptance gate. G11, G12, G13 and G14
remain conditional work, not release claims. The 2026-10-29 review §13 records
paired `device-a`/`.70` unicast, NAT, routed VLAN, PPPoE and HW-fragmentation
parity for those tested cells, not all current acceptance. On 2026-10-29 `device-a`
A14 IPv4/IPv6 passed 10/10 and F-266 passed N=300 IPv4/IPv6 with and without
reuse; NAT44 FIN remained unmeasured. See `ASK2-VENDOR-ASK-REVIEW.md`
for the R6–R13 evidence and §4 for feature-specific gates.

```mermaid
flowchart TD
    G1["G1 R10 one-line enable"]
    G2["G2 PPPoE over VLAN"]
    G3["G3 R11 dependency retirement audit"] --> G4["G4 multi-table dispatch"]
    G5a["G5a routed ingress to bridge member"]
    G4 --> G5b["G5b full mixed-profile IRB"]
    G3 --> G6["G6 multicast"]
    G5b -. "bridge replication only" .-> G6
    G1 --> G7["G7 Suricata flow shunting"]
    G3 --> G7
    G8["G8 R9 admission budget"]
    G4 --> G9["G9 IPsec ESP Tier 2"]
    G10scope["G10 egress shaper/FQ scoping"] --> G10["G10 CEETM implementation and coexistence"]
    G4 -. "where dispatch is required" .-> G10
    G4 --> G11["G11 tunnels 6in4/4in6"]
    G2 --> G12["G12 QinQ and DSCP to PCP"]
    G13["G13 R7 step 2 degraded mode"]
    G14["G14 R6 PPPoE concentrator MAC"]
```

| Step | Work | Why here | Gate / exit | Owner |
|---|---|---|---|---|
| G1 | **R10 one-line enable.** `offload ipv4\|ipv6` generates a hidden flowtable and an early offload rule for the armed ports. Excludes the FTP, SIP and PPTP control ports by default. **HW-verified 2026-10-30 (image 2026.10.30-0153): 20/20 HW with the auto flowtable only, no user `FT`.** **Exclusions HW-verified 2026-10-30 (1612):** with the auto chain active, iperf3 to TCP 21 and TCP 1723 stayed in software (`hw=0`, 1.5 Gbit/s) while port 5201 offloaded (`hw=2`, 8.6 Gbit/s). TCP 5060/5061 SIP added to the exclusions 2026-10-30 (patch 058, probe 44/44 ok; HW check pending the next image). R9 admission budget (`ask.max_flows`, default 262144 since 2026-10-31 (was 32768, which capped HW share at 32768 / (2 x flows)), 0 = unlimited, reported in `get-info max-flows`; over-budget inserts return `-ENOSPC` and stay in software) and the opt-in `kasan` build input (R14) are implemented, not yet board-tested. R13: engaged ports read `FMBM_RIM=0x60000000`, `FMBM_RPSO=0x60`, same as the vendor (see `arch/fman-microcode-210-programming-reference.md`). G2 PPPoE-over-VLAN quick cells 2026-10-30: down 9.33, up 9.35 Gbit/s, HW. R8 stats-cost measurement not run (needs a 16k-flow generator). A user `firewall flowtable` on the same ports suppresses the auto chain by design. One unexplained DUT hang (no oops, log silent) followed the first port-21 run; three repeats, including the original 2-stream 12 s run, did not reproduce it. | vyos-1x only, small, no silicon. The auto chain removes the earlier need for a hand-written rule; G7 needs a safe admission hook. | Fresh config with only `offload ipv4 ipv6` passes the quick matrix as HW. `delete … offload` removes the rule and flowtable. The exclusions are verified with an FTP control session (SW). | **Implemented 2026-10-29** in `data/vyos-1x-058-offload-auto-flowtable.patch` (generated `VYOS_FLOWTABLE_ASK_AUTO` + `VYOS_ASK_AUTO_FORWARD` at `filter + 10`; patch-rot probe 44/44 ok; nft syntax validated in a netns on `device-a`). HW gate was pending at the time of implementation; later 0153 evidence is above. **Fix 2026-10-30:** the first board test (image `2026.10.30-0005`) was 10/10 SW with the `flow add` counter at 0. VyOS conntrack is opt-in: `system_conntrack.py` sets `FW_CONNTRACK` to `return` unless a firewall rule uses state, so PREROUTING ends in `notrack` and the generated rule never sees an established flow. Patch 058 now computes `ask_auto_families` (families with an engaged, enabled port outside a user flowtable) and sets `{family}_firewall_action='accept'`. Hot-patched on `device-a`: **10/10 HW at 9.1–9.4 Gbit/s** (`quick-20261030-0141.csv`). `ASK2-VENDOR-ASK-REVIEW.md` R10 |
| G2 | **PPPoE over VLAN** (T-M6-SP4). Decap and encap of PPPoE inside an 802.1Q tag on the WAN port. **Implemented 2026-10-29** (`ask_flow_cookie_pppoe()` VID, POP/PUSH cross-check, kernel fixup F-272 for the 0x42 inner EtherType). **HW gate PASSED 2026-10-30 (`device-a`, image 0153, PPPoE on `eth3.30`, gen1 `pppoe-server` on `enp1s0f0np0.30`):** quick cells pppoe-down/up v4/v6 all HW at 9.20-9.34 Gbit/s (`hw_ratio` 1.06-1.13). Wire capture shows `vlan 30, p 0, PPPoE S [ses 0x1] IP`. Still open: paired parity cell against `.70` and a churn/exhaustion pass. Rig and DUT config reverted afterwards. | Common ISP access topology. The existing key already holds VID and SID, so the work is in the AD/encap path, not the classifier layout. | Wire capture of tag+PPPoE headers. HW hit both directions. Paired parity cell against `.70`. A churn and exhaustion pass. | PPPoE plan |
| G3 | **R11 dependency retirement audit.** **Historical 2026-10-29 status:** audit done (§3.2); later route/rule and MTU/MAC hardware results follow, with incomplete withdrawal cases tracked in T1. Builds an event table against the vendor's (neighbour, route prefix, MTU/carrier/MAC, upper-device, FDB move/age, bridge VLAN, rule add/delete) and fixes each missing notifier. **2026-10-30:** eth3 MTU toggle mid-flow inconclusive (stayed HW, only REPLACE dedup lines); **Route retirement HW-verified 2026-10-30 (0153):** a blackhole /32 added mid-flow took `hardware-backed` flows 8→0 (log `route change, removed 4 HW flow(s)`) and they were not re-offloaded. The stock SW flowtable (xmit DIRECT skipped the dst check) kept forwarding the flow on the old route. Rule add/del HW-verified (`route change, removed 8 HW flow(s)`). **MTU/MAC retirement FAILED on 0153 and root-caused 2026-10-30:** `ask_devchg_collect()` skipped records with `!key.l3_proto`, but `ASK_FLOW_L3_IPV4 == 0`, so every IPv4 record was skipped. Fixed by testing only `l4_proto`, like the other collectors. **HW-verified 2026-10-30 on `2026.10.30-1612`:** under a live 4-stream flow, eth3 MTU 1500→1400→1500 and eth4 MAC change and revert each logged `device MTU/MAC change, removed 8 HW flow(s)` and the flows re-offloaded (hw=8 within 2 s). **Source + CI host gates + cold-boot DUT wire-level verification PASS 2026-11-21 (`device-a`, `2026.11.21-1724-rolling`, `943610c1`, patch `155`):** `dst_cache`/`dst_cookie` moved outside the `XMIT_DIRECT` union, G3 FIB/DEV/FDB/neigh handlers revoke SW entries before HW retirement, and `ASK_CMD_FLUSH_FLOWS` invokes NAT-preserving `ask_flow_policy_revoke()`. On cold boot: mid-flow `blackhole 10.99.2.113/32` revoked SW+HW (`dump-flows []`, conntrack `[ASSURED]`, GEN2 wire `tcpdump` 0/0 pkts over 2 s, auto-re-offloaded on delete); `ASK_CMD_FLUSH_FLOWS` retired SW+HW (`policy-epoch` +1, `revoke-state=2`, 0 retr); `a14-neigh` v4/v6 PASS (0 stale frames). | A stale HW or SW flowtable entry forwards silently. IRB (FDB moves), multicast (MDB changes) and Suricata revocation all depend on it. | Core G3 route/neigh/MTU/MAC + `ASK_CMD_FLUSH_FLOWS` wire-level revocation verified on cold boot (`943610c1`); request-to-containment leakage measurement, failed-delete fault test, and restart persistence remain under §3.1.1 / G7. | `ask_neigh.c`, `ask_flow_offload.c`, patch `155`, R11 |
| G4 | **Multi-table dispatch (T-M6-DISPATCH).** More than one key profile and table per port, so L2, routed and ESP classes can coexist. **Historical 2026-10-29 status:** no silicon proof yet; the proposed LCV approach and first rig experiment were superseded by the 2026-11-09 proof below. **Silicon proof 2026-11-09 (§3.3): dispatch works without any LCV change.** A soft-parser routine that writes `$nia = 0x480300 \| scheme` (KeyGen, AC_CC, KG-direct) sends one protocol class to its own scheme; that scheme's CCOBASE selects its own row in the port's 256-byte RCCB scaffold. On `device-b` eth3, TCP (routed scheme, row 0), UDP (second scheme, row 1, HIT) and ESP (third scheme, row 2, 38-byte table, MISS to the PCD FQ) ran concurrently; restore left `pcd-snapshot diff` clean. **Kernel implementation (`F-323`) landed and cold-boot silicon-verified 2026-11-24 (`device-a`, `6.18.65-1-vyos`, `ff05607c`):** top-down secondary KeyGen schemes (`31` down), CCOBASE rows `1..3` inside per-port 256 B `scaffold_gro` (0 extra MURAM = `58764 B`), parser code RAM arena `[0x100..0x7fc]` with bidirectional HXS mutual exclusion, strict configure-before-enable attach/unwind, fail-closed dual-SYNC detach, and class-aware flow insert/delete/stats (`bin/test-f323-fixup.py`). Verified on silicon under G5b (`l2_cls=1`, `l2_sid=31/30`, `prs=0x100/0x130`, `pcd-snapshot diff` = 0 diffs on teardown, `ask-check` 47/49 OK, 0 FAIL). | Prerequisite for full mixed-profile IRB (G5b) and ESP alongside routed traffic (G9); G5a does not need it. The largest classifier change, so the S0 qdrant gate applies. | G4 kernel infrastructure (`F-323`) and G5b ETH-HXS coexistence verified cold-boot on `device-a` with byte-exact `pcd-snapshot` S1→S0 and baseline MURAM. Remaining: G9 ESP class consumer and full routed+VLAN+PPPoE+bridge coexistence matrix. | Bridge plan, §4.6 |
| G5 | **Bridge IRB, routed plus bridged on one port, PPPoE-session bridging** (T-M6-2). **Split 2026-10-29.** G5a (no dispatch needed): routed port → `br0` → member port. The ingress is a ROUTED port, so only the egress side changes. Resolve the neighbour on the L3 device (`br0`) and the egress port from the forward path (`out.hw_ifidx`), then enqueue to the member's TX FQ. The reverse direction stays SW until G4. G5b: the full IRB after G4. **G5a result 2026-10-30 (`device-a`, eth4 in `br0`):** no egress code was needed. The kernel's `nf_flow_table_path` already resolves `br0` to the member (`DEV_PATH_BRIDGE`, `xmit DIRECT`, `h_dest` from the FDB), and ask.ko enqueues to the member. unicast-v4 and unicast-v6 eth3 → br0/eth4 are **HW at ~9.4 Gbit/s**; the reverse stays SW (G5b). Added FDB retirement: `ask_bridge_fdb_notifier` calls `ask_flow_fdb_change()`, which retires every routed record whose next-hop MAC moved to another port or was deleted ("bridge FDB change" log). Compiles clean; HW test needs a signed image. **G5a HW-verified 2026-10-30 (0153):** unicast v4/v6 into `br0` HW; FDB delete mid-flow logs `bridge FDB change, removed 8 HW flow(s)` and re-offloads. **G5b implemented (`F-324` + `ask.ko irb_mixed_profile=1`) and cold-boot silicon-verified 2026-11-24 (`device-a`, `6.18.65-1-vyos`, `ff05607c`):** ETH HXS (slot 0) DA-MAC exclusion soft-parser (1–2 unicast router MACs stay on row-0 50 B ROUTED table; other frames set `$nia/$hpnia = 0x480300 \| sid` + `CLM; JMP RETURN_HXS` to secondary 16 B `L2_DA` class table while preserving hard-parser VLAN `TCI1`/EtherType extraction), with atomic in-place `fman_pcd_fe_class_update_macs()` on `NETDEV_CHANGEADDR` and G4/L2 mutual exclusion. Cold-boot `device-a` results (`eth3 <-> br-g5b/eth4`): IPv4 IRB up `8.65 Gbps` / down `8.64 Gbps` / bidir `16.48 Gbps`, IPv6 IRB bidir `14.31 Gbps` (`l2_spc` delta = 0, F-266 FIN punt `active_records=0`), untagged L2 bridged `17.25 Gbps` bidir (`30 µs` RTT), VLAN-200 tagged L2 bridged `18.20 Gbps` bidir (`28 µs` RTT), `NETDEV_CHANGEADDR` in-place MAC update, `bridge_offload` `1→0→1` toggle, and teardown `pcd-snapshot diff` = 0 diffs. Bridge-leave teardown also exposed and A/B-proved an upstream `fman_memac` bug (`memac_set_allmulti(false)` clearing active `multicast_addr_hash` buckets, breaking IPv6 ND after leaving a bridge); fixed in `F-325` (`75f93351`, `bin/test-f325-memac-allmulti.py`) and **cold-boot silicon-verified PASS 2026-11-24** on `device-a` (`2026.11.24-1847-rolling`, `allmulticast on->off` and `br-f325` join→leave + full ND flush: 0% loss, `router REACHABLE`). | The main LAN topology on a VyOS gateway. G5a, G5b, and F-325 are now silicon-verified on `device-a`. | G5b bidirectional IRB, untagged + VLAN-tagged L2 bridged coexistence, `NETDEV_CHANGEADDR`, S1→S0 teardown, and `F-325` bridge-leave IPv6 ND verified cold-boot on `device-a`. Remaining: PPPoE-session bridging and B7b paired parity. | Bridge plan |
| G6 | **Multicast** (T-M6-MC): IPv4/IPv6 routed multicast and MDB-owned replication. **Design note 2026-10-29:** the nft flowtable never carries multicast; ipmr forwards it. The control source is therefore the FIB notifier's `RTNL_FAMILY_IPMR`/`IP6MR` MFC and VIF events, which the G3 notifier already receives and ignores. G6a: a single-OIF (S,G) record using the routed key and no replication. G6b: N-OIF replication, which needs an FMan replicator or a fan-out FQ primitive, proven on the rig first. **G6a scoping 2026-10-30: deferred, not a same-day item.** The ehash key is an exact 5-tuple, but an MFC entry is only (S,G) plus an OIF list, so one MFC event cannot become one record. G6a needs (1) per-stream learning from the datapath (a forwarded-multicast hook that sees the ports), (2) its own record table and ageing, since there is no conntrack or flowtable cookie, (3) retirement on MFC delete, OIF change and IGMP/MLD leave, (4) the mapped multicast MAC (`01:00:5e`/`33:33`) as the rewrite destination, and (5) a rig with a PIM or IGMP-proxy config and a multicast source and receiver. | IPTV use case. Routed (S,G) uses the existing routed key; replication into a bridge needs G5's IRB path. | Join/leave/retire tests with a live stream. Replication count matches the MDB/MFC. | T-M6-MC |
| G7 | **Suricata inspection and optional flow shunting.** **Track 0 (D8) commit-time guard + `show offload config` status shipped and live-verified PASS on device A** (`2026.11.27-0330-rolling`, `380a10b3`, CI `45934489997`; `data/vyos-1x-062-suricata-offload-bypass-guard.patch`, `data/vyos-1x-files/python/vyos/ask_inspection_guard.py`, `show_offload.py`, `bin/test-g7-track0-guard.py` 14/14, live `A1–A3` + `B1–B3` PASS). Native passive IDS does not authorize flows; a limited NFQUEUE prototype is not production admission or revocation. Optional prefix shunting (Track 1/2) requires E1, an explicit owned approval, a proven serialized verdict/admission fence, policy epoch and the withdrawal contract in §3.1.1; elapsed time, stream depth, generic bypass or no alert alone is not approval. | G1 supplies a possible integration point; G3 event retirement alone does not prove policy revocation. Both software and hardware flowtable bypasses matter. | Track 0 closed on device A; Track 1/2 follow the companion plan's tracks and safety gates. Until proven, shunting stays disabled; stale retained flows are reported uninspected, not silently called revoked. | `ASK2-SURICATA-OFFLOAD-PLAN.md` |
| G8 | **R9 admission budget.** Implemented `ask.max_flows` default is 262144 directions since 2026-10-31; 0 means unlimited. **Cold-boot DUT verified PASS 2026-11-25** (`device-a`, `2026.11.24-1847-rolling`, `75f93351`): with `max_flows=200` (100 bidir flows), Phase 1 installed 200 HW records; Phase 2 (+20% overflow = 20 extra bidir flows) kept `PHASE2_HW_RECS=200` (`CT_HW=100`, `CT_SW=20`), `0` Phase-1 evictions, `100/100` base + `20/20` overflow delivered bidirectionally; restore to `262144` + flush returned `END_RECS=0`, MURAM `58764`, `0` kernel errors. | Validate the actual configured ceiling before capacity claims; over-budget inserts must remain in SW without evicting established owners. | **Closed on cold boot (`2026.11.24-1847-rolling`).** | `ask.ko`, R9 |
| G9 | **IPsec ESP Tier 2.** The FMan→CAAM→FMan path, starting with AES-CBC-SHA256, IPv4/IPv6 tunnel mode, SA lifecycle, ESN/anti-replay, rekey and NAT-T. GCM stays refused (CAAM A24a). | Largest remaining parity item. ESP coexisting with routed traffic needs G4. | IPsec plan Tier 2 gates. Paired throughput against `.70`. Reboot-clean. | IPsec plan, T-M6-4 |
| G10 | **QoS on offloaded traffic** (T-M6-QOS): **Phases 0–3, Phase 4a + A460, A458, and Phase 5a/5b COLD-BOOT PASS on `device-a`** (`4ec2fb73` / `b20fefc5` / `fc37476d` / `82bb3111` + `42af205b`, `2026.11.27-0008-rolling`, CI `45914915571`). Phase 1 (`F-327`): shared SW+HW CEETM shaping (Two-LFQ-per-CQ, frame-mode CCGR, synchronous PRE/POST quiesce, `cake` SW-qdisc guard). Phase 2 (`043d0bb3` + `b20fefc5`): 2-level `LNI -> Channel -> 8 strict-priority CQs 0..7`, `noqueue` VLAN offload (`9.39 Gbit/s`), VyOS `set qos policy shaper <name> offload` CLI (`vyos-1x-061`), `skb->mark` / `ct->mark` steering, strict-priority CQ 0 preemption, 335 ms live mid-flow bandwidth rebuild. Phase 3 (`F-328`, `fc37476d`): single-port MURAM DSCP→CEETM CQ (`cdx_muram_memory_cmn_db_t`, `word2 |= 0x01 << 24`), `skip_sw`/dual-stack/conflict/`-EBUSY` guards, unmarked UDP/ICMP/TCP DSCP preemption, single-flow dynamic mid-stream `setsockopt(IP_TOS)` flip, `ct->mark` > DSCP precedence, and clean `eth3 -> eth4` singleton handoff. Phase 4a + A460 (`F-329`): `HWP -> PLCR -> downstream` (`fmbm_rfpne = 0x004C0000`) across `S0 <-> S1` with `mtu + VLAN_HLEN` (`FLS_L2` excludes FCS: `mtu 1514` passed 3/3 1518B 802.1Q VLAN pings, `mtu 1500` dropped 5/5; bounded `20kbit/40kbit` exact 1:1 `Sent hw 10, dropped 3`). **A458 + Phase 5a (`F-330`):** plain/no-confirm TX FQ drain + `ceetm_tx_paused`/`smp_mb()` guard, frame-mode CCGR WRED (`TC_SETUP_QDISC_RED`), `red+ecn` blocked (`rc=-95`), A/B under 4-stream 500M saturation cut avg ping RTT **3.6×** (`5.994 -> 1.683 ms`, max `6.543 -> 1.903 ms`) at `470 Mbit/s` with `qman wred +10,262` and `cg_tdrop +0`. **Phase 5b (`F-331`):** 8-CQ WBFS Group A (`CQs 8..15`), opt-in `ceetm_wbfs_hash` (`0` = 100% tenant isolation in `defcls`, `1` = 8-flow spread across 4 CQs within ±0.8% and 167× fewer retransmits `60,616 -> 363`), live `quantum 10->30` exact `3.00:1.00` steady-state UDP ratio (`358` vs `119.5 Mbit/s`), and full composed "CAKE-Lite" stack (DSCP 46 EF `0.305 ms` avg `0%` loss + BE WBFS+WRED `1.750 ms` avg `0%` loss, `qman wred +6,059`, `cg_tdrop +0`, `ask-check` `47/49 OK, 0 FAIL`). | Phases 0–3, 4a+A460, A458, 5a/5b, and VyOS CLI (`vyos-1x-061` + `25351a66`) closed on device A. | Optional follow-up: Phase 4b (`QM_EXPT_RATE` exception policer / `PREEMPT_POLICE_PKT`). True `cake`/sojourn-AQM stays in SW via SW-qdisc guard. | `ASK2-QOS-CEETM-PLAN.md`, T-M6-QOS |
| G11 | **Tunnels 6in4 and 4in6** (T-M6-SP5). Other modes only with vendor datapath proof. | Separate key class, so it needs G4. | Forward, inverse and fallback gates. Paired parity if the vendor offloads them on `.70`. | T-M6-SP5 |
| G12 | **QinQ / 802.1ad and DSCP→PCP** (T-M6-VLAN2). | Extends the VLAN key after G2 settles the VLAN plus encapsulation path. | Stacked-tag wire capture plus a HW hit. Routed PCP≠0 fallback proven. | T-M6-VLAN2 |
| G13 | **R7 step 2: degraded mode** (disengage to RSS, settle, re-engage with a rate limit). | Only after F-271 counters show a recoverable sync-timeout class in the field. Step 1 shipped in image 2026.10.29-2253. | Model test, then a live sync timeout recovered without a cold boot. | R7 |
| G14 | **R6: PPPoE concentrator MAC in the key.** | Deferred: residual risk accepted unless the WAN-segment threat is taken into scope. Uses the last 6 key bytes (56 = KeyGen maximum). | R6 plan in the review §10. S0 qdrant gate. | R6 |


### 3.1.1 Safety-first work contracts

1. **Policy revocation and containment.** Define owner, connection incarnation,
   namespace/zone, NAT mapping, policy epoch, direction and generation. On a
   policy change, stop new admission and fence REPLACE and deferred replay.
   Distinguish a request, `CONTAINED` by independently proven bidirectional
   quarantine, `RETIRED` after both records and in-flight work are settled, and
   `UNRESOLVED` on failure or uncertainty. Persist the fence, quarantine and
   unresolved ownership across relevant restarts until reconciliation or a
   proven reset. A conntrack deletion intentionally terminates a session and
   loses its NAT mapping; it is not hardware acknowledgement. A flowtable flag,
   forward-hook rule or asynchronous delete alone does not prove a live FE hit
   stopped. Specify and measure request-to-containment leakage, failures and
   concurrent adds/reuse in both directions. **Source + CI host gates (`943610c1`):**
   patch `155` and `ask_flow_offload.c` implement the global admission fence,
   NAT-preserving `nf_flow_table_revoke_match`/`all`, `ASK_CMD_FLUSH_FLOWS`
   revocation, and `policy_epoch`/`revoke_state`/`unresolved_flows` YNL
   telemetry (never claiming `CONTAINED` without independent quarantine);
   cold-boot DUT wire-level proof, leakage measurement, and restart persistence
   remain open. G3's historical route/device retirement observations do not
   substitute for that board gate; §4.9 T1 owns underlying teardown work.
2. **Lifecycle and release hold.** Close T1–T4 and relevant T5/T6, including
   failed deletes, asynchronous retirement, owner/FQ/netdevice and parent DMA
   lifetimes, global ordering and recovery. Use failing host models first,
   then independently reviewed, bounded silicon gates. No reclaim or re-admit
   while ownership is uncertain. A clean snapshot or injected timeout alone
   cannot prove all hardware paths or natural-timeout recovery.
3. **IPv6 fragment identity.** Concurrent oversize flows can reuse fragment
   IDs in FMan microcode and corrupt reassembly (§2, PPPoE plan). **Resolved
   and cold-boot verified (`d5b0d358`, `1a2bde72`, `2026.11.25-0736-rolling`):**
   `ask.ipv6_hw_frag=1` is the shipped default for vendor NXP ASK PPPoE IPv6
   line-rate parity (`9.23 Gbit/s` HW vs `5.23 Gbit/s` SW); `=0` remains the
   RFC 8200 / software-PMTUD opt-out, and `1->0` executes serialized
   (`ask_killswitch_mutex`), fenced (`nf_flow_table_fence_begin`/`end`),
   synchronous fail-closed SW + HW withdrawal (`tests/ask_nat_frag_kill_switch.py`,
   `tests/ask_t1_lifetime.py`, live `1->0->1` toggle verified under load).
4. **WireGuard safety.** **Core safety fixes and cold-boot 600 s soak PASS
   (`2026.11.24-1847-rolling`, `75f93351`):** `dpaa_wgfp.threaded=1` and
   `wireguard.wgfp_rx_fast=2` (WGFP-v2 confirmed TX slots `F-322`, out-of-place
   DMA-safe `f->buf`, `WGFP_STUCK`, `wgfp_obs` 30 s TTL + epoch,
   `dpaa_wgfp_port_quiesce(dev)` + `dpaa_wgfp_policy_revoke()`,
   `wgfp_counter_teardown_check`; host-gated `tests/wgfp_*.py` 104/104,
   cold-boot `testrig-wgfp-soak.sh soak` `DUR=600` 0 failures, exact 0-buffer
   BMan drift). Remaining: long multi-hour spread+P6 soak against the
   historical 1-in-57 FMan wedge (§5).
5. **Telemetry and inspection honesty.** Existing silicon counters, cached YNL
   snapshots and flowtable stats are partial infrastructure, not an exporter or
   complete visibility. First validate existing counters and cached stats for
   direction, reset/reinsert, polling lag, NAT identity and software fallback.
   Only then scope additional collection if needed. If an exporter is built,
   validate its coverage before claiming IPFIX accounting. Per-flow replication is not 1-in-N packet sampling; sFlow is
   blocked pending a demonstrated sampling mechanism. Passive IDS and inline
   queue coverage must identify exclusions; hardware and, for forward-hook
   NFQUEUE, software flowtable hits can bypass inspection. Prefix shunting
   deliberately leaves the approved remainder uninspected; no full-flow or
   detection-parity claim follows from a mark.
6. **Shaper and flood safety.** First inventory existing CEETM/tc behavior and
   trace both software and offload TX FQs into a common policy; compare shaped
   and unshaped controls, mixed traffic, rates, latency and rollback. Do not
   equate aggregate shaping with per-flow fairness, FQ-CoDel or AQM: establish
   separate measurable fairness and queue-delay/loss requirements, or report
   them unsupported. For flood resilience measure admission pressure,
   established-flow survival, punt load, queue drops and management latency;
   bounded tests require an approved recovery plan. The 2026-11-13 UDP
   elephant/ASSURED result is evidence for that tested churn, not general flood
   immunity. Never flood-test the ingress policer (§6).

### 3.2 G3 retirement audit (2026-10-29)

Each row is an event that can make a published HW record wrong, and what
retires the record. The vendor CMM listens for all of these. "Kernel" means
the flowtable itself sends `FLOW_CLS_DESTROY`. "ask.ko" means a notifier in
the module removes the silicon record. The 2026-10-29 audit below records
intended owners, not proof that each event settles or that software forwarding
and re-offload are safe after failure. T1 (§4.9) identifies later incomplete
withdrawals; the policy revocation contract in §3.1.1 takes precedence.

| Event | Stale state in the record | Retired by | Status |
|---|---|---|---|
| Route add, replace or delete | Egress port, next hop | ask.ko FIB notifier (`ask_fib_event`): revokes matching SW flowtable entries via `nf_flow_table_revoke_match()` before retiring routed HW records, coalesced over 50 ms; patch `155` also retains `dst_cache`/`dst_cookie` on `XMIT_DIRECT` for SW hook and GC `dst_check()` invalidation | **Source + host-gated (`943610c1`, patch `155`); board wire-gate pending** |
| Policy-rule add or delete | Any routing decision | ask.ko FIB notifier `FIB_EVENT_RULE_*`: removes every routed record | **Added 2026-10-29** |
| Neighbour MAC change or failure | `next_hop_mac` | ask.ko netevent `NETEVENT_NEIGH_UPDATE` (A14 rebuild) | Covered |
| Device down or unregister (port, VLAN vif) | Everything | Kernel `nf_flow_table_cleanup()` → DESTROY | Covered |
| PPPoE session down | SID, concentrator MAC | ask.ko `ask_pppoe_netdev_event` (ppp DOWN/UNREGISTER) | Covered |
| ppp MTU change | F-262 egress MTU | ask.ko, same notifier, `NETDEV_CHANGEMTU` on ppp | **Added 2026-10-29** |
| Port or VLAN vif MTU change | F-262 egress MTU | ask.ko `NETDEV_CHANGEMTU`: removes routed records whose ingress, egress or next-hop device is the device or its real device | **Added 2026-10-29** |
| Port or VLAN vif MAC change | `egress_mac` in `INSERT_L2_HDR` | ask.ko `NETDEV_CHANGEADDR`, same flush | **Added 2026-10-29** |
| Carrier loss without admin down | Nothing wrong; frames to a dead port drop, same as software | None needed | Parity |
| Bridge join or leave, upper change | Port role, VLAN records | ask.ko `ask_bridge_netdev_notifier` (CHANGEUPPER) | Covered |
| FDB add, move, age-out | Bridge egress port | ask.ko switchdev FDB notifier | Covered |
| Bridge VLAN, STP, flags | Bridge records | ask.ko switchdev blocking notifier | Covered |
| Firewall / policy change or explicit flush | Already-accepted flow keeps forwarding until revoked | `ASK_CMD_FLUSH_FLOWS` invokes NAT-preserving `ask_flow_policy_revoke()` (global admission fence + `nf_flow_table_revoke_all()` + HW retirement + `policy_epoch`/`revoke_state`/`unresolved_flows` in `ASK_CMD_GET_INFO`); implicit nftables firewall edits still rely on explicit flush or timeout | **Source + host-gated (`943610c1`, patch `155`); board gate pending** |
| `pppoe_offload`, `nat44/66_offload`, `ipv6_hw_frag` kill switches, port disengage | Records of that class | ask.ko flushers (`20784423` upgraded `nat44_offload`, `nat66_offload`, and `ipv6_hw_frag` to synchronous fail-closed withdrawal blocking re-enable with `-EBUSY` until settled) | **Source + host-gated (`20784423`); board gate pending** |

The new rows still need a HW gate. On `device-a`, change the eth3 MTU and then the
eth4 MAC under a running routed flow. Each change must log `device MTU/MAC
change, removed N HW flow(s)`. The flow must reoffload with the new MTU or
source MAC on the wire, with no stale-MAC frames in a capture. For routes,
add a more-specific static route to the flow's destination via a different
next hop under a running flow. It must log `route change, removed N HW
flow(s)`, and traffic must move to the new next hop within 1 s.

R8 (statistics cost at 8k/16k flows) and R13 (parser reach, `FMBM_RIM`) are
measurements, not features. Run them on the rig between steps whenever the
DUT is otherwise idle.

### 3.3 G4 dispatch silicon proof (2026-11-09)

**Question.** Can one engaged port run several KeyGen schemes, each with its own
key and ehash table, chosen per frame by protocol class? Every earlier attempt
selected schemes through the LCV/match-vector walk and failed. Narrowing
`pmda[].lcv` gave `NO_SCHEME` storms (2026-08-19). The LCV split then gave
`PRS_HDR_ERR`/`CLS_DISCARD` (2026-08-21). CC-tree group tables wedged under
`next_engine=3` (2026-10-03).

**Mechanism tested.** A soft-parser routine ends the parse with
`$nia = NIA_ENG_HWK | AC_CC | KG_DIRECT | scheme` (`0x480300 | id`). That is
the same encoding `FMBM_RFPNE` uses for a single-scheme port (arch reference §5).
KeyGen then runs that scheme directly, with no match-vector walk. Nothing else
changes: the port's routed scheme (lowest id, `mv=0`) still wins the walk for
every frame the routine does not touch, and `pmda[].lcv` stays at `0xffffffff`.
The class scheme's `CCOBASE` selects RCCB row `k`. Its node sits at `gro+16k`,
inside the port's existing 256-byte scaffold allocation, which ASK2 uses only
at row 0 since F-226.

**Rig.** DUT `device-b`, image `2026.11.08-2238-rolling` (6.18.60-vyos), cold
boot (smart plug, device 7). Generators: dell1/dell2 `n106` ports, eth3
`10.99.1.185`, eth4 `10.99.2.185`. Tool: `bin/g4-dispatch-probe.py` (`/dev/mem`,
with readback and a state journal for `restore`). Routine source:
`specs/reference/ask2-sp/g4_esp_dispatch.xml`, compiled by vendor `fmc --sp_only`.
The code was placed at parser bytes `0x100` and `0x110`, clear of F-266's
words at `0x040`–`0x0b4`. The parser was loaded with the RM PEN 1→0→1 rule.
Every step changed one variable:

| Step | Change on eth3 (hw port 0x10) | Traffic | Result |
|---|---|---|---|
| Baseline | none (routed scheme 3, row 0 `b2400000 f7100000 04bf080f 00000200`) | 200 ESP, TCP 1 Gbit/s, UDP echo 20k | ESP 200/200 forwarded, scheme 3 +201; TCP and UDP records hit in `fe_ehash_stats` |
| B | scheme 20 = RSS (`80500002`, fqb `0x200`) bound to port, `mv=0` | 200 ESP | scheme 3 +201, scheme 20 +0: the walk takes the lower id, as observed in 2026-08 |
| C | routine at label `0x80` (`$nia=0x480314`), `pmda[12].ssa=0x480` (IPsec HXS) | 200 ESP, TCP | scheme 20 +200 exactly, scheme 3 +2; ESP 200/200; TCP still HW |
| E1 | row 1 = copy of row 0; scheme 20 = routed key at CCOBASE 1 (`81000006`); UDP HXS `pmda[11].ssa 0x80000000→0x80000480` | UDP echo 20k and 60k at 20k pps; TCP unpaced | UDP 60000/60000 echoed, scheme 20 +60000, scheme 3 +0, eth3 record hit count rising (HIT through row 1); TCP 8.82 Gbit/s HW via scheme 3 |
| E2 | row 2 = node keysize 38 on the empty legacy 38-byte table (`a6400000 f7000000 04bf080f 00000200`); scheme 21 = 38-byte GEC key at CCOBASE 2 (`82000006`); routine at label `0x88` (`$nia=0x480315`), `pmda[12].ssa=0x488` | 200 ESP; UDP 20k | ESP: scheme 21 +200, MISS (word0 0b10 ENQUE) to `0x200`, 200/200 forwarded; UDP still row 1 HIT |
| Concurrent | all of E2 | TCP unpaced 12 s, UDP 40k at 10k pps, 300 ESP, together | TCP 8.84 Gbit/s HW, UDP 40000/40000, ESP 300/300; no `Err FD`, no error lines, MURAM used 58764 unchanged |
| Restore | `g4-dispatch-probe.py restore` | UDP, ESP | `pcd-snapshot diff` against the pre-test capture: OK. Behaviour back to baseline (scheme 3 takes everything) |

**What this settles.**
- Class selection needs no LCV, CPID or match-vector work. The soft parser
  already in production (F-266) can pick the scheme, and the routine for a
  pure dispatch is 4 words. This closes the open risk from T-M6-DISPATCH.
- Non-zero CCOBASE rows inside the per-port scaffold work alongside row 0, for
  HIT and for MISS, with different key sizes (50 and 38) on one port. Rows
  are `en_exthash_node` VARIANT B, the same species as row 0. They are not CC-tree
  group tables, so the `next_engine=3` wedge class does not apply.
- The scheme's own `kgse_spc` counts its class exactly, which gives a per-class
  observability counter for free.

**Not yet shown.** A HIT in a table that holds a different key layout (E2 was
miss-only; debugfs record insertion is refused while ports are armed, F-287).
The 2026-08-19 F-210/F-211 run showed a 38-byte HIT through a CCOBASE 1 node,
so this is expected to work. It needs a kernel producer to prove it. The test
also did not cover AH frames (same HXS), PPPoE-encapsulated ESP, or eth4.

**Production shape (next step, kernel code, S0 gate again).**
1. `fman_pcd` per-port class table: for each class `k ≥ 1`, allocate a KeyGen
   scheme with an id above the port's routed scheme. Allocate from the top
   (31 down), because the walk picks the lowest bound id and the routed scheme
   must keep winning for unclassified frames. Write mode `0x80000006 | k<<24`,
   the class key (GEC/EKFC), and bind it to the port partition. Allocate the
   class's ehash table and write node `gro+16k` with miss ENQUE to the port's PCD
   base. Read back every write, as F-008 requires. Disengage runs in reverse:
   unbind, clear the scheme, zero the row, free the table, so `pcd-snapshot` stays
   byte-exact.
2. Parser code is global but scheme ids are per port, so each (port, class)
   needs its own 4-word routine, or a routine that reads the scheme from a
   per-port parameter. Extend F-266's loader: one code arena, routines placed
   after the punt block, and per-port HXS attachments tracked like F-266's
   `saved_ssa`. HXS slots 5/6/10 already carry the TTL and TCP punt routines. A
   class that needs one of those slots (an L2 class on the ETH HXS, slot 0, is
   free) must be merged into that routine, not attached alongside it.
3. ask.ko gets class-aware insert and delete, with records going to the class
   table. The first consumers are the L2_DA bridge class (G5b, IRB: ETH-HXS
   routine `DA != port MAC → L2 scheme`) and the ESP class (G9).
4. Gates: the quick matrix stays 100 % HW with two classes engaged on one port;
   `pcd-snapshot` S1→S0 is byte-exact; MURAM is at baseline after disengage.
   Run a cold-boot repeat on eth3 and eth4.
5. **Status (2026-11-24):** items 1–3 landed in `F-323` (G4 multi-table dispatch
   in `fman_keygen`/`fman_pcd_kg`/`fman_pcd`), `F-324` (G5b ETH HXS slot 0
   DA-MAC exclusion with `CLM; JMP RETURN_HXS` and in-place
   `fman_pcd_fe_class_update_macs()`), and `ask.ko` (`irb_mixed_profile=1`).
   Cold-boot silicon verification on `device-a` (`6.18.65-1-vyos`, `ff05607c`)
   passed bidirectional IPv4/IPv6 IRB, untagged and VLAN-200 tagged L2 bridged
   traffic, `NETDEV_CHANGEADDR`, `bridge_offload` toggle, and byte-exact
   `pcd-snapshot` S1→S0 teardown (0 extra MURAM = `58764 B`). The upstream
   `fman_memac` `memac_set_allmulti(false)` multicast hash wipe found during
   bridge-leave teardown is fixed in `F-325`. The ESP class consumer (G9)
   remains open.


## 4. Open work program

### 4.1 Measurement and correctness

- **Vendor comparison:** the strict-mean FAIL cells (§1.1) stay open against
  historical OpenWrt/vendor data. Restore NXP ASK on a board before a
  refreshed comparison. Preserve raw data; no jitter or outlier trimming.
- **T-M6-SP3 / F-266:** establish and offload transit TCP; FIN and RST must
  reach conntrack while established data stays HW; test NAT44/NAT66 mapping
  survival and clean disarm snapshot.
  The dormant feature is verified to make no PCD writes while off; the live
  arm path and TCP parser attachment were readback-verified. Use real transit
  endpoints on `10.99.1.0/24` and `10.99.2.0/24`; an earlier attempted test
  had no transit traffic, empty ARP and zero flowtable counters, so it did not
  exercise the feature. Do not use a flood for this gate. Keep the historical
  2026-10-18 default-off test distinct from the later
  default-on implementation and passing results below; verify the current image
  and configuration before any further test. No software idle reaper: it cannot distinguish
  closed and quiet flows.
  **2026-10-18 cold-boot transit test (FAIL, `device-a`, `2012`, `6.18.55-vyos`):**
  after the approved hard power-cycle, root `ask-check` passed 36/36 and both
  routed directions passed. With `tcp_ctl_punt=N`, 300/300 sequential 20-KB
  TCP flows completed; at 125 s all 300 conntrack entries remained
  `ESTABLISHED`, confirming the baseline linger. With `tcp_ctl_punt=Y`, both
  RX ports logged the expected HXS slot-10 soft-parser attach/readback
  (`0x80000000 -> 0x80000420`), and 300/300 flows still delivered data, but
  all 300 entries remained `[HW_OFFLOAD]` with 600 ehash records after close.
  Thus the FIN-close gate did not pass; NAT44/NAT66 mapping tests were not run.
  The parameter was returned to `N`, test conntrack entries were deleted, and
  the final `pcd-snapshot diff` was clean with MURAM `used=52922` at baseline.
  **2026-10-20 root cause and silicon proof (`.156`, `0326`, cold boot).** The
  routine ran but set only HPNIA; the parser hands the frame on by NIA (parse
  result bytes 93-95), so it still went to KeyGen. With `$nia` added and the
  words loaded live, 50/50 transit flows closed, with no conntrack or ehash
  residue, and data stayed in the FE (spec
  `ask2-soft-parser-lcv-scheme-select.md` §6s). F-266 is rewritten as
  `fman_pcd_ctl_punt_set()` with the combined TCP + TTL program, and ask.ko
  `tcp_ctl_punt` now **defaults to 1**. The gate closes after the CI image
  repeats `f266.sh` N=300 on a cold boot. NAT44 FIN (the rig has no IPv4 NAT)
  and the CPS cost of SYN going to one CPU are still to measure.
- **A14:** TTL/hop-limit 0/1 must produce kernel ICMP time-exceeded;
  neighbour/route changes must not forward stale; no MURAM/DDR leak. Run the
  TTL/hop-limit boundary cases separately from F-266: test 0 and 1 for routed
  IPv4 and IPv6, verify ICMP time-exceeded reaches the source, and check that
  no stale hardware record remains after route/neighbour replacement.
  **2026-10-18 cold-boot A14 test (FAIL, `device-a`, `2012`, `6.18.55-vyos`):**
  from dell1 `.112` to dell2 `.113`, IPv4 TTL 0/1 probes matching a live
  `[HW_OFFLOAD]` TCP tuple returned ICMP type 11/code 0 from `10.99.1.185`.
  Ordinary IPv6 ping hop-limit 1 and an unmatched IPv6 TCP probe returned
  ICMPv6 time-exceeded, but matching TTL 0/1 TCP probes on a live offloaded
  IPv6 tuple returned no ICMPv6 response. During a paced IPv4 flow, replacing
  the `eth4` neighbour for `10.99.2.113` with a test MAC left 2 conntrack
  entries `[HW_OFFLOAD]` and 4 ehash records in place; dell2 RX advanced by
  5754 packets over 3 s, showing the old hardware forwarding continued.
  The real neighbour MAC was restored and ping passed. Test flows were removed;
  `tcp_ctl_punt=N`, MURAM `used=52922`, the ehash table empty, root
  `ask-check` 36/36 and `pcd-snapshot diff` clean at final verification. The
  kernel-path baseline passes, but IPv6 TTL and stale-neighbour safety remain
  open A14 failures.
  **2026-10-20 A14 re-measurement (`.156`, image `0326`, `6.18.57-vyos`,
  warm boot).** Each probe was 5 scapy TCP ACKs on the same 5-tuple as a live
  `[HW_OFFLOAD]` 5 Mbit/s iperf3 flow, dell1 to dell2.
  - IPv4 TTL 2 is forwarded with TTL 1. TTL 1 and TTL 0 are dropped silently:
    the DUT's `IcmpOutTimeExcds` stays 0. The 10-18 run on `device-a` saw ICMP
    instead; that discrepancy is unexplained.
  - IPv6 hlim 2 is forwarded as 1, hlim 1 is **forwarded as hlim 0**, and
    hlim 0 is **forwarded as hlim 255**. Microcode `UPDATE_HOPLIMIT` (0x29)
    decrements without checking and wraps, so an IPv6 routing loop between
    offloading routers never expires.
  - The vendor never relies on microcode for this check. In
    `dpa_app/files/etc/cdx_sp.xml`, the soft parser tests
    `ipv4.ttl`/`ipv6.hop` == 0 or 1 and sends those frames to the host
    (`nia=0x500002`) before the FE lookup. The TTL fix therefore depends on
    the same soft-parser load path that blocks F-266.
  **2026-10-20 `device-a` acceptance (image `1310`, `6.18.57-vyos`).** F-266
  transit PASS (300 flows, peak 25 `HW_OFFLOAD`/50 ehash, 0 after close,
  MURAM 52922, `pcd-snapshot diff` clean). A14 TTL/hop-limit PASS (v4 TTL 1/0
  and v6 hlim 1/0 return ICMP; TTL 2 forwarded). A14 stale-neighbour FAIL:
  after `ip neigh replace … lladdr 02:00:00:aa:bb:cc`, ~465 pkt/s kept going to
  the old MAC although the journal logged `stale-MAC rebuild … rc=0`. Root
  cause: `ask_flow_neigh_mac_changed()` rebuilt only the SW table and HW
  cookie; the ehash FE record carrying the L2 rewrite was never rewritten.
  Fix (uncommitted, not yet silicon-tested): the rebuild deletes the old FE
  record and `ask_neigh_republish()` re-inserts it with the new MAC, with
  rollback to the kernel path on failure. Re-run the stale-neighbour recipe
  on a build containing it. Deferred-insert paths (`PR14y`/`PR14z10`) call
  `ask_flow_insert_owned` without an FE insert; not yet audited.

  Stale neighbour: reproduced with `neigh replace` to a test MAC. 0 frames
  carried the new MAC; the journal logged `skip stale-MAC rebuild ...
  (destroyed/superseded)`. There were two root causes, both fixed in ask.ko
  and awaiting a CI build:
  1. `ask_flow_offload_replace()` claimed the generation before the
     egress-echo and dedup no-op returns. Each REPLACE reaches every bound
     block, so those callbacks pushed the generation past the installed
     flow's stamp, and the rebuild and pending replay skipped live flows.
     The claim now happens after dedup.
  2. The rebuild matched the 5-tuple dst on the physical oif instead of the
     resolved next hop on its neighbour netdev, so gateway-routed, NAT-reply
     and VLAN-push flows never matched. `ask_flow_key` now carries
     `nh_ip`/`nh_ifindex`; PPPoE-encap flows are excluded. The predicate
     `ask_flow_key_follows_neigh()` is pinned by KUnit
     `ask_flow_test_neigh_follow_nexthop`.

  **2026-10-20 TTL/hop-limit fix proven on silicon (`.156`, `0326`, cold
  boot).** The vendor's IPv4/IPv6 soft-parser checks, loaded live together
  with the F-266 TCP routine, punt TTL/hop limit 0 and 1 before KeyGen. IPv4
  TTL 1/0 and IPv6 hop limit 1/0 on a live `[HW_OFFLOAD]` tuple each produced
  10 ICMP/ICMPv6 time exceeded, TTL/hop 2 was forwarded as 1, nothing left
  with hop limit 0 or 255, and 715 MB of bulk traffic stayed in the FE. The fix
  ships in F-266 (IPv4/IPv6 HXS slots 5/6) behind ask.ko `ttl_punt`, default 1.
  It still needs the CI image and a cold-boot retest (`ttl0.sh` FAM=4/6).

  Harness: `ttl.sh`, `ttl0.sh`, `f266.sh`, `probe.py`, `neigh.sh`, `prsw.py` and
  `pmda.py`, kept in the session evidence folder.
  **2026-10-23 `device-a` re-run on image `2044` (`6.18.57-vyos`, `bin/testrig-a14.sh`
  ttl|neigh|f266, FAM=4|6).** A14 TTL/hop-limit PASS v4+v6 (10/10 ICMP; v4 showed
  9 once = kernel `icmp_ratelimit`; TTL/hlim 2 forwarded as 1; nothing with
  ttl 0 or hlim 0/255 reaches gen2). A14 stale-neighbour PASS v4+v6 (0 frames to
  the real MAC from +1 s to +3 s after `neigh replace` to a bogus MAC). F-266
  transit PASS with distinct tuples (100 flows, 0 `HW_OFFLOAD`, 0 ehash, MURAM
  52922). **NEW OPEN BUG, ASK-specific (disengaged 6/6 pass): 5-tuple reuse race.**
  When the client reuses the same source port within milliseconds
  (`REUSE=2`: v6 3/3 runs fail, v4 1/3; unforced v6 ~6/8, v4 0/8), the new SYN is
  punted and conntrack replaces the old entry, but the old ehash FE record is
  still installed, so the handshake ACK and data are hardware-forwarded; the new
  ct entry stays SYN_RECV, the server FIN is not de-NATed and the DUT answers
  with RST. Root cause: ct DESTROY to ehash removal is asynchronous. Fix
  direction: delete the live FE record synchronously on SYN/FIN/RST punt. Needs
  a kernel change, qdrant gate and CI; gates connection-scale claims alongside §4.1.
  **2026-10-28 RESOLVED:** patch fixes/140 (commit 562c0f59, ct LAST_ACK to TIME_WAIT on
  HW delete) on image `0209`: `REUSE=2 bin/testrig-a14.sh f266` FAM=4 and FAM=6, N=100
  both PASS (0 HW_OFFLOAD, 0 ehash, MURAM baseline, 0 kernel errors).
- **A2 / A13 / scale:** repeat 64-byte loss/rate and IMIX; connection rate
  with held sessions, 8,000-session bidirectional PDR, install rate and first
  insert latency; measure latency beside HW traffic. External 20k CPS and
  8k-session vendor benchmarks are targets, not same-rig evidence.
  Install target ≥2,370/s; first insert <2.6 s, per-flow engage target <100 ms.
- **A6 / exceed-vendor:** investigate any lower ASK2 mean. Separately track
  residual bidirectional retransmits and VLAN↔port MAC RX FIFO loss;
  stretch target ≥16.0 Gbit/s VLAN↔port bidirectional, not the shared cap.
- **A15:** 30-minute mixed-feature soak, zero kernel errors, flat resources.
  This is new-feature/current-image acceptance, not reopening the closed
  Phase 1 RX-stall gate.

### 4.2 Five-port and plain-forward hardening

- **T-M7-2 S2:** emit `PREEMPTIVE_CHECKS_ON_PKT(0x05)` on every plain routed
  record, not only MTU-shrink records, only with owned frag-info and a measured
  regression gate.
- **T-M7-P5 (remaining):** eth1 routed TCP/UDP HIT/load (needs a peer on
  eth1; eth1/eth2 are unwired on `device-a`), then eth0 with serial recovery;
  all-five simultaneous trafficked churn; identical-tuple cross-ingress
  isolation (new harness). eth0 is LAST and remains opt-in/high-risk.
- Per-port acceptance for eth3 and eth4 is DONE (§1.1 closed gates). Left
  for eth0/eth1/eth2: own RX PCD range and distinct TX FQ/channel, correct
  TTL/L2/checksums/flow owner and HW counters, both directions, MTU
  1280/1500/2500/3600, neighbour change, down/up, remove/reapply, cold boot,
  100-cycle churn restoring S0 PCD/MURAM/FQ baseline. 1G ports need wire rate
  without one-core saturation; concurrent 1G traffic must not regress
  eth3↔eth4.
- Port map (RX/TX/channel): eth2 `0x09/0x29/0x803`, eth0
  `0x0c/0x2c/0x806`, eth1 `0x0d/0x2d/0x807`, eth3 `0x10/0x30/0x800`,
  eth4 `0x11/0x31/0x801`. Never engage eth0 with SSH as the only recovery.

### 4.3 Phase 2 consolidation

Verify each candidate against today's tree before deleting/folding; old
fixup ranges are not blanket removal instructions.

**2026-11-06 source cleanup (`ask_vlan_cc.c`):** `ask_vlan_cc_flow_add()` and
`ask_vlan_cc_flow_del()` were physically removed; `kernel/ask/oot-modules/ask/ask_vlan_cc.c`
now contains only `ask_vlan_cc_teardown_port()` and `ask_vlan_cc_agg_stats()`.
The remaining stub file and Kbuild/genl/debugfs/stat hooks are eligible for
Phase 2 removal once stats/teardown callers are verified clean.

- Physically remove the residual `ask_vlan_cc.c` teardown/stat shims,
  commented frees, duplicate `fe_buffer_setup`, legacy `offload_engage` and
  netdev-TX proxy counters that cannot distinguish HW/SW.
- Fold production F_199/F_201/F_222/F_224/F_227/F_242 into owning canonical
  commits; verify round trip before exporting. Never hand-edit generated
  kernel patch hunks or export a fixup-mutated derived tree.
- Audit F_236/F_238/F_239–F_251 individually for diagnostic-only removal or
  one debug Kconfig. Preserve active parser/selftest dependencies.
- Remove the duplicate 100 ms neighbour poller and cookie-pointer spelunking
  only after replacement tests prove route/session/NAT behavior.
- Replace disengage's global `conntrack -F` with port-owned teardown only
  after proving flowtable cannot immediately re-arm and unrelated NAT
  sessions survive. Preserve CR-003 fail-closed commit behavior.
- Add the missing boot key selftest/refusal gate: `-EPROTO` until
  `fman_pcd_key_selftest()` passes; experimental override only
  `fman_pcd.force_unverified=1`.
- CI budgets: ask.ko ≤9.5k LOC excluding tests, kernel PCD ≤15k LOC.
  Counts/patch membership come from the current tree, `series`, manifest.

### 4.4 Deferred classifier work

**T-M6-5** CC-tree scale-out is deferred, not a parity prerequisite. `cc_test`
is retired and no CC-tree HIT is proven; increasing static-key constants
alone does nothing after CR-007. If a bounded coarse-policy requirement
justifies reopening, first build a new silicon classifier oracle and restore
the deleted ingest path behind it. Do not displace ehash.

### 4.5 VPP zero-copy follow-up

Separate from ASK2 vendor parity; owner `VPP-AFXDP-ZC-FULLSPEED.md`.
P2 RX correctness (patch `4023`) and P4 TX ZC confirmation + wakeup IPI (patch
`4024`) passed on device B (`2026.11.12` images: ping 10/10 and 5× attach/detach).
Remaining open items: P3/P4 residuals (cold-start RX wakeup, pool-drift/ERN
audit, lockdep, `ask_align.c` coordination); **P5 / T-M4-4e** per-NAPI batched
flush (D8) and throughput ≥3.0 Gbit/s + TRex S2 NDR; **P6** multi-worker
decision (D9); **P7 / T-M4-5a/4g** fold into `vyos-1x-010-vpp-platform-bus.patch`
and cold-boot CI ISO gate. Image installation is never the agent's task.
The release-claim gates for these items are T-OA-E1 to E3 (§4.10). The same gates
on VPP 26.10, whose `af_xdp` plugin differs materially from 25.10, are
T-EDGE-V3 (§4.11).

### 4.6 Feature implementation and acceptance

#### 4.6.1 Kernel authority and fail-closed ownership

Flowtable/tc owns routed/NAT/VLAN objects; XFRM owns SAs; switchdev/bridge
owns FDB/MDB; route/neighbour callbacks own nexthops. Ingest adapters
normalize owner, cookie, generation, typed match/actions, ingress/egress and
resolved TX FQ before allocation. Resource/preflight failure must leave no
cookie, record, MURAM change or `in_hw`. No CMM/FCI/XML runtime control.

#### 4.6.2 Shared action compiler

Use one compiler for TTL/hop-limit, address/port/checksum, VLAN/L2,
enqueue/policer/replicate/CAAM actions. Compute typed offsets, validate
256/320-byte format limits, reserve bounded DDR/MURAM/FQ resources, read back
unreporting writes, then publish atomically. Preserve generations and exact
reverse teardown across every feature.

#### 4.6.3 Remaining capability owners

Feature gaps are enumerated once in §1.2; distribution gaps against the
NXP-vendor VyOS image are in §1.3 and owned by §4.10. Detailed bridge, PPPoE and
IPsec runbooks below are subordinate to this plan, not independent task priorities.

#### 4.6.4 Program tasks and gates

- **T-M6-A1:** current MTU/performance/lifecycle battery plus FE record-byte
  identity for canonical-intent lowering. Historical pre-A1 performance is
  not current acceptance.
- **T-M6-A4:** force resource failures before allocation/publication; no
  partial cookie/record, no `in_hw`, flat MURAM and correct SW forwarding.
  **2026-10-17 preflight:** the current production DUT reports `failslab=false`;
  imported `flowtable_failslab.py` is CDX-only and is not ASK2 evidence. Run
  this gate only with ASK2-specific fault injection or a suitable instrumented
  image.
- **T-M6-SP1/SP2:** reusable parser compiler/artifact and typed owned
  load/readback/attach/detach/free API. Capture instructions, entry points,
  lengths and relocations against live vendor readback. Reuse F-266's
  minimal loader where applicable; do not implement it twice.
  Full arena budget 1984 bytes; bounds/refcounts and byte-exact restoration
  required. Vendor `$ccbase+0x30`, `0x4C0000`/`0x500002` and port binding
  must resolve ASK-owned objects, never be copied as runtime literals.
- **T-M6-SP3:** F-266 and TTL gates in §4.1; IKE/NAT-T control packets remain
  visible to the kernel before ESP offload.
- **T-M6-SP4 / A8:** PPPoE vendor comparison, 10,000 session cycles, pool
  exhaustion and soak; over-VLAN quick hardware proof is in G2, relay remains
  open. Owner `ASK2-PPPOE-OFFLOAD-PLAN.md`. The 23-cell smoke and the
  ASK2-side fragmentation run passed (§1.1); the 10,000-cycle runner and
  earlier exhaustion evidence exist in the PPPoE plan, but do not substitute
  for complete current-image acceptance. Verify vendor availability at execution.
- **T-M6-4 / IP1 / IP2 / A9:** build XFRM-owned ESP ehash→OH/SEC→TX with
  AES-CBC-SHA256 first. Tier 1 alone is not full vendor parity. The Tier 1
  substrate and host-terminated tunnel run passed (§1.1), and Tier 1
  reboot-clean passed 2026-10-21 (`device-a`/0729); CAAM wins encrypt 1.4–1.9× but
  loses decrypt to ARMv8-CE software, which strengthens the Tier 2 case.
  Remaining Tier 1 measurements: routed gateway forwarding, IPv6 ESP, and SEC
  QoS register decode (`ASK2-IPSEC-OFFLOAD-PLAN.md`). CAAM QI T4 parent/DMA-key
  retention landed in `a94e49f6` (F-318).
  Add/delete/update/lifetime/rekey, tunnel v4/v6, inbound/outbound, ESN,
  anti-replay, NAT-T, PMTU/fragments, peer interoperability, bad-auth/replay,
  reboot and disable fallback all gate `NETIF_F_HW_ESP`, advertised LAST.
  Transport mode is optional breadth, not a vendor requirement.
  Owner `ASK2-IPSEC-OFFLOAD-PLAN.md`. The VyOS strongSwan `hw_offload`
  integration and the software fallback are T-OA-C2 (§4.10).
- **T-M6-2 / A7:** B7b access↔trunk pop/push passed its 2026-10-20 silicon
  and regression gate (§3); current-image capacity, soak and paired parity
  remain separate. Retain learned-MAC, filtering, ageing, move/STP/isolation and clean
  teardown. Do not reopen B0–B6 implementation. B2 and capacity repeats need
  the debugfs image, now on `.149`. Owner `ASK2-BRIDGE-OFFLOAD-PLAN.md`.
- **T-M6-DISPATCH:** design/test multi-table per-port classification before
  full mixed-profile IRB (G5b), routed+bridge coexistence or routed+ESP;
  G5a routed ingress to a bridge member does not require G4. Protocol precedence,
  miss delivery, owner/generation isolation and reversibility are mandatory.
  **Historical design direction (2026-10-27, from
  `arch/fman-microcode-210-programming-reference.md` §7.11a and
  `specs/ask2-soft-parser-lcv-scheme-select.md` §6s; superseded by the direct KG
  selection proof in §3.3, not an instruction to implement LCV selection):** the
  vendor does not use one table per port. `FMBM_RCCB` points at a shared
  table of one 16-byte CONT_LOOKUP row per KeyGen scheme, selected by the
  scheme's CCOBASE, and a soft-parser routine picks the scheme per protocol
  (LCV). ASK2 already has the loader (F-266: PEN cycle, `$nia`, per-HXS
  `pmda[].ssa` attach; TCP slot 10, IPv4 slot 5, IPv6 slot 6 proven on
  silicon). The then-proposed dispatch was: (1) an ESP HXS routine that sets the LCV
  for ESP; (2) one KG scheme per class (routed, L2_DA, ESP) with its own
  EKFC and CCOBASE; (3) one RCCB row per scheme pointing at that class's
  FE_ENTER/ehash; (4) miss-AD to the port's PCD FQ per §7.11. First gate on
  a sacrificial port: two classes (routed plus ESP) on `device-a` eth3 with
  unchanged routed hit rates, then `pcd-snapshot diff` clean after disarm.
  Open risk: AC_CC dispatch with `next_engine=3` wedged RX in August and
  October (§5.1) and `next_engine=2` dual-delivers; test the multi-scheme
  design against that first. Qdrant-gate every change.
- **Vendor review fixes (`ASK2-VENDOR-ASK-REVIEW.md`, 2026-10-28):** R3 done in
  source (board patch `0176`, count `rx_packets` before `netif_receive_skb()`;
  board gate: 100,000 software-flowtable frames raise `rx_packets` by 100,000
  with `rx_dropped` flat). R2 done in source (board patch `0177`: new `mac_dev->set_max_frame`,
  applied on open and in `dpaa_change_mtu()` as `max(mtu,1500)+14+4+2*VLAN`,
  capped by `fsl_fm_max_frm` and the RX buffer; Qdrant-gated, consistent with
  the 2026-08-16 4K-buffer wedge record). Board gate: MTU 1500/3000/3600 pass
  (`testrig-mtu-steps.sh`), and a 4000-byte frame from a generator at a larger
  MTU is dropped at the MAC (rerr/rdrp rises) without RX wedge. R4 open: UDP same-tuple
  reopen churn test for the teardown `IPS_OFFLOAD` clear. R5-R7 follow.
- **T-M6-MC / A10:** MDB/mroute-owned v4/v6 group objects with bounded
  REPLICATE/egress resources; join/leave, source-specific groups where
  supported, TTL/hop-limit, port down, churn, exhaustion and no duplicates.
  Not a fan-out of unrelated unicast records.
- **T-M6-VLAN2:** QinQ/802.1ad/stacked tag semantics and DSCP→PCP;
  validate PCP≠0 fallback first. Bridge PCP is already in B7a's key and is
  distinct from routed PCP rewriting.
- **T-M6-SP5 / TN / A11:** 6in4 and 4in6 via kernel tunnel netdev/intent;
  prove encap/decap wire bytes, TTL/hop-limit, route/neighbour changes and
  unsupported nesting fallback. No generic vendor command compatibility.
- **T-M6-QOS / A12:** first scope CEETM shaping of both ASK no-confirm TX FQs
  and software TX under tc ownership (G10, §3.1.1). Preliminary scoping may
  precede G4, but implementation that requires dispatch for policer, RSS or
  mixed-class coexistence follows G4; determine this before implementation.
  Separately test policer coexistence, class queues, DSCP→FQ, `QM_FF_RATE` and `QM_EXPT_RATE`. Target
  wire-level rate accuracy ±5% with the measurement method declared in advance
  (the earlier ±15% proposal is superseded), plus mixed offload/SW load, queue
  lifecycle/exhaustion and no routing regression. Fairness and AQM require
  independent tests and are not implied by a rate cap.
- **T-M6-FR / A11:** validate software handling of first/non-first,
  out-of-order, overlap/tiny fragments, IPv6 extensions, timeout/exhaustion
  and firewall/NAT safety. No vendor reassembly gap is established; hardware
  fragment-flow work requires an explicit supported scope and ownership.
- **T-M6-T3 / MV (conditional, not parity blockers):** only a concrete kernel
  wildcard-flow or MACVLAN requirement can activate these. 3-tuple packing
  exists, dispatch does not; never truncate an extracted key or infer
  wildcard semantics from nf_flowtable. Historical scheme-7 discrepancy and
  proposed wiring are preserved in the 2026-10-15 master snapshot.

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

Keep separate match types and appropriate tables; one key-length constant
per type, checked against live extraction. Reserve before publication,
teardown in reverse, fail closed, read back every unreporting write and
preserve per-port/family isolation. No unbounded resources or speculative
changes to known-good encodings. TCP control, expiry, IKE/control,
unsupported fragments/extensions/actions and unresolved neighbours must not
be silently consumed.

### 4.7 Productization and beyond-vendor work

- **genl per-op policies (implemented in source, `20784423`):** `ask_genl.c`
  switched from `genl_small_ops` + shared `ask_top_policy` to per-op
  `struct genl_ops` policies under strict validation (`GENL_ADMIN_PERM`,
  `.netnsok = false`; host-gated in `tests/ask_genl_ops_policy.py`). Optional
  `ynl-gen-c` generation from `ask.yaml` remains a future cleanup. Counter
  semantics preserved: YNL serves a polled snapshot (up to ~2.3 s behind
  silicon), `last-seen-ns` is the poll time that saw growth, counters reset
  when a record is re-created, and `max-flows=0` means no fixed limit.
- **Preview:** release notes/package plus an external operator validation
  cycle using `ASK-ISO-BUILD-AND-INSTALL.md`. Do not describe the historical
  M8 release as full feature-parity completion.
- **T-M8-5:** upstream-format series packaging, remaining structural
  reindent preserving required initializers, and reviewed dpaa1→main
  integration of test/policy fixes. Audit current branch state before
  cherry-picking the historical `136fc794`/`fad54f15`/`23bb53ce`/`8813a3a7`
  references. KUnit remains opt-in through `kunit`, never a production default.
- **WireGuard:** default-on P3/P6 and RX spread require the release exposure
  decision and safety gates in §3.1.1 before performance iteration. Neither
  stack hardware-offloads WireGuard cryptography. Owner
  `ASK2-WIREGUARD-FASTPATH-PLAN.md` (history in `archive/`).
- **WGFP + ASK2 composite WAN path (`wg+nat+pp+vl`):** **implemented and cold-boot silicon-verified** (`2026.11.23-0813-rolling` and `2026.11.24-1847-rolling`, `75f93351`), lifting the earlier 2026-11-18 `1.1–1.3 Gbit/s SW` baseline to **`4.68/4.59` up, `4.67/4.64` down, `4.54/4.50` bidir Gbit/s** (~98–99% of bare WireGuard and `+225%` to `+517%` ahead of device B vendor ASK's `0.75–1.44 Gbit/s`). Remaining: WGFP release exposure / soak close-out in `ASK2-WIREGUARD-FASTPATH-PLAN.md`.
- **Beyond parity:** sub-100 ms per-flow engage, port-scoped conntrack
  teardown, non-proxy HW observability, ≥16 Gbit/s VLAN↔port bidirectional.
- **Suricata:** inspection guard first, optional flow shunting as G7 in §3.1
  (`ASK2-SURICATA-OFFLOAD-PLAN.md`, "Flow shunting"). The native
  VyOS service is AF_PACKET IDS, not inline, so it cannot approve flows.
  Hardware offload can bypass capture; forward-hook NFQUEUE can also be bypassed
  by software flowtable hits. The companion plan qualifies passive capture and
  describes the partial prototype; neither is proof of complete inspection.
  Before any code, complete the plan's
  [decisions and safety contract](ASK2-SURICATA-OFFLOAD-PLAN.md#decisions-and-safety-contract):
  define explicit per-flow approval, tuple/NAT identity, revocation, failure
  behavior, configuration interaction, and observability.
- **Memory:** consider DMA pools before increasing bridge caps: historical
  coherent record/context allocations cost ~9 KiB per record due to page
  rounding. Preserve memory/resource accounting and collision-chain gates.

### 4.8 Line-rate generalizations (2026-11-02)

Forwarded IPv4/IPv6 flows have reached about 9.4 Gbit/s per direction per 10G port and 16–17 Gbit/s bidirectional in measured workloads, not a guarantee for every flow. CPU-bound work includes WireGuard, software IPsec, inspection and punts. The WireGuard plan owns the detailed measurements and their qualifications; the generalizations below are proposals after the §3 safety gates, not evidence of production-ready shared consumers or a reason to bypass them. Measured WireGuard P2a sealing reached about 500k packets/s (about 5.7 Gbit/s inner at 1420 bytes, crypto-bound in that profile); it is not a general system ceiling. Each item names its owner and gate.

1. **Shared steer-to-consumer substrate ("tier 2").** `dpaa_wgfp.c` already contains a general mechanism behind a WireGuard-specific API: an ehash record with `rx_fqid` steering one flow to a software sink FQ (per CPU, WQ6 beside the kernel RX FQs, FQ-local tail drop at 512 KiB); a zero-skb drain; a per-port no-confirm TX FQ table (`dpaa_wgfp_egress()`); and in `fastpath.c` the flow learning with a conntrack proof (including the tuple lookup for packets the software flowtable forwarded, which carry no ct), the admission threshold, round-robin placement, silicon-counter aging, a periodic policy re-check hook, punt-to-stack, and netdevice teardown. Refactor into a consumer-neutral layer in `fsl_dpa` (working name `dpaa_steer`) with several consumers registered at once, each owning its records (today one `ops` pointer serves every sink). Consumers: WireGuard TX and RX, IPsec tier 1.5 (item 2), inline (IPS) Suricata delivery. Gate: WireGuard results unchanged, and two consumers active at once with no cross-delivery. Owner: this plan, after the WireGuard close-out.
2. **IPsec tier 1.5: sink → CAAM QI → egress.** The largest line-rate opportunity left. CAAM does AES-GCM/CBC+HMAC in hardware; the A72s do not have to. WireGuard cannot use it (CAAM Era 8 has no ChaCha20-Poly1305). With the substrate, an ESP flow's frames reach a sink; the CPU builds the ESP header and trailer in the frame's own DPAA buffer and submits it to CAAM through QI (patch `0134` `caam_qi_ext_consumer_register()`, never exercised so far) with the response FQ pointing at a second sink, which transmits through the egress table. No O/H port or FMan header manipulation is required by this proposal; it still needs independent CAAM, buffer ownership, ordering and lifecycle proof. The CPU cost per packet is header work plus two enqueues, against a full software ESP today. Gate: measure tier 1 (crypto API on CAAM) first; it sets the CAAM ceiling this path can approach. Owner: `ASK2-IPSEC-OFFLOAD-PLAN.md` (new tier 1.5 section), sequenced after tier 1 measurement and before tier 2.
3. **Zero-copy hand-off from a sink to the stack.** Punts and the WireGuard P3 receive path copy each frame (about 1.5 KB) into a fresh skb. A `dpaa_eth` helper that builds the skb on the DPAA buffer itself (unmap and per-CPU pool accounting as `contig_fd_to_skb()` does) removes that copy for every inbound WireGuard packet and for any substrate consumer that hands frames to the stack. Gate: `bin/testrig-wgfp-soak.sh soak` keeps the pools stable, and P3 `down` improves. Owner: WireGuard plan, then the substrate.
4. **Order restoration (ORP) as a generic primitive.** A flow-affine single-sink consumer is limited to one CPU for that flow (historical WireGuard measurements about 1.0–1.3 Gbit/s per inner flow). RX ORP spread already exists in the WireGuard source; TX single-flow spread and its ordering remain open. `qman_enqueue_orp()` (WireGuard P5) with an ORP input FQ lets one flow spread over several cores while QMan restores the order before egress. Build it once in the substrate, not per consumer. Gate: WireGuard G5 (one flow at least 2.2 Gbit/s, reject rate below 0.1%). Owner: WireGuard plan P5, only on a named single-flow need.
5. **Placement by load.** Sinks are assigned round-robin at install. After churn, long-lived elephants can share a core while others idle. The aging pass already reads every record's silicon counter every 2 s; use it to place new flows on the least-loaded sink (moving a live flow is a delete plus add and reorders it, so placement at install is the cheap step). Small effort, gain only with many concurrent heavy flows.
6. **Hardware coverage, not every flow at any cost.** F-269's cumulative nodes have tested collision-chain coverage (§5); remaining fallback causes require current measurement. Routed PCP-tagged VLAN ingress and ESP coexistence have separate gates; IPv6 hardware fragmentation defaults on with a documented ID risk and an opt-out, not a blanket disabled policy. Add per-cause software-fallback counters to YNL so a line-rate claim comes with the share of bytes actually in silicon; this is the "non-proxy HW observability" item of §4.7.
7. **Telemetry cost and flow scaling (`ASK2-FLOW-SCALING-PLAN.md`).** F-312, F-314, F-315 (`0114cbc8` batched ehash counter scan) and `720ccfb5` (single pass per poll interval, cheaper port counters) are shipped and board-measured up to 131,072 flows, alongside S5(1) neigh last-MAC caching and S8(3) egress-echo skip (`20784423`). Remaining scaling improvements tracked in `ASK2-FLOW-SCALING-PLAN.md`: S0/S1 wide-variety ladder baseline, S3/S4 lifecycle-lock narrowing and bucket caching, S5(2) in-place 6-byte MAC rewrite, S6 CLI/YNL admission counters (renumber patch above `060`, now taken by `installer-kdump-auto`), S8 fast admission (`PRIME=0`, `-EAGAIN` retry, single per-cookie record), and the 30 s vs 120 s flowtable timeout decision.
8. **Release engineering.** **Upgrade board gate PASS 2026-11-25 (`device-a`, `2026.11.24-1847-rolling`):** `/config/interface-mapping.json` (`version: 1`) present, `eth0` = `1ae8000` (left RJ45), `eth1` = `1aea000`, `eth2` = `1ae2000`, `eth3` = `1af0000` (SFP+), `eth4` = `1af2000` (SFP+), and zero `hw-id` left in `/config/config.boot` (fresh USB install check still open). Ported 2026-11-08: pin moved to `908f67c4f`; patch 027 orders FMan ports inside `ifname_store.canonical_sort_key`, 047 is deleted, interface migrations moved to 35-to-36/36-to-37.

Rejected or deferred, from the DPAA2 back-port review (2026-11-02): CC-tree or TCAM match-action leaves (210.10.1 has no masked CC walker and FMan has no TCAM; ehash records already give a static graph with dynamic leaves); aligning a software table to a Toeplitz or CRC32 hash (the KeyGen hash is CRC-64, already in the buffer prepend and in `skb->hash`); lock-free control rings (control is YNL plus flowtable callbacks, off the packet path); QMan atomic FQs for handshake ordering (per-flow order already holds through KeyGen hash to FQ plus HOLDACTIVE); mirroring or cloning to user space (corrected 2026-11-07: the microcode does have a per-flow replicator, `REPLICATE_PKT` 0x02, which the vendor uses for multicast, but ASK2 has never exercised it and nothing selects one packet in N, so sFlow packet sampling stays blocked; see `ASK2-SILICON-TELEMETRY-PLAN.md` §1 and §5). Using the CRC-64 from the prepend as the sink lookup hash would save tens of ns against about 8 µs of crypto per packet; only if a profile shows the lookup.

### 4.9 Teardown safety work queue (release safety priority)

The guarantee: when an offloaded flow, port or device is torn down, no memory is freed while FMan, QMan or CAAM may still read or write it, and when the hardware refuses or times out the owner keeps its resources instead of freeing them. The 2026-11 preview containment (pin, log, recover on reboot) is not a complete ownership or policy-containment guarantee. The gaps below remain release safety priorities even where the triggering failure has not been observed in normal operation.

Already in place: F-307 provided positive-control deletion SYNC evidence on tested single and chained buckets (in-flight 465 and 733, late 0); F-269 gates ehash reclamation on completed SYNC. This does not establish every port-disable, natural-timeout or parent-lifetime case. WGFP keeps a failed delete's record and owner (`WGFP_STUCK`) and `de598f26` replaced WGFP real-BPID TX ownership with normal DPAA skb completion (`F_227.py`, `tests/wgfp_skb_xmit.py`, `bin/test-dpaa-tx-cleanup.py`) and retired `ic_probe`'s unsafe TX buffer pointer (`F_317.py`); F-294..F-306 contain selected QMan, CAAM and DPAA failures; F-281 suppresses sysfs unbind; F-291 refuses `fe_recover` and `fe_disengage_full`.

| # | Gap | Done when | Effort |
|---|---|---|---|
| T1 | **FE teardown ownership across features.** **All sub-items (a)–(f) closed in source + CI host gates (2026-11-20..21):** `(a)` `a94e49f6` requeues/retries dev/FDB/FIB walkers on GFP_ATOMIC `-ENOMEM` and `20784423` + 2026-11-21 upgraded `ipv6_hw_frag=0` to synchronous fail-closed SW+HW withdrawal; `(b)` `ask_hw.c` `noconf_tx[]` `netdev_hold` + `legacy_users`/`l2_users`/`users[]` + `NETDEV_UNREGISTER` 1-Hz fast-path with VLAN-vif `oif_phys_ifindex` withdrawal and retained `module_pinned` pin, `ask_hw_tx_fqid_live_locked()` guard before FE publish, and `ask_flow_block_priv` `netdev_hold`/`netdev_put` (`tests/ask_t1_lifetime.py`, `tests/ask_flow_block_lifetime.py`); `(c)` `a94e49f6` defers bridge deletes with `-EAGAIN` during clean L2_DA disengage handoff and `de598f26` serialized bridge role transitions under RTNL; `(d)` `a94e49f6` scopes FE orphan capability blocks by `cap_mask`; `(e)` `20784423` + `ask_killswitch_mutex` synchronous fail-closed `nat44_offload=0` / `nat66_offload=0`; `(f)` `F_321.py` strict per-port ehash isolation (`per_port` flag, no table-0 / key-size-38 bypasses, `dpaa_cls_ins()` engage-before-keysize) + synchronous `ask_hw_offload_quiesce_port` across bridge/routed/WGFP before disengage + `old_fam` restore on preflight `-EBUSY`. Cold-boot board gate pending. | ~~Every withdrawal path either settles the delete or retains the owner; host fault-injection covers each case; flowtable characterization reports 0 uncontained cases~~ done in source/CI; cold-boot board soak pending | board gate |
| T2 | **FMan PCD teardown order (F-269 chain).** By 2026-11-09 F-269/F-291/F-293 already made the table drain SYNC before reclaiming records, `fman_pcd_fe_port_del()` free the table before any MURAM and `__fman_pcd_fe_arm_disengage()` and `fman_pcd_release()` retain state on error. **F-310 (2026-11-09) closes the three remaining ordering gaps:** (1) KG disarm cleared `FMBM_RCCB` while the scheme was still AC_CC, so frames dispatched into MURAM offset 0; it now detaches the scheme to RSS, SYNCs, then clears RCCB, and a failed detach/SYNC keeps RCCB and the scaffold; (2) `fman_pcd_fe_port_del()` SYNCs (INV0 + HC) between the `+0x54` workspace unpublish and the mgmt/pool/scaffold frees, which had no barrier when the port had no table; (3) the release-only `fman_pcd_fe_port_drain()` refuses armed or faulted ports instead of freeing their MURAM. Host harness `bin/test-fman-disarm.py --only fman_disarm,fman_workspace_disarm,fman_port_drain` (ordering and failure cases; 2 mutants caught); CI-order replay and W=1 build clean. **Board 2026-11-09 (`device-a`, image `2026.11.09-2108-rolling`, F-310 + F-311, smart-plug cold power-on followed by the kdump `crashkernel` kexec): port-loop PASS on eth3 and eth4, 0 failures each.** Idempotent engage, MTU 1280/2500/3600/1500, 3 link flaps and 100 disengage/engage cycles per port with a 5 pps ping: MURAM `used` 58764 at every step, `pcd-snapshot diff` exact, no new kernel errors; whole boot 204 engages and 200 disengages, 0 F-310/F-311 SYNC or arm errors, 0 invalid-enqueue/NO_SCHEME, one first-port SYNC (boot; eth1/eth2 stayed engaged during churn, so F-215 correctly never re-asserted it). An earlier warm-boot run was cut short by a concurrent WireGuard rig whose WGFP record made disengage refuse (`has live or uncertain ehash owners`), which is T1(f), not a T2 fault. **Still open for T2:** disengage under iperf load (needs the shared generators). **F-311 (2026-11-09) closes the engage mirror:** the current-tree audit confirmed `fman_pcd_kg_port_arm_fe()` programmed the AC_CC scheme before `fman_port_set_cc_base()` wrote RCCB (frames in between dispatched through RCCB 0 into MURAM offset 0), and a failed RX lookup returned with the scheme AC_CC and RCCB 0. Order is now RX port and scheme lookup (nothing touched on failure), node miss FQID, RCCB + first-port SYNC + CC_EN with the scheme still RSS (the F-310 intermediate state), then the AC_CC scheme (SDK `FM_PORT_SetPCD` order). A set_cc_base failure, vanished scheme or changed base FQID clears RCCB again; a failed scheme write keeps RCCB at the node (the AR commit may have landed) and the caller faults the port. Host harness `bin/test-fman-disarm.py --only fman_kg_arm_order` models RCCB/CC_EN/committed scheme mode and asserts "never AC_CC with RCCB 0" after every write; it catches the unpatched original and 3 mutants. Same board gate as F-310 (engage under traffic is part of the port-loop). | Drain with SYNC before any dependent MURAM release; errors propagate through per-port delete, global clear and PCD release; on failure the owner (MURAM, DMA, PCD) is deliberately retained, not freed; caller fault-injection tests + disengage under iperf load | board gate |
| T3 | **QMan portal shutdown protocol.** **Closed in source + CI gates (`a94e49f6`, F-319):** per-portal `raw_spinlock_t mc.lock` and permanent timeout wedge fence across all 11 MC-issuing functions, CSCI IRQ storm guard on wedged portals, INITFQ DMA unmap on wedged/rejected commands, live-portal ring-hijack refusal in `qman_shutdown_fq()`, and `(verb, fqid)` matching for FQRN/FQRL with FQRN `fqs` capture and bounded waits. Upstream `qman.c` (Tier C, review on every bump). | ~~Strict model reports 0 cases; `bin/test-qman-mc-timeout.py` and `bin/test-f319-fixup.py` pass~~ done in CI (`a94e49f6`); cold-boot board soak pending | board gate |
| T4 | **DPAA and CAAM parent lifetime.** **Closed in source + CI gates (`a94e49f6`, F-318 + F-320):** CAAM QI F-318 retains unsettled FQs, descriptor DMA, heap-allocated DMA key backing, job-ring handles, and shutdown parent resources when `kill_fq()`/`qman_oos_fq()` fails; DPAA F-320 retains unsettled FQs in `dpaa_fq_free_entry()`, moves FQ-backing parent allocations off `devm_*`, and retains parent resources on probe unwind and `dpaa_remove()` (coercing `-EPROBE_DEFER`); F-316 also moved offload egress tail-drop onto shared frame-mode `priv->offload_cgr`. | ~~`bin/test-dpaa-lifetime.py --verify-fq-lifetime`, `bin/test-caam-qi-ownership.py --check-release`, `bin/test-f318-fixup.py`, `bin/test-f320-fixup.py` report 0 uncontained cases~~ done in CI (`a94e49f6`); cold-boot board soak pending | board gate |
| T5 | **First-port SYNC counter accounting.** Serialized per-port transition accounting and checked timeout handling. **Current tree (2026-11-09):** F-292 holds `cc_port_lock` across the first-port check, SYNC and counter update and counts only real per-port transitions (an idle port's disarm no longer decrements a sibling); F-293 routes the SYNC through the fail-closed `fman_fpm_extc_sync()` and returns before any accounting or CC_EN change on failure; F-311's caller then clears RCCB. The 2026-11-06 qdrant findings (unlocked check, log-and-continue timeout) describe the pre-F-292/F-293 code. Host harness `bin/test-fman-cc-sync-gate.py` now also runs on the final F-293 form: SYNC timeout leaves count, per-port flag and CC_EN unchanged and releases the lock; 3-thread RX/RX/OH arm/disarm churn (20k each, with and without an anchored port) keeps count == engaged ports and every SYNC is under the lock with no port engaged (4 mutants caught). | ~~Host test for concurrent first-port arm/disarm~~ done; board engage/disengage churn unchanged (with the T2 port-loop) | ~1 d |
| T6 | **Natural SYNC timeout.** **Closed by operator decision (2026-11-21, A3):** accept injected containment proof (F-282 + F-293) together with the 2026-11-12 natural-wedge forensic observation, carrying an explicit release-note limitation that natural-timeout recovery is not live-triggered in CI/board gates (do not force a timeout unsafely). `F_282.py` docstring aligned accordingly. | Closed (injected-only proof accepted with explicit release-note limitation) | closed |

Order: T1 first (most reachable), then T2, T3, T4, T5. After the code lands: one CI image, cold boot, `bin/testrig-port-loop.sh` on eth3 and eth4, `bin/testrig-wgfp-soak.sh soak`, PPPoE and bridge churn, and `pcd-snapshot` diffs. Release notes drop the teardown limitation only when T1–T4 and relevant T5/T6 gates are closed and validated, including board evidence where applicable; an explicit injected-only T6 decision retains its natural-timeout limitation.

**Status of earlier review findings (checked against the 2026-11-09 tree).** The T1–T6 rows above are the open items; they are known limitations, not new failures. Two findings from earlier reviews no longer describe the current source and must not be repeated as current defects:

- *"Fork-A shadow/HM bookkeeping still exists."* Not true for current `ask_hw.c`: the Fork-A CC static-tree path was removed by C1 (2026-07-14) and its shadow/HM bookkeeping by CR-007 (2026-07-27), both recorded in the file header and at each former call site. The VLAN CC arrays (`ask_vlan_cc.c`) belong to the VLAN re-architecture, and the "per-ingress-port shadow record" in `ask_hw_port_slot_get()` is only the per-port slot table; neither is the removed Fork-A path.
- *"Table drain frees record and CU DMA without a SYNC."* Superseded as a blanket statement: F-269 (cumulative-node copy-on-write with SYNC before free), F-291 (FE ownership fences), F-293 (one serialized, fail-closed INV0 helper) and F-310 (disarm order, SYNC before workspace/scaffold MURAM free, release drain refuses armed/faulted ports) cover the teardown chain. What remains is tracked as T2's board gate, T5 and T6, not as an unfenced free.

Qdrant entries are dated evidence, not proof of current state: several older reviews describe flow layouts, control planes and release blockers that have since changed (for example the 2026-11-06 F-168/F-215 first-port findings, fixed by F-292/F-293). Re-check a finding against the current generated tree before citing it.

### 4.10 Over and above the NXP-vendor VyOS image

Target: `we-are-mono/vyos` and the vendor ASK it pins (`mono-1.7.2`). The
2026-12-06 comparison (§1.3) found that image ahead on stock-VyOS completeness
and on vendor BSP offload breadth, and found ASK2 ahead on native VyOS
integration, flow scale, measured evidence, signed releases and the AF_XDP/VPP
path. Neither image is shown to be production-ready. This section keeps the
lead, closes the gaps and defines when the claim may be made.

Task IDs use the prefix `T-OA-` (over and above) and a workstream letter. Items
that repeat an existing task only add the gate that the claim needs; the owner
documents named in each row keep the design. Board runs belong to the
coordinating session and the operator (§6); agents write the gates and the
tooling and never touch hardware.

**Exit criteria.** The claim "over and above the NXP-vendor VyOS image" is made
only when all of these hold on one qualified ISO (T-OA-B6), with no partial
claim for any subset:

1. **Completeness.** Every VyOS CLI path whose handler ships in the image has its
   backend in the image, and the upstream CLI smoketests (T-OA-A5) pass except
   for a reviewed, evidenced list. The VyOS-visible package set is a superset
   of the NXP-vendor image's.
2. **Offload scope.** Every capability in the vendor ASK `mono-1.7.2` supported
   scope (T-OA-C1) is offloaded by ASK2 under a passing §4.6.5 contract, or has
   a recorded reason and a proven software fallback. Inline IPsec (G9) is
   passed or explicitly excluded from the claims.
3. **Same-rig verdicts.** In the T-OA-F1 paired campaign ASK2 is at or above the
   NXP-vendor VyOS image in every cell the claim names, under one stated loss
   criterion, with raw data and no trimming. Cells where it is below are listed
   with an owner task.
4. **Reliability.** The exact ISO passes cold and warm reboot cycles on all five
   ports, the SGMII soak, upgrade and rollback, S0/S1/S2 transitions under
   traffic and the release soak (T-OA-D1 to D5). Open wedges are either closed
   or the affected feature is off by default and outside the claims.
5. **Provenance.** Inputs are pinned, and the ISO ships with a signature, a SHA256
   and a manifest that the post-build assertion checked (T-OA-B2, B4, B7).
6. **Retained lead.** The gates in T-OA-G1 and G2 pass, so catching up on
   completeness did not cost the native CLI, QoS, guards or scale.
7. **Honest claims.** Every public figure states its loss criterion and
   selection rule, and the README and plans match the image (T-OA-F2).

```mermaid
flowchart TD
    A["A VyOS completeness: Jool, RTSP, NetFlow"] --> B2["B2 post-ISO manifest gate"]
    B1["B1 required-package gate"] --> B2
    B2 --> B6["B6 exact-ISO qualification"]
    B3["B3 upstream tests restored"] --> B5["B5 refresh cadence"]
    B4["B4 pinned inputs"] --> B5
    D["D1-D5 reliability: SGMII, upgrade, transitions, wedges, soak"] --> B6
    G["G1-G2 lead regression gates"] --> B6
    A5["A5 upstream CLI smoketests"] --> B6
    B6 --> F1["F1 same-rig head-to-head vs NXP-vendor VyOS"]
    C["C1-C2 offload scope and IPsec G9"] --> F1
    E["E1-E3 VPP P5 to P7"] --> F1
    F1 --> F3["F3 release evidence bundle"]
    F2["F2 claim hygiene"] --> F3
    F3 --> OA["Over-and-above claim"]
```

#### Workstream A: stock-VyOS completeness

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-A1 | **Jool (NAT64/SIIT).** Build `jool`, `jool_siit`, `joold` and their kernel modules against the shipped kernel and ship them; stop stripping the `nat64` block in `bin/ci-setup-vyos1x.sh` and excluding the subpackages in `bin/ci-build-packages.sh`. Rebuilt modules must load under the image's module-signature policy; the ISO build fails if their signing key differs from the kernel's, as the NXP-vendor build does | Board: `modprobe jool` loads, `set nat64` commits and v6→v4 TCP, UDP and ICMP translate. On an engaged port NAT64 flows stay correct, no HW record is created for a translated flow unless proven correct, and `ask-check` is clean | none |
| T-OA-A2 | **RTSP helper.** Build and ship `nf_conntrack_rtsp` and `nf_nat_rtsp`; stop stripping `system conntrack modules rtsp`. Decide whether TCP 554 joins the auto-flowtable control-port exclusions (G1: FTP, SIP, PPTP) | Board: the helper binds on an RTSP SETUP and the negotiated media flow works through NAT. The port-554 decision is proven with a real session on an engaged port, not assumed | none |
| T-OA-A3 | **NetFlow (`ipt_NETFLOW`).** Build and ship `vyos-ipt-netflow`; stop stripping `ipt-netflow`. Document coexistence with `ask-ipfix-exporter` and with HW-offloaded flows, which software accounting cannot see (§3.1.1 item 5) | Board: `set system flow-accounting netflow` commits, `ipt_NETFLOW` loads and a collector receives software-path flows. A commit-time warning, as in G7 Track 0, when an engaged port would hide flows from it | none |
| T-OA-A4 | **Derive required backends from handlers.** Statically scan the shipped vyos-1x handlers for `check_kmod` and `verify_kmod` module names and for required binaries, and compare with the image's module and package lists. Generate the required list; do not maintain it by hand. Classify every package difference from the NXP-vendor manifest as missing feature, intentional or tooling noise | CI report. A deliberately stripped dependency yields a named failure | none |
| T-OA-A5 | **Upstream CLI smoketests on the exact ISO.** Run the vyos-1x CLI smoketests on a booted board with the shipped ISO and keep a reviewed expected-failure list with a reason per entry | Pass and fail list published with the release; every expected failure has an owner task or a non-goal reason; no unreviewed failure | A1–A3, B6 |

#### Workstream B: release contract and CI

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-B1 | **Required-package gate.** A missing required package is fatal, not a warning: accel-ppp-ng (a warning in `bin/ci-build-packages.sh` today), Jool, `nat-rtsp`, `ipt-netflow`, `ask.ko` and its userland, VPP and `ask-ipfix-exporter` | Negative test: removing any one artifact fails the build and names it | A1–A3 |
| T-OA-B2 | **Post-ISO manifest assertion.** After the ISO is built, extract the installed package list and module files and assert the required set from A4 and B1. Publish the package list, dpkg status and module list beside the ISO | A deliberately incomplete ISO is not published; the manifest is attached to the release | A4, B1 |
| T-OA-B3 | **Restore the upstream vyos-1x unit tests.** `bin/ci-setup-vyos1x.sh` replaces the `nose2` `make test` target with `true` because a port-8080 conflict once caused a silent fallback to unpatched upstream vyos-1x. Run the tests isolated (own network namespace or non-conflicting ports) and prove that the patched tree is the one tested and packaged | Tests execute in CI and gate publication; a deliberate failing test fails the build; the packaged vyos-1x carries every patch in the series | none |
| T-OA-B4 | **Pin inputs and record them.** Pin the `vyos-build` revision and the build container by digest, and publish the resolved revisions (vyos-1x base, vyos-build, kernel, VPP, ASK modules) in the release manifest. Upstream `vyos-build` is a moving rolling input today | Two builds from the same inputs produce the same package set (manifest equality; a bit-identical ISO is not required) | none |
| T-OA-B5 | **Upstream refresh cadence.** Rebase the vyos-1x base on a stated cadence through the fixup and roundtrip patch gates. Reconcile the disabled schedule in `.github/workflows/self-hosted-build.yml` (dispatch-only) with the README's weekly claim: enable it behind qualification or correct the README | A refresh passes patch roundtrip, host gates and B6; the base age is recorded at each release | B3, B4 |
| T-OA-B6 | **Exact-ISO qualification.** Define the acceptance bundle run against the published ISO hash: `ask-check`, the offload quick matrix, A5, D1–D3 and G1. Publish only after it passes. This task defines the bundle and automates evidence collection | One record per release: ISO SHA256, rig, boot type and results (§6) | A5, D1–D3, G1 |
| T-OA-B7 | **Provenance.** Keep the minisign signature and add a SHA256 sidecar and a signed manifest; publish the key fingerprint in the README. The NXP-vendor source adds signing, but its latest release carries only a SHA256 | A clean machine verifies an ISO using only the README | none |
| T-OA-B8 | **Fix the stale harness test.** `test_runner_uses_flattened_paths_and_collects_by_default` in `tests/_harness_tests.py` expects an argv without `-B`, which `command()` in `tests/run_test.py` emits. On 2026-12-06 the host harness gave 34 passed, 1 failed | Host harness green | none |

#### Workstream C: offload scope

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-C1 | **Vendor-scope matrix.** Build one table from the vendor ASK `mono-1.7.2` supported scope (`docs/flowtable/README.md` and the per-feature documents) that maps every capability to a §1.2 row and task ID, or to an evidenced non-goal. Resolve at least: transit ESP, GRE, IPIP and 6in4 flows; stacked VLAN; multicast limits; PPPoE session bridging and relay; fragment flows. The vendor doc is the scope, not a benchmark (§1.2) | No unmapped vendor capability. The §1.2 rule "other modes require vendor datapath proof" becomes a decided scope. Evidence stays in `ASK2-VENDOR-PARITY.md` | none |
| T-OA-C2 | **Inline IPsec in VyOS (G9 plus integration).** Replace the `ask_xfrm_state_add()` stub in `kernel/ask/oot-modules/ask/ask_xfrm.c`, which returns `-EOPNOTSUPP` after the eligibility check (eligible today: tunnel-mode AES-CBC with HMAC-SHA256 only), with the T-M6-4 / IP1 / IP2 implementation. Then add the VyOS path that makes strongSwan request packet offload (`hw_offload` in the generated swanctl configuration; neither shipped template sets it) for eligible CHILD_SAs only. Suites and features outside the implemented set (GCM and CCM; ESN or NAT-T until their gates pass) are refused at SA add and run in software. The CAAM A24a GCM refusal stays until independently resolved | The T-M6-4 gates, plus: strongSwan negotiates with offload requested; an ineligible or failed offload falls back to a working software SA; peer interoperability; paired throughput against the vendor reference (G9) and, through F1, against the NXP-vendor VyOS image. `test_ipsec_offload_available` in `tests/ask2_offload.py` passes and its xfail is removed | D4 |
| T-OA-C3 | **Close the remaining §1.2 rows to the C1 scope.** Run T-M6-MC, T-M6-VLAN2, T-M6-SP4, T-M6-SP5, T-M6-2 and T-M6-FR in the §3.1 order. No new design here: this item tracks that each row ends in a §4.6.5 pass or an evidenced non-goal | Every §1.2 row closed or excluded per C1 | C1 |

#### Workstream D: reliability and lifecycle

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-D1 | **SGMII link loss (GitHub issue 53, open).** The 1G RJ45 ports (eth0–eth2) lose link after a warm reboot and about 16–24 h of uptime and need a full reboot. Commit `08eda472` (RX and TX lane reset, link-stuck watchdog, `fsl,lane-macs` DTB property) is on `main` but not in `2026.12.04-0524-rolling`. Ship it in a release candidate and validate it there | On the release candidate: N cold and N warm reboot cycles on all five ports with link up every time, and a soak of at least 48 h that includes a warm reboot. Declare N before the run (proposed minimum 20); record boot type and image SHA (§6); read the watchdog counters. Close the issue only with this evidence | none |
| T-OA-D2 | **Upgrade, rollback and installed-eMMC acceptance** on each release candidate: fresh install to eMMC, upgrade from the previous release with `add system image`, rollback to it, with the configuration and `/config/interface-mapping.json` surviving and offload configuration and `ask-check` correct after each boot. Extends the 2026-11-25 upgrade gate (§4.8 item 8) to rollback and fresh install. The operator installs images (§6) | Pass on the exact ISO | none |
| T-OA-D3 | **Dataplane state transitions under traffic.** Exercise S0→S1→S0 and S1→S0→S2→S0→S1 with traffic and with the per-interface mutex. The validator must keep rejecting ASK and VPP on one port. S2 legs use the VPP integration as it stands and are repeated after E3 | 100-cycle loop (pattern of `testrig-port-loop.sh`), `pcd-snapshot diff` byte-exact after return to S0, MURAM, FQ and BMan flat, 0 kernel errors | none |
| T-OA-D4 | **Wedges as release blockers.** Root-cause the IPsec NAT-T / IPv6 / fragmented-ESP DPAA wedge (§5; capture dmesg, ethtool and BMan/QMan counters over serial, as its TODO records) before any inline-IPsec release claim. Close the WGFP spread + P6 FMan wedge (§5, about 1 run in 57) before default-on spread | Each §5 row closed, or the feature stays off by default and outside the release claims | none |
| T-OA-D5 | **Release soak.** A mixed-profile soak (routed v4 and v6, NAT, VLAN, PPPoE, WireGuard, bridge) of at least 24 h on the release candidate, with periodic `ask-check` | 0 kernel errors, MURAM and BMan drift flat (§6), no link loss | D1 |

#### Workstream E: VPP / AF_XDP

Both images ship the same VPP 25.10 packages, so VPP is parity, not a lead,
until these pass on the shipped ISO. Detail stays in §4.5 and
`VPP-AFXDP-ZC-FULLSPEED.md`.

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-E1 | **P5 / T-M4-4e.** Per-NAPI batched flush (D8); single stream at least 3.0 Gbit/s for 60 s; TRex S2 NDR | Measured on the shipped ISO with the loss criterion declared; raw data kept | none |
| T-OA-E2 | **P6 multi-worker decision (D9).** Record the decision; if S2 stays single-queue by construction, say so in the release notes | Decision recorded with its measurement | E1 |
| T-OA-E3 | **P7 / T-M4-5a/4g.** Fold into `vyos-1x-010-vpp-platform-bus.patch` and add the cold-boot CI ISO gate. Promote `specs/vpp-dpaa1-ls1046a-spec.md` from DRAFT, label its 2.47 Mpps figure as unmeasured until measured, and refresh or archive `plans/VPP.md` | Cold-boot ISO gate passes; the spec and plan agree with measurements | E1, E2 |

#### Workstream F: evidence and claims

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-F1 | **Same-rig head-to-head against the NXP-vendor VyOS image.** Boot the published `we-are-mono/vyos` ISO (SHA256 verified) and ours on the same DUT and rig. Run the same campaigns: 16×6 `iperf3` matrix, TRex NDR/PDR, 64 B flow-scaling ladder, WireGuard, PPPoE, VLAN, bridge, and a completeness battery (NAT64, RTSP, NetFlow, QoS, IPsec). Today's comparators (§1.1) are the vendor ASK under OpenWrt (kernel `6.12.118`), not the NXP-vendor VyOS image. Method and verdict rules stay in `ASK2-VENDOR-PARITY.md`; raw data kept, no trimming (§4.1); the operator installs images (§6) | One paired verdict table per cell. The claim is made only for cells where ASK2 is at or above the NXP-vendor VyOS image under one stated loss criterion; every cell below it has an owner task. The IPsec cell stays a reported loss until G9 passes | A, B6, D1, G1 |
| T-OA-F2 | **Claim hygiene.** (a) The README says "lossless 3 Mpps hardware scaling up to 303,104 active flows", while `benchmarks.md` records that figure at 0.0044 % loss under a ≤ 0.01 % criterion and defines NDR at ≤ 0.001 %: state the criterion beside every figure. (b) State how best-of-N figures were chosen and show single-stream and multistream WireGuard separately. (c) The README calls `ask.ko` "in-tree"; it is out-of-tree (`kernel/ask/oot-modules/ask`) and only the PCD subsystem is in the kernel. (d) Confirm every documented offload default against `show offload config` on the exact ISO. (e) Do not cite the vendor's deployment-scale claims as evidence | Every public figure traces to a run with its criterion and selection rule; README and plan statements agree with the image | none |
| T-OA-F3 | **Release evidence bundle.** Publish with each release the manifest (B2), the signature and SHA256 check (B7), the qualification record (B6) and the F1 table once it exists | Bundle attached to the release | B2, B6, B7, F2 |

#### Workstream G: keep and extend the lead

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-OA-G1 | **Lead regression gates.** Keep a host gate and a board smoke per release candidate for the areas where the comparison found ASK2 ahead: the per-port, per-family `offload ipv4\|ipv6` CLI and auto flowtable (`vyos-1x-058`: priority 10, established TCP/UDP, FTP/SIP/PPTP exclusions); the CEETM QoS CLI (`vyos-1x-061`); the Suricata/NFQUEUE guard (`vyos-1x-062`, `ask_inspection_guard.py`); `show offload`; IPFIX export; and the S0/S1/S2 validator. The fixup and roundtrip patch gates stay mandatory | Each runs in B6 on the exact ISO; a regression blocks publication | none |
| T-OA-G2 | **Scale and QoS evidence on release candidates.** Re-run the flow-scaling ladder (default admission 262,144 directions against the vendor budget of 32,768) and the QoS phases, recorded under the F2 criterion | No regression against `ASK2-FLOW-SCALING-PLAN.md` and `ASK2-QOS-CEETM-PLAN.md`; the F1 comparison includes both | none |

### 4.11 R&D edge channel

Goal: run ASK2 on the newest stable and preview Linux and networking components
as an opt-in research channel, find breakage the day it appears upstream, and
promote a component to the release line only with evidence. §1.4 holds the
version baseline and the porting evidence. Task IDs use the prefix `T-EDGE-`
and a workstream letter: C (channel and guardrails), K (kernel), V (VPP),
N (networking userland), B (base OS), Q (qualification and promotion).

**Channel rules.**

1. **A channel, not a branch.** Repository rules allow only `dpaa1` and `main`. The
   edge channel is a second pin file (`versions.edge.lock`) and a workflow input
   on the existing reusable build, not a branch. Default builds read only
   `versions.lock`; `sync-versions-lock.yml` never writes the edge lock.
2. **Edge is never a release.** Edge ISOs carry `-edge` in the name and version,
   are published only as GitHub pre-releases, and never become the rollback
   target. Edge evidence is recorded apart from release evidence (§6) and does not
   count toward the §4.10 claim. A defect that also reproduces on the release
   line is a release defect.
3. **One variable per board run.** Components move up the ladder below in order;
   CI may build several in parallel, but a board run changes one layer from the
   last passing combination. The last good manifest per layer is kept for bisection.
4. **Fail closed.** A partially applied kernel patch, a dropped Kconfig symbol, a
   missing required package or a pin that two scripts resolve differently fails
   the edge build. No "bootstrap mode".
5. **Safety rules are unchanged.** Agents write the gates and tooling and never
   touch hardware; the operator installs images (§6). Edge board time uses a
   dedicated DUT or is marked in the record. Silicon-facing changes keep the
   Qdrant, spec and independent-review gates of §3.1.1. Porting flowtable
   ownership, revocation and lifetime code (T-EDGE-K2) needs independent review.
6. **Upstream first.** Prefer an upstream fix or a minimal carried patch, and
   retire a local patch when upstream supersedes it. Rebased VyOS VPP patches are
   offered back to `vyos/vyos-vpp-patches`.

**Board ladder.** Each step needs its gate to pass before the next starts.

| Step | Change from the previous step | Gate |
|---|---|---|
| 0 | Release ISO (6.18.65) on the edge DUT: baseline | Baseline numbers and variance recorded (Q2) |
| 1 | Kernel 7.3.x, release userland (K1–K4) | S0 boot and S1 gates (K3, K4) |
| 2 | Newer userland tools (N1) | Tool-output parsers and VPP attach unchanged |
| 3 | VPP 26.10 (V1–V3) | P2 and P4 gates on 26.10 |
| 4 | strongSwan 6.1.0, FRR 10.8, netfilter userland (N2–N4) | VyOS smoketests for each, then S1 repeat |
| 5 | Kernel 7.4-rcN, then 7.4 (K6) | Replay, build and S0 smoke per candidate |
| 6 | Base OS (B1), only after steps 1 to 4 are green | Go or no-go memo |

**Edge exit criteria.** The channel is established when all hold:

1. A reproducible edge ISO built from `versions.edge.lock` boots on the DUT with
   kernel 7.3.x. All five ports link after N cold and N warm boots (declare N
   first), and the manifest lists every resolved revision.
2. The full patch stack (board `series`, common fixes, every fixup in
   `bin/kernel-fixups/`) applies with zero partial patches, and
   every reject in the replay report is classified (T-EDGE-C4).
3. S1 passes on that kernel: `ask-check`, the offload quick matrix, A14,
   `testrig-port-loop.sh`, PPPoE churn and G3 revocation (T-EDGE-K4).
4. VPP 26.10 passes the P2 and P4 gates (T-EDGE-V3).
5. A replay and build report exists within 7 days of every new mainline release
   candidate (T-EDGE-K6).
6. The debug flavor boots and runs S1 traffic with no lockdep, KASAN or KFENCE
   report that is not triaged (T-EDGE-C5).
7. strongSwan 6.1.0, FRR and the netfilter and BPF userland tools build and pass
   the VyOS smoketests for their areas (T-EDGE-N1 to N4).

#### Workstream C: channel and guardrails

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-C1 | **Edge channel contract.** Add `versions.edge.lock` (kernel, VPP, FRR, strongSwan, libbpf, xdp-tools, iproute2, nftables set, vyos-1x ref), a `channel` input on the reusable workflow, the `-edge` naming, pre-release publication and the manifest of every resolved revision. Pin by commit SHA, not only by tag | A default build never reads the edge lock (negative test). An edge ISO's manifest names every revision; two edge builds from one lock give the same package set | none |
| T-EDGE-C2 | **One pin, preview versions.** Today `_valid_kver()` in `kernel/common/scripts/sync-kernel-version.sh` accepts only `X.Y.Z`; `bin/ci-build-packages.sh` (lines 69–104) reads `defaults.toml` directly; `bin/ci-compile-mono-dtb.sh` (48–61) has its own fallback (6.18.28); an alternative fetch script hardcodes `cdn.kernel.org/.../v6.x`; and the daily sync rewrites the release lock. Make one resolver authoritative for both channels, accept `-rcN`, fetch from a pinned commit on a mirror (kernel.org was unreachable from the analysis host) and verify the commit SHA | Every consumer prints the same kernel version for the edge lock; a deliberate disagreement fails the build; an `-rcN` pin resolves and builds | C1 |
| T-EDGE-C3 | **Fail-closed kernel patching for edge.** `bin/ci-setup-kernel.sh` (lines 1353–1362) warns and continues with partially applied patches in bootstrap mode. For edge make it fatal, together with a Kconfig check that fails when a symbol set in `kernel/common/kernel-config/*.config` disappears after `olddefconfig`. Decide separately whether the release line keeps bootstrap mode | Edge build fails on one forced reject and on one dropped symbol, naming the patch or symbol | C1 |
| T-EDGE-C4 | **Upstream radar and patch replay.** Automate the §1.4 replay: every kernel patch group, in order, with `git apply --3way` against the latest stable tag and latest mainline rc; the fixup count gates (`bin/test-fixups.sh`); the 37 VPP patches against `stable/2610` and `master`; the vyos-1x and vyos-build patches against `rolling`. Report per patch the hunks rejected. Add a commit report for the watch list in §1.4 finding 5 (flowtable, `net/xdp`, DPAA, FMan, QBMan, CAAM, WireGuard, phylink, `pcs-lynx`, `mxl-gpy`, `lib/crypto/arm64`, `arch/arm64` NEON headers). Extend `patch-rot-check.yml`, whose kernel step is advisory | A weekly report with per-patch results; a deliberately conflicting patch is named; the watch list flags a change in a watched file | C1 |
| T-EDGE-C5 | **Debug flavor.** Compose the existing `kunit` (`PROVE_LOCKING`, RCU checks) and `kasan` inputs into an `edge-debug` ISO and evaluate adding KFENCE, UBSAN bounds, `DEBUG_ATOMIC_SLEEP`, SLUB debug and kmemleak (KFENCE may suit the throughput flavor because of its low cost). The flavor is for correctness, never for performance claims | S0 idle and S1 traffic boots with zero untriaged reports; each report is classified as ours, upstream or noise | C3, K3 |
| T-EDGE-C6 | **Edge scorecard and bisect ladder.** Keep a table of the last good revision per layer, the board-ladder step each reached and the delta against the release baseline. Provide a script that rebuilds with one layer reverted | A failing step is bisected to one layer using only the scorecard | C1 |

#### Workstream K: kernel 7.x

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-K1 | **Build feasibility on 7.3.8.** With C2 and C3 in place, replay the exact stack (`kernel/common/patches/board/series`, `kernel/common/patches/fixes/`, `bin/kernel-fixups/F_*.py`), diff the resolved `.config` against the release `.config`, build the arm64 `Image`, DTB and modules, build `ask.ko` against that tree's `Module.symvers`, and check module signing. Record every reject, every dropped symbol and every compile error | Build green, zero partial patches, zero silent config drops, a written reject and error report. The static `bin/test-fixups.sh` gate is not sufficient: it checks syntax, not application | C2, C3, C4 |
| T-EDGE-K2 | **Flowtable and revocation contract on 7.x.** Port fixes `140`–`165` and `ask_flow_offload.c`. Fix `155` rejects 8 of 24 hunks on 7.3.8 and 9 on 7.4-rc5: keep its admission fences, NAT-preserving revocation and deferred lifetime, and drop only what upstream's `nf_flow_dst_check()` and `dst_cache` rework supersedes (record each drop). Replace `out.hw_ifidx` in `ask_flow_cookie_pppoe()` and the revocation matchers (about lines 3676–3717 and 6657–6710 of `ask_flow_offload.c`) with a deliberately designed physical-versus-logical interface source; do not rename the member. Confirm that upstream's new HW-admission rejection of flows with `tun_num` matches ASK2 policy. Adapt withdrawal tests to the netns-scoped `nf_flow_table_cleanup()` of 7.4 | Host tests updated and green: `tests/ask_policy_revocation.py`, `tests/ask_t1_lifetime.py`, `bin/test-nf-flow-revocation.py`, `bin/test-nf-flow-withdrawal.py`. Board (K4): G3 and global flush, A14 and T2 disengage under load behave as on 6.18. Independent review of the ownership and lifetime changes | K1 |
| T-EDGE-K3 | **S0 bring-up on 7.3.x.** Boot, eMMC and USB, all five ports, the SGMII lane reset and link watchdog (`08eda472`) and `fsl,lane-macs`, CAAM self-tests with the A24a GCM refusal preserved. Review the upstream changes in CAAM (21 commits since 6.18), phylink (23), `pcs-lynx` (5), `mxl-gpy` (4), FMan (6), DPAA (5) and QBMan (4) against the ASK2 and board patches that touch the same files | Cold and warm reboot cycles (N declared first, D1 procedure) with link on all five ports every time; clean `dmesg`; the review notes list each upstream change that touches a patched file | K1 |
| T-EDGE-K4 | **S1 qualification on 7.3.x.** `ask-check`, `testrig-offload-quick.sh`, A14 v4 and v6, `testrig-port-loop.sh` 100 cycles, PPPoE `MODE=mix` and `MODE=kill`, bridge, QoS, then a paired performance run against the release ISO on the same DUT (Q2) | Same pass criteria as the release line; no regression beyond the measured baseline variance; MURAM, FQ and BMan counters flat; zero kernel errors | K2, K3 |
| T-EDGE-K5 | **WireGuard fastpath and AF_XDP/S2 on 7.x.** (a) Rework `fastpath.c`: pass an explicit `struct user_fpsimd_state` to `kernel_neon_begin()` and `kernel_neon_end()` (or `scoped_ksimd()`) on every exit path; re-sync the private `chacha_4block_xor_neon()` and `poly1305_blocks_*()` prototypes to the 7.4 `size_t` signatures conditionally on version; review the 23 upstream WireGuard commits. (b) Re-audit `kernel/common/files/drivers/net/ethernet/freescale/dpaa/af_xdp_pool/` against `xdp_sock_drv.h` (7.3 `NETDEV_XDP_ACT_XSK` and fragment-list validation; 7.4 frags flag in `xsk_buff_set_size()`) and re-check the F_101, F_274, F_275 and F_276 fixup counts | WGFP builds on 7.3.8 and 7.4-rc5 and passes the 600 s soak (`testrig-wgfp-soak.sh`) with exact BMan drift; AF_XDP ZC passes the P2 and P4 gates | K1 |
| T-EDGE-K6 | **Release-candidate cadence.** After K4 is green: for each mainline 7.4-rcN, run the C4 replay and a build-only job (kernel, DTB, `ask.ko`, out-of-tree modules) within 7 days of the tag; board-smoke every second candidate, or at once when a watched file changed. Then move to 7.4 and track the newest stable 7.x.y within 7 days of its release | The §4.11 exit criterion 5 holds; each candidate has a replay report and a build result in the scorecard | K4, C4 |
| T-EDGE-K7 | **Upstream-feature spikes (time-boxed, go or no-go recorded).** (a) The upstream flowtable tunnel descriptors (`struct flow_offload_tunnel`, tuple `tun` and `tun_num`, present in 7.3.8) against the ASK2 tunnel gap (T-OA-C1, C3). (b) `XFRM_MSG_MIGRATE_STATE` (Linux 7.2 and later, used by strongSwan 6.1) and the packet-offload path against T-OA-C2. (c) AF_XDP busy-poll (VPP 26.10 sets `SO_PREFER_BUSY_POLL` and `SO_BUSY_POLL_BUDGET`) against DPAA NAPI behaviour | One short memo per spike: what upstream offers, what ASK2 would need, measured or reasoned verdict. No dataplane code until a spike says go | K4 |

#### Workstream V: VPP 26.10

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-V1 | **Rebase the VyOS VPP patch series onto `stable/2610`.** 24 of 37 apply now. Classify each of the 13 failures as upstreamed, rebased or dropped (start with `0008`–`0014`, `0018` for the policer move to `src/plugins/policer`, `0022`, `0024`, `0025`, `0030` and `0035`), then build the `.deb` set through the `scripts/package-build/vpp` mechanism | All 37 classified; the package builds; the VyOS VPP smoketests (linux-cp, PPPoE, DET44, policer, IPsec XFRM sync) pass on a board or in the CI harness the series uses; the rebased series is offered to `vyos/vyos-vpp-patches` | C4 |
| T-EDGE-V2 | **DPDK pin.** VPP 26.10 pins DPDK 26.07. Test 26.11 (released 2026-11-26) only by an explicit `dpdk_version` override with a verified tarball hash, after V1. Value for ASK2 is limited because the DPAA1 data path uses AF_XDP | `vpp-plugin-dpdk` loads; no change to the AF_XDP path; override documented | V1 |
| T-EDGE-V3 | **AF_XDP plugin re-audit and S2 re-validation on 26.10.** `device.c`, `input.c` and `output.c` changed by 687, 290 and 236 lines. Re-verify each assumption in `VPP-AFXDP-ZC-FULLSPEED.md` against the 26.10 code: the 16-slot refill threshold, `recvmsg(MSG_DONTWAIT)` only when `NEED_WAKEUP` is set, `XDP_USE_NEED_WAKEUP` and unaligned chunks, and the `no_syscall_lock` setting in `data/vyos-1x-010-vpp-platform-bus.patch`. Assess the new busy-poll, multi-buffer (`mb_head_bi`) and program-detach behaviour, and the libxdp and libbpf versions it needs (N1). Re-run P2 and P4, then the §4.10 E1 to E3 gates on 26.10 | P2 (ping 10 of 10, 5 attach and detach cycles) and P4 pass on 26.10; each audited assumption is confirmed or the plan text corrected; E1 throughput recorded with its loss criterion | V1, K5, N1 |
| T-EDGE-V4 | **New 26.10 features (time-boxed).** Read, then decide go or no-go on: `soft-rss` (its name and sources suggest software RSS, which could bear on the single-queue S2 limit in P6; a hypothesis until the design is read and measured), `sfdp_services`, `npol` and `ip6_dad_autoremove` | One memo per feature with a measured or reasoned verdict | V3 |

#### Workstream N: networking userland

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-N1 | **Tool bumps, one package per build.** libbpf 1.8.0, xdp-tools and libxdp 1.6.3, wireguard-tools 1.0.20260223, iproute2 and ethtool to the newest that builds, bpftool 7.8.1. VPP's `af_xdp` plugin links `libxdp.a` and `libbpf.a`, so the build must supply the static libraries. Use the `package.toml` pattern already used for libbpf (`debian/1.7.0-1_exp1`) | The image builds; the output formats parsed by `ask-check`, the hardware tools and the VyOS op-mode scripts are unchanged (add parser tests where missing); VPP `af_xdp` attaches | C1 |
| T-EDGE-N2 | **strongSwan 6.1.0.** Rebase the VyOS DMVPN patchset and the Debian packaging (the pinned package is `debian/6.0.7-1`; Debian sid carries 6.1.0). Document the IKEv1 default change against the vyos-1x handler. Re-test the T-OA-C2 `hw_offload` design on this baseline. Treat this as the fastest promotion candidate (Q4) because its NEWS lists security fixes that the 6.0.7 entry does not | VyOS IPsec, VTI and DMVPN smoketests; IKEv2 interoperability with a second implementation; IKEv1 behaviour recorded; `XFRM_MSG_MIGRATE_STATE` exercised on a 7.2 or later kernel | C1; K3 for the migrate check |
| T-EDGE-N3 | **FRR 10.8 and master.** Build `stable/10.8` once it is tagged and `master` (10.9.0-dev) as non-default variants through the VyOS `package.toml` pattern, with libyang 3.13.6 unless the build needs more. Test route churn against offloaded flows (the G3 wire-level blackhole and `a14-neigh` cases) | VyOS BGP, OSPF, IS-IS, BFD and VRF smoketests; G3 and neighbour revocation behave as on 10.7.1 | C1 |
| T-EDGE-N4 | **Netfilter userland and out-of-tree modules.** nftables 1.1.x, libnftnl 1.3.x, conntrack-tools 1.4.9 with the matching libmnl and libnl, verified against the kernel's netlink attributes and the `vyos-1x-058` auto-flowtable generator. Build the T-OA-A1 to A3 modules (Jool, `nf_conntrack_rtsp` and `nf_nat_rtsp`, `ipt_NETFLOW`) and accel-ppp-ng's kernel parts against 7.3.8 and 7.4-rc5 headers so the completeness work does not tie the image to 6.18 | VyOS firewall, NAT and conntrack smoketests; generated nft rulesets load; `python3-nftables` imports; each out-of-tree module builds or has a classified failure | K1 |
| T-EDGE-N5 | **Weekly vyos-1x refresh.** Rebase onto `rolling` HEAD (175 commits ahead of the pin at 2026-12-06) on the edge channel through the fixup and roundtrip gates, and record the base age. Shares the mechanism of T-OA-B5; edge runs ahead of release | A refresh passes `patch-rot-check.yml` and `ci-setup-vyos1x.sh` with the restored tests (T-OA-B3) | C1 |

#### Workstream B: base OS

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-B1 | **Debian 13 spike (time-boxed; go or no-go).** The VyOS rolling base is still Debian 12. Debian 13 ships systemd 257, glibc 2.41, OpenSSL 3.5, Python 3.13 and GCC 14, and carries newer iproute2, libbpf, xdp-tools and nftables than the Debian 12 set. Check build container, live-build for arm64, `vyos-1x` on Python 3.13, the VyOS-patched packages (OpenSSL `+vyos1`, vyatta-bash, strongSwan) and the OCaml and Go tooling. Start only after ladder steps 1 to 4 are green, because a base change multiplies the variables. Do not bump systemd 262 or OpenSSL 4.x independently of this decision | A memo with build and boot evidence that either opens an `edge-trixie` flavor or lists the blocking packages. If no-go, selective builds (N1 to N4) remain the way to newer components | K4, V3, N2 |

#### Workstream Q: qualification and promotion

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-Q1 | **Tiered edge gates.** Tier A (CI, every edge change): build, replay, host tests. Tier B (board, per ladder step): S0 boot and links, `ask-check`, `testrig-offload-quick.sh`, debug-flavor boot. Tier C (weekly, newest edge): 24 h mixed soak (D5 harness), cold and warm reboot cycles (D1 procedure), upgrade and rollback to the last release ISO (D2) | One record per edge ISO: SHA256, boot type, tier results (§6) | C1, C6 |
| T-EDGE-Q2 | **Paired performance against the release ISO.** Same DUT, same rig, same boot type; declare the loss criterion and the regression threshold from the measured baseline variance before the run; keep raw data; show single-stream and multistream WireGuard separately (T-OA-F2) | Edge scorecard shows deltas per cell; a regression has an owner task; no edge figure is quoted without its criterion | C6, K4 |
| T-EDGE-Q3 | **Re-test the open defects on edge.** Run the reproductions for the SGMII link loss (GitHub issue 53), the IPsec NAT-T, IPv6 and fragmented-ESP wedge, and the WGFP spread plus P6 wedge (§5) on the edge kernel, with the capture the §5 rows prescribe. A negative result is a result. A defect is closed for the release line only by T-OA-D1 or D4 on the release ISO | One note per defect: reproduced, not reproduced in N runs, or not run, with the evidence | K3, K4 |
| T-EDGE-Q4 | **Promotion gate.** A component or series moves from edge to the release line only by changing `versions.lock` through the normal `dpaa1` to `main` flow, after: an edge soak of N weeks with no unexplained kernel error (declare N first; proposed minimum 2); T-OA-B6 and D1 to D5 on the promoted combination; no open §5 regression against the release line; a named rollback ISO | A promotion record per component with these items; kernel and VPP are promoted as series, not as single patches | Q1 to Q3 |

## 5. Open defects and limitations

| Item | Remaining issue / next gate |
|---|---|
| Image ships handlers without their backends (2026-12-06 static comparison of `2026.12.04-0524-rolling`) | The `nat64` handler runs `jool`, the flow-accounting handler starts `ipt_netflow`, and the RTSP conntrack option needs `nf_conntrack_rtsp`/`nf_nat_rtsp`; none of those backends is in the image (§1.3). Behavior on a board was not observed. Next gate: T-OA-A1 to A4, then T-OA-B1 and B2 so a stripped dependency cannot ship again |
| SGMII 1G link loss after warm reboot (GitHub issue 53, open; eth0–eth2, SerDes 1 / GPY115C) | Link drops after a warm reboot and about 16–24 h of uptime and recovers only with a full reboot. Fix `08eda472` (2026-12-04 10:53 UTC) is newer than the published `2026.12.04-0524-rolling` (built 05:30 UTC) and has no release-image evidence. Next gate: T-OA-D1 |
| Kernel 7.x does not build with the current flowtable patches (static replay 2026-12-06 against upstream 7.3.8 and 7.4-rc5; nothing built or booted) | Common fix `155` rejects 8 of 24 hunks on 7.3.8 and 9 on 7.4-rc5; `flow_offload_tuple.out.hw_ifidx` no longer exists, and `ask_flow_offload.c` uses it for PPPoE cookies and revocation matching. Fix `165` applied although `155` did not, so its meaning on 7.x is unproven. The board `series` and the fixups were not replayed. Next gate: T-EDGE-K1, K2 (§4.11). The 6.18 release line is unaffected. |
| WireGuard fastpath uses the arm64 NEON API of 6.18 (2026-12-06, static) | `fastpath.c` calls `kernel_neon_begin()` and `kernel_neon_end()` without arguments; 7.3.8 and 7.4-rc5 require a `struct user_fpsimd_state *` (probe: compile failure). Its private ChaCha and Poly1305 prototypes also differ from the 7.4-rc5 `size_t` signatures (silent). Next gate: T-EDGE-K5. |
| VyOS VPP patch series on VPP 26.10 (2026-12-06, shallow clones, sequential `git am --3way`) | 24 of 37 patches apply to `v26.10` and 37 of 37 to `stable/2510`; some of the 13 failures may be cascades. The `af_xdp` plugin changed substantially (`device.c` 687, `input.c` 290, `output.c` 236 lines), so the assumptions in `VPP-AFXDP-ZC-FULLSPEED.md` are unverified on 26.10. Upstream VyOS still builds `stable/2510`. Next gate: T-EDGE-V1, V3. |
| strongSwan 6.0.7 (shipped) versus 6.1.0 (2026-12-06, NEWS read; exploitability not assessed) | The 6.1.0 NEWS lists 11 CVE fixes, including a libcharon use-after-free on IKEv2 rekey collisions described as potentially remotely exploitable; the 6.0.7 entry lists one. No later 6.0.x tag exists. Whether the VyOS configuration reaches the affected code is not established. Next gate: T-EDGE-N2, then a release decision through T-EDGE-Q4. |
| NAT44 1-stream intra-flow SACK reordering (2026-12-01, device A `2026.11.29-2050-rolling`, `6.18.65-1-vyos`) | **RESOLVED (rig defect, not ASK2, 2026-12-02):** Root cause was Intel X710 `GLQF_HASH_INSET` RSS hash corruption on `dell1`/`dell2` left behind after DPDK/TRex `vfio-pci → i40e` rebind without `globr`, spraying single untagged IPv4 flows across all 8 RX queues (same bug reproduced on vendor OpenWrt `device-b`). After X710 reset (`globr` on `dell1`, clean reboot on `dell2` after `i40e` `-EIO`) and `testrig-gen-tune.sh apply`, 1-flow UDP landed on `1` RX queue in both directions (`root` and `n106`), and `device-a` post-`globr` re-measurements all returned to line rate with clean `hw_ratio`: `nat-v4` 1s `9.412` (`ratio=1.03`), `nat-v4-rev` 1s `9.413` (`retr=15`, `ratio=1.03`, was `3.82`), `pppoe-down-v4` 1s `9.363` (`ratio=1.03`, was `6.06`), `Port forward over PPPoE` Down 1s `9.36` / Both `17.9` (was `6.05`/`16.3`), `Shaper` 10G HW Up/Down `9.42` / Both `17.9` (was `8.59`/`13.1`), `Bridge IPv4` 1s Up/Down `9.42` / Bidir `17.62` (was `9.34`/`9.17`/`13.4`). Rig hardened via `bin/testrig-trex-rebind.sh` (automatic `globr`), `bin/testrig-gen-tune.sh rss-check|globr`, and `bin/testrig-offload-quick.sh` pre-flight `rss-check` + `HW_RATIO_MAX=1.35`. |
| IPsec NAT-T / IPv6 / fragmented ESP DPAA network wedge (2026-12-01, device A `2026.11.29-2050-rolling`, `6.18.65-1-vyos`) | With ASK2 disengaged and Linux `xfrm` + CAAM-JR (`rfc4106-gcm-aes-caam`), plain unfragmented IPv4 ESP (`mtu 1400 advmss 1360`, JR IRQs spread to CPUs 1–3) passes 24 consecutive runs cleanly (`1T` `1.61`/`1.03`/`1.64` Gbit/s, `4T` `2.44`/`1.23`/`2.00` Gbit/s, `3.74M` JR IRQs), whereas `encap espinudp 4500` (NAT-T, 2/2 even at `mtu 1380`), IPsec IPv6 (1/1 at `mtu 1380`), and un-clamped fragmented IPv4 ESP wedge all DPAA networking including `eth0` (`No route to host`) while `ttyS0` remains alive at `vyos login:`. **TODO:** capture `dmesg` + `ethtool -S` + BMan/QMan counters over serial during a repro to isolate whether `dpaa_eth` headroom/GSO or CAAM-JR descriptor errors wedge the shared BMan pool. |
| Live-load port disengage `-EBUSY` (2026-11-25, device A `2026.11.24-1847-rolling`) | **RESOLVED** on cold-boot `2026.11.25-0736-rolling` (`1a2bde72`): added `nf_flow_table_fence_begin()`/`synchronize_rcu()`/`nf_flow_table_fence_end()` in `ask_flow_port_withdraw()` and `ask_flow_v6_frag_flush_sync()`. Verified 5 IPv4 + 3 IPv6 disengage/re-engage cycles under active `iperf3 -P 4 --bidir` with `0` `-EBUSY`, `testrig-ask2-bridge.sh MTUS="1500 9000"` PASS, `ask-check` `47/49 OK, 0 FAIL`. |
| F-308 margin 260 vs jumbo frames (2026-11-08, device A/2054) | While ask.ko's adaptive alignment holds a port at RX start margin 260 (VLAN↔untagged offloaded traffic), every frame needing a second RX buffer (> ~3.5 KB) is lost on that port, all paths, v4/v6; margin 256 carried selected MTU 9000 traffic. Fix in `ask_align.c`: `ask_align_gate()` keeps 256 when the port MTU exceeds `ASK_ALIGN_B_MAX_MTU` (3000, measured) and pulls a 260 port back after an MTU increase; host test `tests/ask_align.py`. **Cold-boot verified 2026-11-24** (`device-a`, `2026.11.24-1847-rolling`, `75f93351`): MTU 1500 `vlan-port` switched `256 -> 260` (`16.3/15.7` bidir, `+23.7%`/`+20.9%` over device B), while MTU 9000 stayed gated at `256` with all five `*-9k` rows passing 100% HW (`unicast-9k` `18.8/18.7`, `nat-9k` `18.6/18.7`, `vlan-9k` `18.7/18.7`, `bridge-9k` `18.9/18.8`, `vlan-port-9k` `14.5/14.5`). Residual: because 9k stays on misaligned margin `256` alongside F-316's `276`-frame 9k CGR and shared `0216` VLAN stats scratch, `vlan-port-9k` bidir trails device B by `-3.5%`/`-2.9%` (`14.5/14.5` vs `15.1/14.9`). |
| IPv6 ND under forwarded traffic (2026-10-23, `device-a`/`2044`) | RESOLVED, not an ASK2 bug. eth3/eth4 have no fe80 link-local address (`addrgenmode none`), so for forwarded packets `ndisc_send_ns` cannot pick a source for the multicast NS (`ipv6_dev_get_saddr` fails) and no NS is sent; identical with offload disengaged; `ping -I eth3` works because its source is explicit. Adding `fe80::185/64` to eth3 made forwarded ping and the neighbour resolve. Fix applied: `set interfaces ethernet eth3|eth4 address fe80::185/64` committed+saved on `device-a`. | Rig config only: give test ports a link-local when testing forwarded IPv6. No kernel change. |
| P4 MTU>1500 wedge (2026-10-22) & 9k BBR ACK lock-out (2026-11-20) | **FIXED** F-270 (ehash ENQUEUE mtu 0xffff on plain routed records), HW-verified 2026-10-23; 9k BBR bidirectional ACK lock-out fixed by 16-FQ per-flow egress sets (`ca0e4321`) + F-316 `ICS_CRED=0x4000` (`c0c84907`, cold-boot validated `667c9cbb`: 18.5 Gbit/s, 0 zero-s), then upgraded in `a94e49f6` to shared frame-mode `priv->offload_cgr` (1,624 frames @ 1500 / 276 @ 9000, preserving `PREFERINCACHE`). **Cold-boot verified 2026-11-21** (`device-a`, `2026.11.21-1724-rolling`, `943610c1`): MTU-1500 8/8 HW (`9.415`/`9.286` Gbit/s unicast, `17.490`/`17.282` bidir) and dynamic MTU CGR scaling (`1624→984→684→1624` across 1280/2500/3600/1500); MTU-9000 shared-CGR matrix and full jumbo acceptance remain open (`ASK2-JUMBO-MTU-PLAN.md`). |
| PPPoE 10k churn gate (2026-10-20) | Stopped at cycle 3482 on `BUG: Invalid wait context` (`ask_vlan_cc_agg_stats` took a mutex under `rcu_read_lock`); fixed lockless in `be246329`; relaunched 2026-10-23 on `.164`, must pass cycle 3482 and reach 10,000 with no kernel BUG | **2026-10-28 `device-a`/`0209` (6.18.59-vyos):** `CYCLES=30 MODE=mix` PASS: 30 session changes incl. server kills at 5/10/15/20/25/30 (old stop points), hardware hits after every reconnect, drains 0, MURAM 58764 baseline, pcd-snapshot clean, 0 kernel errors. The earlier session-flap stops (deferred-replay) are fixed by `55f26a73`; 10k run still to complete.
| Ehash collision chain (2026-10-20) | Hardware never hits a non-head chained record: routed `.156`/0326 shows heads 472/472 hit and entries behind them 472/472 miss; bridge capacity fails the same way. These flows silently stay in software. Root cause: the 210.10.1 walker follows links only through vendor cumulative nodes (byte0 0x80), never from a regular record. Fix F-269 rebuilds each bucket of two or more flows as cumulative nodes (copy-on-write: switch the head, SYNC, then free). **FIXED** in image `2026.10.20-1310` (commit `73b8189d`): on cold-booted `.158`, chain A/B gave 944/944 shared-bucket records hit with 0 misses, and bridge capacity N=8192 hit on 3/3 probes. B2, F-266, A14 v4/v6 and a 10-cycle PPPoE churn all pass on the same boot (bridge plan §6.2). Chains spanning several nodes are also proven: L2_DA 16-byte keys at depth 25 (3 nodes), and routed IPv4/IPv6 50-byte keys at depth 13 (5 nodes). All hit, including after deletes at node edges. Key sizes 14 and 38 are dormant (no producer). Bridge soak PASS 100/100 (2026-10-20) |
| WGFP spread + P6 FMan wedge (2026-11-10, `device-b`) | Under saturated WireGuard spread + P6 (`wgfp_rx_fast=2`) about 1 run in 57 wedges FMan globally: INV0 stuck at `fmfp_extc=0x80000000`, `ehash_sync_wedged`, all ports dead; only a cold power-cycle recovers. About 1 run in 56 also black-holes one stream. Evidence `/mnt/builds/wgfp/plan/wedge-106/`, `soak2/`. | **Blocks default-on spread + P6.** Next: soak with `sercap.py` serial capture (FPM state) before every power-cycle; research doc §16. |
| F-266 / conntrack close | **Cold-boot PASS 2026-11-21** (`device-a`, `2026.11.21-1724-rolling`, `943610c1`): `REUSE=2` v4/v6 (N=100) and **NAT44 FIN (`NAT=1`, N=100)** all passed with 0 `HW_OFFLOAD`, 0 ehash, MURAM 58764, and 0 kernel errors (`bin/testrig-a14.sh f266`). |
| IPv6 fragment-ID reuse | Concurrent oversize flows can corrupt reassembly. Contained in source for non-TCP: one HW-fragmenting IPv6 flow per egress address pair (`ask_v6frag_*` in `ask_flow.c`); TCP exempt by operator decision (MSS clamping). Silicon two-flow check open; `ipv6_hw_frag=0` opt-out stays; PPPoE plan |
| Short non-IP bridge frames | Historical FE hit-path freeze; restrict bridge to v4/v6 until a new cold-boot de-risk gate passes |
| 10G link-down invalidation | Bridge remote-carrier test is limited by the known carrier gap; do not claim it passed |
| F-076 / eth4 debugfs direct arm | Unsupported `hit-engage`/`hit-disengage` can leave RX deaf; production YNL did not reproduce; diagnostic-only investigation, no reopened M3 gate |
| CR-007 | Remove dead Fork-A bookkeeping in consolidation; no requirement to restore CC-tree routing |
| F-122 | Idempotence code exists; confirm repeat engage in current-image lifecycle acceptance |
| VPP ZC refill | Flood can freeze refill and drain pool; separate VPP track |
| A6 residuals | Current paired verdicts/retransmits and VLAN↔port loss investigation, not the closed F-263 RX-stall gate |

Closed CR-003, F-120 and A6-LOSS/Phase 1 are archived. No repeated completed
checklists are required to keep their closure.

## 6. Experiment and gate rules

- Qdrant/register/spec/live-vendor cross-check before FMan/PCD/kernel-fixup
  changes. Cold boot before silicon experiments; record boot type, image SHA,
  kernel, rig and exact conditions. One variable/key/flow/packet class.
- Begin new paths with pings, not floods. Never mutate eth0 experiments;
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
- IPv6 software/pre-HIT tests are capped at ≤100 Mbit/s; use VyOS-configured
  DUT ULAs, not temporary raw addresses lost on commit.
- Operator installs images. Agents publish URL only, never run `add system
  image`/`install image`. Refresh both `latest.iso` and `latest.iso.minisig`;
  operator URL `http://198.18.41.5:8080/iso/latest.iso`.

## 7. Environment and evidence

Current rig: dell1 `.112` → DUT eth3/eth4 → dell2 `.113`;
`bin/testrig-combo-matrix.sh` and `bin/testrig-offload-quick.sh`.
Use `ASK2-VENDOR-PARITY.md` for the current paired method and
`ASK2-PERFORMANCE-TEST-HARNESS.md` for operational detail. Do not mix the
archived 40-second dual-client baseline with the current 30-second
`--bidir` campaign. Old HELGA/heidi/LXC topology is historical only.

## 8. Document ownership and archive

| Document | Owns |
|---|---|
| `benchmarks.md` | Published current ASK2 benchmark results: 16×6 `iperf3` TCP matrix, Dual-TRex NDR/PDR/MRR packet-rate matrix, and 64 B flow-scaling ladder / lossless bisect / `ZONE_DMA` collapse ceiling |
| `ASK2-VENDOR-PARITY.md` | Current comparison scope, evidence and acceptance method |
| `ASK2-BRIDGE-OFFLOAD-PLAN.md` | Remaining bridge design and runbook |
| `ASK2-PPPOE-OFFLOAD-PLAN.md` | Remaining PPPoE acceptance and feature gaps |
| `ASK2-IPSEC-OFFLOAD-PLAN.md` | Tier 1/2 runbook (Tier 1 substrate verified 2026-10-16); must satisfy this plan's current scope/architecture |
| `ASK2-SURICATA-OFFLOAD-PLAN.md` | Inspection modes, limited runtime NFQUEUE prototype and proposed offload safety contract; no production authorization |
| `ASK2-SILICON-TELEMETRY-PLAN.md` | Existing counters and cached YNL/flowtable stats, proposed IPFIX accounting and the sFlow capability gate (per-flow replicator exists, no proven 1-in-N packet selection; exporter design only) |
| `ASK2-QOS-CEETM-PLAN.md` | G10 / T-M6-QOS scoping and phased plan: Two-LFQ-per-CQ SW+HW CEETM sharing, frame-mode CCGR budgeting, SW-qdisc bypass guard, multi-class `ct->mark`/DSCP steering, `HWP->PLCR` / `QM_EXPT_RATE` policing, and CAKE feasibility / Phase 5 WBFS+WRED hardware bufferbloat control |
| `ASK2-FLOW-SCALING-PLAN.md` | R9 capacity evidence, shipped scaling fixes (F-312..F-315, S5(1) neigh cache, S7, S8(3) echo skip), and remaining S0/S1/S3–S8 fast-admission/pressure items |
| `ASK2-PERF-MATRIX-PLAN.md` | ASK2-only six-number capability matrix (Layer A drivers shipped with opt-in live gates + resumable pairs) and Layer B system-metric battery (`M01–M13`, catalogue integration) |
| `TREX-NDR-PERF-PLAN.md` | TRex NDR runner (`bin/testrig-trex-ndr.sh`, `trex-ndr-table.py`), S1 ASK2 measurements, and matched S0/S1/S2 NDR matrix |
| `ASK2-JUMBO-MTU-PLAN.md` | MTU 1280–9000 enablement, F-308 margin guard, F-316 shared offload CGR, and current-build jumbo acceptance gates |
| `VPP-AFXDP-ZC-FULLSPEED.md` | VPP AF_XDP zero-copy follow-up (P2/P4 verified on device B; P5–P7 throughput/integration open) |
| `archive/ASK2-BRIDGE-OFFLOAD-ARCHITECTURE-ANALYSIS.md` | Completed vendor topology/reference analysis |
| `OFFLOAD-CAPABILITY-PLAN.md` | Vendor vs ASK2 mechanism for each remaining capability |
| `CC-ACL-OFFLOAD-PLAN.md` | Static ACL backend (open Phase 2 drop ACL; not a parity blocker) |
| `DUAL-DATAPLANE.md`, `specs/ask2-vlan-cli-grammar.md` §9 | Runtime/CLI contract |
| `specs/reference/nxp-ask-fmc/` | Vendor source oracle, never runtime config |
| `arch/fman-function-inventory.md` | Function/stub inventory |
| `TA-2026-07-18-002-patch-architecture.md` | Canonical patch process |
| `archive/README.md` | Historical documents and relocation map |

The full pre-cleanup master text of 2026-10-19 is preserved as
`archive/ASK2-MASTER-PLAN-2026-10-19.md`: closed-gate narratives (per-port
disable, factory default, regression battery, T-PARITY-10 A/B, T-M8-3
counters and `get-flow`, bridge/PPPoE/IPsec runs). The exact pre-cleanup
master, bridge, PPPoE, IPsec, parity, WireGuard fast-path,
offload-capability, CC-ACL and dual-dataplane texts of 2026-10-15 are
`archive/<original-stem>-2026-10-15.md`; the completed WireGuard software plan
and matrix moved to `archive/` under their original names; the full rewrite
plan is `archive/ASK2-REWRITE-PLAN.md`. Earlier 2026-10-09 snapshots remain
intact. Register layouts, offsets, commands, dates and rejected hypotheses
remain there verbatim; they have not been silently discarded.

When a gate closes, move its detailed evidence to the archive, remove the
completed task from this plan, update the owner/index and reconcile Qdrant.
Retain only the minimum current baseline needed to interpret unfinished work.
