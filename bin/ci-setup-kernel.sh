#!/bin/bash
# ci-setup-kernel.sh — Kernel config overrides and build-kernel.sh injection
# Called by: .github/workflows/auto-build.yml "Setup kernel config" step
# Expects: GITHUB_WORKSPACE set
#
# ASK2 (rewrite-in-progress): the legacy ASK_KERNEL_TAG env var and the
# ci-consume-ask-kernel.sh / ci-setup-kernel-ask.sh helpers were deleted on
# the ask20 branch along with the ASK 1.x SDK kernel stack. This script
# now runs unconditionally in the single-image build. The
# ASK_KERNEL_TAG guard below is dead code kept only as a safety belt in
# case some external caller still injects the variable.
set -ex -o pipefail
cd "${GITHUB_WORKSPACE:-.}"

if [ -n "${ASK_KERNEL_TAG:-}" ]; then
    echo "### ASK kernel in effect ($ASK_KERNEL_TAG) — skipping kernel defconfig/patches/injection"
    exit 0
fi

### LS1046A kernel config (DPAA1/FMan networking, eMMC, serial, MTD/SPI for FMan firmware)
DEFCONFIG=vyos-build/scripts/package-build/linux-kernel/config/arm64/vyos_defconfig

# Remove upstream explicit disables that conflict with our overrides.
# kconfig defconfig processing doesn't reliably let later entries win
# when an earlier "# CONFIG_X is not set" is present.  Removing conflicting
# lines before appending ensures our values stick after make vyos_defconfig.
sed -i '/CONFIG_DEVTMPFS_MOUNT/d'          "$DEFCONFIG"
sed -i '/CONFIG_CPU_FREQ_DEFAULT_GOV/d'     "$DEFCONFIG"
sed -i '/CONFIG_DEBUG_PREEMPT/d'            "$DEFCONFIG"
sed -i '/CONFIG_THERMAL_GOV_FAIR_SHARE/d'   "$DEFCONFIG"
sed -i '/CONFIG_THERMAL_GOV_BANG_BANG/d'     "$DEFCONFIG"
sed -i '/CONFIG_CPU_IDLE_GOV_LADDER/d'       "$DEFCONFIG"
sed -i '/CONFIG_STRICT_DEVMEM/d'            "$DEFCONFIG"
sed -i '/CONFIG_IO_STRICT_DEVMEM/d'         "$DEFCONFIG"
sed -i '/CONFIG_CMA/d'                      "$DEFCONFIG"
sed -i '/CONFIG_DMA_CMA/d'                  "$DEFCONFIG"

