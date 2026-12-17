#!/bin/bash
# ci-build.sh — CI driver for the ASK2 OOT kernel module
#
# Builds ask.ko against the kernel source tree that bin/ci-build-packages.sh
# just compiled, signs the module with the kernel's auto-generated signing
# key, and packages the signed .ko as a Debian package that
# bin/ci-pick-packages.sh will pull into the live-build chroot.
#
# Invariants relied upon (see plans/archive/ASK2-IMPLEMENTATION.md):
#   - $KSRC must contain a complete built kernel tree with Module.symvers,
#     vmlinux, scripts/sign-file, and certs/signing_key.{pem,x509}.
#     bin/ci-build-packages.sh calls us BEFORE the post-build cleanup that
#     deletes the kernel source — never reorder.
#   - The kernel must have CONFIG_MODULE_SIG_FORCE=y. Unsigned modules
#     would be rejected at insmod time. The MODULE_SIG_FORCE invariant is
#     enforced by kernel/common/vyos-base/02-module-signing.config.
#   - Cross-build env (ARCH=arm64 CROSS_COMPILE=…) is inherited from the
#     caller. The kernel was just compiled in the same env so this is
#     safe to assume.
#
# Inputs:
#   $1  KSRC       — absolute path to the kernel source tree (required)
#   $2  PKG_DIR    — absolute path to where the .deb should land (required)
#                    (typically the package-build/linux-kernel/ dir, where
#                    bin/ci-pick-packages.sh's `find scripts/package-build`
#                    will sweep it up)
#
# Outputs:
#   ask-modules-${KVER}_${PKG_VER}_arm64.deb in $PKG_DIR
#
# Spec: plans/archive/ASK2-IMPLEMENTATION.md PR3 (M0.3 — wire build pipeline)
set -ex -o pipefail

KSRC="${1:?KSRC required as \$1}"
PKG_DIR="${2:?PKG_DIR required as \$2}"

[ -d "$KSRC" ] || { echo "FATAL: KSRC=$KSRC does not exist"; exit 1; }
[ -d "$PKG_DIR" ] || { echo "FATAL: PKG_DIR=$PKG_DIR does not exist"; exit 1; }

# PR14z2 fix #4 (v2): switch KSRC to the headers-snapshot tree if the
# bindeb-pkg chain has wiped Module.symvers from the original kernel
# source dir. The snapshot is created by build-kernel.sh AFTER bindeb-pkg
# successfully produces linux-headers-*-vyos_*_arm64.deb (see the
# "ASK2 v2 post-bindeb-pkg headers snapshot" block injected by
# bin/ci-setup-kernel.sh).
#
# Snapshot layout:
#   $KSRC/../ask-kernel-snapshot/
#       extracted/usr/src/linux-headers-X.Y.Z-vyos/   (full OOT-build tree)
#                                       Module.symvers
#                                       scripts/sign-file
#                                       scripts/mod/modpost
#                                       include/{config,generated,...}
#                                       arch/<arch>/include/generated
#                                       Makefile, Kbuild, ...
#                                       certs/signing_key.{pem,x509}  ← copied
#                                                                       in by
#                                                                       build-
#                                                                       kernel.sh
#       ksrc -> extracted/usr/src/linux-headers-X.Y.Z-vyos   (convenience link)
#       .done   (flag file)
#
# The signing key is the persistent key generated PRE-bindeb-pkg, whose
# cert was embedded in vmlinux's trusted keyring. Signing ask.ko with this
# key produces a module that passes MODULE_SIG_FORCE at insmod time.
SNAP_DIR="$(dirname "$KSRC")/ask-kernel-snapshot"
# T-P1-5: switch to the headers snapshot whenever ANY of the three required
# artefacts is missing from the bindeb-pkg-cleaned kernel source tree — not
# only Module.symvers.  On 2026-07-18 the bindeb-pkg chain wiped certs/ but
# left Module.symvers intact, causing FATAL "signing_key.pem missing" because
# the snapshot guard only triggered on Module.symvers absence.
if [ ! -f "$KSRC/Module.symvers" ] || \
   [ ! -x "$KSRC/scripts/sign-file" ] || \
   [ ! -f "$KSRC/certs/signing_key.pem" ] && \
   [ -d "$SNAP_DIR" ] && [ -e "$SNAP_DIR/.done" ]; then
    # Resolve the snapshot KSRC. Prefer the convenience symlink; fall back
    # to find under extracted/ if the symlink is missing for some reason.
    if [ -L "$SNAP_DIR/ksrc" ] || [ -d "$SNAP_DIR/ksrc" ]; then
        SNAP_KSRC="$(readlink -f "$SNAP_DIR/ksrc" 2>/dev/null || true)"
    else
        SNAP_KSRC="$(find "$SNAP_DIR/extracted/usr/src" -maxdepth 1 -type d -name 'linux-headers-*' 2>/dev/null | head -1)"
    fi
    if [ -n "$SNAP_KSRC" ] && \
       [ -f "$SNAP_KSRC/Module.symvers" ] && \
       [ -x "$SNAP_KSRC/scripts/sign-file" ] && \
       [ -f "$SNAP_KSRC/certs/signing_key.pem" ]; then
        echo "### Original \$KSRC=$KSRC missing build artefacts (post-bindeb-pkg clean)."
        echo "### Switching to snapshot KSRC: $SNAP_KSRC"
        KSRC="$SNAP_KSRC"
    else
        echo "FATAL: snapshot dir exists at $SNAP_DIR but ksrc resolution failed"
        echo "FATAL:   SNAP_KSRC='$SNAP_KSRC' — missing build artefacts (need Module.symvers + sign-file + signing_key.pem)"
        ls -la "$SNAP_DIR" "$SNAP_DIR/extracted/usr/src" 2>&1 || true
        exit 1
    fi
