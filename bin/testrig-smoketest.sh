#!/bin/bash
# testrig-smoketest.sh: T-OA-A5. Runs the VyOS CLI smoketests ON the DUT, one file at a time, and keeps the logs.
# The suite expects a plain router, so the run first reduces the config to eth0, login, ssh and kernel options;
# ports in a flowtable, PPPoE or `service https` fail tests that have nothing wrong with them. After a failed file
# the plain config is loaded again, so a broken teardown cannot fail the next file. Failed files run a second time:
# FAIL-TWICE needs triage, PASS-ON-RETRY is usually the commit lock. The original config is restored and saved at
# the end. Tests drop eth0 for minutes at a time, so run it detached, with a serial console at hand:
#   scp bin/testrig-smoketest.sh vyos@<dut>:/home/vyos/
#   sudo systemd-run --unit=a5 --uid=vyos -E HOME=/home/vyos bash /home/vyos/testrig-smoketest.sh [test_x.py ...]
# Run one DUT at a time when test links are coupled: changing bond membership can drop carrier on the peer.
# A peer that reboots while it is cabled to TEST_ETH takes the hold in /tmp/a5-link.* first (bin/qual-gate.sh
# peer-guard): a file that uses TEST_ETH registers itself under the lock, waits while a hold is set, and after a
# hold waits up to 5 min for carrier to return on the TEST_ETH ports that had it at start. A linked file after which
# such a port stays down for a minute is tagged CARRIER-LOST=<ports> (CARRIER-LOST=none once they are all back).
# Results: $OUT/summary.txt and one log per file. /var/tmp does not survive a reboot; /home/vyos does.
set -uo pipefail
OUT=${OUT:-/home/vyos/smoke}; DIR=/usr/libexec/vyos/tests/smoke/cli; LIMIT=${LIMIT:-1800}
export TEST_ETH=${TEST_ETH:-eth1 eth2}
mkdir -p "$OUT"; S=$OUT/summary.txt
[ ! -e "$OUT/original.boot" ] || { echo "$OUT holds an earlier run; move it away first" >&2; exit 2; }
say(){ echo "$(date -u +%FT%TZ) $*" | tee -a "$S"; }
# The exit status of a vbash script does not show a refused commit; its output does.
cfg(){ { echo 'source /opt/vyatta/etc/functions/script-template'; echo configure; printf '%s\n' "$@"; echo 'exit discard'; } > "$OUT/cfg.sh"
  vbash "$OUT/cfg.sh" > "$OUT/cfg.log" 2>&1; ! grep -qE 'Commit failed|Set failed|Failed to|is locked' "$OUT/cfg.log"; }
kerr(){ sudo journalctl -k -b -p 3 -q -o cat --no-pager | grep -vc 'qman-channel-id\|fsl-fman-port'; }
cp /config/config.boot "$OUT/original.boot" || exit 1
sudo cp -a /config/dhcp "$OUT/original-dhcp" 2>/dev/null
plain=("delete firewall" "delete nat" "delete protocols" "delete vpp" "delete service https" "delete service dhcp-server" "delete service dhcpv6-server" "delete interfaces pppoe")
for i in eth1 eth2 eth3 eth4; do plain+=("delete interfaces ethernet $i" "set interfaces ethernet $i"); done
cfg "${plain[@]}" commit "save $OUT/plain.boot"; rc=$?; cp "$OUT/cfg.log" "$OUT/plain.log"
# A commit can fail in words cfg() does not know, so check the result too.
[ $rc = 0 ] && [ -s "$OUT/plain.boot" ] && ! grep -qE '^[^/]*(flowtable|pppoe|vif )' "$OUT/plain.boot" ||
  { say "FAIL plain config, see $OUT/plain.log"; exit 1; }
