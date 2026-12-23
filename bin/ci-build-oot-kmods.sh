#!/bin/bash
# ci-build-oot-kmods.sh — Build, sign, SKID-verify, and package stock-VyOS OOT
# kernel modules (jool, nat-rtsp, vyos-ipt-netflow) for LS1046A ARM64.
#
# Why a dedicated script instead of upstream vyos-build/build.py:
#   1. vyos-build/build.py swallows individual package build errors and exits 0.
#   2. Upstream sign-modules.sh silently no-ops unless /tmp/ephemeral.{key,pem}
#      exists, and does not verify the key matches the persistent signing key
#      embedded in vmlinuz (CONFIG_MODULE_SIG_FORCE=y -> "Key was rejected").
#   3. We build directly against the post-bindeb-pkg headers snapshot (with
#      shipped .config restored), sign every .ko with ask-persistent-keys,
#      assert the embedded signature SKID matches vmlinuz's cert, and fail
#      closed on any error.
#
# Usage:
#   bin/ci-build-oot-kmods.sh <KSRC_OR_SNAP_KSRC> <PKG_DIR> [PATCH_DIR_BASE]
#
# Inputs:
#   $1  KSRC           — kernel source or extracted linux-headers tree
#   $2  PKG_DIR        — directory containing linux-image-*-vyos_*_arm64.deb
#                        (output .debs are written here)
#   $3  PATCH_DIR_BASE — optional vyos-build/.../linux-kernel/patches directory
#                        (defaults to "$PKG_DIR/patches")
#
# Env:
#   GITHUB_WORKSPACE   — repo root (default: ".")
#   SIGN_KEY           — optional override for signing_key.pem
#   SIGN_CERT          — optional override for signing_key.x509
#
# Outputs in $PKG_DIR:
#   jool_4.1.15-vyos_arm64.deb              (jool/jool_siit/joold + 3 .ko)
#   nat-rtsp_<ver>_arm64.deb                (nf_conntrack_rtsp.ko + nf_nat_rtsp.ko)
#   vyos-ipt-netflow_<ver>_arm64.deb        (ipt_NETFLOW.ko + libip*t_NETFLOW.so)
set -euo pipefail

KSRC_INPUT="${1:?Usage: ci-build-oot-kmods.sh <KSRC> <PKG_DIR> [PATCH_DIR_BASE]}"
PKG_DIR="$(cd "${2:?PKG_DIR required}" && pwd)"
PATCH_DIR_BASE="${3:-$PKG_DIR/patches}"
WORKSPACE="${GITHUB_WORKSPACE:-.}"
ARCH_DEB="arm64"
NPROC="$(nproc)"

# Upstream pins matching vyos/vyos-build rolling (22325421cc64, 2026-12-03)
JOOL_VERSION="4.1.15"
JOOL_URL="https://github.com/NICMx/Jool/archive/refs/tags/v${JOOL_VERSION}.tar.gz"
NAT_RTSP_REPO="https://github.com/maru-sama/rtsp-linux.git"
NAT_RTSP_COMMIT="5aeee02"
IPT_NETFLOW_REPO="https://github.com/nuclearcat/ipt-netflow.git"
IPT_NETFLOW_COMMIT="6135551"

### 1. Resolve exact KVER from the built linux-image .deb
KIMAGE_DEB="$(find "$PKG_DIR" -maxdepth 1 -name 'linux-image-*-vyos_*_arm64.deb' ! -name '*-dbg*' | head -1)"
if [ -z "$KIMAGE_DEB" ]; then
  echo "::error::FATAL: no linux-image-*-vyos_*_arm64.deb in $PKG_DIR" >&2
  exit 1
fi
KVER="$(basename "$KIMAGE_DEB" | sed 's/^linux-image-//; s/_.*$//')"
KERNEL_BASE=$(awk '
  $1 == "VERSION" && $2 == "=" { version = $3 }
  $1 == "PATCHLEVEL" && $2 == "=" { patchlevel = $3 }
  $1 == "SUBLEVEL" && $2 == "=" { sublevel = $3 }
  $1 == "EXTRAVERSION" && $2 == "=" { extra = $3 }
  END {
    if (version != "" && patchlevel != "" && sublevel != "")
      printf "%s.%s.%s%s\n", version, patchlevel, sublevel, extra
  }
' "$(readlink -f "$KSRC_INPUT")/Makefile")
case "$KVER" in
  "$KERNEL_BASE") LOCALVERSION="" ;;
  "$KERNEL_BASE"-*) LOCALVERSION="${KVER#"$KERNEL_BASE"}" ;;
  *) echo "::error::FATAL: package kernel $KVER does not match source Makefile release $KERNEL_BASE" >&2; exit 1 ;;