fi

[ -f "$KSRC/Module.symvers" ] || { echo "FATAL: $KSRC/Module.symvers missing — kernel not built?"; exit 1; }
[ -x "$KSRC/scripts/sign-file" ] || { echo "FATAL: $KSRC/scripts/sign-file missing — kernel not built?"; exit 1; }
[ -f "$KSRC/certs/signing_key.pem" ] || { echo "FATAL: $KSRC/certs/signing_key.pem missing — MODULE_SIG_KEYS broken?"; exit 1; }
[ -f "$KSRC/certs/signing_key.x509" ] || { echo "FATAL: $KSRC/certs/signing_key.x509 missing"; exit 1; }

OOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$OOT_DIR"

# Resolve KVER from the actually produced kernel .deb in $PKG_DIR.
#
# RATIONALE: `make -s kernelrelease` on a dirty tree returns
# "<base>+" (e.g. "6.18.28+") because scripts/setlocalversion appends
# the dirty marker when CONFIG_LOCALVERSION_AUTO=y and the tree has
# uncommitted modifications — which is ALWAYS the case here because
# bin/ci-setup-kernel.sh injects FMD-shim + LP5812 sources into the
# tree without committing them. The "+" ends up in the .deb's
# Depends: line and apt can't resolve it ("Depends: linux-image-6.18.28+
# but it is not installable") because the kernel .deb that vyos-build
# itself produces is named "linux-image-6.18.28-vyos" (without the +).
#
# Reading KVER from the .deb filename is byte-equivalent to what apt
# will look for, eliminating the localversion/dirty-marker drift.
KERNEL_DEB="$(find "$PKG_DIR" -maxdepth 1 -name 'linux-image-*-vyos_*_arm64.deb' \
    ! -name '*-dbg_*' ! -name '*-headers_*' ! -name '*-dbgsym_*' 2>/dev/null | head -1)"
if [ -n "$KERNEL_DEB" ]; then
    # Parse "6.18.29-vyos" from "linux-image-6.18.29-vyos_6.18.29-1_arm64.deb"
    KVER="$(basename "$KERNEL_DEB" | sed -E 's/^linux-image-(.+)_[^_]+_arm64\.deb$/\1/')"
    echo "### KVER from $(basename "$KERNEL_DEB"): $KVER"
else
    # Fallback: derive from the kernel tree. Strip any trailing "+" added
    # by scripts/setlocalversion when the tree is uncommitted-dirty.
    echo "### no linux-image-*-vyos*.deb in $PKG_DIR — falling back to make kernelrelease"
    KVER="$(make -C "$KSRC" -s kernelrelease 2>/dev/null | sed 's/+$//' || true)"
    if [ -z "$KVER" ]; then
        KVER="$(make -C "$KSRC" -s kernelversion 2>/dev/null || true)"
    fi
fi
[ -n "$KVER" ] || { echo "FATAL: could not resolve KVER from $PKG_DIR or $KSRC"; exit 1; }

# Sanity-check: KVER must end with "-vyos" so the produced ask-modules
# .deb's "Depends: linux-image-${KVER}" matches the kernel .deb that
# live-build's chroot-install pass actually has available.
case "$KVER" in
    *-vyos) : ;;
    *)
        echo "FATAL: KVER='$KVER' does not end in '-vyos' — would produce a .deb that apt cannot resolve" >&2
        echo "       (expected something like '6.18.29-vyos', got '$KVER')" >&2
        exit 1
        ;;
esac

