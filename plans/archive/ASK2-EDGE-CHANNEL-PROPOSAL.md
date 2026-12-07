# ASK2 R&D Edge Channel Proposal (Deferred)

**Status:** Historical opt-in research proposal (extracted from `plans/ASK2-MASTER-PLAN.md` v2.45.0 on 2026-12-06; full pre-split snapshot preserved at [`ASK2-MASTER-PLAN-2026-12-06.md`](ASK2-MASTER-PLAN-2026-12-06.md)).

**Historical release-line boundary at extraction:** The release line then stayed on Linux `6.18.65`, VPP `25.10`, and Debian 12 (`bookworm`), tracked in the [current master plan](../ASK2-MASTER-PLAN.md). Two lightweight items from this proposal remained active there because they directly protected 6.18:

1. **strongSwan `6.0.7` vs `6.1.0` CVE assessment** (tracked in `ASK2-MASTER-PLAN.md` §5 and Workstream B).
2. **Weekly advisory upstream patch-rot radar (`T-EDGE-C4`)** extending `.github/workflows/patch-rot-check.yml`.

Everything below activates only if the operator explicitly opts to fund a parallel `edge` channel. Edge results never count toward release-line claims, edge board time never displaces release-blocking gates, and nothing moves to the release line except through `T-EDGE-Q4`.

---

## 1. R&D edge baseline (2026-12-06)

Basis: static analysis only. Upstream tags and commits were read through GitHub
(`git.kernel.org`, `git.netfilter.org` and `packages.vyos.net` were not reachable
from the analysis host; `deb.debian.org` was). Shipped versions come from the
dpkg status of `2026.12.04-0524-rolling`. No board was booted and no full kernel
or VPP build was run. These rows are porting risks to prove, not measured
failures.

| Component | Shipped (release line) | Newest stable | Preview | Edge pin (§2) |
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

Findings that shape §2:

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
   `npol` and `ip6_dad_autoremove`. The `VPP-AFXDP-ZC-FULLSPEED.md` P2–P4 analysis
   was written against the 25.10 code.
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

---

## 2. R&D edge channel design and workstreams

Goal: run ASK2 on the newest stable and preview Linux and networking components
as an opt-in research channel, find breakage the day it appears upstream, and
promote a component to the release line only with evidence. Task IDs use the
prefix `T-EDGE-` and a workstream letter: C (channel and guardrails), K (kernel),
V (VPP), N (networking userland), B (base OS), Q (qualification and promotion).

**Channel rules.**

1. **A channel, not a branch.** Repository rules allow only `dpaa1` and `main`. The
   edge channel is a second pin file (`versions.edge.lock`) and a workflow input
   on the existing reusable build, not a branch. Default builds read only
   `versions.lock`; `sync-versions-lock.yml` never writes the edge lock.
2. **Edge is never a release.** Edge ISOs carry `-edge` in the name and version,
   are published only as GitHub pre-releases, and never become the rollback
   target. Edge evidence is recorded apart from release evidence (`ASK2-MASTER-PLAN.md` §6)
   and does not count toward release-line claims. A defect that also reproduces
   on the release line is a release defect.
3. **One variable per board run.** Components move up the ladder below in order;
   CI may build several in parallel, but a board run changes one layer from the
   last passing combination. The last good manifest per layer is kept for bisection.
4. **Fail closed.** A partially applied kernel patch, a dropped Kconfig symbol, a
   missing required package or a pin that two scripts resolve differently fails
   the edge build. No "bootstrap mode".
5. **Safety rules are unchanged.** Agents write the gates and tooling and never
   touch hardware; the operator installs images (`ASK2-MASTER-PLAN.md` §6). Edge
   board time uses a dedicated DUT or is marked in the record. Silicon-facing
   changes keep the Qdrant, spec and independent-review gates of
   `ASK2-MASTER-PLAN.md` §3.1.1. Porting flowtable ownership, revocation and
   lifetime code (T-EDGE-K2) needs independent review.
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

