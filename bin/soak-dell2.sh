#!/usr/bin/env bash
# soak-dell2.sh — Sync and run DUT soak tests 100% independently on dell2 + dell1.
#
# Designed so the Azure build VM can deallocate immediately after launching a
# soak: scripts are synced to dell2:~/testrig/ and executed detached on dell2
# via `systemd-run --user` (with `Linger=yes`, falling back to `setsid nohup`),
# writing logs and status files to dell2:~/soak/.
#
# Can be invoked EITHER from the build host (pushes scripts & controls dell2
# over SSH) OR directly on dell2 itself.
#
# Usage:
#   bin/soak-dell2.sh sync                          sync all testrig scripts to dell2:~/testrig/
#   bin/soak-dell2.sh check                         verify dell2 -> dell1 & dell2 -> DUT1 preflight
#   bin/soak-dell2.sh list                          list available named soak profiles
#   bin/soak-dell2.sh start <profile> [K=V ...]     sync + start detached soak on dell2
#   bin/soak-dell2.sh status [tag]                  show active & recent soak jobs on dell2
#   bin/soak-dell2.sh logs <tag> [lines]            tail soak log from dell2
#   bin/soak-dell2.sh stop <tag>                    send SIGTERM to a running soak on dell2
#
# Profiles:
#   serdes-cdr      LS1046A SGMII CDR-lock uptime soak (default DURATION=43200 INTERVAL=60)
#   wgfp-soak       WireGuard fast-path soak (default DUR=3600; requires WG setup or SETUP=1)
#   wgfp-overload   WireGuard fast-path sink tail-drop overload gate
#   pppoe-churn     PPPoE session-lifecycle churn (default CYCLES=10000 MODE=mix)
#   pppoe-fragpool  PPPoE fragment-pool exhaustion gate
#   pppoe-soak      PPPoE mixed-size 30-min soak (default DURATION=1800)
#   bridge-b7b      Bridge access<->trunk VLAN pop/push gate
#   bridge-soak     Bridge L2 learned-MAC churn soak (default CYCLES=100)
#   combo-soak      Combo matrix (default: matrix 3 30 8)
#   port-loop       Per-port engage/disengage churn loop (default PORT=eth3 CYCLES=100)
#
# Env:
#   DELL2_HOST   SSH target for dell2 (default: admin@192.168.1.113)
#   DELL2_KEY    SSH key for dell2    (default: ~/.ssh/admin_key)
#   SOAK_TAG     Override output tag  (default: <profile>-YYYYMMDD-HHMMSS)
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
DELL2_HOST=${DELL2_HOST:-admin@192.168.1.113}
DELL2_KEY=${DELL2_KEY:-$HOME/.ssh/admin_key}

is_local_dell2() {
  [ "$(hostname -s 2>/dev/null || true)" = "dell2" ]
}

d2_ssh() {
  if is_local_dell2; then
    bash -c "$1"
  else
    ssh -i "$DELL2_KEY" -o BatchMode=yes -o ConnectTimeout=8 "$DELL2_HOST" "$1"
  fi
}

cmd_list() {
  cat <<'EOF'
Available soak profiles (all run detached on dell2 with RUN_ON=dell2):
  serdes-cdr      testrig-serdes-cdr-soak.sh         (DURATION=43200 INTERVAL=60)
  wgfp-soak       testrig-wgfp-soak.sh soak          (DUR=3600; optional SETUP=1 to run wg-v4 setup first)
  wgfp-overload   testrig-wgfp-soak.sh overload      (leaves lab records; reboot DUT afterwards)
  pppoe-churn     testrig-pppoe-churn.sh             (CYCLES=10000 MODE=mix)
  pppoe-fragpool  testrig-pppoe-resources.sh         (MODE=fragpool DURATION=60)
  pppoe-soak      testrig-pppoe-resources.sh         (MODE=soak DURATION=1800)
  bridge-b7b      testrig-bridge-b7b.sh              (leaves temp bridge; reboot DUT afterwards)
  bridge-soak     testrig-bridge-soak.sh             (CYCLES=100; reboot DUT afterwards)
  combo-soak      testrig-combo-matrix.sh matrix     (REPS=3 DURATION=30 STREAMS=8)
  port-loop       testrig-port-loop.sh               (PORT=eth3 CYCLES=100)
EOF
}

