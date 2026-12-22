#!/usr/bin/env bash
# fetch-kernel.sh — download a linux-X.Y.Z mainline/stable tarball and extract it
#
# Usage:
#   ./scripts/fetch-kernel.sh              # resolves current upstream kernel
#   ./scripts/fetch-kernel.sh 7.4.1        # pins a specific version
#
# Side effects:
#   work/linux-<VERSION>.tar.xz         (cached; not re-downloaded if present)
#   work/linux-<VERSION>/                (extracted source tree)
#   work/.kernel-version                 (contains "<VERSION>")

set -euo pipefail
source "$(dirname "$0")/common.sh"

need curl tar

VERSION="${1:-${KERNEL_VERSION:-}}"
if [[ -z "$VERSION" ]]; then
    info "Resolving current kernel from kernel.org…"
    # shellcheck source=sync-kernel-version.sh
    source "$(dirname "$0")/sync-kernel-version.sh"
    VERSION="$KERNEL_VERSION"
else
    dim "Using selected kernel version: $VERSION"
fi

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?(-rc[0-9]+)?$ ]] \
    || err "invalid kernel version: '$VERSION'"
if [[ "$VERSION" =~ ^([0-9]+\.[0-9]+)\.0(-rc[0-9]+)$ ]]; then
    VERSION="${BASH_REMATCH[1]}${BASH_REMATCH[2]}"
fi

ok "Target kernel: linux-${VERSION}"

TARBALL="${WORK_DIR}/linux-${VERSION}.tar.xz"
SRCDIR="${WORK_DIR}/linux-${VERSION}"
URL_BASE="https://cdn.kernel.org/pub/linux/kernel/v${VERSION%%.*}.x"
[[ "$VERSION" != *-rc* ]] || URL_BASE="$URL_BASE/testing"

# ── Download ────────────────────────────────────────────────────────────
if [[ -f "$TARBALL" ]]; then
    dim "tarball cached: $TARBALL"
else
    info "Downloading ${URL_BASE}/linux-${VERSION}.tar.xz"
    curl --proto '=https' --tlsv1.2 -fL --progress-bar -o "$TARBALL" "${URL_BASE}/linux-${VERSION}.tar.xz" \
        || err "download failed"
    ok "downloaded $(du -h "$TARBALL" | cut -f1)"
fi

# ── Extract ─────────────────────────────────────────────────────────────
if [[ -d "$SRCDIR" && -f "$SRCDIR/Makefile" ]]; then
    dim "source tree present: $SRCDIR"
else
    info "Extracting tarball…"
    rm -rf "$SRCDIR"
    tar -C "$WORK_DIR" -xJf "$TARBALL"
    [[ -f "$SRCDIR/Makefile" ]] || err "extract produced no Makefile at $SRCDIR"
    ok "extracted to $SRCDIR"
fi

# ── Record version (legacy marker, kept for backward compat) ────────────
echo "$VERSION" > "$WORK_DIR/.kernel-version"

# ── Normalised state: report old vs new ─────────────────────────────────
# Identity for the kernel is the version string. fetch_state_write returns
# 0 on unchanged, 10 on new/changed; we propagate that as our own exit code.
set +e
fetch_state_write "kernel" "$VERSION"
STATE_RC=$?
set -e

# ── Summary ─────────────────────────────────────────────────────────────
KVER=$(awk '/^VERSION[[:space:]]*=/{v=$3} /^PATCHLEVEL[[:space:]]*=/{p=$3} /^SUBLEVEL[[:space:]]*=/{s=$3} /^EXTRAVERSION[[:space:]]*=/{e=$3} END{print v"."p"."s e}' \
    "$SRCDIR/Makefile")
KVER_NORMALIZED="${KVER/.0-rc/-rc}"
[[ "$KVER_NORMALIZED" == "$VERSION" || "$KVER_NORMALIZED" == "$VERSION.0" ]] \
    || warn "Makefile reports $KVER, expected $VERSION"

ok "kernel ready: ${SRCDIR} (${KVER})"
exit "$STATE_RC"