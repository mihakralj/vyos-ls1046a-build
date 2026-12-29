# Userland N1 and N3 bump preparation

This document records the preparation for two items of the "Userland & OOT kmods on 7.4" track in `FDO-MASTER-PLAN.md`:

- `N1`: bump `libbpf`, `libxdp`, `bpftool` and `iproute2`.
- `N3`: move FRR to `stable/10.8`, followed by the G3 churn test.

It covers where each package comes from, the current and target versions, whether local patches still apply, and the API and ABI risk to our consumers. No package was built and no board was touched. Every conclusion that depends on a compiled package or on silicon is listed under "Proof still required".

## How these packages reach the image

This repository does not build `frr`, `iproute2`, `libbpf`, `libxdp` or `bpftool`, and it carries no local patches for any of them.

- `frr`, `iproute2` and `libbpf1` come from the VyOS package feed (`packages.vyos.net`, rolling). Upstream `vyos-build` builds them in `scripts/package-build/frr/package.toml`.
  - FRR is pinned to a `stable/10.7` commit, `9d7b378b80fed`.
  - `libbpf` is built from the salsa `sudip/libbpf` tag `debian/1.7.0-1_exp1` inside the same FRR job. It is built first and installed with `dpkg -i` before FRR.
  - `iproute2` is the salsa kernel-team `debian/6.18.0-1` packaging.
- `libxdp1` comes from the Debian archive of the channel's base release. It is pulled in transitively, for example by `suricata`.
- `bpftool` is not installed in either ISO. It is only a build dependency of FRR and xdp-tools.

### Version control per channel

- `rolling` takes the upstream VyOS feed versions at build time, by definition of the channel.
  - The `FEED_PACKAGE_PINS` block in `versions.lock` lists `frr`, `iproute2`, `libbpf1` and `libxdp1`. However, `read_feed_pins` in `bin/ci-verify-iso-manifest.py` returns an empty map on the rolling channel, so these pins are informational only.
  - There is nothing to bump on `rolling` until upstream VyOS bumps.
- `trixie` has no `versions.lock`. `ci-verify-iso-manifest.py` resolves feed versions from the APT candidates.
  - Newer Debian userland is built in-repo by `bin/ci-build-debian-testing.sh`. It rebuilds selected Debian testing source packages in the trixie chroot and caches the resulting `.deb` files. Its `WANT` map is the natural `N1` mechanism.

## Current state and targets

The current versions come from the ISO package manifests of the rolling 2026.12.16-1638 and trixie 2026.12.16-1730 images. The trixie image runs kernel 7.4.0-rc6.

| Package | rolling | trixie | Upstream latest | Debian testing (forky) | Local patches | Apply on target? |
|---|---|---|---|---|---|---|
| `frr` | 10.7.1-0 (VyOS feed) | 10.7.1-0 (VyOS feed) | `stable/10.8` head `8706b4e8`; no `frr-10.8.0` tag yet | n/a | 11 VyOS patches in `vyos-build` | Yes after refresh: 3 dropped, 2 conflicts resolved, 6 clean (see below) |
| `iproute2` | 6.18.0-1 (VyOS feed) | 6.18.0-1 (VyOS feed) | v7.4.0 | 7.3.0-1 | none | n/a |
| `libbpf1` | 1:1.7.0-1~exp1 (VyOS feed) | 1:1.7.0-1~exp1 (VyOS feed) | v1.8.0 | 1:1.8.0-1 | none | n/a |
| `libxdp1` | 1.3.1-1 (bookworm) | 1.5.4-1 (trixie) | v1.6.3 | 1.6.3-1 | none | n/a |
| `bpftool` | not shipped | not shipped | v7.8.1 | from `src:linux` | none | n/a |

## N3: FRR stable/10.8

### Upstream status

`stable/10.8` exists, but at `8706b4e8` (`git describe`: `base_10.8-279`) its `debian/changelog` still reads `10.8.0-dev UNRELEASED`. Only the `frr-10.8.0-dev` tag exists. Upstream `vyos-build` rolling has not changed the FRR package since the 10.7 pin.

The 10.8 Debian packaging is effectively unchanged from 10.7:

- `debian/rules` still contains the `--enable-logfile-mask=0640 \` line. The VyOS `pre_build_hook` anchors its `sed` on that line to inject `--enable-splithorizon`.
- The `pkg.frr.lua` and `rtrlib` build profiles still exist.
- The `libyang` floor is still `>= 2.1.128`, and the feed ships 3.13.6.

### VyOS patch matrix against stable/10.8

VyOS applies these patches from `scripts/package-build/frr/patches/frr/` as a quilt series (`debian/patches`). They were checked with `git am --3way` against `8706b4e8`, in series order.

| Patch | Result on 10.8 |
|---|---|
| `0002-ospf6d-Fix-router-LSA-when-no-new-BDR-elected` | Drop. Upstream as `fac09c2fc` in a revised form (adds an `!oi->area` early return and a longer comment); it is already on `stable/10.8`. |
| `0003-zebra-enhance-MACVLAN-support-in-EVPN` | Conflict in `zebra/zebra_neigh.c`, resolved by hand (see below). |
| `0004-tests-BGP-LS-Adjacency-SID-TLV-1099` (3 commits) | Clean. |
| `0005-evpn-mh-split-horizon-filter` | Conflict in `zebra/zebra_dplane.h`, resolved by hand (see below). |
| `0007-bgpd-Remove-extra-leak-processing-on-router-bgp` | Clean. |
| `0008-nhrpd-fix-use-after-free-on-source-interface-deletio` (2 commits) | Clean with `git am`. A standalone `patch -F0` run failed, so it must be rechecked under quilt's fuzz rules in the package build. |
| `0009-bgpd-Avoid-using-dangling-evpn-pointr-for-bgp_debug_` | Drop. Identical `patch-id` to upstream `cd8aaf7c7`. |
| `0009-bgpd-batch-a-hard-clear-of-peers-when-an-address-fam` | Clean. |
| `0010-bgpd-Avoid-memory-leak-via-EVPN-Type-4-nexthop-churn` | Drop. Identical `patch-id` to upstream `6b9fd9486`. |
| `0010-bgpd-take-a-peer-out-of-an-older-clearing-batch-befo` | Clean. |
| `0011-zebra-fix-missing-routes-after-short-flap` | Clean. |

Conflict resolutions:

- `0003`, `zebra/zebra_neigh.c`: 10.8 added an early return for non-Ethernet link-layer addresses: `if (op == DPLANE_OP_NEIGH_IP_INSTALL && l2_len && l2_len != ETH_ALEN) return;`. Keep that return, then apply the MACVLAN `svi_ifp` preprocessing block from the patch after it.
- `0005`, `zebra/zebra_dplane.h`: both sides extend `enum dplane_op_e`. Keep the 10.8 `DPLANE_OP_NH_FDB_INSTALL` and `DPLANE_OP_NH_FDB_DELETE` values and add the patch's `DPLANE_OP_EVPN_MH_UPLINK_ADD`, `DPLANE_OP_EVPN_MH_UPLINK_DELETE` and `DPLANE_OP_EVPN_MH_ES_DELETE`. Every `switch` touched by the patch already handles both sets of operations.

The refreshed series (11 `git format-patch` files on top of `8706b4e8`) was produced as a preparation artefact outside the repository. It was not compiled. It is not committed here, because the FRR build definition lives in upstream `vyos-build`, not in this repository.

### Consumer impact

- `vyos-1x` BGP template: FRR 10.8 commit `7d354387a` turns `autort rfc8365-compatible` into a hidden, deprecated alias for `auto-route-target both rfc8365-compatible`.
  - The pinned `vyos-1x` (`53d0938b`) still renders the old form in `data/templates/frr/bgpd.frr.j2` (around line 447) when `rt_auto_derive` is set.
  - `tools/frr-reload.py` in 10.8 does not normalize between the two forms. Expect a permanent diff between running and rendered config, so every commit re-applies the line. `frr-reload.py --test` may also print deprecation output.
  - `python/vyos/frrender.py` raises `ConfigError` when `frr-reload.py` returns non-zero, so this must be tested, not assumed harmless.
  - Fix: a `vyos-1x` template patch that emits the new form.
- `frr-reload.py` was heavily refactored in 10.8, with about 971 lines changed. It now batches deletes through `vtysh -f` and emits `no vrf` when a VRF context disappears. This is the main reason G3 churn has to run on the board.
- Deprecations that only warn and need no action: the old `ip pim join-prune-interval` interface forms (the `vyos-1x` pimd and pim6d templates already use `router pim`), `show ip rpf`, `terminal no length`, and `--no_zebra`.
- `vyview` runs fixed `vtysh` JSON queries (`internal/exec/runner.go`): IPv4 and IPv6 routes, BGP summary, BFD peers, OSPF and OSPFv3 neighbors, and router LSAs. The 10.8 JSON changes in these outputs are additive (for example `b9c4ccb10` adds a resolved-via id). Risk is low.

## N1: libbpf, libxdp, bpftool, iproute2

### libbpf 1.7 to 1.8

The change is additive: it adds a `LIBBPF_1.8.0` symbol version and keeps the SONAME `libbpf.so.1`. The `if_xdp.h` padding change to `xsk_tx_metadata` does not change the arm64 layout. There is no consumer risk.

A newer `libbpf-dev` also helps `T-FR-V1`: the VPP 26.10 `af_xdp` build needs a libbpf newer than 1.1.2 (`xdp_zc_max_segs`).

### libxdp 1.5.4 (trixie) / 1.3.1 (rolling) to 1.6.3

The change is additive: it adds a `LIBXDP_1.6.0` symbol version with `xdp_multiprog__xdp_dev_bound`.

It also brings two fixes:

- `7147047`: the `setsockopt` `xdp_umem_reg` size fix, present since v1.5.2. Rolling's 1.3.1 lacks it.
- `727cd97`: fixed in v1.6.2.

### VPP AF_XDP does not use the system libxdp or libbpf

The VPP 25.10 `af_xdp_plugin.so` in the feed links libxdp and libbpf statically, from VPP's vendored xdp-tools 1.5.5 built with `BUILD_STATIC_ONLY`. It also embeds `xdp-dispatcher.o`. Its `NEEDED` entries are only `libelf`, `libz` and `libc`, and `vpp-plugin-core` does not depend on `libxdp1` or `libbpf1`.

Consequences:

- Bumping the system `libxdp1` or `libbpf1` does not change VPP behaviour.
- `board/scripts/vpp-check` (around lines 178-181) decides whether zero-copy is possible with `ldd ... | grep libxdp`. Because the plugin is statically linked, that check always warns about a "copy-mode fallback", even when zero-copy works. This is a separate defect. It is recorded here and not fixed, because the fix needs board proof.

### bpftool

Nothing in the repository or the image runs `bpftool`. It matters only as a build dependency:

- FRR needs it.
- xdp-tools 1.6.3 declares `bpftool (>= 7.5.0~)`.

Shipping it in the ISO would be a separate feature decision.

### iproute2 6.18 to 7.4

- `2a9c45ed` (v7.4.0) removes the `ss` fallback to `/proc/net`. Socket listing now depends entirely on `sock_diag`.
  - The kernel config has `PACKET`, `UNIX`, `INET`, `TCP`, `UDP` and `NETLINK` diag as modules, but `# CONFIG_INET_RAW_DIAG is not set`.
  - With iproute2 7.4, `ss -w` fails, and so does the raw-socket part of `ss -a`. The `vyos-1x` tech-support report runs `ss -a -e -m -p` in `show_techsupport_report.py`.
  - Recommended kernel follow-up: `CONFIG_INET_RAW_DIAG=m`.
