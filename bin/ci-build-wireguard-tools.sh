#!/bin/bash
# ci-build-wireguard-tools.sh — Build the current wireguard-tools for bookworm (T-FR-N1).
#
# Debian 12 ships wireguard-tools 1.0.20210914. The pinned Debian unstable
# packaging carries the current upstream release; it is a small userland-only
# package (wg, wg-quick) with no library dependencies, so it builds unchanged
# on bookworm apart from the systemd-dev build dependency.
#
# Usage:
#   bin/ci-build-wireguard-tools.sh <DEST_DIR>
#
# Env:
#   GITHUB_WORKSPACE   — repo root (default: ".")
#   RUNNER_TOOL_CACHE  — persistent cache root (default: "/tmp")
#   WIREGUARD_TOOLS_SKIP_CACHE=1 — force clean rebuild ignoring cache
set -euo pipefail

DEST_DIR="$(mkdir -p "${1:?Usage: ci-build-wireguard-tools.sh <DEST_DIR>}" && cd "$1" && pwd)"
WORKSPACE="$(cd "${GITHUB_WORKSPACE:-.}" && pwd)"

# shellcheck source=../versions.lock
. "$WORKSPACE/versions.lock"
WGT_REPO="https://salsa.debian.org/debian/wireguard.git"
WGT_TAG="${WIREGUARD_TOOLS_TAG:?WIREGUARD_TOOLS_TAG missing from versions.lock}"
WGT_COMMIT="${WIREGUARD_TOOLS_COMMIT:?WIREGUARD_TOOLS_COMMIT missing from versions.lock}"
WGT_PKG_VER="${WIREGUARD_TOOLS_PKG_VER:?WIREGUARD_TOOLS_PKG_VER missing from versions.lock}"

verify_bundle() {
  local dir="$1" f ver
  f="$(find "$dir" -maxdepth 1 -name "wireguard-tools_${WGT_PKG_VER}_*.deb" -type f | head -1)"
  if [ -z "$f" ]; then
    echo "::error::FATAL: wireguard-tools_${WGT_PKG_VER}_*.deb missing in $dir" >&2
    return 1
  fi
  ver="$(dpkg-deb -f "$f" Version 2>/dev/null || true)"
  if [ "$ver" != "$WGT_PKG_VER" ]; then
    echo "::error::FATAL: $f has Version='${ver}', expected '${WGT_PKG_VER}'" >&2
    return 1
  fi
}

WGT_HASH="$( {
  printf '%s\n%s\n%s\n' "$WGT_TAG" "$WGT_COMMIT" "$WGT_PKG_VER"
  cat "$WORKSPACE/bin/ci-build-wireguard-tools.sh"
} | sha256sum | cut -c1-16 )"

CACHE_ROOT="${RUNNER_TOOL_CACHE:-/tmp}/wireguard-tools-cache"
mkdir -p "$CACHE_ROOT"
find "$CACHE_ROOT" -maxdepth 1 -mindepth 1 -type d -mtime +14 -exec rm -rf {} + 2>/dev/null || true
CACHE_DIR="$CACHE_ROOT/wireguard-tools_${WGT_PKG_VER}_${WGT_HASH}"

publish() {
  rm -f "$DEST_DIR"/wireguard-tools_*.deb 2>/dev/null || true
  cp -v "$1"/wireguard-tools_*.deb "$DEST_DIR/"
}

if [ "${WIREGUARD_TOOLS_SKIP_CACHE:-0}" != "1" ] && [ -d "$CACHE_DIR" ]; then
  if verify_bundle "$CACHE_DIR"; then
    echo "### wireguard-tools cache HIT (${CACHE_DIR})"
    publish "$CACHE_DIR"
    touch "$CACHE_DIR"
    exit 0
  fi
  echo "### wireguard-tools cache entry incomplete/corrupt — evicting and rebuilding"
  rm -rf "$CACHE_DIR"
fi

echo "### Building wireguard-tools ${WGT_PKG_VER} from ${WGT_TAG} (${WGT_COMMIT})"

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/wireguard-tools-build.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT
SRC="$WORK_DIR/wireguard"
git clone --quiet --depth=1 --branch "$WGT_TAG" "$WGT_REPO" "$SRC" 2>/dev/null
ACTUAL_SHA="$(git -C "$SRC" rev-parse HEAD)"
if [ "$ACTUAL_SHA" != "$WGT_COMMIT" ]; then
  echo "::error::FATAL: ${WGT_TAG} resolved to ${ACTUAL_SHA}, expected ${WGT_COMMIT}" >&2
  exit 1
fi

# Debian 12 ships systemd.pc in `systemd`; systemd-dev was split out in trixie.
sed -i '/^ systemd-dev,$/d' "$SRC/debian/control"
if grep -q 'systemd-dev' "$SRC/debian/control"; then
  echo "::error::FATAL: systemd-dev build dependency adaptation did not apply" >&2
  exit 1
fi

export DEBEMAIL="maintainers@vyos.net"
export DEBFULLNAME="VyOS Package Maintainers"
(
  cd "$SRC"
  dch -v "$WGT_PKG_VER" "VyOS LS1046A build: wireguard-tools for bookworm" -b
  DEB_BUILD_OPTIONS="parallel=$(nproc) nocheck" dpkg-buildpackage -uc -us -tc -b -d
)

STAGE="$WORK_DIR/out"
mkdir -p "$STAGE"
cp "$WORK_DIR"/wireguard-tools_"${WGT_PKG_VER}"_*.deb "$STAGE/"
verify_bundle "$STAGE"

# The binary must report the pinned upstream release.
tmp="$(mktemp -d)"
dpkg-deb -x "$STAGE"/wireguard-tools_"${WGT_PKG_VER}"_*.deb "$tmp"
if ! "$tmp/usr/bin/wg" --version | grep -q "${WGT_PKG_VER%%-*}"; then
  echo "::error::FATAL: built wg does not report ${WGT_PKG_VER%%-*}" >&2
  rm -rf "$tmp"
  exit 1
fi
rm -rf "$tmp"

CACHE_STAGE="$CACHE_ROOT/.staging.$$.$WGT_HASH"
rm -rf "$CACHE_STAGE" "$CACHE_DIR"
mkdir -p "$CACHE_STAGE"
cp "$STAGE"/*.deb "$CACHE_STAGE/"
mv -T "$CACHE_STAGE" "$CACHE_DIR"

publish "$STAGE"
echo "### wireguard-tools ${WGT_PKG_VER} build & verification COMPLETE"
