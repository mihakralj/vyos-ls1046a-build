#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# 6in4/4in6 flows through nf_flow_table in a qemu guest: the software path must
# take them, and the hardware rule must carry the outer header, the port below
# the tunnel and the outer next hop (fixes/186). ft_probe stands in for the
# hardware driver. Needs an aarch64 host, qemu, nft and a kernel tree with the
# netfilter fixes applied.
#
#   tests/flowtable-tunnel-e2e/run.sh <kernel-source> <build-dir> [tunnel|vti|sa-order]
#
# vti: flows through an XFRM interface whose SA a crypto device offloads
# (fixes/4100). xfrm_probe stands in for that device.
# sa-order: an offloaded SA is found beside software SAs (fixes/187).
#
# Exit status is 0 only when every check passes.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
src=$(readlink -f "${1:?kernel source}")
mkdir -p "${2:?build dir}"
out=$(readlink -f "$2")
jobs=${JOBS:-$(nproc)}
case ${3:-tunnel} in
tunnel) init=$here/init.sh ;;
vti) init=$here/init-vti.sh ;;
sa-order) init=$here/init-sa-order.sh ;;
*) echo "unknown suite $3" >&2; exit 2 ;;
esac
[ "$(uname -m)" = aarch64 ] || { echo "needs an aarch64 host" >&2; exit 2; }

if ! cmp -s "$here/kernel.config" "$out/.fragment"; then
	make -C "$src" O="$out" defconfig >/dev/null
	"$src/scripts/kconfig/merge_config.sh" -m -O "$out" "$out/.config" \
		"$here/kernel.config" >/dev/null
	make -C "$src" O="$out" olddefconfig >/dev/null
	cp "$here/kernel.config" "$out/.fragment"
fi
while read -r sym; do
	grep -qx "$sym" "$out/.config" || { echo "$sym did not stick" >&2; exit 2; }
done < <(grep '^CONFIG_.*=y$' "$here/kernel.config")
make -C "$src" O="$out" -j"$jobs" Image modules_prepare >/dev/null

root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
mkdir -p "$root"/{bin,proc,sys,dev,run,tmp,lib,etc,mod}
cp "$here"/probe/* "$root/mod/"
# Image only: there is no Module.symvers, so symbols resolve at load time.
make -C "$src" O="$out" M="$root/mod" KBUILD_MODPOST_WARN=1 modules >/dev/null
mv "$root"/mod/{ft,xfrm}_probe.ko "$root/"
rm -rf "$root/mod"
cc -static -O2 -Wall -Werror -o "$root/bin/udpx" "$here/udpx.c"
cc -static -O2 -Wall -Werror -o "$root/bin/xfrmpol" "$here/xfrmpol.c"

export PATH="/usr/sbin:/sbin:$PATH"
for b in sh ip sleep cat grep mkdir mount dmesg sed nft insmod sort uniq; do
	p=$(command -v "$b")
	cp -L "$p" "$root/bin/$b"
	ldd "$p" 2>/dev/null | grep -o '/[^ ]*' | while read -r l; do
		mkdir -p "$root$(dirname "$l")"
		cp -Ln "$l" "$root$l"
	done
done
install -m 755 "$init" "$root/init"
(cd "$root" && find . | cpio -o -H newc --quiet | gzip -1) > "$out/initramfs-$(basename "$init").gz"

log="$out/console-$(basename "$init").log"
timeout "${TIMEOUT:-420}" qemu-system-aarch64 -machine virt -cpu max -smp 4 -m 2048 \
	-nographic -no-reboot -kernel "$out/arch/arm64/boot/Image" \
	-initrd "$out/initramfs-$(basename "$init").gz" \
	-append "console=ttyAMA0 rdinit=/init panic=-1 quiet loglevel=4" </dev/null \
	| tr -d '\r' | tee "$log"

grep -q '^FTT-DONE' "$log" || { echo "guest did not finish" >&2; exit 1; }
want=$(grep -cE '^(expect|run) ' "$init")
got=$(grep -c '^FTT-RESULT ' "$log" || true)
[ "$got" -ge "$want" ] || { echo "only $got of at least $want checks reported" >&2; exit 1; }
if grep '^FTT-RESULT ' "$log" | grep -v -q ' PASS$'; then
	echo "FAILED:"; grep '^FTT-RESULT ' "$log" | grep -v ' PASS$'
	exit 1
fi
echo "all $got checks passed"