- `f3b3f5f9` (v7.4.0) stops `ip -j addr` from emitting empty `{}` `addr_info` objects when a filter matches nothing. This is beneficial: `vyos-load-balancer.py` (around lines 108-112) indexes into those objects and would raise `KeyError` on `{}`.
- `f6cb25ef` (v7.1.0) adds 64-bit HTB burst values. This touches the HTB offload path in `kernel/common/patches/board/0112-dpaa-ceetm-htb.patch`. `tc qdisc ... htb offload` needs a board check.
- Debian testing ships 7.3.0-1. 7.4.0 was tagged upstream on 2026-12-22 and has no Debian packaging yet.

### fdo userspace

The FDO userspace uses generic netlink and YNL. It does not link libbpf and does not call `iproute2` or `bpftool`, so `N1` does not affect it.

## Proposed mechanism for N1 on trixie

Extend the `WANT` map in `bin/ci-build-debian-testing.sh` on `trixie` so it also rebuilds these Debian testing sources:

- `libbpf`, producing `libbpf1` and `libbpf-dev`.
- `xdp-tools`, producing `libxdp1`.
- `iproute2`.

This is not a pure pin change:

- **Build-dependency ordering.** The script installs build dependencies only from trixie binaries.
  - xdp-tools 1.6.3 and iproute2 7.3.0 would then compile against trixie's `libbpf-dev` 1.5.0 headers instead of the freshly built 1.8.0.
  - The script would need a step that installs the newly built `libbpf-dev` and `libbpf1` before building xdp-tools and iproute2.
