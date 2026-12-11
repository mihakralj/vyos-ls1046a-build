#!/bin/bash
# ci-build-strongswan.sh — Build latest Debian strongSwan (+vyos0) + python3-vici ARM64
# Debian packages with VyOS DMVPN/VICI/ML-KEM patches (T-OA-B9).
#
# Why we build strongSwan locally:
#   - Upstream strongSwan 6.1.0 fixes 11 CVEs (CVE-2026-78123..78135, including
#     reachable CVE-2026-78133 libcharon IKEv2 rekey UAF/RCE and CVE-2026-78135).
#   - Upstream vyos/vyos-build may lag Debian strongSwan; building the latest
#     Debian tag resolved by versions.lock gives an unambiguous,
#     version-verifiable <ver>+vyos0 package set (IKEv1 disabled by default).
#
# Usage:
#   bin/ci-build-strongswan.sh <DEST_DIR>
#
# Env:
#   GITHUB_WORKSPACE   — repo root (default: ".")
#   RUNNER_TOOL_CACHE  — persistent cache root (default: "/tmp")
#   STRONGSWAN_SKIP_CACHE=1 — force clean rebuild ignoring cache
set -euo pipefail

DEST_DIR="$(mkdir -p "${1:?Usage: ci-build-strongswan.sh <DEST_DIR>}" && cd "$1" && pwd)"
WORKSPACE="$(cd "${GITHUB_WORKSPACE:-.}" && pwd)"

# Resolve latest strongSwan Debian tag from versions.lock (no pins)
# shellcheck source=../versions.lock
. "$WORKSPACE/versions.lock"
STRONGSWAN_REPO="https://salsa.debian.org/debian/strongswan.git"
STRONGSWAN_TAG="${STRONGSWAN_TAG:?versions.lock did not resolve STRONGSWAN_TAG}"
STRONGSWAN_COMMIT="${STRONGSWAN_COMMIT:-}"
STRONGSWAN_PKG_VER="${STRONGSWAN_PKG_VER:?versions.lock did not resolve STRONGSWAN_PKG_VER}"
PATCH_DIR="$WORKSPACE/data/strongswan-patches"
NPROC="$(nproc)"

# Required .deb package names produced by this build (consumed by vyos-1x + ISO).
# Note: strongswan-charon is intentionally excluded — Debian's charon-systemd
# declares `Conflicts: strongswan-charon` and VyOS runs charon-systemd + swanctl.
# strongswan-starter is excluded too: its unit runs /usr/lib/ipsec/charon from
# strongswan-charon and fails at boot; swanctl satisfies the strongswan metapackage.
REQUIRED_PKGS=(
  strongswan
  strongswan-swanctl
  strongswan-libcharon
  charon-systemd
  libstrongswan
  libstrongswan-standard-plugins
  libstrongswan-extra-plugins
  libcharon-extra-plugins
  libcharon-extauth-plugins
  python3-vici
)

verify_bundle() {
  local dir="$1"
  local pkg f ver
  for pkg in "${REQUIRED_PKGS[@]}"; do
    f="$(find "$dir" -maxdepth 1 -name "${pkg}_${STRONGSWAN_PKG_VER}_*.deb" -type f | head -1)"
    if [ -z "$f" ]; then
      echo "::error::FATAL: strongSwan bundle missing ${pkg}_${STRONGSWAN_PKG_VER}_*.deb in $dir" >&2
      return 1
    fi
    ver="$(dpkg-deb -f "$f" Version 2>/dev/null || true)"
    if [ "$ver" != "$STRONGSWAN_PKG_VER" ]; then
      echo "::error::FATAL: $f has Version='${ver}', expected '${STRONGSWAN_PKG_VER}'" >&2
      return 1
    fi
  done
  # Confirm ML-KEM plugin (patch 0005) is packaged
  local extra_deb listing
  extra_deb="$(find "$dir" -maxdepth 1 -name "libstrongswan-extra-plugins_${STRONGSWAN_PKG_VER}_*.deb" -type f | head -1)"
  listing="$(dpkg-deb -c "$extra_deb")"
  if ! printf '%s\n' "$listing" | grep -q 'libstrongswan-ml\.so'; then
    echo "::error::FATAL: libstrongswan-ml.so missing from $extra_deb (patch 0005)" >&2
    return 1
  fi
  # Confirm python3-vici ships the vici Python package
  local vici_deb
  vici_deb="$(find "$dir" -maxdepth 1 -name "python3-vici_${STRONGSWAN_PKG_VER}_all.deb" -type f | head -1)"
  listing="$(dpkg-deb -c "$vici_deb")"
  if ! printf '%s\n' "$listing" | grep -q 'dist-packages/vici/__init__\.py'; then
    echo "::error::FATAL: vici Python package missing from $vici_deb" >&2
    return 1
  fi
  return 0
}

