#!/usr/bin/env bash
# qual-runner.sh: launch and track release-qualification gates on a rig runner host, so a gate keeps
# running when the controller (a preemptible VM) disappears. The controller only starts, polls and
# collects; every command is safe to repeat after a restart.
#   qual-runner.sh check [DUT ...]                  runner preflight (systemd user, settings, DUTs, GEN1)
#   qual-runner.sh sync SHA                         export bin/ at SHA to RUNNER:~/qual/src/<sha>
#   qual-runner.sh start RUN_ID REF GATE [K=V ...]  sync + start; an existing RUN_ID is reported, not rerun
#   qual-runner.sh resume RUN_ID                    rerun an interrupted gate in place (see bin/qual-gate.sh)
#   qual-runner.sh status [RUN_ID]                  STATUS RUNNING|PASS|FAIL|INTERRUPTED, RESULT, log tail
#   qual-runner.sh wait RUN_ID [POLL_S]             poll until done: exit 0 PASS, 1 FAIL, 4 INTERRUPTED
#   qual-runner.sh collect RUN_ID DEST              copy the run directory into DEST/RUN_ID
#   qual-runner.sh stop RUN_ID                      stop the gate's unit
# Gates and their settings: bin/qual-gate.sh. Runner: QUAL_RUNNER=user@host and QUAL_RUNNER_KEY, from
# the environment or ~/.config/testrig.env. The runner needs Linger=yes and its own testrig.env
# (GEN1, RIG_KEY, HUBITAT_API, HUBITAT_TOKEN, ...).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=/dev/null
. "$HERE/testrig-env.sh"
rig_require QUAL_RUNNER
RKEY=${QUAL_RUNNER_KEY:-$HOME/.ssh/admin_key}
r(){ ssh -o LogLevel=ERROR -o BatchMode=yes -o ConnectTimeout=15 -o IdentitiesOnly=yes -i "$RKEY" "$QUAL_RUNNER" "$@"; }
die(){ echo "qual-runner: $*" >&2; exit 2; }
id_ok(){ [[ ${1:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$ ]] || die "invalid RUN_ID '${1:-}'"; }

cmd_sync(){
  local sha
  sha=$(git -C "$HERE/.." rev-parse --verify "${1:?SHA}^{commit}") || die "unknown commit $1"
  if r "test -f ~/qual/src/$sha/.complete"; then echo "$sha"; return; fi
  git -C "$HERE/.." archive --format=tar "$sha" bin \
    | r "set -e; d=~/qual/src/$sha; rm -rf \$d.tmp; mkdir -p \$d.tmp; tar -xf - -C \$d.tmp; rm -rf \$d; mv \$d.tmp \$d; touch \$d/.complete"
  echo "$sha"
}

cmd_start(){
  local id=${1:-} ref=${2:-} gate=${3:-} sha kv env
  [ -n "$gate" ] || die "usage: start RUN_ID REF GATE [K=V ...]"
  id_ok "$id"; shift 3
  [[ $gate =~ ^[a-z0-9-]+$ ]] || die "invalid GATE '$gate'"
  sha=$(cmd_sync "$ref")
  env="GATE=$gate"$'\n'"SHA=$sha"$'\n'"RUN_ID=$id"$'\n'
  for kv in "$@"; do
    [[ $kv =~ ^[A-Z][A-Z0-9_]*= ]] || die "invalid override '$kv' (expected KEY=VAL)"
    env+="${kv%%=*}=$(printf '%q' "${kv#*=}")"$'\n'
  done
  printf '%s' "$env" | r "set -e; mkdir -p ~/qual/runs; R=~/qual/runs/$id
    if ! mkdir \"\$R\" 2>/dev/null; then echo \"EXISTS $id (not restarted)\"; exit 0; fi
    cat > \"\$R/env\"
    systemd-run --user --quiet --collect --unit=qual-$id \
      -p StandardOutput=append:\$R/unit.log -p StandardError=append:\$R/unit.log \
      ~/qual/src/$sha/bin/qual-gate.sh \"\$R\"
    echo \"STARTED $id gate=$gate sha=$sha unit=qual-$id\""
  sleep 2; cmd_status "$id"
}

cmd_resume(){
  local id=${1:-}; id_ok "$id"
  r "set -e; R=~/qual/runs/$id; test -f \"\$R/env\" || { echo 'no such run'; exit 2; }
    if systemctl --user is-active -q qual-$id; then echo 'still running'; exit 0; fi
    s=\$(sed -n 's/^STATUS=//p' \"\$R/state\" 2>/dev/null)
    case \$s in PASS|FAIL) echo \"finished: \$s\"; exit 0 ;; esac
    sha=\$(sed -n 's/^SHA=//p' \"\$R/env\")
    systemctl --user reset-failed qual-$id 2>/dev/null || true
    systemd-run --user --quiet --collect --unit=qual-$id \
      -p StandardOutput=append:\$R/unit.log -p StandardError=append:\$R/unit.log \
      ~/qual/src/\$sha/bin/qual-gate.sh \"\$R\"
    echo \"RESUMED $id\""
}

# One line per run: RUN_ID STATUS ATTEMPT RESULT. STATUS RUNNING without an active unit is INTERRUPTED.
STATUS_SH='st(){ R=~/qual/runs/$1; s=$(sed -n "s/^STATUS=//p" "$R/state" 2>/dev/null); s=${s:-STARTING}
  if [ "$s" = RUNNING ] || [ "$s" = STARTING ]; then systemctl --user is-active -q "qual-$1" || s=INTERRUPTED; fi
  printf "%s %s attempt=%s %s\n" "$1" "$s" "$(sed -n "s/^ATTEMPT=//p" "$R/state" 2>/dev/null)" "$(sed -n "s/^RESULT=//p" "$R/state" 2>/dev/null)"; }'
cmd_status(){
  if [ -z "${1:-}" ]; then
    r "$STATUS_SH"'; mkdir -p ~/qual/runs; for d in $(ls -t ~/qual/runs | head -30); do st "$d"; done'
    return
  fi
  id_ok "$1"
  r "$STATUS_SH; test -d ~/qual/runs/$1 || { echo 'no such run'; exit 2; }; st $1; tail -n ${2:-5} ~/qual/runs/$1/log 2>/dev/null"
}

cmd_wait(){
  local id=${1:-} poll=${2:-60} line s
  id_ok "$id"
  while :; do
    line=$(cmd_status "$id" 0 2>/dev/null | head -1) || line=""
    s=$(awk '{print $2}' <<<"$line")
    case $s in
      PASS) echo "$line"; return 0 ;;
      FAIL) echo "$line"; return 1 ;;
      INTERRUPTED) echo "$line"; return 4 ;;
    esac
    sleep "$poll"
  done
}

