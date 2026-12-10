#!/bin/bash
set -euo pipefail

ROOT=/mnt/builds/trixie-work/builder

if [[ ! -x "$ROOT/bin/bash" ]] || ! grep -qx 'VERSION_CODENAME=trixie' "$ROOT/etc/os-release"; then
  echo "::error::Trixie rootfs is missing or is not Debian 13: $ROOT (bin/ci-bootstrap-trixie-chroot.sh creates it)" >&2
  exit 1
fi
if [[ "$(dpkg --print-architecture)" != arm64 ]]; then
  echo "::error::Runner must be native arm64; cross-compilation is not supported" >&2
  exit 1
fi

for mount_name in dev proc sys; do
  target="$ROOT/$mount_name"
  if ! mountpoint -q "$target"; then
    mount --rbind "/$mount_name" "$target"
    mount --make-rslave "$target"
  fi
done

for source in "$RUNNER_WORKSPACE" "$GITHUB_WORKSPACE" "$RUNNER_TEMP"; do
  [[ -n "$source" && "$source" == /* && "$source" != / ]] || {
    echo "::error::Invalid runner path for Trixie chroot: $source" >&2
    exit 1
  }
  target="$ROOT$source"
  mkdir -p "$target"
  # A parent bind may already expose this path; do not stack redundant mounts.
  if [[ "$source" -ef "$target" ]]; then
    continue
  fi
  if mountpoint -q "$target"; then
    mount --make-rprivate "$target"
    umount --recursive "$target"
  fi
  mount --bind "$source" "$target"
  mount --make-private "$target"
done

echo "### Trixie chroot prepared at $ROOT"
