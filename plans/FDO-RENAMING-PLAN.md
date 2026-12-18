# FDO renaming plan

## Decision and target name

The repository's offload backend is **FDO — FMan DPAA1 Offload**, formerly
ASK2. Use **FDO** in prose and **fdo** in filesystem, command, module, and C
identifier namespaces. Use **FDO_** for C constants and macros.

The target state has no ASK-derived name for this backend. References to
**NXP ASK**, **Mono ASK**, and their ASK 1.x/CDX/cmm interfaces remain valid.
A raw repository-wide replacement of `ask` is explicitly rejected: it would
rewrite vendor provenance, historical evidence, imported tests, migration
logic, and ordinary English.

This is a naming migration, not a dataplane redesign. It must not change FE
descriptors, KeyGen schemes, CC trees, ehash layout, MURAM offsets, flow keys,
register values, owner numeric values (`0x00U`), or packet-forwarding behavior.

### VyOS image-upgrade boundary

VyOS upgrades via `add system image` unpack a self-contained squashfs image to
`/boot/<image>/` and activate it on the next reboot; the board never hot-loads
a new `.ko` into a running old rootfs. Within any booted image, `fdo.ko`,
`vyos-1x`, `ynl`, `/usr/share/ynl/specs/fdo.yaml`, and `/usr/local/bin/*` ship
and boot together as one atomic rootfs.

The real cross-version compatibility boundaries are therefore:

1. **Persistent live-build chroot reuse** (`VYOS_PERSIST_CHROOT=1` in
   `data/vyos-build-010-persist-chroot.patch`) and reused `vyos-build`
   checkouts on the self-hosted runner;
2. **External SSH lab/operator scripts and testrig drivers** that invoke helper
   executables, `ynl --family`, or `/sys/module/...` against a booted DUT;
3. **Kernel boot command-line and `/etc/modprobe.d/*.conf` parameter prefixes**
   (`ask.<param>=` → `fdo.<param>=`, e.g., `fdo.ipsec=1`,
   `fdo.ipv6_hw_frag=0`), which the Linux kernel does not alias across module
   names;
4. **Stored `config.boot` migrations** (`36-to-37` and `37-to-38`), which
   already produce backend-neutral `offload ipv4` / `offload ipv6`.

## Current collision surface

The collision is spread across several independent identities. Renaming one
does not rename the others.

| Layer | Current identity | Target identity |
|---|---|---|
| Active source tree | `kernel/ask/{oot-modules/ask,uapi,kernel-config,kasan-config,AGENTS.md,README.md}` | `kernel/fdo/{oot-modules/fdo,uapi,kernel-config,kasan-config,AGENTS.md,README.md}` (delete dead `kernel/ask/userspace/askd/.gitkeep`; keep frozen `kernel/ask/patches/` in place) |
| Source files and internal symbols | `ask_*.c`, `ask_internal.h`, `ask_*()`, `ASK_*` | `fdo_*.c`, `fdo_internal.h`, `fdo_*()`, `FDO_*` |
| Kernel build | `CONFIG_NET_ASK`, `CONFIG_NET_ASK_DEBUG_FS`, `CONFIG_NET_ASK_KUNIT_TEST` | `CONFIG_NET_FDO`, `CONFIG_NET_FDO_DEBUG_FS`, `CONFIG_NET_FDO_KUNIT_TEST` |
| Modules | `ask.ko`, `ask_kunit.ko` | `fdo.ko`, `fdo_kunit.ko` |
| Workqueues and kernel log surface | `ask_ctrl_wq`, `ask_walk_wq`; log prefix `ask:`; `DRIVER_VERSION` `"ask <version>"` | `fdo_ctrl_wq`, `fdo_walk_wq`; log prefix `fdo:`; `DRIVER_VERSION` `"fdo <version>"` |
| Generic netlink | family `ask`, version 1 | family `fdo`, version 1 |
| UAPI | `linux/ask/ask.h`, `ASK_GENL_*`, `ASK_CMD_*`, `ASK_ATTR_*` | `linux/fdo/fdo.h`, `FDO_GENL_*`, `FDO_CMD_*`, `FDO_ATTR_*` |
| YNL | `kernel/ask/uapi/ask.yaml`, `name: ask`, `uapi-header: linux/ask/ask.h`, `name-prefix: ask-*` | `kernel/fdo/uapi/fdo.yaml`, `name: fdo`, `uapi-header: linux/fdo/fdo.h`, `name-prefix: fdo-*` |
| Debugfs (KUnit/dev only) | `/sys/kernel/debug/ask/offload` | `/sys/kernel/debug/fdo/offload` |
| Module parameters and boot cmdline | `/sys/module/ask/parameters/*`, `ask.<param>=` | `/sys/module/fdo/parameters/*`, `fdo.<param>=` (leaf parameter names stay unchanged via `module_param_named`/`module_param_cb`) |
| Autoload | `/etc/modules-load.d/ask.conf`, `data/hooks/97-ask-modules.chroot` | `/etc/modules-load.d/fdo.conf`, `data/hooks/97-fdo-modules.chroot` |
| Debian package | `ask-modules-<kver>` | `vyos-fdo-modules-<kver>` |
| Shared OOT headers snapshot | `ask-kernel-snapshot` | `oot-kernel-snapshot` (or `fdo-kernel-snapshot`, updated across all four consumers) |
| Installed helpers | `ask-check`, `vyos-offload-ask`, `ask-ipfix-exporter` | `fdo-check`, `vyos-offload-fdo`, `fdo-ipfix-exporter` |
| VyOS Python, op-mode, and nftables | `python/vyos/ask_inspection_guard.py`, `src/op_mode/show_ask_offload.py`, `show interfaces ethernet <n> offload ask flows`, `VYOS_FLOWTABLE_ASK_AUTO` | `python/vyos/fdo_inspection_guard.py`, `src/op_mode/show_fdo_offload.py`, `show interfaces ethernet <n> offload fdo flows`, `VYOS_FLOWTABLE_FDO_AUTO` (top-level `show offload ...` stays backend-neutral) |
| Tests and lab tooling | `tests/ask_*`, `tests/ask2_*`, `tests/dut/ask_*`, `bin/test-*-ask*.py`, `bin/testrig-ask2-*`, `bin/ask2-*`, `bin/trex/ask2_*`, marker `ask2`, `DUT_KIND=ask2`, `ASK2_DUT`, `ASK2_KIND`, `RIG_ASK2_JUMBO_TOKEN` | `tests/fdo_*`, `tests/dut/fdo_*`, `bin/test-*-fdo*.py`, `bin/testrig-fdo-*`, `bin/fdo-*`, `bin/trex/fdo_*`, marker `fdo`, `DUT_KIND=fdo`, `FDO_DUT`, `FDO_KIND`, `RIG_FDO_JUMBO_TOKEN` (`tests/ask_orch/` stays unchanged; see below) |
| Active docs | `plans/ASK2-*.md`, `plans/ASK-ISO-BUILD-AND-INSTALL.md`, `specs/ask2-*.md`, `specs/reference/ask2-sp/`, `arch/software-stack-ask.md`, `arch/ask1-vs-ask2-module-comparison.md` | `plans/FDO-*.md`, `plans/FDO-ISO-BUILD-AND-INSTALL.md` (or `plans/ISO-BUILD-AND-INSTALL.md`), `specs/fdo-*.md`, `specs/reference/fdo-sp/`, `arch/software-stack-fdo.md`, `arch/nxp-ask-vs-fdo-module-comparison.md` |

The VyOS configuration remains `set interfaces ethernet <n> offload ipv4` and
`offload ipv6`. Those names describe address-family admission, not the backend,
and must not become `offload fdo`.

### Why the raw counts are not the work estimate

Most tracked `ask` occurrences are not FDO identifiers. They include NXP ASK
1.x build machinery, Mono's imported test suite (`tests/ask_orch/`,
`tests/askd_agent/`, `flowtable_*.py`, `ipsec_*.py`), archived plans, benchmark
evidence, generated patch text, upstream VyOS helper names (`ask_yes_no`,
`ask_single_disk`), ordinary English words (`task`/`mask`/`ask`), and
configuration migrations that must continue to recognize the historical
`offload ask` syntax.

The implementation must therefore work from the classified inventory below,
not from `rg -l ask` or a global search-and-replace.

## Names that must remain unchanged

### NXP ASK and Mono ASK

Keep these names and their contents unless an edit only clarifies that they
refer to an external implementation:

- `kernel/common/scripts/build-ask-modules.sh`,
  `kernel/common/scripts/build-ask-iptables.sh`, and
  `kernel/common/scripts/build-ask-ppp.sh`;
- the NXP `cdx`, `fci`, `auto_bridge`, `ask_flowtable`, cmm, `/proc/ASK`,
  `/etc/ask`, and `ASK 1.x` interfaces;
- `specs/reference/nxp-ask-fmc/` and vendor FMC/XML examples;
- the `nxp-ask` release tag, `LS1046A-nxpask` artifact suffix,
  `version-nxp.json`, and NXP ASK release jobs in `.github/workflows/`;
- vendor-comparison tools such as `bin/ask-vendor-ladder-sampler.sh` and
  `bin/verify-ask1-vs-ask2.sh`, with only their FDO-side labels clarified;
- imported Mono/CDX tests and orchestration under `tests/`, including
  **`tests/ask_orch/`**, `tests/askd_agent/`, and tests for `ask_flowtable`,
  `/proc/cdx_flowtable`, or `/proc/ASK`. `tests/ask_orch/` was imported from
  `we-are-mono/ASK` (commit `b6638492706edefb211a21c26ed79a78410d1967`) and is
  imported as `from ask_orch.* import ...` across 100+ upstream test files
  (`flowtable_*.py`, `_flowtable_*.py`, `ipsec_*.py`, `dpa_startup.py`,
  `profile_isp.py`, `mwifiex_rx_dut.py`) whose Git blobs track upstream. Keep
  the `tests/ask_orch/` package directory name intact; adapt only the FDO
  selector wiring inside `tests/ask_orch/pytest_plugin.py` and
  `tests/ask_orch/lab.py`;
- `ASK_PROC_ROOT=/proc/ASK` and other imported Mono harness variables.

In particular, `kernel/common/scripts/build-ask-modules.sh` produces an NXP
ASK package named `ask-modules-*`; it is not the FDO package built by
`kernel/ask/oot-modules/ask/ci-build.sh`. Leaving both at that name is the
clearest package-level collision and is why the FDO package becomes
`vyos-fdo-modules-<kver>`.

### Historical and generated evidence

Do not rewrite the following to manufacture a zero-`ask` grep result:

- `plans/archive/` and its `.archive-note.md` files;
- `docs/superpowers/`, dated reviews (`REVIEW-vyos-customizations-2026-10-16.md`),
  result tables, benchmark captures (`benchmarks.md`), `decomp/`, and
  historical commit/transcript text;
- `kernel/ask/patches/archive-*/` and `kernel/ask/patches/README.md`, which
  remain frozen at `kernel/ask/patches/` (with no active code left in
  `kernel/ask/`) so historical references in `bin/ci-setup-kernel.sh` and
  qdrant remain valid;
- generated kernel patch hunks (`kernel/common/patches/board/*.patch`,
  `kernel/common/patches/fixes/*.patch`), including historical `ask.ko`
  comments, except through the canonical tree and
  `bin/kernel-roundtrip.sh export`;
- fixup match/replacement strings that are anchors for an earlier patch. Only
  their semantic comments may be clarified; behavior-bearing text changes
  belong to a separately replayed fixup change;
- `data/vyos-1x-039-offload-ask-to-family-migration.patch` and both
  `data/vyos-1x-files/src/migration-scripts/interfaces/36-to-37` and
  `37-to-38`, which preserve the retired `offload ask` migration path;
- upstream VyOS Python helper names in unrelated patches (`ask_yes_no` in
  `data/vyos-1x-006-install-image-reserve-gap.patch` and `ask_single_disk` in
  `data/vyos-1x-007-prefer-emmc-default.patch`);
- idempotence markers such as `ASK-LS1046A` in
  `data/hooks/92-livescripts-defensive-mount-list.chroot`, legacy NXP ASK 1.x
  service guards (`ask-conntrack-fix`, `ask-modules-load`, `cmm`) in
  `data/hooks/96-enable-services.chroot`, and the apt pin filename
  `00-pin-ask-kernel.pref.chroot` in `bin/ci-setup-vyos-build.sh` (unless
  explicitly cleaned up together with its generator);
- IPFIX template IDs, enterprise number (`32473`), IE numbers (`1, 2, 10..17`),
  NAT/capability bits, generic-netlink command numbers, and attribute numbers.

Historical references to `ask.ko` and `ASK2` in those artifacts describe what
was actually tested. Current documents must provide the mapping "ASK2 in this
historical record = FDO."

### Names that are already subsystem-neutral

Do not prefix FMan, DPAA, QMan, BMan, PCD, KeyGen, CEETM, WireGuard, or VPP
identifiers with FDO merely because FDO uses them. For example,
`fman_pcd_fe_*`, `fman_cc_*`, `dpaa_flow_offload_*`, and
`CONFIG_FSL_FMAN_PCD` retain their names.

## Rename by area

### 1. Kernel source and build namespace

Move the active FDO directories to `kernel/fdo/` with `git mv`:

- `kernel/ask/oot-modules/ask/` → `kernel/fdo/oot-modules/fdo/`;
- `kernel/ask/uapi/` → `kernel/fdo/uapi/`;
- `kernel/ask/kernel-config/` → `kernel/fdo/kernel-config/`;
- `kernel/ask/kasan-config/` → `kernel/fdo/kasan-config/`;
- `kernel/ask/AGENTS.md` and `kernel/ask/README.md` → `kernel/fdo/`.

Delete the dead placeholder `kernel/ask/userspace/askd/.gitkeep` outright
instead of creating an empty `kernel/fdo/userspace/` directory
(`specs/ask2-rewrite-spec.md` v1.3 retired `askd`, and `AGENTS.md` forbids
retaining dead artifacts). Leave only frozen `kernel/ask/patches/` in place.

Rename production sources, headers, and tests mechanically with `git mv`;
update include guards, `ccflags-y`, both `Kbuild` and `tests/Kbuild` object
lists, `Makefile`, CI paths, and every source-extraction test in the same
change:

- `ask_main.c` → `fdo_main.c`, and likewise for the other implementation files;
- `ask_internal.h` → `fdo_internal.h`;
- `ask_fman_caps.h` → `fdo_fman_caps.h`, while the FMan declarations it
  includes keep their names;
- `ask_trace.h` → `fdo_trace.h`;
- `tests/ask_test_*.c` → `tests/fdo_test_*.c`;
- suite names become `fdo_dummy`, `fdo_flow`, `fdo_flow_offload`, `fdo_genl`,
  `fdo_hw_pcd`, and `fdo_bridge`;
- `ASK_KUNIT_EXPORTS` becomes `FDO_KUNIT_EXPORTS`;
- workqueue names `ask_ctrl_wq` / `ask_walk_wq` become `fdo_ctrl_wq` /
  `fdo_walk_wq`;
- preserve the first argument of every `module_param_named()` and
  `module_param_cb()` call when renaming the backing C variables (`ask_*` →
  `fdo_*`) so all parameter leaf names (`nat44_offload`, `nat66_offload`,
  `vlan_offload`, `bridge_offload`, `pppoe_offload`, `max_flows`,
  `offload_delay_ms`, `offload_flood_rate`, `ipsec`, and the debug fault
  knobs `fault_cookie_nth`, `fault_fe_add_tcp`, `fault_fe_delete_tcp` asserted
  in `.modinfo` by `ci-build.sh`) never drift.
- clean untracked build artefacts (e.g., `.ask_*.o.d`, `.module-common.o`)
  before/after `git mv` so no stale `kernel/ask/oot-modules/` directory
  lingers in local workspaces.

There is no in-tree FDO Kconfig wiring today: the OOT build passes
`CONFIG_NET_ASK=m` on the make command line. `Kconfig`, `Kbuild`,
`tests/Kbuild`, `Makefile`, `ci-build.sh`, package checks, and CI must
therefore be changed together. A Kconfig-only rename would silently produce no
module.

In the **same commit** that moves `kernel/ask/` → `kernel/fdo/`, update every
consumer of the moved paths so neither CI nor host tests break:

