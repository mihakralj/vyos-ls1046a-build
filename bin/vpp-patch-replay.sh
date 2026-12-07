#!/usr/bin/env bash
# vpp-patch-replay.sh VPP_REF OUTDIR: apply vyos/vyos-vpp-patches (patches/vpp/*.patch, rolling) to FDio
# vpp at VPP_REF the way vyos-build's vpp package does (`git am` in glob order), skipping and listing
# each reject so one run names every patch that needs a rebase (T-FR-C4). Exit 1 if any patch rejects.
# Env: VPP_PATCHES_REF (default rolling).
set -euo pipefail
REF=${1:?usage: $0 VPP_REF OUTDIR}
OUT=${2:?usage: $0 VPP_REF OUTDIR}
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
P="$OUT/vyos-vpp-patches"
V="$OUT/vpp-${REF//\//-}"
[ -d "$P/.git" ] || git clone -q --depth 1 --branch "${VPP_PATCHES_REF:-rolling}" https://github.com/vyos/vyos-vpp-patches "$P"
rm -rf "$V"
git clone -q --filter=blob:none --branch "$REF" https://github.com/FDio/vpp "$V"
ok=0; rej=()
for p in "$P"/patches/vpp/*.patch; do
    if git -C "$V" -c user.email=ci@local -c user.name=ci am -q --3way "$p" >/dev/null 2>&1; then
        ok=$((ok + 1))
    else
        rej+=("$(basename "$p")")
        # Leave no am session or conflict behind, or every later patch fails too.
        git -C "$V" am --abort >/dev/null 2>&1 || true
        rm -rf "$V/.git/rebase-apply"
        git -C "$V" reset -q --hard
        git -C "$V" clean -fdq
    fi
done
echo "vpp-patch-replay $REF: applied=$ok rejected=${#rej[@]} [${rej[*]}]"
[ "${#rej[@]}" -eq 0 ]