- **bpftool version.** xdp-tools needs `bpftool >= 7.5.0~`. The trixie `bpftool` from `src:linux` 6.12 is expected to satisfy that, but this is unverified.
- **debhelper.** iproute2 7.3.0 needs `debhelper-compat (= 14)`. The script already takes `debhelper` from trixie-backports.
- **libbpf rebuild in the FRR job.** The VyOS feed `libbpf1` (1.7.0) is built inside the FRR package job. A locally built 1.8.0 must outrank it in APT preference on `trixie`. If FRR is later built in-repo, `libbpf` has to be built first.

Because both channels need more than a version-string change, no pin commit accompanies this document.

## Proof still required

CI:

- FRR 10.8 package build with the refreshed patch series. The quilt fuzz recheck of `0008` happens here.
- A trixie userland build with the extended `WANT` map, including the libbpf install-ordering step.
- After the bump, confirm in the trixie ISO `packages.txt` that `libbpf1`, `libxdp1` and `iproute2` have the intended versions.

Board, on `trixie`, cold boot:

- G3 FRR churn: repeated BGP, OSPF and EVPN commit and rollback cycles through `frr-reload.py`, with no residual diff after each commit.
- `frr-reload.py --test` with `rt_auto_derive` configured, to observe the `autort` alias behaviour.
- `ss -a -e -m -p` and `ss -w` with iproute2 7.4, before and after `CONFIG_INET_RAW_DIAG=m`.
- `tc qdisc add ... htb offload` on a DPAA port with 64-bit-burst-capable `tc`.
- VPP AF_XDP smoke test, confirming that the system libxdp bump does not change it, and that the `vpp-check` warning is false.

## Open decisions

- **FRR 10.8 timing.** Option A: wait for the `frr-10.8.0` tag and for upstream `vyos-build` to adopt it; `rolling` then follows automatically. Option B: build FRR in this repository for `trixie` ahead of upstream. Recommendation: A. Option B would mean carrying a copy of the VyOS FRR patch set and its libbpf ordering, and keeping both in step by hand.
- **Source of the N1 trixie packages.** Option A: Debian testing source packages through `ci-build-debian-testing.sh` (libbpf 1.8.0, xdp-tools 1.6.3, iproute2 7.3.0). Option B: upstream tags, which would give iproute2 7.4.0 but need packaging work in this repository. Recommendation: A now, and take iproute2 7.4 when Debian packages it.
- **`autort` template.** Patch `vyos-1x` to render `auto-route-target both rfc8365-compatible` before FRR 10.8 lands, or wait for upstream `vyos-1x`. Recommendation: send the fix upstream first, and carry a local `data/vyos-1x-*.patch` only if 10.8 lands before upstream does.
- **`CONFIG_INET_RAW_DIAG`.** Enable it as a module on 7.4 so that `ss` keeps working after the iproute2 7.4 bump. Recommendation: enable it. The change is a single module and matches the other `*_DIAG` settings.
- **`vpp-check` libxdp detection.** Replace the `ldd` test with a check that recognises the statically linked plugin, for example a symbol or string check. This needs a board run before the change lands.