cmd_collect(){
  local id=${1:-} dest=${2:-}
  id_ok "$id"; [ -n "$dest" ] || die "usage: collect RUN_ID DEST"
  mkdir -p "$dest"
  r "tar -C ~/qual/runs -cf - $id" | tar -xf - -C "$dest"
  echo "$dest/$id"
}

cmd_stop(){ id_ok "${1:-}"; r "systemctl --user stop qual-$1 && echo stopped qual-$1"; }

cmd_check(){
  local t duts=""
  for t in "$@"; do [[ $t =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$ ]] || die "invalid DUT '$t'"; duts+=" $t"; done
  r "QUAL_DUTS='$duts'; "'. ~/.config/testrig.env 2>/dev/null; set -u
    echo "runner $(hostname) linger=$(loginctl show-user "$USER" -p Linger --value) user-systemd=$(systemctl --user is-active default.target)"
    for v in GEN1 RIG_KEY HUBITAT_API HUBITAT_TOKEN; do eval "x=\${$v:-}"; [ -n "$x" ] && echo "$v set" || echo "$v MISSING"; done
    k=$(eval echo "${RIG_KEY:-~/.ssh/vyos_key}")
    for t in ${QUAL_DUTS:-}; do printf "%s: " "$t"; ssh -n -o BatchMode=yes -o ConnectTimeout=8 -o IdentitiesOnly=yes -i "$k" "$t" "hostname; cat /proc/cmdline | grep -o \"BOOT_IMAGE=[^ ]*\"" | tr "\n" " "; echo; done
    printf "GEN1 %s: " "${GEN1:-}"; ssh -n -o BatchMode=yes -o ConnectTimeout=8 -i ~/.ssh/admin_key "${GEN1:-none}" hostname'
}

case ${1:-} in
  sync) shift; cmd_sync "$@" ;;
  start) shift; cmd_start "$@" ;;
  resume) shift; cmd_resume "$@" ;;
  status) shift; cmd_status "$@" ;;
  wait) shift; cmd_wait "$@" ;;
  collect) shift; cmd_collect "$@" ;;
  stop) shift; cmd_stop "$@" ;;
  check) shift; cmd_check "$@" ;;
  *) sed -n '2,16p' "$0" >&2; exit 2 ;;
esac
