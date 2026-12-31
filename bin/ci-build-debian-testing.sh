#!/bin/bash
# ci-build-debian-testing.sh — build unpatched packages from Debian testing for Trixie.
#
# Trixie's squid (6.13) and haproxy (3.0.11) are older than what VyOS ships on
# Bookworm (7.6 and 3.0.29); N1 also rebuilds libbpf (1.8+), xdp-tools/libxdp1
# (1.6.3+) and iproute2 (7.3+) from Debian testing with libbpf built and
# installed into the chroot first so downstream packages compile against its
# headers. apt verifies the sources against Debian's keys.
#
# Usage: bin/ci-build-debian-testing.sh <DEST_DIR>      (root, in the Trixie build chroot)
set -euo pipefail

DEST_DIR="$(mkdir -p "${1:?Usage: ci-build-debian-testing.sh <DEST_DIR>}" && cd "$1" && pwd)"
CACHE_ROOT="${RUNNER_TOOL_CACHE:-/tmp}/debian-testing-cache"
MIRROR="${DEBIAN_MIRROR:-http://deb.debian.org/debian}"
export DEBIAN_FRONTEND=noninteractive

# Explicit build order: libbpf must build and install libbpf-dev before
# xdp-tools and iproute2 compile against it.
SOURCES=(libbpf xdp-tools iproute2 squid haproxy)

# source package => binary packages copied into DEST_DIR (shipped in the ISO)
declare -A WANT=(
  [libbpf]="libbpf1"
  [xdp-tools]="libxdp1"
  [iproute2]="iproute2"
  [squid]="squid squid-common"
  [haproxy]="haproxy"
)

# source package => extra binary packages cached under build-deps/ and installed
# into the build chroot (never copied into DEST_DIR / ISO).
declare -A BUILD_DEPS_WANT=(
  [libbpf]="libbpf-dev"
)

WORK="$(mktemp -d "${TMPDIR:-/tmp}/debian-testing.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$CACHE_ROOT" "$WORK/lists/partial"
find "$CACHE_ROOT" -mindepth 1 -maxdepth 1 -type d -mtime +14 -exec rm -rf {} +

# Private source lists, so that the chroot itself stays plain Trixie. Binary
# packages from testing are never visible; backports only has debhelper 14.
KEY=/usr/share/keyrings/debian-archive-keyring.gpg
cat > "$WORK/sources.list" <<S
deb-src [signed-by=$KEY] $MIRROR testing main
deb [signed-by=$KEY] $MIRROR trixie main
deb [signed-by=$KEY] $MIRROR trixie-updates main
deb [signed-by=$KEY] $MIRROR trixie-proposed-updates main
deb [signed-by=$KEY] $MIRROR trixie-backports main
S
APT=(apt-get -qq -o Dir::Etc::sourcelist="$WORK/sources.list" -o Dir::Etc::sourceparts=/dev/null
     -o Dir::State::lists="$WORK/lists" -o APT::Sandbox::User=root)
"${APT[@]}" update

for src in "${SOURCES[@]}"; do
  ver="$("${APT[@]}" source --only-source --print-uris "$src" | sed -nE "s/^'[^']*' ${src}_([^ ]+)\.dsc .*/\1/p")"
  [ -n "$ver" ] || { echo "::error::FATAL: no source package $src in Debian testing" >&2; exit 1; }
  cache="$CACHE_ROOT/${src}_${ver}"
  bdeps="${BUILD_DEPS_WANT[$src]:-}"
  need_build=0
  if [ ! -d "$cache" ]; then
    need_build=1
  elif [ -n "$bdeps" ] && [ ! -d "$cache/build-deps" ]; then
    # Upgrade older cache entries that predate build-deps/ caching.
    rm -rf "$cache"
    need_build=1
  fi
  if [ "$need_build" -eq 1 ]; then
    echo "### Building $src $ver from Debian testing"
    mkdir "$WORK/$src"
    (
      cd "$WORK/$src"
      "${APT[@]}" source --only-source "$src"
      cd "$src"-*/
      if grep -q 'debhelper-compat (= 14)' debian/control; then
        "${APT[@]}" install -y -t trixie-backports debhelper
      fi
      "${APT[@]}" build-dep -y ./
      DEB_BUILD_OPTIONS="parallel=$(nproc) nocheck" dpkg-buildpackage -us -uc -b
    )
    stage="$(mktemp -d "$CACHE_ROOT/.staging.XXXXXX")"
    for pkg in ${WANT[$src]}; do cp "$WORK/$src/${pkg}_${ver}"_*.deb "$stage/"; done
    if [ -n "$bdeps" ]; then
      mkdir -p "$stage/build-deps"
      for pkg in $bdeps; do cp "$WORK/$src/${pkg}_${ver}"_*.deb "$stage/build-deps/"; done
    fi
    mv -T "$stage" "$cache"
  fi
  touch "$cache"
  if [ -n "$bdeps" ]; then
    echo "### Installing freshly built $src build-deps into chroot"
    dpkg -i "$cache"/*.deb "$cache/build-deps"/*.deb || "${APT[@]}" install -f -y
  fi
  for pkg in ${WANT[$src]}; do rm -f "$DEST_DIR/${pkg}"_*.deb; done
  cp -v "$cache"/*.deb "$DEST_DIR/"
done
