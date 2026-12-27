#!/bin/bash
# ci-check-required-packages.sh — T-OA-B1 required-package gate.
#
# Asserts that every locally-built required .deb is present in <packages_dir>
# and passes `dpkg-deb --info` integrity validation. Exits non-zero naming
# every missing or corrupt artifact.
#
# Usage:
#   bin/ci-check-required-packages.sh <packages_dir>
set -euo pipefail

PKG_DIR="${1:?Usage: ci-check-required-packages.sh <packages_dir>}"
[ -d "$PKG_DIR" ] || { echo "::error::FATAL: package directory does not exist: $PKG_DIR" >&2; exit 1; }

# Format: "<label>:<glob_pattern>"
# Excluded: *-dbg* (filtered out for linux-image)
REQUIRED_SPECS=(
  "linux-image:linux-image-*-vyos_*_arm64.deb"
  "vyos-fdo-modules:vyos-fdo-modules-*_arm64.deb"
  "accel-ppp-ng:accel-ppp-ng_*_arm64.deb"
  "jool:jool_*_arm64.deb"
  "nat-rtsp:nat-rtsp_*_arm64.deb"
  "vyos-ipt-netflow:vyos-ipt-netflow_*_arm64.deb"
  "vyos-1x:vyos-1x_*_arm64.deb"
  "vyos-http-api-tools:vyos-http-api-tools_*+mcp*_arm64.deb"
)
# Our own builds of newer packages (bin/ci-build-packages.sh): required on
# -trixie; -rolling takes upstream's from the VyOS repository and must not
# carry any of them.
TRIXIE_SPECS=(
  "strongswan:strongswan_6.1.0-*_all.deb"
  "strongswan-swanctl:strongswan-swanctl_6.1.0-*_arm64.deb"
  "charon-systemd:charon-systemd_6.1.0-*_arm64.deb"
  "libstrongswan:libstrongswan_6.1.0-*_arm64.deb"
  "python3-vici:python3-vici_6.1.0-*_all.deb"
  "wireguard-tools:wireguard-tools_1.0.20260223-*_arm64.deb"
  "squid:squid_7.8-*_arm64.deb"
  "squid-common:squid-common_7.8-*_all.deb"
  "openssh-common:openssh-common_10.6p2-*_arm64.deb"
  "openssh-client:openssh-client_10.6p2-*_arm64.deb"
  "openssh-server:openssh-server_10.6p2-*_arm64.deb"
  "openssh-sftp-server:openssh-sftp-server_10.6p2-*_arm64.deb"
)

missing=0
if [ "${RELEASE_CHANNEL:-trixie}" = trixie ]; then
  REQUIRED_SPECS+=("${TRIXIE_SPECS[@]}")
else
  for spec in "${TRIXIE_SPECS[@]}"; do
    while IFS= read -r f; do
      echo "::error::FATAL: ${RELEASE_CHANNEL} image carries trixie package $(basename "$f")" >&2
      missing=1
    done < <(find "$PKG_DIR" -maxdepth 1 -name "${spec#*:}" -type f 2>/dev/null)
  done
fi
for spec in "${REQUIRED_SPECS[@]}"; do
  label="${spec%%:*}"
  glob="${spec#*:}"
  found=""
  while IFS= read -r f; do
    case "$(basename "$f")" in
      *-dbg*) continue ;;
    esac
    found="$f"
    break
  done < <(find "$PKG_DIR" -maxdepth 1 -name "$glob" -type f 2>/dev/null | sort)

  if [ -z "$found" ]; then
    echo "::error::FATAL: required package '${label}' (${glob}) is MISSING from ${PKG_DIR}" >&2
    missing=1
    continue
  fi
  if ! dpkg-deb --info "$found" >/dev/null 2>&1; then
    echo "::error::FATAL: required package '${label}' is CORRUPT: ${found}" >&2
    missing=1
    continue
  fi
  echo "### Required package OK: ${label} -> $(basename "$found")"
done

if [ "$missing" -ne 0 ]; then
  echo "::error::FATAL: T-OA-B1 required-package gate failed — refusing to build an incomplete ISO" >&2
  exit 1
fi
python3 "$(dirname "${BASH_SOURCE[0]}")/ci_vpn_packages.py" check "$PKG_DIR"
echo "### T-OA-B1 required-package gate PASSED (${#REQUIRED_SPECS[@]} local packages plus stock VPN packages)"