### Workstream C: channel and guardrails

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-C1 | **Edge channel contract.** Add `versions.edge.lock` (kernel, VPP, FRR, strongSwan, libbpf, xdp-tools, iproute2, nftables set, vyos-1x ref), a `channel` input on the reusable workflow, the `-edge` naming, pre-release publication and the manifest of every resolved revision. Pin by commit SHA, not only by tag | A default build never reads the edge lock (negative test). An edge ISO's manifest names every revision; two edge builds from one lock give the same package set | none |
| T-EDGE-C2 | **One pin, preview versions.** Today `_valid_kver()` in `kernel/common/scripts/sync-kernel-version.sh` accepts only `X.Y.Z`; `bin/ci-build-packages.sh` (lines 69–104) reads `defaults.toml` directly; `bin/ci-compile-mono-dtb.sh` (48–61) has its own fallback (6.18.28); an alternative fetch script hardcodes `cdn.kernel.org/.../v6.x`; and the daily sync rewrites the release lock. Make one resolver authoritative for both channels, accept `-rcN`, fetch from a pinned commit on a mirror (kernel.org was unreachable from the analysis host) and verify the commit SHA | Every consumer prints the same kernel version for the edge lock; a deliberate disagreement fails the build; an `-rcN` pin resolves and builds | C1 |
| T-EDGE-C3 | **Fail-closed kernel patching for edge.** `bin/ci-setup-kernel.sh` (lines 1353–1362) warns and continues with partially applied patches in bootstrap mode. For edge make it fatal, together with a Kconfig check that fails when a symbol set in `kernel/common/kernel-config/*.config` disappears after `olddefconfig`. Decide separately whether the release line keeps bootstrap mode | Edge build fails on one forced reject and on one dropped symbol, naming the patch or symbol | C1 |
| T-EDGE-C4 | **Upstream radar and patch replay** *(also active on release line as weekly advisory check).* Automate the §1 replay: every kernel patch group, in order, with `git apply --3way` against the latest stable tag and latest mainline rc; the fixup count gates (`bin/test-fixups.sh`); the 37 VPP patches against `stable/2610` and `master`; the vyos-1x and vyos-build patches against `rolling`. Report per patch the hunks rejected. Add a commit report for the watch list in §1 finding 5 (flowtable, `net/xdp`, DPAA, FMan, QBMan, CAAM, WireGuard, phylink, `pcs-lynx`, `mxl-gpy`, `lib/crypto/arm64`, `arch/arm64` NEON headers). Extend `patch-rot-check.yml`, whose kernel step is advisory | A weekly report with per-patch results; a deliberately conflicting patch is named; the watch list flags a change in a watched file | none (standalone advisory) / C1 (edge integration) |
| T-EDGE-C5 | **Debug flavor.** Compose the existing `kunit` (`PROVE_LOCKING`, RCU checks) and `kasan` inputs into an `edge-debug` ISO and evaluate adding KFENCE, UBSAN bounds, `DEBUG_ATOMIC_SLEEP`, SLUB debug and kmemleak (KFENCE may suit the throughput flavor because of its low cost). The flavor is for correctness, never for performance claims | S0 idle and S1 traffic boots with zero untriaged reports; each report is classified as ours, upstream or noise | C3, K3 |
| T-EDGE-C6 | **Edge scorecard and bisect ladder.** Keep a table of the last good revision per layer, the board-ladder step each reached and the delta against the release baseline. Provide a script that rebuilds with one layer reverted | A failing step is bisected to one layer using only the scorecard | C1 |

