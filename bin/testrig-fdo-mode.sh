#!/usr/bin/env bash
# FDO S0/S1 mode switch and per-second fe_arm proof (FDO-PERFORMANCE-TEST-HARNESS.md §4.1).
# Usage: bin/testrig-fdo-mode.sh s0|s1|status
#        bin/testrig-fdo-mode.sh sample-start TAG
#        bin/testrig-fdo-mode.sh sample-stop TAG s0|s1 [LOCAL_COPY]
#   s0            delete `firewall flowtable FT offload` and eth3/eth4 `offload ipv4|ipv6`,
#                 flush conntrack, verify ports 0x10/0x11 are disarmed
#   s1            set them back, verify both ports armed and FE clean
#   status        print MODE=S0|S1|MIXED and the fe_arm summary (read-only)
#   sample-start  start a detached once-a-second fe_arm sampler on the DUT (/tmp/fb-fearm-TAG.log)
#   sample-stop   stop it and print FEARM_VERDICT=VALID|INVALID samples=N bad=M for the wanted mode
# Configuration is committed, never saved. Set FDO_DUT_HOSTNAME to refuse any other DUT.
set -Eeuo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/testrig-env.sh"
rig_require FDO_DUT

CMD=${1:-}
TAG=${2:-}
case "$CMD" in
  s0|s1|status) [ "$#" -eq 1 ] ;;
  sample-start) [ "$#" -eq 2 ] ;;
  sample-stop) [ "$#" -ge 3 ] && [ "$#" -le 4 ] && [[ $3 =~ ^s[01]$ ]] ;;
  *) false ;;
esac || { sed -n '3,7p' "$0" >&2; exit 2; }
[ -z "$TAG" ] || [[ $TAG =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || { echo "ERROR: invalid TAG" >&2; exit 2; }

SSHO=(-o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=2)
[ -z "$RIG_KEY" ] || SSHO+=(-i "$RIG_KEY")
on(){ ssh -n "${SSHO[@]}" "$FDO_DUT" "$@"; }
say(){ printf '[%s] %s\n' "$(date +%T)" "$*"; }
die(){ echo "ERROR: $*" >&2; exit 1; }
FEARM=${FDO_FEARM_PATH:-/sys/kernel/debug/fman_pcd/0/fe_arm}

if [ -n "${FDO_DUT_HOSTNAME:-}" ]; then
  h=$(on hostname) || die "cannot reach $FDO_DUT"
  [ "$h" = "$FDO_DUT_HOSTNAME" ] || die "DUT hostname '$h' is not FDO_DUT_HOSTNAME '$FDO_DUT_HOSTNAME'"
fi

vyos(){ # commit set/delete lines, never save; fails on a commit error
  local out
  out=$({ echo 'source /opt/vyatta/etc/functions/script-template'; echo configure
          printf '%s\n' "$@"; echo commit; echo 'exit discard'; } |
        ssh "${SSHO[@]}" "$FDO_DUT" 'vbash -s' 2>&1) || { echo "$out" >&2; return 1; }
  if grep -qiE 'commit failed|failed|error|invalid|not valid' <<<"$out"; then
    grep -vE '^(\[edit\]|$)' <<<"$out" >&2; return 1; fi
}
armed(){ # prints the armed FDO ports among 0x10/0x11; fails on a faulted FE
  local state
  state=$(on "sudo cat $FEARM") || die "cannot read fe_arm"
  grep -qx 'Faulted ports: (none)' <<<"$state" || die "FE faulted ports: $(grep '^Faulted' <<<"$state")"
  grep -qx 'FE fault/staging: no' <<<"$state" || die "FE fault/staging state is not clean"
  grep '^Armed ports:' <<<"$state" | grep -oE '0x1[01]' | sort -u | paste -sd' ' || true
}
wait_armed(){ # want: "0x10 0x11" or ""
  local got
  for _ in $(seq 1 15); do
    got=$(armed)
    [ "$got" = "$1" ] && return 0
    sleep 1
  done
  die "fe_arm shows '${got}' after 15 s, wanted '${1:-none}'"
}
offload_lines(){ # set|delete
  local i f
  echo "$1 firewall flowtable FT offload hardware"
  for i in eth3 eth4; do for f in ipv4 ipv6; do echo "$1 interfaces ethernet $i offload $f"; done; done
}

case "$CMD" in
  s0)
    mapfile -t L < <(offload_lines delete)
    vyos "${L[@]}" || die "S0 commit failed"
    on 'sudo conntrack -F >/dev/null 2>&1 || true'
    wait_armed ""
    say "S0: hardware flowtable and FDO port offload removed, ports 0x10/0x11 disarmed"
    ;;
  s1)
    mapfile -t L < <(offload_lines set)
    vyos "${L[@]}" || die "S1 commit failed"
    wait_armed "0x10 0x11"
    say "S1: FDO armed on 0x10/0x11, FE clean"
    ;;
  status)
    a=$(armed)
    case "$a" in "0x10 0x11") m=S1 ;; "") m=S0 ;; *) m=MIXED ;; esac
    echo "MODE=$m armed='$a'"
    ;;
  sample-start)
    on "test ! -e /tmp/fb-fearm-$TAG.pid" || die "sampler $TAG already exists on the DUT"
    on "sudo -n true" || die "passwordless sudo required on the DUT"
    # One line per second: "<epoch> armed=<ports> fault=<0|1>"; an unreadable or faulted FE counts as fault.
    # shellcheck disable=SC2087,SC2029  # FEARM and TAG expand here on purpose
    ssh "${SSHO[@]}" "$FDO_DUT" "cat >/tmp/fb-fearm-$TAG.sh" <<EOF
