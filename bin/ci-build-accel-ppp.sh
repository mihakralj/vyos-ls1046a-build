#!/bin/bash
# ci-build-accel-ppp.sh — Build accel-ppp-ng ARM64 packages (daemon + kernel modules)
#
# Called from: ci-build-packages.sh, after kernel build while $KSRC still exists
# Expects: GITHUB_WORKSPACE set, kernel source tree at $1 (absolute path)
#
# Produces: accel-ppp-ng_*_arm64.deb (daemon + ipoe.ko + vlan_mon.ko)
#           copied into the calling directory (linux-kernel package-build dir)
#
# Why this exists: VyOS upstream build-accel-ppp-ng.sh requires building VPP
# from source first (cd ../vpp/ && ./build.py). This ALWAYS fails on ARM64
# because VPP source libraries aren't available in the ARM64 builder image.
# Our script builds accel-ppp-ng without VPP plugin support (VPP itself stays
# in the ISO as a pre-built package — only the optional PPPoE→VPP fast-path
# plugin is skipped).
#
# Source: github.com/accel-ppp/accel-ppp-ng (same repo as VyOS's package.toml)
set -xo pipefail
# NOTE: intentionally NOT using set -e. We handle errors explicitly below
# to provide clear diagnostics instead of silent failures.

KSRC_ABS="${1:?Usage: ci-build-accel-ppp.sh /path/to/kernel-source}"
DEST_DIR="${2:-$(pwd)}"
WORKSPACE="${GITHUB_WORKSPACE:-.}"

# Match VyOS upstream package.toml commit (vyos-build linux-kernel
# package.toml, 2026-10-29). Must contain a9e5f8b (T9187): on >= 6.6 an
# ETH_P_ALL packet_type needs af_packet_net, else dev_add_pack() WARNs and
# vlan_mon never registers its tap (seen on .185, image 2026.11.05-0322).
ACCEL_COMMIT="9c2c18e"
ACCEL_SRC=""

### Locate accel-ppp-ng source — reuse build.py's clone if available
# build.py clones into the linux-kernel package-build dir
BUILDPY_CLONE="$DEST_DIR/accel-ppp-ng"
WORKSPACE_CLONE="$WORKSPACE/accel-ppp-ng"

if [ -d "$BUILDPY_CLONE/.git" ]; then
  echo "### Reusing build.py's accel-ppp-ng clone at $BUILDPY_CLONE"
  ACCEL_SRC="$BUILDPY_CLONE"
elif [ -d "$WORKSPACE_CLONE/.git" ]; then
  echo "### Reusing workspace accel-ppp-ng clone at $WORKSPACE_CLONE"
  ACCEL_SRC="$WORKSPACE_CLONE"
else
  echo "### Cloning accel-ppp-ng source"
  if git clone --depth=50 https://github.com/accel-ppp/accel-ppp-ng.git "$WORKSPACE_CLONE" 2>&1; then
    ACCEL_SRC="$WORKSPACE_CLONE"
  else
    echo "ERROR: Failed to clone accel-ppp-ng repository"
    exit 1
  fi
fi

cd "$ACCEL_SRC" || exit 1
git reset --hard HEAD 2>/dev/null || true
git clean --force -d -x 2>/dev/null || true
if ! git cat-file -e "${ACCEL_COMMIT}^{commit}" 2>/dev/null; then
  git fetch --quiet origin 2>&1 || true
  git cat-file -e "${ACCEL_COMMIT}^{commit}" 2>/dev/null \
    || git fetch --quiet --unshallow origin 2>&1 || true
fi
if ! git checkout --quiet "$ACCEL_COMMIT"; then
  echo "ERROR: accel-ppp-ng commit $ACCEL_COMMIT not available"
  exit 1
fi
echo "### accel-ppp-ng at $(git rev-parse --short=12 HEAD)"
if ! grep -q 'vlan_pt.af_packet_net' drivers/vlan_mon/vlan_mon.c; then
  echo "ERROR: vlan_mon.c lacks the af_packet_net fix (T9187); ETH_P_ALL tap would not register"
  exit 1
fi

### Extract kernel version from built linux-image .deb
KIMAGE_DEB=$(find "$DEST_DIR" -maxdepth 1 -name 'linux-image-*.deb' ! -name '*-dbg*' | head -1)
if [ -z "$KIMAGE_DEB" ]; then
  echo "ERROR: No linux-image .deb found in $DEST_DIR — kernel must be built first"
  exit 1