esac
export LOCALVERSION
echo "### ci-build-oot-kmods: target KVER=${KVER} (source=${KERNEL_BASE}, LOCALVERSION=${LOCALVERSION})"

### 2. Resolve working kernel build directory (prefer oot-kernel-snapshot)
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/oot-kmods.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT

KSRC="$(readlink -f "$KSRC_INPUT")"
SNAP_KSRC="$PKG_DIR/oot-kernel-snapshot/ksrc"
if [ ! -f "$KSRC/Module.symvers" ] || [ ! -x "$KSRC/scripts/sign-file" ]; then
  if [ -e "$SNAP_KSRC" ]; then
    KSRC="$(readlink -f "$SNAP_KSRC")"
  fi
fi
[ -f "$KSRC/Module.symvers" ] || { echo "::error::FATAL: $KSRC/Module.symvers missing" >&2; exit 1; }
[ -x "$KSRC/scripts/sign-file" ] || { echo "::error::FATAL: $KSRC/scripts/sign-file missing" >&2; exit 1; }

# ipt-netflow's ./configure requires $KSRC/.config (not shipped in linux-headers .deb).
if [ ! -f "$KSRC/.config" ]; then
  mkdir -p "$WORK_DIR/kimg"
  dpkg-deb -x "$KIMAGE_DEB" "$WORK_DIR/kimg"
  KCONF="$(find "$WORK_DIR/kimg/boot" -maxdepth 1 -name "config-${KVER}" | head -1)"
  [ -f "$KCONF" ] || KCONF="$(find "$WORK_DIR/kimg/boot" -maxdepth 1 -name 'config-*' | head -1)"
  [ -f "$KCONF" ] || { echo "::error::FATAL: could not extract /boot/config-${KVER} from $KIMAGE_DEB" >&2; exit 1; }
  cp "$KCONF" "$KSRC/.config"
  echo "### Restored $KSRC/.config from $KIMAGE_DEB"
fi

### 3. Resolve and verify signing key (must match persistent kernel key)
SIGN_KEY="${SIGN_KEY:-$WORKSPACE/ask-persistent-keys/signing_key.pem}"
SIGN_CERT="${SIGN_CERT:-$WORKSPACE/ask-persistent-keys/signing_key.x509}"
if [ ! -f "$SIGN_KEY" ] || [ ! -f "$SIGN_CERT" ]; then
  SIGN_KEY="$KSRC/certs/signing_key.pem"
  SIGN_CERT="$KSRC/certs/signing_key.x509"
fi
[ -f "$SIGN_KEY" ] || { echo "::error::FATAL: module signing key missing: $SIGN_KEY" >&2; exit 1; }
[ -f "$SIGN_CERT" ] || { echo "::error::FATAL: module signing cert missing: $SIGN_CERT" >&2; exit 1; }

cert_field() {
  local flag="$1"
  local out=""
  out="$(openssl x509 -in "$SIGN_CERT" -inform DER -noout "$flag" 2>/dev/null || \
         openssl x509 -in "$SIGN_CERT" -inform PEM -noout "$flag" 2>/dev/null || true)"
  printf '%s\n' "$out"
}

EXPECTED_SERIAL="$(cert_field -serial | sed 's/^serial=//' | tr -d ' :' | tr '[:lower:]' '[:upper:]')"
EXPECTED_SKID="$(openssl x509 -in "$SIGN_CERT" -inform DER -noout -ext subjectKeyIdentifier 2>/dev/null \
  | tail -1 | tr -d ' :' | tr '[:lower:]' '[:upper:]' || true)"
if [ -z "$EXPECTED_SKID" ]; then
  EXPECTED_SKID="$(openssl x509 -in "$SIGN_CERT" -inform PEM -noout -ext subjectKeyIdentifier 2>/dev/null \
    | tail -1 | tr -d ' :' | tr '[:lower:]' '[:upper:]' || true)"
