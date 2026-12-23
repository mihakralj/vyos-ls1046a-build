#!/bin/bash
# ci-setup-vyos-build.sh — Patch vyos-build, install chroot files, hooks, and config
# Called by: .github/workflows/auto-build.yml "Setup vyos-build" step
# Expects: GITHUB_WORKSPACE set
set -ex -o pipefail
cd "${GITHUB_WORKSPACE:-.}"

# common.sh resolves KERNEL_VERSION and REPO_ROOT. It no longer resolves a
# FLAVOR: the split was retired 2026-06-14 and the variable removed
# 2026-07-26, and no per-flavor update-check URL rewrite happens any more.
# shellcheck disable=SC1091
. "$(dirname "$0")/common.sh"

CHROOT=vyos-build/data/live-build-config/includes.chroot
HOOKS=vyos-build/data/live-build-config/hooks/live

# Upstream T9553 (vyos-build 4cfde2ba, 2026-11-02) added 99-restore-file-caps.chroot,
# which fails the build when an initrd holds no squashfs.ko ("contains no squashfs
# module!"). Our kernel builds SQUASHFS=y, so there is no module to find and a good
# image was rejected (run 41513850116). Accept a kernel whose /boot/config has it
# built in; the upstream check stays for modular kernels. Count-gated: if upstream
# rewrites the check, this fails loudly instead of silently doing nothing.
H="$HOOKS/99-restore-file-caps.chroot"
if [ -f "$H" ] && grep -q 'contains no squashfs module' "$H" && ! grep -q 'CONFIG_SQUASHFS=y' "$H"; then
  python3 - "$H" <<'PYEOF'
import sys
p = sys.argv[1]
s = open(p).read()
a = "    if ! lsinitramfs $initrd | grep -q '/squashfs\\.ko'; then"
b = ("    kver=${initrd#/boot/initrd.img-}\n"
     "    grep -qx 'CONFIG_SQUASHFS=y' /boot/config-$kver 2>/dev/null && continue\n" + a)
assert s.count(a) == 1, "99-restore-file-caps.chroot squashfs check changed upstream"
open(p, "w").write(s.replace(a, b))
print("### 99-restore-file-caps.chroot: built-in squashfs accepted")
PYEOF
fi

### vyos-build patches
# Default config selection:
#   The active default config that vyos-router applies on first boot when
#   /config/config.boot is absent is the one shipped at
#       /opt/vyatta/etc/config.boot.default
#   The legacy install tool (`install image`) also copies this file to
#       /config/config.boot
#   on the target disk after install, so the same content is the default
#   for live/USB/TFTP boot AND for the installed system on first boot.
#
#   Single-image build: we ship `config.boot.dhcp` (DHCP on all 5 LS1046A
#   ports, SSH, NTP, syslog, watchdog, update-check) as the active default.
#   The other variants are kept alongside under their original names for
#   reference / `load` after login. VPP is engaged at runtime via
#   `set vpp settings` (config.boot.vpp staged below as a `load`-able example).
#     config.boot.default = lean reference (eth0 DHCP + SSH + console)
#     config.boot.full    = rich reference (routing/firewall/NAT/DNS/API)
#     config.boot.vpp     = example AF_XDP/VPP port assignment (load after login)
cp board/vyos-config/config.boot.dhcp "$CHROOT/opt/vyatta/etc/config.boot.default"
cp board/vyos-config/config.boot.default "$CHROOT/opt/vyatta/etc/config.boot.minimal"
cp board/vyos-config/config.boot.dhcp    "$CHROOT/opt/vyatta/etc/config.boot.dhcp"
cp board/vyos-config/config.boot.full    "$CHROOT/opt/vyatta/etc/config.boot.full"
cp board/vyos-config/config.boot.vpp     "$CHROOT/opt/vyatta/etc/config.boot.vpp"

# Single-image build: every staged config.boot.* already references the
# canonical `…/main/version.json` feed — no URL rewrite. The historical
# version-{default,ask,vpp}.json aliases are still kept byte-identical by CI
# so any fielded install that persisted one of those URLs keeps updating.
echo "### Update-check feed URLs (single-image, no rewrite):"
grep -H 'update-check\|version' \
    "$CHROOT/opt/vyatta/etc/config.boot.default" \
    "$CHROOT/opt/vyatta/etc/config.boot.dhcp" \
    "$CHROOT/opt/vyatta/etc/config.boot.full" \
    "$CHROOT/opt/vyatta/etc/config.boot.vpp" 2>/dev/null \
    | grep -E 'version(-trixie)?\.json' || true
# Drop .gitattributes inside the upstream clone so Mergiraf is wired as the
# merge driver for source-language files when --3way needs to fall back to a
# real 3-way merge. git apply --3way only consults attributes in the target
# tree, hence this lives inside vyos-build/, not at the repo root.
cat > vyos-build/.gitattributes <<'GITATTR'
*.c     merge=mergiraf
*.h     merge=mergiraf
*.py    merge=mergiraf
*.json  merge=mergiraf
*.yml   merge=mergiraf
*.yaml  merge=mergiraf
*.toml  merge=mergiraf
*.xml   merge=mergiraf
GITATTR