# Append all LS1046A kernel config fragments from the
# canonical location kernel/common/kernel-config/. Files are numbered
# (00-board.config .. 08-dpaa1.config) so a plain glob expansion sorts
# alphabetically into the intended load order. kernel/fdo/kernel-config/
# holds one opt-in kunit fragment (90-kunit.config), merged ONLY for
# KUnit debug builds (workflow input kunit=true -> KUNIT env): production
# builds never apply it. FDO (per specs/fdo-architecture-spec.md) does not
# currently add any FDO-specific kernel-config fragments beyond that; if
# it grows them they would live under kernel/fdo/kernel-config/ and need
# explicit wiring at that point.
#
# History: prior to Phase 1c of the repo-layout refactor (2026-05-11)
# these fragments were duplicated under data/kernel-config/ls1046a-*.config
# (long-prefix names, byte-identical to the numbered copies). data/ was
# the LIVE source then because this loop read from it; kernel/common/
# was unwired dead code. Phase 1c deleted the data/ duplicates and
# rewired this loop to the kernel/common/ canonical location, also
# moving the previously-orphan ls1046a-dpaa1.config in as 08-dpaa1.config.
# NOTE: DPDK PMD support has been removed (RC#31 — bus-level init kills kernel interfaces).
for frag in kernel/common/kernel-config/*.config; do
  echo "### Appending kernel config fragment: $(basename "$frag")"
  cat "$frag" >> "$DEFCONFIG"
done

# KUnit debug build (opt-in via the self-hosted-build.yml `kunit` input,
# forwarded as the KUNIT env): merge the ask KUnit fragment into the
# defconfig. The injected post-defconfig block below force-sets the same
# symbols with scripts/config AFTER merge_config.sh so VyOS snippets
# cannot silently drop them. Production builds skip both and stay
# byte-identical.
if [ "${KUNIT:-false}" = "true" ]; then
  for frag in kernel/fdo/kernel-config/*.config; do
    echo "### KUnit build: appending kernel config fragment: $(basename "$frag")"
    cat "$frag" >> "$DEFCONFIG"
  done
fi

# KASAN debug build (opt-in via the workflow `kasan` input -> KASAN env):
# merge the KASAN fragment; the post-defconfig block below force-sets the
# same symbols after merge_config.sh. Production builds skip both.
if [ "${KASAN:-false}" = "true" ]; then
  for frag in kernel/fdo/kasan-config/*.config; do
    echo "### KASAN build: appending kernel config fragment: $(basename "$frag")"
    cat "$frag" >> "$DEFCONFIG"
  done
fi

# Override the VyOS-merged net-sched fragment for NET_SCH_FQ.
# vyos-build/scripts/package-build/linux-kernel/config/13-net-sched.config
# is processed by merge_config.sh AFTER our defconfig, and it explicitly
# sets CONFIG_NET_SCH_FQ=m, overriding our ls1046a-network-perf.config =y.
# Result on hardware: kernel boots with sysctl -p applying
# net.core.default_qdisc=fq before sch_fq.ko is loaded, producing
#   "Error -ENOENT writing to proc file to set sysctl parameter
#    'net.core.default_qdisc=fq'"
# and the qdisc silently stays at pfifo_fast. The pinned ASK kernel
# (kernel-6.6.137-askN release tarball) also ships =y for the same reason.
NS_FRAG=vyos-build/scripts/package-build/linux-kernel/config/13-net-sched.config
if [ -f "$NS_FRAG" ]; then
    echo "### Forcing CONFIG_NET_SCH_FQ=y in $NS_FRAG (was =m → ENOENT at boot)"
    sed -i 's/^CONFIG_NET_SCH_FQ=m$/CONFIG_NET_SCH_FQ=y/' "$NS_FRAG"
fi

# Same trap for pstore: vyos-build's 00-filesystems.config is merged after our
# kernel/common/kernel-config/10-pstore-ramoops.config and disables
# PSTORE_RAM/CONSOLE/PMSG, so the DT ramoops region (0xb0000000, 1 MiB) was
# never used and a hang or panic left no record (found 2026-11-09, image 0346).
FS_FRAG=vyos-build/scripts/package-build/linux-kernel/config/00-filesystems.config
if [ -f "$FS_FRAG" ]; then
    n=$(grep -cE '^# CONFIG_PSTORE_(RAM|CONSOLE|PMSG|FTRACE) is not set$' "$FS_FRAG" || true)
    echo "### Enabling ramoops pstore in $FS_FRAG ($n lines)"
    sed -i -E 's/^# CONFIG_PSTORE_(RAM|CONSOLE|PMSG|FTRACE) is not set$/CONFIG_PSTORE_\1=y/' "$FS_FRAG"
    grep -qx 'CONFIG_PSTORE_FTRACE=y' "$FS_FRAG" || echo 'CONFIG_PSTORE_FTRACE=y' >> "$FS_FRAG"
    for o in RAM CONSOLE PMSG FTRACE; do
        grep -qx "CONFIG_PSTORE_$o=y" "$FS_FRAG" || { echo "::error::CONFIG_PSTORE_$o=y missing from $FS_FRAG"; exit 1; }
    done
fi

# WireGuard built in, and with it (by select) libchacha, libpoly1305 and
# libchacha20poly1305: module text runs from 4 KiB-page vmalloc space (the ASK
# vendor measured a module build ~6% slower on download, ASK 11324c2), and
# fastpath.c's one-NEON-section AEAD calls lib/crypto/arm64 routines that are
# global but not exported. vyos-build's 62-wireguard.config is merged after
# our fragments and sets =m.
WG_FRAG=vyos-build/scripts/package-build/linux-kernel/config/62-wireguard.config
if [ -f "$WG_FRAG" ]; then
    echo "### Building WireGuard in: CONFIG_WIREGUARD=y in $WG_FRAG"
    sed -i 's/^CONFIG_WIREGUARD=m$/CONFIG_WIREGUARD=y/' "$WG_FRAG"
    grep -qx 'CONFIG_WIREGUARD=y' "$WG_FRAG" || { echo "::error::CONFIG_WIREGUARD=y missing from $WG_FRAG"; exit 1; }
fi
# ... and conntrack with it: built-in code cannot reach a module, so fastpath.c's
# conntrack admission (IS_REACHABLE(CONFIG_NF_CONNTRACK)) compiled to a stub that
# refused every flow and the fast path never engaged (image 2026.11.10-2247).
# fastpath.c now #errors on that combination. VyOS loads conntrack every boot.
NF_FRAG=vyos-build/scripts/package-build/linux-kernel/config/20-netfilter.config
if [ -f "$NF_FRAG" ]; then
    echo "### Building conntrack in: CONFIG_NF_CONNTRACK=y in $NF_FRAG"
    sed -i 's/^CONFIG_NF_CONNTRACK=m$/CONFIG_NF_CONNTRACK=y/' "$NF_FRAG"
    grep -qx 'CONFIG_NF_CONNTRACK=y' "$NF_FRAG" || { echo "::error::CONFIG_NF_CONNTRACK=y missing from $NF_FRAG"; exit 1; }
fi

### Kernel patches (INA234 hwmon, SFP rollball PHY)
KERNEL_BUILD=vyos-build/scripts/package-build/linux-kernel
KERNEL_PATCHES="$KERNEL_BUILD/patches/kernel"
mkdir -p "$KERNEL_PATCHES"

# 4002-hwmon-ina2xx-add-INA234-support.patch was authored against the
# kernel 6.6 ina2xx driver structure ("for the kernel 6.6 ina2xx driver
# structure (older driver lacks ina260/sy24655)" — patch header). On
# kernel 6.7+ the upstream `ina2xx` driver was refactored to add
# ina260/sy24655 entries (and INA234 itself landed upstream around
# 6.10), and the patch's hunks no longer match. Resolve which kernel
# series we are targeting via the same logic bin/common.sh uses, and
# only stage this patch for the 6.6 series.
KSERIES_FOR_PATCH=""
if [ -f vyos-build/data/defaults.toml ]; then
    KSERIES_FOR_PATCH=$(awk -F'"' '/^[[:space:]]*kernel_version[[:space:]]*=/{print $2}' \
        vyos-build/data/defaults.toml | awk -F. '{print $1"."$2}')
fi
if [ -z "$KSERIES_FOR_PATCH" ] && [ -f versions.lock ]; then
    KSERIES_FOR_PATCH=$(. versions.lock >/dev/null 2>&1; printf '%s' "$KERNEL_SERIES")
fi

# INA234 hwmon patch (formerly kernel/ask/patches/fixes/4002-*) was
# only meaningful on the kernel 6.6 line, since INA234 is upstream from
# kernel 6.10 onwards. The build tracks 6.18+, so the patch
# is unnecessary. FDO tracks the same 6.18+
# kernel per specs/fdo-architecture-spec.md — no
# special handling needed here.

# Shared LS1046A board patches now live under kernel/common/patches/board/.
# Source of truth: kernel/common/patches/board/{101,4007,4009}.patch.
# These cover SFP rollball PHY EINVAL fallback (101 = former 4003), the
# LS1046A xhci/dwc3 quirks (4007) and the OEM SFP-10G-T quirk
# (4009). All are byte-identical to the formerly-duplicated copies under
# data/kernel-patches/ which were removed in the legacy-path tidy.
BOARD_PATCH_DIR=kernel/common/patches/board
[ -d "$BOARD_PATCH_DIR" ] || { echo "ERROR: $BOARD_PATCH_DIR missing"; exit 1; }

# Clean stale patches left by prior CI runs on the same self-hosted runner.
# Failure mode (observed 2026-05-11): a prior ASK-flavor build on the same
# runner workspace left 003-ask-kernel-hooks, 4002-hwmon-ina2xx,
# 4003-sfp-rollball-phylink-einval-fallback (legacy name of current 101) and
# 4004-swphy-support-10g-fixed-link-speed in $KERNEL_PATCHES. They were then
# applied alphabetically alongside the current patches by
# build-kernel.sh's `for patch in ...; patch -p1` loop, which does NOT check
# exit codes. Legacy 4003 and current 101 both touch sfp.c near line 2667;
# the second-applied silently fails, corrupts subsequent line anchors, and
# 4009-sfp-oem-rollball-quirk's @@ -579 hunk silently misses its target.
# Net result: vmlinuz shipped without the OEM/SFP-10G-T quirk entry → SFP-10G-T
# copper modules fail with "no common interface modes" on FMan memac.
# Fix: nuke everything except vyos-build's own upstream 0001-/0003- patches
# before copying ours in.
echo "### Cleaning stale patches in $KERNEL_PATCHES (preserving 0001-*, 0003-*)"
find "$KERNEL_PATCHES" -maxdepth 1 -type f -name '*.patch' \
  ! -name '0001-*' ! -name '0003-*' -print -delete

echo "### Staging LS1046A board patches from $BOARD_PATCH_DIR (series file)"
_count=0
_series="$BOARD_PATCH_DIR/series"
if [ ! -r "$_series" ]; then
    echo "ERROR: patch series file not found: $_series"
    exit 1
fi
while IFS= read -r _p; do
    case "$_p" in
        ""|\#*) continue ;;
    esac
    _src="$BOARD_PATCH_DIR/$_p"
    if [ -f "$_src" ]; then
        cp "$_src" "$KERNEL_PATCHES/"
        _count=$((_count + 1))
    else
        echo "WARNING: patch listed in series but file missing: $_p"
    fi
done < "$_series"
echo "### Staged $_count LS1046A board patches"
unset _count _series _src _p

# patch-series-cleanup (2026-09-11): stage the plain new-file source tree
# alongside the patches. A "new file mode" patch hunk IS the file's content
# with no upstream original to diff against, so tracking these files
# directly (kernel/common/files/, mirroring the real kernel tree paths)
# carries none of the diff-drift risk a patch does. Copied into the kernel
# tree by the injected REPLACEMENT block below, before the (now smaller)
# patch loop runs, so any remaining patch hunk that references these files
# (a Makefile/Kconfig registration) applies against an already-populated
# tree. See data/vyos-1x-files/ for the same mechanism on the vyos-1x side.
echo "### Staging LS1046A new-file source tree (kernel/common/files)"
# build-kernel.sh sets PATCH_DIR=${CWD}/patches/kernel and runs with
# CWD=$KERNEL_BUILD, so the REPLACEMENT block's "${PATCH_DIR}/../files"
# resolves to $KERNEL_BUILD/patches/files -- NOT $KERNEL_BUILD/files.
# Staging one directory too shallow left that check silently false and
# the new-file copy never ran (CI run 34551992852: af_xdp_pool_main.c
# "does not exist in index" on patch 0095, which only modifies a file
# that 0073's split expected this step to have created).
rm -rf "$KERNEL_PATCHES/../files"
if [ -d kernel/common/files ]; then
    cp -a kernel/common/files "$KERNEL_PATCHES/../files"
fi

# ── Staging-completeness guard
# 0078 (dpaa MODULE_SOFTDEP on af_xdp_pool) intentionally NOT staged:
# under CONFIG_FSL_DPAA_ETH=y and CONFIG_DPAA_AF_XDP_POOL=y the softdep
# is unreachable (modprobe never loads either of them). Autoload is
# guaranteed by the =y flip in kernel/common/kernel-config/08-dpaa1.config
# instead — af_xdp_pool_init() runs at late_initcall before
# dpaa_eth_probe()'s register_netdev().
# M3-3 step 1: bind a real NAPI to qmap[].napi at xsk_pool_attach time
# (BSP cpu 0's per-CPU NAPI portal) and stop xsk_set_rx_need_wakeup being
# a stub. First reviewable slice of Phase 3 per spec sec 5.2 final paragraph
# + sec 5.4 RX path step 5. No throughput change yet — control-plane
# wiring; ZC RX/TX datapath lands in 0081+.
# M3-3 step 2a: distribute qband NAPI across online CPUs.  Promotes
# the cpu=0 stopgap from 0080 to (queue_id % num_online_cpus()) so
# four-qband bindings fan out across all four LS1046A A72 cores
# instead of piling onto cpu 0's QMan SWP.  Still no dedicated BMan
# channels (step 2b) and no cluster-aware refinement (step 2c).
# Spec sec 5.2 "Queue mapping correctness" items 3-5.
# M3-3 step 2b: observability for step 2a's pointer wiring. Adds the
# /sys/kernel/debug/af_xdp_pool/qmap node so priv->qmap[].napi/.cpu can
# be verified per-netdev without kgdb or a crash dump. Pure observability —
# zero datapath change, zero new core-driver exports. Spec sec 5.2.
# M3-3 step 3: real dpaa_fq_to_qband() + xsk_rx_branch counter +
# observational RX hot-path eligibility probe. Strictly diagnostic --
# no datapath change. ZC redirect lands in 0084+. Spec sec 6.1.2.
# M3-3 step 4: NAPI-hooked BMan refill from the XSK fill ring + new
# xsk_bman_refill_batches counter. Folded into the existing rcu_read_lock()
# block in dpaa_eth_poll() right after xsk_set_rx_need_wakeup. With no XSK
# pool bound the new ops->napi_refill callback walks zero
# bound qbands and returns; no datapath cost. Spec sec 6.1.3.
# M3-3 step 5: TX ZC submission + xsk_tx_inflight backpressure + TxConf
# round-trip closure. Three new flavor ops (napi_tx_zc, xsk_set_tx_need_wakeup,
# tx_conf_zc) wired into dpaa_eth_poll() tail (same RCU section as 0084) and
# dpaa_tx_conf() head. Two new ethtool counters (xsk_tx_zc_submit,
# xsk_tx_conf_zc). With no XSK pool bound all three ops
# walk zero bound qbands and the tx_conf_zc claim probe returns false on
# bpid mismatch -- skb fast path unchanged. ≥ 7 Gbps acceptance gate on
# VPP dataplane. Spec sec 6.1.4.
# M3-3b: FMan PCD capability detection + CC-steering stub API. Adds
# CONFIG_DPAA_HW_CC_STEERING (default y), priv->fman_caps snapshot via
# dpaa_fman_get_caps() at probe, one-shot KERN_INFO log, hw_offload_unavailable
# ethtool counter, and the four fman_cc_tree_*() stubs returning -ENOTSUPP.
# Observability-only -- mainline ucode 106 silicon shows caps=0x00 and every
# productive call short-circuits. dpaa_fman_caps.force= module parameter
# lets developers simulate ucode 210 for unit testing downstream consumers
# (af_xdp_pool qband-select, FDO flowtable bridge, vyos-1x classify CLI).
# Spec sec 3.5 + sec 5.4.
# M3-3 step 6 blocker A residual: DMA device mismatch between the XSK
# pool map (was: parent MAC device, 32-bit mask) and the BMan FBPR
# validation domain (FMan RX port device, 40-bit mask). Switches
# xsk_pool_dma_map() to priv->rx_dma_dev, the same device mainline uses
# for dpaa_bp_add_8_bufs(). The two earlier blocker-A hot-fixes
# (0086 chunked release-by-8, 0087 pre-zero bmbs[i].data) were absorbed
# into 0084 v3 directly -- the patch stack is now stand-alone. Spec
# sec 6.1.5 / 6.1.6.
# M3-3b productive: replace the dpaa_fman_caps.force= stub body of
# dpaa_fman_get_caps() with a real DT walk of the FMan firmware blob
# (/proc/device-tree/soc/fman@1a00000/fman-firmware/fsl,firmware,
# struct qe_firmware id field at bytes 8..69). Parses the "Microcode
# version <maj>.<min>.<rev> ..." string and lights up
# FMAN_CAP_CC_EXACT_MATCH | FMAN_CAP_HM_NODES | FMAN_CAP_POLICER_TRTCM
# | FMAN_CAP_PARSER_SOFTSEQ when major >= 210 (verified on LS1046A board
# DK 2026-05-28: u-boot loads 210.10.1 from SPI mtd4). HC_DISPATCH stays
# off per PR13 finding -- the stock 210.10.1 QEF blob does not implement
# the HC doorbell. force= still wins as operator override. Caps are
# cached after first DT probe so subsequent dpaa_eth_probe() calls (5x
# on this board) don't re-walk. Spec sec 3.5.
# M3-3c: HM (Header Manipulation) stub API. Mirrors the 0086 cadence
# exactly -- fman_hm_node_install/destroy stubs return -ENOTSUPP,
# fman_hm_caps_supported() wraps (caps & FMAN_CAP_HM_NODES). Adds
# CONFIG_DPAA_HW_HM_OFFLOAD (default y, depends on DPAA_HW_CC_STEERING)
# and struct fman_hm_spec opaque type. Productive impl lands in a
# follow-up patch; API is fixed now so downstream consumers (af_xdp_pool
# egress rewrite, vyos-1x NAT offload CLI, FDO flowtable bridge) can
# wire calls today and gracefully degrade on ucode <210 silicon. Spec
# sec 5.5.
# M3-3d: Policer (srTCM/trTCM) stub API. Mirrors the 0090 cadence exactly --
# fman_policer_install returns -ENOTSUPP, fman_policer_destroy is an
# idempotent void no-op, fman_policer_caps_supported() wraps
# (caps & FMAN_CAP_POLICER_TRTCM). Adds CONFIG_DPAA_HW_POLICER_OFFLOAD
# (default y, depends on DPAA_HW_CC_STEERING) and opaque struct
# fman_policer_profile. Productive impl lands in a follow-up patch; API is
# fixed now so downstream consumers (vyos-1x firewall limit offload CLI,
# VPP per-qband rate-limit, FDO nft limit offload backend) can wire calls
# today and gracefully degrade on ucode <210 silicon. Spec sec 5.6.
# M3-3b productive struct contract: replaces the opaque {u32 reserved;}
# placeholders for struct fman_cc_key / fman_cc_static_tree (from 0086)
# with the real 5-tuple key + static-tree layout per spec sec 5.4. The
# four fman_cc_tree_* entry points stay -ENOTSUPP stubs; only the API
# struct shape becomes productive so downstream consumers (af_xdp_pool
# qband-select, vyos-1x classify CLI, FDO flowtable bridge) can build
# real specs. The silicon AD/group-table CONT_LOOKUP encoding lands in a
# follow-up. Applies on the final post-0091 dpaa_fman_caps.h. Spec sec 5.4.
# M3-3c productive struct contract: replaces the opaque struct
# fman_hm_spec {u32 reserved;} placeholder (from 0090) with the real
# ordered-op-list layout (enum fman_hm_op_type + VLAN/MPLS op params +
# ops[8]) per spec sec 5.5. fman_hm_* entry points stay -ENOTSUPP stubs.
# Must apply AFTER 0086b (both edit dpaa_fman_caps.h). Spec sec 5.5.
# M3-3d productive struct contract: replaces the opaque struct
# fman_policer_profile {u32 reserved;} placeholder (from 0091) with the
# real srTCM/trTCM metering layout (enum fman_policer_mode +
# enum fman_policer_color_mode + cir/cbs/pir/pbs) per spec sec 5.6.
# fman_policer_* entry points stay -ENOTSUPP stubs; only the API struct
# shape becomes productive so consumers (vyos-1x firewall limit offload,
# VPP per-qband rate-limit, FDO nft limit offload) can build real
# profiles. The FMan exp/mant rate-field + MURAM record encoding (RM
# 8.7.6) lands in a follow-up. Must apply AFTER 0090a (both edit
# dpaa_fman_caps.h). Spec sec 5.6.
# FMan PCD (Parse/Classify/Distribute) orchestration subsystem — COMMON
# Forward-port of the ask20 0004 skeleton re-anchored to
# 6.18.31: new files fman_pcd.c / fman_pcd_internal.h /
# include/linux/fsl/fman_pcd.h, the fman_get_muram/pcd/dev/id accessors,
# struct fman.pcd member, and fman_pcd_init/release wired into fman_probe
# via devm_add_action_or_reset. FSL_FMAN_PCD defaults y so it is built-in
# for default/vpp/ask alike. Purely additive (new TUs + additive fman.c/.h
# hunks) — independent of the 0086/0090/0091 dpaa_fman_caps.h stub chain,
# applies last among board patches by sort order. Unblocks M3-3b/c/d:
# the per-engine CC/HM/Policer bodies (follow-up patches) reach the FMan
# MURAM/registers through this subsystem instead of -ENOTSUPP. The
# FDO-only fman_host_cmd.c microcode-doorbell transport is intentionally
# NOT forward-ported. Spec sec 5.4/5.5/5.6.
# 0097 (PR2): FMan PCD KeyGen exact-match scheme API. Builds on 0092 —
# promotes struct keygen_scheme / struct fman_keygen to a new module-internal
# fman_keygen_internal.h and exports the two existing keygen_scheme_setup /
# keygen_bind_port_to_schemes helpers, then adds fman_pcd_kg.c + the public
# fman_pcd_kg_* KG surface (scheme_create/bind_port/attach_cc/scheme_destroy).
# IPv4 5-tuple match-vector via KGSE_MV (RM 8.7.4); attach_cc stays -EOPNOTSUPP
# until the CC tree subsystem lands. Common (built-in via FSL_FMAN_PCD) for
# default/vpp/ask alike. Numbered 0097 (not 0093) to avoid colliding with the
# pre-existing 0093-dpaa1-true-zc-rx-eligibility-probe.patch; 0097 sorts after
# 0092 (PCD skeleton) AND after the unrelated 0093-0096 true-ZC patches (which
# do not touch Makefile/fman_pcd.h/fman_keygen.c), so the KeyGen delta still
# applies on top of the 0092 PCD skeleton. Spec sec 5.4/5.5/5.6.
# 0098 (PR3): FMan CC static-tree install (productive, M3-3b). Builds on
# 0092 (PCD subsystem) + 0097 (KeyGen) — adds the new fman_pcd_cc.c
# silicon-programming TU (struct fman_pcd_cc_tree + fman_pcd_cc_static_install/
# _destroy, MURAM match-key + AD tables + CONT_LOOKUP group-table[0] per
# LS1046A RM 8.7.4.1), publishes the neutral struct fman_pcd_cc_hw_{key,spec}
# in the public include/linux/fsl/fman_pcd.h, and makes the dpaa-side
# fman_cc_tree_install()/destroy() productive (gate on FMAN_CAP_CC_EXACT_MATCH,
# host->BE translate, delegate via fman_get_pcd()). add_key/remove_key stay
# -ENOTSUPP (HC-dispatch gated; board caps=0x17, HC bit clear). Common
# (built-in via FSL_FMAN_PCD) for default/vpp/ask alike. Sorts after 0097 so
# the Makefile/fman_pcd.h deltas apply on top of the KeyGen base. Spec sec 5.4.
# 0101 (M3-3c bridge): wire NETIF_F_HW_VLAN_CTAG_RX -> fman_hm_node_install via
# a new dpaa_set_features() .ndo_set_features handler in dpaa_eth.c, so the
# dormant HM install body (0099) is reachable from userspace (ethtool -K /
# the vyos-1x 'set interfaces ethernet ethX hw-offload vlan-strip' CLI).
# Depends on 0099 (fman_hm_node_install productive) + 0090a (struct fman_hm_spec)
# + 0086a (fman_hm_caps_supported), so it MUST sort after 0100. Common
# (built-in) for default/vpp/ask. Spec sec 5.5.
# 0102: dormant exported fman_port_set_rx_bpool() reprogram primitive
# (M3-3 step 7 sub-increment 4, WRITE mechanism, no caller). Edits
# fman_port.c/.h only; independent of the 0092-0100 PCD stack. Spec sec 6.1.7.
# 0102b: one-shot dev_info FMBM_EBMPI register readback at reprogram time
# (GAP-1 evidence that the 0102 BPID re-commit reached silicon). Diagnostic
# only; stacks on 0102. Spec sec 6.1.17 / plans/ZC-RX-SCOPE.md GAP 1.
# 0103a: dormant true-ZC RX Recover sw-ring reverse-map (M3-3 step 7
# sub-increment 4a, infrastructure only, NO datapath consumer). Adds the
# per-qband chunk-DMA -> xdp_buff reverse map + record/lookup helpers that
# 0103b needs (kernel 6.18.31 has no xsk_buff_recv() retrieve-by-dma
# primitive). Self-tested at attach; byte-identical datapath to 0102.
# Spec sec 6.1.15 (corrected) / 6.1.16 (API gap).
# 0103b: PRODUCTIVE true-ZC RX -- the INSEPARABLE reprogram-WRITE +
# Recover-redirect pair (M3-3 step 7 sub-increment 4b). Fires the FMan
# RX-port BPID swap (fman_port_set_rx_bpool, 0102) at attach AND wires the
# rx_hook (rx_default_dqrr dispatch) that Recovers the xdp_buff from the bare
# chunk DMA cookie via the 0103a reverse map and xdp_do_redirect()s it into
# the XSKMAP (xsk_zc_rx_redirect, 22nd xsk_* counter). Both halves MUST land
# together (firing either alone -> sec 6.1.8 crash class). Byte-identical on
# default/vpp (only reached on XDP_ZEROCOPY bind). Spec sec 6.1.16.
# 0103c: true-ZC RX stage-3 -- sub-increment-4 reorder + IPI wakeup +
# unconditional NAPI refill + pre-arm RX NEED_WAKEUP + BPID restore on
# detach. Makes the productive xsk_zc_rx_redirect oracle (0103b) actually
# reachable under load. Edits af_xdp_pool_main.c (+ dpaa_eth) on top of
# 0103b; sorts after 0103b, before 0104. Spec sec 6.1.17.
# 0103e: bpf_net_ctx NULL-deref fix in af_xdp_pool_rx_hook (the rx_hook
# runs outside the NAPI bpf_net_ctx the redirect path assumes). Stacks on
# 0103c. Spec sec 6.1.17.
# 0103f: dispatch the qmgmt_ops->rx_hook BEFORE the dpaa_bpid2pool() NULL
# guard in rx_default_dqrr. Without this, FDs carrying the XSK bpid resolve
# to no kernel pool and are consumed/dropped at ~2855 before the 0103b hook
# at ~2901 ever sees them -> xsk_zc_rx_redirect stuck at 0. Stacks on 0103e.
# 0103g: register per-band MEM_TYPE_XSK_BUFF_POOL xdp_rxq_info at ZC attach
# + xsk_pool_set_rxq_info; fixes the NULL xdp->rxq Oops in __xsk_map_redirect
# on the first Recovered frame (HW serial capture 2026-06-09). Stacks on 0103f.
# 0104: PRODUCTIVE M3-3d policer consumer -- .ndo_setup_tc TC_SETUP_BLOCK
# handler mapping a single ingress `tc filter matchall action police` onto
# fman_policer_install() slot 0 (board 0100). Fail-soft -EOPNOTSUPP when
# !fman_policer_caps_supported(). Edits dpaa_eth.c/.h only; sorts after
# 0103e, before 101-sfp. This is the kernel backend for the vyos-1x-025
# `set interfaces ethernet ethX ingress-policer` CLI. Spec sec 5.6.
# 0104a: advertise NETIF_F_HW_TC in dpaa_netdev_init() so tc_can_offload() is
# true and the tc core actually routes an ingress `matchall action police`
# filter to 0104's TC_SETUP_BLOCK handler. Without it the netdev shows
# `hw-tc-offload: off [fixed]`, skip_sw filters are rejected and non-skip_sw
# filters install software-only (not_in_hw) -- the handler never runs. Gated
# on fman_policer_caps_supported() (decl from 0091), mirrors the HM /
# NETIF_F_HW_VLAN_CTAG_RX block 0101 adds just above. Touches only
# dpaa_netdev_init() (no overlap with 0104's hunks); sorts after 0104, before
# 101-sfp. Spec sec 5.6.
# 0104b: M3-3e CEETM scaffold -- pins the QMan egress-shaper stub API
# (dpaa_ceetm_qdisc_install / dpaa_ceetm_qdisc_destroy / dpaa_ceetm_supported)
# + CONFIG_DPAA_HW_CEETM in dpaa_fman_caps.{c,h} + Kconfig. supported() returns
# false and install() returns -ENOTSUPP until the productive QMan CEETM core
# forward-port lands; fixes the VyOS CLI contract now. Touches only the tails
# of caps.{c,h}/Kconfig (no overlap with 0104/0104a); sorts after 0104a, before
# 101-sfp. Spec sec 5.7.
# 0105: dormant exported fman_port_set_cc_base() RX coarse-classification
# base primitive (M3-3b keystone, WRITE mechanism, no caller). Programs the
# BMI fmbm_rccb register -- the RAW MURAM offset of the 0098 CC tree root
# (NO >>4) -- which mainline NEVER writes, the single missing port->CC link
# that left M2/M3 static CC steering non-productive. The Parser->KeyGen half
# is already wired by fman_port_use_kg_hash(). Edits fman_port.c/.h only;
# independent of the 0092-0104b PCD stack (cross-module EXPORT consumed by
# the future productive caller). Sorts after 0104b, before 101-sfp. Spec
# sec 13.
# 0106: M3-3b productive CC steering wiring -- the HW-proven KGSE_CCBS graft
# (silicon captures 2026-05-23/25: NIA stays BMI direct-enqueue 0x80500002,
# a non-zero KGSE_CCBS = CC root group-table MURAM offset dispatches the CC
# walk implicitly; the NIA-flip-to-FM_CTL alternative was DISPROVEN on HW).
# Makes fman_pcd_kg_attach_cc() productive, adds the port-level graft pair
# fman_pcd_kg_port_attach_cc()/detach_cc() (mirror of the BUG 3 policer
# steering fix), and completes fman_cc_tree_install()/destroy() in
# dpaa_fman_caps.c (install -> get_base -> graft; destroy detaches first).
# Sorts after 0105, before 101-sfp. Spec sec 5.4 (M3-3b).
# 0107: debugfs CC steering test harness -- /sys/kernel/debug/fman_pcd/<N>/
# cc_test drives the EXACT 0106 productive sequence (static_install ->
# get_base -> kg_port_attach_cc; clear = detach_cc -> static_destroy) so the
# M3-3b acceptance gate can be exercised on the DUT before a real consumer
# (vyos-1x classify CLI) lands. New TU fman_pcd_cc_test.c in
# fsl_dpaa_fman.ko + intra-module fman_pcd_cc_seq_dump() helper; 0600
# root-only node, zero datapath cost, no new EXPORT_SYMBOLs. Sorts after
# 0106, before 101-sfp. Spec sec 5.4 (M3-3b DUT validation).
# 0108: M3-3b close-out -- per-key FQ enqueue-AD + silicon-truth CC key
# layout. Replaces 0098's soft leaf-AD encoding (qband<<16|hm<<8|type,
# graceful fall-through) with the ask20-HW-PROVEN RM 8.7.4.3 hardware
# enqueue-AD (fqid@0x0, RESULT_CF[|NADEN]@0x8, HMTD@0xc; PR14z20/z22: 24M+
# frames silicon-forwarded) whenever a key carries a non-zero target_fqid,
# and fixes cc_pack_key() to the KG-emitted composite the CC walker
# actually compares under the 0106 KGSE_CCBS graft
# ([SIP|DIP|SPI=0|SPORT|DPORT], PR14z14 silicon truth). Adds
# target_fqid/miss_fqid plumbing through fman_cc_key/fman_cc_static_tree
# and extends the 0107 cc_test harness with an optional [fqid-hex] arg.
# fqid 0 keeps the DUT-validated fall-through byte-identical. Sorts after
# 0107, before 101-sfp. Spec sec 5.4 (M3-3b).
# 0109: M3-3b production consumer -- ethtool ntuple (rxnfc) -> FMan CC
# static-tree bridge in dpaa_ethtool.c. ETHTOOL_SRXCLSRLINS/DEL rules
# rebuild the port's CC tree via fman_cc_tree_destroy()+install() (the
# 0106 graft sequence); action <queue> = Nth RX PCD FQ, resolved FQID
# carried in target_fqid so the 0108 hardware enqueue-AD steers on HIT.
# Driven by `ethtool -N`, whose config-mode consumer is vyos-1x-026
# ('set system offload classify'). Mirrors the 0104 policer pattern
# (userspace -> standard kernel tool -> driver bridge). Sorts after
# 0108, before 101-sfp. Spec sec 5.4 (M3-3b production consumer).
# 0110: true-ZC RX NAPI-only hook dispatch + xdp_do_flush (supersedes the
# never-shipped 0103h). Fixes TWO coupled defects in the 0103e/0103f hook
# path: (1) missing xdp_do_flush() after XSKMAP redirect -- the local
# bpf_net_context was torn down without flushing so xskq_prod_submit()
# never ran (redirect>0 but probe rx_packets=0); (2) FATAL hard-IRQ panic
# in __xsk_map_flush -- 0103f dispatched the rx_hook BEFORE mainline's
# dpaa_eth_napi_schedule() deferral, so the hook + flush ran in portal_isr
# hard-IRQ context, corrupting the per-context xsk flush list across CPUs
# (dual-CPU Oops, HW 2026-06-10). Fix: defer to NAPI first when a hook is
# registered (qman_cb_dqrr_stop on hard IRQ; QMan re-delivers in NAPI),
# plus WARN_ON_ONCE(in_hardirq()) bail at hook entry. HW-validated
# 2026-06-10: functional PASS, SIGKILL-teardown stress PASS, 8-way flood
# survival PASS. Diff base is post-0109 (dpaa_eth.c overlaps 0104/0109),
# hence the 0110 number. Sorts after 0109, before 101-sfp. Spec sec 6.1.18.
# 0111: QMan CEETM hierarchical egress shaper core (M3-3e). Ports the NXP
# SDK CEETM API (qman_high.c 3283-5772 + qman_config.c CCSR) to mainline
# style: new drivers/soc/fsl/qbman/qman_ceetm.c (~1100 LOC, Kconfig
# FSL_QMAN_CEETM) with SP/LNI/channel/CQ/CCG/LFQ claim-release, CR/ER
# token-bucket shaper config (erratum A-010383 mps=60 honoured), CCG
# tail-drop, and qman_ceetm_create/destroy_fq in qman.c (ERN delivery via
# a reserved in-range dynamic FQID slot in fq_table -- CEETM LFQIDs
# 0xF00000+ would overflow it). CCSR side reads qman_clk from the DT
# clock-frequency property (U-Boot fixup provides 300 MHz on LS1046A) for
# prescaler math. v1 scope: strict-prio CQ0-7 only (no WBFS), no CSCN,
# DCP0/rev-3.2 only. Wire structs are explicit __beN -- BUILD_BUG_ON
# layout-asserted (cmd 63B / rsp 64B). Consumer lands in 0112. Sorts
# after 0110, before 101-sfp. Spec sec 5.7 (M3-3e).
# 0112: dpaa HTB-offload consumer of the 0111 CEETM core (M3-3e). New
# dpaa_ceetm.{c,h} (Kconfig DPAA_HW_CEETM, rewritten from the 0104b
# scaffold entry; stubs removed from dpaa_fman_caps.{c,h}). Modern
# TC_SETUP_QDISC_HTB offload (stock iproute2 `tc qdisc add ... htb
# offload`), NOT the legacy SDK ceetm qdisc: each HTB leaf class maps to
# its own CEETM channel (CR=rate, ER=ceil -- the 0111 rate API is
# channel-level) with one prio-0 CQ + 1MiB byte-mode CCG tail-drop +
# LFQ/FQ; one extra unshaped default channel carries ALL non-leaf
# traffic because sp_set_lni() stops conventional WQ dequeue on the
# port (skb + XDP TX both divert via dpaa_ceetm_egress_fq() inside
# dpaa_xmit; inactive cost = one predicted-not-taken load). Flat
# root->leaf only; LEAF_TO_INNER -> -EOPNOTSUPP. txqs: alloc grows to
# dpaa_max_num_txqs()+32, real_num grown per LEAF_ALLOC_QUEUE, restored
# on DESTROY. NB tc_htb_qopt_offload rate/ceil are BYTES/s (x8 applied).
# Sorts after 0111, before 101-sfp. Spec sec 5.7 (M3-3e consumer).
# DCSR error observability: read-only debugfs taps for the FMan common-block
# error/status registers (fpm/bmi/qmi/parser/kg/pol). fpm_err decodes the 50
# per-hwport status words incl. STALL — the M3-3b forensic view. Spec §5.8.
# True-ZC RX gate-counter realign: moves xsk_zc_eligible/xsk_zc_rx_recovered
# into af_xdp_pool_rx_hook() (the 0110 NAPI-only flush rework left the old
# probe site unreachable). Makes xsk-zc-check's verdict meaningful again.
# M3-3b wedge fix: SDK-convergent CC bring-up (root CONT_LOOKUP AD, RESULT
# leaf ADs, productive FMBM_RCCB bind + NIA_KG_CC_EN via fman_port_lookup_rx
# registry, KG NIA=FM_CTL|AC_CC with CCBS=grpBits). Spec §5.4, v5.19.
# M3-3b wedge fix iteration 3: CC result-AD NIA must exit via FM_CTL
# AC_NO_IPACC_PRE_BMI_ENQ_FRAME (0x28) on A006675/SW006 silicon — the 0115
# direct NIA_ENG_BMI|ENQ exit leaked one FMan task per CC-dispatched frame
# (MAC RDRP ate everything, no FPM stall, reboot-only). Also brings up the
# per-port FM_CTL ctrl-params page (FMBM_RGPR) the 0x28 ucode consumes.
# M3-3b ROOT-CAUSE fix (iter-25): mainline fman_init() clear_iram()s the
# U-Boot-uploaded FM_CTL microcode and never reloads it — IRAM all-0xFF,
# IREADY=0, so every CC dispatch (KG→FM_CTL|AC_CC) parks its FMan task and
# leaks BMI FIFO units (freeze @~46 frames). 0117 re-uploads the DTB QEF
# blob (proprietary 210.10.1, fman-firmware/fsl,firmware) into IRAM right
# after clear_iram, per SDK LoadFmanCtrlCode (fm.c:426-480). Spec §5.4.
# M3-3b iter-48 fix: revert 0115's KeyGen→CC dispatch encoding back to the
# HW-proven CCBS model (KGSE_MODE NIA = BMI direct-enqueue 0x80500002 +
# KGSE_CCBS = CC root group-table MURAM offset). 0115's AC_CC NIA-flip
# (0x80000006, ccbs=0) was DISPROVEN on hardware: with 0115's RCCB bind +
# 0116's SDK result-AD + 0117's 210.10.1 ucode all present it still stalls
# the FMan port on the first CC frame, whereas live-rewriting the scheme to
# CCBS cured the stall (no STL/60s, ping 5/5). Keeps the rest of 0115/0116/
# 0117 — only the 3 KeyGen/CC-scheme files revert. Spec §5.4.
# FDO M2 step 1: extend the HM op-set (0090a/0099) with 3 additive
# L3-forward primitives — RMV_ETHERNET, INSRT_GENERIC, IPV4_FORWARD —
# across all four HM layers. SDK-grounded encodings (NXP fm_manip): single
# generic HMAN_OC=0x35 HMTD, RMV=0x01000e00 / INSRT=0x02000e00+BE payload /
# IPV4=0x0c040001 (TTL+L4 checksum). No existing VLAN/MPLS op altered.
# FDO M2 step 2: dormant next-hop HM dedup refcount API
# (fman_hm_nexthop_get/put) caches+refcounts one shared HMTD per L3
# adjacency (egress_tx_fqid, src_mac, dst_mac) so MURAM scales
# O(next-hops) not O(flows). EXPORT_SYMBOL_GPL, dormant (fdo.ko consumes).
# FDO Gap-A: export two net_device -> hardware-id resolvers
# (dpaa_get_rx_fman_port / dpaa_get_tx_fqid) on the common dpaa_fman_caps.h
# substrate so the OOT fdo.ko PCD consumer can derive the fman_cc_tree_*
# port key and a CC target_fqid. EXPORT_SYMBOL_GPL, dormant (no in-tree
# caller). Bodies are the proven retired-ASK-tree 0031/0039 reparented.
# FDO Fork B M1 step 1: FE-object MURAM pool scaffold (arch/fman-fe-ehash.md
# §3 AllocFEObjs). Lazy + refcounted pool of 100×28 B FE records carved from
# FMan MURAM, driven by a new debugfs fman_pcd/<id>/fe_pool (0644) get/put
# node. fe_lock → pcd->lock order; a pristine S0 keeps the pool empty so
# engage→disengage nets zero gen_pool used (pcd-snapshot reversibility gate).
# Single-file fman_pcd.c, internal/static, no ABI export. Scaffold only —
# allocates+zeroes MURAM, does NOT program the FE records and does NOT flow
# traffic; the FE-VM core (FmPcdCcBuildFE/ContextByFE) lands later from lf-5.4.
# FDO Fork B M1 step 2: per-port FE support (arch/fman-fe-ehash.md §4
# FmPortSetFESupport/FmPortDeleteFESupport). Carves a per-port FE internal-
# buffer pool (total_tnums × 0x100 × 2, 256 B aligned) + a management free-list
# (5 + total_tnums bytes) from FMan MURAM, then writes the port's existing
# FM_CTL ctrl-params page +0x54 (mgmt index) / +0x58 (depletion count) — never
# allocating that page itself (it must pre-exist from a CC install, 0116) so the
# gate stays leak-clean. A faithful inverse (page→0, free mgmt, free pool, list
# del) makes engage→disengage net zero gen_pool used (pcd-snapshot gate). Adds
# fman_port_get_total_tnums() accessor (fman_port.c/.h). Driven by a new debugfs
# fman_pcd/<id>/fe_port (0644) "set <id>"/"del <id>" node. Allocate-only —
# ships DORMANT, does NOT flow classified traffic (needs §5 + FE-VM core).
# Sorts after 0122, before 101-sfp. Spec arch/fman-fe-ehash.md §4 (M1 Fork B).
# FDO Fork B M1 — FE virtual-machine core, increment 1 (arch/fman-fe-ehash.md
# §5 FE-VM). Transcribes the lf-5.4 SDK FmPcdCcBuildFE() descriptor encoder and
# the FM_PCD_Init() FE-singleton setup, adapted to mainline gen_pool MURAM (the
# SDK next-FE phys == the gen_pool offset fman_pcd_muram_alloc returns). Adds
# fman_pcd_fe_build() (big-endian MURAM image words via iowrite32be) plus the
# three core MUX/Transition/Exit singletons, programmed into pool slots from a
# new debugfs fman_pcd/<id>/fe_singletons (0644) "build"/"clear" node with a
# byte-level readback for oracle verification (§8.6 contract item 6). Ships
# DORMANT: programs FE descriptors but nothing dispatches into the FE machine
# until §5 ehash + the per-flow ENQ FE + AC_CC root-AD FE_ENTER wiring land.
# Forward (build) + inverse (clear) in this one patch; clear restores the exact
# pre-build pool state and pool_free drains the singletons, so pcd-snapshot
# gen_pool "used" returns to baseline (reversibility gate stays clean).
# FDO Fork B M1 — §5 ExternalHashTableSet (arch/fman-fe-ehash.md §5/§6). The
# vendor enhanced-ehash flow store — the only config proven to FLOW on 210.10.1
# (§8). Lazily reserves a per-PCD internal-buffer-management MURAM pool (32 KiB
# pool + 256 B global, 256-aligned, refcounted — the dominant pcd-snapshot
# reversibility signal) and per-table DDR bucket arrays (kzalloc, 16 B/bucket;
# buckets MUST stay in DDR — §6 327×-ENOMEM wall) plus an en_exthash_node DDR
# template (lf-5.4 native LE packing). New debugfs fman_pcd/<id>/fe_ehash (0644)
# "set <mask_hex> <keysize> <shift>" / "clear" with node-word readback. Bounds-
# checks MURAM before reserving (§8.6 item 2). Ships DORMANT: allocates + encodes
# only; nothing dispatches into the hash store until the fm_cc.c FE_ENTER wrapper
# + FE-VM core land. Forward (set) + inverse (clear/drain) in one patch; clear
# returns gen_pool "used" to baseline (reversibility gate stays clean).
# 0126 — convert fman_pcd_muram_alloc/_free into a gen_pool sub-allocator over
# the reserved 64 KiB MURAM partition (0092 reserved the arena but the wrappers
# re-called the GLOBAL fman_muram_alloc, competing for the ~21 KiB post-CAM/FIFO
# free tail while the reservation sat dead-weight → §5/0125 int-buf 33 KiB hit
# -ENOMEM on HW 2026-06-16). Seeds a gen_pool (min_alloc_order=8, 256 B granule)
# with [muram_offset,+64KiB); all PCD MURAM now sub-allocates from it, bounding
# PCD use to the reservation and unblocking the FE/ehash forward path. Substrate
# change — full S0↔S1 + fe_pool + fe_ehash forward regression gate required.
# 0127 — FE-VM core increment 2 (arch/fman-fe-ehash.md §5): the per-flow ENQ
# Flow-Entry (FmPcdCcBuildContextByFE — ENQ-type FE carrying the 24-bit target
# FQID in word1) and the AC_CC root action-descriptor FE_ENTER wiring
# (FillAdOfTypeContLookup external-hash branch — CONT_LOOKUP AD: ccAdBase
# 0x40800000, pcAndOffsets 0xf6, gmask = MURAM offset of the FE to enter).
# Together they give a classified frame a terminal BMI-FIFO disposition. New
# debugfs fman_pcd/<id>/fe_enq ("build <fqid_hex> [next_fe_off_hex]" / "clear")
# and fe_enter ("build [fe_off_hex]" / "clear"), each with byte-level readback.
# Ships DORMANT (programs descriptors only; nothing dispatches into the FE VM
# until the ehash bucket indexer lands). Forward+inverse in one patch; each
# inverse re-zeros + frees its MURAM so pcd-snapshot stays reversible.
# 0128: FE-VM core increment 3 — per-flow ehash insertion (arch/fman-fe-ehash.md
# §5). The SDK get_indexed_hash_bucket() CRC64 bucket indexer +
# ExternalHashTableAddKey() head-insert: CRC64 the key → byte-shift+mask to a
# bucket → allocate a 256-byte DDR flow record (en_ehash_entry) → write the
# header (flags + next_entry chain to the old bucket head), the key, and the
# next-FE pointer (the 0127 ENQ FE MURAM offset) → head-insert
# (bucket->h = swab64(phys(record))). Links a classified 5-tuple to its ENQ FE.
# New debugfs fman_pcd/<id>/fe_flow ("add <tbl_idx> <key_hex> [enq_fe_off_hex]" /
# "clear") with byte-level readback. Buckets+records live in DDR by design (§6
# anti-pattern: never fall the flow store to MURAM) so gen_pool "used" is
# UNCHANGED — reversibility = all records freed + every bucket head restored.
# Ships DORMANT; forward (add) + inverse (LIFO drain, byte-exact) in one patch.
# 0129: M1 coarse FDO offload engage/disengage mode-switch (fman_pcd.h export).
# Adds two EXPORT_SYMBOL_GPL entry points to fman_pcd.c + their prototypes to
# <linux/fsl/fman_pcd.h>: fman_pcd_offload_engage()/_disengage(struct fman *,
# u8 hw_port_id). They resolve the PCD internally (fman_get_pcd()) and wrap the
# EXACT HW-proven reversible sequence from the cc_test harness (0107) + 100x
# soak: install a benign single-key CC tree → get_base → KGSE_CCBS graft of the
# port's KeyGen scheme, with strict reverse teardown (detach FIRST, then
# destroy). The out-of-tree fdo.ko mirrors only these two prototypes (into
# fdo_fman_caps.h) and drives them via /sys/kernel/debug/fdo/offload. Ships
# DORMANT (nothing calls them until the debugfs trigger / M7 op-mode); M1
# carries no classification semantics. Forward + inverse in one patch.
# 0130: D9.1 (M2 activate) increment 1 — switch the dormant FE/ehash flow store
# (0125 ehash table + 0128 per-flow records) from kzalloc()+virt_to_phys() to
# dma_alloc_coherent(). The en_exthash_node table-base words and each bucket head
# must carry true bus addresses (not raw physical) before the FE VM is armed, since
# the armed VM DMA-reads the bucket array and walks the record chain through
# PAMU/SMMU (arch/fman-fe-ehash.md §8.6 item 6; 0125/0128 flagged this as the
# pre-arming prerequisite). struct fman_pcd_ehash_table gains table_dma + dev
# (fman_get_dev(pcd->fman), captured so per-flow record alloc/free reaches the same
# device); struct fman_pcd_ehash_flow gains record_dma. Records+buckets stay in DDR
# (§6 anti-pattern: never MURAM) so gen_pool "used" is UNCHANGED — reversibility is
# still all records dma_free'd + every bucket head restored byte-exactly. Ships
# DORMANT (no new dispatch); the 0128 on-board record layout is byte-identical.
# Forward (dma_alloc) + inverse (dma_free) in one patch.
# 0131: D9-A (M2 activate) increment 3 — the genuine 28-byte external-hash
# Flow-Entry object (SDK t_ExtHashFe) that the 0127 FE_ENTER root AD dispatches
# into. Binds the §5 DDR bucket array (0125/0130) to the FE VM and links HIT →
# MUX singleton / MISS → Exit singleton (0124). fman_pcd gains fe_hash_off;
# fman_pcd_fe_enter_build()'s default gmask now prefers the t_ExtHashFe once
# built (falls back to the MUX singleton, the 0127 default). New debugfs node
# fe_hashfe (build/clear) with a 7-word byte-level readback for the M0 oracle
# byte-diff (arch/fman-fe-ehash.md §8.6 item 6 — validate the dormant FE image
# while quiescent BEFORE arming, since the M3-3b stall latches ZERO fault).
# Ships DORMANT; forward+inverse in one patch; gen_pool "used" returns to the
# warm-S0' baseline on clear (pcd-snapshot reversibility gate stays clean).
# 0133: D9-B (M2 activate) — correct the fe_arm encoding from the 0132 KGSE_CCBS
# placebo (next_engine=2, mode 0x80500002, which NEVER dispatches the CC walk —
# frames bypass into RSS) to the REAL AC_CC encoding. Adds a next_engine==3 branch
# in keygen_scheme_setup that emits KGSE_MODE = FM_CTL|AC_CC (0x80000006) with
# KGSE_CCBS=0, re-adds the NIA_ENG_FM_CTL / NIA_FM_CTL_AC_CC defines 0118 dropped
# (used ONLY by the new branch; the ==2 CCBS graft, policer, M1-engage and RSS
# paths are byte-unchanged), and flips fman_pcd_kg_port_arm_fe() to next_engine=3 /
# cc_bits_sel=0. The FMBM_RCCB write (→ FE_ENTER root AD) is unchanged. disarm is
# unchanged (forces next_engine=0). Ships DORMANT: the encoding only takes effect
# on an explicit echo to the fman_pcd/<id>/fe_arm node. This is the make-or-break
# M2 dispatch experiment — the only encoding that genuinely enters the FE VM
# terminal disposition a bare exact-match leaf lacks (M3-3b iter-50 park).
# 0133: D9-B (M2 activate) — adds AC_CC keygen_scheme_setup branch (board 0133 v1); arm function now in 0132 v3
# 0135: FE-VM context builder — port of lf-5.4 LSDK FmPcdCcBuildContextByFE().
# Adds fman_pcd_fe_context_build() + struct fman_pcd_fe_context_params (the
# centralized per-FE context writer the SDK calls at 999-patch line 8954).
# Ships dormant (no callers yet — callers wire in a later patch to populate
# MUX/TRANSITION/ENQ/HM per-instance context after the FE descriptor build,
# matching the SDK two-step FmPcdCcBuildFE→FmPcdCcBuildContextByFE sequence).
# 0136: TX confirm bypass — fman_port_set_silicon_hit_release_mode().
# Flips the TX port BMI to release silicon-HIT FDs (FCO=0) directly to BMan
# without QMan TX-confirm enqueue.  Kernel TX (FCO=1) is unaffected.
# This eliminates the ~20% CPU softirq floor proved on hardware 2026-05-25.
# 0137: MANIP creation + chain API for L3 forwarding (fman_pcd_manip_create/_destroy/_chain_create/_chain_destroy/_hmtd_off).
# FDO M2.2: external flow-offload backend registration slot (single-slot
# RCU-protected dpaa_register/unregister_flow_offload_handler). 0145 is a
# board/common patch because the dpaa driver is always built-in.

# ── Staging-completeness guard ────────────────────────────────────────
# Every .patch file in kernel/common/patches/board/ must be listed in
# the series file. SKIPPED patches are marked with # SKIP in series.
# This catches orphaned patches with no series entry (the old guard
# caught forgotten cp lines — now the loop reads series directly so
# the failure mode is a patch file committed without a series entry).
# 2026-08-04: the WIP filenames that used to collide with the real, in-series
# 0127/0128/0129/0138 (an unreviewed MURAM segregated-fit allocator + Risk #13
# fix, never renumbered) have since moved to
# kernel/ask/patches/archive-2026-08-10-excluded-wip/ and no longer exist
# under board/, so this whitelist is pruned back to just the one patch that
# is still physically absent from board/ (0150, superseded by 0153).
# 2026-08-29: pruned the 4 stale WIP entries (patch review found they no
# longer exist under board/ — see plans/PATCH-FOLD-CAMPAIGN-PLAN.md §2).
BOARD_STAGE_SKIP="0150-fman-pcd-fe-engage-api.patch"
_missing=""
# Cross-check: every .patch in board/ must be in series or SKIP list
{
  # Extract patch basenames from series file (skip comments/blanks/SKIPs)
  awk '!/^#/ && !/^$/ && !/SKIP/ {print $1}' "$BOARD_PATCH_DIR/series"
  # Also accept the BOARD_STAGE_SKIP whitelist
  for _s in $BOARD_STAGE_SKIP; do echo "$_s"; done
} | sort -u > /tmp/_staged.$$
find "$BOARD_PATCH_DIR" -maxdepth 1 -name '*.patch' -printf '%f\n' | sort > /tmp/_on_disk.$$
_missing=$(comm -23 /tmp/_on_disk.$$ /tmp/_staged.$$ | tr '\n' ' ')
rm -f /tmp/_staged.$$ /tmp/_on_disk.$$
if [ -n "$_missing" ]; then
  echo "::error::board patches NOT in series file: $_missing"
  echo "::error::add to kernel/common/patches/board/series (or BOARD_STAGE_SKIP)"
  exit 1
fi
echo "### Board patch staging-completeness guard: OK"

# Stage critical kernel fix:
#   120-perf-libperf-asm-headers-srctree.patch — fixes arm64 perf build
#   failure ("No rule to make target ... tools/perf/libperf/arch/arm64/
#   include/generated/uapi/asm/unistd_64.h"). Required on kernel 6.18+.
#
# We DO NOT bulk-stage kernel/common/patches/{vyos,fixes}/ because:
#   - kernel/common/patches/vyos/{001,003}-* are byte-identical duplicates
#     of vyos-build's upstream `0001-*`/`0003-*` patches (which the
#     cleanup glob already preserves) and re-applying them fails.
#   - kernel/common/patches/fixes/095-leds-lp5812-register.patch wires
#     LP5812 Kconfig/Makefile via a unified diff, but the inject block
#     below already does the same thing via heredoc echoes — applying
#     both produces a conflict / duplicate hunks.
COMMON_FIXES_DIR=kernel/common/patches/fixes
PERF_HEADERS_PATCH="$COMMON_FIXES_DIR/120-perf-libperf-asm-headers-srctree.patch"
if [ -f "$PERF_HEADERS_PATCH" ]; then
    echo "### Staging $(basename "$PERF_HEADERS_PATCH") (arm64 perf build fix)"
    cp "$PERF_HEADERS_PATCH" "$KERNEL_PATCHES/"
else
    echo "WARNING: $PERF_HEADERS_PATCH missing — kernel arm64 perf build will fail"
fi

# Stage PR14o diagnostic patch:
#   130-nf-flow-offload-log-alloc-failure.patch — adds a
#   net_warn_ratelimited() to nf_flow_table_offload.c's
#   flow_offload_work_add() silent-return path so the operator can see
#   when nf_flow_offload_alloc() fails and HW offload is aborted before
#   reaching the driver's FLOW_CLS_REPLACE cb. Required to diagnose the
#   M2 acceptance gate failure (2026-05-17: BIND fires, REPLACE never
#   does).
NF_FLOW_LOG_PATCH="$COMMON_FIXES_DIR/130-nf-flow-offload-log-alloc-failure.patch"
if [ -f "$NF_FLOW_LOG_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_LOG_PATCH") (PR14o nf_flow_table_offload alloc-failure diagnostic)"
    cp "$NF_FLOW_LOG_PATCH" "$KERNEL_PATCHES/"
else
    echo "WARNING: $NF_FLOW_LOG_PATCH missing — PR14o REPLACE-delivery diagnostic disabled"
fi

# Stage SFP EEPROM checksum tolerance quirk:
#   135-sfp-tolerate-generic-oem-dac-bad-checksum.patch — generic no-name
#   "OEM" 10G passive DAC modules (vendor_pn "SFP-H10GB-CU1M") ship with a
#   permanently incorrect base structure checksum in their EEPROM. Mainline
#   sfp.c hard-fails module identification (-EINVAL) on checksum mismatch,
#   refusing to bring the link up. Confirmed on hardware: eth3's SFP+ cage
#   (sfp-xfi0) uses exactly this module, and the identification bytes
#   decode identically across repeated reads/rebinds/power-cycles — only
#   the checksum byte is wrong. NXP's vendor ASK1 kernel (6.12.49) already
#   tolerates this and brings the link up fine; without this patch, eth3
#   never links on the mainline-derived FDO/dpaa1 kernel.
SFP_CHECKSUM_PATCH="$COMMON_FIXES_DIR/135-sfp-tolerate-generic-oem-dac-bad-checksum.patch"
if [ -f "$SFP_CHECKSUM_PATCH" ]; then
    echo "### Staging $(basename "$SFP_CHECKSUM_PATCH") (eth3 SFP EEPROM checksum tolerance)"
    cp "$SFP_CHECKSUM_PATCH" "$KERNEL_PATCHES/"
else
    echo "WARNING: $SFP_CHECKSUM_PATCH missing — eth3 SFP link will fail to come up"
fi

# Stage F-266 tuple-reuse fix: delete the HW flow at FIN/RST and when a SYN
# reuses a CLOSING flow's tuple (stale FE record otherwise outlives gc by 1 s).
NF_FLOW_HWDEL_PATCH="$COMMON_FIXES_DIR/140-nf-flow-offload-hw-delete-on-fin-syn.patch"
if [ -f "$NF_FLOW_HWDEL_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_HWDEL_PATCH") (F-266 5-tuple reuse stale HW record)"
    cp "$NF_FLOW_HWDEL_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_HWDEL_PATCH missing"; exit 1
fi

# Final FLOW_CLS_STATS before the HW delete, so conntrack accounting (and any
# conntrack-based IPFIX export) keeps the tail of each offloaded flow.
# Applies after 140 (same file; staged patches apply in sort order).
NF_FLOW_FINALSTATS_PATCH="$COMMON_FIXES_DIR/145-nf-flow-offload-final-stats-on-delete.patch"
if [ -f "$NF_FLOW_FINALSTATS_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_FINALSTATS_PATCH") (final HW stats before delete)"
    cp "$NF_FLOW_FINALSTATS_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_FINALSTATS_PATCH missing"; exit 1
fi

# Owner-specific callback results: REPLACE -EINPROGRESS keeps a reused cookie
# hardware-live, a failed DESTROY is retried instead of declaring the flow
# dead, and table free quarantines still-live flows. Applies after 145.
NF_FLOW_OWNER_PATCH="$COMMON_FIXES_DIR/150-nf-flow-offload-owner-settled-delete.patch"
if [ -f "$NF_FLOW_OWNER_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_OWNER_PATCH") (owner-settled flowtable delete)"
    cp "$NF_FLOW_OWNER_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_OWNER_PATCH missing"; exit 1
fi

# Priority 1: retain dst_cache on XMIT_DIRECT for route/GC invalidation and add
# fenced NAT-preserving SW+HW flowtable revocation. Applies after 150.
NF_FLOW_REVOKE_PATCH="$COMMON_FIXES_DIR/155-nf-flow-offload-direct-dst-and-revoke.patch"
if [ -f "$NF_FLOW_REVOKE_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_REVOKE_PATCH") (XMIT_DIRECT dst_check and fenced revocation)"
    cp "$NF_FLOW_REVOKE_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_REVOKE_PATCH missing"; exit 1
fi

# A448 (we-are-mono/ASK patch 186): flowtable walks hold softirqs off per
# batch of 64 flows, and the GC and table release yield the CPU between
# batches. Applies after 155.
NF_FLOW_WALK_PATCH="$COMMON_FIXES_DIR/165-nf-flow-table-walk-batching.patch"
if [ -f "$NF_FLOW_WALK_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_WALK_PATCH") (batched flowtable walks, GC yields the CPU)"
    cp "$NF_FLOW_WALK_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_WALK_PATCH missing"; exit 1
fi

# T-OA-C2: flows through an IPsec SA that FDO runs on the SEC reach FDO, which
# steers them past the CPUs (fdo.ipsec_steer). Applies after 150; needs board 4034.
NF_FLOW_IPSEC_PATCH="$COMMON_FIXES_DIR/170-nf-flow-offload-ipsec-routes.patch"
if [ -f "$NF_FLOW_IPSEC_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_IPSEC_PATCH") (flowtable rules for offloaded IPsec routes)"
    cp "$NF_FLOW_IPSEC_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_IPSEC_PATCH missing"; exit 1
fi

# A route-cache flush (any link, MTU or address change, an IPsec policy
# insert, a next-hop change) makes every IPv4 dst stale. Revalidate instead
# of tearing every flow down; real path changes still tear down. After 155.
NF_FLOW_REVALIDATE_PATCH="$COMMON_FIXES_DIR/175-nf-flow-offload-revalidate-ipv4-route.patch"
if [ -f "$NF_FLOW_REVALIDATE_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_REVALIDATE_PATCH") (IPv4 route revalidation)"
    cp "$NF_FLOW_REVALIDATE_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_REVALIDATE_PATCH missing"; exit 1
fi

# P0-3: retain routed VLAN PCP through software flowtable fallback.
# 6.18 sends through the VLAN device; 7.3/7.4 push VLAN tags in flowtable.
NF_FLOW_KERNEL_VERSION=$(
    . kernel/common/scripts/sync-kernel-version.sh
    printf '%s\n' "$KERNEL_VERSION"
)
NF_FLOW_KERNEL_SERIES=$(cut -d. -f1-2 <<<"${NF_FLOW_KERNEL_VERSION%%-rc*}")
case "$NF_FLOW_KERNEL_SERIES" in
    6.18)
        NF_FLOW_VLAN_PCP_PATCH="$COMMON_FIXES_DIR/180-nf-flow-offload-vlan-ingress-priority.patch"
        ;;
    7.3|7.4)
        NF_FLOW_VLAN_PCP_PATCH="$COMMON_FIXES_DIR/181-nf-flow-offload-vlan-priority-7x.patch"
        ;;
    *)
        echo "::error::No validated routed VLAN PCP patch for kernel $NF_FLOW_KERNEL_VERSION"
        exit 1
        ;;
esac
if [ -f "$NF_FLOW_VLAN_PCP_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_VLAN_PCP_PATCH") (P0-3 routed VLAN PCP fallback)"
    cp "$NF_FLOW_VLAN_PCP_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_VLAN_PCP_PATCH missing"; exit 1
fi

# A flow's route for the direction opposite to the packet was looked up
# without protocol and ports, so it ignored IPsec policy: after a policy
# insert, reply packets re-created live flows and the covered direction
# was offloaded in plaintext. Look the policy up with the flow's keys.
NF_FLOW_XFRM_ROUTE_PATCH="$COMMON_FIXES_DIR/176-nf-flow-offload-route-honours-ipsec-policy.patch"
if [ -f "$NF_FLOW_XFRM_ROUTE_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_XFRM_ROUTE_PATCH") (flow routes honour IPsec policy)"
    cp "$NF_FLOW_XFRM_ROUTE_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_XFRM_ROUTE_PATCH missing"; exit 1
fi

# W1-5: guard NF_INET_INGRESS flowtable hooks against sec_path / active
# XFRM_POLICY_FWD bypass (A280) and trim Ethernet padding before
# nf_flow_xmit_xfrm() (fixes XfrmOutStateProtoError on short TCP ACKs).
NF_FLOW_XFRM_INGRESS_PATCH="$COMMON_FIXES_DIR/177-nf-flow-offload-xfrm-ingress-and-trim.patch"
if [ -f "$NF_FLOW_XFRM_INGRESS_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_XFRM_INGRESS_PATCH") (XFRM ingress guard + padding trim)"
    cp "$NF_FLOW_XFRM_INGRESS_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_XFRM_INGRESS_PATCH missing"; exit 1
fi

# W3-3 D1: a rule for a flow that leaves by sit (6in4) or ip6_tnl (4in6)
# carries TUNNEL_ENCAP, the underlay port and the outer next hop, which
# fdo.ko needs (fdo.tunnel_offload). On 7.x it also returns 4in6 flows to
# the software flowtable. Applies after 180/181.
NF_FLOW_TUNNEL_PATCH="$COMMON_FIXES_DIR/186-nf-flow-offload-tunnel-path.patch"
if [ -f "$NF_FLOW_TUNNEL_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_TUNNEL_PATCH") (6in4/4in6 egress described to hardware)"
    cp "$NF_FLOW_TUNNEL_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_TUNNEL_PATCH missing"; exit 1
fi

# A packet-offloaded SA was no longer found once a software SA joined its hash
# bucket: the tunnel stopped sending. Independent of the flowtable patches.
XFRM_SA_ORDER_PATCH="$COMMON_FIXES_DIR/187-xfrm-state-offloaded-sas-first.patch"
if [ -f "$XFRM_SA_ORDER_PATCH" ]; then
    echo "### Staging $(basename "$XFRM_SA_ORDER_PATCH") (offloaded SAs stay in front of software SAs)"
    cp "$XFRM_SA_ORDER_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $XFRM_SA_ORDER_PATCH missing"; exit 1
fi

# Routed multicast kept its receive timestamp, which fq on 6.18 takes for a
# departure time far in the future: every packet was dropped.
IPMR_TSTAMP_PATCH="$COMMON_FIXES_DIR/188-ipmr-clear-receive-timestamp.patch"
if [ -f "$IPMR_TSTAMP_PATCH" ]; then
    echo "### Staging $(basename "$IPMR_TSTAMP_PATCH") (routed multicast passes fq)"
    cp "$IPMR_TSTAMP_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $IPMR_TSTAMP_PATCH missing"; exit 1
fi

# IPsec 2g: a flow through an XFRM interface (VyOS vti) carries its SA, which
# fdo.ko needs (fdo.ipsec_vti). It changes lines of 176, 186 and board/4034, so
# its number has to sort after the board patches.
NF_FLOW_XFRMI_PATCH="$COMMON_FIXES_DIR/4100-nf-flow-offload-xfrm-interface.patch"
if [ -f "$NF_FLOW_XFRMI_PATCH" ]; then
    echo "### Staging $(basename "$NF_FLOW_XFRMI_PATCH") (XFRM interface flows carry their SA)"
    cp "$NF_FLOW_XFRMI_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $NF_FLOW_XFRMI_PATCH missing"; exit 1
fi

# A5: 802.3ad logged "speed changed to 0" at KERN_ERR on every ordinary
# carrier loss of a slave whose driver reports an unknown speed (phylink).
# Keep the error for an up slave; log the carrier-loss path at debug.
BOND_3AD_SPEED_ZERO_PATCH="$COMMON_FIXES_DIR/185-bonding-3ad-speed-zero-link-down.patch"
if [ -f "$BOND_3AD_SPEED_ZERO_PATCH" ]; then
    echo "### Staging $(basename "$BOND_3AD_SPEED_ZERO_PATCH") (802.3ad speed-zero log on carrier loss)"
    cp "$BOND_3AD_SPEED_ZERO_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $BOND_3AD_SPEED_ZERO_PATCH missing"; exit 1
fi

# Issue #53: LS1046A Lynx 10G SerDes SGMII CDR-lock recovery watchdog.
# Wires kernel/common/files/drivers/phy/freescale/phy-fsl-lynx-10g-cdr.c into
# drivers/phy/freescale/{Kconfig,Makefile}.
LYNX_10G_CDR_PATCH="$COMMON_FIXES_DIR/160-ls1046a-lynx-10g-cdr.patch"
if [ -f "$LYNX_10G_CDR_PATCH" ]; then
    echo "### Staging $(basename "$LYNX_10G_CDR_PATCH") (LS1046A Lynx 10G SerDes SGMII CDR watchdog)"
    cp "$LYNX_10G_CDR_PATCH" "$KERNEL_PATCHES/"
else
    echo "ERROR: $LYNX_10G_CDR_PATCH missing"; exit 1
fi

### FDO in-tree kernel patches: none.
#
# There is no flavor-gated patch bucket any more. This block used to stage
# kernel/ask/patches/*.patch under FLAVOR=ask, renaming them to 1xxx- to dodge
# vyos-build's reserved upstream 0001-*/0003-* filenames. Two things killed it:
# the ASK-specific patches were archived on 2026-06-21 once the common board
# series (kernel/common/patches/board/0092-0164) absorbed the PCD/HM/CC
# features, and the flavor split itself was retired on 2026-06-14 — so the
# FLAVOR=ask gate never fired again. Removed 2026-07-26 along with FLAVOR.
#
# FDO's kernel surface is now entirely: kernel/common/patches/board/ (in-tree)
# plus kernel/fdo/oot-modules/fdo/ (fdo.ko, out-of-tree).