fi
[ -n "$EXPECTED_SERIAL" ] || [ -n "$EXPECTED_SKID" ] || { echo "::error::FATAL: could not read serial/SKID from $SIGN_CERT" >&2; exit 1; }
echo "### Module signing cert serial=${EXPECTED_SERIAL:-none} SKID=${EXPECTED_SKID:-none}"

COMPRESS_XZ=0
if grep -qx 'CONFIG_MODULE_COMPRESS_XZ=y' "$KSRC/.config"; then
  COMPRESS_XZ=1
fi

MODINFO_BIN="$(command -v modinfo || echo /sbin/modinfo)"
[ -x "$MODINFO_BIN" ] || { echo "::error::FATAL: modinfo not found" >&2; exit 1; }

sign_and_verify_ko() {
  local ko="$1"
  [ -f "$ko" ] || { echo "::error::FATAL: expected module missing: $ko" >&2; exit 1; }
  local vm
  vm="$("$MODINFO_BIN" -F vermagic "$ko" | awk '{print $1}')"
  if [ "$vm" != "$KVER" ]; then
    echo "::error::FATAL: vermagic mismatch on $ko: got '$vm', expected '$KVER'" >&2
    exit 1
  fi
  "$KSRC/scripts/sign-file" sha512 "$SIGN_KEY" "$SIGN_CERT" "$ko"
  local sig_key
  sig_key="$("$MODINFO_BIN" -F sig_key "$ko" | tr -d ' :' | tr '[:lower:]' '[:upper:]')"
  if [ -z "$sig_key" ] || { [ "$sig_key" != "$EXPECTED_SERIAL" ] && [ "$sig_key" != "$EXPECTED_SKID" ]; }; then
    echo "::error::FATAL: signature key mismatch on $ko: got '$sig_key', expected serial '$EXPECTED_SERIAL' or SKID '$EXPECTED_SKID'" >&2
    exit 1
  fi
  echo "###   signed+verified $(basename "$ko") (vermagic=$vm, sig_key=$sig_key)"
  if [ "$COMPRESS_XZ" -eq 1 ]; then
    # The kernel's xz decoder rejects CRC64 streams (status 6); match the kernel's own options.
    xz -f --check=crc32 --lzma2=dict=1MiB "$ko"
  fi
}

write_depmod_maintscripts() {
  local deb_dir="$1"
  local need_ldconfig="${2:-0}"
  cat > "$deb_dir/DEBIAN/postinst" <<EOF
#!/bin/sh
set -e
if [ -d "/lib/modules/${KVER}" ]; then
  depmod -a "${KVER}" || true
fi
$([ "$need_ldconfig" -eq 1 ] && echo "ldconfig || true")
EOF
  cat > "$deb_dir/DEBIAN/postrm" <<EOF
#!/bin/sh
set -e
if [ -d "/lib/modules/${KVER}" ]; then
  depmod -a "${KVER}" || true
fi
$([ "$need_ldconfig" -eq 1 ] && echo "ldconfig || true")
EOF
  chmod 0755 "$deb_dir/DEBIAN/postinst" "$deb_dir/DEBIAN/postrm"
}

verify_deb_modules() {
  local deb="$1"
  shift
  dpkg-deb --info "$deb" >/dev/null
  local listing
  listing="$(dpkg-deb -c "$deb")"
  for expected in "$@"; do
    if ! printf '%s\n' "$listing" | grep -qE "$expected"; then
      echo "::error::FATAL: $deb missing expected member matching '$expected'" >&2
      exit 1
    fi
  done
  echo "### Verified $(basename "$deb") ($(stat -c '%s bytes' "$deb"))"
}

###############################################################################
# 4. Build nat-rtsp (nf_conntrack_rtsp.ko + nf_nat_rtsp.ko)
###############################################################################
echo "### Building nat-rtsp (${NAT_RTSP_COMMIT})"
RTSP_SRC="$WORK_DIR/nat-rtsp"
if [ -d "$PKG_DIR/nat-rtsp/.git" ]; then
  cp -a "$PKG_DIR/nat-rtsp" "$RTSP_SRC"
else
  git clone --quiet "$NAT_RTSP_REPO" "$RTSP_SRC"
