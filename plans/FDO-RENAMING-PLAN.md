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
register values, owner numeric values, or packet-forwarding behavior.

## Current collision surface

The collision is spread across several independent identities. Renaming one
does not rename the others.

| Layer | Current identity | Target identity |
|---|---|---|
| Source tree | `kernel/ask/`, `kernel/ask/oot-modules/ask/` | `kernel/fdo/`, `kernel/fdo/oot-modules/fdo/` |
| Source files and internal symbols | `ask_*.c`, `ask_internal.h`, `ask_*()`, `ASK_*` | `fdo_*.c`, `fdo_internal.h`, `fdo_*()`, `FDO_*` |
| Kernel build | `CONFIG_NET_ASK`, `CONFIG_NET_ASK_DEBUG_FS`, `CONFIG_NET_ASK_KUNIT_TEST` | `CONFIG_NET_FDO`, `CONFIG_NET_FDO_DEBUG_FS`, `CONFIG_NET_FDO_KUNIT_TEST` |
| Modules | `ask.ko`, `ask_kunit.ko` | `fdo.ko`, `fdo_kunit.ko` |
| Module metadata | driver name/log prefix `ask`, version string `ask <version>` | driver name/log prefix `fdo`, version string `fdo <version>` |
| Generic netlink | family `ask`, version 1 | family `fdo`, version 1 |
| UAPI | `linux/ask/ask.h`, `ASK_GENL_*`, `ASK_CMD_*`, `ASK_ATTR_*` | `linux/fdo/fdo.h`, `FDO_GENL_*`, `FDO_CMD_*`, `FDO_ATTR_*` |
| YNL | `kernel/ask/uapi/ask.yaml`, YAML `name: ask` | `kernel/fdo/uapi/fdo.yaml`, YAML `name: fdo` |
| Debugfs | `/sys/kernel/debug/ask/offload` | `/sys/kernel/debug/fdo/offload` |
| Module parameters | `/sys/module/ask/parameters/*` | `/sys/module/fdo/parameters/*` |
| Autoload | `/etc/modules-load.d/ask.conf`, `97-ask-modules.chroot` | `/etc/modules-load.d/fdo.conf`, `97-fdo-modules.chroot` |
| Debian package | `ask-modules-<kver>` | `vyos-fdo-modules-<kver>` |
| Installed helpers | `ask-check`, `vyos-offload-ask`, `ask-ipfix-exporter` | `fdo-check`, `vyos-offload-fdo`, `fdo-ipfix-exporter` |
| Op-mode | `show interfaces ethernet <n> offload ask flows` | `show interfaces ethernet <n> offload fdo flows` |
| Tests | `tests/ask_*`, `tests/dut/ask_*`, `tests/ask_orch/`, `ASK2_*`, `ASK_*` | `tests/fdo_*`, `tests/dut/fdo_*`, `tests/fdo_orch/`; `ASK2_*` → `FDO_*`; FDO-owned `ASK_*` → `FDO_*` |
| Active docs | `ASK2-*`, `ask2-*`, `ASK2` prose | `FDO-*`, `fdo-*`, FDO prose |

The VyOS configuration remains `set interfaces ethernet <n> offload ipv4` and
`offload ipv6`. Those names describe address-family admission, not the backend,
and must not become `offload fdo`.

### Why the raw counts are not the work estimate

Most tracked `ask` occurrences are not FDO identifiers. They include NXP ASK
1.x build machinery, Mono's imported test suite, archived plans, benchmark
evidence, generated patch text, words such as `task`/`mask`/`ask`, and
configuration migrations that must continue to recognize the historical
`offload ask` syntax.

The implementation must therefore work from the classified inventory below,
not from `rg -l ask` or a global search-and-replace.

## Names that must remain unchanged

### NXP ASK and Mono ASK

Keep these names and their contents unless an edit only clarifies that they
refer to an external implementation:

- `kernel/common/scripts/build-ask-modules.sh`,
  `build-ask-iptables.sh`, and `build-ask-ppp.sh`;
- the NXP `cdx`, `fci`, `auto_bridge`, `ask_flowtable`, cmm, `/proc/ASK`,
  `/etc/ask`, and `ASK 1.x` interfaces;
- `specs/reference/nxp-ask-fmc/` and vendor FMC/XML examples;
- the `nxp-ask` release tag, `LS1046A-nxpask` artifact suffix,
  `version-nxp.json`, and NXP ASK release jobs in `.github/workflows/`;
- vendor-comparison tools such as `bin/ask-vendor-ladder-sampler.sh` and
  `bin/verify-ask1-vs-ask2.sh`, with only their FDO-side labels clarified;
- imported Mono/CDX tests under `tests/`, including `tests/askd_agent/` and
  tests for `ask_flowtable`, `/proc/cdx_flowtable`, or `/proc/ASK`;
- `ASK_PROC_ROOT=/proc/ASK` and other imported Mono harness variables.

In particular, `kernel/common/scripts/build-ask-modules.sh` produces an NXP
ASK package named `ask-modules-*`; it is not the FDO package built by
`kernel/ask/oot-modules/ask/ci-build.sh`. Leaving both at that name is the
clearest package-level collision and is why the FDO package becomes
`vyos-fdo-modules-<kver>`.

### Historical and generated evidence

Do not rewrite the following to manufacture a zero-`ask` grep result:

- `plans/archive/` and its `.archive-note.md` files;
- `docs/superpowers/`, dated reviews, result tables, benchmark captures,
  `decomp/`, and historical commit/transcript text;
- `kernel/ask/patches/archive-*/`;
- generated kernel patch hunks, except through the canonical tree and
  `bin/kernel-roundtrip.sh export`;
- fixup match/replacement strings that are anchors for an earlier patch. Only
  their semantic comments may be clarified; behavior-bearing text changes
  belong to a separately replayed fixup change;
- `data/vyos-1x-files/src/migration-scripts/interfaces/36-to-37`, which must
  recognize the retired VyOS syntax `offload ask`;
- idempotence markers such as `ASK-LS1046A` in live hooks;
- IPFIX template IDs, enterprise number, field meanings, NAT/capability bits,
  generic-netlink command numbers, and attribute numbers.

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

Move the active module tree to `kernel/fdo/`. Rename production sources,
headers, and tests mechanically with `git mv`; update include guards,
`ccflags-y`, Kbuild object lists, Makefile references, CI paths, and every
source-extraction test in the same change.

Use these conventions:

- `ask_main.c` → `fdo_main.c`, and likewise for the other implementation
  files;
- `ask_internal.h` → `fdo_internal.h`;
- `ask_fman_caps.h` → `fdo_fman_caps.h`, while the FMan declarations it
  includes keep their names;
- `ask_trace.h` → `fdo_trace.h`;
- `tests/ask_test_*.c` → `tests/fdo_test_*.c`;
- suite names become `fdo_dummy`, `fdo_flow`, `fdo_flow_offload`,
  `fdo_genl`, `fdo_hw_pcd`, and `fdo_bridge`;
- `ASK_KUNIT_EXPORTS` becomes `FDO_KUNIT_EXPORTS`;
- the empty userspace placeholder becomes a neutral FDO userspace directory;
  do not invent an `fdod` daemon as part of this work.

There is no in-tree FDO Kconfig wiring today: the OOT build passes
`CONFIG_NET_ASK=m` on the make command line. Kconfig, Makefile,
`ci-build.sh`, package checks, and CI must therefore be changed together. A
Kconfig-only rename would silently produce no module.

The version-extraction path in `ci-build.sh` must follow `fdo_main.c`; leaving
it pointed at a missing `ask_main.c` would silently fall back to the wrong
package version.

### 2. Generic netlink, UAPI, and YNL

