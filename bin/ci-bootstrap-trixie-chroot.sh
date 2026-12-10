#!/bin/bash
# ci-bootstrap-trixie-chroot.sh: create the Debian 13 tree that CI builds in (bin/ci-run-trixie-step.sh).
# Runs on the arm64 runner as root. Does nothing if the tree exists, so CI can call it before every build.
#   sudo bash bin/ci-bootstrap-trixie-chroot.sh [ROOT]
set -euo pipefail
ROOT=${1:-${TRIXIE_ROOT:-/mnt/builds/trixie-work/builder}}
LIST="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/trixie-builder-packages.txt"
MIRROR=${DEBIAN_MIRROR:-http://deb.debian.org/debian}

if [[ -x "$ROOT/bin/bash" ]] && grep -qx 'VERSION_CODENAME=trixie' "$ROOT/etc/os-release"; then
  echo "### Trixie tree present: $ROOT"; exit 0
fi
[[ ! -e "$ROOT" ]] || { echo "::error::$ROOT exists but is not a Debian 13 tree; move it away first" >&2; exit 1; }
[[ "$(dpkg --print-architecture)" == arm64 ]] || { echo "::error::native arm64 host required" >&2; exit 1; }

rm -rf "$ROOT.new"   # left over from a failed attempt
debootstrap --arch=arm64 trixie "$ROOT.new" "$MIRROR"
cp /etc/resolv.conf "$ROOT.new/etc/resolv.conf"
echo 'APT::Install-Recommends "0";' > "$ROOT.new/etc/apt/apt.conf.d/01norecommends"
mount -t proc proc "$ROOT.new/proc"
trap 'umount "$ROOT.new/proc"' EXIT
chroot "$ROOT.new" apt-get update
# shellcheck disable=SC2046
chroot "$ROOT.new" env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  $(grep -vE '^\s*(#|$)' "$LIST")
chroot "$ROOT.new" apt-get clean
umount "$ROOT.new/proc"; trap - EXIT
mv "$ROOT.new" "$ROOT"
echo "### Trixie tree created: $ROOT"
