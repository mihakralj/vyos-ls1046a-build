#!/bin/bash
# testrig-vpn-stock.sh: read-only on-DUT checks for the stock Tailscale and Headscale services (2B/2C).
# It never changes the configuration, links or routes; the operator does that between phases:
#   inert      fresh image or both services deleted: units masked and stopped, no runtime files, no
#              tailscale links, ip rules 5210-5270, table 52, ts-* nftables chains or tailscaled/headscale sockets
#   configured after committing vpn tailscale and/or vpn headscale: units active and unmasked, runtime files
#              root-owned, Headscale healthy, only the configured sockets
#   enrolled   after 'connect tailscale': BackendState Running, a 100.64/10 address, Tailscale routing in
#              table 52, the VyOS-managed prefs held, the eth0 default route unchanged; records node identity
#   reboot     after a reboot from 'enrolled': the same node identity and Headscale node count come back
# Copy it over and run it as the vyos user:
#   scp bin/testrig-vpn-stock.sh vyos@<dut>:/home/vyos/ && ssh vyos@<dut> bash testrig-vpn-stock.sh inert
# Exit status 0 means every check passed. Identity for the reboot phase is kept in $OUT (survives a reboot).
set -uo pipefail
OUT=${OUT:-/home/vyos/vpn-stock}
TS_UNIT=tailscaled.service HS_UNIT=headscale.service
TS_ENV=/run/vyos-tailscale/tailscaled.env HS_RUN=/run/vyos-headscale
TS="sudo tailscale --socket=/run/tailscale/tailscaled.sock"
fails=0
pass(){ echo "PASS $*"; }
fail(){ echo "FAIL $*"; fails=$((fails + 1)); }
check(){ local what=$1; shift; if "$@" >/dev/null 2>&1; then pass "$what"; else fail "$what"; fi; }
absent(){ local what=$1 out; shift; out=$("$@" 2>/dev/null); if [ -z "$out" ]; then pass "$what"; else fail "$what: $out"; fi; }
masked(){ [ "$(systemctl is-enabled "$1" 2>/dev/null)" = masked ]; }
active(){ systemctl is-active --quiet "$1"; }
configured(){ cli-shell-api existsActive vpn "$1"; }
enabled_conf(){ configured "$1" && ! cli-shell-api existsActive vpn "$1" disable; }
sockets(){ sudo ss -Htulnp 2>/dev/null | awk -v p="\"$1\"" 'index($0, p) { print $1, $5 }' | sort -u; }
ts_rules(){ ip -4 rule show; ip -6 rule show; } 2>/dev/null
ts_rules_present(){ ts_rules | grep -E '^52[1-7]0:' >/dev/null; }
ts_state(){ $TS status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("BackendState", ""))'; }
default_dev(){ ip -4 route show default 2>/dev/null | awk '{ for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit } }'; }

packages(){
  local p
  for p in tailscale headscale; do
    v=$(dpkg-query -W -f='${Version}' "$p" 2>/dev/null)
    if [ -n "$v" ]; then pass "package $p $v"; else fail "package $p not installed"; fi
  done
  for p in $TS_UNIT $HS_UNIT; do
    # systemd 257 (trixie) reports no DropInPaths for a masked unit; 252 (rolling) does
    if masked "$p"; then
      check "$p drop-in installed" test -f "/etc/systemd/system/$p.d/override.conf"
    else
      check "$p drop-in loaded" bash -c "systemctl show -P DropInPaths $p | grep -q $p.d/override.conf"
    fi
  done
}

phase_inert(){
  packages
  local unit
  for unit in $TS_UNIT $HS_UNIT; do
    check "$unit masked" masked "$unit"
    check "$unit inactive" bash -c "! systemctl is-active --quiet $unit"
  done
  check "no $TS_ENV" sudo test ! -e "$TS_ENV"
  check "no $HS_RUN/config.yaml" sudo test ! -e "$HS_RUN/config.yaml"
  check "no $HS_RUN/tls.key" sudo test ! -e "$HS_RUN/tls.key"
  absent "no tailscale links" bash -c "ip -o link show | grep -o 'tailscale[0-9]*' | sort -u"
  absent "no Tailscale ip rules 5210-5270" bash -c "{ ip -4 rule show; ip -6 rule show; } | grep -E '^52[1-7]0:'"
  absent "table 52 empty" bash -c "ip -4 route show table 52; ip -6 route show table 52"
  absent "no ts-* nftables chains" bash -c "sudo nft list ruleset 2>/dev/null | grep -Eo 'chain ts-[a-z-]+' | sort -u"
  absent "no tailscaled sockets" sockets tailscaled
  absent "no headscale sockets" sockets headscale
  absent "nothing on UDP 41641/3478" bash -c "sudo ss -Hulnp 'sport = :41641 or sport = :3478'"
}

