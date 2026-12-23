#!/usr/bin/env bash
# hubitat-power-cycle.sh DEVICE [OFF_SECONDS]: cut and restore one Hubitat smart plug in one process.
# Hangup, interrupt and terminate are ignored from the moment OFF is sent, so losing the controlling
# session (an evicted VM, a dropped SSH) cannot leave the board powered off. ON is retried 5 times.
# Settings: HUBITAT_API (http://<hub>/apps/api/<app-id>) and HUBITAT_TOKEN, from the environment or
# ~/.config/testrig.env. The token reaches curl on stdin (-K -), never on a command line.
# Prints "OFF <http>" and "ON <http>"; exits 0 only when both returned HTTP 200.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=/dev/null
. "$HERE/testrig-env.sh"
DEV=${1:-}; OFF_S=${2:-5}
[[ $DEV =~ ^[0-9]+$ ]] || { echo "usage: $0 DEVICE [OFF_SECONDS]" >&2; exit 2; }
[[ $OFF_S =~ ^[0-9]+$ ]] || { echo "OFF_SECONDS must be an integer" >&2; exit 2; }
rig_require HUBITAT_API HUBITAT_TOKEN
sw(){ printf 'url = "%s/devices/%s/%s?access_token=%s"\n' "$HUBITAT_API" "$DEV" "$1" "$HUBITAT_TOKEN" \
  | curl -sS -m 15 -o /dev/null -w '%{http_code}' -K - 2>/dev/null; }
trap '' HUP INT TERM
off=$(sw off); echo "OFF ${off:-000}"
sleep "$OFF_S"
for i in 1 2 3 4 5; do
  on=$(sw on)
  [ "$on" = 200 ] && { echo "ON 200"; [ "$off" = 200 ]; exit; }
  echo "ON attempt $i failed: ${on:-000}" >&2; sleep 3
done
echo "ON FAILED: device $DEV may still be powered off" >&2
exit 1