### Workstream K: kernel 7.x

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-K1 | **Build feasibility on 7.3.8.** With C2 and C3 in place, replay the exact stack (`kernel/common/patches/board/series`, `kernel/common/patches/fixes/`, `bin/kernel-fixups/F_*.py`), diff the resolved `.config` against the release `.config`, build the arm64 `Image`, DTB and modules, build `ask.ko` against that tree's `Module.symvers`, and check module signing. Record every reject, every dropped symbol and every compile error | Build green, zero partial patches, zero silent config drops, a written reject and error report. The static `bin/test-fixups.sh` gate is not sufficient: it checks syntax, not application | C2, C3, C4 |
| T-EDGE-K2 | **Flowtable and revocation contract on 7.x.** Port fixes `140`–`165` and `ask_flow_offload.c`. Fix `155` rejects 8 of 24 hunks on 7.3.8 and 9 on 7.4-rc5: keep its admission fences, NAT-preserving revocation and deferred lifetime, and drop only what upstream's `nf_flow_dst_check()` and `dst_cache` rework supersedes (record each drop). Replace `out.hw_ifidx` in `ask_flow_cookie_pppoe()` and the revocation matchers (about lines 3676–3717 and 6657–6710 of `ask_flow_offload.c`) with a deliberately designed physical-versus-logical interface source; do not rename the member. Confirm that upstream's new HW-admission rejection of flows with `tun_num` matches ASK2 policy. Adapt withdrawal tests to the netns-scoped `nf_flow_table_cleanup()` of 7.4 | Host tests updated and green: `tests/ask_policy_revocation.py`, `tests/ask_t1_lifetime.py`, `bin/test-nf-flow-revocation.py`, `bin/test-nf-flow-withdrawal.py`. Board (K4): G3 and global flush, A14 and T2 disengage under load behave as on 6.18. Independent review of the ownership and lifetime changes | K1 |
| T-EDGE-K3 | **S0 bring-up on 7.3.x.** Boot, eMMC and USB, all five ports, the SGMII lane reset and link watchdog (`08eda472`) and `fsl,lane-macs`, CAAM self-tests with the A24a GCM refusal preserved. Review the upstream changes in CAAM (21 commits since 6.18), phylink (23), `pcs-lynx` (5), `mxl-gpy` (4), FMan (6), DPAA (5) and QBMan (4) against the ASK2 and board patches that touch the same files | Cold and warm reboot cycles (N declared first, D1 procedure) with link on all five ports every time; clean `dmesg`; the review notes list each upstream change that touches a patched file | K1 |
| T-EDGE-K4 | **S1 qualification on 7.3.x.** `ask-check`, `testrig-offload-quick.sh`, A14 v4 and v6, `testrig-port-loop.sh` 100 cycles, PPPoE `MODE=mix` and `MODE=kill`, bridge, QoS, then a paired performance run against the release ISO on the same DUT (Q2) | Same pass criteria as the release line; no regression beyond the measured baseline variance; MURAM, FQ and BMan counters flat; zero kernel errors | K2, K3 |
| T-EDGE-K5 | **WireGuard fastpath and AF_XDP/S2 on 7.x.** (a) Rework `fastpath.c`: pass an explicit `struct user_fpsimd_state` to `kernel_neon_begin()` and `kernel_neon_end()` (or `scoped_ksimd()`) on every exit path; re-sync the private `chacha_4block_xor_neon()` and `poly1305_blocks_*()` prototypes to the 7.4 `size_t` signatures conditionally on version; review the 23 upstream WireGuard commits. (b) Re-audit `kernel/common/files/drivers/net/ethernet/freescale/dpaa/af_xdp_pool/` against `xdp_sock_drv.h` (7.3 `NETDEV_XDP_ACT_XSK` and fragment-list validation; 7.4 frags flag in `xsk_buff_set_size()`) and re-check the F_101, F_274, F_275 and F_276 fixup counts | WGFP builds on 7.3.8 and 7.4-rc5 and passes the 600 s soak (`testrig-wgfp-soak.sh`) with exact BMan drift; AF_XDP ZC passes the P2 and P4 gates | K1 |
| T-EDGE-K6 | **Release-candidate cadence.** After K4 is green: for each mainline 7.4-rcN, run the C4 replay and a build-only job (kernel, DTB, `ask.ko`, out-of-tree modules) within 7 days of the tag; board-smoke every second candidate, or at once when a watched file changed. Then move to 7.4 and track the newest stable 7.x.y within 7 days of its release | Edge exit criterion 5 holds; each candidate has a replay report and a build result in the scorecard | K4, C4 |
| T-EDGE-K7 | **Upstream-feature spikes (time-boxed, go or no-go recorded).** (a) The upstream flowtable tunnel descriptors (`struct flow_offload_tunnel`, tuple `tun` and `tun_num`, present in 7.3.8) against the ASK2 tunnel gap (T-OA-C1, C3). (b) `XFRM_MSG_MIGRATE_STATE` (Linux 7.2 and later, used by strongSwan 6.1) and the packet-offload path against T-OA-C2. (c) AF_XDP busy-poll (VPP 26.10 sets `SO_PREFER_BUSY_POLL` and `SO_BUSY_POLL_BUDGET`) against DPAA NAPI behaviour | One short memo per spike: what upstream offers, what ASK2 would need, measured or reasoned verdict. No dataplane code until a spike says go | K4 |

