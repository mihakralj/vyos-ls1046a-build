#!/usr/bin/env bash
# kernel-replay.sh KVER OUTDIR: replay the CI kernel patch stack and every count-gated fixup on a clean
# linux-KVER tree, exactly as the build does (T-FR-C4). It stages what bin/ci-setup-kernel.sh stages
# (board series, kernel/common/patches/fixes/*.patch, vyos-build's 0001/0003 kernel patches,
# kernel/common/files) and runs the REPLACEMENT block that ci-setup-kernel.sh injects into
# build-kernel.sh. Exit status is the block's: non-zero on a patch reject or a fixup count mismatch.
#
# Env: VYOS_BUILD  vyos-build checkout for the 0001/0003 patches (default ./vyos-build)
#      TARBALLS    tarball cache directory (default OUTDIR)
# Writes OUTDIR/replay-KVER.log and a one-line summary on stdout. Compile-check only; it builds nothing.
set -euo pipefail
KVER=${1:?usage: $0 KVER OUTDIR}
OUT=${2:?usage: $0 KVER OUTDIR}
REPO=$(cd "$(dirname "$0")/.." && pwd)
VB=${VYOS_BUILD:-$REPO/vyos-build}
TARBALLS=${TARBALLS:-$OUT}
VB_PATCHES="$VB/scripts/package-build/linux-kernel/patches/kernel"
[ -d "$VB_PATCHES" ] || { echo "kernel-replay: $VB_PATCHES missing (set VYOS_BUILD)" >&2; exit 2; }
mkdir -p "$OUT" "$TARBALLS"
OUT=$(cd "$OUT" && pwd)
LOG="$OUT/replay-$KVER.log"

# cdn.kernel.org carries releases only; an -rc comes from the mainline tree, as in the build.
url="https://cdn.kernel.org/pub/linux/kernel/v${KVER%%.*}.x/linux-$KVER.tar.xz"
if [[ $KVER == *-rc* ]]; then
    url="https://git.kernel.org/torvalds/t/linux-$KVER.tar.gz"
fi
tarball="$TARBALLS/${url##*/}"
[ -s "$tarball" ] || curl --proto '=https' --tlsv1.2 -fsSL --retry 3 -o "$tarball" "$url"
rm -rf "$OUT/linux-$KVER" "$OUT/patches" "$OUT/tmp"
tar -C "$OUT" -xf "$tarball"

# Stage like bin/ci-setup-kernel.sh.
mkdir -p "$OUT/patches/kernel" "$OUT/tmp"
cp "$VB_PATCHES"/0001-*.patch "$VB_PATCHES"/0003-*.patch "$OUT/patches/kernel/"
grep -vE '^[[:space:]]*(#|$)' "$REPO/kernel/common/patches/board/series" |
    while read -r p; do cp "$REPO/kernel/common/patches/board/$p" "$OUT/patches/kernel/"; done
cp "$REPO"/kernel/common/patches/fixes/*.patch "$OUT/patches/kernel/"
# The routed VLAN PCP fix has one version per kernel series, as in ci-setup-kernel.sh.
case "$KVER" in
    6.18|6.18[.-]*) rm "$OUT/patches/kernel/181-nf-flow-offload-vlan-priority-7x.patch" ;;
    7.[34]|7.[34][.-]*) rm "$OUT/patches/kernel/180-nf-flow-offload-vlan-ingress-priority.patch" ;;
    *) echo "kernel-replay: no validated routed VLAN PCP patch for $KVER" >&2; exit 1 ;;
esac
cp -a "$REPO/kernel/common/files" "$OUT/patches/files"

# The REPLACEMENT string, with Python escape processing, is the shell block CI runs.
python3 - "$REPO/bin/ci-setup-kernel.sh" "$OUT/replay.sh" <<'PY'
import ast, sys
s = open(sys.argv[1]).read()
head = 'REPLACEMENT = SENTINEL + """'
i = s.index(head) + len(head)
body = ast.literal_eval('"""' + s[i:s.index('"""', i)] + '"""')
open(sys.argv[2], "w").write(body)
PY

rc=0
(cd "$OUT/linux-$KVER" && PATCH_DIR="$OUT/patches/kernel" GITHUB_WORKSPACE="$REPO" TMPDIR="$OUT/tmp" \
    bash -e "$OUT/replay.sh") > "$LOG" 2>&1 || rc=$?
n=$(ls "$OUT/patches/kernel" | wc -l)
fb=$(grep -c -e 'falling back to patch -p1' -e '3-way-fallback:' "$LOG" || true)
rej=$(grep -o 'Kernel patch FAILED to apply[^:]*: .*' "$LOG" | sed 's/.*: //' | tr '\n' ' ' || true)
echo "kernel-replay linux-$KVER: rc=$rc patches=$n fallbacks=$fb rejects=[${rej% }] log=$LOG"
[ "$rc" -eq 0 ] || tail -5 "$LOG" >&2
exit "$rc"
