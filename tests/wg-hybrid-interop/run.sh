#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Interop test of the kernel WireGuard hybrid (ML-KEM-768) handshake against
# Tailscale's wireguard-go, in a qemu guest.  Needs an aarch64 host (the
# initramfs borrows host binaries), qemu-system-aarch64 and Go.
#
#   tests/wg-hybrid-interop/run.sh <kernel-source> <build-dir>
#
# The kernel is built from <kernel-source> into <build-dir> with defconfig
# plus kernel.config.  Exit status is 0 only when every check passes.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
src=${1:?kernel source}
out=${2:?build dir}
mkdir -p "$out"
[ "$(uname -m)" = aarch64 ] || { echo "needs an aarch64 host" >&2; exit 2; }

if [ ! -f "$out/.config" ]; then
	make -C "$src" O="$out" defconfig >/dev/null
	"$src/scripts/kconfig/merge_config.sh" -m -O "$out" "$out/.config" \
		"$here/kernel.config" >/dev/null
	make -C "$src" O="$out" olddefconfig >/dev/null
fi
grep -q '^CONFIG_WIREGUARD=y' "$out/.config" || { echo "CONFIG_WIREGUARD=y did not stick" >&2; exit 2; }
make -C "$src" O="$out" -j"$(nproc)" Image >/dev/null

(cd "$here" && CGO_ENABLED=0 go build -trimpath -o "$out/wghtest" .)

root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
mkdir -p "$root"/{bin,proc,sys,dev,run,tmp,lib,etc}
for b in sh ip ping sleep cat grep mkdir mount dmesg mknod sed; do
	p=$(command -v "$b")
	cp -L "$p" "$root/bin/$b"
	ldd "$p" 2>/dev/null | grep -o '/[^ ]*' | while read -r l; do
		mkdir -p "$root$(dirname "$l")"
		cp -Ln "$l" "$root$l"
	done
done
cp "$out/wghtest" "$root/bin/"
install -m 755 "$here/init.sh" "$root/init"
(cd "$root" && find . | cpio -o -H newc --quiet | gzip -1) > "$out/initramfs.gz"

log="$out/console.log"
timeout 900 qemu-system-aarch64 -machine virt -cpu max -smp 4 -m 2048 \
	-nographic -no-reboot -kernel "$out/arch/arm64/boot/Image" \
	-initrd "$out/initramfs.gz" \
	-append "console=ttyAMA0 rdinit=/init panic=-1 quiet loglevel=4" </dev/null \
	| tee "$log"

tr -d '\r' <"$log" | grep -qx 'WGH-DONE' || { echo "guest did not finish" >&2; exit 1; }
results=$(tr -d '\r' <"$log" | grep '^WGH-RESULT ' || true)
if [ -z "$results" ]; then
	echo "FAILED: no WGH-RESULT lines emitted" >&2
	exit 1
fi
if printf '%s\n' "$results" | grep -v -q ' PASS$'; then
	echo "FAILED:"
	printf '%s\n' "$results" | grep -v ' PASS$'
	exit 1
fi
echo "all checks passed"