# Stage FMD Shim + LP5812 + FMan PCD assert/test source from common files layout.
# Source of truth: kernel/common/files/{fsl_fmd_shim.c,lp5812/,fman-pcd-fe-static-asserts.h,fman_pcd_fe_test.c}.
FILES_DIR=kernel/common/files
[ -f "$FILES_DIR/fsl_fmd_shim.c" ] || { echo "ERROR: $FILES_DIR/fsl_fmd_shim.c missing"; exit 1; }
[ -d "$FILES_DIR/lp5812" ]         || { echo "ERROR: $FILES_DIR/lp5812 missing"; exit 1; }
[ -f "$FILES_DIR/fman-pcd-fe-static-asserts.h" ] || { echo "ERROR: $FILES_DIR/fman-pcd-fe-static-asserts.h missing"; exit 1; }
[ -f "$FILES_DIR/fman_pcd_fe_test.c" ]           || { echo "ERROR: $FILES_DIR/fman_pcd_fe_test.c missing"; exit 1; }
cp "$FILES_DIR/fsl_fmd_shim.c" "$KERNEL_BUILD/"
cp -r "$FILES_DIR/lp5812"      "$KERNEL_BUILD/"
cp "$FILES_DIR/fman-pcd-fe-static-asserts.h" "$KERNEL_BUILD/"
cp "$FILES_DIR/fman_pcd_fe_test.c"           "$KERNEL_BUILD/"

# Write injection block to temp file (heredoc avoids all quoting issues).
# Note: the former phylink / dpaa-xdp / xhci-ls1046a Python patchers have
# been retired — their effects are now carried by the 4007 unified
# diff patches staged above and applied by build-kernel.sh's patch loop.
cat > /tmp/kernel-inject.sh << 'INJECT_EOF'

# FMan PCD: inject §17 compile-time static assert header and KUnit test suite
if [ -f "${CWD}/fman-pcd-fe-static-asserts.h" ]; then
  FMAN_DIR=drivers/net/ethernet/freescale/fman
  cp "${CWD}/fman-pcd-fe-static-asserts.h" "$FMAN_DIR/"
  mkdir -p "$FMAN_DIR/tests"
  cp "${CWD}/fman_pcd_fe_test.c" "$FMAN_DIR/tests/"
  echo "FMan PCD: injected §17 static assert header and KUnit test suite into $FMAN_DIR"
fi

# FMD Shim: inject /dev/fm0* chardev module for DPDK fmlib RSS
if [ -f "${CWD}/fsl_fmd_shim.c" ]; then
  FMD_DIR=drivers/soc/fsl/fmd_shim
  mkdir -p "$FMD_DIR"
  cp "${CWD}/fsl_fmd_shim.c" "$FMD_DIR/"
  cat > "$FMD_DIR/Kconfig" <<-KEOF
	config FSL_FMD_SHIM
		bool "FMD Shim chardev for DPDK fmlib FMan RSS"
		depends on FSL_FMAN
		default y
		help
		  Minimal character device driver that creates /dev/fm0,
		  /dev/fm0-pcd, and /dev/fm0-port-rxN devices for the
		  DPDK DPAA PMD fmlib library to program FMan KeyGen RSS.
		  Safe to enable -- completely passive until ioctls called.
	KEOF
  echo 'obj-$(CONFIG_FSL_FMD_SHIM) += fsl_fmd_shim.o' > "$FMD_DIR/Makefile"
  # Hook into parent Kconfig and Makefile
  if ! grep -q fmd_shim drivers/soc/fsl/Kconfig 2>/dev/null; then
    echo 'source "drivers/soc/fsl/fmd_shim/Kconfig"' >> drivers/soc/fsl/Kconfig
  fi
  if ! grep -q fmd_shim drivers/soc/fsl/Makefile 2>/dev/null; then
    echo 'obj-$(CONFIG_FSL_FMD_SHIM) += fmd_shim/' >> drivers/soc/fsl/Makefile
  fi
  echo "FMD Shim: injected into $FMD_DIR"
fi

# LP5812: inject TI LP5812 I2C LED controller driver (out-of-tree, not in mainline 6.6)
if [ -d "${CWD}/lp5812" ]; then
  LP5812_DIR=drivers/leds/lp5812
  mkdir -p "$LP5812_DIR"
  cp "${CWD}/lp5812/leds-lp5812.c" "$LP5812_DIR/"
  cp "${CWD}/lp5812/leds-lp5812.h" "$LP5812_DIR/"
  cat > "$LP5812_DIR/Kconfig" <<-KEOF
	config LEDS_LP5812
		bool "LED Support for TI LP5812 I2C LED controller"
		depends on LEDS_CLASS && I2C && LEDS_CLASS_MULTICOLOR
		default y
		help
		  TI LP5812 12-channel I2C LED controller with per-LED
		  analog and PWM dimming. Used on LS1046A board for
		  4 status indicator LEDs (white/blue/green/red).
	KEOF
  echo 'obj-$(CONFIG_LEDS_LP5812) += leds-lp5812.o' > "$LP5812_DIR/Makefile"
  # Hook into parent Kconfig and Makefile
  if ! grep -q lp5812 drivers/leds/Kconfig 2>/dev/null; then
    echo 'source "drivers/leds/lp5812/Kconfig"' >> drivers/leds/Kconfig
  fi
  if ! grep -q lp5812 drivers/leds/Makefile 2>/dev/null; then
    echo 'obj-$(CONFIG_LEDS_LP5812) += lp5812/' >> drivers/leds/Makefile
  fi
  # Force-enable now that Kconfig is wired up.
  # The post-defconfig olddefconfig ran BEFORE LP5812 was injected,
  # so CONFIG_LEDS_LP5812=y was silently dropped. Re-apply and resolve.
  scripts/config --set-val CONFIG_LEDS_LP5812 y
  make olddefconfig
  echo "LP5812: injected into $LP5812_DIR (config forced)"
fi
INJECT_EOF

# Insert injection block before "# Change name of Signing Cert" in build-kernel.sh
# Verify the anchor exists before attempting injection
grep -q '# Change name of Signing Cert' "$KERNEL_BUILD/build-kernel.sh" \
  || { echo "ERROR: build-kernel.sh anchor '# Change name of Signing Cert' missing"; exit 1; }
sed -i '/# Change name of Signing Cert/r /tmp/kernel-inject.sh' "$KERNEL_BUILD/build-kernel.sh"
rm -f /tmp/kernel-inject.sh

### Post-defconfig: force LS1046A built-in configs after VyOS snippets
#
# VyOS config/*.config snippets are merged onto our LS1046A defconfig
# additions via `scripts/kconfig/merge_config.sh` (T8506, upstream
# vyos-build 2026-05). For symbols also set by VyOS snippets, the
# VyOS value wins (later in the merge order) — e.g. VFAT_FS. This block
# injects scripts/config
# --set-val overrides AFTER merge_config.sh has produced .config to force
# the LS1046A-required values back in.
#
# History: pre-T8506 upstream ran `make vyos_defconfig` after `cat`-ing all
# snippets onto the defconfig, and our anchor was the `make vyos_defconfig`
# line. Upstream replaced that step with merge_config.sh on 2026-05; the
# old anchor no longer exists. The injection-anchor verification below
# ensures any future upstream refactor fails loudly instead of silently
# no-opping (which is exactly what would have shipped a kernel without
# our forced builtins).
#
cat > /tmp/ls1046a-post-defconfig.sh << 'LS1046A_POSTDEFCONFIG_EOF'

# LS1046A: Force built-in configs that VyOS snippets may have overridden
echo "I: LS1046A — Forcing built-in kernel configs after vyos_defconfig"
scripts/config --enable CONFIG_DEVTMPFS_MOUNT
scripts/config --set-val CONFIG_VFAT_FS y
scripts/config --set-val CONFIG_FAT_FS y
scripts/config --set-val CONFIG_NLS_CODEPAGE_437 y
scripts/config --set-val CONFIG_NLS_ISO8859_1 y
scripts/config --set-val CONFIG_NLS_UTF8 y
scripts/config --set-val CONFIG_SQUASHFS y
scripts/config --set-val CONFIG_OVERLAY_FS y
# FMan/DPAA devres teardown cannot veto a failed hardware drain.
scripts/config --set-val CONFIG_FSL_FMAN y
scripts/config --set-val CONFIG_FSL_DPAA y
scripts/config --set-val CONFIG_FSL_DPAA_ETH y
scripts/config --disable CONFIG_OF_OVERLAY
scripts/config --set-val CONFIG_FUSE_FS y
scripts/config --set-val CONFIG_QORIQ_CPUFREQ y
scripts/config --set-val CONFIG_FSL_EDMA y
scripts/config --set-val CONFIG_SERIAL_OF_PLATFORM y
scripts/config --set-val CONFIG_MAXLINEAR_GPHY y
scripts/config --set-val CONFIG_IMX2_WDT y
scripts/config --set-val CONFIG_SPI_FSL_QUADSPI y
# U-Boot booti rejects the EFI zboot PE image ("Bad Linux ARM64 Image magic");
# upstream vyos_defconfig enabled EFI_ZBOOT, which makes vmlinuz = vmlinuz.efi.
# Disabled -> arm64 builds Image.gz, which booti decompresses.
scripts/config --disable CONFIG_EFI_ZBOOT
# CAAM (NXP SEC 5.4) hardware crypto built-in for FDO IPsec offload (spec §8.1).
# vyos_defconfig ships these tristate symbols as =m; force =y so the CAAM/QI
# backend and esp_sa.c are compiled-in and present at FMan bring-up
# (a =m caam_jr would force fragile module load-order coupling with fdo.ko).
# CONFIG_CRYPTO_DEV_FSL_CAAM_CRYPTO_API_QI is the symbol that compiles qi.c
# (caam_jr-$(..._CRYPTO_API_QI) += qi.o); the patch's edits and exports live
# there. It defaults to y with CRYPTO_API + FSL_DPAA; pin it so a defconfig
# change cannot drop it. (CONFIG_CRYPTO_DEV_FSL_CAAM_QI does not exist.)
scripts/config --set-val CONFIG_CRYPTO_DEV_FSL_CAAM y
scripts/config --set-val CONFIG_CRYPTO_DEV_FSL_CAAM_COMMON y
scripts/config --set-val CONFIG_CRYPTO_DEV_FSL_CAAM_JR y
scripts/config --set-val CONFIG_CRYPTO_DEV_FSL_CAAM_CRYPTO_API y
scripts/config --set-val CONFIG_CRYPTO_DEV_FSL_CAAM_CRYPTO_API_QI y
scripts/config --set-val CONFIG_CRYPTO_DEV_FSL_CAAM_CRYPTO_API_DESC y
scripts/config --set-val CONFIG_CRYPTO_DEV_FSL_CAAM_AHASH_API_DESC y
# The upstream networking fragment disables these IPsec error counters.
scripts/config --enable CONFIG_XFRM_STATISTICS
scripts/config --disable CONFIG_DEBUG_PREEMPT
scripts/config --set-val CONFIG_NEW_LEDS y
scripts/config --set-val CONFIG_LEDS_CLASS y
scripts/config --set-val CONFIG_LEDS_CLASS_MULTICOLOR y
scripts/config --set-val CONFIG_LEDS_GPIO y
scripts/config --set-val CONFIG_LEDS_LP5812 y
scripts/config --set-val CONFIG_LEDS_TRIGGERS y
scripts/config --set-val CONFIG_LEDS_TRIGGER_NETDEV y
# KVM, VFIO, CMA, thermal (match dev kernel)
scripts/config --set-val CONFIG_KVM y
# VFIO must build as a module: vpp.py's `apply()` modprobe/modprobe-r cycles
# vfio + vfio_iommu_type1 on every `set vpp` / `delete vpp` commit so DPDK-bound
# NICs release the IOMMU group. A built-in VFIO (=y, as this used to force)
# cannot be unloaded, so `delete vpp` always fails with "Unloading Kernel
# module vfio_iommu_type1 failed" and the commit aborts with VPP still bound.
# CONFIG_VFIO and CONFIG_VFIO_IOMMU_TYPE1 are tristate upstream; force =m.
scripts/config --set-val CONFIG_VFIO m
scripts/config --set-val CONFIG_VFIO_IOMMU_TYPE1 m
scripts/config --set-val CONFIG_CMA y
scripts/config --set-val CONFIG_DMA_CMA y
scripts/config --set-val CONFIG_CMA_SIZE_MBYTES 32
scripts/config --disable CONFIG_THERMAL_GOV_FAIR_SHARE
scripts/config --disable CONFIG_THERMAL_GOV_BANG_BANG
scripts/config --disable CONFIG_CPU_IDLE_GOV_LADDER
scripts/config --disable CONFIG_STRICT_DEVMEM
scripts/config --disable CONFIG_IO_STRICT_DEVMEM
make olddefconfig

# KUnit debug build (opt-in): force the FDO/FMan KUnit symbols in AFTER
# merge_config.sh so VyOS snippets cannot disable them, and enable the
# lockdep/PROVE_RCU instrumentation the FDO ownership/RCU invariants
# (CR-009 flush stall guard, CR-010 RCU read-side precheck) run under.
# KUNIT is inherited from the workflow step env (auto-build.yml).
#
# Placement note: this block MUST sit AFTER the final `make olddefconfig`
# above — the FDO v2 persistent-key injection (further below in
# ci-setup-kernel.sh) anchors on the exact adjacent line pair
# "scripts/config --disable CONFIG_IO_STRICT_DEVMEM" + "make olddefconfig"
# and a block between them breaks that anchor.
if [ "${KUNIT:-false}" = "true" ]; then
    echo "I: LS1046A — KUnit build: forcing CONFIG_KUNIT + PROVE_RCU/PROVE_LOCKING + DEBUG_LIST"
    scripts/config --set-val CONFIG_KUNIT y
    scripts/config --set-val CONFIG_KUNIT_DEBUGFS y
    scripts/config --set-val CONFIG_FSL_FMAN_PCD_KUNIT_TEST y
    scripts/config --set-val CONFIG_CRYPTO_LIB_MLKEM_KUNIT_TEST y
    scripts/config --enable CONFIG_PROVE_RCU
    scripts/config --enable CONFIG_PROVE_LOCKING
    # CR-004 gate: catches list add/del corruption (poisoned prev/next,
    # double-remove, use-after-free) in the CR-004 stale-MAC
    # remove/reinsert lifecycle (ownership generations/tombstones,
    # T-M6-A3) under concurrent REPLACE/DESTROY/neighbour-churn stress.
    scripts/config --enable CONFIG_DEBUG_LIST
    make olddefconfig
