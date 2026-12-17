#!/bin/bash
# ci-bootstrap-trixie-chroot.sh: create or rebuild the Debian 13 build tree
# used by CI (bin/ci-run-trixie-step.sh) from scratch (TX-2).
#
# Runs on the arm64 runner as root. By default does nothing if a valid Debian 13
# tree already exists, so CI can call it safely before every build.
#
# Usage:
#   sudo bash bin/ci-bootstrap-trixie-chroot.sh [ROOT]
#   sudo bash bin/ci-bootstrap-trixie-chroot.sh --rebuild [ROOT]
#   bash bin/ci-bootstrap-trixie-chroot.sh --check
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE="$(cd "$SCRIPT_DIR/.." && pwd)"
LIST="$SCRIPT_DIR/trixie-builder-packages.txt"

REBUILD=0
CHECK_ONLY=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --rebuild|--force) REBUILD=1; shift ;;
    --check) CHECK_ONLY=1; shift ;;
    --) shift; break ;;
    -*) echo "::error::Unknown option: $1" >&2; exit 2 ;;
    *) break ;;
  esac
done

# shellcheck source=../versions.lock
[ -f "$WORKSPACE/versions.lock" ] && . "$WORKSPACE/versions.lock"

ROOT=${1:-${TRIXIE_ROOT:-/mnt/builds/trixie-work/builder}}
MIRROR=${DEBIAN_MIRROR:-http://deb.debian.org/debian}

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  [[ -s "$LIST" ]] || { echo "::error::$LIST missing or empty" >&2; exit 1; }
  pkg_count=$(grep -vcE '^\s*(#|$)' "$LIST")
  echo "### ci-bootstrap-trixie-chroot check OK: root=$ROOT mirror=$MIRROR packages=$pkg_count"
  exit 0
fi

if [[ "$REBUILD" -eq 0 ]] && [[ -x "$ROOT/bin/bash" ]] && grep -qx 'VERSION_CODENAME=trixie' "$ROOT/etc/os-release"; then
  echo "### Trixie tree present: $ROOT"
  exit 0
fi

if [[ "$REBUILD" -eq 0 ]] && [[ -e "$ROOT" ]]; then
  echo "::error::$ROOT exists but is not a Debian 13 tree; move it away or pass --rebuild" >&2
  exit 1
fi

[[ "$(dpkg --print-architecture)" == arm64 ]] || { echo "::error::native arm64 host required" >&2; exit 1; }

# Refuse to touch $ROOT while any mount is active underneath it (prevents
# deleting bind-mounted host trees on --rebuild).
if [[ -e "$ROOT" ]] && awk -v p="$ROOT/" 'index($5 "/", p) == 1 { found=1 } END { exit !found }' /proc/self/mountinfo; then
  echo "::error::Active mounts detected under $ROOT; run bin/ci-cleanup-trixie-chroot.sh first" >&2
  exit 1
fi

rm -rf "$ROOT.new"   # left over from a failed attempt
mkdir -p "$(dirname "$ROOT")"
debootstrap --arch=arm64 trixie "$ROOT.new" "$MIRROR"
cp /etc/resolv.conf "$ROOT.new/etc/resolv.conf"
echo 'APT::Install-Recommends "0";' > "$ROOT.new/etc/apt/apt.conf.d/01norecommends"
if [[ -n "${DEBIAN_SNAPSHOT:-}" ]]; then
  echo 'Acquire::Check-Valid-Until "false";' > "$ROOT.new/etc/apt/apt.conf.d/02snapshot"
fi

mount -t proc proc "$ROOT.new/proc"
trap 'umount "$ROOT.new/proc" 2>/dev/null || true' EXIT
chroot "$ROOT.new" apt-get update
# shellcheck disable=SC2046
chroot "$ROOT.new" env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  $(grep -vE '^\s*(#|$)' "$LIST")
if [[ -f "$ROOT.new/etc/locale.gen" ]]; then
  sed -i 's/^# *en_US\.UTF-8 UTF-8/en_US.UTF-8 UTF-8/' "$ROOT.new/etc/locale.gen"
  chroot "$ROOT.new" locale-gen || true
fi
chroot "$ROOT.new" apt-get clean
umount "$ROOT.new/proc"
trap - EXIT

if [[ "$REBUILD" -eq 1 ]] && [[ -e "$ROOT" ]]; then
  rm -rf "$ROOT.old"
  mv "$ROOT" "$ROOT.old"
  mv "$ROOT.new" "$ROOT"
  rm -rf "$ROOT.old"
  echo "### Trixie tree rebuilt from scratch: $ROOT"
else
  mv "$ROOT.new" "$ROOT"
  echo "### Trixie tree created: $ROOT"
fi
