#!/usr/bin/env bash
# testrig-reboot-links.sh: T-OA-D1 reboot-cycle link gate (SGMII #53).
# CYCLES times: reboot the DUT (MODE=warm: `sudo reboot`; MODE=cold: run $POWER_CYCLE, a command that
# cuts and restores board power), wait for a new boot_id, wait SETTLE s, then record per-port operstate,
# speed and carrier_changes, the SerDes lane status (resets, link_resets) and kernel errors.
# A cycle fails when any port in PORTS is not up. Stops at the first unreachable boot.
#   DUT=vyos@<dut> MODE=warm CYCLES=20 bin/testrig-reboot-links.sh
#   DUT=vyos@<dut> MODE=cold CYCLES=20 POWER_CYCLE='ssh <relay> curl ...off; sleep 10; ...on' bin/testrig-reboot-links.sh
# RESUME=1 with an existing OUT continues after the last recorded cycle (an interrupted cycle reruns).
# PRE_REBOOT is a command run before every reboot; it may block, for example until a peer test ends.
# Bench values (DUT, plug commands) live in .agents/local.md; never edit this file while it runs.
set -uo pipefail
: "${DUT:?set DUT=user@host}"
MODE=${MODE:-warm}; CYCLES=${CYCLES:-20}; PORTS=${PORTS:-"eth0 eth3 eth4"}; SETTLE=${SETTLE:-60}
KEY=${SSH_KEY:-$HOME/.ssh/vyos_key}; OUT=${OUT:-./reboot-links-$MODE-$(date -u +%Y%m%d-%H%M)}
case $MODE in
  warm) ;;
  cold) : "${POWER_CYCLE:?set POWER_CYCLE for MODE=cold}" ;;
  *) echo "MODE must be warm or cold" >&2; exit 2 ;;
esac
mkdir -p "$OUT"
S=(ssh -n -o BatchMode=yes -o ConnectTimeout=8 -o IdentitiesOnly=yes -i "$KEY" "$DUT")
PROBE="for p in $PORTS; do echo \"port \$p \$(cat /sys/class/net/\$p/operstate) \$(cat /sys/class/net/\$p/speed 2>/dev/null) \$(cat /sys/class/net/\$p/carrier_changes)\"; done
for s in /sys/bus/platform/devices/*.serdes/status; do sed \"s|^|\$s |\" \$s; done
echo uptime \$(cut -d' ' -f1 /proc/uptime)
sudo dmesg --level=err,crit,alert,emerg | sed 's/^/kerr /'"
pass=0; fail=0; first=1
if [ "${RESUME:-0}" = 1 ] && [ -s "$OUT/summary.txt" ]; then
  r=$(grep '^RESULT ' "$OUT/summary.txt" | tail -1)
  if [ -n "$r" ]; then echo "$r"; [[ $r == *" pass=$CYCLES fail=0 "* ]]; exit; fi
  pass=$(grep -c "^cycle [0-9]*/$CYCLES $MODE: PASS" "$OUT/summary.txt")
  fail=$(grep -c "^cycle [0-9]*/$CYCLES $MODE: FAIL" "$OUT/summary.txt")
  first=$((pass + fail + 1)); echo "resume at cycle $first/$CYCLES (pass=$pass fail=$fail)"
fi
for c in $(seq "$first" "$CYCLES"); do
  old=$("${S[@]}" cat /proc/sys/kernel/random/boot_id 2>/dev/null) || { echo "cycle $c: DUT unreachable before reboot"; break; }
  [ -z "${PRE_REBOOT:-}" ] || bash -c "$PRE_REBOOT"
  if [ "$MODE" = cold ]; then bash -c "$POWER_CYCLE" >/dev/null 2>&1; else "${S[@]}" 'sudo reboot' >/dev/null 2>&1; fi
  new=""
  for _ in $(seq 1 60); do
    sleep 10
    b=$("${S[@]}" cat /proc/sys/kernel/random/boot_id 2>/dev/null) || continue
    [ -n "$b" ] && [ "$b" != "$old" ] && { new=$b; break; }
  done
  if [ -z "$new" ]; then echo "cycle $c: no new boot within 600 s"; fail=$((fail + 1)); break; fi
  sleep "$SETTLE"
  "${S[@]}" "$PROBE" > "$OUT/cycle-$c.txt" 2>&1
  down=$(awk '$1 == "port" && $3 != "up" {printf "%s ", $2}' "$OUT/cycle-$c.txt")
  lr=$(grep -o 'link_resets=[1-9][0-9]*' "$OUT/cycle-$c.txt" | tr '\n' ' ')
  ke=$(grep -c '^kerr ' "$OUT/cycle-$c.txt")
  if [ -z "$down" ]; then pass=$((pass + 1)); v=PASS; else fail=$((fail + 1)); v="FAIL down: $down"; fi
  echo "cycle $c/$CYCLES $MODE: $v link_resets: ${lr:-none} kernel_err_lines: $ke" | tee -a "$OUT/summary.txt"
done
echo "RESULT mode=$MODE pass=$pass fail=$fail of $CYCLES ports=[$PORTS] log=$OUT" | tee -a "$OUT/summary.txt"
[ "$fail" -eq 0 ] && [ "$pass" -eq "$CYCLES" ]
