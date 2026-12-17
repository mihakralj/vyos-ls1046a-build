#!/usr/bin/env bash
# testrig-ipsec-crypto.sh: compare the crypto providers that routed IPsec ESP can use on the LS1046A.
#
#   raw     limit of each AES-GCM driver without network traffic (bin/testrig-aead-load.c), one to four keys
#   caam    ESP with the shipped provider: CAAM job rings, every completion interrupt on CPU0
#   spread  the same with the three job-ring interrupts on CPUs 1 to 3
#   ce      ESP with the CPU's AES instructions: CAAM is unbound, which only a reboot undoes. Needs a fresh boot: after
#           the first SA the kernel keeps CAAM's random generator as its default, and new SAs fail once it is gone
#   pcrypt  as ce, but the kernel's pcrypt wrapper spreads one SA's packets over all CPUs and restores their order
#
# The tunnel and the traffic come from bin/testrig-ipsec-wedge.sh (MODE=plain, AES-128-GCM, dell1 -> DUT -> dell2).
# Each ESP cell prints the fastest of REPS runs in Gbit/s and the DUT's median CPU load, all four cores = 100 %.
# Reboot the DUT afterwards.
#
# Usage: bin/testrig-ipsec-crypto.sh [step ...]     (default: raw caam spread; then reboot and run: ce pcrypt)
# Env:   REPS=3 DUR=10 STREAMS_LIST="1 4" DIRS="up down", and everything testrig-ipsec-wedge.sh takes (DUT, RIG_NS, SER_*)
set -euo pipefail
cd "$(dirname "$0")/.."
. bin/testrig-env.sh
rig_require FDO_DUT
DUT=${DUT:-$FDO_DUT} REPS=${REPS:-3} DUR=${DUR:-10}
export DUT REPS DUR MODE=plain DISENGAGE=${DISENGAGE:-0}
BASE=${OUT:-$RIG_OUT/ipsec-crypto-$(date -u +%Y%m%d-%H%M%S)}
SSHO=(-o BatchMode=yes -o ConnectTimeout=8 -o IdentitiesOnly=yes ${RIG_KEY:+-i "$RIG_KEY"})
d(){ ssh -n "${SSHO[@]}" "$DUT" "$@"; }
mkdir -p "$BASE"
say(){ echo "$*" | tee -a "$BASE/summary.txt"; }