fi

# KASAN is inherited from the workflow step env (auto-build.yml).
if [ "${KASAN:-false}" = "true" ]; then
    echo "I: LS1046A — KASAN build: forcing generic inline KASAN + vmalloc"
    scripts/config --enable CONFIG_KASAN
    scripts/config --enable CONFIG_KASAN_GENERIC
    scripts/config --enable CONFIG_KASAN_INLINE
    scripts/config --enable CONFIG_KASAN_VMALLOC
    make olddefconfig
fi

bash "${GITHUB_WORKSPACE:?}/kernel/common/scripts/check-fman-config.sh" .config
# T-FR-C3: every symbol our fragments and this block request must survive
# olddefconfig; a dropped one fails the build and is named.
python3 "${GITHUB_WORKSPACE:?}/kernel/common/scripts/check-kconfig-intent.py" .config "${GITHUB_WORKSPACE:?}"

LS1046A_POSTDEFCONFIG_EOF

# Anchor: the line that runs `scripts/kconfig/merge_config.sh "${KCONFIG_MERGE_FRAGMENTS[@]}"`
# in the post-T8506 build-kernel.sh. Inject our forcing block IMMEDIATELY
# AFTER that line so .config exists and our `scripts/config --set-val ...`
# block can modify it, followed by `make olddefconfig` to resolve any
# auto-dependencies.
#
# Implementation note: this used to be a sed `\|addr|r file` invocation
# but BRE-sed treats `\{...\}` as an interval expression (which requires
# digits inside), so any pattern containing the literal `${...}` bash
# expansion would fail with "Invalid content of \{\}". Switched to a
# Python rewrite using the existing python3 dependency — same approach
# as the kernel-patch-loop rewrite below. The anchor is matched as a
# fixed string against full lines, so there is no regex hazard.
ANCHOR_LINE='scripts/kconfig/merge_config.sh "${KCONFIG_MERGE_FRAGMENTS[@]}"'
if ! grep -qxF "$ANCHOR_LINE" "$KERNEL_BUILD/build-kernel.sh"; then
    echo "ERROR: post-defconfig anchor missing in $KERNEL_BUILD/build-kernel.sh" >&2
    echo "       expected exact line: $ANCHOR_LINE" >&2
    echo "       upstream vyos-build's build-kernel.sh layout has changed —" >&2
    echo "       update the anchor in bin/ci-setup-kernel.sh to inject the" >&2
    echo "       LS1046A scripts/config --set-val block AFTER the new config-merge step." >&2
    exit 1
fi
python3 - "$KERNEL_BUILD/build-kernel.sh" "$ANCHOR_LINE" /tmp/ls1046a-post-defconfig.sh <<'PYEOF'
import sys, pathlib
bk = pathlib.Path(sys.argv[1])
anchor = sys.argv[2]
inject = pathlib.Path(sys.argv[3]).read_text()
lines = bk.read_text().splitlines(keepends=True)
out = []
done = False
for ln in lines:
    out.append(ln)
    if not done and ln.rstrip("\n") == anchor:
        # Ensure injected block starts on its own line and ends with newline
        if not inject.startswith("\n"):
            out.append("\n")
        out.append(inject if inject.endswith("\n") else inject + "\n")
        done = True
if not done:
    print(f"ERROR: anchor not matched line-for-line in {bk}", file=sys.stderr)
    sys.exit(1)
bk.write_text("".join(out))
print(f"### {bk}: post-defconfig block injected after merge_config.sh line")
PYEOF
rm -f /tmp/ls1046a-post-defconfig.sh

### Replace upstream `patch -p1` loop with `git apply --3way`.
#
# Upstream vyos-build build-kernel.sh applies kernel patches with:
#     for patch in $(ls ${PATCH_DIR}); do
#         patch -p1 < ${PATCH_DIR}/${patch}
#     done
# This loop:
#   - uses GNU patch (not git apply), so no blob-SHA-anchored 3-way merge,
#   - does NOT check the exit code, so a failed hunk leaves a .rej file
#     and the build continues with a partially-patched kernel,
#   - sorts via `ls` (locale-dependent) instead of `find ... | sort`.
# This silent-failure mode shipped a kernel without the OEM/SFP-10G-T
# quirk on ISO 2026.05.10-2322 (see commit c35005e changelog).
#
# We rewrite the loop to:
#   - turn the kernel tree into a throwaway git repo so `git apply --3way`
#     has blob-of-record as the 3-way merge base,
#   - iterate patches via `find … | sort` (deterministic),
#   - apply each with `git apply --3way --whitespace=nowarn`,
#   - ABORT the build on first failure (no silent .rej drops),
#   - commit the post-patch tree so any subsequent injection (e.g. the
#     LP5812 force-config block) sees the patched state.
#
# Idempotent via SENTINEL marker — re-running ci-setup-kernel.sh is a
# no-op.
echo "### Rewriting build-kernel.sh patch loop: GNU patch -p1 -> git apply --3way"
python3 - "$KERNEL_BUILD/build-kernel.sh" <<'PYEOF'
import sys, re, pathlib

bk = pathlib.Path(sys.argv[1])
src = bk.read_text()
SENTINEL = "# === ls1046a-build: git apply --3way kernel patch loop ==="
END_MARKER = "# === end ls1046a-build patch-loop replacement ===\n"

# 2026-08-05: the SENTINEL-present check used to be a hard no-op ("already
# replaced, skip"). That made every REPLACEMENT edit below (a new F_XXX.py
# fixup, say) silently never apply on a persistent local dev-build machine
# that already ran ci-setup-kernel.sh once before -- build-kernel.sh stays
# frozen at whatever REPLACEMENT looked like on the FIRST run, forever,
# with no error and no indication anything was skipped. Root-caused this
# 2026-08-04 (a 1269-line-stale build-kernel.sh silently dropped F-152
# through F-159 across multiple local builds) and again 2026-08-05 (a
# freshly-added F-160 silently skipped the same way, one build cycle after
# the first fix). A fresh GitHub Actions runner never hits this (always a
# clean clone), which is why it went unnoticed there. Fix: when SENTINEL
# is present, strip the previously-injected block back out (SENTINEL
# through END_MARKER) so the match-and-replace below can run fresh EVERY
# time, keeping build-kernel.sh in sync with the current REPLACEMENT
# content rather than whatever was first injected.
reinject_at = None
if SENTINEL in src:
    start = src.index(SENTINEL)
    end_marker_pos = src.index(END_MARKER, start)
    end = end_marker_pos + len(END_MARKER)
    src = src[:start] + src[end:]
    reinject_at = start
    print(f"### {bk}: previously-injected patch loop found — stripping for a fresh re-inject")

# Match the upstream loop EXACTLY. Indentation is 4 spaces.
PATTERN = re.compile(
    r"for patch in \$\(ls \$\{PATCH_DIR\}\)\n"
    r"do\n"
    r'    echo "I: Apply Kernel patch: \$\{PATCH_DIR\}/\$\{patch\}"\n'
    r"    patch -p1 < \$\{PATCH_DIR\}/\$\{patch\}\n"
    r"done\n",
)