- `kernel/fdo/oot-modules`, `kernel/fdo/kernel-config/90-kunit.config`, and
  `kernel/fdo/kasan-config/91-kasan.config` references in
  `bin/ci-setup-kernel.sh` (lines 69, 79), `bin/ci-build-packages.sh`
  (`KERNEL_HASH` inputs at lines 252 and 266, plus `ASK_OOT_BUILDER` path),
  `bin/local-build.sh` (`ask-mod` mode), `kernel/common/scripts/stage-kernel.sh`,
  and `tests/kernel_config_safety.py`. Updating `bin/ci-build-packages.sh`
  line 252 (`git ls-files -z -- kernel/fdo/oot-modules`) in Phase 1 is
  mandatory: leaving it pointed at `kernel/ask/oot-modules` returns an empty
  file list and silently breaks kernel-cache invalidation for OOT edits;
- CI-invoked kernel-setup test gates in `bin/ci-setup-kernel.sh` (lines
  3250–3284): `bin/test-g10-ceetm-ask.py`, `bin/test-g10-phase3-dscp.py`,
  `bin/test-g10-phase4-policer.py`, `bin/test-g10-phase5-wred.py`,
  `bin/test-g10-phase5b-wbfs.py`, and `tests/test_ask_steer.py` — breaking any
  of them aborts every CI kernel build;
- host source-extraction tests outside `tests/ask_*.py`:
  `bin/test-g10-phase2-multiclass.py`, `bin/test-g10-phase3-dscp.py`,
  `bin/test-g10-phase5-wred.py`, `bin/test-g10-phase5b-wbfs.py`,
  `bin/test-dpaa-lifetime.py`, `bin/test-f324-g5b-fixup.py`,
  `bin/test-nf-flow-withdrawal.py`, `tests/ipsec_substrate.py`,
  `tests/wgfp_family_policy.py`, `tests/test_ask_bridge_nf_guard.py`, and
  `tests/test_ask_ctrl_wq.py`;
- version extraction in `ci-build.sh` must follow `fdo_main.c` (and note
  `ci-build.sh` runs under `set -ex -o pipefail`, so `grep` on a missing
  `ask_main.c` aborts the build; furthermore `MODULE_VERSION(FDO_DRV_VERSION_STR)`
  uses an unquoted macro, so keep explicit version extraction from
  `include/fdo_internal.h` or intentional `2.0.0` packaging consistent with
  `tests/test_milestone1_gates.py`).

### 2. Generic netlink, UAPI, and YNL

Create `linux/fdo/fdo.h` as the canonical UAPI header and
`kernel/fdo/uapi/fdo.yaml` as the canonical YNL specification. Change names,
not the wire protocol:

- retain all command and attribute numeric values;
- retain family version 1;
- retain operation semantics, multicast group names (`events`, `flows`,
  `sas`), wire attribute names within the YAML document (`driver-version`,
  `port-id`, `family-mask`, etc.), and `GENL_ADMIN_PERM` requirements;
- rename C enum types and macros to the FDO namespace;
- emit `FDO_INFO_ATTR_DRIVER_VERSION` as `"fdo " FDO_DRV_VERSION_STR` (e.g.,
  `"fdo 2.1.0"`), updated in lockstep with `fdo-check`;
- keep operation and attribute encoding byte-for-byte compatible.

All four YAML identity contracts in `fdo.yaml` must move together:

1. installed path `/usr/share/ynl/specs/fdo.yaml` (selected by
   `ynl --family fdo` in `board/ynl/cli.py`);
2. top-level YAML `name: fdo` (used by `YnlFamily` for `CTRL_CMD_GETFAMILY`);
3. `uapi-header: linux/fdo/fdo.h` and the `definitions` `family-name` const
   `value: fdo`;
4. C codegen `name-prefix: fdo-*-attr-` (while wire JSON attribute names stay
   unchanged).

Changing only the filename or only `name:` produces a client that loads a spec
but queries the wrong kernel family.

Because VyOS image upgrades swap `fdo.ko` and userland atomically via squashfs,
an atomic `fdo` family cutover (shipping no `/usr/share/ynl/specs/ask.yaml` so
stale `ynl --family ask` callers fail loudly) is the lowest-risk default. If
one transition release also registers a legacy `ask` family in `fdo.ko` for
out-of-band SSH lab tooling, it is a compatibility service inside the single
`fdo.ko` module — never a second hardware owner or a second `.ko` — and must
satisfy these Linux 6.18 / 7.x `net/genetlink.h` requirements:

- keep shared operation handlers and FDO hardware state in one module;
- set `.parallel_ops = false` on **both** `fdo_genl_family` and
  `fdo_genl_legacy_family` so the global `genl_mutex` serializes requests
  across both families against shared hardware state;
- note that `struct genl_info` has no `family` pointer: resolve the reply
  `const struct genl_family *` via a helper
  `fdo_genl_family_for_nlmsg(u16 nlmsg_type)` using `info->nlhdr->nlmsg_type`
  in all three `doit` reply sites (`get_info_doit`, `get_muram_doit`,
  `get_flow_doit`) and `cb->nlh->nlmsg_type` in `dump_flows_dumpit`;
- store `const struct genl_family *family` in `struct fdo_genl_dump_ctx` for
  `genlmsg_put` in `fdo_genl_dump_one_cb()`, defaulting `NULL` to
  `&fdo_genl_family` so direct KUnit calls in `fdo_test_genl.c` do not
  dereference `NULL`;
- if registering a legacy `ask` family, also verify multicast group behavior
  (`events`, `flows`, `sas`) if any multicast notifications are emitted, and
  optionally add `MODULE_ALIAS_GENL_FAMILY("fdo")` (not currently used since
  autoload is via `/etc/modules-load.d/fdo.conf`);
- test both family names independently and verify replies carry the exact
  family ID on which the request arrived.

If that compatibility work cannot be verified, use the atomic cutover instead
of registering a broken dual-family surface. Never load two modules that can
program the same FMan PCD state.

### 3. Module, autoload, package, and persistent-chroot migration

Build `fdo.ko` from `obj-$(CONFIG_NET_FDO)` and `fdo_kunit.ko` from
`obj-$(CONFIG_NET_FDO_KUNIT_TEST)`. Install `fdo.ko` as
`/lib/modules/<kver>/extra/fdo.ko` (or `.ko.xz` when compressed) and autoload
it through `/etc/modules-load.d/fdo.conf` written by
`data/hooks/97-fdo-modules.chroot`.

Use the package name `vyos-fdo-modules-<kver>`. This is more explicit than a
generic `fdo` package and avoids colliding with the existing userspace meaning
of FDO as FIDO Device Onboard. Update the package filename, version, cache
globs, required-package checks (`bin/ci-check-required-packages.sh`,
`bin/ci-pick-packages.sh`), ISO manifest checks
(`bin/ci-verify-iso-manifest.py`), and local build output together.

Debian `Conflicts`/`Replaces` metadata alone is **not** sufficient under
`VYOS_PERSIST_CHROOT=1`: the package name embeds `${KVER}`
(`vyos-fdo-modules-<kver>` vs `ask-modules-<kver>`), and dpkg `Conflicts:`
does not accept wildcards, so a persistent chroot carrying
`ask-modules-<older-kver>` from a previous kernel point release would survive.
Use **both** mechanisms together:

1. In `kernel/fdo/oot-modules/fdo/ci-build.sh`, declare
   `Conflicts: ask-modules-${KVER}` and `Replaces: ask-modules-${KVER}` in
   `DEBIAN/control`. Do **not** add `Provides: ask-modules-${KVER}`, which
   would mask stale package-check assertions.
2. In `bin/ci-setup-vyos-build.sh`, explicitly `rm -f` stale staged
   `hooks/live/97-ask-modules.chroot` and retired `includes.chroot` paths
   (`usr/share/ynl/specs/ask.yaml`, unwrapped legacy binaries) on reused
   `vyos-build` checkouts before `lb build`.
3. In `data/hooks/97-fdo-modules.chroot`, actively purge any prior FDO
   `ask-modules-*` package — guarding `dpkg-query` with `|| true` because
   `dpkg-query -W -f='${Package}\n' 'ask-modules-*'` exits 1 when no matching
   package exists, which would otherwise abort clean builds under `set -e`!
   Also remove `/etc/modules-load.d/ask.conf`, `/lib/modules/*/extra/ask*.ko*`,
   and any retired `includes.chroot` files that survive inside a persisted
   `chroot/` (`lb chroot_includes` overlays files on top of `chroot/` and never
   deletes previously copied paths — so Phase 3 must `rm -f /usr/share/ynl/specs/ask.yaml`
   inside the chroot, and Phase 6 must `rm -f` retired `/usr/local/bin/{vyos-offload-ask,ask-check,ask-ipfix-exporter}`
   wrappers inside the chroot). Write `/etc/modules-load.d/fdo.conf`, run
   `depmod -a "$kver"` for every `/lib/modules/*` containing `extra/fdo.ko*`
   (matching both uncompressed `.ko` on `rolling` and `.ko.xz` under `trixie`'s
   `data/vyos-build-016-module-xz-kernel-compatible.patch`), and assert
   `^extra/fdo\.ko` in `modules.dep`.