### Workstream V: VPP 26.10

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-V1 | **Rebase the VyOS VPP patch series onto `stable/2610`.** 24 of 37 apply now. Classify each of the 13 failures as upstreamed, rebased or dropped (start with `0008`–`0014`, `0018` for the policer move to `src/plugins/policer`, `0022`, `0024`, `0025`, `0030` and `0035`), then build the `.deb` set through the `scripts/package-build/vpp` mechanism | All 37 classified; the package builds; the VyOS VPP smoketests (linux-cp, PPPoE, DET44, policer, IPsec XFRM sync) pass on a board or in the CI harness the series uses; the rebased series is offered to `vyos/vyos-vpp-patches` | C4 |
| T-EDGE-V2 | **DPDK pin.** VPP 26.10 pins DPDK 26.07. Test 26.11 (released 2026-11-26) only by an explicit `dpdk_version` override with a verified tarball hash, after V1. Value for ASK2 is limited because the DPAA1 data path uses AF_XDP | `vpp-plugin-dpdk` loads; no change to the AF_XDP path; override documented | V1 |
| T-EDGE-V3 | **AF_XDP plugin re-audit and S2 re-validation on 26.10.** `device.c`, `input.c` and `output.c` changed by 687, 290 and 236 lines. Re-verify each assumption in `VPP-AFXDP-ZC-FULLSPEED.md` against the 26.10 code: the 16-slot refill threshold, `recvmsg(MSG_DONTWAIT)` only when `NEED_WAKEUP` is set, `XDP_USE_NEED_WAKEUP` and unaligned chunks, and the `no_syscall_lock` setting in `data/vyos-1x-010-vpp-platform-bus.patch`. Assess the new busy-poll, multi-buffer (`mb_head_bi`) and program-detach behaviour, and the libxdp and libbpf versions it needs (N1). Re-run P2 and P4, then the `ASK2-MASTER-PLAN.md` §4.10 E1 to E3 gates on 26.10 | P2 (ping 10 of 10, 5 attach and detach cycles) and P4 pass on 26.10; each audited assumption is confirmed or the plan text corrected; E1 throughput recorded with its loss criterion | V1, K5, N1 |
| T-EDGE-V4 | **New 26.10 features (time-boxed).** Read, then decide go or no-go on: `soft-rss` (its name and sources suggest software RSS, which could bear on the single-queue S2 limit in P6; a hypothesis until the design is read and measured), `sfdp_services`, `npol` and `ip6_dad_autoremove` | One memo per feature with a measured or reasoned verdict | V3 |