Create `linux/fdo/fdo.h` as the canonical UAPI header and `fdo.yaml` as the
canonical YNL specification. Change names, not the wire protocol:

- retain all command and attribute numeric values;
- retain family version 1;
- retain operation semantics, multicast group names (`events`, `flows`,
  `sas`), attribute names within a YNL document, and permission requirements;
- rename C enum types and macros to the FDO namespace;
- keep operation and attribute behavior byte-for-byte compatible.

The YNL filename and the YAML `name:` field are separate contracts. The
vendored `ynl` client selects a spec file by filename and then looks up the
kernel family using the YAML name. Both must say `fdo`; changing only one
produces a client that loads a spec but queries the wrong family.

For one transition release, `fdo.ko` may also register the legacy `ask` family
so old userland does not fail during an image upgrade. This is a temporary
compatibility service, not a second hardware owner and not an old `ask.ko`.
It requires real code work:

- keep the shared operation handlers and FDO hardware state in one module;
- use the request's actual family when constructing replies instead of
  hard-coding `ask_genl_family.id`;
- preserve the request family in dump callbacks;
- register both `MODULE_ALIAS_GENL_FAMILY("fdo")` and the legacy alias;
- test both family names independently and verify replies carry the family ID
  on which the request arrived.

If that compatibility work cannot be verified, prefer an atomic userspace and
kernel cutover over registering a broken dual-family surface. Never load two
modules that can program the same FMan PCD state.

### 3. Module, autoload, package, and persistent-chroot migration

Build `fdo.ko` from `obj-$(CONFIG_NET_FDO)`. Install it as
`/lib/modules/<kver>/extra/fdo.ko` and autoload it through
`/etc/modules-load.d/fdo.conf` written by `97-fdo-modules.chroot`.

Use the package name `vyos-fdo-modules-<kver>`. This is more explicit than a
generic `fdo` package and avoids adding another collision with the existing
userspace meaning of FDO as FIDO Device Onboard. Update the package filename,
version, cache globs, required-package checks, ISO manifest checks, and local
build output together.

The new chroot hook must remove legacy FDO artifacts as well as install new
ones:

- `/etc/modules-load.d/ask.conf`;
- `/lib/modules/<kver>/extra/ask.ko*`;
- the old staged `97-ask-modules.chroot`;
- old unwrapped helper binaries; install only the explicit compatibility
  wrappers that remain;
- stale package file lists from the persistent chroot.

Do not rely on a package disappearing from a build list to remove it. The
persistent-chroot patch keeps dropped packages installed. Use explicit
package `Conflicts`/`Replaces`/`Provides` metadata or an equivalent tested
cleanup path. A reused chroot must end with exactly one of `ask.ko` and
`fdo.ko`, and exactly one autoload configuration.

### 4. Userspace helpers and VyOS integration

Install canonical helpers under the new names and update all callers:

- `vyos-offload-fdo`;
- `fdo-check`;
- `fdo-ipfix-exporter`;
- `/usr/share/ynl/specs/fdo.yaml`.

Update `bin/ci-setup-vyos-build.sh`, `support-bundle`, `caam-check`,
qualification gates, tests, and op-mode scripts. Update user-visible text such
as `ASK2 hardware routing offload`, `ASK offload flows`, and `ASK flows` to
FDO. Do not preserve old diagnostics merely because tests currently grep
them; update the parser tests with the producer.

For one transition release, old executable names may remain as thin wrappers
that call the FDO implementation. `vyos-offload-ask` must not use the absence
of `/sys/module/ask` as proof that hardware is disengaged: it must query the
FDO control plane. Old wrappers must not report success without issuing the
requested operation.

Rename active VyOS patch files while retaining their numeric prefixes, for
example:

- `031-offload-ask-cli.patch` → `031-offload-fdo-cli.patch`;
- `033-op-mode-ask-flows.patch` → `033-op-mode-fdo-flows.patch`;
- `036-ask-offload-mtu-guard.patch` → `036-fdo-offload-mtu-guard.patch`;
- `037-flowtable-ask-mtu-guard.patch` →
  `037-flowtable-fdo-mtu-guard.patch`;