A reused persistent chroot must end with `fdo.ko` only (no `ask.ko*` or
`ask_kunit.ko*`), no `ask-modules-*` package, and `/etc/modules-load.d/fdo.conf`
only.

Renaming `ask.ko` → `fdo.ko` also changes the kernel boot command-line and
`/etc/modprobe.d/*.conf` module-parameter prefix from `ask.<param>=` to
`fdo.<param>=` (for example `fdo.ipsec=1`, `fdo.ipv6_hw_frag=0`). The Linux
kernel ignores `ask.*=` arguments once the module is named `fdo`. Require
`fdo-check` and IPsec/lab test preflights (`tests/fdo_ipsec_ike_cbc.py`,
`tests/fdo_ipsec_gcm_fallback.py`) to fail loudly when stale `ask.*=` tokens
appear on `/proc/cmdline` while `fdo.ko` is active.

### 4. Userspace helpers and VyOS integration

Install canonical helpers under the new names and update all callers and CI
gates:

- `board/scripts/vyos-offload-fdo` → `/usr/local/bin/vyos-offload-fdo`;
- `board/scripts/fdo-check` → `/usr/local/bin/fdo-check`;
- `board/scripts/fdo-ipfix-exporter.py` → `/usr/local/bin/fdo-ipfix-exporter`;
- `kernel/fdo/uapi/fdo.yaml` → `/usr/share/ynl/specs/fdo.yaml`.

Update all board scripts and CI gates that consume these names, log prefixes,
or module paths:

- **Board scripts**: `board/scripts/support-bundle`, `board/scripts/caam-check`,
  `board/scripts/dpaa1-check` (offload state `"ASK2"` → `"FDO"`),
  `board/scripts/pcd-snapshot`, `board/scripts/hit-test.sh`,
  `board/scripts/monoledd`, `board/ynl/VENDORED.md`.
- **Log-prefix and version-string lockstep**: `fdo.ko`'s `fdo:` dmesg prefix
  and `"fdo <ver>"` `driver-version` must switch together with `fdo-check`,
  `caam-check`, `support-bundle`, and `tests/fdo_check_klog.py`. Do not
  preserve old diagnostics merely because tests grep them; update the parser
  tests with the producer.
- **IPFIX exporter (`fdo-ipfix-exporter.py`)**: rename internal classes and
  constants (`FDO_ENTERPRISE_NUM = 32473`, `FdoIpfixExporter`, `YnlFdoSource`,
  default `--spec /usr/share/ynl/specs/fdo.yaml`, logger `fdo-ipfix-exporter`)
  while keeping PEN `32473`, template IDs, and IE IDs `1, 2, 10..17`
  byte-identical.
- **CI, qualification, and deploy automation**: `bin/ci-setup-vyos-build.sh`,
  `bin/ci-pick-packages.sh`, `bin/ci-check-required-packages.sh`,
  `bin/ci-lead-regression-gate.sh`, `bin/qualify-iso.py`, `bin/dev-build.sh`,
  `bin/local-build.sh` (`ask-mod` → `fdo-mod`, with temporary `ask-mod` alias),
  `.agents/skills/deploy-dut/scripts/deploy-dut.py` (prefer `fdo-check` with
  fallback to `ask-check`), `.agents/skills/deploy-dut/SKILL.md`,
  `.agents/skills/build-image/SKILL.md`, and `bin/ci-verify-iso-manifest.py`.
  In `bin/ci-verify-iso-manifest.py`, update `REQUIRED_INSTALLED_PREFIXES`
  (`"vyos-fdo-modules-"`), `REQUIRED_KMODS` (`"fdo"`), and
  `REQUIRED_ROOTFS_FILES` (`usr/local/bin/fdo-ipfix-exporter`,
  `usr/local/bin/fdo-check`, `usr/local/bin/vyos-offload-fdo`,
  `etc/modules-load.d/fdo.conf` in Phase 2; `usr/share/ynl/specs/fdo.yaml` in
  Phase 3), and add explicit **negative rootfs assertions** failing the build
  if `ask-modules-*`, `ask.ko*`, or `etc/modules-load.d/ask.conf` appear in
  the ISO (plus `usr/share/ynl/specs/ask.yaml` once Phase 3 lands).

For one transition release, old executable names (`vyos-offload-ask`,
`ask-check`, `ask-ipfix-exporter`) may remain as thin wrappers that `exec` the
FDO implementation. `vyos-offload-ask` must never treat the absence of
`/sys/module/ask` as proof that hardware is disengaged: it must delegate to
`vyos-offload-fdo` against the live `/sys/module/fdo` control plane. Old
wrappers must never report success without issuing the requested operation.

#### Plain VyOS files in `data/vyos-1x-files/`

`bin/ci-setup-vyos1x.sh` copies `data/vyos-1x-files/` directly into `vyos-1x`
before applying patches. Update these six items explicitly:

1. `data/vyos-1x-files/python/vyos/ask_inspection_guard.py` →
   `fdo_inspection_guard.py` (update `VYOS_FLOWTABLE_FDO_AUTO` and
   `fdo-ipfix-exporter` warning text, plus callers in
   `bin/ci-lead-regression-gate.sh`, `bin/test-g7-track0-guard.py`, and
   `tests/test_milestone1_gates.py`);
2. `data/vyos-1x-files/src/op_mode/show_ask_offload.py` →
   `show_fdo_offload.py` (`SPEC_FAMILY = 'fdo'`, `FDO flows on <intf>`);
3. `data/vyos-1x-files/src/op_mode/show_offload.py` (keep filename; update
   `vyos.fdo_inspection_guard` import, `SPEC_FAMILY = 'fdo'`,
   `/sys/module/fdo/parameters/nat44_offload` and `nat66_offload`, and
   `FDO hardware routing offload` / `FDO offload flows` headers);
4. `data/vyos-1x-files/op-mode-definitions/show-offload.xml.in` (`FDO` help
   string; command path stays `show offload ...`);
5. `data/vyos-1x-files/src/op_mode/show_hardware_dpaa.py` (offload state
   `'ASK2'` → `'FDO'`);
6. `data/vyos-1x-files/src/migration-scripts/interfaces/36-to-37` and
   `37-to-38` (keep historical and unchanged).

#### Cumulative `data/vyos-1x-*.patch` stack

The VyOS patches stack cumulatively on the same files (`ethernet.py`,
`interfaces_ethernet.xml.in`, `firewall.py`, `conntrack.py`). Regenerate them
in cumulative series order from a real `vyos-1x` git clone rather than
hand-editing patch hunks, validate every affected patch with
`git apply --3way --check` against the pinned upstream commit, and review the
resulting diff by eye:

- **Rename + regenerate (retaining numeric prefixes)**:
  - `031-offload-ask-cli.patch` → `031-offload-fdo-cli.patch`;
  - `033-op-mode-ask-flows.patch` → `033-op-mode-fdo-flows.patch` (moves
    `show interfaces ethernet <n> offload fdo flows` to `show_fdo_offload.py`);
  - `036-ask-offload-mtu-guard.patch` → `036-fdo-offload-mtu-guard.patch`
    (also removing its stale `"or disable \"offload ask\" first."` message);
  - `037-flowtable-ask-mtu-guard.patch` → `037-flowtable-fdo-mtu-guard.patch`;
  - `044-offload-ask-vlan-cli.patch` → `044-offload-fdo-vlan-cli.patch`.