### Workstream N: networking userland

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-N1 | **Tool bumps, one package per build.** libbpf 1.8.0, xdp-tools and libxdp 1.6.3, wireguard-tools 1.0.20260223, iproute2 and ethtool to the newest that builds, bpftool 7.8.1. VPP's `af_xdp` plugin links `libxdp.a` and `libbpf.a`, so the build must supply the static libraries. Use the `package.toml` pattern already used for libbpf (`debian/1.7.0-1_exp1`) | The image builds; the output formats parsed by `ask-check`, the hardware tools and the VyOS op-mode scripts are unchanged (add parser tests where missing); VPP `af_xdp` attaches | C1 |
| T-EDGE-N2 | **strongSwan 6.1.0.** Rebase the VyOS DMVPN patchset and the Debian packaging (the pinned package is `debian/6.0.7-1`; Debian sid carries 6.1.0). Document the IKEv1 default change against the vyos-1x handler. Re-test the T-OA-C2 `hw_offload` design on this baseline. Treat this as the fastest promotion candidate (Q4) because its NEWS lists security fixes that the 6.0.7 entry does not | VyOS IPsec, VTI and DMVPN smoketests; IKEv2 interoperability with a second implementation; IKEv1 behaviour recorded; `XFRM_MSG_MIGRATE_STATE` exercised on a 7.2 or later kernel | C1; K3 for the migrate check |
| T-EDGE-N3 | **FRR 10.8 and master.** Build `stable/10.8` once it is tagged and `master` (10.9.0-dev) as non-default variants through the VyOS `package.toml` pattern, with libyang 3.13.6 unless the build needs more. Test route churn against offloaded flows (the G3 wire-level blackhole and `a14-neigh` cases) | VyOS BGP, OSPF, IS-IS, BFD and VRF smoketests; G3 and neighbour revocation behave as on 10.7.1 | C1 |
| T-EDGE-N4 | **Netfilter userland and out-of-tree modules.** nftables 1.1.x, libnftnl 1.3.x, conntrack-tools 1.4.9 with the matching libmnl and libnl, verified against the kernel's netlink attributes and the `vyos-1x-058` auto-flowtable generator. Build the T-OA-A1 to A3 modules (Jool, `nf_conntrack_rtsp` and `nf_nat_rtsp`, `ipt_NETFLOW`) and accel-ppp-ng's kernel parts against 7.3.8 and 7.4-rc5 headers so the completeness work does not tie the image to 6.18 | VyOS firewall, NAT and conntrack smoketests; generated nft rulesets load; `python3-nftables` imports; each out-of-tree module builds or has a classified failure | K1 |
| T-EDGE-N5 | **Weekly vyos-1x refresh.** Rebase onto `rolling` HEAD (175 commits ahead of the pin at 2026-12-06) on the edge channel through the fixup and roundtrip gates, and record the base age. Shares the mechanism of T-OA-B5; edge runs ahead of release | A refresh passes `patch-rot-check.yml` and `ci-setup-vyos1x.sh` with the restored tests (T-OA-B3) | C1 |

### Workstream B: base OS

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-B1 | **Debian 13 spike (time-boxed; go or no-go).** The VyOS rolling base is still Debian 12. Debian 13 ships systemd 257, glibc 2.41, OpenSSL 3.5, Python 3.13 and GCC 14, and carries newer iproute2, libbpf, xdp-tools and nftables than the Debian 12 set. Check build container, live-build for arm64, `vyos-1x` on Python 3.13, the VyOS-patched packages (OpenSSL `+vyos1`, vyatta-bash, strongSwan) and the OCaml and Go tooling. Start only after ladder steps 1 to 4 are green, because a base change multiplies the variables. Do not bump systemd 262 or OpenSSL 4.x independently of this decision | A memo with build and boot evidence that either opens an `edge-trixie` flavor or lists the blocking packages. If no-go, selective builds (N1 to N4) remain the way to newer components | K4, V3, N2 |