- `044-offload-ask-vlan-cli.patch` → `044-offload-fdo-vlan-cli.patch`.

Regenerate active patch content through the established canonical/3-way
workflow; do not hand-edit generated patch hunks. Historical migrations and
comments that describe the old CLI remain historical. Validate each affected
patch with `git apply --3way --check` against the pinned upstream and review
the resulting diff.

### 5. FMan-facing shared code and fixups

The only significant FDO-owned identifier inside the shared FMan API is
`FMAN_PCD_FE_OWNER_ASK`, defined by the F-280 fixup and consumed by later
fixups and FDO code. Handle it in a dedicated last code change:

- introduce `FMAN_PCD_FE_OWNER_FDO` with the same value, `0x00U`;
- keep a temporary source alias for the old spelling if required;
- update F-280/F-287 anchors and consumers coherently;
- preserve every owner numeric value and the zero-initialized/legacy
  behavior;
- update comments that say `ask.ko` only where doing so does not change a
  generated match anchor;
- run the complete fixup replay, generated-source tests, and round-trip
  verification.

Do not combine this with module/package or UAPI changes. If full replay
cannot prove the change, retain the internal legacy constant as an explicit
compatibility exception rather than forcing a cosmetic fixup rewrite.

### 6. CI, caches, and trust material

Rename the module cache inputs and output globs in lockstep:

- source hash root `kernel/fdo/oot-modules`;
- `fdo-kernel-snapshot`;
- `vyos-fdo-modules-*.deb` cache and replay patterns;
- required-package and ISO manifest entries;
- fresh/squashfs `fdo.ko` checks;
- KUnit/KASAN artifact names.

`ask-persistent-keys` is shared trust infrastructure, not an FDO brand name.
It signs FDO and unrelated out-of-tree modules. Do not rename it during the
module cutover and never regenerate its key bytes to accomplish a rename.
If elimination of the last internal `ask` path is required, perform a separate
atomic migration to the neutral name `frontier-persistent-keys`:

1. preserve the same key bytes, certificate, and SKID;
2. teach every producer and consumer both paths temporarily;
3. migrate CI caches without invalidating trust;
4. prove module signatures still verify against the running kernel;
5. remove the old path only after all jobs have moved.

A path-only key rename must not become an accidental key rotation.

### 7. Tests and lab tooling

Rename FDO-owned host tests, DUT source extractors, testrig scripts, TRex
helpers, test markers, and environment variables. Tests that read production
source must move to `kernel/fdo/...` in the same commit as the files they
read; this is one of the largest mechanical dependencies.

For `ASK_*`/`ASK2_*` variables, map by ownership rather than prefix:

- FDO-owned harness variables become `FDO_*`, with a temporary fallback to
  the old variable;
- `ASK2_DUT` → `FDO_DUT`;
- `ASK2_KIND` → `FDO_KIND`;
- FDO-specific cold-boot and jumbo tokens become `FDO_*`;
- imported Mono/CDX variables keep their ASK names;
- conflicting old and new values must fail loudly, not choose silently.

Update `tests/run_test.py` forwarding rules and environment provenance so the
new variables actually reach the test subprocesses.

### 8. Documentation and file names

First update the small authoritative entry set with "FDO (formerly ASK2)":

- `AGENTS.md` and nested `AGENTS.md` files;
- `README.md`, `CLI-AND-TOOLS.md`, `CONFIG.MD`, `HW-OFFLOADING.md`, `HWCTL.md`;
- `plans/README.md`, `plans/ASK2-MASTER-PLAN.md`,
  `plans/DUAL-DATAPLANE.md`;
- `specs/ask2-rewrite-spec.md` and `arch/README.md`;
- current kernel and test READMEs.