fi
git -C "$RTSP_SRC" reset --hard HEAD >/dev/null
git -C "$RTSP_SRC" clean -fdx >/dev/null
git -C "$RTSP_SRC" checkout --quiet "$NAT_RTSP_COMMIT"
KERNEL_MAJOR="${KERNEL_BASE%%.*}"
KERNEL_VERSION_PART="${KERNEL_BASE#*.}"
KERNEL_MINOR="${KERNEL_VERSION_PART%%.*}"
if (( KERNEL_MAJOR > 7 || (KERNEL_MAJOR == 7 && KERNEL_MINOR >= 3) )); then
  RTSP_KERNEL_API_PATCH="$WORKSPACE/kernel/oot-modules/nat-rtsp/7.3-helper-api.patch"
  [ -f "$RTSP_KERNEL_API_PATCH" ] || {
    echo "::error::FATAL: nat-rtsp compatibility patch missing: $RTSP_KERNEL_API_PATCH" >&2
    exit 1
  }
  git -C "$RTSP_SRC" apply --check "$RTSP_KERNEL_API_PATCH"
  git -C "$RTSP_SRC" apply "$RTSP_KERNEL_API_PATCH"
  echo "### Applied nat-rtsp Linux 7.3+ helper API compatibility patch"
fi
make -C "$RTSP_SRC" KERNELDIR="$KSRC" -j"$NPROC"

RTSP_VER="0.0+${NAT_RTSP_COMMIT}-vyos"
RTSP_STAGE="$WORK_DIR/pkg-nat-rtsp"
mkdir -p "$RTSP_STAGE/DEBIAN" "$RTSP_STAGE/lib/modules/${KVER}/extra"
install -m 0644 "$RTSP_SRC/nf_conntrack_rtsp.ko" "$RTSP_STAGE/lib/modules/${KVER}/extra/nf_conntrack_rtsp.ko"
install -m 0644 "$RTSP_SRC/nf_nat_rtsp.ko" "$RTSP_STAGE/lib/modules/${KVER}/extra/nf_nat_rtsp.ko"
sign_and_verify_ko "$RTSP_STAGE/lib/modules/${KVER}/extra/nf_conntrack_rtsp.ko"
sign_and_verify_ko "$RTSP_STAGE/lib/modules/${KVER}/extra/nf_nat_rtsp.ko"
cat > "$RTSP_STAGE/DEBIAN/control" <<EOF
Package: nat-rtsp
Version: ${RTSP_VER}
Section: kernel
Priority: optional
Architecture: ${ARCH_DEB}
Maintainer: VyOS LS1046A Community Build <maintainers@vyos.net>
Depends: linux-image-${KVER}
Description: Connection tracking and NAT support for RTSP
 Netfilter conntrack and NAT helper kernel modules for the RTSP protocol.
EOF
write_depmod_maintscripts "$RTSP_STAGE" 0
rm -f "$PKG_DIR"/nat-rtsp_*_"${ARCH_DEB}".deb
RTSP_DEB="$PKG_DIR/nat-rtsp_${RTSP_VER}_${ARCH_DEB}.deb"
dpkg-deb --root-owner-group --build "$RTSP_STAGE" "$RTSP_DEB" >/dev/null
verify_deb_modules "$RTSP_DEB" \
  "lib/modules/${KVER}/extra/nf_conntrack_rtsp\.ko" \
  "lib/modules/${KVER}/extra/nf_nat_rtsp\.ko"

###############################################################################
# 5. Build jool (userspace jool/jool_siit/joold + 3 signed kernel modules)
###############################################################################
echo "### Building jool (${JOOL_VERSION})"
JOOL_TAR="$WORK_DIR/jool-${JOOL_VERSION}.tar.gz"
curl --proto '=https' --tlsv1.2 -fsSL "$JOOL_URL" -o "$JOOL_TAR"
tar -xzf "$JOOL_TAR" -C "$WORK_DIR"
JOOL_SRC="$WORK_DIR/Jool-${JOOL_VERSION}"
if (( KERNEL_MAJOR > 7 || (KERNEL_MAJOR == 7 && KERNEL_MINOR >= 2) )); then
  JOOL_KERNEL_API_PATCH="$WORKSPACE/kernel/oot-modules/jool/7.2-snmp-fold.patch"
  [ -f "$JOOL_KERNEL_API_PATCH" ] || {
    echo "::error::FATAL: Jool compatibility patch missing: $JOOL_KERNEL_API_PATCH" >&2
    exit 1
  }
  patch --dry-run -p1 -d "$JOOL_SRC" < "$JOOL_KERNEL_API_PATCH"
  patch -p1 -d "$JOOL_SRC" < "$JOOL_KERNEL_API_PATCH"
  echo "### Applied Jool Linux 7.2+ SNMP fold compatibility patch"
