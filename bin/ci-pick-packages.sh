#!/bin/bash
# ci-pick-packages.sh — Filter built debs and copy to packages/
# Called by: .github/workflows/auto-build.yml "Pick Packages" step
# Expects: GITHUB_WORKSPACE set
set -ex -o pipefail
cd "${GITHUB_WORKSPACE:-.}/vyos-build"

deb_files=$(find scripts/package-build -name "*.deb" -type f | \
  grep -v -- -dbg | \
  grep -v -- -dev | \
  grep -v -- -doc
)

ignore_packages=(
  charon-cmd
  dropbear-initramfs
  dropbear-run
  eapoltest
  frr-test-tools
  isc-dhcp-client-ddns
  isc-dhcp-common
  isc-dhcp-keama
  isc-dhcp-server
  isc-dhcp-server-ldap
  libnetsnmptrapd40
  libsnmp-perl
  libtac2-bin
  libyang-modules
  libyang-tools
  # python3-nftables
  rtr-tools
  sflowovsd.deb
  snmptrapd
  sstp-client
  strongswan-charon
  strongswan-nm
  strongswan-pki
  strongswan-starter
  tkmib
  waagent
  wide-dhcpv6-relay
  wide-dhcpv6-server
  vpp-plugin-devtools
  accel-ppp
)

mkdir -p packages
# Purge stale .deb files from prior runs (auto-build.yml uses clean: false).
rm -f packages/*.deb

for deb_file in $deb_files; do
  pkg_name="$(basename "$deb_file" | cut -d_ -f1)"
  if [[ " ${ignore_packages[*]} " == *" ${pkg_name} "* ]]; then
    echo "ignore $deb_file"
    continue
  fi
  cp "$deb_file" packages/
done

# T-FR-C1: optional local archive of feed-pinned .deb inputs so locked builds
# remain reproducible even after upstream package feeds roll forward.
if [ -n "${FEED_ARCHIVE_DIR:-}" ] && [ -d "${FEED_ARCHIVE_DIR}" ]; then
  echo "### Staging archived feed .debs from ${FEED_ARCHIVE_DIR}"
  while IFS= read -r -d '' arch_deb; do
    base=$(basename "$arch_deb")
    if [ ! -f "packages/$base" ]; then
      cp "$arch_deb" "packages/$base"
    fi
  done < <(find "${FEED_ARCHIVE_DIR}" -maxdepth 2 -name '*.deb' -type f -print0)
fi

# Stage pinned VPN packages (vendor or source-built) outside the recursive package-build sweep.
python3 "${GITHUB_WORKSPACE:-..}/bin/ci_vpn_packages.py" stage \
  packages data/live-build-config/includes.chroot "${RUNNER_TOOL_CACHE:-$HOME/.cache}/frontier-vpn"

ls -alh packages

### Validate critical packages are present — no silent fallback to upstream
#
# FDO (rewrite-in-progress): the legacy ASK-consume branch
# (ASK_KERNEL_TAG → packages.chroot/) was removed on the ask20 branch.
# The kernel is always built locally and staged under packages/.
KERNEL_PKGS=$(find packages -name 'linux-image-*.deb' ! -name '*-dbg*' | wc -l)
if [ "$KERNEL_PKGS" -eq 0 ]; then
  echo ""
  echo "###############################################################"
  echo "### FATAL: No linux-image .deb found in packages/           ###"
  echo "### The ISO would silently use the upstream VyOS kernel.    ###"
  echo "###############################################################"
  echo ""
  exit 1
fi
echo "### Package validation OK: $KERNEL_PKGS kernel image package(s) in packages/"

### Single-image: validate the FDO OOT module .deb is present
#
# The default `find scripts/package-build -name '*.deb'` glob above
# already sweeps in our vyos-fdo-modules-${KVER}_*_arm64.deb (produced by
# kernel/fdo/oot-modules/fdo/ci-build.sh under
# scripts/package-build/linux-kernel/) — no name-based filtering excludes
# it. This block is a fail-fast guard: if the OOT module didn't make it
# in, the ISO would silently boot without fdo.ko and the operator would
# only discover the omission after USB-booting the device. fdo.ko is built
# unconditionally in every single-image build (the ask-only gate was retired
# 2026-06-14) and ships dormant; see bin/ci-build-packages.sh.
FDO_MOD_PKGS=$(find packages -name 'vyos-fdo-modules-*.deb' | wc -l)
if [ "$FDO_MOD_PKGS" -eq 0 ]; then
    echo ""
    echo "###############################################################"
    echo "### FATAL: no vyos-fdo-modules-*.deb in packages/           ###"
    echo "### FDO OOT kernel module would be MISSING from the ISO.    ###"
    echo "###############################################################"
    echo ""
    exit 1
fi
echo "### FDO OOT validation OK: $FDO_MOD_PKGS FDO OOT module .deb(s) in packages/"
find packages -name 'vyos-fdo-modules-*.deb' -exec ls -lh {} \;

### T-OA-B1: Enforce full required-package gate across all locally built .debs
"${GITHUB_WORKSPACE:-..}/bin/ci-check-required-packages.sh" packages

### HOTFIX: Debian bookworm-backports is currently missing libhtp2 arm64 binary
### but suricata from bookworm-backports depends on it. We fetch it from snapshot.
echo "### Fetching missing libhtp2 from snapshot.debian.org..."
curl --proto '=https' --tlsv1.2 -sSfL "https://snapshot.debian.org/archive/debian/20260529T053103Z/pool/main/libh/libhtp/libhtp2_0.5.53-1~bpo12%2B1_arm64.deb" -o packages/libhtp2_0.5.53-1~bpo12+1_arm64.deb
echo "### Downloaded libhtp2:"
ls -l packages/libhtp2_0.5.53-1~bpo12+1_arm64.deb