Then migrate active file names with `git mv` and check links:

- `plans/ASK2-*.md` → `plans/FDO-*.md`;
- `specs/ask2-*.md` → `specs/fdo-*.md`;
- `arch/software-stack-ask.md` → `arch/software-stack-fdo.md`;
- FDO-side comparison documents gain an explicit `nxp-ask` or `mono-ask`
  qualifier where both implementations are discussed;
- `specs/reference/ask2-sp/` → `specs/reference/fdo-sp/` if it is FDO-owned;
  `specs/reference/nxp-ask-fmc/` remains unchanged;
- dated `docs/`, `decomp/`, archives, and historical evidence keep their
  original names.

Update cross-references in qdrant only through new memory entries; do not
pretend that old session records referred to a different historical name.

## Risk assessment

| Change | Silicon risk | Delivery risk | Reason |
|---|---:|---:|---|
| Prose and documentation names | None | Low | Terminology and link churn only. |
| Directory/source/internal C names | None expected | Medium | Many source-extraction tests and includes must move atomically. |
| Kconfig, module and package names | Low | High | Boot autoload, package replacement, caches, and manifest gates can fail together. |
| Generic netlink/YNL names | Low | High | External control-plane clients can break; dual-family replies are easy to implement incorrectly. |
| `/sys/module/ask` parameter path | None | Medium-High | There is no transparent sysfs alias; VyOS and lab writers must move together. |
| Helper executable names | None | Medium | Scripts parse names and output; wrappers must issue real operations. |
| FMan owner constant and fixup text | Low if values stay fixed | High churn | Exact anchors and generated patch ordering can drift; accidental owner renumbering is behavioral. |
| Persistent-chroot replacement | Low | High | Old and new modules can coexist and both autoload. |
| Signing-key path migration | None | High operational | A path change can turn into an accidental key rotation and module rejection. |
| Historical/archive rewrites | None | High traceability | Evidence and old references lose their meaning. |

Overall risk is **medium-high for a phased migration** and **high for a
big-bang search/replace**. No dataplane behavior improvement should be
expected from the rename, so no register or layout change can be justified as
part of it.

## Execution phases and gates

### Phase 0 — contract and failing checks

1. Add a machine-readable naming contract or equivalent test that records the
   canonical names and the allowed legacy exceptions.
2. Add a tracked-file audit that classifies every remaining ASK-derived hit as
   NXP ASK, Mono ASK, historical evidence, English, or temporary migration
   compatibility. It must fail on an unclassified hit.
3. Add `tests/fdo_namespace_contract.py` (or equivalent) covering module,
   UAPI, YNL, package, helper, and autoload identities. It must fail on the
   pre-rename tree.
4. Record the current clean baseline: host tests, fixup gates, kernel build,
   package/ISO checks, and one cold-boot hardware baseline. Do not alter the
   known-good silicon layout.

### Phase 1 — source-only refactor

Move directories/files and rename internal symbols while temporarily
preserving external runtime identities (`ask.ko`, family `ask`, helper names,
package names, and module parameter paths). Update source-extraction tests in
lockstep.

Gates:

- focused and full host tests;
- OOT build and KUnit build;
- `bin/test-fixups.sh`;
- `bin/kernel-replay.sh` where generated/fixup content is exercised;
- no new compiler warnings;
- no package/runtime identity change in the built rootfs.

This phase proves that the mechanical source move is behavior-neutral before
the boot and ABI surfaces change.

### Phase 2 — module, package, and helper cutover

Switch to `CONFIG_NET_FDO`, `fdo.ko`, the FDO package and hook, and canonical
helper names. Keep temporary wrapper scripts. Remove old module/autoload
artifacts from both clean and persistent-chroot builds. Keep the old generic
netlink family temporarily if Phase 3 has not landed; helper compatibility
must target the actual loaded control plane.

Gates:

- cache hit and cache miss builds;
- clean install and simulated persistent-chroot upgrade;
- no `ask.ko` or `ask.conf` for the FDO backend;
- `modinfo`, `depmod`, signature, and vermagic checks;
- package/manifest checks updated and passing;
- full host suite and `bin/test-fixups.sh`.

### Phase 3 — netlink/UAPI/YNL cutover

Register family `fdo`, install `fdo.yaml` and `linux/fdo/fdo.h`, and switch
all first-party clients. If old clients are supported, implement and test the
legacy family compatibility path described above. Keep wire numbers stable.

Gates:

- `ynl --family fdo` get-info, dump, engage, and disengage against a debug
  build;
- legacy-family tests if compatibility is shipped;
- source-level UAPI alias tests if the old header is shipped;
- helper, op-mode, IPFIX, and health-check integration tests;
- mixed kernel/userland test proving failure is loud rather than a false
  successful disengage.

### Phase 4 — FMan-facing identifier cleanup

Apply the separately replayed owner-name change only after Phases 1–3 are
stable. Do not change owner values, generated register layouts, or hardware
behavior.

Gates:

- `bin/test-fixups.sh`;
- full kernel replay and generated-source checks;
- `bin/kernel-roundtrip.sh verify`, or `export` followed by `verify` if the
  canonical tree changed;
- kernel build with no new warnings;
- FMan owner/flow deletion tests.

### Phase 5 — documentation, test, and naming cleanup

Migrate active document filenames, update links and current prose, finish
FDO test names and environment variables, and update workflow descriptions.
Leave NXP/Mono/historical/English exceptions intact.

### Phase 6 — release qualification and alias removal

Build both channels. Promote the same logical rename to `rolling` and
`trixie`; do not create feature branches. For `main`, use the normal
`rolling` merge/release flow.

After one declared compatibility window:

- remove the legacy generic-netlink family and autoload alias;
- remove old helper/environment aliases;
- remove old UAPI header aliases;
- remove compatibility tests and update the naming audit;
- migrate `ask-persistent-keys` only under its separate neutral-path plan if
  that was not already completed.

Do not leave compatibility code indefinitely merely to avoid a release note.

## Verification and release gates

The rename is complete only when all of these hold:

1. The naming audit has no unclassified FDO-owned `ask` or `ASK2` hit in
   tracked, non-historical files.
2. The built rootfs has only `fdo.ko` for this backend, no old FDO
   `ask-modules-*.deb`, no old FDO `ask.conf`, and no duplicate helpers or
   YNL specs.
3. `modinfo fdo`, module dependencies, signature, vermagic `-vyos`, and
   autoload configuration are correct.
4. `git apply --3way --check` passes for every affected VyOS patch, the diff
   was reviewed, and CI builds the `vyos-1x` package successfully.
5. `bin/test-fixups.sh`, full host tests, OOT/KUnit builds, and required
   replay/round-trip gates pass.
6. CI cache hit and cache miss paths both produce a coherent module/userland
   set.
7. A cold-booted DUT loads only `fdo`, answers on the `fdo` generic-netlink
   family, engages/disengages through the new helper, installs flows, and
   shows hardware HITs with no new kernel errors. Report the boot type and
   commands/output.
8. Rollback by booting the prior known-good image was tested. Rollback must
   not leave an `fdo` autoload or module behind in a way that lets the old
   image load it.
9. No FMan register, descriptor, key, MURAM, or owner-value change is hidden
   in the rename diff.

## Recommended order of commits

Keep the changes independently revertible:

1. naming contract and audits;
2. source/directory/internal-symbol rename;
3. module/Kconfig/package/hook/CI cutover;
4. helper and VyOS integration cutover;
5. UAPI/YNL family cutover;
6. FMan owner identifier cleanup;
7. active documentation/test filename migration;
8. compatibility removal after the transition release.

If any hardware result changes, stop the naming work and compare against the
pre-rename cold-boot baseline. That is a defect in the migration, not an
expected consequence of the new name.