- **Regenerate content/context in cumulative order (filenames kept)**:
  - `012-ls1046a-motd.patch` (login banner `FDO or VPP`, `fdo.ko`; note
    `rolling` and `trixie` differ);
  - `034-hide-lro-tso.patch` (context adjacent to `031` XML help text);
  - `043-flowtable-vlan-vif-hw-offload.patch` (context on `037` MTU constants);
  - `051-bridge-hw-offload-auto.patch`, `052-hw-tc-offload-reapply.patch`,
    `053-offload-pppoe-cli.patch`, `054-offload-drop-vlan-pppoe-leaves.patch`,
    and `061-qos-ceetm-offload.patch` (cumulative stack on `ethernet.py`
    `set_fdo_offload` / `vyos-offload-fdo` / `fdo_active`);
  - `055-firewall-hardware-offload-delay.patch`
    (`/sys/module/fdo/parameters/offload_delay_ms`);
  - `058-offload-auto-flowtable.patch` (`VYOS_FLOWTABLE_FDO_AUTO`,
    `get_fdo_auto_flowtable`, `fdo_auto_flowtable`, `fdo_auto_families`);
  - `062-suricata-offload-bypass-guard.patch` (`vyos.fdo_inspection_guard`,
    `fdo_auto_flowtable`, error text);
  - `063-flowtable-min-packets.patch` (`VYOS_FLOWTABLE_FDO_AUTO` +
    `/sys/module/fdo/parameters/{offload_delay_ms,offload_flood_rate}`);
  - `064-netflow-offload-warning.patch` (`vyos.fdo_inspection_guard`,
    `_fdo_*` internal dict keys);
  - `070-ipsec-hw-offload-auto.patch` (comments referencing `fdo.ko` /
    `fdo.ipsec=1`).
- **Leave untouched**: `006-install-image-reserve-gap.patch`,
  `007-prefer-emmc-default.patch`, and
  `039-offload-ask-to-family-migration.patch`.

**Critical sysfs coupling:** `055` and `063` guard writes to
`/sys/module/<mod>/parameters/offload_delay_ms` and `offload_flood_rate` with
`os.path.exists(...)`. Because Linux provides no `/sys/module/ask` →
`/sys/module/fdo` alias, renaming `ask.ko` → `fdo.ko` before updating `055`,
`063`, and `show_offload.py` causes those writes to **fail silently**. All
`/sys/module/fdo/parameters/*` readers and writers must land in the exact same
commit as the `fdo.ko` module cutover.

### 5. FMan-facing shared code and fixups

The only significant FDO-owned identifier inside the shared FMan API is
`FMAN_PCD_FE_OWNER_ASK`, defined by `bin/kernel-fixups/F_280.py` and consumed
by later fixups, FDO code, and host harnesses. Before touching any
`bin/kernel-fixups/F_*.py` file, run the mandatory `AGENTS.md` qdrant gate
(at least three focused `qdrant-find` queries on `FMAN_PCD_FE_OWNER_ASK`,
F-280/F-286/F-287, and ehash owner semantics; cross-check
`arch/fman-microcode-210-programming-reference.md` and
`specs/fman-keygen-flow-key-spec.md`) and obtain an independent review of the
fixup diff.

Handle the owner rename in a dedicated last code change covering every
consumer coherently:

- `bin/kernel-fixups/F_280.py`: define `FMAN_PCD_FE_OWNER_FDO` with the exact
  same value `0x00U` (including the `fman_pcd_fe_flow_del()` wrapper at line
  47), plus a temporary `#define FMAN_PCD_FE_OWNER_ASK FMAN_PCD_FE_OWNER_FDO`
  source alias while any staged harness or transition branch still compiles
  against the old name;
- `bin/kernel-fixups/F_286.py` (line 213 `FMAN_PCD_FE_OWNER_ASK, 0);`);
- `bin/kernel-fixups/F_287.py` (lines 31–32 exact
  `#define FMAN_PCD_FE_OWNER_ASK` comment match anchor from F-280, plus line 44
  consumer);
- `kernel/fdo/oot-modules/fdo/fdo_hw.c`, `fdo_flow_offload.c`, and
  `fdo_xfrm.c`;
- `tests/dut/fman_ehash_identity.c`, `tests/dut/fman_ehash_owner.c`,
  `tests/dut/fman_debugfs_owner.c`, `tests/dut/fdo_bridge_ownership.c`,
  `tests/fdo_fe_delete_fault.py`, `tests/ipsec_substrate.py`, and
  `tests/test_f343_natt.py`;
- preserve every owner numeric value (`0x00U`..`0x03U`) and zero-initialized
  legacy behavior;
- update `ask.ko` comments only where doing so does not disturb a downstream
  exact match anchor;
- run `bin/test-fixups.sh`, full kernel replay, generated-source tests, and
  `bin/kernel-roundtrip.sh verify` (or `export` followed by `verify` if the
  canonical tree changed).

Do not combine this with module/package or UAPI changes. If full replay
cannot prove the change cleanly, retain the internal legacy constant as an
explicit compatibility exception rather than forcing a cosmetic fixup rewrite.

### 6. CI, caches, shared OOT snapshot, and trust material

Rename module cache inputs and output globs in lockstep:

- source hash root `kernel/fdo/oot-modules` plus `kernel/fdo/kernel-config`
  and `kernel/fdo/kasan-config` in `bin/ci-build-packages.sh` (`KERNEL_HASH`);
- `vyos-fdo-modules-*.deb` cache and replay patterns across
  `bin/ci-build-packages.sh`, `bin/ci-pick-packages.sh`,
  `bin/ci-check-required-packages.sh`, and `bin/ci-verify-iso-manifest.py`;
- fresh/squashfs `fdo.ko` checks and KUnit/KASAN artifact descriptions in
  `.github/workflows/auto-build.yml` and `.github/workflows/self-hosted-build.yml`.

**Shared OOT kernel headers snapshot (`ask-kernel-snapshot`):** this directory
is **not** FDO-only — it is created post-`bindeb-pkg` by
`bin/ci-build-packages.sh` and consumed by both
`kernel/fdo/oot-modules/fdo/ci-build.sh` AND `bin/ci-build-oot-kmods.sh`
(which builds `jool`, `nat-rtsp`, and `vyos-ipt-netflow`), with comments and
injection markers in `bin/ci-setup-kernel.sh`. Rename it to the neutral name
`oot-kernel-snapshot` (or `fdo-kernel-snapshot`) across **all four scripts** in
one commit so non-FDO OOT modules never lose their headers fallback.

`ask-persistent-keys` is shared trust infrastructure, not an FDO brand name.
It signs FDO and unrelated out-of-tree modules (`accel-ppp-ng`, `jool`,
`nat-rtsp`, `vyos-ipt-netflow`), and `tests/test_release_channel.py` pins the
exact `ASK_KEY_STORE="${RUNNER_TOOL_CACHE:-/tmp}/ask-persistent-keys"` line in
`bin/ci-build-packages.sh`. Do not rename it during the module cutover and
never regenerate its key bytes to accomplish a rename. If elimination of the
last internal `ask` path is required, perform a separate atomic migration to
the neutral name `frontier-persistent-keys`:

1. preserve the same key bytes, certificate, and SKID;
2. teach every producer and consumer both paths temporarily;
3. migrate CI caches without invalidating trust;
4. prove module signatures still verify against the running kernel;
5. remove the old path only after all jobs have moved.

A path-only key rename must not become an accidental key rotation.

### 7. Tests and lab tooling

Rename FDO-owned host tests, DUT source extractors, `bin/test-*.py` scripts,
testrig scripts, TRex helpers, test markers, and environment variables. Every
test that reads production source must move to `kernel/fdo/...` in the same
commit as the files it reads.

Keep the imported Mono package directories `tests/ask_orch/` and
`tests/askd_agent/` intact; update only FDO selector wiring inside
`tests/pyproject.toml`, `tests/bench.json` (`"kind": "fdo"`),
`tests/ask_orch/pytest_plugin.py`, and `tests/ask_orch/lab.py` so `@pytest.mark.fdo`
and `DUT_KIND="fdo"` are canonical (temporarily accepting `@pytest.mark.ask2`
and `"ask2"` during transition).

Include non-`ask_*` test files and `bin/` lab harnesses in the inventory:

- `tests/test_milestone1_gates.py`, `tests/ipsec_substrate.py`,
  `tests/kernel_config_safety.py`, `tests/vpp_ask_mutex.py` →
  `tests/vpp_fdo_mutex.py`, `tests/test_ask_steer.py` →
  `tests/test_fdo_steer.py`;
- `bin/test-g10-ceetm-ask.py`, `bin/test-g10-vyos-cli.py`,
  `bin/test-g10-phase2-multiclass.py`, `bin/test-g10-phase5-wred.py`,
  `bin/test-g10-phase5b-wbfs.py`, `bin/test-g7-track0-guard.py`;