cmd_sync() {
  if is_local_dell2; then
    echo "Already on dell2; nothing to sync."
    return 0
  fi
  echo "### Syncing testrig scripts to $DELL2_HOST:~/testrig/"
  d2_ssh "mkdir -p ~/testrig ~/testrig/out ~/soak"
  (
    cd "$SCRIPT_DIR"
    tar -cf - \
      testrig-*.sh \
      testrig-*.py \
      testrig_*.py \
      bman-pool-count.py \
      soak-dell2.sh
  ) | ssh -i "$DELL2_KEY" -o BatchMode=yes -o ConnectTimeout=8 "$DELL2_HOST" \
        "tar -xf - -C ~/testrig/ && chmod +x ~/testrig/*.sh ~/testrig/*.py"
  echo "### Sync complete"
}

cmd_check() {
  echo "### Preflight check from dell2 (zero traffic, independent of build host)"
  d2_ssh '
set -euo pipefail
. ~/testrig/testrig-env.sh
echo "host:       $(hostname) (RUN_ON=${RUN_ON:-unset})"
echo "RIG_OUT:    $RIG_OUT"
echo "GEN1:       $GEN1"
echo "GEN2:       $GEN2"
echo "ASK2_DUT:   $ASK2_DUT"
echo "RIG_KEY:    $RIG_KEY"
echo -n "dell2->dell1: "
ssh -o BatchMode=yes -o ConnectTimeout=5 $RIG_SSHK "$GEN1" "hostname"
echo -n "dell2->DUT1:  "
ssh -o BatchMode=yes -o ConnectTimeout=5 $RIG_SSHK "$ASK2_DUT" "printf \"%s (%s)\n\" \"\$(hostname)\" \"\$(uname -r)\""
echo -n "pidfd:        "
python3 -c "import os,signal; fd=os.pidfd_open(os.getpid()); os.close(fd); assert hasattr(signal,\"pidfd_send_signal\"); print(\"ok\")"
echo -n "dell1 pidfd:  "
ssh -o BatchMode=yes -o ConnectTimeout=5 $RIG_SSHK "$GEN1" "python3 -c \"import os,signal; fd=os.pidfd_open(os.getpid()); os.close(fd); assert hasattr(signal,\\\"pidfd_send_signal\\\"); print(\\\"ok\\\")\""
echo -n "bman-pool:    "
ssh -o BatchMode=yes -o ConnectTimeout=5 $RIG_SSHK "$ASK2_DUT" sudo -n python3 - eth3 < ~/testrig/bman-pool-count.py
echo -n "serdes sysfs: "
ssh -o BatchMode=yes -o ConnectTimeout=5 $RIG_SSHK "$ASK2_DUT" "test -r /sys/devices/platform/soc/1ea0000.serdes/status && test -r /sys/devices/platform/soc/1eb0000.serdes/status && echo ok"
echo -n "linger:       "
loginctl show-user "$USER" -p Linger --value
echo "### ALL PREFLIGHT CHECKS PASSED"
'
}