fi
(
  cd "$JOOL_SRC"
  ./autogen.sh
  ./configure --prefix=/usr --sysconfdir=/etc
  make -j"$NPROC"
)
make -C "$KSRC" M="$JOOL_SRC/src/mod/common" modules -j"$NPROC"
make -C "$KSRC" M="$JOOL_SRC/src/mod/nat64" modules -j"$NPROC"
make -C "$KSRC" M="$JOOL_SRC/src/mod/siit" modules -j"$NPROC"

JOOL_VER="${JOOL_VERSION}-1vyos"
JOOL_STAGE="$WORK_DIR/pkg-jool"
mkdir -p "$JOOL_STAGE/DEBIAN" "$JOOL_STAGE/lib/modules/${KVER}/extra"
make -C "$JOOL_SRC" DESTDIR="$JOOL_STAGE" install >/dev/null
install -m 0644 "$JOOL_SRC/src/mod/common/jool_common.ko" "$JOOL_STAGE/lib/modules/${KVER}/extra/jool_common.ko"
install -m 0644 "$JOOL_SRC/src/mod/nat64/jool.ko" "$JOOL_STAGE/lib/modules/${KVER}/extra/jool.ko"
install -m 0644 "$JOOL_SRC/src/mod/siit/jool_siit.ko" "$JOOL_STAGE/lib/modules/${KVER}/extra/jool_siit.ko"
sign_and_verify_ko "$JOOL_STAGE/lib/modules/${KVER}/extra/jool_common.ko"
sign_and_verify_ko "$JOOL_STAGE/lib/modules/${KVER}/extra/jool.ko"
sign_and_verify_ko "$JOOL_STAGE/lib/modules/${KVER}/extra/jool_siit.ko"
cat > "$JOOL_STAGE/DEBIAN/control" <<EOF
Package: jool
Version: ${JOOL_VER}
Section: net
Priority: optional
Architecture: ${ARCH_DEB}
Maintainer: VyOS LS1046A Community Build <maintainers@vyos.net>
Depends: linux-image-${KVER}, libc6, libnl-3-200, libnl-genl-3-200
Description: SIIT and NAT64 translator for Linux (userspace and kernel modules)
 Jool userspace tools (jool, jool_siit, joold) and signed kernel modules
 for VyOS LS1046A.
EOF
write_depmod_maintscripts "$JOOL_STAGE" 1
rm -f "$PKG_DIR"/jool_*_"${ARCH_DEB}".deb
JOOL_DEB="$PKG_DIR/jool_${JOOL_VER}_${ARCH_DEB}.deb"
dpkg-deb --root-owner-group --build "$JOOL_STAGE" "$JOOL_DEB" >/dev/null
verify_deb_modules "$JOOL_DEB" \
  "usr/bin/jool$" \
  "usr/bin/jool_siit$" \
  "usr/bin/joold$" \
  "lib/modules/${KVER}/extra/jool_common\.ko" \
  "lib/modules/${KVER}/extra/jool\.ko" \
  "lib/modules/${KVER}/extra/jool_siit\.ko"

###############################################################################
# 6. Build vyos-ipt-netflow (ipt_NETFLOW.ko + libip*t_NETFLOW.so)
###############################################################################
echo "### Building vyos-ipt-netflow (${IPT_NETFLOW_COMMIT})"
NF_SRC="$WORK_DIR/ipt-netflow"
if [ -d "$PKG_DIR/ipt-netflow/.git" ]; then
  cp -a "$PKG_DIR/ipt-netflow" "$NF_SRC"
else
  git clone --quiet "$IPT_NETFLOW_REPO" "$NF_SRC"
fi
git -C "$NF_SRC" reset --hard HEAD >/dev/null
git -C "$NF_SRC" clean -fdx >/dev/null
git -C "$NF_SRC" checkout --quiet "$IPT_NETFLOW_COMMIT"

