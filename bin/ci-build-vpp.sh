#!/bin/bash
# ci-build-vpp.sh — Build VPP 26.10 Debian packages for Trixie (T-FR-V1).
#
# Applies the 41 rebased VyOS VPP patches under data/vpp-2610-patches/ onto
# FDio VPP stable/2610 (selected via VPP_REF / VPP_COMMIT) and
# produces vpp, vpp-plugin-core, vpp-plugin-dpdk, and libvppinfra .debs.
#
# Usage:
#   bin/ci-build-vpp.sh <DEST_DIR>
#
# Env:
#   GITHUB_WORKSPACE — repo root (default: ".")
#   RUNNER_TOOL_CACHE — persistent cache root (default: "/tmp")
#   VPP_COMMIT — exact VPP source commit (required)
#   VPP_REF — source branch (default: stable/2610)
#   VPP_SKIP_CACHE=1 — force clean rebuild ignoring cache
#
# Build dependencies come from bin/ci-install-deps.sh (BUILD_VPP_2610=1).
set -euo pipefail

DEST_DIR="$(mkdir -p "${1:?Usage: ci-build-vpp.sh <DEST_DIR>}" && cd "$1" && pwd)"
WORKSPACE="$(cd "${GITHUB_WORKSPACE:-.}" && pwd)"

VPP_REPO="https://github.com/FDio/vpp.git"
VPP_REF="${VPP_REF:-stable/2610}"
VPP_COMMIT="${VPP_COMMIT:?VPP_COMMIT must be resolved before building}"
PATCH_DIR="$WORKSPACE/data/vpp-2610-patches"

[ -d "$PATCH_DIR" ] || { echo "::error::FATAL: $PATCH_DIR missing" >&2; exit 1; }
PATCH_COUNT=$(find "$PATCH_DIR" -maxdepth 1 -name '*.patch' | wc -l)
[ "$PATCH_COUNT" -ge 41 ] || { echo "::error::FATAL: expected >=41 VPP 26.10 patches, found $PATCH_COUNT" >&2; exit 1; }

verify_bundle() {
  local dir="$1" pkg f
  for pkg in vpp libvppinfra vpp-plugin-core; do
    f="$(find "$dir" -maxdepth 1 -name "${pkg}_26.10*.deb" -type f | head -1)"
    if [ -z "$f" ]; then
      echo "::error::FATAL: ${pkg}_26.10*.deb missing in $dir" >&2
      return 1
    fi
  done
  # VPP's CMake only warns and drops a plugin when one of its libraries is missing.
  f="$(find "$dir" -maxdepth 1 -name "vpp-plugin-core_26.10*.deb" -type f | head -1)"
  for pkg in af_xdp linux_cp; do
    if ! dpkg-deb --fsys-tarfile "$f" | tar -t | grep "/${pkg}_plugin\.so$" >/dev/null; then
      echo "::error::FATAL: $(basename "$f") has no ${pkg}_plugin.so" >&2
      return 1
    fi
  done
}

VPP_HASH="$( {
  printf '%s\n%s\n' "$VPP_REF" "$VPP_COMMIT"
  cat "$WORKSPACE/bin/ci-build-vpp.sh"
  sha256sum "$PATCH_DIR"/*.patch
} | sha256sum | cut -c1-16 )"

CACHE_ROOT="${RUNNER_TOOL_CACHE:-/tmp}/vpp-2610-cache"
mkdir -p "$CACHE_ROOT"
find "$CACHE_ROOT" -maxdepth 1 -mindepth 1 -type d -mtime +14 -exec rm -rf {} + 2>/dev/null || true
CACHE_DIR="$CACHE_ROOT/vpp_26.10_${VPP_COMMIT:0:12}_${VPP_HASH}"

publish() {
  rm -f "$DEST_DIR"/vpp_*.deb "$DEST_DIR"/vpp-plugin-*.deb "$DEST_DIR"/libvppinfra_*.deb "$DEST_DIR"/python3-vpp-api_*.deb 2>/dev/null || true
  cp -v "$1"/*.deb "$DEST_DIR/"
}

if [ "${VPP_SKIP_CACHE:-0}" != "1" ] && [ -d "$CACHE_DIR" ]; then
  if verify_bundle "$CACHE_DIR"; then
    echo "### VPP 26.10 cache HIT (${CACHE_DIR})"
    publish "$CACHE_DIR"
    touch "$CACHE_DIR"
    exit 0
  fi
  echo "### VPP 26.10 cache entry incomplete — evicting and rebuilding"
  rm -rf "$CACHE_DIR"
fi

echo "### Building VPP 26.10 from ${VPP_REF} (${VPP_COMMIT}) with ${PATCH_COUNT} patches"

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/vpp-2610-build.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT
SRC="$WORK_DIR/vpp"

git clone --quiet --filter=blob:none --branch "$VPP_REF" "$VPP_REPO" "$SRC"
git -C "$SRC" checkout --quiet "$VPP_COMMIT"

for p in "$PATCH_DIR"/*.patch; do
  echo "### VPP am: $(basename "$p")"
  git -C "$SRC" -c user.email=maintainers@vyos.net -c user.name=vyos am -q "$p" || {
    echo "::error::FATAL: VPP 26.10 patch failed: $p" >&2
    exit 1
  }
done

(
  cd "$SRC"
  make VPP_EXTRA_CMAKE_ARGS="-DVPP_ENABLE_SYSTEMD_NOTIFY=ON" pkg-deb
)

STAGE="$WORK_DIR/out"
mkdir -p "$STAGE"
cp "$SRC"/build-root/*.deb "$STAGE/"
verify_bundle "$STAGE"

rm -rf "$CACHE_DIR"
mkdir -p "$CACHE_DIR"
cp "$STAGE"/*.deb "$CACHE_DIR/"
publish "$CACHE_DIR"