build_profile_cmd() {
  local profile=$1
  case "$profile" in
    serdes-cdr)     echo 'DURATION="${DURATION:-43200}" INTERVAL="${INTERVAL:-60}" ~/testrig/testrig-serdes-cdr-soak.sh' ;;
    wgfp-soak)      echo 'if [ "${SETUP:-0}" = 1 ]; then KEEP=1 RUN_ON=dell2 ~/testrig/testrig-wireguard.sh setup wg-v4; fi; DUR="${DUR:-3600}" RUN_ON=dell2 ~/testrig/testrig-wgfp-soak.sh soak' ;;
    wgfp-overload)  echo 'RUN_ON=dell2 ~/testrig/testrig-wgfp-soak.sh overload' ;;
    pppoe-churn)    echo 'CYCLES="${CYCLES:-10000}" MODE="${MODE:-mix}" RUN_ON=dell2 ~/testrig/testrig-pppoe-churn.sh' ;;
    pppoe-fragpool) echo 'MODE=fragpool DURATION="${DURATION:-60}" RUN_ON=dell2 ~/testrig/testrig-pppoe-resources.sh' ;;
    pppoe-soak)     echo 'MODE=soak DURATION="${DURATION:-1800}" RUN_ON=dell2 ~/testrig/testrig-pppoe-resources.sh' ;;
    bridge-b7b)     echo 'RUN_ON=dell2 ~/testrig/testrig-bridge-b7b.sh' ;;
    bridge-soak)    echo 'CYCLES="${CYCLES:-100}" RUN_ON=dell2 ~/testrig/testrig-bridge-soak.sh' ;;
    combo-soak)     echo 'RUN_ON=dell2 ~/testrig/testrig-combo-matrix.sh matrix "${REPS:-3}" "${DURATION:-30}" "${STREAMS:-8}"' ;;
    port-loop)      echo 'PORT="${PORT:-eth3}" CYCLES="${CYCLES:-100}" ~/testrig/testrig-port-loop.sh' ;;
    *) echo "ERROR: unknown soak profile '$profile' (try: bin/soak-dell2.sh list)" >&2; return 2 ;;
  esac
}

