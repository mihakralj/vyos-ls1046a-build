#!/usr/bin/env bash
# qual-gate.sh RUN_DIR: run one release-qualification gate on the rig runner, under a transient
# systemd user unit started by bin/qual-runner.sh, so the gate outlives the controller that launched it.
# RUN_DIR/env holds GATE, DUT and the gate settings (KEY=value lines written by qual-runner.sh).
# Results: RUN_DIR/state (KEY=value: STATUS RUNNING|PASS|FAIL, RC, ATTEMPT, RESULT ...), RUN_DIR/log,
# and the gate's own evidence in RUN_DIR/out. A rerun of the same RUN_DIR is a resume: D1 continues
# after its last recorded cycle; D3 first restores S1 on PORT and VPP off; other gates start over and
# keep the previous attempt as out.aN.
# Gates (DUT=user@host; RIG_NS for a DUT behind the generator namespace):
#   fdo-check                     sudo fdo-check, 0 FAIL
#   offload-quick                 bin/testrig-offload-quick.sh, 20 cells verdict HW
#   d1-warm, d1-cold              bin/testrig-reboot-links.sh MODE=warm|cold (cold: HUBITAT_DEV)
#   d3, d3-vpp                    bin/testrig-dataplane-cycle.sh (GEN1 GEN2_IP; d3-vpp sets VPP=1)
#   d5                            bin/testrig-mixed-soak.sh (DURATION, REBOOT)
#   power-cycle                   one atomic Hubitat OFF -> ON of HUBITAT_DEV
# PEER=user@host makes every reboot wait while the peer DUT's A5 runs a file that uses the cabled test links,
# then sets a hold on the peer (HOLD_SEC, default 900 s) so no such file starts until the hold ends.
#   qual-gate.sh peer-guard       that wait and hold, on its own (used as PRE_REBOOT)
#   qual-gate.sh peer-release     end the hold once the rebooted DUT is up (A5 still waits for carrier)
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ARG=${1:?usage: qual-gate.sh RUN_DIR | peer-guard | peer-release}
# shellcheck source=/dev/null
. "$HERE/testrig-env.sh"
KEY=${RIG_KEY:-$HOME/.ssh/vyos_key}
sshd(){ local t=$1; shift; ssh -n -o LogLevel=ERROR -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -i "$KEY" "$t" "$@"; }

# Runs on the peer under the lock bin/testrig-smoketest.sh takes. Prints the running linked file, or sets the
# hold and prints 0. "release" turns the hold into an expired one, so A5 still waits for carrier.
# shellcheck disable=SC2016
LINK_SH='f=/tmp/a5-link; touch $f.lock; exec 9<$f.lock; flock 9
if [ "$1" = release ]; then [ ! -e $f.hold ] || date +%s > $f.hold; echo 0; exit 0; fi
if read -r p t 2>/dev/null < $f.current && kill -0 "$p" 2>/dev/null; then echo "$t"; exit 0; fi
echo $(( $(date +%s) + $1 )) > $f.hold; echo 0'
link_hold(){ sshd "$PEER" "bash -c '$LINK_SH' _ $1"; }

# An unreachable peer may be mid interface test with eth0 down, so wait for it too (up to 30 min).
peer_guard(){
  [ -n "${PEER:-}" ] || return 0
  local n=0 c
  while :; do
    c=$(link_hold "${HOLD_SEC:-900}")
    [ "$c" = 0 ] && return 0
    [ -z "$c" ] && [ "$n" -ge 60 ] && { echo "peer-guard: $PEER unreachable for 30 min, continuing"; return 0; }
    [ "$n" = 0 ] && echo "peer-guard: waiting for $PEER (${c:-unreachable}) $(date -u +%FT%TZ)"
    n=$((n + 1)); sleep 30
  done
}
[ "$ARG" = peer-guard ] && { peer_guard; exit 0; }
[ "$ARG" = peer-release ] && { [ -z "${PEER:-}" ] || link_hold release >/dev/null; exit 0; }