- `bin/testrig-ask2-{9k,bridge,matrix,policer,wan}.sh` →
  `bin/testrig-fdo-*.sh`, `bin/ask2-{ladder-sampler,matrix-table}.py` →
  `bin/fdo-*.py`, `bin/trex/ask2_{churn,churn_run,fixed,udp}.py` →
  `bin/trex/fdo_*.py`, `bin/ask-pcd-regdump.py`,
  `bin/verify-ask-flow-offload.sh`, `bin/testrig-env.sh`,
  `bin/testrig-t2-core.sh`, `bin/testrig-paired-jumbo.sh`.

For `ASK_*`/`ASK2_*` variables, map by ownership rather than prefix:

- FDO-owned harness variables become `FDO_*`, with a temporary fallback to
  the old variable:
  - `ASK2_DUT` → `FDO_DUT`;
  - `ASK2_KIND` → `FDO_KIND`;
  - `RIG_ASK2_JUMBO_TOKEN` → `RIG_FDO_JUMBO_TOKEN`;
  - `ASK_INCLUDE_NON_ASK` → `FDO_INCLUDE_NON_FDO`;
  - FDO-specific cold-boot tokens become `FDO_*`;
- imported Mono/CDX variables (`ASK_PROC_ROOT`, `ASK_FLOWTABLE_*`, etc.) keep
  their ASK names;
- conflicting old and new values must fail loudly, not choose silently.

Update `tests/run_test.py` forwarding rules and environment provenance so the
new `FDO_*` variables reach the remote test subprocesses on `dell2`.

### 8. Documentation and file names

First update the small authoritative entry set with "FDO (formerly ASK2)":

- `AGENTS.md` (keeping root `AGENTS.md` under 12 KiB and each nested
  `AGENTS.md` under 8 KiB) and nested `AGENTS.md` files (`kernel/fdo/AGENTS.md`,
  etc.);
- `README.md`, `INSTALL.md`, `CLI-AND-TOOLS.md`, `CONFIG.MD`,
  `HW-OFFLOADING.md`, `HWCTL.md`, `board/ynl/VENDORED.md`;
- `plans/README.md`, `plans/ASK2-MASTER-PLAN.md`, `plans/DUAL-DATAPLANE.md`,
  `plans/DEV-LOOP.md`;
- `specs/ask2-rewrite-spec.md` and `arch/README.md`;
- current kernel and test READMEs (`kernel/fdo/README.md`,
  `kernel/fdo/oot-modules/fdo/README.md`, `tests/README.md`).

Then migrate active file names with `git mv` and verify all internal links:

- all 17 active `plans/ASK2-*.md` → `plans/FDO-*.md`, and
  `plans/ASK-ISO-BUILD-AND-INSTALL.md` → `plans/FDO-ISO-BUILD-AND-INSTALL.md`
  (or `plans/ISO-BUILD-AND-INSTALL.md`);
- all 6 active `specs/ask2-*.md` → `specs/fdo-*.md`;
- `specs/reference/ask2-sp/` → `specs/reference/fdo-sp/` (`ctl_punt.xml` and
  `g4_esp_dispatch.xml` are FDO-owned soft-parser references; update the path
  comment in `bin/ci-setup-kernel.sh` line 2734). Leave
  `specs/reference/nxp-ask-fmc/` unchanged;
- `arch/software-stack-ask.md` → `arch/software-stack-fdo.md` and
  `arch/ask1-vs-ask2-module-comparison.md` →
  `arch/nxp-ask-vs-fdo-module-comparison.md`;
- dated `docs/`, `decomp/`, archives, and historical evidence keep their
  original names.

Update cross-references in qdrant only through new memory entries; do not
pretend that old session records referred to a different historical name.

## Risk assessment

| Change | Silicon risk | Delivery risk | Reason |
|---|---:|---:|---|
| Prose and documentation names | None | Low | Terminology and link churn only. |
| Directory/source/internal C names | None expected | Medium | Source-extraction tests, `bin/ci-setup-kernel.sh` hooks, and `ask-check` `/proc/kallsyms` list must move atomically. |
| Kconfig, module, package, and sysfs cutover | Low | High | Boot autoload, package replacement, caches, manifest gates, and `/sys/module/fdo/parameters/*` writers fail together; `055`/`063` fail silently on a missing path. |
| Generic netlink/YNL names | Low | High | External control-plane clients can break; dual-family replies need `nlmsg_type` dispatch, KUnit NULL guard, and shared `genl_mutex`. |
| Kernel cmdline / `modprobe.d` prefix | None | Medium | Linux ignores `ask.<param>=` once `fdo.ko` is loaded; IPsec/lab tests must fail loudly on stale cmdline tokens. |
| Helper executable names | None | Medium | Scripts parse names and output; wrappers must issue real operations. |
| FMan owner constant and fixup text | Low if values stay fixed | High churn | Exact anchors (`F_287.py:31`) and generated patch ordering can drift; accidental owner renumbering is behavioral. |
| Persistent-chroot replacement | Low | High | Old `ask-modules-<older-kver>` packages evade exact-kver `Conflicts:` and can leave both modules autoloading. |
| Shared `ask-kernel-snapshot` rename | None | Medium-High | Shared by `bin/ci-build-oot-kmods.sh` (`jool`, `nat-rtsp`, `vyos-ipt-netflow`) as well as FDO. |
| Signing-key path migration | None | High operational | A path change can turn into an accidental key rotation and module rejection. |
| Historical/archive or `tests/ask_orch/` rewrites | None | High traceability / breakage | Loses evidence provenance and breaks 100+ imported Mono test files. |

Overall risk is **medium-high for a phased migration** and **high for a
big-bang search/replace**. No dataplane behavior improvement should be
expected from the rename, so no register or layout change can be justified as
part of it.

## Execution phases and gates

```mermaid
flowchart TD
    P0["Phase 0: Naming contract, audit, failing checks, baseline"]
    P1["Phase 1: Move kernel/fdo source & internal symbols (keep ask.ko runtime, update kallsyms & extractors)"]
    P2["Phase 2: Atomic runtime cutover (fdo.ko, vyos-fdo-modules, 97-fdo-modules, /sys/module/fdo writers 055/063 + show_offload, helpers, manifest)"]
    P3["Phase 3: Genl/UAPI/YNL & remaining VyOS patch stack (fdo.yaml, linux/fdo/fdo.h, 031-064 cumulative stack, VYOS_FLOWTABLE_FDO_AUTO)"]
    P4["Phase 4: FMan owner FMAN_PCD_FE_OWNER_FDO = 0x00U (qdrant gate, F_280/F_286/F_287, replay + roundtrip)"]
    P5["Phase 5: Active docs, testrig/TRex scripts, FDO test & env-var cleanup (keep ask_orch, archives)"]
    P6["Phase 6: rolling + trixie qualification, cold-boot DUT gate, rollback test, alias removal"]

    P0 --> P1 --> P2 --> P3 --> P4 --> P5 --> P6
```

### Phase 0 — contract and failing checks

1. Add a machine-readable naming contract or equivalent test that records the
   canonical names and the allowed legacy exceptions (including NXP/Mono ASK,
   `tests/ask_orch/`, `tests/askd_agent/`, `kernel/ask/patches/archive-*/`,
   `36-to-37`/`37-to-38`, `039`, `006`/`007`, and `ask-persistent-keys`).
2. Add a tracked-file audit that classifies every remaining ASK-derived hit as
   NXP ASK, Mono ASK, historical evidence, English, or temporary migration
   compatibility. It must fail on an unclassified hit.
3. Add `tests/fdo_namespace_contract.py` (or equivalent) covering module,
   UAPI, YNL, package, helper, sysfs, and autoload identities. It must fail on
   the pre-rename tree.
4. Record the current clean baseline: host tests, `bin/test-fixups.sh`,
   kernel build, package/ISO checks, and one cold-boot hardware baseline. Do
   not alter the known-good silicon layout.

### Phase 1 — source-only refactor

Move active directories/files to `kernel/fdo/` and rename internal C symbols
while temporarily preserving external runtime identities (`ask.ko`,
`ask_kunit.ko`, family `ask`, helper names, package names, and
`/sys/module/ask/parameters/*`):

- keep `Kbuild` composite target `ask.o` (`ask-y := fdo_main.o ...`) and
  `tests/Kbuild` target `ask_kunit.o` (`ask_kunit-y := fdo_test_main.o ...`);
- keep `DRV_NAME = "ask"` and `DRIVER_VERSION = "ask " FDO_DRV_VERSION_STR`
  until Phase 2;
