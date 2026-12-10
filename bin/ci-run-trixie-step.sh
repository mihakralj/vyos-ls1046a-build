#!/bin/bash
set -euo pipefail

exec chroot /mnt/builds/trixie-work/builder /bin/bash --noprofile --norc -e -o pipefail -c '
  cd -- "${GITHUB_WORKSPACE:?GITHUB_WORKSPACE is required}"
  exec /bin/bash --noprofile --norc -e -o pipefail "$1"
' -- "${1:?Step script is required}"