### Workstream Q: qualification and promotion

| ID | Work | Gate / exit | Depends on |
|---|---|---|---|
| T-EDGE-Q1 | **Tiered edge gates.** Tier A (CI, every edge change): build, replay, host tests. Tier B (board, per ladder step): S0 boot and links, `ask-check`, `testrig-offload-quick.sh`, debug-flavor boot. Tier C (weekly, newest edge): 24 h mixed soak (D5 harness), cold and warm reboot cycles (D1 procedure), upgrade and rollback to the last release ISO (D2) | One record per edge ISO: SHA256, boot type, tier results (`ASK2-MASTER-PLAN.md` §6) | C1, C6 |
| T-EDGE-Q2 | **Paired performance against the release ISO.** Same DUT, same rig, same boot type; declare the loss criterion and the regression threshold from the measured baseline variance before the run; keep raw data; show single-stream and multistream WireGuard separately (T-OA-F2) | Edge scorecard shows deltas per cell; a regression has an owner task; no edge figure is quoted without its criterion | C6, K4 |
| T-EDGE-Q3 | **Re-test the open defects on edge.** Run the reproductions for the SGMII link loss (GitHub issue 53), the IPsec NAT-T, IPv6 and fragmented-ESP wedge, and the WGFP spread plus P6 wedge (`ASK2-MASTER-PLAN.md` §5) on the edge kernel, with the capture the §5 rows prescribe. A negative result is a result. A defect is closed for the release line only by T-OA-D1 or D4 on the release ISO | One note per defect: reproduced, not reproduced in N runs, or not run, with the evidence | K3, K4 |
| T-EDGE-Q4 | **Promotion gate.** A component or series moves from edge to the release line only by changing `versions.lock` through the normal `dpaa1` to `main` flow, after: an edge soak of N weeks with no unexplained kernel error (declare N first; proposed minimum 2); T-OA-B6 and D1 to D5 on the promoted combination; no open §5 regression against the release line; a named rollback ISO | A promotion record per component with these items; kernel and VPP are promoted as series, not as single patches | Q1 to Q3 |

---

## 3. Edge-only porting blockers (2026-12-06 static analysis)

These items do **not** affect the Linux 6.18.65 / VPP 25.10 release line:

| Item | Static finding / next gate |
|---|---|
| Kernel 7.x does not build with the current flowtable patches (static replay 2026-12-06 against upstream 7.3.8 and 7.4-rc5; nothing built or booted) | Common fix `155` rejects 8 of 24 hunks on 7.3.8 and 9 on 7.4-rc5; `flow_offload_tuple.out.hw_ifidx` no longer exists, and `ask_flow_offload.c` uses it for PPPoE cookies and revocation matching. Fix `165` applied although `155` did not, so its meaning on 7.x is unproven. The board `series` and the fixups were not replayed. Next gate: T-EDGE-K1, K2. |
| WireGuard fastpath uses the arm64 NEON API of 6.18 (2026-12-06, static) | `fastpath.c` calls `kernel_neon_begin()` and `kernel_neon_end()` without arguments; 7.3.8 and 7.4-rc5 require a `struct user_fpsimd_state *` (probe: compile failure). Its private ChaCha and Poly1305 prototypes also differ from the 7.4-rc5 `size_t` signatures (silent). Next gate: T-EDGE-K5. |
| VyOS VPP patch series on VPP 26.10 (2026-12-06, shallow clones, sequential `git am --3way`) | 24 of 37 patches apply to `v26.10` and 37 of 37 to `stable/2510`; some of the 13 failures may be cascades. The `af_xdp` plugin changed substantially (`device.c` 687, `input.c` 290, `output.c` 236 lines), so the assumptions in `VPP-AFXDP-ZC-FULLSPEED.md` are unverified on 26.10. Upstream VyOS still builds `stable/2510`. Next gate: T-EDGE-V1, V3. |