- update `board/scripts/ask-check`'s `/proc/kallsyms` symbol check (lines
  175–180) to `fdo_intent_lower`, `fdo_flow_gen_next`,
  `fdo_flow_insert_owned`, `fdo_flow_remove_owned`, and
  `fdo_hw_flow_preflight` (or accept either `fdo_*` or `ask_*`) so `ask-check`
  and `bin/qualify-iso.py` continue to pass on a Phase 1 rootfs;
- delete `kernel/ask/userspace/askd/.gitkeep` and leave `kernel/ask/patches/`
  frozen;
- update `kernel/fdo/oot-modules`, `kernel/fdo/kernel-config`, and
  `kernel/fdo/kasan-config` paths in `bin/ci-setup-kernel.sh`,
  `bin/ci-build-packages.sh` (including `KERNEL_HASH` line 252 and
  `ASK_OOT_BUILDER`), `bin/local-build.sh`,
  `kernel/common/scripts/stage-kernel.sh`, and `tests/kernel_config_safety.py`;
- update every source-extraction test in `tests/` and `bin/test-*.py`
  (including all six gates invoked by `bin/ci-setup-kernel.sh`:
  `bin/test-g10-ceetm-ask.py`, `bin/test-g10-phase3-dscp.py`,
  `bin/test-g10-phase4-policer.py`, `bin/test-g10-phase5-wred.py`,
  `bin/test-g10-phase5b-wbfs.py`, and `tests/test_ask_steer.py`, plus
  `bin/test-dpaa-lifetime.py`, `bin/test-f324-g5b-fixup.py`,
  `bin/test-nf-flow-withdrawal.py`, `tests/wgfp_family_policy.py`,
  `tests/test_ask_bridge_nf_guard.py`, and `tests/test_ask_ctrl_wq.py`) in
  lockstep.

Gates:

- focused and full host tests (including `bin/test-g10-ceetm-ask.py` and
  `tests/test_ask_steer.py`);
- OOT build and KUnit build;
- `bin/test-fixups.sh`;
- `bin/kernel-replay.sh` where generated/fixup content is exercised;
- no new compiler warnings;
- no package/runtime identity change in the built rootfs, and `ask-check`
  passes against the Phase 1 symbols.

This phase proves that the mechanical source move is behavior-neutral before
the boot, sysfs, and ABI surfaces change.

### Phase 2 — atomic module, package, sysfs, helper, and CI cutover

Switch the runtime module and package identity in one atomic lockstep commit so
no intermediate commit drops `/sys/module/fdo/parameters/*` writes or fails
ISO manifest verification:

- switch `CONFIG_NET_FDO`, `CONFIG_NET_FDO_DEBUG_FS`,
  `CONFIG_NET_FDO_KUNIT_TEST`, `fdo.ko`, `fdo_kunit.ko`,
  `vyos-fdo-modules-<kver>`, `data/hooks/97-fdo-modules.chroot`, and
  `/etc/modules-load.d/fdo.conf`;
- implement both `Conflicts`/`Replaces` in `DEBIAN/control` and explicit
  `dpkg --purge` / file cleanup in `bin/ci-setup-vyos-build.sh` and
  `97-fdo-modules.chroot` (handling both `.ko` and `.ko.xz`);
- rename `ask-kernel-snapshot` → `oot-kernel-snapshot` (or
  `fdo-kernel-snapshot`) across all four scripts (`bin/ci-build-packages.sh`,
  `bin/ci-build-oot-kmods.sh`, `bin/ci-setup-kernel.sh`,
  `kernel/fdo/oot-modules/fdo/ci-build.sh`);
- switch `fdo:` log prefix and `"fdo <ver>"` driver version together with
  `fdo-check`, `caam-check`, `support-bundle`, `dpaa1-check`, and
  `tests/fdo_check_klog.py`;
- install canonical helpers `vyos-offload-fdo`, `fdo-check`, and
  `fdo-ipfix-exporter` (keeping thin `*-ask` wrappers that delegate to the live
  FDO control plane; note that while Phase 2 lands ahead of Phase 3, these
  helpers still talk to `--family ask` / `/usr/share/ynl/specs/ask.yaml` until
  Phase 3 switches them to `--family fdo` / `fdo.yaml`);
- update **all** `/sys/module/fdo/parameters/*` readers and writers in the same
  commit: `data/vyos-1x-055-firewall-hardware-offload-delay.patch`,
  `data/vyos-1x-063-flowtable-min-packets.patch`, and
  `data/vyos-1x-files/src/op_mode/show_offload.py`;
- update `bin/ci-pick-packages.sh`, `bin/ci-check-required-packages.sh`,
  `bin/qualify-iso.py`, `.agents/skills/deploy-dut/scripts/deploy-dut.py`,
  `bin/ci-lead-regression-gate.sh` (lines for `fdo-ipfix-exporter.py` and
  `tests/fdo_check_klog.py`), `tests/test_milestone1_gates.py` (package/kmod/
  rootfs assertions for `vyos-fdo-modules-*`, `fdo.ko.xz`, and
  `usr/local/bin/fdo-ipfix-exporter`), and `bin/ci-verify-iso-manifest.py`
  (including negative assertions forbidding `ask-modules-*`, `ask.ko*`, and
  `etc/modules-load.d/ask.conf`, while deferring the `ask.yaml` → `fdo.yaml`
  check to Phase 3).

Keep the old generic-netlink family `ask` temporarily if Phase 3 has not
landed yet; helper wrappers must target the actual loaded control plane.

Gates:

- cache hit and cache miss CI builds (including `bin/ci-build-oot-kmods.sh`
  building `jool`, `nat-rtsp`, `vyos-ipt-netflow` against the renamed snapshot);
- clean install and simulated `VYOS_PERSIST_CHROOT=1` upgrade (including a
  stale `ask-modules-<older-kver>` package);
- `bin/ci-verify-iso-manifest.py` passes with zero `ask.ko*`, `ask-modules-*`,
  or `ask.conf` artifacts;
- `modinfo fdo`, `depmod`, signature, and `-vyos` vermagic checks;
- full host suite and `bin/test-fixups.sh`.

### Phase 3 — netlink/UAPI/YNL and VyOS integration stack cutover

Register family `fdo`, install `/usr/share/ynl/specs/fdo.yaml` and
`linux/fdo/fdo.h`, switch all first-party clients, and regenerate the remaining
cumulative VyOS patch and file stack:

- switch `vyos-offload-fdo`, `fdo-check`, `fdo-ipfix-exporter`,
  `show_fdo_offload.py`, and `show_offload.py` to family `fdo` and
  `/usr/share/ynl/specs/fdo.yaml`, add `rm -f /usr/share/ynl/specs/ask.yaml`
  in `data/hooks/97-fdo-modules.chroot` (for `VYOS_PERSIST_CHROOT=1`), and
  update `bin/ci-verify-iso-manifest.py` to require
  `usr/share/ynl/specs/fdo.yaml` and forbid `usr/share/ynl/specs/ask.yaml`
  (and implement + verify the optional legacy `ask` family using `nlmsg_type`
  dispatch, KUnit `ctx.family` NULL fallback, and `.parallel_ops = false` on
  both families if a transition window is required); keep wire numbers stable;
- rename `ask_inspection_guard.py` → `fdo_inspection_guard.py` and
  `show_ask_offload.py` → `show_fdo_offload.py`, and update
  `show-offload.xml.in` and `show_hardware_dpaa.py`;
- regenerate the cumulative `data/vyos-1x-*.patch` stack (`012`, `031`, `033`,
  `034`, `036`, `037`, `043`, `044`, `051`–`054`, `058`, `061`, `062`, `064`,
  `070`, switching `VYOS_FLOWTABLE_ASK_AUTO` → `VYOS_FLOWTABLE_FDO_AUTO`) from
  a real `vyos-1x` git clone, leaving `006`, `007`, and `039` untouched;
- update the remaining Phase 3 lines in `bin/ci-lead-regression-gate.sh`
  (`VYOS_FLOWTABLE_FDO_AUTO`, `fdo_inspection_guard.py`),
  `bin/test-g7-track0-guard.py`, `bin/test-g10-vyos-cli.py`, and
  `tests/test_milestone1_gates.py` (`fdo_inspection_guard.py` and
  `fdo-ipfix-exporter` warning text).

Gates:

- `ynl --family fdo` `get-info`, `get-muram`, `dump-flows`, `engage`, and
  `disengage` against a debug build;
- legacy-family tests (both `doit` and `dumpit`, verifying reply family IDs) if
  compatibility is shipped;