fi
KVER=$(basename "$KIMAGE_DEB" | sed 's/^linux-image-//; s/_.*$//')
echo "### Kernel version for module ABI matching: $KVER"
# modules_prepare and the CMake-driven `make -C $KDIR M=...` regenerate
# kernel.release; without LOCALVERSION they produce `6.x.y+` vermagic and
# the board rejects the modules. Inherit the shipped suffix (-vyos).
KERNEL_BASE=$(awk '
  $1 == "VERSION" && $2 == "=" { version = $3 }
  $1 == "PATCHLEVEL" && $2 == "=" { patchlevel = $3 }
  $1 == "SUBLEVEL" && $2 == "=" { sublevel = $3 }
  $1 == "EXTRAVERSION" && $2 == "=" { extra = $3 }
  END {
    if (version != "" && patchlevel != "" && sublevel != "")
      printf "%s.%s.%s%s\n", version, patchlevel, sublevel, extra
  }
' "$KSRC_ABS/Makefile")
case "$KVER" in
  "$KERNEL_BASE") LOCALVERSION="" ;;
  "$KERNEL_BASE"-*) LOCALVERSION="${KVER#"$KERNEL_BASE"}" ;;
  *) echo "ERROR: package kernel $KVER does not match source Makefile release $KERNEL_BASE"; exit 1 ;;
esac
export LOCALVERSION
echo "### Kernel source base: $KERNEL_BASE (LOCALVERSION=$LOCALVERSION)"

### Prepare kernel tree for out-of-tree module builds
echo "### Preparing kernel tree for module builds"
make -C "$KSRC_ABS" modules_prepare ARCH=arm64 2>&1 | tail -5 || true

### Install build dependencies (install individually so one failure doesn't block others)
echo "### Installing accel-ppp-ng build dependencies"
apt-get update -qq 2>/dev/null || true

# These are critical — cmake WILL fail without them
CRITICAL_DEPS="cmake libpcre2-dev libssl-dev"
for dep in $CRITICAL_DEPS; do
  if ! dpkg -l "$dep" 2>/dev/null | grep -q '^ii'; then
    echo "### Installing critical dependency: $dep"
    apt-get install -y --no-install-recommends "$dep" 2>&1 || {
      echo "ERROR: Failed to install critical dependency: $dep"
      echo "  cmake requires libpcre2-dev (PCRE2) and libssl-dev"
      echo "  (Note: VyOS's package.toml only installs libpcre3-dev = PCRE1)"
      exit 1
    }
  fi
done

# Optional deps — nice to have but not fatal
for dep in libsnmp-dev liblua5.3-dev libnl-genl-3-dev; do
  dpkg -l "$dep" 2>/dev/null | grep -q '^ii' || \
    apt-get install -y --no-install-recommends "$dep" 2>/dev/null || \
    echo "WARNING: optional dependency $dep not available"
done

### Verify critical libraries exist before cmake
for lib in pcre2-8 ssl; do
  if ! find /usr/lib -name "lib${lib}*.so" -o -name "lib${lib}*.so.*" 2>/dev/null | head -1 | grep -q .; then
    echo "ERROR: lib${lib} not found — cmake will fail"
    exit 1
  fi
done
echo "### Dependencies verified: libpcre2-8 and libssl present"

### Apply VyOS patches if present
PATCH_DIR="$WORKSPACE/vyos-build/scripts/package-build/linux-kernel/patches/accel-ppp-ng"
if [ -d "$PATCH_DIR" ]; then
  cd "$ACCEL_SRC" || exit 1
  # Drop .gitattributes so Mergiraf is wired as the merge driver for source
  # files when --3way needs to fall back to a real 3-way merge.
  cat > "$ACCEL_SRC/.gitattributes" <<'GITATTR'
