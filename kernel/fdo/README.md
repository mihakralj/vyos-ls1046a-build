# FDO (formerly ASK2) source tree — `kernel/fdo/`

**Status:** shipping. `fdo.ko` is built into **every** image. Measured results:
[`benchmarks.md`](../../benchmarks.md). Execution plan:
[`plans/FDO-MASTER-PLAN.md`](../../plans/FDO-MASTER-PLAN.md).
Architecture index:
[`specs/fdo-rewrite-spec.md`](../../specs/fdo-rewrite-spec.md).
State machine + CLI contract:
[`plans/DUAL-DATAPLANE.md`](../../plans/DUAL-DATAPLANE.md).

This directory is the **modern rewrite** of the NXP ASK fast-path for
LS1046A. It supersedes the legacy ASK 1.x stack (proprietary `cdx.ko`,
`auto_bridge.ko`, `cmm`, `dpa_app`, the 5797-line in-tree-hooks patch,
and the 266-file vendored NXP SDK FMan/QMan/BMan driver overlay) in
**entirety**. Everything ASK 1.x was deleted on 2026-05-12.

FDO is **not a build variant**. The build-time flavor split was
retired 2026-06-14 and the `FLAVOR` variable removed 2026-07-26; this tree
lives at `kernel/fdo/` (formerly ASK2).
`fdo.ko` ships in every image, dormant until
`set interfaces ethernet eth<n> offload ipv4|ipv6` engages it per-interface at
runtime. The 210-series FMan microcode (loaded by U-Boot from SPI flash on
every shipped LS1046A board) is unchanged — FDO sits on top of it without
touching the binary.

## What actually lives here

```
kernel/fdo/
├── README.md                  # this file
├── AGENTS.md                  # FDO / FMan silicon rules
├── kernel-config/
│   └── 90-kunit.config        # OPT-IN kunit fragment: merged by
│                              # ci-setup-kernel.sh only for KUnit debug
│                              # builds (self-hosted-build.yml input
│                              # `kunit`); never applied to production
│                              # builds
├── kasan-config/
│   └── 91-kasan.config        # OPT-IN KASAN fragment (`kasan` input)
├── uapi/
│   └── fdo.yaml               # YNL generic-netlink family spec; copied to
│                              # /usr/share/ynl/specs/ in the chroot and
│                              # driven by `ynl --family fdo`
└── oot-modules/fdo/           # fdo.ko — the whole FDO control plane
    ├── Kbuild Kconfig Makefile ci-build.sh
    ├── fdo_main.c             # module init/exit
    ├── fdo_genl.c             # generic-netlink family
    ├── fdo_genl_attr.c        # attribute encode/decode
    ├── fdo_hw.c               # FMan PCD engage/disengage, flow insert
    ├── fdo_flow.c             # flow table (rhashtable)
    ├── fdo_flow_offload.c     # nf_flow_table / TC_SETUP_FT backend
    ├── fdo_neigh.c            # arp_tbl + nd_tbl netevent notifier
    ├── fdo_bridge.c           # bridge and IRB offload
    ├── fdo_xfrm.c             # xfrmdev_ops IPsec offload
    ├── fdo_align.c fdo_vlan_cc.c
    ├── fdo_caam.c fdo_op.c fdo_stats.c fdo_debugfs.c
    ├── fdo_trace.h
    ├── include/               # fdo_internal.h, fdo_fman_caps.h,
    │                          # uapi/linux/fdo/fdo.h
    └── tests/                 # kunit suites (CONFIG_NET_FDO_KUNIT_TEST)
```

Frozen historical patches remain in [`kernel/ask/patches/`](../ask/patches/README.md) (ASK2 in this historical record = FDO).
The in-tree kernel side of FDO is **not** here — it lives in
[`kernel/common/patches/board/`](../common/patches/board/) (the FMan PCD
subsystem, KeyGen, CC, MANIP, Policer, FE-VM ehash: patches 0092–0164) plus
the `bin/kernel-fixups/F_*.py` source fixups.

## No userspace daemon

Earlier revisions of this document described userspace daemons replacing `cmm`,
`dpa_app`, and `libfci`, along with `/dev/cdx_ctrl` and `/etc/cdx_*.xml` ABI-compat
shims. **None of that was built and none of it is planned.** FDO's control plane is the kernel module
plus the VyOS CLI: configuration through
`set interfaces ethernet eth<n> offload ipv4|ipv6`, observability through
`show offload config`, `show offload flow`,
`show interfaces ethernet eth<n> offload fdo flows` (thin `ynl` wrappers), and
the optional RFC 7011 UDP exporter `fdo-ipfix-exporter`
(`board/scripts/fdo-ipfix-exporter.py`).

## KUnit debug builds (T-M8-5, 2026-08-28)

Dispatch the self-hosted build with input `kunit=true`. The build then:

- merges `kernel-config/90-kunit.config` into the kernel defconfig and
  force-sets `CONFIG_KUNIT=y`, `KUNIT_DEBUGFS`, `FSL_FMAN_PCD_KUNIT_TEST`,
  `PROVE_RCU`, `PROVE_LOCKING` after the VyOS fragment merge
  (`bin/ci-setup-kernel.sh`), so the built-in FMan PCD suites run at boot
  and print KTAP on the serial console;
- compiles the OOT harness `fdo_kunit.ko`
  (`CONFIG_NET_FDO_KUNIT_TEST=m` in `ci-build.sh`) and ships it in the
  `vyos-fdo-modules` package.

On the board: install the KUnit ISO, boot (KTAP from the built-in FMan
suites lands in dmesg), then `sudo modprobe fdo && sudo modprobe fdo_kunit`
to run every FDO suite under PROVE_RCU/PROVE_LOCKING; results land in
dmesg and `/sys/kernel/debug/kunit/`. `fdo.ko` must load first: the suites
drive its live tables through the exported API. Production images never set
`kunit` and carry none of this.

## Implementation order

See [`plans/FDO-MASTER-PLAN.md`](../../plans/FDO-MASTER-PLAN.md) §4
(milestone chain) and §5 (live TODO list). Acceptance gates are in §4;
harness and gate mechanics in §7.