# Apply with git apply --3way (refuses fuzz, falls back to real 3-way merge
# on context drift). Idempotent: skip patches that reverse-apply cleanly,
# treating that as "already merged upstream".
for p in data/vyos-build-005-add_vim_link.patch data/vyos-build-007-no_sbsign.patch data/vyos-build-009-eatmydata-bootstrap.patch data/vyos-build-010-persist-chroot.patch \
         data/vyos-build-011-kernel-major-agnostic-url.patch data/vyos-build-012-kernel-patches-linux-7x-context.patch \
         data/vyos-build-013-drop-obsolete-ipt-netflow-sockaddr.patch data/vyos-build-014-trixie-build-inputs.patch \
         data/vyos-build-015-trixie-distribution.patch data/vyos-build-016-module-xz-kernel-compatible.patch \
         data/vyos-build-017-qemu-secure-boot-issuer-rows.patch; do
  if [[ ${p##*/} == vyos-build-017-* ]] &&
     grep -Fq "c.expect('Issuer: ')" vyos-build/scripts/check-qemu-install &&
     ! grep -Fq 'grubx64\.efi' vyos-build/scripts/check-qemu-install; then
    echo "### $p: skipped (legacy QEMU test does not check the component table)"
    continue
  fi
  if git -C vyos-build apply --reverse --check --whitespace=nowarn "../$p" >/dev/null 2>&1; then
    echo "### $p: skipped (already applied upstream)"
    continue
  fi
  if ! git -C vyos-build apply --3way --whitespace=nowarn "../$p"; then
    echo "::error::$p failed to apply with --3way — context drift, refresh patch" >&2
    exit 1
  fi
done

### Prefer the newest available version, subject to the excluded packages.
for include_dir in includes.chroot_before_packages includes.chroot; do
  target="vyos-build/data/live-build-config/${include_dir}/etc/apt/preferences.d/upstream-vyos"
  install -D -m 0644 data/apt-preferences/upstream-vyos "$target"
done

### build-vyos-image: vyos-1x branch checkout fallback (current -> rolling).
#
# build-vyos-image clones github.com/vyos/vyos-1x and does
#   repo_vyos_1x.git.checkout(build_defaults['vyos_branch'])
# purely to read vyos-1x/python for version-stamping / changelog. As of
# 2026-05-30 upstream vyos-1x RENAMED its default branch `current` -> `rolling`
# (the `current` branch no longer exists). defaults.toml still pins
# `vyos_branch = "current"` — and that value is ALSO used for the apt repo
# entry `deb {vyos_mirror} {vyos_branch} main`. As of 2026-06-10 the VyOS apt
# dist ALSO moved `current/` -> `rolling/` (the old `current/dists/rolling`
# 404s), so VYOS_MIRROR in auto-build.yml is now `repositories/rolling/` and
# the effective suite is `rolling`. We still must NOT rewrite `vyos_branch` in
# defaults.toml.
# Instead, patch only the git.checkout() call in the cloned build-vyos-image
# so a failed `checkout current` falls back to `rolling`. Idempotent: guarded
# by a grep for the sentinel marker we inject.
BVI=vyos-build/scripts/image-build/build-vyos-image
if [ -f "$BVI" ] && ! grep -q 'LS1046A-branch-fallback' "$BVI"; then
  python3 - "$BVI" <<'PYBVI'
import sys
path = sys.argv[1]
with open(path) as f:
    s = f.read()
old = "        repo_vyos_1x.git.checkout(branch_name)\n"
new = (
    "        # LS1046A-branch-fallback: vyos-1x renamed current->rolling\n"
    "        try:\n"
    "            repo_vyos_1x.git.checkout(branch_name)\n"
    "        except Exception:\n"
    "            repo_vyos_1x.git.checkout('rolling')\n"
)
if old not in s:
    sys.stderr.write('FATAL: checkout(branch_name) line not found in build-vyos-image\n')
    sys.exit(1)
s = s.replace(old, new, 1)
with open(path, 'w') as f:
    f.write(s)
print('### Patched build-vyos-image vyos-1x checkout with current->rolling fallback')
PYBVI
else
  echo "### build-vyos-image vyos-1x checkout fallback already present (or file missing) — skipping"
fi

### build-vyos-image: stamp the release train as `frontier`.
#
# defaults.toml sets release_train = "rolling", which build-vyos-image writes
# into version.json (`show version`, "Release train") and os-release. It is
# also the APT suite the VyOS repository pin matches (`Pin: release n=`), so
# the config value must stay `rolling`; only the displayed stamp changes.
# Count-gated and idempotent via the sentinel.
if [ -f "$BVI" ] && ! grep -q 'LS1046A-trixie-train' "$BVI"; then
  python3 - "$BVI" "${GITHUB_REF_NAME:-}" <<'PYTRAIN'
import sys
path, branch = sys.argv[1:]
s = open(path).read()
reps = [
    ("'release_train': build_config['release_train'],",
     "'release_train': 'trixie',  # LS1046A-trixie-train", 1),
    ("({build_config['release_train']})", "(trixie)", 2),
    # For the login banner; vyos-build itself is on a detached commit.
    ("'build_branch': git_branch,",
     f"'build_branch': {branch!r},\n            'debian_distribution': build_config['debian_distribution'],", 1),
    ("'bugtracker_url': build_config['bugtracker_url'],",
     "'bugtracker_url': 'https://github.com/mihakralj/vyos-ls1046a-build/issues',", 1),
]
for old, new, want in reps:
    if s.count(old) != want:
        sys.stderr.write(f'FATAL: expected {want} x {old!r}, found {s.count(old)}\n')
        sys.exit(1)
    s = s.replace(old, new)
open(path, 'w').write(s)
print('### Patched build-vyos-image release train stamp to frontier')
PYTRAIN
else
  echo "### build-vyos-image frontier train stamp already present (or file missing) — skipping"
fi

### Remove --uefi-secure-boot from grub-install
# U-Boot boots via booti (not bootefi) so no EFI runtime is present.
# grub-install --uefi-secure-boot calls efibootmgr which fails with exit 1
# when /sys/firmware/efi does not exist.
(grep -rlZ --include='*.py' 'uefi.secure.boot' vyos-build || true) | \
  xargs -0 -r sed -i "s/'--uefi-secure-boot'[,]\?//g"

### LS1046A console: force ttyS0 (8250 UART at 0x21c0500) everywhere.
#
# Three places encode the console type and must all be flipped away from
# the ARM64 default ttyAMA0:
#   1. vyos-build/data/defaults.toml              — the build_config source
#                                                    of truth. live-build
#                                                    reads it to generate
#                                                    grub.cfg / isolinux.cfg
#                                                    and any systemd getty
#                                                    unit defaults.
#   2. data/live-build-config/hooks/live/01-live-serial.binary — the live
#                                                    boot serial hook script.
#   3. data/live-build-config/includes.chroot/opt/vyatta/etc/grub/default-union-grub-entry
#                                                  — the installed-system
#                                                    grub entry used by the
#                                                    legacy 1.3.x upgrade
#                                                    path.
#
# Without (1) the ISO's live-boot grub.cfg will pin console=ttyAMA0,115200
# and the first boot on LS1046A hardware is blind — ttyAMA0 is a PL011
# which does not exist on this SoC (the UART is a Synopsys 8250 at
# 0x21c0500, exposed as ttyS0).
### T-FR-C1/C2: write the resolved build kernel into the
# pinned vyos-build defaults.toml so build-vyos-image and
# bin/ci-build-packages.sh build the kernel sync-kernel-version.sh resolved;
# a missing file or field fails the build instead of using upstream's value.
KPIN=$(bash kernel/common/scripts/sync-kernel-version.sh)
KPIN_VER=$(sed -n 's/^KERNEL_VERSION=//p' <<<"$KPIN")
KPIN_REV=$(sed -n 's/^KERNEL_REVISION=//p' <<<"$KPIN")
[ -n "$KPIN_VER" ] && [ -n "$KPIN_REV" ] || { echo "::error::kernel pin did not resolve: $KPIN"; exit 1; }
for f in kernel_version kernel_revision; do
  grep -q "^${f}[[:space:]]*=" vyos-build/data/defaults.toml || {
    echo "::error::vyos-build/data/defaults.toml has no ${f}"; exit 1; }
done
sed -i \
  -e "s/^kernel_version[[:space:]]*=.*/kernel_version = \"${KPIN_VER}\"/" \
  -e "s/^kernel_revision[[:space:]]*=.*/kernel_revision = \"${KPIN_REV}\"/" \
  vyos-build/data/defaults.toml
echo "### defaults.toml kernel pin: $(sed -n 's/^SOURCE=//p' <<<"$KPIN")"
grep -E '^kernel_(version|revision)[[:space:]]*=' vyos-build/data/defaults.toml
if [ -f vyos-build/data/defaults.toml ]; then
  sed -i \
    -e 's/^\(\s*console_type\s*=\s*\)"ttyAMA"/\1"ttyS"/' \
    -e "s/^\\(\\s*console_type\\s*=\\s*\\)'ttyAMA'/\\1'ttyS'/" \
    vyos-build/data/defaults.toml
  echo "### defaults.toml console_type after sed:"
  grep -E '^\s*console_(type|num|speed)\s*=' vyos-build/data/defaults.toml || true

  ### mksquashfs compression: zstd-22 instead of upstream xz/x86-BCJ.
  #
  # Upstream defaults.toml ships:
  #   squashfs_compression_type = "xz -Xbcj x86 -b 256k -always-use-fragments -no-recovery"
  # which (a) uses xz — single-threaded compress phase that dominates the
  # `mksquashfs` step on Cobalt 100 — and (b) passes `-Xbcj x86`, which is
  # actively wrong on ARM64 (BCJ filter for x86 instruction encoding does
  # nothing useful on aarch64 binaries).
  #
  # Switch to zstd at level 22 with `-b 1M -Xcompression-level 22`. zstd
  # mksquashfs is parallel-by-default and runs ~3-4x faster on the 4-core
  # Cobalt 100 than xz; level 22 keeps compressed size within ~5-8% of xz.
  # Final ISO grows from ~340 MB → ~360 MB squashfs, well under GitHub's
  # 2 GB Release asset cap. The string is passed verbatim into
  # `lb config --chroot-squashfs-compression-type "$VAL"` by
  # vyos-build/scripts/image-build/build-vyos-image (Jinja2 template).
  #
  # If you ever need the old xz behaviour for size-critical experiments,
  # comment out the sed below and the upstream value will pass through.
  if grep -q '^squashfs_compression_type' vyos-build/data/defaults.toml; then
    sed -i -E 's|^(\s*squashfs_compression_type\s*=\s*).*$|\1"zstd -b 1M -Xcompression-level 22"|' \
      vyos-build/data/defaults.toml
    echo "### defaults.toml squashfs_compression_type after sed:"
    grep -E '^\s*squashfs_compression_type\s*=' vyos-build/data/defaults.toml || true
  fi

fi

### Pin kernel_version to the staged VyOS kernel.
#
# vyos-build/data/defaults.toml carries upstream VyOS's current kernel
# choice (as of 2026-05-06: 6.18.26). The default is consumed by
# scripts/image-build/build-vyos-image which renders
#   --linux-packages "linux-image-{{kernel_version}}"
# into the `lb config` invocation. live-build then asks apt for
# `linux-image-<kernel_version>-<flavour>` (i.e. linux-image-6.18.26-vyos)
# from the configured mirrors during `lb chroot_linux-image`.
#
# We ship the board kernel (e.g. 6.18.x-vyos) as a prebuilt .deb staged into
# packages.chroot/. The flavour suffix on
# our .deb is `-vyos` to match what build-vyos-image expects, so the
# only mismatch is the version number in the template.
#
# Read the kernel version from the staged .deb and rewrite kernel_version in
# defaults.toml so build-vyos-image renders
# `linux-image-<ver>` and live-build resolves
# `linux-image-<ver>-vyos` against our packages.chroot/ .deb instead
# of asking the Debian/VyOS mirrors for upstream's version (which doesn't
# exist there).
PKG_CHROOT="vyos-build/data/live-build-config/packages.chroot"
if [ -d "$PKG_CHROOT" ]; then
  VYOS_KERNEL_DEB=$(find "$PKG_CHROOT" -maxdepth 1 -name 'linux-image-*-vyos_*_arm64.deb' ! -name '*-dbg*' 2>/dev/null | head -1 || true)
else
  VYOS_KERNEL_DEB=
fi
if [ -n "$VYOS_KERNEL_DEB" ]; then
  # linux-image-6.18.62-1-vyos_6.18.62-1+b..._arm64.deb -> 6.18.62 and 1
  # (T9591 revision; an older linux-image-6.6.137-vyos_* name has none)
  VYOS_KVER=$(basename "$VYOS_KERNEL_DEB" | sed -E 's/^linux-image-([0-9]+\.[0-9]+\.[0-9]+)-([0-9]+-)?vyos_.*$/\1/')
  VYOS_KREV=$(basename "$VYOS_KERNEL_DEB" | sed -nE 's/^linux-image-[0-9]+\.[0-9]+\.[0-9]+-([0-9]+)-vyos_.*$/\1/p')
  if [ -n "$VYOS_KVER" ] && [ "$VYOS_KVER" != "$(basename "$VYOS_KERNEL_DEB")" ]; then
    echo "### Pinning defaults.toml kernel_version -> $VYOS_KVER${VYOS_KREV:+, kernel_revision -> $VYOS_KREV} (from $(basename "$VYOS_KERNEL_DEB"))"
    sed -i -E "s/^(\\s*kernel_version\\s*=\\s*)\"[^\"]+\"/\\1\"$VYOS_KVER\"/" \
      vyos-build/data/defaults.toml
    [ -z "$VYOS_KREV" ] || sed -i -E "s/^(\\s*kernel_revision\\s*=\\s*)\"[^\"]+\"/\\1\"$VYOS_KREV\"/" \
      vyos-build/data/defaults.toml
    grep -E '^\s*kernel_version\s*=' vyos-build/data/defaults.toml || true
  else
    echo "WARN: Could not parse kernel version from $(basename "$VYOS_KERNEL_DEB"); leaving defaults.toml alone"
  fi
else
  echo "### No staged kernel .deb in $PKG_CHROOT — leaving defaults.toml kernel_version untouched"
fi
sed -i 's/ttyAMA0/ttyS0/g' \
  vyos-build/data/live-build-config/hooks/live/01-live-serial.binary \
  vyos-build/data/live-build-config/includes.chroot/opt/vyatta/etc/grub/default-union-grub-entry

### Strip vyos-ipt-netflow from arm64.toml.
#
# vyos-build/data/architectures/arm64.toml ships a `packages = [...]` array
# whose entries are unconditionally appended to live-build's
# config/package-lists/custom.list.chroot. As of 2026-05-11 the upstream
# vyos.net apt repo no longer publishes `vyos-ipt-netflow*` for arm64
# (verified by curling
#   https://packages.vyos.net/repositories/rolling/dists/rolling/main/binary-arm64/Packages.gz
# and grepping — only `pmacct` matches "netflow", no `vyos-ipt-netflow*`
# package stanza exists). Live-build's `lb chroot_install-packages` then
# fails with:
#     E: Unable to locate package vyos-ipt-netflow
#     E: An unexpected failure occurred, exiting...
# killing the entire ISO build.
#
# Our config.boot.* defaults do NOT use `set system flow-accounting netflow`,
# so the OOT iptables-NETFLOW kmod + the small VyOS glue package are dead
# weight on this board. Strip the entry from arm64.toml before
# build-vyos-image renders custom.list.chroot.
#
# 2026-09-10 fix: the original version of this block also stripped the
# trailing comma from the preceding `"grub-efi-arm64"` entry, on the
# assumption that TOML arrays disallow a trailing comma before `]`. TOML
# has always allowed a trailing comma in arrays (verified: `tomllib.loads`
# parses `packages = ["a", "b",]` fine) -- that sed was solving a non-
# problem from the start. It turned actively harmful once upstream
# inserted a new `"vyos-linux-firmware"` entry between "grub-efi-arm64"
# and "vyos-ipt-netflow": the comma-strip still fired on the (no longer
# second-to-last) "grub-efi-arm64" line by name match alone, deleting a
# comma that was still needed to separate it from "vyos-linux-firmware"
# and producing "tomli.TOMLDecodeError: Unclosed array" during
# build-vyos-image. Deleting just the named line is sufficient and
# always valid TOML regardless of what upstream puts around it.
#
# If upstream republishes the package later, this sed becomes a no-op
# (the line will simply not exist to delete), and we can revert this block.
if [ -f vyos-build/data/architectures/arm64.toml ]; then
  if grep -q '"vyos-ipt-netflow"' vyos-build/data/architectures/arm64.toml; then
    sed -i -E \
      -e '/^[[:space:]]*"vyos-ipt-netflow"[[:space:]]*,?[[:space:]]*$/d' \
      vyos-build/data/architectures/arm64.toml
    echo "### Stripped vyos-ipt-netflow from arm64.toml (upstream apt repo no longer ships it):"
    cat vyos-build/data/architectures/arm64.toml
  fi
fi

### Inject libatomic1 into arm64.toml.
#
# libatomic1 is needed at runtime by VPP plugin code paths on aarch64 that
# use __atomic builtins. We used to `apt-get install -y libatomic1` from
# data/hooks/98-fancontrol.chroot, but by the time live-build dispatches
# user hooks under config/hooks/live/*.chroot, `lb chroot_archives chroot
# remove` has already deconfigured the chroot's apt sources, so apt fails
# with "E: Unable to locate package libatomic1" and the whole ISO build
# dies. Injecting through arm64.toml lands the package in live-build's
# normal `lb chroot_install-packages` pass, which runs well before the
# sources are torn down. Idempotent — guarded by a grep so re-runs against
# an already-patched checkout are no-ops.
if [ -f vyos-build/data/architectures/arm64.toml ]; then
  if ! grep -q '"libatomic1"' vyos-build/data/architectures/arm64.toml; then
    sed -i -E \
      -e 's/^([[:space:]]*"grub-efi-arm64")[[:space:]]*$/\1,\n  "libatomic1"/' \
      -e 's/^([[:space:]]*"grub-efi-arm64")[[:space:]]*,[[:space:]]*$/\1,\n  "libatomic1",/' \
      vyos-build/data/architectures/arm64.toml
    echo "### Injected libatomic1 into arm64.toml:"
    cat vyos-build/data/architectures/arm64.toml
  fi
fi

### MOK certificate (public only)
# vyos-build/data/certificates is copied verbatim into the image chroot
# (/var/lib/shim-signed/mok, build-vyos-image), so a private key staged here
# ships in the ISO. Only 93-sb-sign-kernel's sbsign used the .key, and 007
# skips that; the kernel build reads only *.pem from this dir and signs
# modules with the persistent signing key. Upstream's hook now fails the build on
# any private key in the chroot ("Found private key - bailing out").
rm -f vyos-build/data/certificates/*.key
if [ -f board/mok/MOK.pem ]; then
  cp board/mok/MOK.pem vyos-build/data/certificates/vyos-dev-2025-linux.pem
fi

### Apt preferences pin: block upstream linux-image-*-vyos.
#
# When VyOS upstream rebuilds vyos-1x against a newer kernel ABI than
# the one we vendor (e.g. 6.6.137 vs our 6.6.135), apt's resolver will
# pull `linux-image-<NEWER>-vyos` from packages.vyos.net to satisfy
# vyos-1x's dependency, AND keep our locally-staged
# `linux-image-6.6.135-vyos` from packages.chroot/. Two kernels in
# the chroot make `live-build`'s `17-gen_initramfs.chroot` hook abort
# with `E: there is more than one kernel image file installed!` and
# the build dies.
#
# Block any linux-image-*-vyos / linux-headers-*-vyos coming from
# `packages.vyos.net` so the ONLY candidate apt sees is the local
# .deb staged in packages.chroot/. vyos-1x's dependency on the kernel
# ABI then resolves against our 6.6.135 deb, single-kernel chroot,
# initramfs hook succeeds.
#
# This survives apt updates because Pin-Priority -1 means NotInstall
# regardless of version. The local `file:` repo (which holds the
# packages.chroot/ contents during live-build) is unaffected.
mkdir -p vyos-build/data/live-build-config/archives
cat > vyos-build/data/live-build-config/archives/00-pin-ask-kernel.pref.chroot <<'PREF'
Package: linux-image-*-vyos linux-headers-*-vyos
Pin: origin packages.vyos.net
Pin-Priority: -1
PREF
echo "### Pinned upstream linux-image-*-vyos from packages.vyos.net to NotInstall:"
cat vyos-build/data/live-build-config/archives/00-pin-ask-kernel.pref.chroot


### Minisign public key + DTB for ISO
cp data/vyos-ls1046a.minisign.pub vyos-build/data/live-build-config/includes.chroot/usr/share/vyos/keys/
mkdir -p vyos-build/data/live-build-config/includes.binary
cp board/dtb/mono-gw.dtb vyos-build/data/live-build-config/includes.binary/mono-gw.dtb

### DTB inside squashfs: install_image() copies all files from /boot/
mkdir -p "$CHROOT/boot"
cp board/dtb/mono-gw.dtb "$CHROOT/boot/mono-gw.dtb"

### M4 ZC: AF_XDP BPF redirect program for VPP zero-copy (T-M4-4c).
# VPP 25.10's built-in xdp-dispatcher.o has no xsks_map, so bpf_redirect_map()
# silently fails — ZC RX stays at 0.  This custom BPF object provides the
# xsks_map that VPP populates via xsk_socket__update_xskmap().
# Compile from source (clang -target bpf) and stage into the ISO rootfs.
mkdir -p "$CHROOT/usr/share/vpp"
clang -O2 -target bpf -g \
    -I/usr/include/aarch64-linux-gnu \
    -c kernel/common/files/bpf/xdp_redirect.c \
    -o "$CHROOT/usr/share/vpp/xdp_redirect.o" 2>&1
echo "### M4 ZC: xdp_redirect.o compiled and staged to ISO"

### U-Boot tools: fw_setenv config for updating boot env from Linux
cp board/scripts/fw_env.config "$CHROOT/etc/fw_env.config"

### LS1046A independent serial console (ls1046a-console.service)
# Staged but INTENTIONALLY NOT ENABLED as of 2026-05-18. The unit was a
# workaround for system_console.py disabling serial-getty@ttyS0.service
# when the seed config carried no `system console` stanza (commit
# 1876cff1). The stanza is now back in board/vyos-config/config.boot.*,
# system_console.py runs cleanly, and serial-getty@ttyS0 + the
# zz-ls1046a-nodevbind.conf drop-in is sufficient. If both units are
# enabled simultaneously they fight over /dev/ttyS0 via TTYVHangup=yes
# and hit start-limit-hit (counter 13) within ~10s, killing the console
# after 2–3 banners (operator-visible symptom 2026-05-18). The file is
# left in the squashfs as a one-symlink-away rescue if VyOS regresses
# its serial-getty policy again — see 96-enable-services.chroot for the
# matching defensive rm of any stale enable symlinks.
cp board/systemd/ls1046a-console.service "$CHROOT/etc/systemd/system/ls1046a-console.service"

### sysctl drop-in: quiet the kernel console AFTER userspace is up.
### Keeps early boot verbose (kernel cmdline has no loglevel=) but silences
### the NXP SDK fsl_dpa pr_err spam at T+62-64s that otherwise buries
### the login prompt on ttyS0. Applied by systemd-sysctl.service.
mkdir -p "$CHROOT/etc/sysctl.d"
cp board/scripts/99-ls1046a-quiet-console.conf "$CHROOT/etc/sysctl.d/99-ls1046a-quiet-console.conf"
cp board/scripts/50-debian-defaults.conf "$CHROOT/etc/sysctl.d/50-debian-defaults.conf"

### Post-install helper: writes /boot/vyos.env + one-time U-Boot env setup
mkdir -p "$CHROOT/usr/local/bin"
cp board/scripts/vyos-postinstall "$CHROOT/usr/local/bin/vyos-postinstall"
chmod +x "$CHROOT/usr/local/bin/vyos-postinstall"

### Systemd service for vyos-postinstall (from extracted data file)
cp board/systemd/vyos-postinstall.service "$CHROOT/etc/systemd/system/vyos-postinstall.service"

### tmpfiles.d: create .wants symlink at boot (live-build breaks systemctl enable)
mkdir -p "$CHROOT/usr/lib/tmpfiles.d"
cp board/systemd/vyos-postinstall.tmpfiles "$CHROOT/usr/lib/tmpfiles.d/vyos-postinstall.conf"

### Boot-confirmation + unattended 3-boot U-Boot auto-rollback rescue helper
cp board/scripts/vyos-boot-confirm "$CHROOT/usr/local/bin/vyos-boot-confirm"
chmod +x "$CHROOT/usr/local/bin/vyos-boot-confirm"
cp board/systemd/vyos-boot-confirm.service "$CHROOT/etc/systemd/system/vyos-boot-confirm.service"
cp board/systemd/vyos-boot-confirm.timer "$CHROOT/etc/systemd/system/vyos-boot-confirm.timer"
cp board/systemd/vyos-boot-confirm-shutdown.service "$CHROOT/etc/systemd/system/vyos-boot-confirm-shutdown.service"

### Fan control: PID daemon (fan-pid) replaces lm-sensors fancontrol.
###
### fan-pid is a self-contained Python 3 multi-zone PID controller that
### samples all 5 LS1046A thermal zones (ddr, serdes, fman, cluster, sec)
### and drives the EMC2305 PWM via max-policy combine + EMA smoothing +
### anti-windup integral clamp + hard-fault force-MAX at 100 C. Installed
### unconditionally because all
### LS1046A boards share the same EMC2305 + thermal-zone topology.
### See data/hooks/98-fancontrol.chroot for the rationale on masking
### upstream `fancontrol.service` defensively (two PWM controllers must
### never run concurrently).
cp board/scripts/fan-pid "$CHROOT/usr/local/bin/fan-pid"
chmod +x "$CHROOT/usr/local/bin/fan-pid"
cp board/scripts/fan-pid-failsafe "$CHROOT/usr/local/bin/fan-pid-failsafe"
chmod +x "$CHROOT/usr/local/bin/fan-pid-failsafe"
cp board/systemd/fan-pid.service "$CHROOT/etc/systemd/system/fan-pid.service"
cp board/systemd/vyos-fan-reconcile.service "$CHROOT/etc/systemd/system/vyos-fan-reconcile.service"
cp board/systemd/fan-pid.tmpfiles "$CHROOT/usr/lib/tmpfiles.d/fan-pid.conf"
# udev rule: start fan-pid.service at the moment the kernel binds the
# emc2305 driver to its i2c device. Defends against the multi-user.target
# vs i2c-bus-probe race that left the service `inactive (dead)` with an
# empty journal on 2026-05-11 (the previous ConditionPathExistsGlob= on
# the driver's bound-device symlink failed silently and was never
# re-evaluated). With this rule + the DT-only board gate in the unit, the
# daemon starts whichever way wins the race.
cp board/scripts/ls1046a-cpufreq.service "$CHROOT/etc/systemd/system/ls1046a-cpufreq.service"
chroot "$CHROOT" systemctl enable ls1046a-cpufreq.service || true
mkdir -p "$CHROOT/etc/udev/rules.d"
cp board/scripts/10-emc2305-fan-pid.rules "$CHROOT/etc/udev/rules.d/10-emc2305-fan-pid.rules"
cp board/scripts/99-dpaa1-offloads.rules "$CHROOT/etc/udev/rules.d/99-dpaa1-offloads.rules"
cp board/scripts/99-nf-flowtable-wq.rules "$CHROOT/etc/udev/rules.d/99-nf-flowtable-wq.rules"
cp board/scripts/99-ls1046a-cpufreq.rules "$CHROOT/etc/udev/rules.d/99-ls1046a-cpufreq.rules"

### Board-level power-off GPIO hook (LS1046A board).
###
### LS1046A has no working PSCI/ACPI poweroff and the on-board PMIC is
### gated by gpiochip2 line 21 (global sysfs number 597). systemd-shutdown
### runs every executable in /lib/systemd/system-shutdown/ exactly once,
### with arg="poweroff" (or halt/reboot/kexec), after all filesystems are
### unmounted and just before the final reboot()/poweroff() syscall.
### Acting only on arg="poweroff" guarantees a reboot or kexec never trips
### the power-cut GPIO. Board-gated on /proc/device-tree/compatible so the
### same squashfs is a no-op on any other ARM64 hardware.
mkdir -p "$CHROOT/lib/systemd/system-shutdown"
cp board/scripts/ls1046a-poweroff "$CHROOT/lib/systemd/system-shutdown/ls1046a-poweroff"
chmod +x "$CHROOT/lib/systemd/system-shutdown/ls1046a-poweroff"

### Chroot hooks (from extracted data files)
# 95: set /etc/hostname=vyos + force vyos user password BEFORE live-config runs
cp data/hooks/95-vyos-hostname.chroot "$HOOKS/95-vyos-hostname.chroot"
chmod +x "$HOOKS/95-vyos-hostname.chroot"

# 92: defense-in-depth — pre-create /tmp/custom_mounts.list inside live-boot's
#     activate_custom_mounts() so the `done < $custom_mounts` redirection
#     never fires the `/init: line 1365: can't open /tmp/custom_mounts.list`
#     error if find_persistence_media() legitimately returns no candidates
#     (TFTP boot, nopersistence boot, fresh device pre-partition).
cp data/hooks/92-livescripts-defensive-mount-list.chroot "$HOOKS/92-livescripts-defensive-mount-list.chroot"
chmod +x "$HOOKS/92-livescripts-defensive-mount-list.chroot"

# 94: prime VYATTA_* env on interactive vbash login so `configure` op-mode
#     does not SIGABRT with std::out_of_range in libvyatta-cfg setupSession.
#     Drops /etc/profile.d/zz-vyatta-cfg-env.sh. Full diagnosis in the hook.
cp data/hooks/94-vbash-vyatta-env.chroot "$HOOKS/94-vbash-vyatta-env.chroot"
chmod +x "$HOOKS/94-vbash-vyatta-env.chroot"

cp data/hooks/98-fancontrol.chroot "$HOOKS/98-fancontrol.chroot"
chmod +x "$HOOKS/98-fancontrol.chroot"

cp data/hooks/99-mask-services.chroot "$HOOKS/99-mask-services.chroot"
chmod +x "$HOOKS/99-mask-services.chroot"

# Workaround for upstream vyos-build regression (2026-07-20):
# 93-vyos-user-dotfiles.chroot runs `chown vyos:vyos` but the vyos user
# may not exist yet in the chroot at hook execution time. Remove the hook
# until upstream fixes the ordering.
if [ -f "$HOOKS/93-vyos-user-dotfiles.chroot" ]; then
  rm -f "$HOOKS/93-vyos-user-dotfiles.chroot"
  echo "### Removed broken upstream hook: 93-vyos-user-dotfiles.chroot"
fi

### NOTE: ethernet port remapping was deleted on 2026-05-15. The previous
### eth0..eth4 rename layer (fman-port-name + 10-fman-port-order.rules +
### 00-fman.link) lived in the squashfs, but the predictable-naming race
### in the initramfs already renamed interfaces to e2..e6 at T+3s (before
### squashfs is mounted) — so the squashfs-side override was structurally
### inert and the names landed as e2..e6 every boot regardless. The repo
### now standardises on the kernel/systemd-assigned e2..e6 names. The
### authoritative live-boot eN <-> physical-port mapping is recorded in
### HWCTL.md — do not duplicate it here.

### SFP+ inventory helper: `sfp-check` reports vendor/PN of every inserted
### module and emits a paste-ready SFP_QUIRK_F() line when a module looks
### like a 10GBASE-T rollball masquerading as SR fiber. Board-generic —
### only requires ethtool -m support, which is universal.
cp board/scripts/sfp-check "$CHROOT/usr/local/bin/sfp-check"
chmod +x "$CHROOT/usr/local/bin/sfp-check"

### Thermal/fan status helper: `fan-check` reports all 5 LS1046A thermal
### zone temps with [COOL]/[WARM]/[HOT]/[CRIT] tags, EMC2305 PWM duty + RPM,
### fan-pid daemon health (with journalctl tail), and flags genuine
### fancontrol/fan-pid concurrency conflicts. Exit 0 healthy / non-zero on
### fault — usable as a Nagios/monit probe. Mirrors sfp-check / ask-check
### style. Board-generic (every LS1046A board has the same EMC2305 +
### thermal-zone topology).
cp board/scripts/fan-check "$CHROOT/usr/local/bin/fan-check"
chmod +x "$CHROOT/usr/local/bin/fan-check"

### CAAM (NXP SEC 5.4) status helper: `caam-check` reports DT controller
### presence, kernel driver / built-in posture (caam, caam_jr, caamalg,
### caamhash, caamrng, …), Job Ring count, dmesg banner, /proc/crypto
### registrations sourced from CAAM, /dev/hwrng status with current_source,
### and CDX <-> SEC FQ wiring health. Exit 0 healthy /
### non-zero on fault — usable as a Nagios/monit probe. Mirrors
### sfp-check / fan-check / fdo-check style. Board-generic at install
### time (CAAM is the same SEC 5.4 block on every LS1046A board); the
### script's section 7 is the only FDO-specific check and self-skips on
### default/vpp where cdx/dpa_ipsec are absent.
cp board/scripts/caam-check "$CHROOT/usr/local/bin/caam-check"
chmod +x "$CHROOT/usr/local/bin/caam-check"

### DPAA1 networking status helper: `dpaa1-check` reports the full DPAA1
### packet-processing complex — FMan/QMan/BMan DT controllers + per-CPU
### portals, the built-in fsl-fman / fsl-fman-port / fsl-fman_xmdio /
### fsl_dpaa_mac / fsl_dpa drivers, FMan microcode/MURAM, bound BMI ports +
### MEMAC MACs + MDIO buses, the PCD (KeyGen/CC/HM/Policer) capability
### posture incl. the /sys/kernel/debug/fman_pcd classify harness, jumbo
### frames, eth0-eth4 (driver/MAC/MTU/AF_XDP cap), QMan/BMan liveness, and
### the AF_XDP zero-copy xsk_* counters (chaining to xsk-zc-check). Exit
### non-zero if a controller/driver/port is missing — mirrors sfp-check /
### fan-check / caam-check so monit/Nagios can poll it. Board-generic
### (DPAA1 is the same block on every LS1046A board).
cp board/scripts/dpaa1-check "$CHROOT/usr/local/bin/dpaa1-check"
chmod +x "$CHROOT/usr/local/bin/dpaa1-check"

### DPAA1 AF_XDP true-ZC RX gate-counter reader: `xsk-zc-check` reads the
### 20-counter xsk_* ethtool suite (in particular the four sub-increment-4
### entry-gate counters: xsk_zc_eligible / xsk_zc_rx_armed /
### xsk_zc_rx_recovered / xsk_fill_guard_block — patches 0093/0094/0095/0096
### under kernel/common/patches/board/) on eth3/eth4 and renders the
### sub-increment-4 entry verdict the spec gates on (§6.1.12/§6.1.13 of
### specs/dpaa1-afxdp-modernization-spec.md): dormant (no ZC bind, all
### xsk_zc_* counters 0 — the expected shipping state), ZC-armed (armed AND
### xsk_fill_guard_block==0 → preconditions met), or fault (fill_guard>0 /
### hard attach-DMA error). Exit 0 healthy / 1 fault / 2 not-LS1046A-or-no-
### xsk-counters — usable as a Nagios/monit probe. Mirrors sfp-check /
### fan-check / caam-check style. The AF_XDP datapath
### patches are in the common board patch set, so the counters exist on
### every image; with no ZC producer bound the verdict
### is the expected "dormant".
cp board/scripts/xsk-zc-check "$CHROOT/usr/local/bin/xsk-zc-check"
chmod +x "$CHROOT/usr/local/bin/xsk-zc-check"

### VPP AF_XDP Zero-Copy health helper: `vpp-check` reports VPP posture,
### library dependencies (libxdp linkage), BPF object / xsks_map,
### control_vpp.py signature, VPP service status, zero-copy flags, and dmesg ZCBIND logs.
cp board/scripts/vpp-check "$CHROOT/usr/local/bin/vpp-check"
chmod +x "$CHROOT/usr/local/bin/vpp-check"

### FDO production health helper: `fdo-check` reports the required plain-routed
### IPv4/IPv6 TCP/UDP hardware datapath (FMan PCD/FE-VM, fdo.ko genl, per-interface
### CLI, direct TX terminal, reversibility) and dmesg integrity. Exit 0 means the
### supported datapath is healthy; 1 real required-capability fault; 2 wrong board.
### Mirrors sfp-check / fan-check / caam-check style and installs unconditionally
### alongside a single-release `ask-check` compatibility wrapper.
cp board/scripts/fdo-check "$CHROOT/usr/local/bin/fdo-check"
cp board/scripts/ask-check "$CHROOT/usr/local/bin/ask-check"
chmod +x "$CHROOT/usr/local/bin/fdo-check" "$CHROOT/usr/local/bin/ask-check"

### Boot-firmware / microcode inventory: `firmware-check` reports board &
### SoC identity (DT model, fsl-guts SVR/revision), the running U-Boot
### version (DT /chosen/u-boot,version) vs the version string embedded in
### the QSPI uboot partition, the full /proc/mtd map with per-partition
### content fingerprints (RCW/PBL preamble, env CRC via fw_printenv, FMan
### ucode QEF header, recovery-DTB FDT magic, gzip recovery kernel), a
### deep QEF decode of the running DT-injected FMan microcode (id string,
### length, SoC code, proprietary-210.x vs open-source-106.x class, md5)
### cross-checked against the on-flash mtd3 copy and the kernel's
### "FMan PCD caps" probe line, the boot-critical U-Boot env variables +
### boot targets (vyos/usb_vyos/recovery/dev_boot*), and the
### /boot/vyos.env image selector vs the running image. Exit 0 healthy /
### 1 fault / 2 not-LS1046A — usable as a Nagios/monit probe. Mirrors
### sfp-check / fan-check / caam-check style. Board-generic (the boot
### firmware chain is identical on every image).
cp board/scripts/firmware-check "$CHROOT/usr/local/bin/firmware-check"
chmod +x "$CHROOT/usr/local/bin/firmware-check"

### Community support-bundle aggregator: `support-bundle` stitches one
### paste-ready diagnostic report — identity (uname/DT model/cmdline),
### non-interactive `show version` (vyatta-op-cmd-wrapper, never `vbash -c`),
### the active offload configuration + live state (ethernet/flowtable/VPP
### config via cli-shell-api, nft flowtables, vyos-offload-fdo status, fe_arm,
### per-port MTU/link/offload features), then runs fdo-check and
### firmware-check capturing each exit code, plus a kernel-log extract. No
### config session is opened. Aggregate exit 0/1 mirrors the sub-tools; 2 =
### not LS1046A. This is the single command to attach to a preview bug report.
cp board/scripts/support-bundle "$CHROOT/usr/local/bin/support-bundle"
chmod +x "$CHROOT/usr/local/bin/support-bundle"

### FDO reversible-mode-switch gate: `pcd-snapshot` (Python 3) captures and
### diffs the FMan PCD silicon state that the S0<->S1 dataplane mode-switch
### (DUAL-DATAPLANE.md M1) mutates — KeyGen schemes (RSS vs AC_CC, read via
### the KG indirect Action Register), per-port BMI next-engine bind
### (fmbm_rfpne/rccb/rgpr), the static CC tree / FM_CTL params-page MURAM
### region, and the gen_pool MURAM budget (/sys/kernel/debug/fman_pcd/0/
### muram_budget). `capture` snapshots the S0 baseline; `diff` asserts the
### live state still equals it after a S1->S0 teardown, so the M1 soak can
### prove every engage/disengage cycle was fully reversible without a reboot.
### Exit 0 clean / 1 drift|fault / 2 not-LS1046A — usable as a soak gate.
### Mirrors firmware-check / fan-check / caam-check style; installed without a
### .py suffix (fan-pid / led / caam-check convention). Board-generic (the
### board PCD substrate is in the common patch set on every image).
cp board/scripts/pcd-snapshot "$CHROOT/usr/local/bin/pcd-snapshot"
cp board/scripts/vyos-offload-fdo "$CHROOT/usr/local/bin/vyos-offload-fdo"
cp board/scripts/vyos-offload-ask "$CHROOT/usr/local/bin/vyos-offload-ask"
cp board/scripts/fdo-ipfix-exporter.py "$CHROOT/usr/local/bin/fdo-ipfix-exporter"
cp board/scripts/ask-ipfix-exporter "$CHROOT/usr/local/bin/ask-ipfix-exporter"
# T-FR-X5 read-only unified drop telemetry (specs/frontier-drop-telemetry.md).
cp board/scripts/frontier-telemetry.py "$CHROOT/usr/local/bin/frontier-telemetry"
chmod +x \
  "$CHROOT/usr/local/bin/frontier-telemetry" \
  "$CHROOT/usr/local/bin/vyos-offload-fdo" \
  "$CHROOT/usr/local/bin/vyos-offload-ask" \
  "$CHROOT/usr/local/bin/pcd-snapshot" \
  "$CHROOT/usr/local/bin/fdo-ipfix-exporter" \
  "$CHROOT/usr/local/bin/ask-ipfix-exporter"

### FDO op-mode transport: the vendored YNL Python client (board/ynl/) + the
### `fdo` genl spec, so `show interfaces ethernet eth<n> offload fdo flows`
### (T-M7-5) can run `ynl --family fdo --dump dump-flows` against fdo.ko's
### generic-netlink family (kernel/fdo/uapi/fdo.yaml §3.5 Operator UX).
### ynl is not in the VyOS apt archive, so the pure-Python client is shipped in
### the image. `ynl --family fdo` resolves the spec from /usr/share/ynl/specs/
### and, because that path is under sys_schema_dir, auto-disables schema
### validation — python3-yaml is the only runtime dep (jsonschema not needed).
### See board/ynl/VENDORED.md for the refresh procedure.
mkdir -p "$CHROOT/usr/share/ynl/pyynl/lib" "$CHROOT/usr/share/ynl/specs"
cp board/ynl/cli.py       "$CHROOT/usr/share/ynl/pyynl/cli.py"
cp board/ynl/__init__.py  "$CHROOT/usr/share/ynl/pyynl/__init__.py"
cp board/ynl/lib/*.py     "$CHROOT/usr/share/ynl/pyynl/lib/"
cp kernel/fdo/uapi/fdo.yaml "$CHROOT/usr/share/ynl/specs/fdo.yaml"
rm -f "$CHROOT/usr/share/ynl/specs/ask.yaml"
cat > "$CHROOT/usr/local/bin/ynl" <<'YNLWRAP'
#!/bin/sh
# FDO: thin wrapper over the vendored YNL Python client (board/ynl/,
# installed to /usr/share/ynl/pyynl). `ynl --family fdo ...` talks directly
# to fdo.ko. See board/ynl/VENDORED.md.
exec python3 /usr/share/ynl/pyynl/cli.py "$@"
YNLWRAP
chmod +x "$CHROOT/usr/local/bin/ynl"

### VyOS MCP stdio transport: `mcp-stdio-endpoint.py` is the stdio front-end to
### the HTTP MCP server added by data/vyos-1x-041-mcp-server.patch (imports
### api.mcp.server). It lets a local AI agent drive VyOS op-mode over an SSH
### stdio pipe: `ssh vyos@host vyos-mcp`. The endpoint implementation lives
### under /usr/libexec/vyos/ (not on $PATH); we install it there verbatim and add a
### PATH-resolvable `vyos-mcp` wrapper in /usr/local/bin (mirrors the `ynl`
### transport wrapper above). It MUST be a real wrapper script, not a symlink:
### build-vyos-image copies includes.chroot with shutil.copytree() which
### dereferences symlinks, and an absolute `/usr/libexec/vyos/...` symlink
### target does not exist on the build host → ENOENT aborts the whole ISO
### build. The endpoint is inert until `set service https api mcp` is
### configured — it exits non-zero with "MCP is not enabled" otherwise — so
### shipping it unconditionally is safe.
mkdir -p "$CHROOT/usr/libexec/vyos" "$CHROOT/usr/local/bin"
cp board/scripts/mcp-stdio-endpoint.py "$CHROOT/usr/libexec/vyos/mcp-stdio-endpoint.py"
chmod +x "$CHROOT/usr/libexec/vyos/mcp-stdio-endpoint.py"
cat > "$CHROOT/usr/local/bin/vyos-mcp" <<'MCPWRAP'
#!/bin/sh
# PATH-resolvable mnemonic for the VyOS MCP stdio endpoint. The real
# implementation lives at /usr/libexec/vyos/mcp-stdio-endpoint.py (off $PATH).
# A wrapper, not a symlink, so build-vyos-image's shutil.copytree() staging
# does not dereference a build-host-absent target.
exec /usr/libexec/vyos/mcp-stdio-endpoint.py "$@"
MCPWRAP
chmod +x "$CHROOT/usr/local/bin/vyos-mcp"

### LS1046A board LP5812 status LED control: `led` (Python 3) supports
### three input forms — palette index, four decimals R G B W, and 8-digit
### hex RRGGBBWW. Auto-creates /config/led.json with a 32-entry default
### palette on first run; the palette persists across reboots via the
### VyOS /config overlay. Installed as /usr/local/bin/led (no .py suffix,
### matching fan-pid / caam-check convention).
cp board/scripts/led.py "$CHROOT/usr/local/bin/led"
chmod +x "$CHROOT/usr/local/bin/led"

cp board/scripts/monoledd "$CHROOT/usr/local/bin/monoledd"
chmod +x "$CHROOT/usr/local/bin/monoledd"
cp board/systemd/monoledd.service "$CHROOT/etc/systemd/system/monoledd.service"
cp board/systemd/vyos-led-reconcile.service "$CHROOT/etc/systemd/system/vyos-led-reconcile.service"
cp board/systemd/vyos-led-reconcile.path "$CHROOT/etc/systemd/system/vyos-led-reconcile.path"
cp board/systemd/vyos-led-reconcile.timer "$CHROOT/etc/systemd/system/vyos-led-reconcile.timer"
cp board/systemd/monoledd.tmpfiles "$CHROOT/usr/lib/tmpfiles.d/monoledd.conf"
mkdir -p "$CHROOT/etc/udev/rules.d"
cp board/scripts/10-lp5812-monoledd.rules "$CHROOT/etc/udev/rules.d/10-lp5812-monoledd.rules"

### Boot-complete fan whistle is now produced by fan-pid itself
### (play_startup_whistle()).  The standalone boot-complete-notify
### service was deleted to eliminate the systemd-ordering race over
### /sys/.../pwm1 between fan-pid and the notify chirp.

### FQ qdisc for BBR pacing on 10G SFP+ interfaces
cp board/scripts/fman-fq-qdisc "$CHROOT/usr/local/bin/fman-fq-qdisc"
chmod +x "$CHROOT/usr/local/bin/fman-fq-qdisc"
cp board/systemd/fman-fq-qdisc.service "$CHROOT/etc/systemd/system/fman-fq-qdisc.service"
cp board/systemd/fman-fq-qdisc.tmpfiles "$CHROOT/usr/lib/tmpfiles.d/fman-fq-qdisc.conf"

### SFP TX_DISABLE handling: FDO reuses mainline phylink's SFP
### state machine (sfp_state_machine() drives TX_DISABLE via gpiod) — no
### legacy SDK-only helper script is needed any more. The previous
### sfp-tx-enable-sdk.{sh,service,tmpfiles} files were deleted on
### 2026-05-12 along with the rest of the ASK 1.x SDK scaffolding.

### Bind-mount /usr/lib/live/mount/medium → /usr/lib/live/mount/persistence (rw)
### Restores upstream find_persistence() semantics for LS1046A live-boot.
### See board/systemd/persistence-bindmount.service header comment for the
### full root cause (vyos-grub-update.service FileNotFoundError, broken
### `add system image`). Pairs with data/vyos-1x-020-find-persistence-by-label.patch
### which fixes the python layer for forward compatibility.
cp board/systemd/persistence-bindmount.service "$CHROOT/etc/systemd/system/persistence-bindmount.service"
cp board/systemd/usr-lib-live-mount.mount "$CHROOT/etc/systemd/system/usr-lib-live-mount.mount"

### Service enablement chroot hook
# Must be a chroot hook (not includes.chroot symlinks) because build-vyos-image
# uses shutil.copytree() which follows symlinks → converts to regular files →
# systemd ignores non-symlink files in .wants/ directories.
cp data/hooks/96-enable-services.chroot "$HOOKS/96-enable-services.chroot"
chmod +x "$HOOKS/96-enable-services.chroot"

### ====================================================================
### FDO userspace/OOT packaging notes
### ====================================================================
# The legacy ASK 1.x userspace stack (dpa_app, cmm, fmc, libcli/libcmm/libfci,
# libnfnetlink/libnetfilter-conntrack forks, CDX/FMC config XMLs, ASK module
# loader/health scripts, 97-ask-userspace chroot hook) was retired in favor of
# FDO's native kernel/netlink/VyOS-CLI stack (specs/fdo-architecture-spec.md):
#   - fdo.ko (OOT kernel module under kernel/fdo/oot-modules/fdo/)
#   - board/scripts/{fdo-check,vyos-offload-fdo,fdo-ipfix-exporter.py,pcd-snapshot}
#   - /usr/share/ynl/specs/fdo.yaml
#
# Single-release compatibility wrappers (`ask-check`, `vyos-offload-ask`,
# `ask-ipfix-exporter`) remain installed alongside the canonical FDO binaries.

# M0.3: stage the chroot hook that auto-loads fdo.ko at boot via
# /etc/modules-load.d/fdo.conf. The vyos-fdo-modules-*.deb (built by
# kernel/fdo/oot-modules/fdo/ci-build.sh and swept into the
# chroot by ci-pick-packages.sh) installs fdo.ko under
# /lib/modules/$KVER/extra/ but does not auto-load it — that's this
# hook's job. Remove any stale 97-ask-modules.chroot on reused vyos-build
# checkouts before lb build.
rm -f "$HOOKS/97-ask-modules.chroot"
cp data/hooks/97-fdo-modules.chroot "$HOOKS/97-fdo-modules.chroot"
chmod +x "$HOOKS/97-fdo-modules.chroot"
echo "### staged 97-fdo-modules.chroot for systemd-modules-load auto-load"

echo "### vyos-build setup complete"
