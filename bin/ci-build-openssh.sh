#!/bin/bash
# ci-build-openssh.sh — Build OpenSSH 10.x Debian packages for bookworm (T-FR-PQ4).
#
# Why we build OpenSSH locally:
#   - Debian 12 ships OpenSSH 9.2, which has no mlkem768x25519-sha256 key
#     exchange (added in 9.9, default since 10.0) and carries older
#     security fixes than the current release.
#   - OpenSSH does its own ML-KEM, so a bookworm build against libssl 3.0 is
#     sufficient; no OpenSSL 3.5 is needed for the SSH key exchange.
#
# The pinned Debian unstable packaging is adapted for bookworm: libwtmpdb and
# the GNOME askpass are not available there, so they are dropped.
#
# Usage:
#   bin/ci-build-openssh.sh <DEST_DIR>
#
# Env:
#   GITHUB_WORKSPACE   — repo root (default: ".")
#   RUNNER_TOOL_CACHE  — persistent cache root (default: "/tmp")
#   OPENSSH_SKIP_CACHE=1 — force clean rebuild ignoring cache
set -euo pipefail

DEST_DIR="$(mkdir -p "${1:?Usage: ci-build-openssh.sh <DEST_DIR>}" && cd "$1" && pwd)"
WORKSPACE="$(cd "${GITHUB_WORKSPACE:-.}" && pwd)"

# shellcheck source=../versions.lock
. "$WORKSPACE/versions.lock"
OPENSSH_REPO="https://salsa.debian.org/ssh-team/openssh.git"
OPENSSH_COMMIT="${OPENSSH_COMMIT:?OPENSSH_COMMIT missing from versions.lock}"
OPENSSH_DEB_VER="${OPENSSH_DEB_VER:?OPENSSH_DEB_VER missing from versions.lock}"
OPENSSH_PKG_VER="${OPENSSH_PKG_VER:?OPENSSH_PKG_VER missing from versions.lock}"
NPROC="$(nproc)"

REQUIRED_PKGS=(
  openssh-common
  openssh-client
  openssh-server
  openssh-sftp-server
)

# .deb file names carry no epoch.
FILE_VER="${OPENSSH_PKG_VER#*:}"

verify_bundle() {
  local dir="$1" pkg f ver
  for pkg in "${REQUIRED_PKGS[@]}"; do
    f="$(find "$dir" -maxdepth 1 -name "${pkg}_${FILE_VER}_*.deb" -type f | head -1)"
    if [ -z "$f" ]; then
      echo "::error::FATAL: OpenSSH bundle missing ${pkg}_${FILE_VER}_*.deb in $dir" >&2
      return 1
    fi
    ver="$(dpkg-deb -f "$f" Version 2>/dev/null || true)"
    if [ "$ver" != "$OPENSSH_PKG_VER" ]; then
      echo "::error::FATAL: $f has Version='${ver}', expected '${OPENSSH_PKG_VER}'" >&2
      return 1
    fi
  done
  return 0
}

# Prove the built client really offers the post-quantum hybrid key exchange.
verify_kex() {
  local dir="$1" tmp kex
  tmp="$(mktemp -d)"
  dpkg-deb -x "$(find "$dir" -maxdepth 1 -name "openssh-client_${FILE_VER}_*.deb" | head -1)" "$tmp"
  kex="$("$tmp/usr/bin/ssh" -Q kex 2>&1 || true)"
  rm -rf "$tmp"
  for want in mlkem768x25519-sha256 sntrup761x25519-sha512; do
    if ! printf '%s\n' "$kex" | grep -q "^${want}"; then
      echo "::error::FATAL: built ssh does not offer ${want}" >&2
      return 1
    fi
  done
  return 0
}

### 1. Content-hashed persistent cache
OS_HASH="$( {
  printf '%s\n%s\n' "$OPENSSH_COMMIT" "$OPENSSH_PKG_VER"
  cat "$WORKSPACE/bin/ci-build-openssh.sh"
} | sha256sum | cut -c1-16 )"

CACHE_ROOT="${RUNNER_TOOL_CACHE:-/tmp}/openssh-cache"
mkdir -p "$CACHE_ROOT"
find "$CACHE_ROOT" -maxdepth 1 -mindepth 1 -type d -mtime +14 -exec rm -rf {} + 2>/dev/null || true
CACHE_DIR="$CACHE_ROOT/openssh_${FILE_VER}_${OS_HASH}"