REPLACEMENT = SENTINEL + """
# ── REPLACEMENT BLOCK — ESCAPING RULES ────────────────────────────────────────
# This triple-quoted Python string is injected into build-kernel.sh verbatim
# AFTER Python processes its escape sequences.  Rules for writing new fixups:
#
#  \\n → \\n (two chars, safe in sed/bash)   ← write \\\\n in this source
#  \\t → \\t (two chars, safe)               ← write \\\\t in this source
#  \\  → \\ in output                        ← write \\\\ in this source
#
# Python inline code strings (in base64 blobs):
#   Use chr(10) for newline, chr(9) for tab — avoids all escape collisions.
#   Never write backslash-n or backslash-t inside base64-decoded Python string literals.
#
# Validate before pushing: python3 bin/test-fixups.sh
# ──────────────────────────────────────────────────────────────────────────────
# Initialise the kernel source tree as a throwaway git repo so that
# `git apply --3way` can fall back to a real 3-way merge using the
# pre-patch blobs in object storage when context drifts.
if [ ! -d .git ]; then
    git -c init.defaultBranch=main init -q
    # mergiraf .gitattributes: allowlist low-risk files, deny silicon-encoding
    cat > .gitattributes << 'MERGATTR'
# Low-risk: mergiraf reduces placement conflicts
drivers/net/ethernet/freescale/dpaa/*.c   merge=mergiraf
*.h                                        merge=mergiraf
# Silicon-encoding: NEVER auto-merge
drivers/net/ethernet/freescale/fman/fman_pcd*.c    -merge
drivers/net/ethernet/freescale/fman/fman_keygen.c  -merge
MERGATTR
    git -c user.email=ci@local -c user.name=ci add -A .gitattributes
    git -c user.email=ci@local -c user.name=ci add -A
    git -c user.email=ci@local -c user.name=ci commit -q -m "kernel pristine (pre-patches)" --allow-empty || true
fi

# Sanitise the persistent tree before re-applying the series. Prior runs
# can leave uncommitted fixup edits and .rej droppings behind; they must
# never leak into the per-patch "applied:" commits that later runs use as
# --3way merge bases (a leaked edit silently rewrites the merge base and
# downstream patches stop applying -- ARM64-runner2 failure 2026-08-14).
git -c user.email=ci@local -c user.name=ci reset -q --hard || true
git clean -fdxq || true

# Plain new-file source tree: copy first so any remaining patch hunk that
# references these files (a Makefile/Kconfig registration) applies against
# an already-populated tree. cp -a preserves file modes. `git add` them into
# the index right away -- git apply --3way's blob lookups (and its "does
# not exist in index" / "does not match index" failure mode) need these
# files tracked, not just present on disk, or every LATER patch that
# touches one of them fails even though the file is right there.
if [ -d "${PATCH_DIR}/../files" ]; then
    cp -a "${PATCH_DIR}/../files/." .
    (cd "${PATCH_DIR}/../files" && find . -type f -print0 | sed -z 's#^\\./##') \
        | xargs -0 -r git -c user.email=ci@local -c user.name=ci add -A --
    git -c user.email=ci@local -c user.name=ci commit -q -m "kernel pristine + LS1046A new-file source tree" --allow-empty
fi

PATCH_FAIL=0
PATCH_FAIL_LIST=""
PATCH_FALLBACK_COUNT=0
PATCH_FALLBACK_LIST=""
# Private stderr capture: a fixed /tmp/_apply_stderr left by another user made
# the redirect fail ("Permission denied"), so git apply never ran and every
# patch fell to patch -p1 (run 37653594339: 0095/0119/4010 failed).
APPLY_ERR=$(mktemp)
for patch in $(find "${PATCH_DIR}" -maxdepth 1 -type f -name '*.patch' | sort); do
    pname=$(basename "$patch")
    echo "I: Apply Kernel patch: $patch"
    APPLIED=0
    if git apply --3way --whitespace=nowarn "$patch" 2>"$APPLY_ERR"; then
        APPLIED=1
        # Detect silent 3-way fallback — patch landed but with drifted context
        if grep -q "Falling back to three-way merge" "$APPLY_ERR"; then
            echo "::warning::3-way-fallback: $pname applied via 3-way merge (context drifted)" >&2
            PATCH_FALLBACK_COUNT=$((PATCH_FALLBACK_COUNT + 1))
            PATCH_FALLBACK_LIST="$PATCH_FALLBACK_LIST $pname"
        fi
    else
        # Fall back to legacy patch -p1 when --3way fails (e.g. missing blobs
        # in a fresh shallow cache).  This is a one-time bootstrap path: once
        # the cache accumulates blobs from a successful build, subsequent
        # builds will use the safer --3way path.
        echo "::warning::git apply --3way failed for $pname — falling back to patch -p1" >&2
        # A failed `git apply --3way` can leave merge-stage entries in the
        # index; clear them so the commit below records only the fallback's
        # on-disk result.
        git reset -q || true
        # Success needs both signals. Exit 1 without a .rej file is a hunk
        # whose target is gone upstream; a new .rej file is a failed hunk.
        # -f, not -t: -t un-applies a patch that looks already applied.
        _rej_before=$(find . -name '*.rej' 2>/dev/null | wc -l)
        _patch_rc=0
        patch -p1 -s -f --no-backup-if-mismatch < "$patch" >/dev/null 2>&1 || _patch_rc=$?
        _rej_after=$(find . -name '*.rej' 2>/dev/null | wc -l)
        if [ "$_patch_rc" -ne 0 ] || [ "$_rej_after" -gt "$_rej_before" ]; then
            echo "::error::Kernel patch FAILED to apply (both git apply --3way and patch -p1): $pname" >&2
            PATCH_FAIL=$((PATCH_FAIL + 1))
            PATCH_FAIL_LIST="$PATCH_FAIL_LIST $pname"
        else
            APPLIED=1
            echo "::warning::patch -p1 fallback succeeded for $pname (cache will be seeded for next build)" >&2
            PATCH_FALLBACK_COUNT=$((PATCH_FALLBACK_COUNT + 1))
            PATCH_FALLBACK_LIST="$PATCH_FALLBACK_LIST $pname(fallback)"
        fi
    fi
    if [ "$APPLIED" -eq 1 ]; then
        # Commit each successfully-applied patch so that subsequent patches'
        # `git apply --3way` sees the cumulative on-disk state as their merge
        # base. Without this commit step, every patch re-bases against the
        # original pristine commit and effectively falls through to a plain
        # direct apply that requires exact context match — which fails after
        # earlier patches have shifted line numbers.
        git -c user.email=ci@local -c user.name=ci add -A
        git -c user.email=ci@local -c user.name=ci commit -q --allow-empty -m "applied: $pname" || true
    fi
done

if [ "$PATCH_FAIL" -ne 0 ]; then
    # T-FR-C3: fail closed. A patch that neither git apply --3way nor the
    # patch -p1 fallback could apply (a .rej was left) is a real reject;
    # building on would ship a partially patched kernel.
    echo "::error::$PATCH_FAIL kernel patch(es) failed to apply:$PATCH_FAIL_LIST" >&2
    exit 1
fi

if [ "$PATCH_FALLBACK_COUNT" -ne 0 ]; then
    echo "::warning::$PATCH_FALLBACK_COUNT kernel patch(es) applied via 3-way fallback (context drifted):$PATCH_FALLBACK_LIST" >&2
    echo "::warning::Drifted patches should be refreshed via: bin/kernel-roundtrip.sh export" >&2
fi

# Snapshot the patched tree so subsequent injections (LP5812 olddefconfig,
# FMD shim, etc.) see the patched state as their merge base.
git -c user.email=ci@local -c user.name=ci add -A
git -c user.email=ci@local -c user.name=ci commit -q -m "kernel post-patches" --allow-empty || true
# Patch-less source modification: add TC_SETUP_FT case to dpaa_setup_tc()
# TC_SETUP_FT is required by nf_flow_table_offload_setup() when the
# netdev has ndo_setup_tc.  Without it, nft 'flags offload' never
# reaches flow_indr_dev_setup_offload() — dpaa_setup_tc() returns
# -EOPNOTSUPP from its default: case.  Injected via sed (not a
# .patch file) to avoid the git apply --3way context-matching wall.
#
# IMPORTANT (2026-08-23 fix): the earlier form of this injection matched
# 'case TC_SETUP_BLOCK:' and inserted an unconditional
# 'return dpaa_setup_tc_flow_block(...)' right after it. That predated
# board patch 0145, which had already rewritten the TC_SETUP_BLOCK case to
# try the ingress-policer block handler FIRST (dpaa_setup_tc_block) and only
# fall through to the FDO flow-offload backend on -EOPNOTSUPP. The old
# injection therefore SHADOWED the policer path: every TC_SETUP_BLOCK bind
# returned via the FDO backend, dpaa_setup_tc_block() (the matchall/police
# registrar) was never invoked, and 'tc ... matchall action police skip_sw'
# failed with EOPNOTSUPP (fdo.ko: "unexpected tc_setup_type=4"). This broke
# the hardware ingress-policer on every shipping image.
#
# Correct shape: keep the 0145 policer-first dispatch for TC_SETUP_BLOCK and
# add TC_SETUP_FT as its OWN case routing to the flow-offload backend. Match
# the exact 4-line 0145 block so the count-gate hard-fails if 0145 ever drifts.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/mutate.py" \
        drivers/net/ethernet/freescale/dpaa/dpaa_eth.c \
        $'\t\terr = dpaa_setup_tc_block(net_dev, type_data);\n\t\tif (err != -EOPNOTSUPP)\n\t\t\treturn err;\n\t\treturn dpaa_setup_tc_flow_block(net_dev, type_data);' \
        $'\t\terr = dpaa_setup_tc_block(net_dev, type_data);\n\t\tif (err != -EOPNOTSUPP)\n\t\t\treturn err;\n\t\treturn dpaa_setup_tc_flow_block(net_dev, type_data);\n\tcase TC_SETUP_FT:\n\t\treturn dpaa_setup_tc_flow_block(net_dev, type_data);' \
        1 \
        "TC_SETUP_FT: separate case added (policer-first TC_SETUP_BLOCK preserved)"
    echo "### dpaa_eth.c: TC_SETUP_FT case added, policer TC_SETUP_BLOCK dispatch preserved (mutate)"
fi

# Fix fe_flow debugfs 8-byte key truncation (post-patch fixup)
# The fe_flow debugfs read handler was hardcoded to display the first 16
# bytes of DDR flow records (8-byte bucket pointer + first 8 key bytes).
# For 13-byte 5-tuple keys, this truncated PROTO+SPORT+DPORT, making
# TCP/UDP flow matching unverifiable. Fix: display only flow key at
# FMAN_EHASH_FLOW_KEY_OFF (offset 8) for flow->key_size bytes.


# Performance: OVFQ=1 on TX FQ context_a for FMan hardware direct enqueue.
# OVFQ=1 means FMan uses the FQID from the ENQUEUE_PKT opcode operand
# instead of the ICAD — required for the AC_CC FE/ehash HIT path.
# B0V is kept at 1 (kernel TX confirmation safety — see plans/archive/ASK2-
# PERFORMANCE-MODERNIZATION.md §7 for the dedicated-FQ plan with B0V=0).
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/mutate.py" \
        drivers/net/ethernet/freescale/dpaa/dpaa_eth.c \
        '0x1e00000080000000ULL' \
        '0x9e00000080000000ULL' \
        1 \
        "F-052b: OVFQ=1 on TX FQ context_a"
    echo "### dpaa_eth.c: OVFQ=1 injected (mutate)"

    # B0V=0: disable context_b writebacks for hardware-offloaded frames.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/mutate.py" \
        drivers/net/ethernet/freescale/dpaa/dpaa_eth.c \
        '0x9e00000080000000ULL' \
        '0x9a00000080000000ULL' \
        1 \
        "F-052: B0V=0 on TX FQ context_a"
    echo "### dpaa_eth.c: B0V=0 injected (mutate)"
fi

# Performance: deeper TX FQ taildrop (2MB -> 4MB) for 10G throughput.
# The 2MB default fills quickly at 10G line rate; 4MB gives more headroom
# before QMan taildrop kicks in, reducing per-flow backpressure.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/mutate.py" \
        drivers/net/ethernet/freescale/dpaa/dpaa_eth.c \
        '#define DPAA_FQ_TD 0x200000' \
        '#define DPAA_FQ_TD 0x400000' \
        1 \
        "F-053: TX FQ taildrop 2MB->4MB"
    echo "### dpaa_eth.c: DPAA_FQ_TD=4MB injected (mutate)"
fi

# A6-LOSS: RX buffer pool 128 -> 640 buffers per CPU (vendor parity:
# NXP ASK defconfig CONFIG_FSL_DPAA_ETH_MAX_BUF_COUNT=640). Hardware-forwarded
# frames hold their RX buffer until the egress port releases it, and the CPU
# never refills the pool on that path, so the boot-time seed (128 x 4 CPUs,
# ~480 buffers/port) is all the hardware gets. Under bidir load it ran dry:
# BMI fmbm_rodc (RX out-of-buffers discard) = 13.95M frames vs 12.53M TCP
# retransmits in one 40 s port<->port run (.185, 2026-10-06). Cost ~10 MiB/port.
# 2026-11-10: 640 -> 1280 for the WireGuard fast path. Its ORP receive queue
# holds frames (and their buffers) while all four CPUs decrypt; at 4 tunnels
# a 2-3 MiB queue tail-dropped 10-14% (eth4 BMI rfdc) and a 4-8 MiB queue
# emptied the ~2,560-buffer pool instead (rodc 1.4%+, .185/.106 image
# 0011/0030). 1280 x 4 CPUs leaves room for a deeper queue. Cost ~20 MiB/port;
# the 0178 ingress CGR threshold scales with it (config_count based).
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/mutate.py" \
        drivers/net/ethernet/freescale/dpaa/dpaa_eth.c \
        $'#define FSL_DPAA_ETH_MAX_BUF_COUNT\\t128' \
        $'#define FSL_DPAA_ETH_MAX_BUF_COUNT\\t1280' \
        1 \
        "A6-LOSS + WGFP: RX bpool 128->1280 bufs/CPU"
    echo "### dpaa_eth.c: FSL_DPAA_ETH_MAX_BUF_COUNT=1280 injected (mutate)"
fi

# A6-LOSS: start RX frame data on a cache line (vendor parity). Mainline RX
# headroom = 16 (TX priv) + 256 (XDP) - 48 (HWA) + 48 = 272, aligned only to 16,
# so every received frame starts 16 B into a 64 B line and FMan's coherent DMA
# pays for a partial-line write on every frame. Vendor DT buffer-layout
# <0x60 0x40> (data_align 64) puts data at 256. Dropping the TX-priv term gives
# the RX layout mainline already uses under erratum A050385 (priv 208, data at
# 256, XDP headroom still 256) without that erratum's TX realign copies.
# Silicon A/B on .185 (2026-10-06): port<->port bidir 15.4 -> 17.8 Gbit/s.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/mutate.py" \
        drivers/net/ethernet/freescale/dpaa/dpaa_eth.c \
        '#define DPAA_RX_PRIV_DATA_DEFAULT_SIZE (DPAA_TX_PRIV_DATA_SIZE + \\' \
        '#define DPAA_RX_PRIV_DATA_DEFAULT_SIZE ( \\' \
        1 \
        "A6-LOSS: RX data 64B-aligned (headroom 256)"
    echo "### dpaa_eth.c: RX priv 208 / data offset 256 injected (mutate)"
fi

# Performance: deeper TX FQ taildrop (2MB -> 4MB) for 10G throughput.
# The 2MB default fills quickly at 10G line rate; 4MB gives more headroom

# Fix dropped board patches: use sed injection instead of raw patch
# (raw patch -p1 silently drops hunks when line numbers drift in kernel 6.18)

# F-068-REVERT: Restore AC_CC dispatch (next_engine=3, kgse_ccbs=0, RCCB→FE_ENTER).
# F-068 incorrectly switched to CCBS (next_engine=2, CC group table). The 2026-07-04
# HIT was proven with AC_CC direct (RCCB→FE_ENTER) — CC group table is an architectural
# error per specs/fman-keygen-flow-key-spec.md v2.0 §5. The crash root cause is not the
# dispatch mode but the missing missResult/w4 causing wild DMA (fix follows separately).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_068.py" 2>&1
    echo "### F-068-REVERT: AC_CC dispatch (next_engine=3, RCCB→FE_ENTER)"
fi

# Patch 4009 equivalent: add OEM SFP-10G-SR quirk entry
# (4009-sfp-oem-rollball-quirk.patch already renames sfp_fixup_rollball_cc→sfp_fixup_fs_10gt)
if [ -f drivers/net/phy/sfp.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/mutate.py" \
        drivers/net/phy/sfp.c \
        'SFP_QUIRK_F("OEM", "SFP-10G-T", sfp_fixup_fs_10gt),' \
        'SFP_QUIRK_F("OEM", "SFP-10G-T", sfp_fixup_fs_10gt),\n\tSFP_QUIRK_F("OEM", "SFP-10G-SR", sfp_fixup_fs_10gt),' \
        1 \
        "SFP: OEM SFP-10G-SR quirk appended (4009 handles rename)"
    echo "### sfp.c: OEM SFP-10G-SR rollball quirk injected (mutate)"
fi

# F-048: Set EKFC to 0x00180006 — IPSRC1|IPDST1|L4PSRC|L4PDST.
# 4-tuple extraction (12 bytes) without PTYPE1 (bit 18) which causes BMI
# stall on LS1046A FMan 210.10.1 microcode. EKFC=0x001C0006 (with PTYPE1)
# was proven to stall port 0x10/0x11 on the first frame (2026-07-14).
# The 2026-07-10 working build used 0x00180006 without stall.
if [ -f drivers/net/ethernet/freescale/fman/fman_keygen.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/mutate.py" \
        drivers/net/ethernet/freescale/fman/fman_keygen.c \
        'scheme_regs.kgse_ekfc = DEFAULT_HASH_KEY_EXTRACT_FIELDS;' \
        'scheme_regs.kgse_ekfc = 0x00180006; /* F-048-R1: 12B key = SIP+DIP+SPORT+DPORT (no PTYPE1) */' \
        1 \
        "F-048-R1: EKFC 4-tuple extraction (no PTYPE1)"
    echo "### fman_keygen.c: EKFC 0x00180006 (remove PTYPE1, no stall) (mutate)"
fi

# F-062c-R2: RESTORE pure AC_CC encoding (0x80000006, no DFLT_NIA).
# F-062c-R1 incorrectly OR'd ENQUEUE_KG_DFLT_NIA into the AC_CC mode register,
# producing a hybrid NIA that the FMan controller interprets as an undefined
# action → corrupted FDs → rx_default_dqrr Oops with x26=0xffffffff80000000.
# The NXP vendor LSDK (999-layerscape-ask) uses pure NIA_ENG_FM_CTL|NIA_FM_CTL_AC_CC.
if [ -f drivers/net/ethernet/freescale/fman/fman_keygen.c ]; then
    python3 -c "
import sys
path = 'drivers/net/ethernet/freescale/fman/fman_keygen.c'
try:
    with open(path) as f: src = f.read()
except FileNotFoundError:
    print('### fman_keygen.c: F-062c-R2 — file not found'); sys.exit(0)
# Remove DFLT_NIA if present, restore pure AC_CC
corrupt = '\t\t\ttmp_reg |= ENQUEUE_KG_DFLT_NIA | NIA_ENG_FM_CTL | NIA_FM_CTL_AC_CC;'
pure    = '\t\t\ttmp_reg |= NIA_ENG_FM_CTL | NIA_FM_CTL_AC_CC;'
if corrupt in src:
    src = src.replace(corrupt, pure, 1)
    with open(path, 'w') as f: f.write(src)
    print('### fman_keygen.c: F-062c-R2 — DFLT_NIA removed, pure AC_CC restored')
elif pure in src:
    print('### fman_keygen.c: F-062c-R2 — AC_CC already pure')
else:
    print('### fman_keygen.c: F-062c-R2 — AC_CC branch not found (already reverted?)')
" 2>&1
    echo "### fman_keygen.c: F-062c-R2 pure AC_CC (0x80000006)"
fi

: # F-069 folded into patch 0169 (MISS context: DDR + MURAM
: # t_ExtHashResult). Patch-fold campaign 2026-08-29 continuation:
: # regenerated into 0169-fman-pcd-fe-obs-canary.patch (last patch
: # touching fman_pcd.c) via canonical per-patch-commit rebase (13
: # descendant commits replayed with zero conflicts) + byte-exact
: # tree-equivalence verification, alongside F_054/F_076/F_072_2/
: # F_173/F_093/F_096/F_097/F_117/F_118/F_184 (folded together,
: # same base commit, same verification pass). F_069b, F_071, and F_158
: # were tried in the same batch and reverted after a full end-to-end
: # replay: F_069b/F_071 anchor on text that M2_4_2.py (a fixup, not a
: # patch) adds, and F_158's own comment text contains the literal
: # substring "F-148", which falsely satisfies F_148.py's whole-file
: # idempotency check. All three remain active fixups (see their own
: # markers below). Gated on CI build + board validation before
: # considered final. See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

: # F-073D folded into patch 0127 (ENQ FE terminal w3=fe_exit_off,
: # per 210.10.1 §7.3). Patch-fold campaign 2026-08-29: regenerated into
: # 0127-fman-pcd-fe-vm-enq-root.patch (its owning patch) via canonical
: # per-patch-commit rebase + byte-exact tree-equivalence verification
: # against current+F_073D across the full remaining series (43 commits,
: # zero conflicts). See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.


# M2-4: fix fman_port_lookup_rx — all LS1046A fman_port->port_id==0
# (mainline of_alias_get_id fallback returns -ENODEV).  The lookup
# comparison p->port_id == port_id always fails for non-zero port_id.
# Remove the port_id check; match on fm + port_type only.
# cc_test works by accident (%hhi "0x10" → port_id=0, which matches).
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ]; then
    : # M2_4 folded into M2_4_2.py (fe_probe v4→v6 consolidation)

# F-063 DISABLED FOR BISECT: EXT_HASH FE contextSize must match keysize.
# Commented out to test if contextSize change (256→key_size-1) causes stall.
: 'F-063-DISABLED'
: ' sed -i '"'"'s/(FMAN_FE_HASH_CONTEXT_SIZE - 1)/(t->key_size - 1)/'"'"' drivers/net/ethernet/freescale/fman/fman_pcd.c'
: ' echo "### fman_pcd.c: F-063 EXT_HASH contextSize fixed (key_size not record_size)"'

# M2-4: reduce FE pool 100->16 to fit 64KB MURAM
# 100x28B rounded 256B = 25600B + pool 8192B + ehash 33280B > 65536B
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: M2-4 FE pool reduced 100->16 (mutate)"
fi

# M2-4: fman_port_set_params_page NULL-page clear support (before params-page-free)
# Makes fman_port_set_params_page(rxport, 0, NULL) clear ctrl_params_page
# so fman_pcd_kg.c can zero the field without direct struct dereference.
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/M2_4_2.py" 2>&1
    echo "### fman_port.c: M2-4 NULL-page clear support added"
fi

# 
: # F-051 folded into patch 0169 alongside F-183 (Cluster 1).
: # F-183's CCBS word-3 write sits directly below F-051's zeroing in fman_keygen.c;
: # both are baked into patch 0169. Mutating F-051 here would duplicate the block
: # and cause F_201's single-match anchor check to fail.

# F-052: Suppress -Werror=unused-function for fman_pcd_debugfs_root_get.
# This static helper is defined in patch 0092/0126 but not called from any
# currently-enabled code path.  -Werror promotes the warning to error.
# Mark it with __attribute__((unused)) to silence the build.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-052 debugfs_root_get marked __unused"
fi

# F-052b: Suppress -Werror for fman_pcd_debugfs_root_put (same root cause).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-052b debugfs_root_put marked __unused"
fi

# F-053 RETRACTED (2026-08-07, T-M3-R "999 patch" forensic finding). The
# original rationale (below, kept for the record) assumed en_exthash_node
# word_0's hash_bytes_offset field tells hardware where the key starts
# within the DDR flow record (an 8-byte link-chain header precedes it) --
# a theory formed from a /dev/mem DDR dump, before any vendor source was
# available to check it against. It was wrong. The vendor's pristine (not
# ASK-modified) fm_pcd_ext.h documents this field via the API param that
# feeds it (t_FmPcdHashTableParams.hashShift, a DIFFERENT field from the
# genuinely-obsolete kgHashShift): "Byte offset from the beginning of the
# KeyGen hash result to the 2-bytes to be used as hash index" -- i.e. it
# controls HARDWARE's own live bucket-index derivation from a KeyGen hash,
# not DDR record layout. Vendor's real cdx_pcd.xml sets hashshift="0" on
# every one of its 16 production hashtable distributions, despite having
# the identical 8-byte DDR header this project's does -- proving the field
# has nothing to do with skipping it. This project's own software bucket
# placement (fman_pcd_ehash_bucket_index(), patch 0128) has always used
# t->hash_shift=0 (every `fe_ehash set` call this project has ever run
# passed 0), unaffected by this fixup. Forcing hash_bytes_offset=1 in the
# AD word means hardware's live bucket-index derivation (if it reads this
# field the same way) computes a DIFFERENT bucket than the one software
# inserted into -- a silent, structural, always-present mismatch
# mechanistically consistent with the zero-HIT symptom chased across
# F-141 through F-177. Original F-053 rationale, kept for the record:
# "The DDR flow record (en_ehash_entry) has an 8-byte link-chain header
# (flags + next_entry pointer) before the key data at
# FMAN_EHASH_FLOW_KEY_OFF=8. The hardware descriptor field
# hash_bytes_offset (bits 17:16 of ad[0]) was being written with
# t->hash_shift (0), telling the hardware to start key comparison at byte
# 0 of the DDR record -- comparing against the link header (all zeros for
# the first flow) + partial key, which NEVER matches the KG-extracted
# bytes. The correct value for an 8-byte header is 1 (the field encodes
# 0->0B, 1->8B)." No mutation applied now -- hash_bytes_offset reverts to
# tracking t->hash_shift dynamically, matching every vendor production
# table's value (0) for this project's own test configuration.

# F-054: Fix context_build overwriting FE Action Descriptors.
# fman_pcd_fe_build_contexts() calls fman_pcd_fe_context_build(fe, offset, &p)
# where fe is the AD base address and offset is 0 for MUX.  context_build
: # F-054 folded into patch 0169 (MUX/Transition AD direct writes,
: # fix context_build corruption). Patch-fold campaign 2026-08-29
: # round 2: regenerated into 0169-fman-pcd-fe-obs-canary.patch
: # alongside the round-1 batch and 7 more round-2 fixups, in exact
: # real ci-setup-kernel.sh execution order (interleaved, not simply
: # appended) -- byte-exact vs current+all-14-fixups confirmed after
: # an initial wrong-order attempt caught a real debugfs-registration
: # ordering mismatch and was corrected. See F-184's marker below for
: # the full round-2 file list and plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-056: MUX/Transition AD writes in fe_arm_engage (SDK-compliant — raw MURAM offsets).
# The 0146 patch tried to add fman_pcd_fe_build_contexts() call into
# fe_arm_engage, but F-047 context drift caused the call-insertion hunk to
# fail.  The build_contexts function was defined but never called (optimized
# away by GCC).  This fix inserts the MUX and Transition AD writes DIRECTLY
# into fe_arm_engage, right before the "ENGAGED" pr_info, bypassing the
# missing call site entirely.
#
# F-056: MUX AD word 0 = enq->muram_off (raw offset, no type byte — SDK-compliant)
# Transition AD word 1 = pcd->fe_exit_off (chains to EXIT for MISS handling)
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_056.py" 2>&1
    echo "### fman_pcd.c: F-058 MUX/Transition/ENQ AD writes in fe_arm_engage (SDK raw offsets)"
fi

: # F-057 folded into patch 0128 (removed per-record next-FE from DDR,
: # SDK-compliant). Patch-fold campaign 2026-08-29: regenerated into
: # 0128-fman-pcd-fe-vm-flow-insert.patch (its owning patch) via canonical
: # per-patch-commit rebase + byte-exact tree-equivalence verification
: # against current+F_057 across the full remaining series (41 commits,
: # zero conflicts). See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.



# F-060 v3d: Fix MUX context write target — write to AD+4 (word 1), not AD+0.
# v3d avoids backslash-s (bad escape through the 4-layer pipeline) — uses [ \t]* instead.
# F-055/F-056 wrote across TWO lines; regex matches the 2-line pattern.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    : # F_055 folded into F_054.py (MUX write AD+0→AD+4 correction)

    # F-083 REMOVED — scaffold guard (fe_enter_off==0) preserved.
    # The CONT_LOOKUP scaffold is the correct path when fe_enter_off==0.
    # When fe_enter_off!=0, RCCB→FE_ENTER direct activates the FE-VM for HIT.
    # FmPortSetFESupport (F-072) provides proper FE workspace allocation,
    # preventing the BMI stall that plagued earlier builds without it.

    # F-072b/c: Bypassed. FDO's fman_pcd_fe_port_set handles the FmPortSetFESupport pool natively.
    # Leaving the injection active would cause double-allocations and ENOMEM failures in production engage path.

    # F-084: Fix 0158 compose FE_ENTER target — EXT_HASH not ENQ.
    echo "### fman_pcd.c: F-084 compose FE_ENTER target = EXT_HASH (mutate)"

    # F-085: Suppress -Wunused-function for static functions whose callers
     # may be behind conditional code paths or fixup-anchor mismatches.
    # fman_pcd_fe_buffer_setup now called via F-072b — no __maybe_unused needed

    # F-085b: Fix -Wunused-result from kstrtouint in fe_arm engage tokenizer.
    echo "### fman_pcd.c: F-085 __maybe_unused + kstrtouint casts"

# F-061: fe_probe debugfs — dump FE pool workspace to read KG-extracted key bytes.
# The FE_ENTER ALLOCATE allocates a workspace per-frame from the FE pool.
# After exit, gen_pool_free does NOT zero the MURAM, so the KG hash result
# and extracted key bytes remain readable.  This debugfs node reads the
# first 8 u32 words from the first pool slot, capturing exactly what the
# KG silicon produced for the last classified frame — the only reliable
# way to determine the EKFC extraction byte order on LS1046A silicon.
# Idempotent: checks for existing fe_pool_off / fe_probe_show / debugfs
# registration before inserting each piece.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    : # F_061 folded into M2_4_2.py (fe_probe v6 consolidation)
fi

# F-086: Register fe_recover debugfs write node (patch 0163 Tier-1 recovery).
# F-086c: Forward-declare fman_pcd_fe_recover_fops before fman_pcd_init().
# 0163 defines the fops AFTER fman_pcd_init(); F-086 registers it INSIDE
# fman_pcd_init(). Without a forward declaration the compiler rejects it.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 << 'F086PY'
import pathlib
p = pathlib.Path('drivers/net/ethernet/freescale/fman/fman_pcd.c')
s = p.read_text()
changed = False

# F-086c: insert forward declaration before fman_pcd_init
fwd = 'static const struct file_operations fman_pcd_fe_recover_fops;' + chr(10)
init_anchor = 'struct fman_pcd *fman_pcd_init'
if 'fman_pcd_fe_recover_fops;' not in s and init_anchor in s:
    s = s.replace(init_anchor, fwd + init_anchor, 1)
    print('### fman_pcd.c: F-086c forward declaration inserted before fman_pcd_init')
    changed = True
elif 'fman_pcd_fe_recover_fops;' in s:
    print('### fman_pcd.c: F-086c forward declaration already present')
else:
    print('### fman_pcd.c: F-086c WARNING: fman_pcd_init anchor not found')

# F-086: insert debugfs_create_file("fe_recover",...) before fe_arm registration
arm_anchor = 'debugfs_create_file("fe_arm", 0600,'
recover_line = chr(9)*3 + 'debugfs_create_file("fe_recover", 0200, pcd->debugfs_dir, pcd, &fman_pcd_fe_recover_fops);' + chr(10) + chr(9)*3
if '"fe_recover"' not in s and arm_anchor in s:
    s = s.replace(arm_anchor, recover_line + arm_anchor, 1)
    print('### fman_pcd.c: F-086 fe_recover debugfs registered')
    changed = True
elif '"fe_recover"' in s:
    print('### fman_pcd.c: F-086 fe_recover already registered')
else:
    print('### fman_pcd.c: F-086 WARNING: fe_arm anchor not found')

if changed:
    p.write_text(s)
F086PY
fi

: # F-089 folded into patch 0172 (§17 static asserts + KUnit test #includes).
: # Patch-fold campaign 2026-08-30: regenerated into 0172-fman-pcd-kunit-kconfig.patch
: # (its owning patch). Compile-time asserts and KUnit test suite are copied
: # by ci-setup-kernel.sh from kernel/common/files/ and wired directly via patch 0172.

# F-080 (DELETED — folded into F-069)

: # F-076 folded into patch 0169 (atomic fe_disengage_full debugfs,
: # SDK-correct ordered teardown). Round-2 fold, see F-054's marker
: # above / F-184's marker below.

# F-068: IC key probe — extend dpaa_eth IC copy to include KG key region.
# The mainline dpaa_eth IC copy (FMBM_RICP: iciof=0, size=48B) only copies
# parser results + timestamp + hash. The KG-extracted key at IC offset 0x48
# is NOT copied. This fixup adds 32 extra bytes to the IC copy size so the
# key region appears in the DDR buffer headroom, readable via the dpaa_eth
# RX path (rx_default_dqrr -> vaddr + prs_result_offset + key_offset).
# Temporary — removed once extraction order is determined.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    echo "### dpaa_eth.c: F-068 IC key probe (HWA size extended +32B for KG key)"
fi

# F-069a: IC probe — capture RX buffer vaddr in dpaa_eth.c for ic_probe.
# Stores the DMA buffer virtual address in shared global fman_pcd_ic_vaddr
# at the top of rx_default_dqrr() so fman_pcd can dump the IC.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    echo "### dpaa_eth.c: F-069a v9 buf_base + vaddr captures\n"
fi

# F-072: capture full 8-byte KG CRC-64 hash from dpaa_eth RXHASH path.
# Reads be64_to_cpu(vaddr+hash_offset) and stores in fman_pcd_kg_hash.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_072.py" 2>&1
fi

# F-069b: IC probe debugfs node — reads buffer captured by F-069a.
# Shows 32 u32 words (128 bytes) from the DMA buffer headroom.
# NOTE (2026-08-29 patch-fold campaign): kept as an active fixup rather
# than folded into a patch. Its anchor ("static int fman_pcd_fe_probe_show")
# is added by M2_4_2.py, itself a fixup that runs after all patches --
# baking F-069b into an early patch would insert before an anchor that
# does not exist yet at patch-apply time. Confirmed by a full end-to-end
# replay of the real fixup sequence (see plans/PATCH-FOLD-CAMPAIGN-PLAN.md);
# an earlier attempt folded this and silently produced only its "extern
# declarations" sub-block (the anchor lookup returned not-found, and this
# script's own "if [ -f ... ]" wrapping does not check python3's exit
# status, so the gap went unnoticed until the full replay caught it).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    :
fi

# Strip EXPORT_SYMBOL_GPL placed before #include by F-069b v3.
# EXPORT_SYMBOL_GPL needs <linux/export.h> which isn't included yet.
# Both fsl_dpaa_fman and dpaa_eth are built-in, so the symbol resolves 

# F-071: hash_probe debugfs — read full 8-byte KG CRC-64 hash from annotation.
# Uses fman_pcd_ic_vaddr (from F-069a) and fman_pcd_hash_off (from F-070).
# NOTE (2026-08-29 patch-fold campaign): kept as an active fixup, same
# reason as F-069b above (M2_4_2.py anchor dependency) -- an earlier
# fold attempt silently produced only its "globals added" sub-block.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    :
fi

# without exporting.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: stripped EXPORT_SYMBOL_GPL (before includes)"
fi

# Suppress -Wunused-function for fman_pcd_fe_build_contexts (leftover
# from CCBS scaffold removal). The function was called from 0150 which
# F-047 removed.  Avoids -Werror build failure.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: fe_build_contexts fixed (__maybe_unused + cast) (mutate)"
fi

# F-130: Grow PCD MURAM arena 64 KiB -> 84 KiB.
# The ehash int_buf (33280 B) + two per-port pools (~9029 B each) = 51338 B
# fits in 65536 B by total bytes but fails on placement because the int_buf
# at offset 0x4c100 fragments the arena. The contiguous MURAM extent from
# 0x4ac00 to 0x60000 is 86016 B (84 KiB). Must run BEFORE F-092 (VM chain
# build) so the gen_pool is sized correctly before any allocation.
: # F-130, F-090, F-091, F-092, F-128, F-129 folded into patch 0158 (Engage-Lifecycle
: # cluster Phase A). Patch-fold campaign 2026-08-30: regenerated into
: # 0158-fman-pcd-fqid-resolution-compose.patch alongside F-107/F-122/F-125/F-139
: # via canonical per-patch-commit rebase (19 descendant commits replayed with
: # zero conflicts) + byte-exact tree-equivalence verification on fman_pcd.c.
: # See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-132: DISABLED 2026-07-29 — M2_4_3.py already frees params pages in
# fman_pcd_kg_port_disarm_fe() (fman_pcd_kg.c).  Running both causes a
# double-free panic: F-132 frees the page in the F-129 teardown block,
# then F-134's reordered disarm calls kg_port_disarm_fe which frees it
# again → gen_pool_free_owner BUG.
# Board-verified on .185 (ISO 0146): panic at fman_pcd_kg_port_disarm_fe
# → fman_pcd_muram_free(0x4b600, 256) → gen_pool_free_owner BUG.
# if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
#     python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_132.py" 2>&1
#     echo "### F-132: params page cleanup in F-129 teardown"
# fi

# F-133: REMOVED 2026-08-17. The muram_allocations diagnostic tracker
# produced a FALSE MURAM-leak signal: its free-side record removal was
# mis-anchored (by F-131's stale-offset early-return rewrite) onto the
# kexec-stale branch only, so normal fman_pcd_muram_free() of valid
# per-port objects never dropped its tracking record — muram_allocations
# over-reported (52,634 B) versus the authoritative muram_budget
# (34,992 B, stable across engage/disengage). It also nested
# muram_track_lock under pcd->lock on the stale path (latent lock
# inversion) and leaked orphaned records at teardown. It touches no
# datapath; muram_budget is the authoritative accounting. Removed
# entirely (fixup + manifest + invocation) rather than repaired, per the
# plan's "fix or remove" bar (see plan §4.2).

# F-134: Reorder __fman_pcd_fe_arm_disengage — KG disarm BEFORE MURAM free.
# Fixes the second-cycle disengage hang (bus lockup from BMI dereferencing
# freed MURAM via stale FMBM_RCCB).  Must run AFTER 0157 (typed impl).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### F-134: KG disarm before MURAM free"
fi

# F-135: Clear fe_port_armed bit on disengage.
# F-107 sets the bit for per-port engagement guarding, F-122 tests it for
# idempotency, but nothing clears it on disengage.  After engage→disengage
# the stale bit blocks re-engage: F-122 returns "already armed (idempotent)"
# without actually re-arming.  Board-verified on .106 (ISO 0242).
# Must run AFTER F-134 (which reorders the function this modifies).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### F-135: clear fe_port_armed on disengage"
fi

# F-136: Keep FE-VM chain warm across disengage/re-engage cycles.
# The F-129 teardown frees the entire chain (ehash, pool, singletons,
# enq, hash) causing arena fragmentation on re-engage (-12 ENOMEM for
# second port) and disengage hangs (BMI dereferences freed MURAM).
# Instead, keep the chain allocated — only disarm KG and free per-port
# resources.  F-092 v3 detects the existing chain on re-engage and
# skips re-allocation.  Must run AFTER F-129 (modifies its teardown).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### F-136: keep FE-VM chain warm across cycles"
fi

# F-137: Allocate per-port FE buffer pools from global FMan MURAM.
# Bypassed: the global FMan MURAM has no contiguous space for 8.4 KB allocations.
# Since F-072b/c is disabled, there is no double-allocation, and the pools fit comfortably
# within the 46 KB tail fragment of the 84 KB PCD arena.
# if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
#     python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_137.py" 2>&1
#     echo "### F-137: per-port pools from global FMan MURAM"
# fi

# F-139: Move scaffold tracking from singleton to per-port (fp->scaffold_*).
: # F-139 folded into patch 0158 (per-port scaffold tracking). See
: # F-130 marker above for the combined Phase A verification note.

: # Phase B: EHash Record Encoding & Opcode Cluster (F-140..F-157).
: # F-140, F-142, F-143, F-144, F-145, F-149, F-152, F-153, F-148, F-157
: # folded together into 0169-fman-pcd-fe-obs-canary.patch on 2026-08-30
: # (Phase B fold campaign). F-147 retired no-op revert. Settle ehash table
: # creation, dma_alloc_coherent, en_exthash_node DDR base layout, and
: # resolve revert-pairs (F-144/152 and F-145/149) into patch 0169.
: # Replayed all descendant commits with zero conflicts; verified 100%
: # byte-exact vs current on fman_pcd.c and fman_pcd.h. See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

: # F-093 folded into patch 0169 (dynamic FQID resolution, kill
: # hardcoded 0x200). Round-2 fold, see F-054's marker above / F-184's
: # marker below.

: # F-107 folded into patch 0158 (fe_port_armed bitmap engagement guard). See
: # F-130 marker above for the combined Phase A verification note.

: # F-094 folded into patch 0153 (structured fman_pcd_fe_flow_action
: # retype). Patch-fold campaign 2026-08-29: regenerated into
: # 0153-fman-pcd-fe-engage-api.patch (its owning patch) via canonical
: # per-patch-commit rebase + byte-exact tree-equivalence verification
: # against current+F_094 across the full remaining series (25 commits,
: # zero conflicts). See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

: # F-109 folded into patch 0153 (fman_pcd_fe_enq_get_offset export).
: # Phase 2 fold 2026-08-18: the fixup edit was regenerated into
: # 0153-fman-pcd-fe-engage-api.patch (its owning patch); the resulting
: # fman_pcd.c/.h are byte-identical modulo two normalized blank lines.
: # Verified: fresh-tree apply clean + tree-equivalence vs current+F_109.

: # F-096 folded into patch 0169 (fman_pcd_fe_build_contexts() call
: # during fe_arm engage, unparks FE-VM). Round-2 fold, see F-054's
: # marker above / F-184's marker below.

: # F-097 folded into patch 0169 (fman_pcd_fe_verify arm-time
: # readback gate). Round-2 fold, see F-054's marker above / F-184's
: # marker below.

: # F-098 removed 2026-08-22 (Phase 2 cleanup): dead defensive no-op.
: # Its owning patch 0135-fman-pcd-fe-context-build.patch already defines
: # fman_pcd_fe_context_build(void __iomem *ctx, ...) writing (ctx + offset)
: # with no ctx->cpu dereference, and no other patch/fixup introduces the
: # bad `struct fman_ddr_region *ctx` retype F_098 guarded against. The
: # fixup body only fired `if "ctx->cpu" in src`, which is never true in the
: # current tree, so it was a permanent no-op.

: # F-116 folded into patch 0153 (FE-VM flow-delete NULL guards).
: # Phase 2 fold 2026-08-18: the two NULL guards (fman_pcd_ehash_flow_clear_all
: # + fman_pcd_fe_flow_del) were regenerated into 0153-fman-pcd-fe-engage-api.patch.
: # Verified byte-identical vs current+F_116 across the full series (incl. F-117
: # which anchors on F-116's guarded fe_flow_del body). CI + board gated.

: # F-117 folded into patch 0169 (per-key FE-VM ehash delete,
: # fman_pcd_ehash_del_key + fe_flow_del rewrite). Round-2 fold, see
: # F-054's marker above / F-184's marker below.

: # F-118 folded into patch 0169 (fe_flow 'del <key>' unit-test hook).
: # Round-2 fold, see F-054's marker above / F-184's marker below.

: # F-125 and F-122 folded into patch 0158 (transactional engage rollback +
: # idempotent engage guard). See F-130 marker above for the combined Phase A
: # verification note.

# F-126 / F-127 DIAGNOSTICS RETIRED 2026-08-24: the F-125 engage investigation
# they instrumented is long closed (genl engage works, E25/E26/F-190/F-097).
# Removed so the per-early-return pr_err instrumentation does not ship.

# F-095 (DELETED — stub, never implemented)

fi

# F-099 RETIRED 2026-08-24: AF_XDP ZC bind pr_err instrumentation removed so it
# does not ship. (M4 ZC diagnostic; not part of the routed-offload release.)

: # F-100 folded into patch 0164 (AF_XDP attach path ZC pr_err
: # instrumentation). Patch-fold campaign 2026-08-30: regenerated into
: # 0164-dpaa1-true-zc-rx-fix-port-accessor-and-params-page.patch (its
: # owning patch) alongside F-115 via canonical per-patch-commit rebase (17
: # descendant commits replayed with zero conflicts) + byte-exact
: # tree-equivalence verification against current+F_100+F_115 on
: # af_xdp_pool_main.c. See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-101: Lower DPAA1_MIN_UMEM_CHUNK 3840→2048 for M4 ZC testing.
# VPP's af_xdp plugin creates 2048-byte UMEM chunks but the driver
# requires >=3840. Temporary — remove once VPP uses 4096-byte chunks.
python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_101.py" 2>&1
echo "### F-101: DPAA1_MIN_UMEM_CHUNK lowered to 2048"

# F-102: Add NULL guard for fq in __poll_portal_fast SDQCR path.
# The ZC datapath can produce DQRR entries with invalid context_b.
# Without this guard, fq->cb.dqrr dereferences NULL and panics.
# Temporary — remove once ZC RX path properly initializes all FQ context_b.
python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_102.py" 2>&1
echo "### F-102: NULL fq guard in QMan poll path"

# F-108: Ratelimit 'Err FD status' console spam in dpaa_eth.c
python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_108.py" 2>&1
echo "### F-108: Ratelimited Err FD status in dpaa_eth.c"

# F-103 RETIRED 2026-08-30: pure no-op (superseded 2026-07-21, F-102 protects crash path).

: # F-104 folded into patch 0109 (DPAA1 get_channels ethtool op).
: # Phase 2 fold 2026-08-18: dpaa_get_channels() + the ethtool_ops entry were
: # regenerated into 0109-dpaa-ethtool-ntuple-cc-steering-bridge.patch (its
: # owning patch — 0109 last touches dpaa_ethtool_ops). Verified byte-identical
: # to current+F_104 across the full series. CI-gated.

# F-105 / F-106 RETIRED 2026-08-24: rx_hook reject diagnostics removed so they do
# not ship. (M4 ZC datapath diagnostics; not part of the routed-offload release.)

: # F-115 folded into patch 0164 (DMA-index headroom mismatch fix).
: # Patch-fold campaign 2026-08-30: regenerated into 0164-dpaa1-true-zc-rx-fix-port-accessor-and-params-page.patch
: # alongside F-100; byte-exact vs current+F_100+F_115 confirmed on
: # af_xdp_pool_main.c. See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-062a DELETED — was a functional no-op. The sed s/pcd->fe_exit_off,/pcd->fe_mux_off,/
# never matched because the hash FE encode call uses named parameters split across
# two lines. w5 was already MUX from patch 0131.

# F-062b DISABLED — fqb=0x200 is per-port wrong.

# F-062e v3 DELETED — stripped DEALLOCATE from EXIT singleton. The NXP oracle
# (LSDK 999-layerscape-ask ~14253) explicitly sets deallocateBuffer = TRUE on
# the EXIT FE. Without DEALLOCATE, every frame through FE-VM leaks an FMan-internal
# frame buffer → BMI depletion → port-wide RX starvation after disengage.
# The original patch 0124 sets p.flags = FMAN_FE_EXIT_DEALLOCATE; which is correct.

# F-062f REVERTED — w6 missNextFE points to EXIT per NXP §7.2.

# F-062g DELETED — was a functional no-op. The sed on Transition context builder
# never matched because the pattern uses different variable naming than the actual
# patch 0146 code.

# F-062d DISABLED — ENQ ALLOCATE deallocates frame buffers QMan later needs.
#
# F-062f routes MISS→ENQ directly (bypassing EXIT).  With ENQ ALLOCATE
# active, the test was clean (engage→ping→disengage OK) but board crashed
# minutes later from background traffic — consistent with accumulated
# QMan FD corruption from ENQ deallocation.
#
# Disabling F-062d tests whether the 0x00800000 flag on ENQ is the corruption
# source.  Without it, ENQ word0 = 0x02010000 (type only, no ALLOCATE).
: 'F-062d-DISABLED'
: 'if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then'
: '    sed -i ...'
: 'fi'

echo "### fman_pcd.c: F-062d DISABLED (ENQ ALLOCATE may cause QMan FD corruption)"

# M2_4_3 RETIRED 2026-08-30: pure no-op (disabled since params page is safely kept warm per port).

# M2-4: fe_port_set lazy-allocates params page if not yet created
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    :
fi
fi

: # F-072_2 folded into patch 0169 (FmPortSetFESupport port buffer
: # setup/teardown). See the F-069 fold marker above for the combined
: # verification note.

# F-158: debugfs dump node (fe_scaffold) — ground truth on CC match-table
# layout.  STRICT_DEVMEM blocks /dev/mem MURAM reads, so this kernel node is
# the only way to see what F-148 actually wrote (key+mask) vs what the CC
# comparator reads.  Dumps group/match/AD tables for every armed port.
# Runs after F-072 (which also anchors on fe_arm_show) to keep function order.
# NOTE (2026-08-29 patch-fold campaign): kept as an active fixup rather
# than folded into a patch. F_148.py's own idempotency check for its
# struct-field addition is `if "F-148" not in src` -- a whole-file
# substring scan, not scoped to its own struct. F-158's own comment text
# (this very header, verbatim) contains the literal substring "F-148",
# so folding F-158 into an early patch made that substring present
# before F_148.py's fixup ever runs, causing it to falsely conclude its
# field was already added and skip adding it for real. Confirmed by a
# full end-to-end replay of the real fixup sequence (see
# plans/PATCH-FOLD-CAMPAIGN-PLAN.md); F_148 is itself unfolded/unmodified
# and still needs to run before this comment's "F-148" text exists.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-158 fe_scaffold debugfs dump node"
fi

: # F-159 and F-161 folded into patch 0121h (cc_pack_key EKFC 0x801c0006
: # 14-byte packing + cc_test hex dump). Patch-fold campaign 2026-08-30:
: # regenerated into 0121h-fman-cc-miss-fe-production-api.patch (its
: # owning patch) via canonical per-patch-commit rebase (52 descendant
: # commits replayed with zero conflicts) + byte-exact tree-equivalence
: # verification against current+F_159+F_161 on fman_pcd_cc.c. See
: # plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-160 RETIRED 2026-08-30: was disabled via `if false` since 2026-08-09 (F-184 AC_CC flip regression).
# F-162 (KG-direct rfpne) remains active.

# F-162 (2026-08-05, CC-Tree Rebuild Plan): F-159/F-160/F-161 all confirmed
# correct against vendor source and board dmesg, yet hwport 0x11 still goes
# totally RX-silent within a handful of frames of any cc_test install.
# Reading the vendor SDK's actual FM_PORT_SetPCD()/SetPcd() (Peripherals/FM/
# Port/fm_port.c) shows the PRS_AND_KG_AND_CC case ORs NIA_KG_DIRECT |
# physicalSchemeId into fmbm_rfpne for a port with exactly one bound scheme
# -- this project's CC-graft model exactly -- and no code path here has ever
# written it (confirmed absent from every "rfpne 0x00480200" dmesg line all
# session: the NIA_ENG_KG|NIA_KG_CC_EN bits are right, but NIA_KG_DIRECT and
# the scheme id are missing). Without it, the KeyGen falls back to the
# generic SI/match-vector scheme-selection walk instead of deterministically
# using the CC-attached scheme. Adds fman_port_set/clear_kg_direct_scheme()
# and wires them into fman_pcd_kg_port_attach_cc()/detach_cc().
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_kg.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_162.py" 2>&1
    echo "### fman_port.c/fman_pcd_kg.c: F-162 KeyGen direct-scheme addressing (NIA_KG_DIRECT)"
fi

# F-205 (T-M6-1 Phase 3 S1, 2026-08-19): dormant parser LCV-split port
# primitive. Adds fman_port_set/clear_lcv_split() with readback; no caller yet.
# MUST run after F-162 (shares its fman_port.c/h tail anchors).
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_205.py" 2>&1
    echo "### fman_port.c/h: F-205 dormant IPv4/IPv6 parser LCV-split primitive"
fi

: # F-165 folded into patch 0169 (CONT_LOOKUP scaffold override guard).
: # Patch-fold campaign Cluster 1: regenerated into 0169-fman-pcd-fe-obs-canary.patch.
: # Verified 100% byte-exact vs current on fman_pcd.c. See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-167 (2026-08-06, Task #26 follow-up, Option D): standalone FMFP_EXTC
# (FPM External Requests Control, CCSR 0x074) SYNC probe. RM §5.12.14.1
# documents this register as required by all three officially-documented
# Custom Classifier table update flows; fman_pcd_ehash_add_key() has never
# asserted it. Adds an inert-by-default debugfs node (fe_extc: cat reads
# the register, "echo sync" asserts INV0 and polls for HW to clear it) so
# the register's basic behavior can be tested standalone, without engaging
# any port. Does not touch fman_pcd_ehash_add_key() or any existing fe_*
# code path -- purely additive.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-167 fe_extc FMFP_EXTC SYNC probe (debugfs, inert by default)"
fi

# F-168/F-215: patch 0191 already contains the first-port-only RX SYNC;
# do not insert an unguarded duplicate. F-292 serializes RX/OH port accounting.
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_168.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_215.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_292.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-cc-sync-gate.py" "$(pwd)" 2>&1
    echo "### fman_port.c: RX/OH SYNC transition accounting verified"
fi

# F-169 (2026-08-06, Task #26 / T-M3-R attempt 2 follow-up): T-M3-R attempt 1
# stalled on the FE_ENTER-direct arm path with a real test-harness gap found
# -- KeyGen scheme4's EKFC was never reconfigured to match the 14-byte ehash
# table it was pointed at (stayed on its own 12-byte CC-tree format,
# 0x00180006, instead of F-163's 0x801C0006). Adds a debugfs verb
# (`fe_kg_ekfc`, `echo "set <scheme_id_hex> <ekfc_hex>" > fe_kg_ekfc`) to
# reconfigure a live scheme's EKFC via the correct disable/mutate/re-enable
# sequence keygen_scheme_setup() requires for an already-bound scheme.
# Purely additive; only fires on an explicit `set` write.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-169 fe_kg_ekfc live KeyGen scheme EKFC reconfig (debugfs)"
fi

# F-216 (2026-08-19, image 2228 panic): dual-port v6 arm produced a separate
# good-status default-FQ FD with addr==0; rx_default_dqrr phys_to_virt(0) +
# hash_offset 0x108 panicked at ffffffff80000108. Reject/log zero-address FDs
# before DMA/headroom access and strip the obsolete F-072/F-170 be64 frame-data
# diagnostic (F-170 deleted). MUST run after F-072 so it removes its capture.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_216.py" 2>&1
    echo "### dpaa_eth.c: F-216 zero-FD guard + F-072/F-170 RXHASH diagnostic removal"
fi

# F-171 (2026-08-06, T-M3-R attempt 5): every off!=0 arm this session has
# written FE_ENTER directly to FMBM_RCCB -- the deprecated topology RM
# section 7.11 says was superseded 2026-07-16. Adds a `fe_group` debugfs
# verb that wraps the existing FE_ENTER chain (fe_enter build) in a genuine
# CONT_LOOKUP group AD with an all-wildcard match row (sidesteps the CC
# compare-window layout question entirely), so RCCB gets armed with the
# RM-documented AD species instead. Purely additive; does not touch fe_arm
# or any existing fe_* verb.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-171 fe_group CONT_LOOKUP group AD wrapper (debugfs)"
fi

# F-172 (2026-08-06, T-M3-R attempt 6): F-171's fe_group always programmed
# an all-wildcard match row, which a discriminator test proved does not
# distinguish HIT from MISS (all traffic dispatches through the same path).
# Documentation review found F-158 (2026-08-01), the only prior real-key
# test of this dispatch shape, predates F-168's FMFP_EXTC SYNC fix -- so a
# real key + real participate-mask has never been tried WITH F-168 present.
# Extends fe_group's write handler to accept an explicit 16-byte key and
# 16-byte mask (falls back to F-171's wildcard default when omitted).
# Purely additive on top of F-171; no other fe_* verb touched.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-172 fe_group extended to accept explicit key+mask"
fi

# F-173 (2026-08-06, task #26): a deep read of vendor's own original,
# unmodified source (we-are-mono/ASK) found their fix/security-hardening
# branch fixing this project's exact symptom class ("byte-correct key/
# chain, never a genuine HIT") via an explicit wmb() before their ehash
# bucket-head-pointer publish -- weak-ordered ARM64 can let the pointer
# write reach visibility before the record's own field writes do, so
# FMan's independent DMA-capable walker dereferences a still-stale
# record. F-142 already fixed the adjacent cache-coherency half of this
# bug (kzalloc -> dma_alloc_coherent) but never added the ordering half.
# Adds wmb() immediately before this branch's own bucket-head publish in
# fman_pcd_ehash_add_key(), matching vendor's exact fix location/rationale.
: # F-173 folded into patch 0169 (wmb() before ehash bucket-head
: # publish). See the F-069 fold marker above for the combined
: # verification note.

# F-174: NOT WIRED IN. Built and CI-tested clean (2026-08-07) but never
# armed on a board. A same-day 2026-07-15 post-mortem (F-069) found that
# stripping DEALLOCATE from EXIT is independently suspected of CAUSING
# port-deafness (BMI internal buffer leak, per the SDK oracle: EXIT's
# deallocateBuffer=TRUE is required, not optional) -- a worse failure mode
# than the one F-174 was trying to fix, and its underlying "DEALLOCATE
# causes FD corruption" theory (F-062e) was itself later called a
# misattribution by that same post-mortem. Superseded by F-175, which
# targets the actual documented gap (missing per-flow workspace context
# block + wrong ENQ NIA encoding) instead. Kept on disk for the record;
# do not wire in without addressing the port-deafness risk first.

# F-175 (2026-08-07, T-M3-R attempt 8): a deep re-read of this project's
# own history surfaced a 2026-07-15 finding that the real NXP design is a
# two-layer machine -- static singleton FEs (EXT_HASH->MUX->ENQ->EXIT) plus
# a per-flow FE CONTEXT that hardware auto-loads into the frame's transient
# workspace on a genuine HIT. An earlier fixup, F-057, had already tried
# writing 4 bytes trailing the key inline in the ehash record and found it
# corrupts the record -- F-057 was right about that specific location, but
# for the wrong stated reason. Reading the actual SDK oracle source
# directly (the real, non-stub FmPcdCcBuildContextByFE()/
# ExternalHashTableAddKey(), not a stub found in a different, newer patch)
# resolves the disagreement: the FE context is a SEPARATELY allocated 16B
# buffer (this branch needs only MUX+ENQ, no HM/replication chain), never
# inline in the ehash record -- the record instead carries an 8-byte DMA
# pointer to it (matching the SDK's t_FmExtHashResult.contex_addr width),
# confirming F-057's fix was correct for that location and this fixup's
# byte-level field encoding (validated byte-exact against the real
# encoder) was always correct, just aimed at the wrong destination. Also
# corrects ENQ's own encoding to the board-tested vendor form (word1 =
# genuine NIA, not a raw FQID -- tried on this exact silicon 2026-07-16,
# F-073B, got one frame through before stopping). Updates both call sites
# that share fman_pcd_ehash_add_key() (the fe_flow debugfs path and the
# fdo.ko-facing kernel API) so the build stays consistent.
: # F-175, F-176, F-181, F-177 folded into patch 0169 (EHash Record
: # Encoding & Opcode Cluster Phase B). Patch-fold campaign 2026-08-30:
: # regenerated into 0169-fman-pcd-fe-obs-canary.patch. Verified
: # byte-identical vs current on fman_pcd.c and fman_pcd.h. See
: # plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-178 (2026-08-07, direct response to: "vendor's real ASK code works on
# this exact board -- what are we doing differently?"). Vendor's real
# FM_PORT_SetPCD()/SetPcd() ALWAYS ORs NIA_KG_DIRECT | physicalSchemeId
# into fmbm_rfpne for a single-bound-scheme port. F-162 already wrote and
# CI-wired the fix (fman_port_set_kg_direct_scheme()) but only ever called
# it from the abandoned attach_cc()/detach_cc() CC-graft mechanism -- the
# ACTUAL arm path every T-M3-R test has used, fman_pcd_kg_port_arm_fe()/
# _disarm_fe(), never calls it. Confirmed directly by this session's own
# dmesg on every arm: "rfpne 0x00480200", never "... | NIA_KG_DIRECT |
# scheme_id". Without it, KeyGen uses the generic SI/match-vector walk
# instead of deterministically dispatching to the CC-attached scheme --
# meaning every carefully-configured EKFC/key-format/hash_bytes_offset/
# PORT_ID value tested on "scheme 4" so far may never have been consulted
# for live traffic if the generic walk selects a different scheme.
: # F-178 and F-183 folded into patch 0169 (Cluster 1: CC-Dispatch
: # & AC_CC Topology). Patch-fold campaign 2026-08-30: regenerated
: # into 0169-fman-pcd-fe-obs-canary.patch alongside F-165, F-185, F-186,
: # and F-190. Verified 100% byte-exact on fman_pcd.c, fman_pcd_kg.c,
: # fman_pcd_internal.h, and fman_keygen.c. See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-179 (2026-08-07, follow-up while resolving <combine>/PORT_ID from
# vendor's real FMC compiler source). fm_pcd_ext.h's t_FmPcdExtractEntry has
# no dedicated union member for e_FM_PCD_KG_EXTRACT_PORT_PRIVATE_INFO, and
# vendor's fm_kg.c BuildSchemeRegs() assigns kgse_dv0/dv1 straight from the
# scheme's privateDflt0/1 fields -- meaning KG_SCH_KN_PORT_ID (EKFC bit 31)
# draws its extracted value from these same "scheme default register 0/1"
# fields. This project's own fman_keygen.c (mainline-derived, unmodified for
# this logic) populates kgse_dv0/dv1 with DEFAULT_HASH_KEY_IPv4_ADDR/
# DEFAULT_HASH_KEY_L4_PORT (0x0A0A0A0A/0x0B0B0B0B) inside the
# `if (scheme->use_hashing)` branch -- a completely unrelated mainline
# RSS-fallback mechanism. Live-read on .185 scheme 4 confirmed an exact
# byte-for-byte match. This project's own EKFC override never reprograms
# these registers, so every PORT_ID board measurement so far (the
# 2026-07-13 brute force and the 2026-08-07 16-candidate sweep) tested
# against this uncontrolled value, not a value either test accounted for --
# neither result can be trusted to rule the mechanism out. Fix: zero
# kgse_dv0/kgse_dv1/kgse_ekdv whenever this project's own EKFC override
# (scheme->ekfc) is in control, so any PORT_ID extraction reads a known
# 0x00 instead of a leftover RSS constant.
if [ -f drivers/net/ethernet/freescale/fman/fman_keygen.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_179.py" 2>&1
    echo "### fman_keygen.c: F-179 kgse_dv0/dv1/ekdv zeroed under EKFC override"
fi

: # F-182 folded into patch 0169 (ehash record opcode-slot clobber,
: # fqid source, and STATS_EN). See Phase B marker above.

# F-201 (2026-08-17): F-051 unconditionally zeroed kgse_hc immediately
# before every scheme write, clobbering the 128-FQ distribution computed by
# keygen_port_hashing_init() for all five RSS schemes.  Live .185 readback:
# schemes 0-4 all had range=0/HMASK=0 (one FQ), and 8 distinct software-
# forwarding flows all landed on CPU0.  Preserve the computed kgse_hc for RSS/
# policer schemes (next_engine 0/1); retain the clear only for CC/FE exact-match
# (next_engine 2/3). Must run after F-183 (its anchor includes F-051's block).
if [ -f drivers/net/ethernet/freescale/fman/fman_keygen.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_201.py" 2>&1
    echo "### fman_keygen.c: F-201 RSS kgse_hc preserved (128-FQ spread)"
fi

# F-209 (T-M6-1 productization step 1, 2026-08-19): carry per-scheme CCOBASE
# in the AC_CC branch. v4 cc_base_offset=0 -> byte-identical; v6 uses 1.
# MUST run after F-201 (same keygen_scheme_setup function, separate anchor).
if [ -f drivers/net/ethernet/freescale/fman/fman_keygen.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_209.py" 2>&1
    echo "### fman_keygen.c: F-209 AC_CC CCOBASE encoding (v6 row select)"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_224.py" 2>&1
    echo "### fman_keygen.c: F-224 46-byte dual-lane GEC key on AC_CC FE scheme"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_236.py" 2>&1
    echo "### fman_keygen.c/internal.h/pcd_kg.c: F-236 CC-tree dual-lane GEC opt-in (T-M6-8 VLAN-v6 V6-2)"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_238.py" 2>&1
    echo "### fman_keygen.c/internal.h/pcd_kg.c: F-238 CC-tree GEC ekfc-trigger isolating test (T-M6-8 VLAN-v6 V6-2c)"
fi

# F-239 (T-M6-8 VLAN-v6 dig, 2026-09-03): CC-tree comparator input capture
# (probe2). Must run AFTER F-216 (anchors on its normalized RXHASH block) --
# placed at the end of the fixup sequence for that reason, same rationale
# as F-236 needing F-224 to have already run.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ] && \
   [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_239.py" 2>&1
    echo "### fman_pcd.c/dpaa_eth.c: F-239 CC-tree comparator input capture (probe2, T-M6-8 VLAN-v6 dig)"
fi

# F-258 (T-M6-SP4 PPPoE parser probe, 2026-10-08): widen the F-239 probe2
# predicate from eth1-only to eth1 OR any port's contiguous PPPoE session
# frame (EtherType 0x8864), so the hard-parser question in
# plans/FDO-PPPOE-OFFLOAD-PLAN.md section 3 can be answered on the eth3
# PPPoE rig. Same synchronous, bounded, read-only copy. Anchors on F-239's
# predicate, so it must run right after it.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_258.py" 2>&1
    echo "### dpaa_eth.c: F-258 probe2 also captures PPPoE session frames (T-M6-SP4)"
fi

# F-240 (T-M6-8 VLAN-v6 dig, 2026-09-03): widen/restore a sacrificial RX
# port's BMI Internal-Context copy window (FMBM_RICP) so probe2/F-239 can
# actually reach CC_IC_KG_KEY_OFFSET. No ordering dependency on F-239 itself
# (different anchors: fman_port.c/.h + fman_pcd_cc_test.c, not fman_pcd.c/
# dpaa_eth.c) -- placed here to stay with the rest of the VLAN-v6 dig work.
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ] && \
   [ -f drivers/net/ethernet/freescale/fman/fman_port.h ] && \
   [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_240.py" 2>&1
    echo "### fman_port.c/.h/pcd_cc_test.c: F-240 RICP widen/restore for CC-comparator capture (T-M6-8 VLAN-v6 dig)"
fi

# F-241 (T-M6-8 VLAN-v6 dig, 2026-09-03): atomic probe3 verb replacing the
# multi-command F-240 sequence that measurably corrupted real eth1 traffic
# when its widen/restore window stayed open across slow interactive
# console round-trips. Must run after F-240 (widen/restore + saved-state
# arrays) and F-239 (fman_pcd_probe2_buf/valid).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ] && \
   [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_241.py" 2>&1
    echo "### fman_pcd_cc_test.c: F-241 atomic probe3 capture (T-M6-8 VLAN-v6 dig)"
fi

# F-242 (T-M6-8 VLAN-v6 dig, 2026-09-04): kgse_bmcl no-op mask fix. F-183's
# CC-dispatch write to kgse_bmch (0x10C) incidentally arms up to 4 mask
# commands (RM 5.10.3.12.4 MCS0-3/MO0-1); kgse_bmcl staying 0 (RM
# 5.10.3.12.5 BM0-3) forces their incidentally-selected target bytes to
# zero -- confirmed live as the dual-lane key's byte-42 corruption. No
# ordering dependency (anchor is in the base file, unrelated to the
# F-224/F-236/F-238 ekfc/gec block).
if [ -f drivers/net/ethernet/freescale/fman/fman_keygen.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_242.py" 2>&1
    echo "### fman_keygen.c: F-242 kgse_bmcl no-op mask fix (T-M6-8 VLAN-v6 dig)"
fi

# F-243 (T-M6-8 VLAN-v6 dig, 2026-09-04): soft-parser LCV-injection PoC.
# Ground-truth-verified bytecode (OR_IV_LCV; JMP HXS RETURN_HXS) plus
# sp_load/sp_arm/sp_disarm cc_test debugfs verbs, for the first safe
# validation step of specs/fdo-soft-parser-lcv-scheme-select.md -- does
# the injected LCV bit actually reach host-visible parse-result content.
# Must run after F-205 (pmda[]/stop_port_hwp/start_port_hwp,
# FMAN_HWP_HXS_IPV6) and F-240 (cc_test_saved_ricp array anchor).
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ] && \
   [ -f drivers/net/ethernet/freescale/fman/fman_port.h ] && \
   [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_243.py" 2>&1
    echo "### fman_port.c/.h/pcd_cc_test.c: F-243 soft-parser LCV-injection PoC (T-M6-8 VLAN-v6 dig)"
fi

# F-244 (T-M6-8 VLAN-v6 dig, 2026-09-04): soft-parser magic-byte PoC,
# replaces F-243's OR_IV_LCV bytecode with STORE_IV_TO_RA -- F-243's LCV-
# based verification is mathematically unusable (pmda[].lcv defaults to
# 0xFFFFFFFF, saturated regardless of injection). Writes an unambiguous
# 0xC3 into Parse Result byte 14 (route_type) instead. Must run after
# F-243 (replaces its cc_test_sp_poc_code32 initializer).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_244.py" 2>&1
    echo "### fman_pcd_cc_test.c: F-244 soft-parser magic-byte PoC (T-M6-8 VLAN-v6 dig)"
fi

# F-245 (T-M6-8 VLAN-v6 dig, 2026-09-04): generalizes F-243/F-244's
# sp_arm/sp_disarm from a hardcoded IPv6 HXS slot (6) to an arbitrary HXS
# slot (cc_test's `sp_arm <port> [slot]`, defaults to 6), so the F-244
# magic-byte hook can be armed on slot 0 (ETH catch-all) as a decisive
# test of whether the soft-parser trigger mechanism works at all versus
# slot 6 specifically never being live for real transit frames. Must run
# after F-243 (fman_port_sp_arm/disarm, cc_test_saved_ssa/armed anchors).
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ] && \
   [ -f drivers/net/ethernet/freescale/fman/fman_port.h ] && \
   [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_245.py" 2>&1
    echo "### fman_port.c/.h/pcd_cc_test.c: F-245 sp_arm any-HXS-slot generalization (T-M6-8 VLAN-v6 dig)"
fi

# F-246 (T-M6-8 VLAN-v6 dig, 2026-09-04): global FMan Parser soft-parser
# execution-unit enable (FMPR_RPIMAC bit 0). Live read-only check on .185
# found this register at 0x00000000 -- the soft-parser processor is
# globally OFF under mainline's init_hwp() (an optional feature mainline
# never implements), independent of any port's pmda[].ssa trigger bit --
# fully explaining F-243/F-244/F-245's identical silent result on both
# HXS slot 6 and slot 0. Traced from dpa_app's real init sequence
# (FM_PCD_Disable() before PCD/soft-parser load, fmc_execute() enables at
# the end) down through PrsEnable()/PrsDisable() to fman_prs_enable()/
# fman_prs_disable() in the real vendor SDK source. Adds
# sp_global_enable/sp_global_disable cc_test verbs. Must run after F-243
# (SP_CODE_PHYS_BASE/SP_CODE_REGION_SIZE anchors).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_246.py" 2>&1
    echo "### fman_pcd_cc_test.c: F-246 global soft-parser execution-unit enable (T-M6-8 VLAN-v6 dig)"
fi

# F-248 (T-M6-2 B2, 2026-09-15): add cc_test_install_l2() -- the bridge FDB
# L2 composite install_* variant, mirroring cc_test_install_v6pid() exactly
# (heap-allocated spec, full silicon-arming sequence: static_install ->
# get_base -> ensure_params_page -> set_cc_base -> kg_port_attach_cc_l2()
# from patch 0207). Corrects an earlier same-session mistake: this logic
# was first written directly into kernel/common/files/fman_pcd_cc_test.c,
# which turned out to be a dead orphan file never copied into any real
# kernel build (fman_pcd_cc_test.c is entirely fixup-assembled in this
# codebase, not patch- or plain-tracked-file-delivered -- confirmed by
# tracing every "install_*" sibling variant's own origin). Must run after
# patch 0185 (cc_test_install_v6pid, the anchor) and after 0206/0207
# (struct fman_pcd_cc_hw_spec.bridge_l2 / fman_pcd_kg_port_attach_cc_l2()
# must already exist in fman_pcd.h) -- and before F-247, which reuses this.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_248.py" 2>&1
    echo "### fman_pcd_cc_test.c: F-248 cc_test_install_l2 bridge L2 install variant (T-M6-2 B2)"
fi

# F-249 (T-M6-2 B2, 2026-09-15): wire cc_test_install_l2() (F-248) to point
# its CC-miss row at the live FE_ENTER root (fman_pcd_fe_root_get_offset())
# instead of always leaving miss_fe_off 0. Byte-identical when nothing has
# FDO ehash engaged yet; answers plan §8.2 (does a DA-keyed CC leaf coexist
# with ehash on the same port via CC-miss->FE_ENTER, as already proven for
# VLAN CC keys, R4c). Must run after F-248.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_249.py" 2>&1
    echo "### fman_pcd_cc_test.c: F-249 cc_test_install_l2 miss->FE_ENTER coexistence (T-M6-2 B2)"
fi

# F-250 (T-M6-2 B2, 2026-09-15/16): add cc_test_install_l2fwd() -- a §8.2b
# hypothesis test. FMan's own QMI counters prove install_l2's bare (no
# NADEN/HMTD) enqueue-only AD genuinely succeeds (fmqm_etfc tracks sent
# frames almost exactly) but the frames are never dequeued (fmqm_dtfc
# barely moves), no hardware error flagged. Re-reading this project's own
# prior silicon proofs found every previously-proven CROSS-PORT hardware
# forward went through NADEN+HMTD (the "24M+ frames" bare-enqueue
# precedent was ethtool-ntuple RX-queue steering, same-port/CPU-consumed,
# not a genuine cross-port EGRESS forward). install_l2fwd chains the same
# bridge_l2 key through a minimal IPV4_FORWARD HMTD via NADEN to test
# whether that's the missing piece. Must run after F-248/0207.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_250.py" 2>&1
    echo "### fman_pcd_cc_test.c: F-250 cc_test_install_l2fwd NADEN+HMTD hypothesis test (T-M6-2 B2)"
fi

# F-251 (T-M6-2 B2, 2026-09-16): fman_pcd_cc_seq_dump()'s match-table dump
# hardcoded print length as num_keys*32 (assumes the default 16B key+mask
# pair) -- wrong for a bridge_l2 tree (2*15=30B/row), read 2 bytes past
# the real match record. Fixed to use the tree's own key_size. Also adds
# the AD-table dump the cc_test debugfs read node never had -- the
# missing oracle for directly verifying what a CC leaf's enqueue action
# actually contains in hardware (fqid/NIA/NADEN bits) versus what the
# software believes it wrote, needed to keep chasing §8.2b (F-250's
# NADEN+HMTD hypothesis was directly tested and refuted; the
# enqueue-succeeds-dequeue-fails mystery survives).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_251.py" 2>&1
    echo "### fman_pcd_cc.c: F-251 AD-table dump + match-table print-length fix (T-M6-2 B2)"
fi

# F-247 (T-M6-2 B2, 2026-09-15): extend probe3 (F-241) with mode 2 for the
# bridge FDB L2 composite (PORT_ID|DA|SA|ETYPE), reusing cc_test_install_l2()
# (F-248, corrected from the original patch 0206/0207 attempt) the same way
# modes 0/1 reuse cc_test_install_v6()/cc_test_install_v6pid(). Answers plan
# §8.1's read-only comparator-window question for the L2 case. Must run
# after F-241 (probe3 must already exist) and after F-248 (cc_test_install_l2
# must already exist).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_cc_test.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_247.py" 2>&1
    echo "### fman_pcd_cc_test.c: F-247 probe3 mode 2 bridge L2 comparator capture (T-M6-2 B2)"
fi

# F-254 (Phase 1 churn gate, 2026-10-06): fman_pcd_ehash_del_key() rewrote a
# live chain's 48-bit next pointer as two stores and freed the record with no
# FMFP_EXTC[INV0] SYNC. With idle aging deleting records under traffic, the
# churn gate stalled FMan RX twice in 91 cycles (FMFP_PS STL, cold boot only);
# without deletes it ran 141 cycles clean. One 64-bit store + SYNC before free
# (RM S5.12.14.1, vendor ExternalHashTableDeleteKey + FmPcdHcSync).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_254.py" 2>&1
    echo "### fman_pcd.c: F-254 ehash delete atomic unlink + SYNC before free"
fi

# F-255 (T-M6-2 B1, 2026-10-07): per-port FE key profiles. A port has one
# KeyGen scheme, so one key format and one per-port ehash table; until now
# both were hardwired to the 46-byte dual-lane routed key (F-224/F-225).
# ROUTED (default, unchanged) and L2_DA (6-byte destination MAC, EKFC
# MACDST, no GEC) for bridge offload; later offloads add profiles.
# Dormant until fdo.ko engages a port with L2_DA.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_255.py" 2>&1
    echo "### fman_pcd/keygen: F-255 per-port FE key profiles (ROUTED, L2_DA)"
fi

# F-256 (Phase 1 churn gate, 2026-10-07): stall #3 was an eth4 RX task's DMA
# bus error (FMDM_TCID port 0x11 TNUM 87, addr 0x2e_000008f7) that the kernel
# handled at dev_dbg only, and F-254 freed records even after a delete SYNC
# timed out (use-after-free risk, evidence lost). Log bus errors; keep and
# log records whose delete SYNC timed out. Logging/leak only. After F-254.
if [ -f drivers/net/ethernet/freescale/fman/fman.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_256.py" 2>&1
    echo "### fman.c/fman_pcd.c: F-256 DMA bus-error logging + keep records on SYNC timeout"
fi

# F-257 (Phase 1 churn gate hygiene, 2026-10-08): fman_pcd_ehash_add_key()
# allocates a 16-byte DMA-coherent FE context per flow (F-175) and only
# flow_drain() freed it, so every single del_key() leaked one: fdo.ko
# DESTROY, idle aging, and the evict-before-insert of patch 0219. The
# context now goes with the record, after the delete SYNC; the F-256
# SYNC-timeout path keeps both. Resource leak only, NOT a stall fix:
# stalls #4 and #5 occurred on F-254+F-256 builds. After F-256, whose
# delete tail it anchors on. bin/test-ehash-delete.py checks the final
# del_key()/flow_drain() after F-264 below.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_257.py" 2>&1
    echo "### fman_pcd.c: F-257 ehash delete frees the F-175 flow context after SYNC"
fi

# F-259 (T-M6-SP4 logical-ingress key, 2026-10-08): the routed FE ehash key
# grows 46 -> 50 bytes with the ingress L2 context (outer VID via GEC VLAN1,
# PPPoE session ID via GEC PPP, both validated so 0 when absent), so a VLAN-pop
# or PPPoE-decap record can only match frames that carry that tag/session
# (the F-258 probe proved PPPoE and plain frames produced identical 46-byte
# keys). Introduces FMAN_PCD_FE_ROUTED_KEY_SIZE in include/linux/fsl/fman_pcd.h
# for every routed table and key buffer; fdo.ko static_asserts against it.
# After F-224 (keygen anchor), F-255 (profile table) and the 0194/0198 ACL
# bridges.
if [ -f drivers/net/ethernet/freescale/fman/fman_keygen.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_259.py" 2>&1
    echo "### fman_keygen.c/fman_pcd.c/dpaa: F-259 routed FE key 50 bytes (VID + PPPoE SID)"
fi

# F-260 (T-M6-SP4 PPPoE decap record, 2026-10-08): the inline ehash record
# emitter learns the vendor STRIP_PPPoE_HDR (0x14) opcode behind a new L2-edit
# flag FMAN_PCD_VLANF_PPPOE_STRIP: front half 04 11 12 (VID 0), then 0x14 with
# its stats pointer on the owned 0216 scratch block, before TTL/NAT and the L2
# rebuild. Dormant until fdo.ko sets the flag (fdo.pppoe_offload, default off).
# After F-259 and the 0209/0215/0216 emitter patches.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_260.py" 2>&1
    echo "### fman_pcd.c/fman_pcd.h: F-260 ehash STRIP_PPPoE_HDR (0x14) emitter"
fi

# F-261 (T-M6-SP4 PPPoE encap record, 2026-10-08): the emitter learns the
# vendor INSERT_PPPoE_HDR (0x43) behind FMAN_PCD_VLANF_PPPOE_INSERT: front
# half 04 11 12, TTL/NAT, 0x43 {stats_ptr, ver1|type1|code0|session}, then
# INSERT_L2 with EtherType 0x8864; session ID via the new pppoe_sid field in
# fman_pcd_fe_flow_action/fman_pcd_vlan_params; ENQUEUE mtu 0xffff
# (fragmentation disabled, no frag pool) on these records only. Dormant
# until fdo.ko sets the flag (automatic on an engaged port; fdo.pppoe_offload
# kill switch).
# After F-260.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_261.py" 2>&1
    echo "### fman_pcd.c/fman_pcd.h: F-261 ehash INSERT_PPPoE_HDR (0x43) emitter"
fi

# F-262 (T-M6-SP4 hardware MTU check + IP fragmentation, 2026-10-08, revised
# 2026-10-09): vendor PREEMPTIVE_CHECKS (0x05) first + sealed {mtu_offset,
# TX_VALIDATE|DFBIT_HONOR(v4)}, ENQUEUE mtu = egress MTU, bpid = dedicated
# fragmentation pool, word2 = a 32-byte frag-info block (frag_options 0x000c)
# in the owned FE MURAM reservation; plus fman_port_adv_offload(), the vendor
# RX-port triple (params-page OFFLOAD_SUPPORT_EN, RCMNE 0x0e, RFENE 0x22)
# applied at port engage and restored at disengage - without it the
# microcode fragmenter emits one fragment per frame and kills port RX after
# 11 frames (silicon, 2026-10-09). Only on records with the new egress_mtu
# set (fdo.ko: route MTU < ingress port MTU; IPv6 in hardware by default,
# kept in software by the global fdo.ipv6_hw_frag=0 kill switch); all other
# records byte-identical. After F-261.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_262.py" 2>&1
    echo "### fman_pcd.c/fman_port.c: F-262 ehash PREEMPTIVE_CHECKS (05) + frag pool/MURAM + RX-port adv-offload"
fi

# F-263 (A6 churn stall root cause, 2026-10-09): delete F-143's memcpy of the
# en_exthash_node template into the first 16 bytes of each DDR bucket array.
# That is bucket 0: the walker read it as a bucket head (key_size<<32 |
# bswap32(table_base_lo), e.g. 0x32000008f7) and DMA'd it -> FMan DMA bus
# error, eth3/eth4 RX dead. One packet hashing to bucket 0 triggered it
# (reproduced on .185). The node is read from MURAM (IC.CCBASE); the template
# stays in t->ad. After F-262.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_263.py" 2>&1
    echo "### fman_pcd.c: F-263 ehash bucket 0 no longer overwritten by the node template"
fi

# F-264 (control-plane scaling, 2026-10-10): ehash flows indexed by bucket
# (t->bidx[mask + 1]), so del_key() (also F-219's evict-before-insert on every
# add) and fman_pcd_fe_flow_get_stats() walk one collision chain instead of
# every flow. nf_flowtable polls the stats of every hardware flow each gc
# pass: the whole-list scan under fe_lock was O(N^2) per pass, and at 2048
# flows kworkers piled up on fe_lock; at 8192 inserts stopped (.185, image
# 1723). F-265 demotes the two per-insert log lines (F-177 SYNC success,
# F-148 cosmetic warning) that 40k inserts/s would turn into a log storm.
# The delete harness runs after F-267. After F-263.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_264.py" 2>&1
    echo "### fman_pcd.c: F-264 ehash bucket index (O(chain) key lookups)"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_265.py" 2>&1
    echo "### fman_pcd.c: F-265 per-insert log lines demoted"
fi

# F-266 (control punt, 2026-10-15; TTL 2026-10-20): with offload_delay_ms=0
# the FE swallows FIN/RST of offloaded TCP flows (conntrack keeps them
# ESTABLISHED for ~7300 s), drops IPv4 TTL 1 with no ICMP and rewrites IPv6
# hop limit 1 -> 0 and 0 -> 255. Adds fman_port_sp_attach() and exported
# fman_pcd_ctl_punt_set(): load the vendor soft-parser program
# (specs/reference/fdo-sp/ctl_punt.xml; tcp.flags & 7, TTL/hop <= 1 ->
# NIA/HPNIA 0x500002, BMI enqueue to the default FQ) at parser byte 0x40 with
# FMPR_RPIMAC[PEN] cleared and readback, then attach the port's TCP (slot 10)
# and IPv4/IPv6 (slots 5/6) HXS. fdo.ko tcp_ctl_punt/ttl_punt (default 1) arm
# ROUTED-engaged ports. After F-265.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_266.py" 2>&1
    echo "### fman_pcd.c: F-266 control punt (TCP SYN/FIN/RST, TTL/hop limit)"
fi

# F-267 (control-plane memory, 2026-10-16): ehash flow records and their F-175
# FE contexts come from one per-table dma_pool (512-byte self-aligned blocks,
# context at +320) instead of two page-rounded dma_alloc_coherent() calls
# (~9 KiB MemAvailable per flow on .185, 2026-10-13). Remaining per-insert
# log lines (F-219 eviction, F-197 FQID fallback, F-251 drop trace) go to
# debug. bin/test-ehash-delete.py runs after F-269. After F-266.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_267.py" 2>&1
    echo "### fman_pcd.c: F-267 ehash record pool + per-insert logs demoted"
fi

# F-268 (T-M6-2 B7b, 2026-10-19): FMAN_PCD_VLANF_BRIDGE makes a VLAN pop/push
# record a bridge record: no TTL/hop-limit decrement and ENQUEUE mtu 0xffff
# (vendor fill_bridge_actions), on the routed 04 11 12 [42] 41 01 chain.
# Bridge records without POP/PUSH or with L3 edits are refused. Records
# without the flag are byte-identical. Dormant until fdo.ko sets it. After F-267.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_268.py" 2>&1
    echo "### fman_pcd.c: F-268 bridge VLAN pop/push records"
fi

# F-269 (ehash collision chain, 2026-10-20): microcode 210.10.1 follows a
# bucket's chain only through vendor cumulative nodes (byte0 0x80, NEXT 0x20,
# count, key stride, pointer offset, next node BE at +4, keys at +12), never
# from a record's next pointer: on .156 every bucket head hit and every record
# behind one missed (472/472). A bucket with one flow points at its record; a
# bucket with more is rebuilt copy-on-write from t->bidx into nodes from a
# per-table 'fman_ehash_cu' dma_pool, published by one head store after
# wmb(), and the replaced nodes are freed after the F-254 SYNC (kept on the
# F-256 timeout). Then bin/test-ehash-delete.py runs the real publish, SYNC,
# drain, del_key and add_key publish tail against a model of the microcode
# walker and fails the build, before the kernel compile, if reachability,
# node layout or SYNC-before-free ordering regress. After F-268.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_269.py" 2>&1
    echo "### fman_pcd.c: F-269 ehash cumulative-node buckets"
    # F-271 (R7 step 1): SYNC retry + timeout counters; the harness below
    # models it. After F-269.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_271.py" 2>&1
    echo "### fman_pcd.c: F-271 ehash SYNC retry and counters"
fi

# F-270 (engaged-port oversize wedge, 2026-10-22): plain routed ehash records
# wrote ENQUEUE mtu 1500 with no frag pool; with the F-262 RX-port triple the
# first IP packet above 1500 bytes wedged the ingress port RX-deaf (.185, UDP
# payload 1473 at MTU 2500). Write EN_EHASH_DISABLE_FRAG 0xffff instead;
# F-262 still overwrites it with the egress MTU on records that need a
# hardware MTU check. After F-269.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_270.py" 2>&1
    echo "### fman_pcd.c: F-270 ehash ENQUEUE mtu 0xffff without MTU check"
fi

# F-272 (G2 PPPoE over VLAN, 2026-10-29): INSERT_VLAN_HDR carries the running
# L2 EtherType (0x8864 after INSERT_PPPoE_HDR, vendor create_vlan_ins_hm()),
# not the flow's IP EtherType. Byte-identical without 0x43. After F-261.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_272.py" 2>&1
    echo "### fman_pcd.c: F-272 VLAN insert inner EtherType after PPPoE insert"
fi

# F-273 (WGFP gate 2, 2026-11-04): export a reader for the F-271
# ehash_sync_wedged counter so WGFP can detect an unsynced delete. After F-271.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_273.py" 2>&1
    echo "### fman_pcd.c: F-273 ehash_sync_wedged reader export"
fi

# F-274 (WGFP gate 3, 2026-11-04): fman_port_disable() returned 0 on a BMI/QMI
# drain timeout; return -EBUSY like the SDK. Callers audited (see F_274.py);
# af_xdp_pool attach and 0163 recover re-enable the port on failure.
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_274.py" 2>&1
    echo "### fman_port.c: F-274 fman_port_disable reports drain timeout"
    # F-308: runtime RX start margin for FDO adaptive alignment (needs F-274).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_308.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-rx-margin.py" "$(pwd)" 2>&1
    echo "### fman_port.c: F-308 rx start margin harness passed"
fi

# F-309: WireGuard MAX_QUEUED_PACKETS 1024 -> 4096. The decrypt ring overflowed
# in bursts (silent DEAD drops, ~1-2 % loss) and capped downloads near 1.9 Gbit/s.
if [ -f drivers/net/wireguard/messages.h ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_309.py" 2>&1
    grep -q 'MAX_QUEUED_PACKETS = 4096' drivers/net/wireguard/messages.h
    echo "### wireguard: F-309 MAX_QUEUED_PACKETS 4096"
fi

# F-277: do not mutate KeyGen/parser state when F-274 reports a failed
# RX-port disable in the F-211 IPv6 arm path.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_kg.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_277.py" 2>&1
    echo "### fman_pcd_kg.c: F-277 abort v6 arm on port-disable error"
fi

# F-278: PCD release is a void devm action and cannot veto live teardown.
# PCD init is the last probe step; forbid sysfs unbind of the built-in parent.
python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_278.py" 2>&1
echo "### fman.c: F-278 suppress FMan sysfs unbind"

# F-279: tc-flower (0198) and ntuple (0194) keep ehash owners whose delete
# failed instead of freeing them; dpaa/mac sysfs unbind suppressed so the
# netdev-freeing dpaa_remove() cannot drop retained owners.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_279.py" 2>&1
    echo "### dpaa: F-279 flower/ntuple delete ownership"
fi

# F-280: shared ehash records carry an owner (FDO/flower/ntuple/WGFP) so one
# subsystem cannot evict or delete a key another still tracks. After F-279.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_280.py" 2>&1
    echo "### fman_pcd/dpaa: F-280 ehash owner classes"
fi

# F-281: fman_port has no .remove but devm-maps its BMI/QMI registers, which
# the MAC and PCD keep using; forbid sysfs unbind of the built-in port driver.
if [ -f drivers/net/ethernet/freescale/fman/fman_port.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_281.py" 2>&1
    echo "### fman_port.c: F-281 suppress FMan port sysfs unbind"
fi

# F-282: lab-only ehash SYNC timeout injection (ehash_sync_inject countdown,
# default 0). The real INV0 SYNC still completes; only the outcome is
# reported as a timeout. After F-273 and the ehash harness.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_282.py" 2>&1
    echo "### fman_pcd.c: F-282 ehash SYNC timeout injection (default off)"
    # F-283: opt-in passive telemetry for real INV0 SYNC latency and state.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_283.py" 2>&1
    echo "### fman_pcd.c: F-283 ehash SYNC timing telemetry (default off)"
fi

# F-284: link the opt-in Host-Command SYNC probe (fman_pcd_hc.c, staged from
# kernel/common/files). Inert until "init" is written to fman_pcd/<N>/hc.
if [ ! -f drivers/net/ethernet/freescale/fman/fman_pcd_hc.c ] ||
   [ ! -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### F-286: FATAL: FMan PCD and HC sources are required for FDO ownership"
    exit 1
fi
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd_hc.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_284.py" 2>&1
    echo "### fman_pcd: F-284 HC SYNC probe linked (default off)"
    # F-285: only use HC SYNC as a second ehash barrier when explicitly
    # enabled; unavailable/uninitialized HC fails closed in F-269.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_285.py" 2>&1
    echo "### fman_pcd: F-285 opt-in production ehash HC barrier"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_286.py" 2>&1
    echo "### fman_pcd: F-286 identified FE record ownership"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_287.py" 2>&1
    echo "### fman_pcd: F-287 debugfs and keyless ownership guards"
    # F-288: telemetry only (F-177 insert SYNC timeouts, F-269 poison clears).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_288.py" 2>&1
    echo "### fman_pcd: F-288 insert SYNC timeout and poison-clear counters"
    # F-289: FE disengage reports errors; unresolved state blocks re-engagement.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_289.py" 2>&1
    echo "### fman_pcd: F-289 FE disengage error propagation and retained-state engage gate"
fi

# F-275: retry a transient AF_XDP detach failure without dropping the XSK
# pool/netdev references. The DPAA callback returns -EAGAIN before teardown
# when the RX port cannot yet be disabled.
if [ -f net/xdp/xsk_buff_pool.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_275.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_276.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-xsk-detach-retry.py" \
        "${GITHUB_WORKSPACE}/kernel/common/files/drivers/net/ethernet/freescale/dpaa/af_xdp_pool/af_xdp_pool_main.c"
    echo "### AF_XDP detach: F-275 retry with F-276 BMan drain retention"
fi

: # F-184 folded into patch 0169 (fe_obs_enq_one list_del arm-panic
: # fix -- fe_obs itself is native 0169 content, so this bug fix
: # belongs with it). This closes round 2 of the patch-fold campaign:
: # F-054, F-076, F-093, F-096, F-097, F-117, F-118, F-184 -- all
: # confirmed mutually independent and independent of round 1 via a
: # batch dry-run, then folded together with round 1's F-069/F-072_2/
: # F-173 into one combined 0169 patch, applied in
: # exact real ci-setup-kernel.sh execution order. F-069b, F-071, and
: # F-158 were tried in this same batch and reverted (see F-069's
: # marker above); they remain active fixups just below (F-158's own
: # marker sits at its usual position further down). 11 descendant
: # commits (0170/0171/0172/fixes-120/fixes-130) replayed with zero
: # conflicts; byte-exact vs current+all-12-fixups (real order,
: # M2_4_2/F-069b/F-071/F-148/F-158 correctly present as active
: # fixups) confirmed on fman_pcd.c. See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-185 (2026-08-12, E23): vendor-faithful CC dispatch -- AC_CC mode +
# VARIANT B en_exthash_node at RCCB (the NXP ASK SDK production path;
# user-approved direction). Ghidra re-analysis decoded the 210.10.1 CC
# engine: the single AD-type extraction site (c600001e >>30 @ w1857,
# br_tbl[0xf000]) routes type-1 (CONT_LOOKUP) into the enhanced
# external-hash machine, which parses the 16B AD as an en_exthash_node
# VARIANT B (field widths proven by the microcode's own extraction
# census; .106 production row tcp4 4e400008 eb700100 0402080f 00480308
# decodes it 4 independent ways). ROOT CAUSE of F-183's no-HIT/no-MISS/
# no-delivery: the RM-8.7.4.1 group AD parses as a garbage node
# (miss_action DONE, keysize 0, table_base = MURAM offset misread as
# DDR, pool out of range) -> every frame terminated with no disposition.
# The historical AC_CC stalls (0118 iter-48, Path A 08-10) were
# invalid-CONTENT stalls (bare FE_ENTER = node with table_base=0, pool=0
# -> pool-0 wait), not invalid-MODE: .106 runs AC_CC 0x8x000006 ccbs=0
# on this identical blob in production. 6 blocks / 3 files: (1) engage
# scaffold writes the node at gro (needs fe_ehash table + fe_int_buf
# pool; falls back to F-183's numKeys=0 miss-enq group without them),
# (2) fman_pcd_fe_node_set_miss_nia() setter, (3) internal.h decl,
# (4) arm_fe next_engine 2->3 + cc_bits_sel=0 (vendor AC_CC, ccbs=0),
# (5) miss-NIA commit NIA_ENG_KG|NIA_KG_CC_EN|NIA_KG_DIRECT|scheme_id
# (byte-exact the .106 0x0048030x encoding) before the EXTC SYNC,
# (6) ENGAGED dmesg. HIT = DDR entry opcode script ENQUEUE_PKT ->
# param.fqid (F-181/F-182 records); MISS = word3 NIA -> KG-direct
# re-entry -> scheme fqb -> kernel. Anchored on F-183/F-184 outputs.
: # F-185, F-186, F-190 folded into patch 0169 (Cluster 1: CC-Dispatch
: # & AC_CC Topology). Patch-fold campaign 2026-08-30: regenerated
: # into 0169-fman-pcd-fe-obs-canary.patch. Verified 100% byte-exact on
: # fman_pcd.c, fman_pcd_kg.c, fman_pcd_internal.h, and fman_keygen.c.
: # See plans/PATCH-FOLD-CAMPAIGN-PLAN.md.

# F-187 (2026-08-12, E26 follow-up): free the fe_hashfe miss-result
# allocations on hash free. fman_pcd_fe_hash_build() allocates
# pcd->miss_res_off (16 B MURAM t_ExtHashResult) + pcd->miss_ctx (256 B
# DMA) per build; fman_pcd_fe_hash_free() returned only the FE object to
# the pool and never freed them. Measured on .185 (muram_budget): exactly
# +16 B MURAM per build/clear cycle, linear across cycles (the 256 B DMA
# leaks alongside, invisible to the MURAM budget). The minimal arm (no
# hashfe build) leaks 0, isolating the defect to this pair. The hash FE is
: # F-187 folded into patch 0169 (free miss_res_off and miss_ctx in
: # fe_hash_free). Patch-fold campaign 2026-08-30: regenerated into
: # 0169-fman-pcd-fe-obs-canary.patch. Verified byte-identical to current+F_187 on fman_pcd.c.

# F-188 (2026-08-12, P0-2 production-path audit): align the production
# genl/flowtable path with the E25/E26-verified 14-byte mechanism. Three
# stale bits guaranteed no production HIT: (1) __fman_pcd_fe_build_vm_chain
# created the ehash table with key_size 13 + fman_pcd_fe_engage armed EKFC
# 0x001C0006 (13-byte, no PORT_ID) while records are 14-byte
# (FDO_FE_KEY_SIZE=14) -> comparator/bucket never agree; (2) the record
# target FQID was action->enq_off, fed by fdo.ko's
# fdo_hw_get_enq_fe_off() = the ENQ FE MURAM offset (invalid FQID);
# (3) fdo_fe_build_key wrote k[0]=key->port_id (hw port 0x11) but the
# silicon's PORT_ID extraction reads the zeroed dv default 0x00 (fixed by
# a direct OOT edit to kernel/fdo/oot-modules/fdo/fdo_flow_offload.c).
# Fixes: ehash_key_sz 13->14, fe_engage EKFC -> 0x801C0006, fe_flow_add
# target -> fman_pcd_resolve_miss_fqid(pcd, hw_port_id) (own-port RX
# FQID, same source as the miss path). The genl engage itself already
# reaches the F-185/F-186 arm (verified live: ENQUE node + own-port miss
# fqid + dv0/dv1=0); the nft flowtable offload additionally needs active
# conntrack on the board (nf_conntrack_count was 0) -- separate item.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-188 production-path alignment (14-byte key + own-port flow target)"
fi

# F-189 (2026-08-14, EHASH-DUAL-FIX Phase 1.1): stats-enabled fe_flow insert
# ('add stats' form) + bucket pad readback in fe_ehash_stats. Investigative
# instrument for the Phase 3 board session -- dispatch-independent compare
# discriminator. Anchored on the exact post-F-188 derived state.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-189 stats-enabled flow insert (EHASH-DUAL-FIX Phase 1.1)"
fi

: # F-190 folded into patch 0169 (en_exthash_node at root AD). See
: # Cluster 1 marker above.

# F-192 / F-194 / F-196 DIAGNOSTICS RETIRED 2026-08-24: the E2/flow-add
# investigation they instrumented is closed (F-195/F-197 production path proven,
# M3 HIT gate passed). Removed so the read-only workspace/flow-add/resolver
# logging does not ship.

# F-193 (STRUCTURAL, was a diagnostic): hoists the own-port fallback FQID into a
# local `target_fqid` and passes it to fman_pcd_ehash_add_key(). KEPT — F-198's
# hardware TX terminal depends on this variable (hit_fqid = tx_fqid || target_fqid).
# All diagnostic logging removed; behavior identical to the original inline resolve.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-193 target-fqid hoist (structural prerequisite for F-198)"
fi

# F-197 (2026-08-15): when the populated params-page FQID is zero, use
# the unique non-zero base FQID of a used KeyGen scheme bound to this port.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-197 same-port KeyGen target-FQID fallback"
fi

# F-198 (2026-08-15, T-M7-2 S1): hardware TX terminal. When the OOT caller
# supplies a per-egress-interface TX FQ + routed L2 rewrite, the FE record
# emits INSERT_L2_HDR(0x41) + ENQUEUE_PKT(0x01) to that TX FQ (direct-to-wire);
# otherwise it keeps F-197's own-port RX-FQID reinjection terminal. Must run
# after F-094 (struct), F-181/F-182 (record writer), and F-188 (flow_add).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-198 hardware TX terminal (INSERT_L2_HDR + ENQUEUE_PKT)"
    echo "### fman_pcd.c: F-228 key-addressed per-flow stats getter (T-M8-3)"
fi

# F-199 (2026-08-16, T-M7-2 S4): per-egress no-confirm TX FQ. Adds a
# FQ_TYPE_TX_NO_CONFIRM dpaa_fq with SDK-validated context_a=0x9a000000c0000000
# (supersedes 0x1c00000080000000), exports dpaa_alloc_offload_tx_fq(), and
# leaves the kernel's normal confirm-enabled TX FQs untouched. Offload uses
# WQ6 to share best-effort service with kernel TX, not absolute-priority WQ0.
# fdo.ko caches one FQ per output netdev.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_199.py" 2>&1
    echo "### dpaa_eth: F-199 per-egress no-confirm offload TX FQ"
fi

# F-200 (2026-08-16, T-M7-2 S3): UPDATE_TTL(0x21) for routed IPv4. Prepends the
# TTL-decrement opcode (+4B zero DSCP param) ahead of INSERT_L2_HDR so the FE
# decrements TTL and fixes the IPv4 checksum in hardware. IPv4 only; must run
# AFTER F-198 (extends its TX branch).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-200 UPDATE_TTL routed-IPv4 opcode"
fi

# F-202 (2026-08-17): production fman_pcd_fe_flow_add/del violated the
# fman_pcd_ehash_{add,del}_key contract requiring pcd->fe_lock. nft's async
# nf_ft_offload_del workqueue raced per-key delete against duplicate delete /
# clear / drain and panicked in list_del with LIST_POISON2. Serialize the
# production wrappers and make an already-removed key idempotent.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-202 production ehash flow lifecycle serialization"
fi

# F-203 (2026-08-17): order-1 (8 KiB) DPAA RX buffers.  The mainline
# order-0/4K pool caps one contiguous RX frame at ~3.6K even though the
# mEMAC/FMan port allows 9600; oversized frames hit FM_FD_ERR_PHYSICAL and
# wedge RX.  Make RX pool alloc/free order-aware (DPAA_BP_ORDER=1) while
# leaving TX-SGT/XDP-copy scratch pages order-0.  Keeps jumbo-ish frames
# contiguous and eligible for FDO FE HW offload (unlike RX SG).
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_203.py" 2>&1
    echo "### dpaa_eth.c: F-203 order-1 8KiB RX buffers (contiguous jumbo)"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_222.py" 2>&1
    echo "### dpaa_eth.c: F-222 revert DPAA_BP_ORDER 1->0 (order-1 wedges RX under load)"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_227.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_317.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f227-fixup.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f317-fixup.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-dpaa-tx-cleanup.py" "$(pwd)" 2>&1
    echo "### dpaa_eth.c: F-227 guard and F-317 IC probe retirement host-model verified"
fi

# F-229 (issue #45, 2026-08-22): the GPY115C-reported link on a 1G RJ45
# port flaps under sustained LAN->WAN forwarding when pause resolves OFF.
# After PHY attach, force symmetric 802.3x pause only for SGMII links; leave the
# eth3/eth4 10G XGMII FDO FE offload path unchanged.
if [ -f drivers/net/ethernet/freescale/dpaa/dpaa_eth.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_229.py" 2>&1
    echo "### dpaa_eth.c: F-229 force symmetric pause on 1G SGMII links (issue #45)"
fi

# F-204 (T-M6-1 Phase 2a, 2026-08-19): additive, v4-byte-identical ehash
# table selector. Adds action->table_idx (0=v4, 1=dormant v6) without
# overloading hw_port_id — F-195's own-port miss-FQID semantics stay intact.
# MUST run after F-198 (final action struct), F-194/F-202 (final flow-add body).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c/h: F-204 explicit ehash table_idx selector (v4=0, v6=1)"
    echo "### fman_pcd.c: F-218 v6 flow_del selects table1 by 38-byte key length"
    echo "### fman_pcd.c: F-220 per-port routed-IPv4 ehash table lifecycle foundation"
    echo "### fman_pcd.c: F-221 repoint v4 node/add/del to per-port table"
    echo "### fman_pcd.c: F-225 v4 ehash key_size 14->46 (dual-lane GEC key)"
fi

# F-298 updates the CGR wrapper introduced by F-297.
if [ -d drivers/soc/fsl/qbman ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_296.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-dpaa-lifetime.py" "$(pwd)" --verify-qbman-portal-guard 2>&1
    echo "### QBMan: F-296 portal sysfs unbind guards verified"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_297.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_298.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_299.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_300.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_303.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_305.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_306.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_319.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-qman-cgr-update.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-qman-cgr-owner.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-qman-cgr-containment.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-qman-mc-timeout.py" "$(pwd)" --check-retire-snapshot 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-qman-mc-timeout.py" "$(pwd)" --check-verb 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-qman-mc-timeout.py" "$(pwd)" --check-shutdown-responses 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-qman-mc-timeout.py" "$(pwd)" 2>&1
    echo "### QMan: F-297/F-298/F-300/F-319 CGR, MC timeout, and shutdown host gates passed"
fi

if [ -f drivers/crypto/caam/qi.c ]; then
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_301.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_302.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_304.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_318.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-caam-qi-ownership.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-caam-qi-ownership.py" "$(pwd)" --check-eqcr 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-caam-qi-ownership.py" "$(pwd)" --check-crypto 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-caam-qi-ownership.py" "$(pwd)" --check-init 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-caam-qi-ownership.py" "$(pwd)" --check-release 2>&1
    echo "### CAAM QI: F-301/F-302/F-304/F-318 targeted host tests passed"
fi

# F-210/F-211/F-212 (T-M6-1 IPv6 productization steps 2-4, 2026-08-19):
# default-OFF, byte-identical-for-v4 production plumbing for the silicon-proven
# dual-family dispatch recipe. F-210 writes table1's vendor node at gro+16;
# F-211 arms/binds the v6 scheme with mv=V6BIT + CCOBASE=1 and narrows v4's
# mv to V4BIT; F-212 applies/restores the parser LCV split. All three are gated
# by fsl_dpaa_fman.v6_enable=0 (default; 0644 sysfs knob); fdo.ko v6 preflight remains separately
# -EOPNOTSUPP until the board gate passes. MUST run after F-204 (table1 selector),
# F-205 (LCV primitive), F-209 (AC_CC CCOBASE), F-185/F-186 (vendor node/miss).
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c/h: F-210 v6 gate + dual-node engage writer (gro+16)"
    echo "### fman_pcd.c/h: F-219 per-port v6 intent bitmap + setter/predicate"
    echo "### fman_pcd.c/kg.c/h: F-211 gated v6 KeyGen scheme arm/bind"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_212.py" 2>&1
    echo "### fman_pcd_kg.c: F-212 gated parser LCV split + restore"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_214.py" 2>&1
    echo "### fman_keygen.c/pcd_kg.c: F-214 gated cls-plan0 pass-all (QLCV fix)"
    # F-290 replaces the F-214 classification-plan function, so it must run
    # after F-214 has introduced that function.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_290.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-keygen-window.py" "$(pwd)" 2>&1
    echo "### fman_keygen: F-290 indirect-window fault harness passed"
    python3 "${GITHUB_WORKSPACE}/bin/test-ehash-delete.py" "$(pwd)" 2>&1
    echo "### fman_pcd.c: ehash bucket and INV0/HC barrier harness passed"
    # F-291 fences FE disarm/recovery/debugfs ownership and exports
    # fman_pcd_fe_disengage_prepared() for fdo.ko. Its harnesses model the
    # pre-F-293 retrying INV0 helper, so they run before F-293 rewrites it.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_291.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-ehash-delete.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-disarm.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-arm-workspace.py" "$(pwd)" 2>&1
    echo "### fman_pcd.c: F-291 FE ownership fences and harnesses passed"
    # F-293 needs F-292's cc_port_lock and serializes every INV0 writer
    # behind one fail-closed helper (timeout poisons until cold boot).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_293.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-global-sync.py" "$(pwd)" 2>&1
    echo "### fman.c/fman_pcd.c: F-293 global INV0 serialization harness passed"
    # T5: re-run the RX/OH first-port gate on its final (F-293) form: SYNC
    # timeout leaves accounting/CC_EN untouched; concurrent arm/disarm churn
    # keeps count == engaged ports and never SYNCs with a port engaged.
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-cc-sync-gate.py" "$(pwd)" 2>&1
    echo "### fman_port.c: T5 first-port SYNC accounting harness passed"
    # F-307 lab walker probe (default off): retains probed deleted records
    # and reports post-SYNC HITs; needs F-293's final del_key/SYNC form.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_307.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-ehash-walker-probe.py" "$(pwd)" 2>&1
    echo "### fman_pcd.c: F-307 ehash walker probe harness passed"
    # F-310 (T2 teardown order): KG disarm puts the scheme back to RSS, SYNCs,
    # then clears RCCB; port delete SYNCs between the workspace unpublish and
    # the MURAM frees; the release-only port drain refuses armed/faulted ports.
    # Needs F-293's serialized fman_fpm_extc_sync(). The full disarm harness
    # models the pre-F-293 debugfs INV0 writer, so only its F-310 parts run here.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_310.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-disarm.py" "$(pwd)" --only fman_disarm,fman_workspace_disarm,fman_port_drain 2>&1
    echo "### fman_pcd.c/fman_pcd_kg.c: F-310 teardown order harness passed"
    # F-311 (T2 engage order, inverse of F-310): RCCB + first-port SYNC +
    # CC_EN while the scheme is still RSS, then the AC_CC scheme; a failed
    # scheme write keeps RCCB at the node. Needs F-310 (same harness script).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_311.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-disarm.py" "$(pwd)" --only fman_kg_arm_order 2>&1
    echo "### fman_pcd_kg.c: F-311 engage order harness passed"
    # F-312: the ehash stats reader takes its own spinlock (fe_stats_lock), not
    # fe_lock, which inserts/deletes hold across FMFP_EXTC SYNC polls; writers
    # link/unlink/publish under it and table_free unpublishes before freeing.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_312.py" 2>&1
    # F-313: the ehash keysize accessor (WGFP, every add/delete/stats poll)
    # reads under the same fe_stats_lock. Needs F-312.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_313.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fe-stats-lock.py" "$(pwd)" 2>&1
    echo "### fman_pcd.c: F-312/F-313 stats-lock structure check passed"
    # F-314: table-driven ehash CRC-64 (NXP crc64.h form); the stats read
    # hashes before taking fe_stats_lock. Checked against the bit-serial
    # reference, the RM self-test vector and the F-307 silicon bucket datum.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_314.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-ehash-crc.py" "$(pwd)" 2>&1
    echo "### fman_pcd.c: F-314 ehash CRC check passed"
    # F-315: batched read-only ehash counter scan for fdo.ko's stats cache
    # (FLOW_CLS_STATS polls then skip the CRC, fe_stats_lock and record read).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_315.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fe-stats-scan.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fe-stats-lock.py" "$(pwd)" 2>&1
    echo "### fman_pcd.c: F-315 stats scan check passed"
    # F-321 (T1(f)): strict per-port ehash table isolation so unrelated ports
    # do not block port disengage with -EBUSY.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_321.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f321-fixup.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-disarm.py" "$(pwd)" --only fman_disarm,fman_prepared_disarm,fman_arm_table 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fe-stats-lock.py" "$(pwd)" 2>&1
    echo "### fman_pcd.c/dpaa_ethtool.c: F-321 per-port ehash isolation verified"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_294.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-dpaa-lifetime.py" "$(pwd)" --verify-netns-guard 2>&1
    echo "### dpaa_eth.c: F-294 immutable DPAA netdev identity verified"
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_295.py" 2>&1
    # F-316: shared frame-mode QMan CGR for offload no-confirm TX FQs.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_316.py" 2>&1
    # F-320: contain DPAA FQ teardown failures and retain non-devm parent resources.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_320.py" 2>&1
    # F-322: WGFP-v2 confirmed TX FQ on offload_cgr, batched BMan release, and bpid=0xff guards.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_322.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f322-fixup.py" "$(pwd)" 2>&1
    # F-323: G4 multi-table dispatch via soft-parser $nia + secondary KG schemes + CCOBASE rows 1..3.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_323.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f323-fixup.py" "$(pwd)" 2>&1
    # F-324: G5b full mixed-profile Bridge IRB via ETH HXS (slot 0) DA-MAC exclusion dispatch.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_324.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f324-g5b-fixup.py" "$(pwd)" 2>&1
    # F-325: fix upstream fman_memac memac_set_allmulti(false) wiping active multicast buckets.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_325.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f325-memac-allmulti.py" "$(pwd)" 2>&1
    # F-326: sleepable SRCU for dpaa_setup_tc_flow_block() (fixes PROVE_LOCKING Invalid wait context).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_326.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f326-dpaa-srcu.py" "$(pwd)" 2>&1
    # F-327: G10 Phase 1 CEETM + FDO coexistence hooks (SRCU egress notify, CQ pop, MTU budget).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_327.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-g10-ceetm-fdo.py" 2>&1
    # F-328: G10 Phase 3 single-port MURAM DSCP->CEETM CQ map + clsact egress dispatch.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_328.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-g10-phase3-dscp.py" 2>&1
    # F-329: G10 Phase 4 HWP->PLCR->downstream ingress policer coexistence + per-port slots.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_329.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-g10-phase4-policer.py" 2>&1
    # F-330: G10 Phase 5a frame-mode CEETM WRED (TC_SETUP_QDISC_RED) + A458 plain-FQ drain.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_330.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-g10-phase5-wred.py" 2>&1
    # F-331: G10 Phase 5b QMan CEETM WBFS group/weight API + 5-tuple hash spreading.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_331.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-g10-phase5b-wbfs.py" 2>&1
    # F-332: 4-core hardware RSS on FMan ehash MISS and F-266 TCP control punt.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_332.py" 2>&1
    # F-333: Pin QMan/BMan portal IRQs (IRQF_NOBALANCING) + WQ_HIGHPRI qman_portal_wq.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_333.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_qbman_irq_nobalancing.py" "$(pwd)" 2>&1
    # F-334: Punt IPv4 IP options and IPv6 Hop-by-Hop headers in F-266 soft parser.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_334.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_ctl_punt_ip_opts.py" "$(pwd)" 2>&1
    # F-335: Fix BMan SGT fragment buffer leak in dpaa_wgfp_fd_release().
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_335.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_wgfp_sg_release.py" "$(pwd)" 2>&1
    # F-336: QMan portal DQRR interrupt period 100 -> 40 us (kernel-path latency).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_336.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_qman_irq_period.py" "$(pwd)" 2>&1
    # F-338: arm64 cleans zeroed QMan FQD/PFDR memory to PoC (IPsec FMan-global wedge root cause).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_338.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_qman_privmem_clean.py" "$(pwd)" 2>&1
    # F-339: flow table on an O/H port (IPsec steering, unused unless enabled).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_339.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_fe_oh_port.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_fe_oh_port_setup.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_fdo_steer.py" 2>&1
    # F-340: qman_enqueue() reports a full ring instead of dropping the frame.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_340.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_qman_enqueue_full.py" "$(pwd)" 2>&1
    # F-341: bound FMan QMan channel lookups to each port ID table.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_341.py" 2>&1
    # F-342: W1-6a IPsec FRAG_DISABLE (LAN->SEC) + O/H 0x05 HXS 12 post-SEC fragmentation.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_342.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f342_ipsec_frag.py" "$(pwd)" 2>&1
    # F-343: W1-6c NAT-T inbound 0x06+0x17+0x03 FE records.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_343.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f343_natt.py" "$(pwd)" 2>&1
    # F-344: W1-6f SEC packet-mode policer & 0x05 PREEMPT_POLICE_PKT.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_344.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f344_sec_policer.py" "$(pwd)" 2>&1
    # F-345: 10G RX BMI tasks/DMAs params + FMBM_RSTC stats + ethtool BMI/EEE.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_345.py" 2>&1
    # F-346: 1G fiber SFP Clause-37 <-> fixed 1000BASE-X RX-verified auto-fallback.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_346.py" 2>&1
    # F-347: 210.10.1 ehash stats/timestamp MURAM big-endian contract & asserts.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_347.py" 2>&1
    # F-348: logical upper netdev (VLAN/PPPoE/bridge) dev_get_stats offload fold-in.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_348.py" 2>&1
    # F-349: Linux bonding .ndo_fill_forward_path for nf_flow_table hardware offload.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_349.py" 2>&1
    # F-350: W3-1 DSCP->PCP bit 30 + W3-2 QinQ 2-tag INSERT_VLAN_HDR (0x42).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_350.py" 2>&1
    # F-351: T-FR-X3 nft ingress flags offload + IPv6 mask/cookie/used_keys hardening.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_351.py" 2>&1
    # F-352: arm-time per-port PLCR ehash-MISS policing with RSS continuation.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_352.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f352_punt_plcr.py" "$(pwd)" 2>&1
    # F-353: passive dpaa per-cause drop counters (/sys/class/net/<if>/dpaa_counters).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_353.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f353_dpaa_counters.py" "$(pwd)" 2>&1
    # F-354: W3-1 FMan-global DSCP->PCP owner map for INSERT_VLAN_HDR bit 30.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_354.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f354_dscp_pcp_owner.py" "$(pwd)" 2>&1
    # F-355: W3-5 routed multicast replication roots and member chains (FE-VM REPLICATE_PKT).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_355.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f355_mc_replicate.py" "$(pwd)" 2>&1
    # F-356: W4-2 opt-in FE workspace recovery from the owned allocation
    # (default off: F-291 cold-boot refusal).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_356.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-port-recover.py" "$(pwd)" 2>&1
    # F-357: X2 NATPT 0x51/0x52 lab probe record (default off; fdo natpt_probe=1).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_357.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f357_natpt.py" "$(pwd)" 2>&1
    # F-358: W3-3 INSERT_L3_HDR (0x44) 6in4/4in6 tunnel encap emitter (fdo.ko default-off).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_358.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f358_tunnel_insert.py" "$(pwd)" 2>&1
    # F-359: count finished nftables commits (WireGuard receive offload polls it).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_359.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f359_nft_commits.py" "$(pwd)" 2>&1
    # F-360: T-FR-X3 nft_payload_offload_{tcp,udp} 4-byte coalesced sport+dport offload.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_360.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f360_nft_payload_ports.py" "$(pwd)" 2>&1
    # F-361: W4-3 lab-only HC SYNC failure injection (post-INV0, no inv0_faulted poison).
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_361.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f361_hc_sync_inject.py" "$(pwd)" 2>&1
    # F-362: heap-allocate fman_port_oh_test_cc_arm spec (5.4 KiB stack frame) + 5 FMan prototypes.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_362.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f362_fman_warnings.py" "$(pwd)" 2>&1
    # F-363: rate-limit the QMan invalid-enqueue details a hardware drop rule raises per packet.
    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_363.py" 2>&1
    python3 "${GITHUB_WORKSPACE}/tests/test_f363_qman_err_ratelimit.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-f332-miss-rss.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fman-disarm.py" "$(pwd)" --only fman_disarm,fman_prepared_disarm,fman_workspace_disarm,fman_arm_table,fman_kg_arm_order 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-fe-stats-lock.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-keygen-window.py" "$(pwd)" 2>&1
    echo "### fman_pcd/fman_keygen: F-323/F-324 G4+G5b multi-table dispatch verified"
    python3 "${GITHUB_WORKSPACE}/bin/test-dpaa-lifetime.py" "$(pwd)" --verify-fq-lifetime 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-dpaa-offload-fq.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-qman-cgr-containment.py" "$(pwd)" --require-offload-cgr 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-nf-flow-withdrawal.py" "$(pwd)" 2>&1
    python3 "${GITHUB_WORKSPACE}/bin/test-nf-flow-revocation.py" "$(pwd)" 2>&1
    echo "### dpaa_eth.c / nf_flow_table: F-295/F-316/F-320 and P1 flowtable revocation verified"
    echo "### fman_pcd.c: F-226 dual-lane v6 enable (kill LCV schemes/gro+16, add HOPLIMIT)"
    echo "### fman_pcd.c: F-230 FE-VM NAT/PAT opcode emitter (T-M6-7.1, dormant unless nat->flags)"
    # T-M6-8 VLAN RE-ARCHITECTURE R1 (2026-08-26, plans/FDO-VLAN-REARCH.md):
    # the inline FE-VM VLAN opcode path (F-233) is silicon-proven dead -- it
    # freezes at exactly 5+tnums=21 packets (a per-task FE-VM management-index
    # resource the strip/rebuild handlers consume without release), and two
    # microcode oracle patches on the action-interpreter epilogue both failed.
    # VLAN is being re-architected onto the FMan HMCD/HMTD engine (a separate
    # engine from the FE-VM, so the freeze cannot occur) referenced from a CC
    # leaf action via NADEN. F-233 (inline VLAN opcode emitter) and F-234 (its
    # frag-info context) are RETIRED from the build here. The HMTD path (R2-R5)
    # HAS landed in fdo.ko (fdo_vlan_cc.c + board patches 0121a/0121c/0121d):
    # VLAN pop/push now offloads via CC-leaf -> combined HMTD, silicon-validated
    # through R4c, gated default-off (fdo_vlan_offload) and fail-closed to
    # software when disarmed. The retired fixup files are kept as the
    # vendor-encoding reference only. Routed/NAT records are byte-identical to
    # the pre-F-233 baseline (F-230 unchanged).
    # F-233 / F-234 RETIRED 2026-08-26 (R1): inline FE-VM path retired; VLAN offloads via fdo.ko CC-leaf->HMTD.
    echo "### VLAN: F-233/F-234 inline FE-VM path RETIRED (R1); VLAN offloads via fdo.ko CC-leaf->HMTD (silicon-validated R4c, default-off gate)"
fi

# F-191 (2026-08-14, FDO-PRODUCTION-ARCHITECTURE Phase 1): gate the debugfs
# surface behind CONFIG_FMAN_PCD_DEBUG_FS (board patch 0170 adds the symbol).
# MUST run after every fixup that registers a debugfs node (F-086, F-167,
# F-169, F-171, F-172, F-176, F-189, F-192) so the wrap covers them all.
if [ -f drivers/net/ethernet/freescale/fman/fman_pcd.c ]; then
    echo "### fman_pcd.c: F-191 debugfs surface gated behind CONFIG_FMAN_PCD_DEBUG_FS"
fi

# === end ls1046a-build patch-loop replacement ===
"""

