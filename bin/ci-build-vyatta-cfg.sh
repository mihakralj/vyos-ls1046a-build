#!/bin/bash
# Build the Trixie-native config backend; rolling binaries still require Bookworm.
set -euo pipefail

DEST_DIR="$(mkdir -p "${1:?Usage: ci-build-vyatta-cfg.sh <DEST_DIR>}" && cd "$1" && pwd)"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/vyatta-cfg-build.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT

# Track the moving upstream migration branch used by vyos/vyatta-cfg#155.
REPO=https://github.com/c-po/vyatta-cfg.git
REF=move-to-overlayfs
git clone --quiet --depth=1 --branch "$REF" "$REPO" "$WORK_DIR/src"
COMMIT="$(git -C "$WORK_DIR/src" rev-parse HEAD)"
echo "### vyatta-cfg source: $REPO $REF $COMMIT"
apt-get build-dep -y "$WORK_DIR/src"
(
  cd "$WORK_DIR/src"
  dpkg-buildpackage -uc -us -b
)

for package in vyatta-cfg libvyatta-cfg1; do
  debs=("$WORK_DIR/${package}_"*.deb)
  if [[ "${#debs[@]}" -ne 1 || ! -f "${debs[0]}" ]]; then
    echo "::error::Expected exactly one native ${package} .deb" >&2
    exit 1
  fi
  deb="${debs[0]}"
  [[ "$(dpkg-deb -f "$deb" Architecture)" == "$(dpkg --print-architecture)" ]]
  if dpkg-deb -f "$deb" Depends | grep -Eq 'unionfs-fuse|libboost-filesystem1\.74|libapt-pkg(4\.12|5\.0|6\.0)'; then
    echo "::error::${package} still depends on Bookworm-only packages" >&2
    exit 1
  fi
  rm -f "$DEST_DIR/${package}_"*.deb
  cp -v "$deb" "$DEST_DIR/"
done
