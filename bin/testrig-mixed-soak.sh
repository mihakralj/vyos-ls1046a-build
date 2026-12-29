#!/usr/bin/env bash
# testrig-mixed-soak.sh: T-OA-D5 mixed-profile soak, also the T-OA-D1 link soak. Each pass runs
# bin/testrig-offload-quick.sh (routed, NAT, VLAN, port<->VLAN and PPPoE cells, IPv4 and IPv6, both
# directions), then WireGuard (WG=0 skips it) and the eth3/eth4 bridge (BRIDGE=0 skips it), for DURATION
# seconds. After every pass it records MURAM used, eth3/eth4 bpool totals, carrier_changes, the SerDes
# watchdog counters, new kernel error lines and fdo-check.
# FAILs on: a cell not verdict HW, a failed WireGuard or bridge run, fdo-check FAIL, a new kernel error, MURAM
# off its first value, a carrier change on eth0/eth3/eth4, a SerDes lane reset or flap, an unexpected reboot.
# A pass whose iperf3 result is rejected as a measurement is repeated once and logged as RETRY.
# REBOOT=1 reboots the DUT once at half time and expects links, MURAM and fdo-check to come back.
# PRE_REBOOT is a command run before that reboot; it may block, for example until a peer test ends.
# Run detached; never edit this file while it runs.
#   DURATION=172800 REBOOT=1 OUT=<dir> bin/testrig-mixed-soak.sh   (hosts and keys from bin/testrig-env.sh)
# Second DUT: set FDO_DUT to its SSH target and RIG_NS=$VENDOR_NS. Use a separate
# XDG_STATE_HOME for its bridge lease. The bridge phase uses MTU 1500 on either DUT.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=/dev/null
. "$HERE/testrig-env.sh"
DURATION=${DURATION:-86400}; OUT=${OUT:-./mixed-soak-$(date -u +%Y%m%d-%H%M)}; mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd); REBOOT=${REBOOT:-0}; WG=${WG:-1}; BRIDGE=${BRIDGE:-1}
# iperf JSON and the WireGuard lease stay in this run, so a soak per DUT can run at the same time.
export OUTDIR=${OUTDIR:-$OUT} WG_STATE_PATH=${WG_STATE_PATH:-$OUT/wg-state}
d(){ ssh -n -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -i "$RIG_KEY" "$FDO_DUT" "$@"; }
say(){ echo "$*" | tee -a "$OUT/summary.txt"; }
now(){ d "date +%s"; }
# From the journal: the kernel ring drops old lines during a long run. eth0 is the management
# port, not under test; a LAN host sending malformed frames logs parser errors (FD status 0x20) on it.
kerr(){ d "sudo journalctl -k -p 3 -q -o short-iso --no-pager --since @$1 | grep -v 'qman-channel-id\|fsl-fman-port\|eth0: Err FD status = 0x00000020'"; }
muram(){ d "sudo cat /sys/kernel/debug/fman_pcd/0/muram_budget" | awk '/^used/{print $2}'; }
cc(){ d 'for i in eth0 eth3 eth4; do printf "%s=%s " $i $(cat /sys/class/net/$i/carrier_changes); done'; }
up(){ d 'for i in eth0 eth3 eth4; do printf "%s=%s/%s " $i $(cat /sys/class/net/$i/carrier) $(cat /sys/class/net/$i/speed); done'; }
bp(){ d 'for i in eth3 eth4; do printf "%s=%s " $i $(sudo ethtool -S $i | awk -F: "/bpool \\[TOTAL\\]/{gsub(/ /,\"\",\$2);print \$2}"); done'; }
lanes(){ d 'cat /sys/devices/platform/soc/1e[ab]0000.serdes/status' | grep -oE ' (resets|link_resets|link_flaps)=[0-9]+' | awk -F= '{s+=$2}END{print NR ? s : "unread"}'; }
bootid(){ d "cat /proc/sys/kernel/random/boot_id"; }
health(){ d "sudo fdo-check 2>&1 | tail -2 | head -1"; }
quick(){ OUT="$OUT/pass-$n.csv" "$HERE/testrig-offload-quick.sh" > "$OUT/pass-$n.txt" 2>&1; }
base(){ C0=$(cc); L0=$(lanes); B0=$(bootid); T=$(now); }
M0=$(muram); U0=$(up); base; start=$(date +%s); end=$((start + DURATION)); half=$((start + DURATION / 2)); n=0; fail=0
[ -n "$M0" ] && [ -n "$B0" ] && [ -n "$T" ] && [ "$L0" != unread ] || { say "FAIL cannot read the DUT"; exit 1; }
say "start $(date -u +%FT%TZ) boot=$B0 muram=$M0 links: $U0 carriers: $C0 lane-events=$L0"
while [ "$(date +%s)" -lt "$end" ]; do
  n=$((n + 1)); v=""
  if ! quick; then
    if grep -q 'invalid iperf3 result' "$OUT/pass-$n.txt"; then
      say "pass $n RETRY: $(grep -B1 'invalid iperf3 result' "$OUT/pass-$n.txt" | tr '\n' ' ')"
      mv "$OUT/pass-$n.txt" "$OUT/pass-$n-rejected.txt"; quick || v+=" quick-rc"
    else v+=" quick-rc"; fi
  fi
  bad=$(awk '$2 ~ /^[0-9.]+$/ && NF >= 9 && $NF != "HW" {print $1}' "$OUT/pass-$n.txt" | tr '\n' ' ')
  [ -n "$bad" ] && v+=" not-hw:[$bad]"
  grep -q ' SKIP' "$OUT/pass-$n.txt" && v+=" skipped-cells"
  if [ "$WG" = 1 ]; then WGFP=1 OUT="$OUT/wg-$n.csv" DIRS="up down" DUR=20 "$HERE/testrig-wireguard.sh" run wg-v4 wg-v6 > "$OUT/wg-$n.txt" 2>&1 || v+=" wireguard"; fi
  if [ "$BRIDGE" = 1 ]; then mkdir -p "$OUT/bridge-$n"; OUTDIR="$OUT/bridge-$n" MTUS=1500 REPS=1 "$HERE/testrig-fdo-bridge.sh" run > "$OUT/bridge-$n.txt" 2>&1 || v+=" bridge"; fi
  ac=$(health); echo "$ac" | grep -q ' 0 FAIL' || v+=" fdo-check"
  t=$(now); k=$(kerr "$T"); [ -z "$k" ] || { v+=" kerr"; echo "$k" > "$OUT/kerr-$n.txt"; }; T=${t:-$T}
  m=$(muram); [ "$m" = "$M0" ] || v+=" muram=$m"
  c=$(cc); [ "$c" = "$C0" ] || v+=" carriers=[$c]"
  l=$(lanes); [ "$l" = "$L0" ] || v+=" lane-events=$l"
  [ "$(bootid)" = "$B0" ] || v+=" rebooted"
  if [ -z "$v" ]; then r=PASS; else r="FAIL$v"; fail=$((fail + 1)); fi
  say "pass $n $(date -u +%FT%TZ): $r bpool: $(bp)"
  if [ "$REBOOT" = 1 ] && [ "$(date +%s)" -ge "$half" ]; then
    REBOOT=0; [ -z "${PRE_REBOOT:-}" ] || bash -c "$PRE_REBOOT"; d "sudo systemctl reboot"; sleep 60
    for _ in $(seq 60); do b=$(bootid 2>/dev/null); [ -n "$b" ] && [ "$b" != "$B0" ] && break; sleep 5; done
    sleep 120; v=""; u=$(up); [ "$u" = "$U0" ] || v+=" links=[$u]"
    [ -n "$b" ] && [ "$b" != "$B0" ] || v+=" no-reboot"
    m=$(muram); [ "$m" = "$M0" ] || v+=" muram=$m"; health | grep -q ' 0 FAIL' || v+=" fdo-check"
    base; [ -z "$v" ] || fail=$((fail + 1)); say "warm reboot $(date -u +%FT%TZ): ${v:+FAIL}${v:-PASS} links: $u lane-events=$L0"
  fi
done
say "RESULT mixed-soak passes=$n failures=$fail log=$OUT"
[ "$fail" -eq 0 ]