if reinject_at is not None:
    # Re-inject case: the original upstream loop pattern is long gone (it
    # was replaced on the first run), so there is nothing left for PATTERN
    # to match. Splice the current REPLACEMENT text directly back into the
    # gap left by the strip above.
    new = src[:reinject_at] + REPLACEMENT + src[reinject_at:]
    n = 1
else:
    new, n = PATTERN.subn(lambda m: REPLACEMENT, src, count=1)
if n == 0:
    print(
        f"ERROR: upstream `for patch in $(ls ${{PATCH_DIR}})` loop not found in {bk}.\n"
        "       The upstream vyos-build build-kernel.sh layout has changed —\n"
        "       update the regex in bin/ci-setup-kernel.sh accordingly.",
        file=sys.stderr,
    )
    sys.exit(1)

bk.write_text(new)
print(f"### {bk}: patch loop replaced with git apply --3way (1 substitution)")
PYEOF

### PR14z2 fix #4 (v2): persistent signing key + post-build snapshot from headers .deb
#
# Background: linux 6.18.31's `make bindeb-pkg` chain runs `make clean`
# AFTER producing the binary .debs, wiping Module.symvers, certs/signing_key.*,
# .config, scripts/sign-file, scripts/mod/modpost, include/{config,generated},
# arch/arm64/include/generated. Three earlier attempts failed:
#   (1) DPKG_FLAGS=--no-post-clean — redundant (default in dpkg 1.19+), no effect
#   (2) builddeb `set -eu` hook — anchor found and patched but the hook never
#       fires because builddeb's CWD when it runs is debian/linux-image-X.Y.Z/
#       staging dir, NOT the kernel source root, so the `[ -f Module.symvers ]`
#       test fails silently
#   (3) Pre-build snapshot — bindeb-pkg's internal `make clean` then rebuild
#       generates a NEW ephemeral signing key, leaving any pre-snapshotted
#       key paired with the wrong kernel
#
# v2 approach (this block):
#   PRE-bindeb-pkg (run while .config still exists in-tree):
#     - Pre-generate persistent RSA signing key at ${GITHUB_WORKSPACE}/ask-persistent-keys/
#     - Override CONFIG_MODULE_SIG_KEY to point at it
#     - Run `make olddefconfig` to resolve the change
#     - This makes the kernel embed the persistent key's cert in the
#       in-vmlinux trusted keyring, so a module signed later with the same
#       persistent key passes MODULE_SIG_FORCE verification at insmod time
#
#   POST-bindeb-pkg (after linux-image / linux-headers .debs land):
#     - Extract linux-headers-*-vyos_*_arm64.deb into ${CWD}/oot-kernel-snapshot/
#       (the headers .deb is purpose-built for OOT module compilation —
#       it ships Module.symvers, scripts/sign-file, scripts/mod/modpost,
#       include/{config,generated}, arch/<arch>/include/generated, and the
#       complete kbuild Makefile machinery)
#     - Copy the persistent key+cert into the extracted tree's certs/ dir
#     - Symlink ${CWD}/oot-kernel-snapshot/ksrc -> extracted/usr/src/linux-headers-…
#       so kernel/fdo/oot-modules/fdo/ci-build.sh can use it as KSRC
#     - Touch ${CWD}/oot-kernel-snapshot/.done as the "snapshot ready" flag
#
# kernel/fdo/oot-modules/fdo/ci-build.sh checks for the snapshot
# when its $KSRC/Module.symvers is missing and switches KSRC to the
# snapshot's extracted headers tree.
#
# Idempotency/update behavior: if the marker already exists in the persistent
# runner's build-kernel.sh, strip BOTH old injected blocks and re-inject the
# current templates. A hard no-op here caused the stale ${CWD} key path to
# survive F-217 forever on the self-hosted runner (images 2323/2348).
echo "### Injecting FDO v2 persistent-key + headers-snapshot blocks into build-kernel.sh"
python3 - "$KERNEL_BUILD/build-kernel.sh" <<'PYEOF'
import pathlib, sys
bk = pathlib.Path(sys.argv[1])
src = bk.read_text()

