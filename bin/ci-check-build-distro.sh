#!/bin/bash
set -euo pipefail

DEBIAN_DIST="${DEBIAN_DIST:-trixie}"
# shellcheck disable=SC1091
source /etc/os-release

if [[ "${ID:-}" != debian || "${VERSION_CODENAME:-}" != "$DEBIAN_DIST" ]]; then
  echo "::error::Build environment must be Debian ${DEBIAN_DIST}; found ${PRETTY_NAME:-unknown}" >&2
  exit 1
fi

ARCH="$(dpkg --print-architecture)"
if [[ "$ARCH" != arm64 ]]; then
  echo "::error::LS1046A builds require a native arm64 host; found ${ARCH}" >&2
  exit 1
fi

echo "### Build host verified: Debian ${DEBIAN_DIST} (${ARCH})"
