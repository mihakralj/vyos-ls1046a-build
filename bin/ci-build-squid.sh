#!/bin/bash
# ci-build-squid.sh — build squid 7.8 for bookworm.
#
# VyOS's package is 7.6-2. 7.7 fixes CVE-2026-61642, CVE-2026-62846 and
# SQUID-2026:6 to :9. Remove this script once the VyOS repository has 7.7 or later.
#
# Usage: bin/ci-build-squid.sh <DEST_DIR>
set -euo pipefail

DEST_DIR="$(mkdir -p "${1:?Usage: ci-build-squid.sh <DEST_DIR>}" && cd "$1" && pwd)"
WORKSPACE="$(cd "${GITHUB_WORKSPACE:-.}" && pwd)"

# shellcheck source=../versions.lock
. "$WORKSPACE/versions.lock"
REPO="https://salsa.debian.org/squid-team/squid.git"
PKG_VER="${SQUID_PKG_VER:?missing from versions.lock}"

HASH="$( { echo "$SQUID_COMMIT $SQUID_CONTROL_COMMIT $PKG_VER"; cat "$WORKSPACE/bin/ci-build-squid.sh"; } | sha256sum | cut -c1-16)"
CACHE_ROOT="${RUNNER_TOOL_CACHE:-/tmp}/squid-cache"
CACHE_DIR="$CACHE_ROOT/squid_${PKG_VER}_${HASH}"
mkdir -p "$CACHE_ROOT"

if [ ! -d "$CACHE_DIR" ]; then
  echo "### Building squid $PKG_VER"
  WORK="$(mktemp -d "${TMPDIR:-/tmp}/squid-build.XXXXXX")"
  trap 'rm -rf "$WORK"' EXIT
  git init --quiet "$WORK/squid"
  cd "$WORK/squid"
  git fetch --quiet --depth=1 "$REPO" "$SQUID_CONTROL_COMMIT"
  git fetch --quiet --depth=1 "$REPO" "$SQUID_COMMIT"
  git checkout --quiet "$SQUID_COMMIT"
  # 7.7 moved to debhelper 14, which bookworm does not have. The older control file only differs in what that implies.
  git checkout --quiet "$SQUID_CONTROL_COMMIT" -- debian/control
  export DEBEMAIL="maintainers@vyos.net" DEBFULLNAME="VyOS Package Maintainers"
  dch -v "$PKG_VER" "VyOS LS1046A build: squid for bookworm" -b
  DEB_BUILD_OPTIONS="parallel=$(nproc) nocheck" dpkg-buildpackage -uc -us -b

  STAGE="$(mktemp -d "$CACHE_ROOT/.staging.XXXXXX")"
  cp "$WORK/squid_${PKG_VER}"_*.deb "$WORK/squid-common_${PKG_VER}"_*.deb "$STAGE/"
  mv -T "$STAGE" "$CACHE_DIR"
fi
rm -f "$DEST_DIR"/squid_*.deb "$DEST_DIR"/squid-common_*.deb
cp -v "$CACHE_DIR"/*.deb "$DEST_DIR/"