MARKER = "# === FDO v2 persistent-key + headers-snapshot ==="
# F-217 fix: previously this was a hard no-op when MARKER was present, which
# on the PERSISTENT self-hosted runner meant a stale injected block (with the
# old ${CWD}/ask-persistent-keys path) survived forever and every edit to the
# KEY_BLOCK/SNAPSHOT_BLOCK below was silently ignored — the kernel kept
# embedding CONFIG_MODULE_SIG_KEY from the OLD package-dir path while fdo.ko was
# signed with the new workspace key (image 2323/2348 "Key was rejected"). Same
# class of bug the patch-loop injector already fixed (see SENTINEL strip above).
# Fix: when the markers are present (including legacy ASK2 v2 markers), STRIP
# both previously-injected blocks so the injection below re-runs fresh EVERY
# time, keeping build-kernel.sh in sync with the current template.
KEY_END = "# === end FDO v2 persistent-key block ===\n"
SNAP_BEGIN = "\n\n# === FDO v2 post-bindeb-pkg headers snapshot ==="
SNAP_END = "# === end FDO v2 post-bindeb-pkg headers snapshot ===\n"
for old_prefix in ("FDO v2", "ASK2 v2"):
    old_marker = f"# === {old_prefix} persistent-key + headers-snapshot ==="
    old_key_end = f"# === end {old_prefix} persistent-key block ===\n"
    old_snap_begin = f"\n\n# === {old_prefix} post-bindeb-pkg headers snapshot ==="
    old_snap_end = f"# === end {old_prefix} post-bindeb-pkg headers snapshot ===\n"
    if old_marker in src:
        print(f"### {bk}: {old_prefix} blocks present — stripping stale blocks for a fresh re-inject")
        ks = src.find(old_marker)
        ks_line = src.rfind("\n", 0, ks) + 1
        ke = src.find(old_key_end, ks)
        if ke != -1:
            ke += len(old_key_end)
            if src[ke:ke+1] == "\n":
                ke += 1
            src = src[:ks_line] + src[ke:]
        ss = src.find(old_snap_begin)
        if ss != -1:
            se = src.find(old_snap_end, ss)
            if se != -1:
                se += len(old_snap_end)
                src = src[:ss] + "\n" + src[se:]