if [ $# -gt 0 ]; then tests=("$@"); else cd "$DIR" && tests=(test_*.py); fi
boot=$(cat /proc/sys/kernel/random/boot_id); k0=$(kerr)
say "start image=$(uname -v) files=${#tests[@]} TEST_ETH='$TEST_ETH' kernel-errors=$k0"
run(){ # file log -> rc
  # /config/dhcp outlives tests and images; an old lease on a one-address pool fails the DHCP client tests.
  sudo find /config/dhcp -name "*leases.csv*" -delete 2>/dev/null
  ( cd "$DIR" && timeout -k 30 "$LIMIT" "./$1" ) > "$2" 2>&1; }
count(){ grep -cE '^(FAIL|ERROR): ' "$1"; }
LINK=/tmp/a5-link; touch "$LINK.lock"
wait_initial_hold(){
  local w=0 n=0 i
  until flock "$LINK.lock" bash -c '[ -s "$1.hold" ] && [ "$(cat "$1.hold")" -gt "$(date +%s)" ] && exit 1; exit 0' _ "$LINK"; do
    [ $w = 1 ] || say "WAIT start: peer holds the test links"; w=1; sleep 10
  done
  if [ -e "$LINK.hold" ]; then
    for i in $TEST_ETH; do
      while [ "$(cat "/sys/class/net/$i/carrier" 2>/dev/null)" != 1 ] && [ $n -lt 60 ]; do n=$((n + 1)); sleep 5; done
    done
    rm -f "$LINK.hold"
  fi
}
wait_initial_hold
carrier0=$(for i in $TEST_ETH; do [ "$(cat "/sys/class/net/$i/carrier" 2>/dev/null)" = 1 ] && echo "$i"; done)
linked(){ [[ $1 == test_interfaces_* ]] || grep -qE 'TEST_ETH|eth[12]|interfaces\(.ethernet' "$DIR/$1"; }
link_acquire(){ # file: wait out a peer hold, then record the file as running on the test links
  local w=0 n=0 i
  linked "$1" || return 0
  until flock "$LINK.lock" bash -c '[ -s "$1.hold" ] && [ "$(cat "$1.hold")" -gt "$(date +%s)" ] && exit 1
      echo "$2 $3" > "$1.current"' _ "$LINK" "$$" "$1"; do
    [ $w = 1 ] || say "WAIT $1: peer holds the test links"; w=1; sleep 10
  done
  [ -e "$LINK.hold" ] || return 0
  for i in $carrier0; do
    while [ "$(cat "/sys/class/net/$i/carrier" 2>/dev/null)" != 1 ] && [ $n -lt 60 ]; do n=$((n + 1)); sleep 5; done
  done
  [ $n -lt 60 ] || say "WARN $1: no carrier on $(echo $carrier0) 300s after a peer hold"
  rm -f "$LINK.hold"
}
link_release(){ flock "$LINK.lock" rm -f "$LINK.current"; }
# A port left without carrier fails every later linked file, so name the file after which it went down.
lost=
link_check(){ # file -> appends CARRIER-LOST to $r when the set of dead TEST_ETH ports changes
  local i n down=
  linked "$1" || return 0
  for i in $carrier0; do n=0
    while [ "$(cat "/sys/class/net/$i/carrier" 2>/dev/null)" != 1 ] && [ $n -lt 12 ]; do n=$((n + 1)); sleep 5; done
    [ $n -lt 12 ] || down+=" $i"
  done
  [ "$down" = "$lost" ] || { i=${down# }; r+=" CARRIER-LOST=${i:-none}"; }; lost=$down
}
twice=0; retried=0; kerrs=0; restore_ok=1; rebooted=0
for t in "${tests[@]}"; do
  l=$OUT/${t%.py}.log; t0=$SECONDS; link_acquire "$t"; run "$t" "$l"; rc=$?; r=PASS
  if [ $rc -ne 0 ]; then
    cfg "load $OUT/plain.boot" commit || say "WARN cannot reload the plain config after $t"
    link_acquire "$t"; run "$t" "${l%.log}.retry.log"; rc2=$?
    if [ $rc2 -eq 0 ]; then r="PASS-ON-RETRY first=$(count "$l")"; retried=$((retried + 1))
    else r="FAIL-TWICE first=$(count "$l") second=$(count "${l%.log}.retry.log") rc=$rc/$rc2"; twice=$((twice + 1)); fi
    cfg "load $OUT/plain.boot" commit || say "WARN cannot reload the plain config after $t"
  fi
  link_check "$t"; link_release
  k=$(kerr); [ "$k" = "$k0" ] || { r+=" NEW-KERNEL-ERRORS=$((k - k0))"; kerrs=$((kerrs + k - k0)); k0=$k; }
  say "$t: $r $(grep -oE '^Ran [0-9]+ tests?' "$l" | tail -1) $((SECONDS - t0))s"
done
[ ! -d "$OUT/original-dhcp" ] || sudo cp -a "$OUT/original-dhcp/." /config/dhcp/
# test_service_https saves its own config over config.boot, so restore from the copy.
if cfg "load $OUT/original.boot" commit save; then say "original config restored"; else restore_ok=0; say "FAIL restore: $(tail -3 "$OUT/cfg.log")"; fi
[ "$boot" = "$(cat /proc/sys/kernel/random/boot_id)" ] || { rebooted=1; say "FAIL the DUT rebooted"; }
say "RESULT smoketest files=${#tests[@]} fail-twice=$twice pass-on-retry=$retried kernel-errors=$kerrs carrier-lost=${lost:-none}"
[ $twice -eq 0 ] && [ $restore_ok -eq 1 ] && [ $rebooted -eq 0 ] && [ -z "$lost" ] && [ $kerrs -eq 0 ]