### 1. Content-hashed persistent cache check
SS_HASH="$( {
  printf '%s\n%s\n%s\n' "$STRONGSWAN_TAG" "$STRONGSWAN_COMMIT" "$STRONGSWAN_PKG_VER"
  cat "$WORKSPACE/bin/ci-build-strongswan.sh"
  find "$PATCH_DIR" -maxdepth 1 -name '*.patch' -type f | sort | xargs cat
} | sha256sum | cut -c1-16 )"

CACHE_ROOT="${RUNNER_TOOL_CACHE:-/tmp}/strongswan-cache"
mkdir -p "$CACHE_ROOT"
find "$CACHE_ROOT" -maxdepth 1 -mindepth 1 -type d -mtime +14 -exec rm -rf {} + 2>/dev/null || true
CACHE_DIR="$CACHE_ROOT/strongswan_${STRONGSWAN_PKG_VER}_${SS_HASH}"

if [ "${STRONGSWAN_SKIP_CACHE:-0}" != "1" ] && [ -d "$CACHE_DIR" ]; then
  if verify_bundle "$CACHE_DIR"; then
    echo "### strongSwan cache HIT (${CACHE_DIR})"
    rm -f "$DEST_DIR"/*strongswan*.deb "$DEST_DIR"/charon-*.deb "$DEST_DIR"/libcharon-*.deb "$DEST_DIR"/python3-vici_*.deb 2>/dev/null || true
    cp -v "$CACHE_DIR"/*.deb "$DEST_DIR/"
    touch "$CACHE_DIR"
    exit 0
  else
    echo "### strongSwan cache entry incomplete/corrupt — evicting and rebuilding"
    rm -rf "$CACHE_DIR"
  fi
fi

echo "### Building strongSwan ${STRONGSWAN_PKG_VER} from ${STRONGSWAN_TAG} (${STRONGSWAN_COMMIT})"

### 2. Clone resolved Debian strongSwan tag & verify it matches the resolved SHA
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/strongswan-build.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT

SRC="$WORK_DIR/strongswan"
git clone --quiet --depth=1 --branch "$STRONGSWAN_TAG" "$STRONGSWAN_REPO" "$SRC"
ACTUAL_SHA="$(git -C "$SRC" rev-parse HEAD)"
if [ "$ACTUAL_SHA" != "$STRONGSWAN_COMMIT" ]; then
  echo "::error::FATAL: strongSwan ${STRONGSWAN_TAG} resolved to ${ACTUAL_SHA}, expected ${STRONGSWAN_COMMIT}" >&2
  exit 1
fi
echo "### Verified strongSwan source SHA=${ACTUAL_SHA}"

### 3. Adapt debian/control for Debian Trixie & apply VyOS patches
# Debian Trixie splits systemd development metadata into systemd-dev.
# Match leading whitespace so libsystemd-dev is preserved. Also remove
# libldap2-dev and libnm-dev from Build-Depends since patch 0004 disables both.
sed -i '/libldap2-dev/d; /libnm-dev/d' "$SRC/debian/control"

for p in "$PATCH_DIR"/*.patch; do
  [ -f "$p" ] || continue
  echo "###   applying $(basename "$p")"
  git -C "$SRC" apply --3way --whitespace=nowarn "$p"
done

# Stamp changelog to ${STRONGSWAN_PKG_VER}
export DEBEMAIL="maintainers@vyos.net"
export DEBFULLNAME="VyOS Package Maintainers"
(
  cd "$SRC"
  dch --distribution "${DEBIAN_DIST:-trixie}" -v "$STRONGSWAN_PKG_VER" "VyOS LS1046A build: strongSwan ${STRONGSWAN_TAG#debian/} + DMVPN/VICI/ML-KEM (IKEv1 disabled by default)" -b
  DEB_BUILD_OPTIONS="parallel=${NPROC} nocheck" dpkg-buildpackage -uc -us -tc -b -d
)

### 4. Build python3-vici matching ${STRONGSWAN_PKG_VER} (mirrors vyos-build build-vici.sh)
VICI_SRC="$SRC/src/libcharon/plugins/vici/python"
[ -d "$VICI_SRC" ] || { echo "::error::FATAL: VICI python dir missing: $VICI_SRC" >&2; exit 1; }
mkdir -p "$VICI_SRC/debian"
cat > "$VICI_SRC/debian/control" <<'EOF'
Source: strongswan
Section: python
Priority: optional
Maintainer: VyOS Package Maintainers <maintainers@vyos.net>
Build-Depends: debhelper-compat (= 12), python3, python3-setuptools
Standards-Version: 4.5.1

Package: python3-vici
Architecture: all
Depends: ${misc:Depends}, ${python3:Depends}
Description: Native Python interface for strongSwan's VICI protocol
EOF
cat > "$VICI_SRC/debian/rules" <<'EOF'
#!/usr/bin/make -f

%:
	dh $@ --with python3
EOF
chmod 0755 "$VICI_SRC/debian/rules"
cat > "$VICI_SRC/debian/install" <<'EOF'
vici /usr/lib/python3/dist-packages/
EOF
cp "$SRC/debian/changelog" "$VICI_SRC/debian/"
(
  cd "$VICI_SRC"
  dpkg-buildpackage -uc -us -tc -b -d
)
cp "$SRC/src/libcharon/plugins/vici"/python3-vici_"${STRONGSWAN_PKG_VER}"_all.deb "$WORK_DIR/"

### 5. Stage, verify, cache, and copy into $DEST_DIR
STAGE="$WORK_DIR/out"
mkdir -p "$STAGE"
for pkg in "${REQUIRED_PKGS[@]}"; do
  deb="$(find "$WORK_DIR" -maxdepth 1 -name "${pkg}_${STRONGSWAN_PKG_VER}_*.deb" -type f | head -1)"
  [ -n "$deb" ] || { echo "::error::FATAL: build did not produce ${pkg}_${STRONGSWAN_PKG_VER}_*.deb" >&2; exit 1; }
  cp "$deb" "$STAGE/"
done

# Verify IKEv1 was NOT compiled in (T-OA-B9 accounting for strongSwan 6.1.0
# IKEv1-disabled default) via exported ELF symbols in libcharon.so.*.
CHARON_LIB_DEB="$STAGE/strongswan-libcharon_${STRONGSWAN_PKG_VER}_arm64.deb"
mkdir -p "$WORK_DIR/check-charon"
dpkg-deb -x "$CHARON_LIB_DEB" "$WORK_DIR/check-charon"
LIBCHARON_SO="$(find "$WORK_DIR/check-charon" -name 'libcharon.so.*' -type f | head -1)"
if [ -z "$LIBCHARON_SO" ]; then
  echo "::error::FATAL: libcharon.so.* missing from $CHARON_LIB_DEB" >&2
  exit 1
fi
CHARON_SYMS="$(nm -D "$LIBCHARON_SO")"
if ! printf '%s\n' "$CHARON_SYMS" | grep -q 'task_manager_v2_create'; then
  echo "::error::FATAL: libcharon in $CHARON_LIB_DEB missing task_manager_v2_create" >&2
  exit 1
fi
if printf '%s\n' "$CHARON_SYMS" | grep -qE 'task_manager_v1_create|keymat_v1_create'; then
  echo "::error::FATAL: libcharon in $CHARON_LIB_DEB unexpectedly exports IKEv1 symbols" >&2
  exit 1
fi
echo "### Verified: libcharon exports IKEv2 (task_manager_v2_create) and omits IKEv1 symbols"

# VyOS vpn_ipsec.py and python3-vici use /var/run/charon.vici (patch 0006).
SWANCTL_DEB="$STAGE/strongswan-swanctl_${STRONGSWAN_PKG_VER}_arm64.deb"
mkdir -p "$WORK_DIR/check-swanctl"
dpkg-deb -x "$SWANCTL_DEB" "$WORK_DIR/check-swanctl"
VICI_URIS="$(grep -rhao 'unix://[^"]*charon\.vici' "$WORK_DIR/check-swanctl/usr/lib/ipsec" | sort -u)"
if [ "$VICI_URIS" != "unix:///run/charon.vici" ]; then
  echo "::error::FATAL: vici socket is '${VICI_URIS}', VyOS expects unix:///run/charon.vici" >&2
  exit 1
fi
echo "### Verified: vici socket unix:///run/charon.vici"

verify_bundle "$STAGE"

# Atomically publish to persistent cache
CACHE_STAGE="$CACHE_ROOT/.staging.$$.$SS_HASH"
rm -rf "$CACHE_STAGE" "$CACHE_DIR"
mkdir -p "$CACHE_STAGE"
cp "$STAGE"/*.deb "$CACHE_STAGE/"
mv -T "$CACHE_STAGE" "$CACHE_DIR"

rm -f "$DEST_DIR"/*strongswan*.deb "$DEST_DIR"/charon-*.deb "$DEST_DIR"/libcharon-*.deb "$DEST_DIR"/python3-vici_*.deb 2>/dev/null || true
cp -v "$STAGE"/*.deb "$DEST_DIR/"
echo "### strongSwan ${STRONGSWAN_PKG_VER} build & verification COMPLETE (${#REQUIRED_PKGS[@]} packages)"