publish() {
  rm -f "$DEST_DIR"/openssh-common_*.deb "$DEST_DIR"/openssh-client_*.deb "$DEST_DIR"/openssh-server_*.deb "$DEST_DIR"/openssh-sftp-server_*.deb 2>/dev/null || true
  cp -v "$1"/*.deb "$DEST_DIR/"
}

if [ "${OPENSSH_SKIP_CACHE:-0}" != "1" ] && [ -d "$CACHE_DIR" ]; then
  if verify_bundle "$CACHE_DIR" && verify_kex "$CACHE_DIR"; then
    echo "### OpenSSH cache HIT (${CACHE_DIR})"
    publish "$CACHE_DIR"
    touch "$CACHE_DIR"
    exit 0
  fi
  echo "### OpenSSH cache entry incomplete/corrupt — evicting and rebuilding"
  rm -rf "$CACHE_DIR"
fi

echo "### Building OpenSSH ${OPENSSH_PKG_VER} from ${OPENSSH_REPO} @ ${OPENSSH_COMMIT}"

### 2. Fetch the pinned packaging commit and verify it
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/openssh-build.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT
SRC="$WORK_DIR/openssh"
git init --quiet "$SRC"
git -C "$SRC" fetch --quiet --depth=1 "$OPENSSH_REPO" "$OPENSSH_COMMIT"
git -C "$SRC" checkout --quiet FETCH_HEAD
ACTUAL_VER="$(dpkg-parsechangelog -l "$SRC/debian/changelog" -SVersion)"
if [ "$ACTUAL_VER" != "$OPENSSH_DEB_VER" ]; then
  echo "::error::FATAL: OpenSSH packaging at ${OPENSSH_COMMIT} is ${ACTUAL_VER}, expected ${OPENSSH_DEB_VER}" >&2
  exit 1
fi

### 3. Adapt the packaging for bookworm
# libwtmpdb does not exist in Debian 12; utmp/wtmp stays in use there.
sed -i '/^ libwtmpdb-dev,$/d' "$SRC/debian/control"
sed -i '/--with-wtmpdb/d' "$SRC/debian/rules"
if grep -rq wtmpdb "$SRC/debian/control" "$SRC/debian/rules"; then
  echo "::error::FATAL: wtmpdb reference remains after bookworm adaptation" >&2
  exit 1
fi

# bookworm's dh_installsystemd only finds units under lib/systemd/system, while
# the unstable packaging installs them under usr/lib/systemd/system.
sed -i 's# usr/lib/systemd/system# lib/systemd/system#' "$SRC/debian/openssh-server.install"
if grep -q ' usr/lib/systemd/system' "$SRC/debian/openssh-server.install"; then
  echo "::error::FATAL: systemd unit path adaptation did not apply" >&2
  exit 1
fi

export DEBEMAIL="maintainers@vyos.net"
export DEBFULLNAME="VyOS Package Maintainers"
(
  cd "$SRC"
  dch -v "$OPENSSH_PKG_VER" "VyOS LS1046A build: OpenSSH ${OPENSSH_DEB_VER} for bookworm (mlkem768x25519-sha256)" -b
  DEB_BUILD_PROFILES="pkg.openssh.nognome" \
  DEB_BUILD_OPTIONS="parallel=${NPROC} nocheck" \
    dpkg-buildpackage -uc -us -tc -b -d
)

### 4. Stage, verify, cache, and publish
STAGE="$WORK_DIR/out"
mkdir -p "$STAGE"
for pkg in "${REQUIRED_PKGS[@]}"; do
  deb="$(find "$WORK_DIR" -maxdepth 1 -name "${pkg}_${FILE_VER}_*.deb" -type f | head -1)"
  [ -n "$deb" ] || { echo "::error::FATAL: build did not produce ${pkg}_${FILE_VER}_*.deb" >&2; exit 1; }
  cp "$deb" "$STAGE/"
done

verify_bundle "$STAGE"
verify_kex "$STAGE"

CACHE_STAGE="$CACHE_ROOT/.staging.$$.$OS_HASH"
rm -rf "$CACHE_STAGE" "$CACHE_DIR"
mkdir -p "$CACHE_STAGE"
cp "$STAGE"/*.deb "$CACHE_STAGE/"
mv -T "$CACHE_STAGE" "$CACHE_DIR"

publish "$STAGE"
echo "### OpenSSH ${OPENSSH_PKG_VER} build & verification COMPLETE (${#REQUIRED_PKGS[@]} packages)"