irq(){ # cpu-mask for each of the three job rings
  d "m=($*); i=0; for n in \$(sed -n 's/^ *\([0-9]*\):.*\.jr\$/\1/p' /proc/interrupts); do echo \${m[i]} | sudo tee /proc/irq/\$n/smp_affinity >/dev/null; i=\$((i+1)); done"
}
unbind_caam(){
  d 'for j in /sys/bus/platform/drivers/caam_jr/*.jr; do [ -e "$j" ] && basename "$j" | sudo tee /sys/bus/platform/drivers/caam_jr/unbind >/dev/null; done
     [ -e /sys/bus/platform/drivers/caam/1700000.crypto ] && echo 1700000.crypto | sudo tee /sys/bus/platform/drivers/caam/unbind >/dev/null; true'
}
# The driver a new SA gets: the highest priority among those that carry the name XFRM asks for. Binding an AF_ALG
# socket builds the instance first, because a template instance exists only after its first use.
provider(){
  d "sudo python3 -c 'import socket; socket.socket(38, 5, 0).bind((\"aead\", \"${1:-seqiv(rfc4106(gcm(aes)))}\"))' &&
     awk '/^name/{n=\$3} /^driver/{d=\$3} /^priority/{if (n == \"seqiv(rfc4106(gcm(aes)))\" && \$3 > p) {p=\$3; b=d}} END{print b}' /proc/crypto"
}
expect(){ # step, driver pattern, optional instance to build
  local p; p=$(provider "${3:-}")
  say "$1: provider $p"
  # shellcheck disable=SC2053  # $2 is a glob
  [[ $p == $2 ]] || { say "ERROR: $1 expects $2"; exit 1; }
}
# median of a file of one /proc/stat cpu line a second: the traffic fills most of a cell, so setup and pauses drop out
busy(){ awk '{i=$5+$6; t=0; for (n=2; n<=9; n++) t+=$n; if (NR>1 && t>pt) print 100*(1-(i-pi)/(t-pt)); pt=t; pi=i}' "$1" | sort -n | awk '{v[NR]=$1} END{print v[int((NR+1)/2)]}'; }
cells(){ # step
  local s dir o w r
  for dir in ${DIRS:-up down}; do for s in ${STREAMS_LIST:-1 4}; do
    o=$BASE/$1-$dir-P$s
    ssh -n "${SSHO[@]}" "$DUT" 'for i in $(seq 600); do head -1 /proc/stat; sleep 1; done' > "$o.stat" & w=$!
    if ! DIR=$dir STREAMS=$s OUT=$o bin/testrig-ipsec-wedge.sh run > "$o.log" 2>&1; then kill $w; say "$1 $dir P$s FAILED, see $o.log"; exit 1; fi
    kill $w; wait $w 2>/dev/null || true
    r=$(awk -v n="$1 $dir P$s" -v b="$(busy "$o.stat")" '
      /^rep .* ok /{v=0; for (i=1; i<=NF; i++) if ($i == "Gbits/sec") v=$(i-1); r=r" "v; if (v>m) m=v; c++}
      END{printf "%-18s max %.2f Gbit/s  runs%s  cpu %.0f%%\n", n, m, r, b; exit !c || !m}' "$o.log") || { say "$1 $dir P$s: no result, see $o.log"; exit 1; }
    say "$r"
  done; done
}
# Large requests show the engine's limit (caam-qi has no room for the fragments of 64 KiB), packet-sized ones also the CPU's cost of submitting each request.
raw(){
  local drv len n
  aarch64-linux-gnu-gcc -O2 -static -o "$BASE/aead-load" bin/testrig-aead-load.c
  scp -q "${SSHO[@]}" "$BASE/aead-load" "$DUT:/tmp/aead-load"
  for drv in gcm-aes-caam gcm-aes-caam-qi gcm-aes-ce; do for len in 32768 1408; do for n in 1 2 3 4; do
    say "$(d "head -1 /proc/stat; for i in \$(seq $n); do sudo timeout 30 /tmp/aead-load $drv 4 $len 16 & done; wait; head -1 /proc/stat" |
      awk -v c="raw $drv len $len keys $n" '/^cpu /{i=$5+$6; t=0; for (k=2; k<=9; k++) t+=$k; if (pt) u=100*(1-(i-pi)/(t-pt)); pt=t; pi=i; next}
        {g+=$(NF-1); for (k=1; k<NF; k++) if ($k == "bad") b+=$(k+1); r++} END{printf "%-38s %6.2f Gbit/s  cpu %.0f%%  bad %d  results %d", c, g, u, b, r}')"
  done; done; done
}

[ $# -gt 0 ] || set -- raw caam spread
say "DUT kernel $(d uname -r), up $(d 'cut -d. -f1 /proc/uptime') s, OUT=$BASE"
for step; do
  case $step in
    raw) raw ;;
    caam) irq f f f; expect caam '*-caam)'; cells caam ;;
    spread) irq 2 4 8; expect spread '*-caam)'; cells spread; irq f f f ;;
    ce) unbind_caam; expect ce 'seqiv(rfc4106-gcm-aes-ce)'; cells ce ;;
    pcrypt) unbind_caam; d 'sudo modprobe pcrypt'; expect pcrypt 'pcrypt(*-ce))' 'pcrypt(seqiv(rfc4106-gcm-aes-ce))'; cells pcrypt ;;
    *) sed -n '2,20p' "$0"; exit 2 ;;
  esac
done
say "DONE: reboot the DUT"