# FDO module version. Track MODULE_VERSION() in fdo_main.c (defined via
# FDO_DRV_VERSION_STR in include/fdo_internal.h) so dpkg-deb version matches
# what insmod will report.
ASK_VER="$(grep -E '^MODULE_VERSION' fdo_main.c | sed -nE 's/.*"([^"]+)".*/\1/p' | head -1)"
if [ -z "$ASK_VER" ] && [ -f include/fdo_internal.h ]; then
    ASK_VER="$(grep -E '^#define[[:space:]]+FDO_DRV_VERSION_STR' include/fdo_internal.h | sed -nE 's/.*"([^"]+)".*/\1/p' | head -1)"
fi
[ -n "$ASK_VER" ] || ASK_VER="2.0.0"

echo "### ASK2 OOT module build"
echo "###   KSRC      = $KSRC"
echo "###   KVER      = $KVER"
echo "###   ASK_VER   = $ASK_VER"
echo "###   PKG_DIR   = $PKG_DIR"
echo "###   OOT_DIR   = $OOT_DIR"
echo "###   ARCH=${ARCH:-} CROSS_COMPILE=${CROSS_COMPILE:-}"

# Clean any stale build artefacts left over from a previous CI run on the
# same self-hosted runner workspace.
make -C "$KSRC" M="$OOT_DIR" clean 2>/dev/null || true
rm -f ./*.ko ./*.o ./*.mod ./*.mod.c ./Module.symvers ./modules.order

# Build. Force CONFIG_NET_ASK=m on the command line — there is no in-tree
# Kconfig hook for the OOT module (the in-tree Kconfig only exists inside
# the OOT tree itself; the kernel's main config does not know about it).
DEBUGFS_ARG=""
[ "${KUNIT:-false}" = "true" ] && DEBUGFS_ARG="CONFIG_NET_ASK_DEBUG_FS=y"
make -C "$KSRC" M="$OOT_DIR" \
    CONFIG_NET_ASK=m $DEBUGFS_ARG \
    modules

# Verify the produced .ko exists and is sane.
[ -f "$OOT_DIR/ask.ko" ] || { echo "FATAL: ask.ko was not produced"; exit 1; }
file "$OOT_DIR/ask.ko"
modinfo "$OOT_DIR/ask.ko" || true

# KUnit debug build (opt-in via the self-hosted-build.yml `kunit` input,
# forwarded as the KUNIT env): also compile the ASK2 kunit test harness
# (ask_kunit.ko). Production builds skip this and ship only ask.ko. The
# kernel must have been built with CONFIG_KUNIT for this to link —
# ci-setup-kernel.sh enables it in $KUNIT builds. On a misconfigured
# build modpost fails loudly on the unresolved kunit_* symbols, so a
# broken kunit build cannot pass silently.
if [ "${KUNIT:-false}" = "true" ]; then
    echo "### KUnit build: compiling ask_kunit.ko test harness"
    make -C "$KSRC" M="$OOT_DIR" \
        CONFIG_NET_ASK=m CONFIG_NET_ASK_KUNIT_TEST=m $DEBUGFS_ARG \
        modules
    # The harness is a SEPARATE module built in the tests/ subdir
    # (tests/Kbuild -> obj-m ask_kunit.o), so it lands at
    # $OOT_DIR/tests/ask_kunit.ko, not next to ask.ko.
    [ -f "$OOT_DIR/tests/ask_kunit.ko" ] || { echo "FATAL: tests/ask_kunit.ko was not produced"; exit 1; }
    file "$OOT_DIR/tests/ask_kunit.ko"
fi

if ! MODINFO="$(readelf -p .modinfo "$OOT_DIR/ask.ko")" ||
   ! grep -q '[[:space:]]vermagic=' <<< "$MODINFO"; then
    echo "FATAL: could not read ask.ko parameter metadata" >&2
    exit 1
fi
for fault in fault_cookie_nth fault_fe_add_tcp fault_fe_delete_tcp; do
    if grep -q "[[:space:]]parmtype=${fault}:" <<< "$MODINFO"; then
        [ "${KUNIT:-false}" = "true" ] || {
            echo "FATAL: production ask.ko exposes $fault" >&2
            exit 1
        }
    elif [ "${KUNIT:-false}" = "true" ]; then
        echo "FATAL: debug ask.ko is missing $fault" >&2
        exit 1
    fi
done

# Sign every produced .ko (just `ask.ko` for now; future PRs add
# ask_bridge.ko under the same Kbuild).
#
# F-217: assert the snapshot key is byte-identical to the ONE persistent key
# the kernel embedded (both producer/consumer paths now use the absolute
# ${GITHUB_WORKSPACE}/ask-persistent-keys path). Image 2323 had same CN but
# different SKIDs and failed at insmod with "Key was rejected by service".
PERSISTENT_X509="${GITHUB_WORKSPACE:?GITHUB_WORKSPACE required}/ask-persistent-keys/signing_key.x509"
[ -f "$PERSISTENT_X509" ] || { echo "FATAL: persistent ASK signing cert missing: $PERSISTENT_X509"; exit 1; }
if ! cmp -s "$PERSISTENT_X509" "$KSRC/certs/signing_key.x509"; then
    echo "FATAL: ASK signing cert mismatch: persistent=$PERSISTENT_X509 snapshot=$KSRC/certs/signing_key.x509"
    exit 1
fi
ASK_SIGNER_SKID=$(openssl x509 -in "$PERSISTENT_X509" -inform DER -noout \
    -ext subjectKeyIdentifier 2>/dev/null | tail -1 | tr -d ' ')
echo "### F-217 signing-key SKID=${ASK_SIGNER_SKID:-unknown} (persistent == kernel snapshot)"
echo "### Signing OOT modules with kernel's persistent signing key"
# ask_kunit.ko (KUnit builds only) lives in the tests/ subdir; the extra
# glob is unmatched in production builds and the [ -f ] guard skips it.
for ko in "$OOT_DIR"/*.ko "$OOT_DIR"/tests/*.ko; do
    [ -f "$ko" ] || continue
    "$KSRC/scripts/sign-file" sha512 \
        "$KSRC/certs/signing_key.pem" \
        "$KSRC/certs/signing_key.x509" \
        "$ko"
    # Confirm the signature trailer was appended.
    if ! tail -c 28 "$ko" | grep -q "Module signature appended"; then
        echo "FATAL: $(basename "$ko") was not signed (no signature trailer found)"
        exit 1
    fi
    echo "###   signed: $(basename "$ko") ($(stat -c '%s bytes' "$ko"))"
done

# ─── Package as a .deb ─────────────────────────────────────────────────
#
# Layout matches what live-build's `lb chroot_install-packages` expects:
#   /lib/modules/$KVER/extra/ask.ko
#
# `depmod -A` is run in the chroot at first-boot by systemd-modules-load,
# so we don't need to ship modules.dep — it'll be regenerated.
#
# Package version: ${ASK_VER}-${KVER} so a kernel ABI bump invalidates the
# old .deb (apt won't replay an ask.ko built against a different kernel).
PKG_VER="${ASK_VER}-${KVER}"
DEB_NAME="ask-modules-${KVER}"
DEB_FILE="${DEB_NAME}_${PKG_VER}_arm64.deb"

STAGE="$(mktemp -d -t ask-deb-stage.XXXXXXXX)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/DEBIAN"
mkdir -p "$STAGE/lib/modules/${KVER}/extra"

cp "$OOT_DIR"/*.ko "$STAGE/lib/modules/${KVER}/extra/"
if [ "${KUNIT:-false}" = "true" ]; then
    cp "$OOT_DIR"/tests/ask_kunit.ko "$STAGE/lib/modules/${KVER}/extra/"
fi

cat > "$STAGE/DEBIAN/control" <<EOF
Package: ${DEB_NAME}
Version: ${PKG_VER}
Section: kernel
Priority: optional
Architecture: arm64
Maintainer: VyOS LS1046A maintainers <noreply@invalid>
Depends: linux-image-${KVER}
Description: ASK2 OOT kernel modules for LS1046A FMan/210 hardware offload
 Out-of-tree kernel modules implementing the ASK2 fast-path offload
 for the NXP LS1046A FMan microcode (210-series). Replaces the legacy
 proprietary cdx.ko / auto_bridge.ko stack.
 .
 See specs/ask2-rewrite-spec.md for the architecture and
 plans/archive/ASK2-IMPLEMENTATION.md for the implementation status.
EOF

# postinst: regenerate the modules.dep so insmod-by-name works on next boot.
cat > "$STAGE/DEBIAN/postinst" <<EOF
#!/bin/sh
set -e
if [ -d /lib/modules/${KVER} ]; then
    depmod -a ${KVER} || true
fi
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/postinst"

# postrm: same — refresh modules.dep after removal.
cat > "$STAGE/DEBIAN/postrm" <<EOF
#!/bin/sh
set -e
if [ -d /lib/modules/${KVER} ]; then
    depmod -a ${KVER} || true
fi
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/postrm"

echo "### Building $DEB_FILE"
dpkg-deb --build --root-owner-group "$STAGE" "$PKG_DIR/$DEB_FILE"

echo "### ASK2 OOT module .deb produced:"
ls -lh "$PKG_DIR/$DEB_FILE"
dpkg-deb --info "$PKG_DIR/$DEB_FILE"
dpkg-deb --contents "$PKG_DIR/$DEB_FILE"