# The merge_config.sh + olddefconfig sequence is duplicated 4 times in the
# current build-kernel.sh (one real + three accidental duplicates from prior
# ci-setup-kernel.sh re-runs without idempotency). We anchor against the
# FIRST `make olddefconfig` line that follows the LS1046A scripts/config
# block — that's the moment .config exists and the kernel hasn't been built
# yet. We inject the key-setup block AFTER that line.
KEY_BLOCK = '''
''' + MARKER + '''
# Pre-generate a persistent module signing key OUTSIDE the kernel tree so
# it survives the post-bindeb-pkg `make clean`. Override CONFIG_MODULE_SIG_KEY
# to point at it; vmlinux will embed this key's cert in the trusted keyring,
# enabling later signing of OOT fdo.ko with the same key.
# F-217 fix: anchor the persistent key to ONE absolute, symlink-free,
# non-tmpfs workspace path. ${CWD} inside build-kernel.sh is the kernel source
# root, which is a symlink into ~/kernel-git-cache/linux (tmpfs) — a DIFFERENT
# directory than the ./ask-persistent-keys the OOT signing snapshot reads from
# ci-build-packages.sh's package dir. That divergence signed vmlinux and fdo.ko
# with two different keys (same CN, different SKID) -> "Key was rejected by
# service" at insmod (image 2323). One absolute GITHUB_WORKSPACE path fixes it.
ASK_KEY_DIR="${GITHUB_WORKSPACE:?GITHUB_WORKSPACE must be set for ASK persistent key}/ask-persistent-keys"
mkdir -p "$ASK_KEY_DIR"
ASK_KEY_PEM="$ASK_KEY_DIR/signing_key.pem"
ASK_KEY_X509="$ASK_KEY_DIR/signing_key.x509"
if [ ! -f "$ASK_KEY_PEM" ]; then
    echo "I: FDO v2 — generating persistent module signing key at $ASK_KEY_PEM"
    openssl req -new -nodes -utf8 -sha512 -days 36500 -batch -x509 \\
        -config <(printf '%s\\n' '[req]' 'distinguished_name=req_dn' 'prompt=no' 'x509_extensions=req_ext' '[req_dn]' 'CN=FDO persistent module signing key' '[req_ext]' 'basicConstraints=critical,CA:FALSE' 'keyUsage=digitalSignature' 'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid') \\
        -keyout "$ASK_KEY_PEM" -out "$ASK_KEY_PEM"
fi
if [ ! -f "$ASK_KEY_X509" ] || [ "$ASK_KEY_PEM" -nt "$ASK_KEY_X509" ]; then
    openssl x509 -in "$ASK_KEY_PEM" -outform DER -out "$ASK_KEY_X509"
fi
echo "I: FDO v2 — overriding CONFIG_MODULE_SIG_KEY=$ASK_KEY_PEM"
scripts/config --set-str CONFIG_MODULE_SIG_KEY "$ASK_KEY_PEM"
# Also disable trusted-keys file injection; vyos-build's GIT_ROOT/data/certificates
# scan adds external keys via CONFIG_SYSTEM_TRUSTED_KEYS, but on FDO we want
# the OOT signing path to depend ONLY on our persistent key. (Empty value =
# only the MODULE_SIG_KEY cert + system keyring built-ins are trusted.)
make olddefconfig
# === end FDO v2 persistent-key block ===

'''

# Find the FIRST `make olddefconfig` line that follows the LS1046A force-config
# block ("scripts/config --disable CONFIG_IO_STRICT_DEVMEM" + "make olddefconfig").
ANCHOR_FIRST = "scripts/config --disable CONFIG_IO_STRICT_DEVMEM\nmake olddefconfig\n"
idx = src.find(ANCHOR_FIRST)
if idx < 0:
    print(f"ERROR: FDO v2 anchor not found in {bk} (expected post-LS1046A olddefconfig)", file=sys.stderr)
    sys.exit(1)
insert_at = idx + len(ANCHOR_FIRST)
src = src[:insert_at] + KEY_BLOCK + src[insert_at:]

# Inject the snapshot block AFTER the `make bindeb-pkg ...` line.
# Upstream since T9591 (vyos-build 1d6ec63, 2026-11-09): KERNEL_SUFFIX is
# -${KERNEL_REVISION}-${KERNEL_FLAVOR} (release 6.18.62-1-vyos) and the Debian
# version is ${KERNEL_VERSION}-${KERNEL_REVISION}.
BINDEB_ANCHOR = "make bindeb-pkg BUILD_TOOLS=1 LOCALVERSION=${KERNEL_SUFFIX} KDEB_PKGVERSION=${KERNEL_VERSION}-${KERNEL_REVISION}"
# F-217/kernel-skew fix: append a strictly-monotonic per-build suffix to the
# kernel .deb version. Without it, every rebuild of 6.18.62 produces version
# "6.18.62-1"; the persistent chroot already has that version installed, so
# `apt install linux-image-6.18.62-1-vyos` is a no-op and the ISO ships the
# PREVIOUS run's vmlinuz (stale kernel, old module-signing keyring) alongside a
# freshly rebuilt squashfs/fdo.ko -> "Key was rejected by service" on the board.
# BUILD_VERSION (e.g. 2026.08.20-0026-rolling) reduces to digits (20260820.0026)
# which sorts monotonically; fall back to the epoch second if unset. The
# vyos-fdo-modules .deb Depends on the release string (linux-image-<KVER>-<rev>-vyos), NOT
# this Debian version, so the OOT dependency stays satisfied.
BINDEB_REPLACE = (
    'KDEB_SUFFIX="$(printf "%s" "${BUILD_VERSION:-}" | tr -cd "0-9." | sed "s/^[.]*//;s/[.]*$//")"\n'
    '[ -n "$KDEB_SUFFIX" ] || KDEB_SUFFIX="$(date -u +%Y%m%d.%H%M%S)"\n'
    'echo "I: FDO kernel .deb version = ${KERNEL_VERSION}-${KERNEL_REVISION}+b${KDEB_SUFFIX} (per-build, forces chroot upgrade)"\n'
    '# shellcheck disable=SC2046\n'
    "make bindeb-pkg BUILD_TOOLS=1 LOCALVERSION=${KERNEL_SUFFIX} "
    'KDEB_PKGVERSION="${KERNEL_VERSION}-${KERNEL_REVISION}+b${KDEB_SUFFIX}"'
)
PERBUILD_MARK = 'KDEB_PKGVERSION="${KERNEL_VERSION}-${KERNEL_REVISION}+b${KDEB_SUFFIX}"'
bidx = src.find(BINDEB_ANCHOR)
if bidx >= 0:
    # Replace the fixed-version bindeb-pkg line with the per-build-versioned form
    # so the kernel .deb version is strictly monotonic (forces chroot upgrade).
    src = src[:bidx] + BINDEB_REPLACE + src[bidx + len(BINDEB_ANCHOR):]
elif PERBUILD_MARK in src:
    # Already converted on a prior strip-and-reinject run — leave it in place.
    print(f"### {bk}: bindeb-pkg already per-build-versioned — keeping")
else:
    print(f"ERROR: FDO v2 bindeb-pkg anchor not found in {bk}", file=sys.stderr)
    sys.exit(1)
# Re-find the (now replaced) bindeb line to anchor the snapshot block after it.
bidx = src.find(PERBUILD_MARK)
if bidx < 0:
    print(f"ERROR: FDO per-build bindeb line not found after replace in {bk}", file=sys.stderr)
    sys.exit(1)
# Find end-of-line after the bindeb-pkg invocation.
eol = src.find("\n", bidx)
if eol < 0:
    print(f"ERROR: FDO v2 bindeb-pkg line has no newline in {bk}", file=sys.stderr)
    sys.exit(1)

SNAPSHOT_BLOCK = '''

# === FDO v2 post-bindeb-pkg headers snapshot ===
# bindeb-pkg has just produced linux-image-*.deb + linux-headers-*.deb and
# (in 6.18.x) wiped the in-tree build state. Extract linux-headers .deb to
# ${CWD}/oot-kernel-snapshot/extracted/ — that's a complete OOT-module-build
# tree (Module.symvers, scripts/sign-file, generated headers, kbuild
# Makefiles). Copy the persistent signing key into the extracted certs/ dir
# so OOT builds can sign fdo.ko with the SAME key embedded in vmlinux's
# trusted keyring.
# FDO v2 snapshot extraction moved to ci-build-packages.sh (post-build.py, after bindeb-pkg).
# No shell body remains here; importantly, do NOT emit a bare `fi`. The old
# injector inherited an `fi` from a pre-refactor surrounding conditional; after
# the body moved out, it became orphaned and made build-kernel.sh exit 2 AFTER a
# successful bindeb-pkg (run 32324764983).

# === end FDO v2 post-bindeb-pkg headers snapshot ===
'''

src = src[:eol+1] + SNAPSHOT_BLOCK + src[eol+1:]

bk.write_text(src)
print(f"### {bk}: FDO v2 persistent-key + headers-snapshot blocks injected")
PYEOF

echo "### Kernel setup complete"


# vim: set ft=bash: