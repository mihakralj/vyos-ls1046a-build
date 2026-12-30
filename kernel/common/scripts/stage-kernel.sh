#!/usr/bin/env bash
# stage-kernel.sh — produce a fully patched + configured kernel tree.
#
# Per plans/archive/INTEGRATION-PLAN.md §3.4 + §3.5 (historical merge plan).
# It does NOT touch this repo's legacy bin/ci-setup-kernel.sh — that is what
# the existing CI uses today; this script is the alternative staging path.
#
# There is one image, so there is one patch set. The per-flavor patch bucket
# (flavors/$FLAVOR/patches/{ask,fixes,}) and the FLAVOR=ask SDK source overlay
# were removed 2026-07-26: the flavor split was retired 2026-06-14, and both
# of their input trees (kernel/ask/patches/*.patch at top level,
# kernel/ask/sdk-sources/) no longer exist. FDO's PCD/FE-VM features live in
# kernel/common/patches/board/ and fdo.ko is an out-of-tree module.
#
# Steps:
#   1. Ensure kernel source extracted at $WORK_DIR/linux-$KVER (uses fetch-kernel.sh)
#   2. Apply patches in plan §3.4 order:
#        common/vyos → common/board → common/fixes
#   3. Stage kernel/common/files/ artefacts (lp5812 driver source, fsl_fmd_shim.c)
#      under their target paths in the kernel tree (matches legacy ci-setup-kernel.sh
#      injection block, but done here at staging time — not at build time).
#   5. Run inline Python patchers from kernel/common/files/inject/ against
#      whatever live source files they target (phylink, dpaa xdp queue index,
#      xhci ls1046a quirks). Best-effort: print warning on failure but do not
#      abort — these are runtime-conditional fixups inherited from the legacy
#      injection block in bin/ci-setup-kernel.sh.
#   6. Concatenate defconfig fragments per plan §3.5 into $KSRC/.config and
#      run `make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- olddefconfig`.
#
# Usage:
#   bash kernel/common/scripts/stage-kernel.sh
#   bash kernel/common/scripts/stage-kernel.sh 6.18.38   # explicit version
#
# Optional env:
#   ARCH=arm64                              (default)
#   CROSS_COMPILE=aarch64-linux-gnu-        (default; auto-empty if uname -m == aarch64)
#   STAGE_ONLY=1                            skip make olddefconfig (just produce .config)
#
# Exit codes:
#   0  staging succeeded; tree at $WORK_DIR/linux-$KVER ready for `make`
#   1  any step failed

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
export REPO_ROOT
export SCRIPTS_DIR="$SCRIPT_DIR"
export WORK_DIR="${REPO_ROOT}/work"
mkdir -p "$WORK_DIR"

# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"
# common.sh re-exports SCRIPTS_DIR/WORK_DIR; restore in-tree-layout values.
export SCRIPTS_DIR="$SCRIPT_DIR"
export WORK_DIR="$REPO_ROOT/work"

# ── Pin resolution ────────────────────────────────────────────────────
# 1. Auto-track upstream vyos-build first (falls back to versions.lock when
#    vyos-build/ is missing). Must run BEFORE sourcing versions.lock so its
#    export does not poison KERNEL_VERSION as an explicit caller env override.
# shellcheck source=sync-kernel-version.sh
. "$SCRIPT_DIR/sync-kernel-version.sh"
# 2. Load remaining fallback defaults (e.g. ARCH) from versions.lock.
[[ -f "$REPO_ROOT/versions.lock" ]] && . "$REPO_ROOT/versions.lock"
echo "  kernel pin: ${KERNEL_VERSION}-${KERNEL_REVISION} (series $KERNEL_SERIES, source: $_SOURCE)"

need git find python3 make

# ── Argument parsing ──────────────────────────────────────────────────
VERSION_ARG=""
STAGE_ONLY="${STAGE_ONLY:-0}"
while (( $# )); do
    case "$1" in
        # --flavor is accepted and ignored so any stale caller does not break.
        # The flavor split was retired 2026-06-14; the variable went 2026-07-26.
        --flavor)   warn "--flavor is obsolete and ignored"; shift 2 ;;
        --flavor=*) warn "--flavor is obsolete and ignored"; shift ;;
        --stage-only) STAGE_ONLY=1; shift ;;
        -h|--help)  sed -n '1,40p' "$0"; exit 0 ;;
        *) VERSION_ARG="$1"; shift ;;
    esac
done

# Default cross-compile (skipped when running natively on arm64)
ARCH="${ARCH:-arm64}"
if [[ "$(uname -m)" == "aarch64" ]]; then
    CROSS_COMPILE="${CROSS_COMPILE:-}"
else
    CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"
fi
export ARCH CROSS_COMPILE

# ── Layout invariants ──────────────────────────────────────────────────
COMMON_DIR="$REPO_ROOT/kernel/common"
FILES_DIR="$COMMON_DIR/files"
# shellcheck disable=SC2034
INJECT_DIR="$FILES_DIR/inject"

[[ -d "$COMMON_DIR/patches" ]] || err "missing $COMMON_DIR/patches"

# ── Kernel source ──────────────────────────────────────────────────────
TARGET_KVER="${VERSION_ARG:-$KERNEL_VERSION}"
if [[ -n "$VERSION_ARG" || ! -f "$WORK_DIR/.kernel-version" || "$(cat "$WORK_DIR/.kernel-version")" != "$TARGET_KVER" ]]; then
    "$SCRIPTS_DIR/fetch-kernel.sh" "$TARGET_KVER"
fi
KVER=$(cat "$WORK_DIR/.kernel-version")
KSRC="$WORK_DIR/linux-$KVER"
TARBALL="$WORK_DIR/linux-$KVER.tar.xz"

# Always start from a fresh extraction so re-runs are deterministic.
if [[ -f "$TARBALL" ]]; then
    info "extracting fresh kernel tree (linux-$KVER)…"
    rm -rf "$KSRC"
    tar -xf "$TARBALL" -C "$WORK_DIR/"
fi
[[ -d "$KSRC" ]] || err "kernel source missing: $KSRC"

# ── Patch application (plan §3.4) ─────────────────────────────────────
KERNEL_PATCH_SERIES=$(cut -d. -f1-2 <<<"${KVER%%-rc*}")
case "$KERNEL_PATCH_SERIES" in
    6.18)
        NF_FLOW_VLAN_PCP_PATCH="$COMMON_DIR/patches/fixes/180-nf-flow-offload-vlan-ingress-priority.patch"
        ;;
    7.3|7.4)
        NF_FLOW_VLAN_PCP_PATCH="$COMMON_DIR/patches/fixes/181-nf-flow-offload-vlan-priority-7x.patch"
        ;;
    *)
        err "no validated routed VLAN PCP patch for kernel series $KERNEL_PATCH_SERIES"
        ;;
esac
[[ -f "$NF_FLOW_VLAN_PCP_PATCH" ]] || err "missing $NF_FLOW_VLAN_PCP_PATCH"

PATCHES=()
for sub in vyos board fixes; do
    d="$COMMON_DIR/patches/$sub"
    [[ -d "$d" ]] || continue
    while IFS= read -r p; do
        case "$(basename "$p")" in
            180-nf-flow-offload-vlan-ingress-priority.patch|\
            181-nf-flow-offload-vlan-priority-7x.patch)
                continue
                ;;
        esac
        PATCHES+=("$p")
    done \
        < <(find "$d" -maxdepth 1 -type f -name '*.patch' | sort)