cmd_start() {
  local profile=${1:-}
  [ -n "$profile" ] || { echo "Usage: $0 start <profile> [KEY=VAL ...]" >&2; exit 2; }
  shift
  local body
  body=$(build_profile_cmd "$profile") || exit 2

  # Validate K=V env overrides safely
  local env_exports="export RUN_ON=dell2"
  local kv k v
  for kv in "$@"; do
    [[ $kv =~ ^[A-Z][A-Z0-9_]*=.*$ ]] || { echo "ERROR: invalid override '$kv' (expected KEY=VAL)" >&2; exit 2; }
    k=${kv%%=*}; v=${kv#*=}
    env_exports="$env_exports; export $k=$(printf '%q' "$v")"
  done

  if ! is_local_dell2; then
    cmd_sync
  fi

  local tag=${SOAK_TAG:-"${profile}-$(date -u +%Y%m%d-%H%M%S)"}
  local unit="soak-${tag}"

  echo "### Launching detached soak on dell2: tag=$tag profile=$profile"
  d2_ssh "
set -euo pipefail
mkdir -p ~/soak
WRAP=~/soak/${tag}.run.sh
LOG=~/soak/${tag}.log
STAT=~/soak/${tag}.status
PIDF=~/soak/${tag}.pid
cat > \"\$WRAP\" <<'WRAPEOF'
#!/usr/bin/env bash
set -u
$env_exports
echo \"STATUS=RUNNING started=\$(date -u +%Y-%m-%dT%H:%M:%SZ) host=\$(hostname) pid=\$\$ profile=$profile tag=$tag\" > \"\$HOME/soak/${tag}.status\"
echo \$\$ > \"\$HOME/soak/${tag}.pid\"
rc=0
{
  $body
} || rc=\$?
echo \"STATUS=\$([ \$rc -eq 0 ] && echo PASS || echo FAIL) rc=\$rc finished=\$(date -u +%Y-%m-%dT%H:%M:%SZ) host=\$(hostname) profile=$profile tag=$tag\" > \"\$HOME/soak/${tag}.status\"
exit \$rc
WRAPEOF
chmod +x \"\$WRAP\"
if systemctl --user is-active default.target >/dev/null 2>&1; then
  systemd-run --user --unit=\"$unit\" --collect \
    --property=StandardOutput=append:\$HOME/soak/${tag}.log \
    --property=StandardError=append:\$HOME/soak/${tag}.log \
    \"\$WRAP\"
  echo \"STARTED_VIA=systemd-user unit=${unit}.service\"
else
  setsid nohup \"\$WRAP\" </dev/null >>\"\$LOG\" 2>&1 &
  echo \"STARTED_VIA=setsid-nohup pid=\$!\"
fi
sleep 1
cat \"\$STAT\" 2>/dev/null || echo 'STATUS=STARTING'
echo \"LOG=dell2:~/soak/${tag}.log\"
"
  echo "### Soak is now running independently on dell2 (safe to disconnect / deallocate this VM)."
  echo "    Check status: bin/soak-dell2.sh status $tag"
  echo "    Tail log:     bin/soak-dell2.sh logs $tag"
  echo "    Stop cleanly: bin/soak-dell2.sh stop $tag"
}

cmd_status() {
  local tag=${1:-}
  if [ -n "$tag" ]; then
    d2_ssh "
echo '=== status ==='
cat ~/soak/${tag}.status 2>/dev/null || echo '(no status file)'
if systemctl --user is-active soak-${tag}.service >/dev/null 2>&1; then
  systemctl --user status soak-${tag}.service --no-pager -n 0 | head -n 6
elif [ -f ~/soak/${tag}.pid ] && kill -0 \$(cat ~/soak/${tag}.pid) 2>/dev/null; then
  ps -fp \$(cat ~/soak/${tag}.pid)
else
  echo 'process: not running'
fi
echo '=== last 15 log lines ==='
tail -n 15 ~/soak/${tag}.log 2>/dev/null || echo '(no log yet)'
"
  else
    d2_ssh "
echo '=== active systemd soak units on dell2 ==='
systemctl --user list-units 'soak-*.service' --no-pager --no-legend 2>/dev/null || true
echo '=== recent ~/soak/*.status files ==='
ls -1t ~/soak/*.status 2>/dev/null | head -n 10 | while read -r f; do
  printf '%-44s %s\n' \"\$(basename \"\$f\" .status)\" \"\$(cat \"\$f\")\"
done
"
  fi
}

cmd_logs() {
  local tag=${1:-} lines=${2:-50}
  [ -n "$tag" ] || { echo "Usage: $0 logs <tag> [lines]" >&2; exit 2; }
  d2_ssh "tail -n $lines ~/soak/${tag}.log"
}

cmd_stop() {
  local tag=${1:-}
  [ -n "$tag" ] || { echo "Usage: $0 stop <tag>" >&2; exit 2; }
  d2_ssh "
if systemctl --user is-active soak-${tag}.service >/dev/null 2>&1; then
  systemctl --user stop soak-${tag}.service
  echo 'Stopped systemd unit soak-${tag}.service'
elif [ -f ~/soak/${tag}.pid ]; then
  pid=\$(cat ~/soak/${tag}.pid)
  kill -TERM -\"\$pid\" 2>/dev/null || kill -TERM \"\$pid\" 2>/dev/null || true
  echo \"Sent SIGTERM to pid \$pid\"
else
  echo 'No active unit or pid file for ${tag}'
fi
sleep 1
cat ~/soak/${tag}.status 2>/dev/null || true
"
}

case "${1:-}" in
  sync)   shift; cmd_sync "$@" ;;
  check)  shift; cmd_check "$@" ;;
  list)   shift; cmd_list "$@" ;;
  start)  shift; cmd_start "$@" ;;
  status) shift; cmd_status "$@" ;;
  logs)   shift; cmd_logs "$@" ;;
  stop)   shift; cmd_stop "$@" ;;
  *)      sed -n '2,39p' "$0"; exit 2 ;;
esac