phase_configured(){
  packages
  if enabled_conf tailscale; then
    check "$TS_UNIT active" active $TS_UNIT
    check "$TS_UNIT unmasked" bash -c "! [ \"\$(systemctl is-enabled $TS_UNIT 2>/dev/null)\" = masked ]"
    check "$TS_ENV root 0644" bash -c "[ \"\$(sudo stat -c '%U %a' $TS_ENV)\" = 'root 644' ]"
    check "/config/tailscale root 0700" bash -c "[ \"\$(sudo stat -c '%U %a' /config/tailscale)\" = 'root 700' ]"
    tun=$(sudo sed -n 's/^TUN=//p' "$TS_ENV" 2>/dev/null); port=$(sudo sed -n 's/^PORT=//p' "$TS_ENV" 2>/dev/null)
    check "link $tun exists" ip link show "$tun"
    check "tailscaled on UDP $port" bash -c "sudo ss -Hulnp 'sport = :$port' | grep -q tailscaled"
    state=$(ts_state)
    case $state in NeedsLogin|NeedsMachineAuth|Stopped|Starting|Running) pass "BackendState $state" ;;
      *) fail "BackendState '$state'" ;; esac
    echo "INFO tailscaled sockets: $(sockets tailscaled | tr '\n' ';')"
  else
    echo "INFO vpn tailscale not configured or disabled; skipped"
  fi
  if enabled_conf headscale; then
    check "$HS_UNIT active" active $HS_UNIT
    check "$HS_RUN root:headscale 0750" bash -c "[ \"\$(sudo stat -c '%U:%G %a' $HS_RUN)\" = 'root:headscale 750' ]"
    for f in config.yaml policy.hujson; do
      check "$HS_RUN/$f root:headscale 0640" bash -c "[ \"\$(sudo stat -c '%U:%G %a' $HS_RUN/$f)\" = 'root:headscale 640' ]"
    done
    check "/config/headscale headscale 0700" bash -c "[ \"\$(sudo stat -c '%U %a' /config/headscale)\" = 'headscale 700' ]"
    absent "/config/headscale fully headscale-owned" bash -c "sudo find /config/headscale ! -user headscale"
    check "headscale health" bash -c "sudo headscale -c $HS_RUN/config.yaml health -o json | grep -q '\"database_connectivity\": *true'"
    absent "no metrics/debug listener" bash -c "sockets headscale | grep -E ':9090$'"
    absent "gRPC only on loopback" bash -c "sudo ss -Htlnp 'sport = :50443' | grep headscale | grep -v '127.0.0.1:50443'"
    echo "INFO headscale sockets: $(sockets headscale | tr '\n' ';')"
  else
    echo "INFO vpn headscale not configured or disabled; skipped"
  fi
}

identity(){
  $TS status --json 2>/dev/null | python3 -c 'import json,sys; s=json.load(sys.stdin)["Self"]; print(s.get("ID", ""), s.get("PublicKey", ""))'
}

hs_nodes(){ sudo headscale -c $HS_RUN/config.yaml nodes list -o json 2>/dev/null | python3 -c 'import json,sys; print(len(json.load(sys.stdin) or []))'; }

phase_enrolled(){
  phase_configured
  check "BackendState Running" bash -c "[ \"\$($TS status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"BackendState\"])')\" = Running ]"
  check "tailnet IPv4 in 100.64.0.0/10" bash -c "$TS ip -4 | python3 -c 'import ipaddress,sys; a=sys.stdin.read().split(); sys.exit(not a or ipaddress.ip_address(a[0]) not in ipaddress.ip_network(\"100.64.0.0/10\"))'"
  check "Tailscale ip rules 5210-5270" ts_rules_present
  check "table 52 has routes" bash -c "ip -4 route show table 52 | grep -q ."
  prefs=$($TS debug prefs 2>/dev/null)
  for key in CorpDNS RouteAll RunSSH RunWebClient; do
    if printf '%s' "$prefs" | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get(sys.argv[1]) is not False)' "$key"
    then pass "pref $key false"; else fail "pref $key not false"; fi
  done
  dev=$(default_dev)
  if [ -z "$dev" ] || [ "${dev#tailscale}" = "$dev" ]; then pass "default route via '${dev:-none}', not Tailscale"; else fail "default route via $dev"; fi
  mkdir -p "$OUT"
  identity > "$OUT/tailscale.identity"
  configured headscale && hs_nodes > "$OUT/headscale.nodes"
  echo "INFO identity saved to $OUT: $(cat "$OUT/tailscale.identity")"
}

phase_reboot(){
  [ -s "$OUT/tailscale.identity" ] || { echo "run the enrolled phase before rebooting" >&2; exit 2; }
  phase_configured
  for _ in $(seq 60); do [ "$(ts_state)" = Running ] && break; sleep 2; done
  check "BackendState Running after reboot" bash -c "[ \"\$($TS status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"BackendState\"])')\" = Running ]"
  if [ "$(identity)" = "$(cat "$OUT/tailscale.identity")" ]; then pass "node identity kept"; else fail "node identity changed: $(identity)"; fi
  if [ -s "$OUT/headscale.nodes" ]; then
    if [ "$(hs_nodes)" = "$(cat "$OUT/headscale.nodes")" ]; then pass "headscale node count kept"; else fail "headscale node count $(hs_nodes), expected $(cat "$OUT/headscale.nodes")"; fi
  fi
  check "Tailscale ip rules 5210-5270" ts_rules_present
}

export -f sockets
case ${1:-} in
  inert) phase_inert ;;
  configured) phase_configured ;;
  enrolled) phase_enrolled ;;
  reboot) phase_reboot ;;
  *) echo "usage: $0 inert|configured|enrolled|reboot" >&2; exit 2 ;;
esac
echo "boot=$(cat /proc/sys/kernel/random/boot_id) image=$(uname -v) failures=$fails"
[ "$fails" = 0 ]
