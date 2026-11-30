#!/usr/bin/env bash
# testrig-serdes-cdr-soak.sh — LS1046A Lynx 10G SerDes SGMII CDR-lock uptime soak (issue #53).
#
# Runs independently on dell2 (or any host with SSH access to ASK2_DUT).
# Periodically polls /sys/devices/platform/soc/1e{a,b}0000.serdes/status,
# interface states, and kernel errors for DURATION seconds (default: 43200 = 12 h;
# DURATION=0 runs continuously until SIGTERM/SIGINT).
#
# Usage:
#   DURATION=43200 INTERVAL=60 bin/testrig-serdes-cdr-soak.sh
# Env:
#   ASK2_DUT, RIG_KEY, RIG_OUT (from bin/testrig-env.sh)
#   DURATION  seconds to run (default 43200; 0 = run until stopped)
#   INTERVAL  poll interval in seconds (default 60)
#   OUT_CSV   optional CSV output path
#
# Exit: 0 PASS (0 unrecovered CDR failures, 0 SSH outages > 3 consecutive polls, 0 kernel errors)
#       1 FAIL, 2 setup error
set -u

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/testrig-env.sh"
rig_require ASK2_DUT

DURATION=${DURATION:-43200}
INTERVAL=${INTERVAL:-60}
[[ $DURATION =~ ^[0-9]+$ ]] || { echo "ABORT: DURATION must be >= 0" >&2; exit 2; }
[[ $INTERVAL =~ ^[1-9][0-9]*$ ]] || { echo "ABORT: INTERVAL must be >= 1" >&2; exit 2; }

OUT_CSV=${OUT_CSV:-${RIG_OUT}/serdes-cdr-soak-$(date +%Y%m%d-%H%M%S).csv}
mkdir -p "$(dirname "$OUT_CSV")" || exit 2

SSHO="-o BatchMode=yes -o ConnectTimeout=8"
dut(){ ssh -n $SSHO $RIG_SSHK "$ASK2_DUT" "$1"; }

SD1=/sys/devices/platform/soc/1ea0000.serdes/status
SD2=/sys/devices/platform/soc/1eb0000.serdes/status
ERR_RE='BUG:|Oops|Call trace|Kernel panic|serdes.*did not relock'

# Preflight: confirm driver is bound on both SerDes blocks
boot_id=$(dut 'cat /proc/sys/kernel/random/boot_id') || { echo "ABORT: cannot reach $ASK2_DUT" >&2; exit 2; }
kver=$(dut 'uname -r') || exit 2
dut "test -r $SD1 && test -r $SD2" || { echo "ABORT: $SD1 or $SD2 missing on $ASK2_DUT (driver not loaded?)" >&2; exit 2; }

echo "serdes-cdr-soak: dut=$ASK2_DUT kernel=$kver boot_id=$boot_id duration=${DURATION}s interval=${INTERVAL}s"
echo "csv: $OUT_CSV"
echo "ts,elapsed_s,boot_id,sd,lane,mon,sgmii,gcr0,recr1,tcsr3,cdr_lck,resets,ok,fail,glitches,backoff" > "$OUT_CSV"

start_ts=$(date +%s)
fails=0
ssh_miss=0
max_ssh_miss=0
total_resets=0
total_ok=0
total_fail=0
stop_requested=0
trap 'stop_requested=1' INT TERM