done
PATCHES+=("$NF_FLOW_VLAN_PCP_PATCH")
(( ${#PATCHES[@]} )) || err "no patches found under $COMMON_DIR/patches"

# Turn $KSRC into a throwaway git repo so that `git apply --3way` has access to
# the pristine blobs for fallback 3-way merge. This is the same strategy used
# by bin/ci-setup-vyos1x.sh / bin/ci-setup-vyos-build.sh on their upstream
# clones. We commit per-bucket so a later patch sees previous patches' context.
if [[ ! -d "$KSRC/.git" ]]; then
    info "initializing throwaway git repo in $KSRC for --3way fallback…"
    ( cd "$KSRC" && git init -q && git config user.email ci@local && \
        git config user.name ci && git config gc.auto 0 && \
        git add -A && git commit -qm "linux-$KVER pristine baseline" )
fi

# patch-series-cleanup (2026-09-11) parity fix: bin/ci-setup-kernel.sh
# overlays the whole kernel/common/files/ tree onto the kernel source root
# (it mirrors real kernel-tree paths, e.g.
# drivers/net/ethernet/freescale/dpaa/dpaa_flavor.c) and git-commits it
# BEFORE the patch loop runs, because some "new file mode" content was
# split out of its patch (0068) into plain tracked source here, on the
# assumption a later patch (0069+) would only ever need to *modify* an
# already-present file. stage-kernel.sh never replicated that overlay, so
# a from-scratch dev-build.sh run fails at 0069 with "dpaa_flavor.c: does
# not exist in index" even though the file is present on disk under
# kernel/common/files/. Mirror the same overlay + commit here, before the
# patch loop, so --3way sees these files as part of the baseline tree.
if [[ -d "$FILES_DIR" ]]; then
    info "staging LS1046A new-file source tree (kernel/common/files)…"
    cp -a "$FILES_DIR/." "$KSRC/"
    ( cd "$KSRC" && git add -A && \
        git commit -qm "stage kernel/common/files new-file source tree" --allow-empty )
fi

# Drop .gitattributes so Mergiraf is wired as the merge driver for source
# files when --3way needs to fall back to a real 3-way merge.
cat > "$KSRC/.gitattributes" <<'GITATTR'
*.c     merge=mergiraf
*.h     merge=mergiraf
*.py    merge=mergiraf
*.json  merge=mergiraf
*.yml   merge=mergiraf
*.yaml  merge=mergiraf
*.toml  merge=mergiraf
*.xml   merge=mergiraf
GITATTR

info "applying ${#PATCHES[@]} patches to linux-$KVER…"
for p in "${PATCHES[@]}"; do
    name="$(basename "$(dirname "$p")")/$(basename "$p")"
    if git -C "$KSRC" apply --3way --whitespace=nowarn "$p" 2>&1; then
        printf '   ✓ %s\n' "$name"
        ( cd "$KSRC" && git add -A && git commit -qm "$name" --allow-empty )
    else
        # Fall back to --reject to surface failing hunks for the maintainer.
        git -C "$KSRC" apply --reject --whitespace=nowarn "$p" 2>&1 || true
        err "patch failed: $name (see *.rej under $KSRC)"
    fi
done

# ── Inject driver source files (LP5812, FMD shim) ─────────────────────
if [[ -d "$FILES_DIR/lp5812" ]]; then
    info "injecting LP5812 LED driver source…"
    LP_DST="$KSRC/drivers/leds/lp5812"
    mkdir -p "$LP_DST"
    cp -f "$FILES_DIR/lp5812/leds-lp5812.c" "$LP_DST/"
    cp -f "$FILES_DIR/lp5812/leds-lp5812.h" "$LP_DST/"
    # Minimal Kconfig+Makefile for the new dir (the 095 patch wires the parent
    # Kconfig+Makefile entries; this provides the leaf files).
    cat > "$LP_DST/Kconfig" <<'KEOF'
config LEDS_LP5812
	tristate "LED Support for TI LP5812 I2C LED controller"
	depends on LEDS_CLASS && I2C && LEDS_CLASS_MULTICOLOR
	help
	  TI LP5812 12-channel I2C LED controller with per-LED
	  analog and PWM dimming.
KEOF
    cat > "$LP_DST/Makefile" <<'MEOF'
obj-$(CONFIG_LEDS_LP5812) += leds-lp5812.o
MEOF
fi

if [[ -f "$FILES_DIR/fsl_fmd_shim.c" ]]; then
    info "injecting FMD shim chardev…"
    FMD_DST="$KSRC/drivers/soc/fsl/fmd_shim"
    mkdir -p "$FMD_DST"
    cp -f "$FILES_DIR/fsl_fmd_shim.c" "$FMD_DST/"
    cat > "$FMD_DST/Kconfig" <<'KEOF'
config FSL_FMD_SHIM
	bool "FMD Shim chardev for DPDK fmlib FMan RSS"
	depends on FSL_FMAN
	default y
	help
	  Minimal character device driver that creates /dev/fm0 etc.
KEOF
    cat > "$FMD_DST/Makefile" <<'MEOF'
obj-$(CONFIG_FSL_FMD_SHIM) += fsl_fmd_shim.o
MEOF
    # Hook into parent Kconfig and Makefile if not already present.
    grep -q fmd_shim "$KSRC/drivers/soc/fsl/Kconfig" 2>/dev/null \
        || echo 'source "drivers/soc/fsl/fmd_shim/Kconfig"' >> "$KSRC/drivers/soc/fsl/Kconfig"
    grep -q fmd_shim "$KSRC/drivers/soc/fsl/Makefile" 2>/dev/null \
        || echo 'obj-$(CONFIG_FSL_FMD_SHIM) += fmd_shim/' >> "$KSRC/drivers/soc/fsl/Makefile"
fi

[[ -f "$FILES_DIR/fman-pcd-fe-static-asserts.h" ]] \
    || err "missing $FILES_DIR/fman-pcd-fe-static-asserts.h"
[[ -f "$FILES_DIR/fman_pcd_fe_test.c" ]] \
    || err "missing $FILES_DIR/fman_pcd_fe_test.c"
FMAN_DIR="$KSRC/drivers/net/ethernet/freescale/fman"
info "injecting FMan PCD static asserts and KUnit tests…"
cp "$FILES_DIR/fman-pcd-fe-static-asserts.h" "$FMAN_DIR/"
mkdir -p "$FMAN_DIR/tests"
cp "$FILES_DIR/fman_pcd_fe_test.c" "$FMAN_DIR/tests/"

# ── Post-patch CI fixups (bin/ci-setup-kernel.sh REPLACEMENT) ─────────
# Run the exact post-patch fixup and host-gate section from ci-setup-kernel.sh
# so `bin/dev-build.sh kernel` produces the same patched tree as CI (F-331
# CEETM declarations, F-35x/F-36x fixups, and all count-gated checks).
if [[ -f "$REPO_ROOT/bin/ci-setup-kernel.sh" ]]; then
    info "running CI post-patch kernel fixups (bin/kernel-fixups/F_*.py)…"
    FIXUP_SCRIPT="$(mktemp)"
    trap 'rm -f "$FIXUP_SCRIPT"' EXIT
    python3 - "$REPO_ROOT/bin/ci-setup-kernel.sh" "$FIXUP_SCRIPT" <<'PY'
import ast, sys
src = open(sys.argv[1], encoding="utf-8").read()
head = 'REPLACEMENT = SENTINEL + """'
i = src.index(head) + len(head)
body = ast.literal_eval('"""' + src[i:src.index('"""', i)] + '"""')
marker = 'git -c user.email=ci@local -c user.name=ci commit -q -m "kernel post-patches" --allow-empty || true\n'
j = body.index(marker) + len(marker)
open(sys.argv[2], "w", encoding="utf-8").write(body[j:])
PY
    ( cd "$KSRC" && GITHUB_WORKSPACE="$REPO_ROOT" bash -e "$FIXUP_SCRIPT" ) \
        || err "CI post-patch fixups failed in $KSRC"
    rm -f "$FIXUP_SCRIPT"
    trap - EXIT
    ( cd "$KSRC" && git add -A && \
        git commit -qm "ci-setup-kernel post-patch fixups" --allow-empty )
    ok "CI post-patch fixups applied cleanly"
fi

# ── Inline Python patchers — RETIRED ────────────────────────────────────
# Previously this script ran 3 inline Python patchers (patch-phylink.py,
# patch-dpaa-xdp-queue-index.py, patch-xhci-ls1046a-quirks.py) against the
# kernel tree as a "best-effort" fallback. As of the patch-migration-3way
# work, those have been converted to proper unified-diff patches that ship
# under kernel/common/patches/board/ (4007). They are now applied
# by the standard PATCHES loop above, with the same --3way safety as every
# other patch. The patch-dpaa-probe-fix.py SDK patcher likewise became
# kernel/ask/patches/fixes/4008-sdk-dpaa-probe-fix.patch.

# ── Defconfig assembly (plan §3.5) ────────────────────────────────────
info "assembling .config from defconfig fragments…"
DEFCONFIG="$KSRC/.config"
shopt -s nullglob
{
    [[ -f "$COMMON_DIR/vyos-base/arm64/vyos_defconfig" ]] && cat "$COMMON_DIR/vyos-base/arm64/vyos_defconfig"
    for f in "$COMMON_DIR/vyos-base"/*.config; do cat "$f"; done
    for f in "$COMMON_DIR/kernel-config"/*.config; do cat "$f"; done
    # kernel/fdo/kernel-config/90-kunit.config is deliberately NOT included:
    # it is an opt-in developer fragment for CONFIG_NET_FDO_KUNIT_TEST runs,
    # never a production config. It used to be pulled in only under the ask
    # flavor, which no build ever selected.
} > "$DEFCONFIG"
shopt -u nullglob
ok "wrote $DEFCONFIG ($(wc -l < "$DEFCONFIG") lines)"

if [[ "$STAGE_ONLY" == "1" ]]; then
    info "STAGE_ONLY=1 — skipping make olddefconfig"
    ok "stage-kernel done (kernel=linux-$KVER, no resolve)"
    exit 0
fi

info "running make olddefconfig…"
( cd "$KSRC" && make ARCH="$ARCH" ${CROSS_COMPILE:+CROSS_COMPILE="$CROSS_COMPILE"} olddefconfig ) >/dev/null \
    || err "make olddefconfig failed (config may have unresolved symbols)"
bash "$SCRIPT_DIR/check-fman-config.sh" "$DEFCONFIG"

ok "stage-kernel done (kernel=linux-$KVER)"
echo "Tree ready at: $KSRC"
echo "Next: cd $KSRC && make ARCH=$ARCH ${CROSS_COMPILE:+CROSS_COMPILE=$CROSS_COMPILE} -j\$(nproc) Image modules"# F-190 cache bust 1786683464