NF_PATCH_DIR="$PATCH_DIR_BASE/ipt-netflow"
if [ -d "$NF_PATCH_DIR" ]; then
  for p in "$NF_PATCH_DIR"/*.patch; do
    [ -f "$p" ] || continue
    echo "###   applying $(basename "$p")"
    git -C "$NF_SRC" apply --whitespace=nowarn "$p"
  done
else
  echo "::error::FATAL: ipt-netflow patch directory missing: $NF_PATCH_DIR" >&2
  exit 1
fi

if (( KERNEL_MAJOR > 6 || (KERNEL_MAJOR == 6 && KERNEL_MINOR >= 19) )); then
  IPT_NETFLOW_KERNEL_API_PATCH="$WORKSPACE/kernel/oot-modules/ipt-netflow/6.19-sockaddr-unsized.patch"
  [ -f "$IPT_NETFLOW_KERNEL_API_PATCH" ] || {
    echo "::error::FATAL: ipt-netflow compatibility patch missing: $IPT_NETFLOW_KERNEL_API_PATCH" >&2
    exit 1
  }
  git -C "$NF_SRC" apply --check "$IPT_NETFLOW_KERNEL_API_PATCH"
  git -C "$NF_SRC" apply "$IPT_NETFLOW_KERNEL_API_PATCH"
  echo "### Applied ipt-netflow Linux 6.19+ sockaddr compatibility patch"
fi

echo "###   applying sampling-log-level.patch"
git -C "$NF_SRC" apply --whitespace=nowarn - \
  < "$WORKSPACE/kernel/oot-modules/ipt-netflow/sampling-log-level.patch"

(
  cd "$NF_SRC"
  ./configure --enable-direction --enable-macaddress --enable-vlan \
    --enable-sampler --enable-aggregation --kdir="$KSRC"
  make all -j"$NPROC"
)

NF_VER="2.6+${IPT_NETFLOW_COMMIT}-vyos"
NF_STAGE="$WORK_DIR/pkg-vyos-ipt-netflow"
UNAME_ARCH="$(uname -m)"
mkdir -p "$NF_STAGE/DEBIAN" \
  "$NF_STAGE/lib/modules/${KVER}/extra" \
  "$NF_STAGE/lib/${UNAME_ARCH}-linux-gnu/xtables"
install -m 0644 "$NF_SRC/ipt_NETFLOW.ko" "$NF_STAGE/lib/modules/${KVER}/extra/ipt_NETFLOW.ko"
install -m 0644 "$NF_SRC/libipt_NETFLOW.so" "$NF_STAGE/lib/${UNAME_ARCH}-linux-gnu/xtables/libipt_NETFLOW.so"
install -m 0644 "$NF_SRC/libip6t_NETFLOW.so" "$NF_STAGE/lib/${UNAME_ARCH}-linux-gnu/xtables/libip6t_NETFLOW.so"
sign_and_verify_ko "$NF_STAGE/lib/modules/${KVER}/extra/ipt_NETFLOW.ko"
cat > "$NF_STAGE/DEBIAN/control" <<EOF
Package: vyos-ipt-netflow
Version: ${NF_VER}
Section: kernel
Priority: optional
Architecture: ${ARCH_DEB}
Maintainer: VyOS LS1046A Community Build <maintainers@vyos.net>
Depends: linux-image-${KVER}
Description: ipt_NETFLOW module and xtables libraries
 Netfilter target module exporting network flows via NetFlow to a
 collector, plus xtables NETFLOW match libraries.
EOF
write_depmod_maintscripts "$NF_STAGE" 0
rm -f "$PKG_DIR"/vyos-ipt-netflow_*_"${ARCH_DEB}".deb
NF_DEB="$PKG_DIR/vyos-ipt-netflow_${NF_VER}_${ARCH_DEB}.deb"
dpkg-deb --root-owner-group --build "$NF_STAGE" "$NF_DEB" >/dev/null
verify_deb_modules "$NF_DEB" \
  "lib/modules/${KVER}/extra/ipt_NETFLOW\.ko" \
  "lib/${UNAME_ARCH}-linux-gnu/xtables/libipt_NETFLOW\.so" \
  "lib/${UNAME_ARCH}-linux-gnu/xtables/libip6t_NETFLOW\.so"

echo "### ci-build-oot-kmods complete:"
ls -lh "$RTSP_DEB" "$JOOL_DEB" "$NF_DEB"
