#!/usr/bin/env bash
# testrig-dataplane-cycle.sh: T-OA-D3 S1 -> S0 -> S1 loop on one FDO port under traffic.
# gen1 -> gen2 iperf3 runs through PORT for the whole loop. Each cycle deletes the port's offload ipv4/ipv6
# (S1 -> S0), checks MURAM against the S0 value and `pcd-snapshot diff` against the S0 snapshot taken on
# the first disengage, then sets offload again (S0 -> S1) and checks MURAM against S1 and that FE ehash
# hit counters grow. Records the port's bpool total per cycle. At the end: kernel error lines unchanged,
# fdo-check, iperf3 summary. eth3 or eth4 only, never eth0.
# VPP=1 adds S0 -> S2 -> S0 to each cycle: VPP takes PORT, must be active and pass pings, and the S0 checks
# run again after it is removed. Needs isolate-cpus and hugepages configured. FLOWTABLE names the hardware
# flowtable that holds PORT, which must leave it before VPP is allowed. RIG_NS is the generators' namespace.
# GEN2=user@host starts the iperf3 sink on gen2 (in RIG_NS); without it one must already listen on GEN2_IP.
#   DUT=vyos@<dut> GEN1=admin@<gen1> GEN2_IP=<gen2 dataplane ip> CYCLES=100 bin/testrig-dataplane-cycle.sh
# Bench values live in .agents/local.md; never edit this file while it runs.
set -uo pipefail
: "${DUT:?set DUT=user@host}"; : "${GEN1:?set GEN1=user@host}"; : "${GEN2_IP:?set GEN2_IP}"
PORT=${PORT:-eth3}; CYCLES=${CYCLES:-100}; RATE=${RATE:-2G}; IPERF_PORT=${IPERF_PORT:-5278}
case $PORT in eth3|eth4) ;; *) echo "PORT must be eth3 or eth4" >&2; exit 2 ;; esac
KEY=${SSH_KEY:-$HOME/.ssh/vyos_key}; GKEY=${GEN_KEY:-$HOME/.ssh/admin_key}
OUT=${OUT:-./dataplane-cycle-$(date -u +%Y%m%d-%H%M)}; mkdir -p "$OUT"
d(){ ssh -n -o LogLevel=ERROR -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -i "$KEY" "$DUT" "$@"; }
g(){ ssh -n -o LogLevel=ERROR -o BatchMode=yes -o ConnectTimeout=10 -i "$GKEY" "$GEN1" "$@"; }
muram(){ d "sudo cat /sys/kernel/debug/fman_pcd/0/muram_budget" | awk '/^used/{print $2}'; }
hits(){ d "sudo cat /sys/kernel/debug/fman_pcd/0/fe_ehash_stats" | sed -n 's/.*pkt_count=\([0-9]*\).*/\1/p' | awk '{s+=$1}END{print s+0}'; }
kerr(){ d "sudo dmesg --level=err,crit,alert,emerg | grep -vc 'qman-channel-id\|fsl-fman-port'"; }
bpool(){ d "sudo ethtool -S $PORT" | awk -F: '/bpool \[TOTAL\]/{gsub(/ /,"",$2); print $2}'; }
bootid(){ d "cat /proc/sys/kernel/random/boot_id"; }
NS=${RIG_NS:+sudo ip netns exec $RIG_NS}; VPP=${VPP:-0}; FLOWTABLE=${FLOWTABLE:-}
g2(){ ssh -n -o LogLevel=ERROR -o BatchMode=yes -o ConnectTimeout=10 -i "$GKEY" "$GEN2" "$@"; }
sink(){ [ -z "${GEN2:-}" ] || g2 "sudo pkill -f '^iperf3 -s -p $IPERF_PORT -D'${1:+; $NS iperf3 -s -p $IPERF_PORT -D}"; }
traffic(){ g "sudo pkill -f '^iperf3 -c $GEN2_IP -p $IPERF_PORT' ; nohup $NS iperf3 -c $GEN2_IP -p $IPERF_PORT -t 86400 -b $RATE -i 60 > /tmp/dp-iperf.txt 2>&1 &"; }
# The exit status of a vbash script does not show a refused commit; its output does.
leg(){ d "vbash /tmp/dp-$1.sh > /tmp/dp-$1.log 2>&1; grep -q 'Commit failed' /tmp/dp-$1.log && echo 1 || echo 0"; }
mkleg(){ local n=$1 l; shift; { echo 'source /opt/vyatta/etc/functions/script-template'; echo configure; for l in "$@"; do echo "$l"; done; echo commit; echo 'exit discard'; } | ssh -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -i "$KEY" "$DUT" "cat > /tmp/dp-$n.sh"; }
for m in s1s0:delete s0s1:set; do
  a=${m#*:}; mkleg "${m%%:*}" "$a interfaces ethernet $PORT offload ipv4" "$a interfaces ethernet $PORT offload ipv6" ${FLOWTABLE:+"$a firewall flowtable $FLOWTABLE interface $PORT"}
done
mkleg s0s2 "set vpp settings allow-unsupported-nics" "set vpp settings interface $PORT" "set vpp settings poll-sleep-usec 100" "set vpp settings resource-allocation cpu-cores 1" "set vpp settings resource-allocation memory main-heap-size 256M"
mkleg s2s0 "delete vpp"
fail=0; K0=$(kerr); S1=$(muram); B0=$(bootid)
[ -n "$B0" ] && [ -n "$S1" ] || { echo "FAIL cannot read the DUT"; exit 1; }
sink start || { echo "FAIL cannot start the iperf3 sink on $GEN2"; exit 1; }
traffic; sleep 5
[ "$(leg s1s0)" = 0 ] || { echo "FAIL initial disengage"; exit 1; }
sleep 3; S0=$(muram); d "sudo pcd-snapshot capture -o /var/tmp/dp-s0.json >/dev/null" || { echo "FAIL snapshot"; exit 1; }
echo "baseline muram S1=$S1 S0=$S0" | tee "$OUT/summary.txt"
for c in $(seq 1 "$CYCLES"); do
  v=""
  [ "$(leg s0s1)" = 0 ] || v+=" commit-s1"
  sleep 3; m=$(muram); [ "$m" = "$S1" ] || v+=" muram-s1=$m"
  # A route change replaces the records and restarts their counters, so a falling sum is sampled again.
  a=$(hits); sleep 2; b=$(hits); [ "$b" -ge "$a" ] || { a=$(hits); sleep 2; b=$(hits); }
  [ "$b" -gt "$a" ] || v+=" no-hw-hits"
  [ "$(leg s1s0)" = 0 ] || v+=" commit-s0"
  sleep 3; m=$(muram); [ "$m" = "$S0" ] || v+=" muram-s0=$m"
  d "sudo pcd-snapshot diff /var/tmp/dp-s0.json" > "$OUT/diff-$c.txt" 2>&1 || v+=" pcd-drift"
  s2=""
  if [ "$VPP" = 1 ]; then
    [ "$(leg s0s2)" = 0 ] || v+=" commit-s2"
    sleep 3; [ "$(d systemctl is-active vpp)" = active ] || v+=" vpp-inactive"
    p=$(g "$NS ping -c 10 -i 0.2 -q $GEN2_IP" | sed -n 's/.* \([0-9]*\) received.*/\1/p'); [ "${p:-0}" -gt 0 ] || v+=" s2-no-ping"
    [ "$(leg s2s0)" = 0 ] || v+=" commit-s2s0"
    sleep 3; m=$(muram); [ "$m" = "$S0" ] || v+=" muram-s2s0=$m"
    d "sudo pcd-snapshot diff /var/tmp/dp-s0.json" > "$OUT/diff-$c-s2.txt" 2>&1 && rm -f "$OUT/diff-$c-s2.txt" || v+=" pcd-drift-s2"
    # TCP backs off for up to a minute across the port resets; a fresh stream keeps the next legs loaded.
    traffic
    s2=" s2ping=${p:-0}/10 memavail=$(d "awk '/MemAvailable/{print \$2}' /proc/meminfo")kB"
  fi
  bp=$(bpool)
  b1=$(bootid); [ "$b1" = "$B0" ] || v+=" rebooted-or-unreachable"
  if [ -z "$v" ]; then r=PASS; rm -f "$OUT/diff-$c.txt"; else r="FAIL$v"; fail=$((fail + 1)); fi
  echo "cycle $c/$CYCLES: $r hits+$((b - a))/2s bpool=$bp$s2" | tee -a "$OUT/summary.txt"
  [ "$b1" = "$B0" ] || break
done
[ "$(leg s0s1)" = 0 ] || { echo "FAIL final re-engage"; fail=$((fail + 1)); }
g "sudo pkill -f '^iperf3 -c $GEN2_IP -p $IPERF_PORT'; sleep 1; tail -4 /tmp/dp-iperf.txt" | tee -a "$OUT/summary.txt"
sink
k=$(kerr); [ "$k" = "$K0" ] || { echo "FAIL kernel error lines $K0 -> $k"; fail=$((fail + 1)); }
d "sudo fdo-check 2>&1 | tail -2" | tee -a "$OUT/summary.txt"
echo "RESULT dataplane-cycle $PORT cycles=$CYCLES failures=$fail log=$OUT" | tee -a "$OUT/summary.txt"
[ "$fail" -eq 0 ]