#!/bin/sh
while :; do
  s=\$(sudo -n cat $FEARM 2>/dev/null) || s=READ_ERROR
  a=\$(printf '%s\n' "\$s" | sed -n 's/^Armed ports://p' | grep -oE '0x1[01]' | sort -u | tr '\n' ' ')
  f=0
  printf '%s\n' "\$s" | grep -qx 'Faulted ports: (none)' || f=1
  printf '%s\n' "\$s" | grep -qx 'FE fault/staging: no' || f=1
  echo "\$(date +%s) armed=\$a fault=\$f"
  sleep 1
done
EOF
    on "nohup sh /tmp/fb-fearm-$TAG.sh >/tmp/fb-fearm-$TAG.log 2>&1 </dev/null & echo \$! >/tmp/fb-fearm-$TAG.pid"
    sleep 2
    on "kill -0 \$(cat /tmp/fb-fearm-$TAG.pid)" || die "sampler did not start"
    say "fe_arm sampler $TAG running"
    ;;
  sample-stop)
    want=$3 copy=${4:-}
    on "p=\$(cat /tmp/fb-fearm-$TAG.pid 2>/dev/null) && kill \$p 2>/dev/null; rm -f /tmp/fb-fearm-$TAG.pid /tmp/fb-fearm-$TAG.sh" || true
    log=$(on "cat /tmp/fb-fearm-$TAG.log") || die "no sampler log for $TAG"
    [ -z "$copy" ] || printf '%s\n' "$log" >"$copy"
    awk -v want="$want" '
      /armed=/ { n++
        a = $0; sub(/.*armed=/, "", a); sub(/ fault=.*/, "", a)
        f = $0; sub(/.*fault=/, "", f)
        both = (a ~ /0x10/ && a ~ /0x11/); none = (a !~ /0x1[01]/)
        if (f != 0 || (want == "s1" && !both) || (want == "s0" && !none)) bad++ }
      END { v = (n >= 1 && bad == 0) ? "VALID" : "INVALID"
            printf "FEARM_VERDICT=%s samples=%d bad=%d want=%s\n", v, n, bad + 0, want
            exit (v == "VALID") ? 0 : 3 }' <<<"$log"
    ;;
esac