RUN=$(cd "$ARG" && pwd) || exit 2
set -a
# shellcheck source=/dev/null
. "$RUN/env"
set +a
: "${GATE:?GATE missing in $RUN/env}"
prev=$(sed -n 's/^ATTEMPT=//p' "$RUN/state" 2>/dev/null)
ATTEMPT=$(( ${prev:-0} + 1 )); STARTED=$(date -u +%FT%TZ)
state(){
  { echo "GATE=$GATE"; echo "DUT=${DUT:-}"; echo "SHA=${SHA:-}"; echo "HOST=$(hostname)"
    echo "ATTEMPT=$ATTEMPT"; echo "STARTED=$STARTED"; echo "STATUS=$1"
    if [ $# -ge 3 ]; then echo "RC=$2"; echo "FINISHED=$(date -u +%FT%TZ)"; echo "RESULT=$3"; fi
  } > "$RUN/state.tmp" && mv "$RUN/state.tmp" "$RUN/state"
}
state RUNNING
LOG0=$(stat -c %s "$RUN/log" 2>/dev/null || echo 0)
exec >> "$RUN/log" 2>&1
echo "=== $STARTED attempt $ATTEMPT gate=$GATE dut=${DUT:-} sha=${SHA:-} host=$(hostname)"

fresh_out(){ [ -e "$RUN/out" ] && mv "$RUN/out" "$RUN/out.a$((ATTEMPT - 1))"; mkdir -p "$RUN/out"; }
restore_s1(){
  local p=${PORT:-eth3}
  echo "restore: VPP off, offload ipv4/ipv6 on $p"
  { echo 'source /opt/vyatta/etc/functions/script-template'; echo configure
    echo 'delete vpp'; echo "set interfaces ethernet $p offload ipv4"; echo "set interfaces ethernet $p offload ipv6"
    echo commit; echo 'exit discard'; } \
    | ssh -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -i "$KEY" "$DUT" \
      'cat > /tmp/qual-restore-s1.sh; vbash /tmp/qual-restore-s1.sh 2>&1 | tail -5'
}
export SSH_KEY=$KEY PRE_REBOOT="$HERE/qual-gate.sh peer-guard"
[ -n "${DUT:-}" ] && export FDO_DUT=$DUT ASK2_DUT=$DUT
# A stopped D3 must not leave day-long generator traffic running or the port out of S1.
on_term(){
  echo "=== $(date -u +%FT%TZ) stopped"
  case $GATE in d3|d3-vpp)
    ssh -n -o BatchMode=yes -o ConnectTimeout=10 -i "${GEN_KEY:-$HOME/.ssh/admin_key}" "$GEN1" \
      "sudo pkill -f '^iperf3 -c ${GEN2_IP:-none} -p ${IPERF_PORT:-5278}'"
    restore_s1 ;;
  esac
  exit 143
}
trap on_term TERM INT
rc=0
case $GATE in
  fdo-check)
    fresh_out
    sshd "$DUT" "sudo fdo-check" > "$RUN/out/fdo-check.txt" 2>&1
    tail -3 "$RUN/out/fdo-check.txt"
    s=$(grep -E '^ *[0-9]+/ *[0-9]+ OK' "$RUN/out/fdo-check.txt" | tail -1 | tr -s ' ')
    grep -qE '^ *[0-9]+/ *[0-9]+ OK .* 0 FAIL' "$RUN/out/fdo-check.txt" || rc=1
    echo "RESULT fdo-check ${s# }" ;;
  offload-quick)
    fresh_out
    OUT="$RUN/out/offload-quick.csv" OUTDIR="$RUN/out" "$HERE/testrig-offload-quick.sh" ${CELLS:-} \
      | tee "$RUN/out/offload-quick.txt" || rc=$?
    hw=$(awk '$2 ~ /^[0-9.]+$/ && NF >= 9 && $NF == "HW"' "$RUN/out/offload-quick.txt" | wc -l)
    all=$(awk '$2 ~ /^[0-9.]+$/ && NF >= 9' "$RUN/out/offload-quick.txt" | wc -l)
    if [ "$all" -eq 0 ] || [ "$hw" != "$all" ]; then [ "$rc" -ne 0 ] || rc=1; fi
    echo "RESULT offload-quick hw=$hw/$all rc=$rc" ;;
  d1-warm|d1-cold)
    mode=${GATE#d1-}; mkdir -p "$RUN/out"
    if [ "$mode" = cold ]; then
      : "${HUBITAT_DEV:?set HUBITAT_DEV for d1-cold}"
      export POWER_CYCLE="$HERE/hubitat-power-cycle.sh $HUBITAT_DEV ${OFF_SECONDS:-8}"
    fi
    MODE=$mode CYCLES=${CYCLES:-20} OUT="$RUN/out" RESUME=$([ "$ATTEMPT" -gt 1 ] && echo 1 || echo 0) \
      "$HERE/testrig-reboot-links.sh" || rc=$? ;;
  d3|d3-vpp)
    [ "$ATTEMPT" -gt 1 ] && restore_s1
    fresh_out
    VPP=$([ "$GATE" = d3-vpp ] && echo 1 || echo "${VPP:-0}") OUT="$RUN/out" \
      "$HERE/testrig-dataplane-cycle.sh" || rc=$? ;;
  d5)
    fresh_out
    DURATION=${DURATION:-9000} REBOOT=${REBOOT:-1} OUT="$RUN/out" XDG_STATE_HOME="$RUN/xdg" \
      "$HERE/testrig-mixed-soak.sh" || rc=$? ;;
  power-cycle)
    : "${HUBITAT_DEV:?set HUBITAT_DEV}"
    peer_guard
    "$HERE/hubitat-power-cycle.sh" "$HUBITAT_DEV" "${OFF_SECONDS:-8}" || rc=$?
    echo "RESULT power-cycle device=$HUBITAT_DEV rc=$rc" ;;
  *) echo "unknown gate: $GATE"; rc=2 ;;
esac
result=$(tail -c +$((LOG0 + 1)) "$RUN/log" | grep '^RESULT ' | tail -1)
[ "$rc" -eq 0 ] && [ -n "$result" ] && s=PASS || s=FAIL
[ "$rc" -eq 0 ] && [ -z "$result" ] && rc=3
state "$s" "$rc" "$result"
echo "=== $(date -u +%FT%TZ) $s rc=$rc"
exit "$rc"