*.c     merge=mergiraf
*.h     merge=mergiraf
*.py    merge=mergiraf
*.json  merge=mergiraf
*.yml   merge=mergiraf
*.yaml  merge=mergiraf
*.toml  merge=mergiraf
*.xml   merge=mergiraf
GITATTR
  for patch in "$PATCH_DIR"/*; do
    [ -f "$patch" ] || continue
    echo "I: Apply patch: $(basename "$patch")"
    git apply --3way --whitespace=nowarn "$patch" \
      || echo "WARNING: $(basename "$patch") failed"
  done
fi

### Build with cmake + make + cpack (same approach as VyOS's build-accel-ppp-ng.sh)
echo "### Configuring accel-ppp-ng with cmake"
rm -rf "$ACCEL_SRC/build"
mkdir -p "$ACCEL_SRC/build"
cd "$ACCEL_SRC/build" || exit 1

# No VPP plugin on ARM64 — VPP build-from-source isn't available
# VPP itself remains in the ISO as a pre-built package
echo "### cmake: VPP plugin DISABLED (ARM64 — no VPP source build)"

if ! cmake -DBUILD_IPOE_DRIVER=TRUE \
    -DBUILD_VLAN_MON_DRIVER=TRUE \
    -DCMAKE_INSTALL_PREFIX=/usr \
    -DKDIR="$KSRC_ABS" \
    -DLUA=5.3 \
    -DMODULES_KDIR="$KVER" \
    -DCPACK_TYPE=Debian12 \
    .. 2>&1; then
  echo ""
  echo "### cmake configuration FAILED. Diagnostics:"
  echo "  KSRC_ABS=$KSRC_ABS"
  echo "  KVER=$KVER"
  echo "  ACCEL_SRC=$ACCEL_SRC"
  dpkg -l libpcre2-dev libssl-dev 2>/dev/null || true
  find /usr/lib -name "libpcre2*" 2>/dev/null || true
  exit 1
fi

echo "### Building accel-ppp-ng"
if ! make -j"$(nproc)" 2>&1; then
  echo ""
  echo "### make FAILED. This is likely a kernel module build failure."
  echo "### Retrying WITHOUT kernel modules (daemon-only)..."
  rm -rf "$ACCEL_SRC/build"
  mkdir -p "$ACCEL_SRC/build"
  cd "$ACCEL_SRC/build" || exit 1
  cmake -DBUILD_IPOE_DRIVER=FALSE \
      -DBUILD_VLAN_MON_DRIVER=FALSE \
      -DCMAKE_INSTALL_PREFIX=/usr \
      -DLUA=5.3 \
      -DCPACK_TYPE=Debian12 \
      .. 2>&1 || { echo "ERROR: cmake daemon-only also failed"; exit 1; }
  make -j"$(nproc)" 2>&1 || { echo "ERROR: make daemon-only also failed"; exit 1; }
  echo "### Built daemon-only (no ipoe.ko/vlan_mon.ko kernel modules)"
fi

### Sign (then xz-compress) kernel modules with the key vmlinux trusts.
# Upstream sign-modules.sh silently no-ops unless /tmp/ephemeral.{key,pem}
# exist, which never happens here; CPack then fails on missing *.ko.xz
# (vyos-build accel-ppp-ng patch 0001 installs ${KMOD_EXT}=.ko.xz when
# CONFIG_MODULE_COMPRESS_XZ=y). Sign with the persistent F-217 key, verify
# vermagic, and compress after signing (--keep so CMake doesn't rebuild an
# unsigned .ko during cpack's preinstall).
SIGN_KEY="$WORKSPACE/ask-persistent-keys/signing_key.pem"
SIGN_CERT="$WORKSPACE/ask-persistent-keys/signing_key.x509"
if [ ! -f "$SIGN_KEY" ] || [ ! -f "$SIGN_CERT" ]; then
  SIGN_KEY="$KSRC_ABS/certs/signing_key.pem"
  SIGN_CERT="$KSRC_ABS/certs/signing_key.x509"
fi
SIGN_FILE="$KSRC_ABS/scripts/sign-file"
KMODS=$(find . -type f -name '*.ko')
if [ -n "$KMODS" ]; then
  if [ ! -x "$SIGN_FILE" ] || [ ! -f "$SIGN_KEY" ] || [ ! -f "$SIGN_CERT" ]; then
    echo "ERROR: cannot sign accel-ppp-ng modules (sign-file=$SIGN_FILE key=$SIGN_KEY cert=$SIGN_CERT)"
    exit 1
  fi
  COMPRESS_XZ=0
  grep -qx 'CONFIG_MODULE_COMPRESS_XZ=y' "$KSRC_ABS/.config" 2>/dev/null && COMPRESS_XZ=1
  for mod in $KMODS; do
    VERMAGIC=$(modinfo -F vermagic "$mod" 2>/dev/null || strings "$mod" | sed -n 's/^vermagic=//p' | head -1)
    case "$VERMAGIC" in
      "$KVER "*) ;;
      *) echo "ERROR: $mod vermagic '$VERMAGIC' does not match kernel $KVER"; exit 1 ;;
    esac
    echo "### Signing $mod (vermagic: $VERMAGIC)"
    "$SIGN_FILE" sha512 "$SIGN_KEY" "$SIGN_CERT" "$mod" || { echo "ERROR: sign-file failed for $mod"; exit 1; }
    tail -c 28 "$mod" | grep -q '~Module signature appended~' || { echo "ERROR: $mod has no signature after signing"; exit 1; }
    if [ "$COMPRESS_XZ" -eq 1 ]; then
      rm -f "$mod.xz"
      xz --compress --keep --check=crc32 --lzma2=dict=1MiB "$mod" || { echo "ERROR: xz failed for $mod"; exit 1; }
    fi
  done
fi

### Package with cpack
echo "### Creating .deb with cpack"
if ! cpack -G DEB 2>&1; then
  echo "ERROR: cpack -G DEB failed"
  ls -la *.deb 2>/dev/null || true
  exit 1
fi

### Rename and collect output
ACCEL_VER=$(cd "$ACCEL_SRC" || exit 1 && git describe --always --tags 2>/dev/null || echo "unknown")
ARCH=$(dpkg --print-architecture)
DEBS_FOUND=0

for deb in "$ACCEL_SRC/build/"*.deb; do
  [ -f "$deb" ] || continue
  FINAL_NAME="accel-ppp-ng_${ACCEL_VER}_${ARCH}.deb"
  cp "$deb" "$DEST_DIR/$FINAL_NAME"
  echo "  → $FINAL_NAME → $DEST_DIR/"
  DEBS_FOUND=$((DEBS_FOUND + 1))
done

if [ "$DEBS_FOUND" -eq 0 ]; then
  echo "ERROR: accel-ppp-ng build produced no .deb files"
  exit 1
fi

echo "### accel-ppp-ng ARM64 build complete: $DEBS_FOUND package(s)"