sample_once() {
  local now elapsed cur_boot raw line sd lane mon sgmii gcr0 recr1 tcsr3 lck rst ok fl gl bo
  now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  elapsed=$(( $(date +%s) - start_ts ))

  raw=$(dut "printf 'BOOT %s\n' \"\$(cat /proc/sys/kernel/random/boot_id)\"; sed 's/^/SD1 /' $SD1; sed 's/^/SD2 /' $SD2")
  if [ $? -ne 0 ] || [ -z "$raw" ]; then
    ssh_miss=$((ssh_miss + 1))
    [ "$ssh_miss" -gt "$max_ssh_miss" ] && max_ssh_miss=$ssh_miss
    echo "[$now +${elapsed}s] WARN: SSH poll failed (consecutive=$ssh_miss)"
    if [ "$ssh_miss" -ge 3 ]; then
      echo "[$now +${elapsed}s] FAIL: DUT unreachable for $ssh_miss consecutive polls"
      fails=$((fails + 1))
    fi
    return 0
  fi
  ssh_miss=0

  cur_boot=$(printf '%s\n' "$raw" | awk '$1=="BOOT"{print $2; exit}')
  if [ -n "$cur_boot" ] && [ "$cur_boot" != "$boot_id" ]; then
    echo "[$now +${elapsed}s] NOTE: DUT reboot detected ($boot_id -> $cur_boot)"
    boot_id=$cur_boot
  fi

  local sample_resets=0 sample_ok=0 sample_fail=0 sample_unlocked=0
  while IFS= read -r line; do
    case "$line" in
      SD1\ lane*|SD2\ lane*)
        sd=${line%% *}
        lane=$(printf '%s\n' "$line" | awk '{gsub(/:/,"",$3); print $3}')
        mon=$(printf '%s\n' "$line" | sed -n 's/.*mon=\([0-9]*\).*/\1/p')
        sgmii=$(printf '%s\n' "$line" | sed -n 's/.*sgmii=\([0-9]*\).*/\1/p')
        gcr0=$(printf '%s\n' "$line" | sed -n 's/.*gcr0=\([^ ]*\).*/\1/p')
        recr1=$(printf '%s\n' "$line" | sed -n 's/.*recr1=\([^ ]*\).*/\1/p')
        tcsr3=$(printf '%s\n' "$line" | sed -n 's/.*tcsr3=\([^ ]*\).*/\1/p')
        lck=$(printf '%s\n' "$line" | sed -n 's/.*cdr_lck=\([0-9]*\).*/\1/p')
        rst=$(printf '%s\n' "$line" | sed -n 's/.*resets=\([0-9]*\).*/\1/p')
        ok=$(printf '%s\n' "$line" | sed -n 's/.*ok=\([0-9]*\).*/\1/p')
        fl=$(printf '%s\n' "$line" | sed -n 's/.*fail=\([0-9]*\).*/\1/p')
        gl=$(printf '%s\n' "$line" | sed -n 's/.*glitches=\([0-9]*\).*/\1/p')
        bo=$(printf '%s\n' "$line" | sed -n 's/.*backoff=\([0-9]*\).*/\1/p')
        echo "$now,$elapsed,$boot_id,$sd,$lane,$mon,$sgmii,$gcr0,$recr1,$tcsr3,$lck,$rst,$ok,$fl,$gl,$bo" >> "$OUT_CSV"
        if [ "$mon" = 1 ]; then
          sample_resets=$((sample_resets + rst))
          sample_ok=$((sample_ok + ok))
          sample_fail=$((sample_fail + fl))
          if [ "$lck" != 1 ]; then
            sample_unlocked=$((sample_unlocked + 1))
            echo "[$now +${elapsed}s] WARN: $sd lane $lane UNLOCKED (gcr0=$gcr0 recr1=$recr1 tcsr3=$tcsr3 backoff=$bo)"
          fi
        fi
        ;;
    esac
  done <<< "$raw"

  if [ "$sample_resets" -gt "$total_resets" ]; then
    echo "[$now +${elapsed}s] RECOVERY_EVENT: resets $total_resets -> $sample_resets (ok=$sample_ok fail=$sample_fail)"
    dut 'sudo dmesg | grep -i lynx-10g-cdr | tail -n 10' | sed 's/^/  dmesg: /'
  fi
  if [ "$sample_fail" -gt "$total_fail" ]; then
    echo "[$now +${elapsed}s] FAIL: unrecovered CDR relock failure count rose ($total_fail -> $sample_fail)"
    fails=$((fails + 1))
  fi
  total_resets=$sample_resets
  total_ok=$sample_ok
  total_fail=$sample_fail

  echo "[$now +${elapsed}s] OK: mon_unlocked=$sample_unlocked resets=$total_resets ok=$total_ok fail=$total_fail"
}

while [ "$stop_requested" = 0 ]; do
  sample_once
  elapsed=$(( $(date +%s) - start_ts ))
  if [ "$DURATION" -gt 0 ] && [ "$elapsed" -ge "$DURATION" ]; then
    break
  fi
  rem=$INTERVAL
  if [ "$DURATION" -gt 0 ] && [ $((DURATION - elapsed)) -lt "$rem" ]; then
    rem=$((DURATION - elapsed))
  fi
  [ "$rem" -gt 0 ] && sleep "$rem" &
  wait $! 2>/dev/null || true
done

# Final kernel error check
kerrs=$(dut "sudo dmesg | grep -cE '$ERR_RE' || true")
echo "=== serdes-cdr-soak summary: elapsed=$(( $(date +%s) - start_ts ))s resets=$total_resets ok=$total_ok fail=$total_fail max_ssh_miss=$max_ssh_miss kerrs=${kerrs:-?} fails=$fails ==="
if [ "${kerrs:-0}" -gt 0 ]; then
  dut "sudo dmesg | grep -E '$ERR_RE' | tail -n 20"
  fails=$((fails + 1))
fi
[ "$fails" -eq 0 ]
