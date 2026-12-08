#!/usr/bin/env bash
# testrig-dataplane-cycle.sh: T-OA-D3 S1 -> S0 -> S1 loop on one ASK2 port under traffic.
# gen1 -> gen2 iperf3 runs through PORT for the whole loop. Each cycle deletes the port's offload ipv4/ipv6
# (S1 -> S0), checks MURAM against the S0 value and `pcd-snapshot diff` against the S0 snapshot taken on
# the first disengage, then sets offload again (S0 -> S1) and checks MURAM against S1 and that FE ehash
# hit counters grow. Records the port's bpool total per cycle. At the end: kernel error lines unchanged,
# ask-check, iperf3 summary. eth3 or eth4 only, never eth0.
#   DUT=vyos@<dut> GEN1=admin@<gen1> GEN2_IP=<gen2 dataplane ip> CYCLES=100 bin/testrig-dataplane-cycle.sh
# Bench values live in .agents/local.md; never edit this file while it runs.
set -uo pipefail
: "${DUT:?set DUT=user@host}"; : "${GEN1:?set GEN1=user@host}"; : "${GEN2_IP:?set GEN2_IP}"
PORT=${PORT:-eth3}; CYCLES=${CYCLES:-100}; RATE=${RATE:-2G}; IPERF_PORT=${IPERF_PORT:-5278}
case $PORT in eth3|eth4) ;; *) echo "PORT must be eth3 or eth4" >&2; exit 2 ;; esac
KEY=${SSH_KEY:-$HOME/.ssh/vyos_key}; GKEY=${GEN_KEY:-$HOME/.ssh/admin_key}
OUT=${OUT:-./dataplane-cycle-$(date -u +%Y%m%d-%H%M)}; mkdir -p "$OUT"
d(){ ssh -n -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -i "$KEY" "$DUT" "$@"; }
g(){ ssh -n -o BatchMode=yes -o ConnectTimeout=10 -i "$GKEY" "$GEN1" "$@"; }
muram(){ d "sudo cat /sys/kernel/debug/fman_pcd/0/muram_budget" | awk '/^used/{print $2}'; }
hits(){ d "sudo cat /sys/kernel/debug/fman_pcd/0/fe_ehash_stats" | sed -n 's/.*pkt_count=\([0-9]*\).*/\1/p' | awk '{s+=$1}END{print s+0}'; }
kerr(){ d "sudo dmesg --level=err,crit,alert,emerg | grep -vc 'qman-channel-id\|fsl-fman-port'"; }
bpool(){ d "sudo ethtool -S $PORT" | awk -F: '/bpool \[TOTAL\]/{gsub(/ /,"",$2); print $2}'; }
leg(){ d "vbash /tmp/dp-$1.sh >/dev/null 2>&1; echo \$?"; }
d "for m in s1s0:delete s0s1:set; do f=/tmp/dp-\${m%%:*}.sh; a=\${m#*:}; printf '%s\n' 'source /opt/vyatta/etc/functions/script-template' configure \"\$a interfaces ethernet $PORT offload ipv4\" \"\$a interfaces ethernet $PORT offload ipv6\" commit exit > \$f; done"
fail=0; K0=$(kerr); S1=$(muram)
g "pkill -f '^iperf3 -c $GEN2_IP -p $IPERF_PORT' ; nohup iperf3 -c $GEN2_IP -p $IPERF_PORT -t 86400 -b $RATE -i 60 > /tmp/dp-iperf.txt 2>&1 &"
sleep 5
[ "$(leg s1s0)" = 0 ] || { echo "FAIL initial disengage"; exit 1; }
sleep 3; S0=$(muram); d "sudo pcd-snapshot capture -o /var/tmp/dp-s0.json >/dev/null" || { echo "FAIL snapshot"; exit 1; }
echo "baseline muram S1=$S1 S0=$S0" | tee "$OUT/summary.txt"
for c in $(seq 1 "$CYCLES"); do
  v=""
  [ "$(leg s0s1)" = 0 ] || v+=" commit-s1"
  sleep 3; m=$(muram); [ "$m" = "$S1" ] || v+=" muram-s1=$m"
  a=$(hits); sleep 2; b=$(hits); [ "$b" -gt "$a" ] || v+=" no-hw-hits"
  [ "$(leg s1s0)" = 0 ] || v+=" commit-s0"
  sleep 3; m=$(muram); [ "$m" = "$S0" ] || v+=" muram-s0=$m"
  d "sudo pcd-snapshot diff /var/tmp/dp-s0.json" > "$OUT/diff-$c.txt" 2>&1 || v+=" pcd-drift"
  bp=$(bpool)
  if [ -z "$v" ]; then r=PASS; rm -f "$OUT/diff-$c.txt"; else r="FAIL$v"; fail=$((fail + 1)); fi
  echo "cycle $c/$CYCLES: $r hits+$((b - a))/2s bpool=$bp" | tee -a "$OUT/summary.txt"
done
[ "$(leg s0s1)" = 0 ] || { echo "FAIL final re-engage"; fail=$((fail + 1)); }
g "pkill -f '^iperf3 -c $GEN2_IP -p $IPERF_PORT'; sleep 1; tail -4 /tmp/dp-iperf.txt" | tee -a "$OUT/summary.txt"
k=$(kerr); [ "$k" = "$K0" ] || { echo "FAIL kernel error lines $K0 -> $k"; fail=$((fail + 1)); }
d "sudo ask-check 2>&1 | tail -2" | tee -a "$OUT/summary.txt"
echo "RESULT dataplane-cycle $PORT cycles=$CYCLES failures=$fail log=$OUT" | tee -a "$OUT/summary.txt"
[ "$fail" -eq 0 ]
