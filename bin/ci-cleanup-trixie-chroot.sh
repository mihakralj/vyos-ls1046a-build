#!/bin/bash
set -euo pipefail

ROOT=/mnt/builds/trixie-work/builder
cd /
for source in "$RUNNER_TEMP" "$GITHUB_WORKSPACE" "$RUNNER_WORKSPACE"; do
  [[ -n "$source" && "$source" == /* && "$source" != / ]] || continue
  target="$ROOT$source"
  if mountpoint -q "$target"; then
    mount --make-rprivate "$target"
    umount --recursive "$target"
  fi
done
echo "### Trixie chroot runner mounts cleaned"