- `git apply --3way --check` against pinned upstream `vyos-1x` in cumulative
  glob order, eye review of the diff, and CI log showing
  `### Cached N vyos-1x .deb(s)` (`N >= 1`) with no `Failed to build package vyos-1x`;
- helper, op-mode, IPFIX, `bin/ci-lead-regression-gate.sh`, and health-check
  integration tests;
- mixed kernel/userland and stale-cmdline (`ask.ipsec=1`) tests proving failure
  is loud rather than a false successful disengage or silent parameter drop.

### Phase 4 — FMan-facing identifier cleanup

Run the `AGENTS.md` qdrant gate and independent review, then apply the
separately replayed `FMAN_PCD_FE_OWNER_FDO = 0x00U` rename across `F_280.py`,
`F_286.py`, `F_287.py`, FDO callers, and `tests/dut/*` only after Phases 1–3
are stable. Do not change owner values, generated register layouts, or hardware
behavior.

Gates:

- `bin/test-fixups.sh`;
- full kernel replay (`bin/kernel-replay.sh`) and generated-source checks;
- `bin/kernel-roundtrip.sh verify`, or `export` followed by `verify` if the
  canonical tree changed;
- `bin/dev-build.sh kernel` with no new warnings;
- FMan owner/flow deletion tests (`bin/test-ehash-delete.py`,
  `tests/dut/fman_*owner*.c`).

### Phase 5 — documentation, test, and naming cleanup

Migrate active document filenames, update links and current prose (staying
within root/nested `AGENTS.md` size limits), finish FDO test (including
updating `tests/vpp_fdo_mutex.py` in `bin/ci-lead-regression-gate.sh`),
`bin/testrig-*`, `bin/trex/fdo_*`, and `FDO_*` environment variable
migrations, and update workflow descriptions. Leave `tests/ask_orch/`,
`tests/askd_agent/`, NXP/Mono ASK, and historical/English exceptions intact.

### Phase 6 — both-channel qualification, DUT gate, and alias removal

Build and qualify both channels (`rolling` and `trixie`); do not create ad hoc
feature branches. For `main`, use the normal `rolling`
`git merge --no-ff --log=200 origin/rolling` release flow.

**`rolling` ↔ `trixie` promotion rules:** do **not** overwrite `trixie` files
wholesale from `rolling`. The two branches diverge intentionally on:

- `kernel/ask/oot-modules/ask/ask_flow_offload.c`, `ask_neigh.c`,
  `tests/ask_test_flow_offload.c`, and the `trixie`-only header
  `kernel/ask/oot-modules/ask/include/ask_neigh_compat.h` (`ASK_NEIGH_COMPAT_H`,
  `ask_arp_table`, `ask_nd_table` → `fdo_neigh_compat.h` / `fdo_*`) for Linux
  6.18 vs Linux 7.x kernel API adaptations;
- `data/vyos-1x-012-ls1046a-motd.patch` and `trixie`-only patches
  (`065`–`067`, `071`–`078`);
- `data/vyos-build-016-module-xz-kernel-compatible.patch` (`.ko.xz` modules)
  and `bin/ci-*-trixie-*.sh`.

Port commits across branches via `git cherry-pick` / 3-way merge and diff
`data/vyos-1x-*.patch` across both branches per `AGENTS.md`.

Deploy the qualified ISO and `.minisig` to the relay and emit the exact
`add system image <url>` line for the operator (never run `add system image` or
`install image` via automation). Verify on a cold-booted DUT using `eth3`
(never `eth0`) and record boot type plus exact commands and output.

After one declared compatibility window:

- remove the legacy generic-netlink family (if shipped) and autoload alias;
- remove old helper (`vyos-offload-ask`, `ask-check`, `ask-ipfix-exporter`)
  and environment/marker (`ASK2_*`, `@pytest.mark.ask2`, `DUT_KIND=ask2`)
  aliases, adding `rm -f /usr/local/bin/{vyos-offload-ask,ask-check,ask-ipfix-exporter}`
  to `data/hooks/97-fdo-modules.chroot` so retired wrappers do not linger in
  persisted chroots;
- remove old UAPI header and `FMAN_PCD_FE_OWNER_ASK` source aliases;
- remove compatibility tests and tighten the naming audit;
- migrate `ask-persistent-keys` only under its separate
  `frontier-persistent-keys` plan if that was not already completed.

Do not leave compatibility code indefinitely merely to avoid a release note.

## Verification and release gates

The rename is complete only when all of these hold:

1. The naming audit has no unclassified FDO-owned `ask` or `ASK2` hit in
   tracked, non-historical files, while `tests/ask_orch/`, `tests/askd_agent/`,
   NXP/Mono ASK files, and `kernel/ask/patches/archive-*/` remain intact.
2. The built rootfs passes `bin/ci-verify-iso-manifest.py` with only `fdo.ko`
   for this backend, `vyos-fdo-modules-<kver>`, `/etc/modules-load.d/fdo.conf`,
   and zero legacy `ask-modules-*`, `ask.ko*`, or `ask.conf` artifacts on both
   clean and `VYOS_PERSIST_CHROOT=1` builds.
3. `modinfo fdo`, `depmod`, module signature, `-vyos` vermagic, and autoload
   configuration are correct on both `rolling` and `trixie`.
4. `git apply --3way --check` passes cumulatively for every affected VyOS
   patch, the diff was reviewed by eye, and CI logs show
   `### Cached N vyos-1x .deb(s)` (`N >= 1`) with no `vyos-1x` build failure.
5. `bin/test-fixups.sh`, `bin/ci-lead-regression-gate.sh`, full host tests,
   OOT/KUnit builds (including `jool`/`nat-rtsp`/`vyos-ipt-netflow` against the
   renamed headers snapshot), and required replay/round-trip gates pass.
6. CI cache hit and cache miss paths both produce a coherent module/userland
   set.
7. A cold-booted DUT (installed by the operator from the relay URL) loads only
   `fdo`, answers on the `fdo` generic-netlink family, engages/disengages
   `eth3` through `vyos-offload-fdo`, passes `fdo-check`, installs flows, and
   shows hardware HITs with no new kernel errors. Report the boot type and
   exact commands/output.
8. Rollback by booting the prior known-good image was tested. Rollback must
   preserve `/config/config.boot` behavior (`offload ipv4`/`offload ipv6` CLI
   syntax is unchanged) and must not leave an `fdo` autoload or module behind
   in a way that lets the old image load it.
9. No FMan register, descriptor, key, MURAM, or owner-value (`0x00U`) change is
   hidden in the rename diff.

## Recommended order of commits

Keep the changes aligned with Phases 0–6 and independently revertible:

1. **Phase 0**: naming contract, tracked-file classifier audit, and failing
   `tests/fdo_namespace_contract.py`;
2. **Phase 1**: source/directory/internal-symbol move to `kernel/fdo/` (keeping
   `ask.ko` runtime identity; updating `ask-check` kallsyms check,
   `kernel-config`/`kasan-config` paths, and all `tests/` + `bin/test-*.py`
   source extractors);
3. **Phase 2**: atomic module, Kconfig, package, `97-fdo-modules.chroot`,
   shared `oot-kernel-snapshot`, `/sys/module/fdo/parameters/*` VyOS patches
   (`055`, `063`, `show_offload.py`), canonical helpers + `*-ask` wrappers,
   `fdo:` log prefix + `caam-check`/`support-bundle`/`dpaa1-check`, and CI
   manifest/package cutover;
4. **Phase 3**: UAPI/YNL (`linux/fdo/fdo.h`, `fdo.yaml`, family `fdo` [+
   optional verified legacy `ask` family]) and remaining cumulative `vyos-1x`
   patch/file stack (`fdo_inspection_guard.py`, `show_fdo_offload.py`,
   `VYOS_FLOWTABLE_FDO_AUTO`, `012`–`070`, `bin/ci-lead-regression-gate.sh`);
5. **Phase 4**: FMan owner identifier cleanup (`FMAN_PCD_FE_OWNER_FDO = 0x00U`
   across `F_280.py`, `F_286.py`, `F_287.py`, FDO callers, and `tests/dut/*`
   after the qdrant gate and independent review);
6. **Phase 5**: active documentation, testrig/TRex scripts, and FDO test /
   `FDO_*` env-var migration;
7. **Phase 6**: `rolling` + `trixie` qualification, cold-boot DUT gate, and
   post-transition compatibility removal after the transition release.

If any hardware result changes, stop the naming work and compare against the
pre-rename cold-boot baseline. That is a defect in the migration, not an
expected consequence of the new name.
