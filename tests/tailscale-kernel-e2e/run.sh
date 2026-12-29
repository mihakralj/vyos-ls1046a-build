#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# End-to-end test of the tailscaled kernel WireGuard engine
# (--tun=wgkernel:<link>) in a qemu guest: headscale plus two kernel-engine
# nodes and one stock (wireguard-go) node.  Needs an aarch64 host, qemu,
# Go, a hybrid-patched kernel tree and a patched Tailscale tree.
#
#   tests/tailscale-kernel-e2e/run.sh <kernel-source> <build-dir> \
#       <tailscale-source> <headscale-binary>
#
# Set TSK_ACL_TEST=1 to test restrictive policy propagation and enforcement.
# Exit status is 0 only when every check passes.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
src=${1:?kernel source}
out=${2:?build dir}
tsrc=${3:?tailscale source}
hs=${4:?headscale binary}
acl_test=${TSK_ACL_TEST:-0}
case "$acl_test" in
	0|1) ;;
	*) echo "TSK_ACL_TEST must be 0 or 1" >&2; exit 2 ;;
esac
mkdir -p "$out"
[ "$(uname -m)" = aarch64 ] || { echo "needs an aarch64 host" >&2; exit 2; }

if [ ! -f "$out/.config" ] \
	|| ! grep -q '^CONFIG_NF_TABLES=y' "$out/.config" \
	|| ! grep -q '^CONFIG_BRIDGE=y' "$out/.config"; then
	make -C "$src" O="$out" defconfig >/dev/null
	"$src/scripts/kconfig/merge_config.sh" -m -O "$out" "$out/.config" \
		"$here/kernel.config" >/dev/null
	make -C "$src" O="$out" olddefconfig >/dev/null
fi
for sym in CONFIG_WIREGUARD=y CONFIG_NF_TABLES=y CONFIG_BRIDGE=y; do
	grep -q "^$sym" "$out/.config" || { echo "$sym did not stick" >&2; exit 2; }
done
make -C "$src" O="$out" -j"$(nproc)" Image >/dev/null

(cd "$here/../wg-hybrid-interop" && CGO_ENABLED=0 go build -trimpath -o "$out/wghtest" .)
(cd "$tsrc" && CGO_ENABLED=0 go build -trimpath -tags osusergo,netgo \
	-o "$out/" ./cmd/tailscaled ./cmd/tailscale)

root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
mkdir -p "$root"/{bin,proc,sys,dev,run,tmp,lib,etc,var/lib/headscale,var/run/headscale}
export PATH="/usr/sbin:/sbin:$PATH"
for b in sh ip ping sleep cat grep mkdir mount dmesg mknod sed tail env nft rm; do
	p=$(command -v "$b")
	cp -L "$p" "$root/bin/$b"
	ldd "$p" 2>/dev/null | grep -o '/[^ ]*' | while read -r l; do
		mkdir -p "$root$(dirname "$l")"
		cp -Ln "$l" "$root$l"
	done
done
cp "$out/wghtest" "$out/tailscaled" "$out/tailscale" "$root/bin/"
cp "$hs" "$root/bin/headscale"
cp "$here/headscale.yaml" "$root/etc/headscale.yaml"
if [ "$acl_test" = 1 ]; then
	printf '\npolicy:\n  mode: database\n' >> "$root/etc/headscale.yaml"
fi
install -m 755 "$here/init.sh" "$root/init"
(cd "$root" && find . | cpio -o -H newc --quiet | gzip -1) > "$out/initramfs.gz"

log="$out/console.log"
timeout 900 qemu-system-aarch64 -machine virt -cpu max -smp 4 -m 3072 \
	-nographic -no-reboot -kernel "$out/arch/arm64/boot/Image" \
	-initrd "$out/initramfs.gz" \
	-append "console=ttyAMA0 rdinit=/init panic=-1 quiet loglevel=4 tsk_acl_test=$acl_test" </dev/null \
	| tee "$log"

clean="$root/console.clean.log"
tr -d '\r' < "$log" > "$clean"
grep -q TSK-DONE "$clean" || { echo "guest did not finish" >&2; exit 1; }
grep -q '^TSK-RESULT ' "$clean" || { echo "no TSK-RESULT lines recorded" >&2; exit 1; }
if [ "$acl_test" = 1 ]; then
	for check in acl-pre-baseline acl-policy-update acl-stock-control acl-kernel-netmap acl-established-revoke acl-kernel-deny acl-grant-restore; do
		grep -q "^TSK-RESULT $check " "$clean" || {
			echo "missing expected ACL check: $check" >&2
			exit 1
		}
	done
fi
if grep '^TSK-RESULT ' "$clean" | grep -v -q ' PASS$'; then
	echo "FAILED:"; grep '^TSK-RESULT ' "$clean" | grep -v ' PASS$'
	exit 1
fi
echo "all checks passed"
