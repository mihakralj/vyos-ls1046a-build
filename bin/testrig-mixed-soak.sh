#!/usr/bin/env bash
# testrig-mixed-soak.sh: T-OA-D5 mixed-profile soak. Repeats bin/testrig-offload-quick.sh (routed, NAT, VLAN,
# port<->VLAN and PPPoE cells, IPv4 and IPv6, both directions) back to back for DURATION seconds. After every
# pass it records MURAM used, eth3/eth4 bpool totals, carrier_changes, new kernel error lines and ask-check.
# FAILs on: a cell not verdict HW, ask-check FAIL, a new kernel error, MURAM off its first value, a carrier
# change on eth0/eth3/eth4. Run detached; never edit this file while it runs.
#   DURATION=86400 OUT=<dir> bin/testrig-mixed-soak.sh      (hosts and keys from bin/testrig-env.sh)
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=/dev/null
. "$HERE/testrig-env.sh"
DURATION=${DURATION:-86400}; OUT=${OUT:-./mixed-soak-$(date -u +%Y%m%d-%H%M)}; mkdir -p "$OUT"
d(){ ssh -n -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -i "$RIG_KEY" "$ASK2_DUT" "$@"; }
kerr(){ d "sudo dmesg --level=err,crit,alert,emerg | grep -vc 'qman-channel-id\|fsl-fman-port'"; }
muram(){ d "sudo cat /sys/kernel/debug/fman_pcd/0/muram_budget" | awk '/^used/{print $2}'; }
cc(){ d 'for i in eth0 eth3 eth4; do printf "%s=%s " $i $(cat /sys/class/net/$i/carrier_changes); done'; }
bp(){ d 'for i in eth3 eth4; do printf "%s=%s " $i $(sudo ethtool -S $i | awk -F: "/bpool \\[TOTAL\\]/{gsub(/ /,\"\",\$2);print \$2}"); done'; }
K0=$(kerr); M0=$(muram); C0=$(cc); end=$(( $(date +%s) + DURATION )); n=0; fail=0
echo "start $(date -u +%FT%TZ) muram=$M0 carriers: $C0 kerr=$K0" | tee "$OUT/summary.txt"
while [ "$(date +%s)" -lt "$end" ]; do
  n=$((n + 1)); v=""
  "$HERE/testrig-offload-quick.sh" > "$OUT/pass-$n.txt" 2>&1 || v+=" quick-rc"
  bad=$(awk '$2 ~ /^[0-9.]+$/ && NF >= 9 && $NF != "HW" {print $1}' "$OUT/pass-$n.txt" | tr '\n' ' ')
  [ -n "$bad" ] && v+=" not-hw:[$bad]"
  grep -q ' SKIP' "$OUT/pass-$n.txt" && v+=" skipped-cells"
  ac=$(d "sudo ask-check 2>&1 | tail -2 | head -1"); echo "$ac" | grep -q ' 0 FAIL' || v+=" ask-check"
  k=$(kerr); [ "$k" = "$K0" ] || v+=" kerr=$k"
  m=$(muram); [ "$m" = "$M0" ] || v+=" muram=$m"
  c=$(cc); [ "$c" = "$C0" ] || v+=" carriers=[$c]"
  if [ -z "$v" ]; then r=PASS; else r="FAIL$v"; fail=$((fail + 1)); fi
  echo "pass $n $(date -u +%FT%TZ): $r bpool: $(bp)" | tee -a "$OUT/summary.txt"
done
echo "RESULT mixed-soak passes=$n failures=$fail log=$OUT" | tee -a "$OUT/summary.txt"
[ "$fail" -eq 0 ]
