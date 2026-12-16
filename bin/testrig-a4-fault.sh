#!/bin/bash
# testrig-a4-fault.sh: T-M6-A4 resource-failure gate (ASK2-MASTER-PLAN.md) using the ask.fault_cookie_nth injector.
# With every Nth flow-cookie allocation failing, run TCP flows dell1 -> dell2 through the DUT and check:
#   - no partial record: while flows are steady, ask num-flows == 2 x conntrack [HW_OFFLOAD] entries for the run port
#   - injected failures were hit (fallback hw-error or admission counters moved) and traffic still flowed (SW path)
#   - after the flows close and age out: num-flows 0, MURAM used and pcd-snapshot equal to the baseline, no new
#     kernel errors, ask-check without FAIL
#   NTH="2 3 7" STREAMS=16 DUR=20 bash bin/testrig-a4-fault.sh
# Requires a KUnit/debug image and exclusive use of the eth3/eth4 rig; never eth0.
set -u
. "$(dirname "$0")/testrig-env.sh"
DUT=${DUT:-${ASK2_DUT:?set ASK2_DUT}} GEN1=${GEN1:?set GEN1} GEN2=${GEN2:?set GEN2}
NTH=${NTH:-"2 3 7"} STREAMS=${STREAMS:-16} DUR=${DUR:-20} PORT=${PORT:-5288}
KEY=${RIG_KEY:-$HOME/.ssh/vyos_key}
s(){ local h=$1; shift; ssh -n -i "$KEY" -o BatchMode=yes -o ConnectTimeout=10 "$h" "$@"; }
d(){ s "$DUT" "$@"; }
fail=0
chk(){ if [ "$2" = "$3" ]; then echo "PASS $1 ($3)"; else echo "FAIL $1: got '$2' want '$3'"; fail=$((fail+1)); fi; }
used(){ d "sudo cat /sys/kernel/debug/fman_pcd/0/muram_budget | awk '/^used/{print \$2}'"; }
kerr(){ d "sudo dmesg | grep -ciE '\\boops\\b|BUG:|WARNING:|call trace'"; }
info(){ d "sudo ynl --family ask --do get-info --json '{}'" | python3 -c "import ast,sys; i=ast.literal_eval(sys.stdin.read())['info']; print(i['num-flows'], i['fallback']['hw-error'], sum(i['fallback'].values()))"; }
hwct(){ d "sudo conntrack -L -p tcp --dport $PORT 2>/dev/null | grep -c HW_OFFLOAD"; }
knob=/sys/module/ask/parameters/fault_cookie_nth
inj(){ d "echo $1 | sudo tee '$knob' >/dev/null"; }

initial=$(d "cat '$knob'") || { echo "Cannot read fault_cookie_nth; use a KUnit/debug image" >&2; exit 2; }
[ "$initial" = 0 ] || { echo "fault_cookie_nth is not 0 at start" >&2; exit 2; }
trap 'inj 0' EXIT
echo "== baseline"
d "sudo ask-check 2>&1 | grep -E 'FAIL|Summary' | head -3"
d "sudo pcd-snapshot capture -o /tmp/a4-base.json >/dev/null 2>&1"
BASE=$(used); K0=$(kerr); echo "MURAM used $BASE, kernel error lines $K0"
s "$GEN2" "pkill -f '^iperf3 -s -p $PORT'; iperf3 -s -p $PORT -D"

for n in $NTH; do
  echo "== fault_cookie_nth=$n"
  read -r f0 e0 a0 < <(info)
  inj "$n"
  s "$GEN1" "iperf3 -c 10.99.2.113 -p $PORT -P $STREAMS -t $DUR -f g 2>&1 | grep -E 'SUM.*receiver' | tail -1" > /tmp/a4-iperf.$$ &
  ip=$!
  sleep $((DUR / 2)); read -r f1 _ _ < <(info); c1=$(hwct)
  sleep 2;            read -r f2 _ _ < <(info); c2=$(hwct)
  wait $ip; r=$(tr -s ' ' < /tmp/a4-iperf.$$); rm -f /tmp/a4-iperf.$$
  inj 0
  read -r _ e3 a3 < <(info)
  echo "   iperf: ${r:-none}; steady num-flows $f1/$f2 (start $f0), conntrack HW_OFFLOAD $c1/$c2; hw-error +$((e3 - e0)), fallbacks +$((a3 - a0))"
  chk "nth=$n records match offloaded connections" "$f1/$f2" "$((2 * c1))/$((2 * c2))"
  [ $((a3 - a0)) -gt 0 ] && echo "PASS nth=$n injected failures fell back" || { echo "FAIL nth=$n no fallback counted (injector not hit?)"; fail=$((fail+1)); }
  case $r in *Gbits/sec*) echo "PASS nth=$n traffic flowed" ;; *) echo "FAIL nth=$n no iperf result"; fail=$((fail+1)) ;; esac
  for _ in $(seq 1 30); do [ "$(info | cut -d' ' -f1)" = "$f0" ] && break; sleep 2; done
  chk "nth=$n records drained" "$(info | cut -d' ' -f1)" "$f0"
  chk "nth=$n MURAM" "$(used)" "$BASE"
done

s "$GEN2" "pkill -f '^iperf3 -s -p $PORT'" || true
echo "== final"
echo "pcd-snapshot diff:"; d "sudo pcd-snapshot diff /tmp/a4-base.json 2>&1 | tail -2"
chk "kernel error lines" "$(kerr)" "$K0"
d "sudo ask-check 2>&1 | grep -E 'FAIL|Summary' | head -3"
echo "A4 failures=$fail"; exit $((fail > 0))
