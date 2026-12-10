#!/usr/bin/env bash
# testrig-ipsec-wedge.sh: reproduce and capture the IPsec DPAA network wedge (ASK2-MASTER-PLAN.md §5 known defects).
#
# A Linux xfrm tunnel (AES-GCM, CAAM-JR) between the DUT's eth4 and dell2; dell1 sends through it:
#   dell1 10.99.1.112 --eth3--> DUT (encrypt) --ESP--> eth4 --> dell2 10.99.2.113 (decrypt) -> 10.99.201.113 (lo)
#   v6:   fd99:1::112                         fd99:2::185 <-> fd99:2::113                   -> fd99:201::113
# Variants (MODE): plain   IPv4 ESP, route mtu 1380        (control: passed 24 runs, then wedged on rep 1)
#                  natt    IPv4 ESP in UDP 4500, mtu 1380  (wedged 2/2)
#                  frag    IPv4 ESP, no mtu clamp: ESP is IP-fragmented (wedged on rep 3)
#                  v6      IPv6 inner and outer ESP, mtu 1380 (wedged 1/1)
# Each rep runs iperf3 dell1 -> dell2 (DIR=up, -R for down, --bidir for bidir) and then checks the DUT over SSH.
# The serial console is logged for the whole run. On a wedge it logs in on the console, collects state (dmesg, IRQ and
# softirq deltas, BMan hardware pool levels, ethtool -S, sysrq-l CPU backtraces, sysrq-w blocked tasks) and stops; it
# never power-cycles.
#
# Usage: bin/testrig-ipsec-wedge.sh setup|run|teardown
# Env:   MODE=plain|natt|frag|v6  REPS=10  DUR=20  STREAMS=4  DIR=up|down|bidir  DISENGAGE=1 (disengage ASK2 on
#        eth3/eth4 for the run, as in the original report; re-engaged by teardown)  SER_HOST, SER_PORT (serial relay)
#        IPERF_EXTRA (extra iperf3 client flags, e.g. "-b 250M" per stream)
#        RIG_NS (generator network namespace that faces the DUT, e.g. $VENDOR_NS; empty = root namespace)
#        Hosts and key from bin/testrig-env.sh (DUT, GEN1, GEN2, RIG_KEY, SER_HOST); OUT directory for the logs.
set -euo pipefail
cd "$(dirname "$0")/.."
. bin/testrig-env.sh
MODE=${MODE:-natt} REPS=${REPS:-10} DUR=${DUR:-20} STREAMS=${STREAMS:-4} DIR=${DIR:-up} DISENGAGE=${DISENGAGE:-1}
DUT=${DUT:-${ASK2_DUT:?set ASK2_DUT}} GEN1=${GEN1:?set GEN1} GEN2=${GEN2:?set GEN2}
SER_HOST=${SER_HOST:?set SER_HOST (serial relay)} SER_PORT=${SER_PORT:?set SER_PORT}
OUT=${OUT:-$RIG_OUT/ipsec-wedge-$MODE-$(date -u +%Y%m%d-%H%M%S)}
SSHO=(-n -o BatchMode=yes -o ConnectTimeout=8 -o IdentitiesOnly=yes ${RIG_KEY:+-i "$RIG_KEY"})
d(){ ssh "${SSHO[@]}" "$DUT" "$@"; }
# RIG_NS set: the generators' commands run as root inside that network namespace
gen(){ local h=$1; shift; if [ -n "${RIG_NS:-}" ]; then ssh "${SSHO[@]}" "$h" "sudo ip netns exec $RIG_NS bash -c ${*@Q}"; else ssh "${SSHO[@]}" "$h" "$@"; fi; }
g1(){ gen "$GEN1" "$*"; }
g2(){ gen "$GEN2" "$*"; }

if [ "$MODE" = v6 ]; then
  L=fd99:2::185 R=fd99:2::113 LNET=fd99:1::/64 RNET=fd99:201::/64 RIN=fd99:201::113 DUT3=fd99:1::185 IP="ip -6" PING="ping -6"
else
  L=10.99.2.185 R=10.99.2.113 LNET=10.99.1.0/24 RNET=10.99.201.0/24 RIN=10.99.201.113 DUT3=10.99.1.185 IP=ip PING=ping
fi
case $MODE in plain|v6) ENCAP="" MTU="mtu 1380 advmss 1320" ;;
              natt) ENCAP="encap espinudp 4500 4500 0.0.0.0" MTU="mtu 1380 advmss 1320" ;;
              frag) ENCAP="" MTU="" ;;
              *) echo "MODE must be plain|natt|frag|v6" >&2; exit 2 ;; esac
[ "$MODE" = v6 ] && MTU="mtu 1380 advmss 1300"
NATT_SOCK="sudo nohup python3 -c 'import socket,time;s=socket.socket(2,2);s.setsockopt(17,100,2);s.bind((str(),4500));time.sleep(1e9)' >/dev/null 2>&1 & echo \$! > /tmp/natt4500.pid"

pol_del(){ # local remote lnet rnet
  echo "for x in 'out $3 $4' 'in $4 $3' 'fwd $4 $3'; do set -- \$x; sudo ip xfrm policy delete src \$2 dst \$3 dir \$1 2>/dev/null; done; true;"
}

xfrm_side(){ # side_cmd local remote lnet rnet spi_out spi_in key_out key_in fwd
  local s="sudo ip xfrm"
  echo "$s state add src $2 dst $3 proto esp spi $6 reqid 77 mode tunnel aead 'rfc4106(gcm(aes))' $8 128 $ENCAP &&"
  echo "$s state add src $3 dst $2 proto esp spi $7 reqid 77 mode tunnel aead 'rfc4106(gcm(aes))' $9 128 $ENCAP &&"
  echo "$s policy add src $4 dst $5 dir out tmpl src $2 dst $3 proto esp reqid 77 mode tunnel &&"
  echo "$s policy add src $5 dst $4 dir in tmpl src $3 dst $2 proto esp reqid 77 mode tunnel &&"
  [ "${10}" = 1 ] && echo "$s policy add src $5 dst $4 dir fwd tmpl src $3 dst $2 proto esp reqid 77 mode tunnel &&"
  echo true
}

setup(){
  local k1 k2
  k1=0x$(openssl rand -hex 20) k2=0x$(openssl rand -hex 20)
  if [ "$DISENGAGE" = 1 ]; then d 'sudo vyos-offload-ask --port 0x10 disengage; sudo vyos-offload-ask --port 0x11 disengage' >/dev/null; fi
  # a wedged run never tears down, so clear what an earlier run left on the peer (and the DUT) first
  d "$(pol_del $L $R $LNET $RNET) sudo ip xfrm state deleteall reqid 77; $(xfrm_side x $L $R $LNET $RNET 0x7701 0x7702 $k1 $k2 1) && sudo $IP route replace $RNET via $R dev eth4 $MTU"
  g2 "$(pol_del $R $L $RNET $LNET) sudo ip xfrm state deleteall reqid 77; $(xfrm_side x $R $L $RNET $LNET 0x7702 0x7701 $k2 $k1 0) && sudo $IP addr replace $RIN dev lo && sudo $IP route replace $LNET via $L"
  g1 "sudo $IP route replace $RNET via $DUT3"
  if [ "$MODE" = natt ]; then d "$NATT_SOCK"; g2 "$NATT_SOCK"; fi
  g2 "pkill -f '^iperf3 -s -p 5277' ; iperf3 -s -p 5277 -B $RIN -D"
  g1 "$PING -c 3 -W 2 $RIN" | tail -1
}

teardown(){
  g1 "sudo $IP route del $RNET via $DUT3" 2>/dev/null || true
  g2 "pkill -f '^iperf3 -s -p 5277'; [ -f /tmp/natt4500.pid ] && sudo kill \$(cat /tmp/natt4500.pid) && sudo rm -f /tmp/natt4500.pid; $(pol_del $R $L $RNET $LNET) sudo ip xfrm state deleteall reqid 77; sudo $IP addr del $RIN dev lo" 2>/dev/null || true
  d "[ -f /tmp/natt4500.pid ] && sudo kill \$(cat /tmp/natt4500.pid) && sudo rm -f /tmp/natt4500.pid; $(pol_del $L $R $LNET $RNET) sudo ip xfrm state deleteall reqid 77; sudo $IP route del $RNET" 2>/dev/null || true
  if [ "$DISENGAGE" = 1 ]; then d 'sudo vyos-offload-ask --port 0x10 engage; sudo vyos-offload-ask --port 0x11 engage' >/dev/null || true; fi
}

# serial: log the console continuously; "collect" logs in and runs the wedge capture
serial(){ python3 - "$SER_HOST" "$SER_PORT" "$1" "$2" <<'PY'
import socket, sys, time
host, port, mode, out = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
s = socket.create_connection((host, port), timeout=10); s.settimeout(0.5)
log = open(out, 'ab')
def rd(until=None, t=10.0):
    buf, end = b'', time.time() + t
    while time.time() < end:
        try: d = s.recv(65536)
        except socket.timeout: d = b''
        if d:
            buf += d; log.write(d); log.flush()
            if until and until in buf: break
    return buf
def send(x): s.sendall(x.encode() + b'\r')
if mode == 'log':
    while True: rd(None, 3600)
send(''); b = rd(b'$ ', 5)
if b'login:' in b:
    send('vyos'); rd(b'assword:', 6); send('vyos'); rd(b'$ ', 20)
BM = 'for i in eth0 eth3 eth4; do printf "%s " $i; sudo python3 /tmp/bman-pool-count.py $i; done'
cmds = ['uptime; cat /proc/loadavg', BM, 'cat /proc/softirqs | head -12; cat /proc/interrupts | grep -iE "qman|bman|caam|jr|fman|eth" ',
        'sleep 5; cat /proc/softirqs | head -12; cat /proc/interrupts | grep -iE "qman|bman|caam|jr|fman|eth" ', BM,
        'ip -br link; ip -s link show eth0 | sed -n 3,6p; ip -s link show eth4 | sed -n 3,6p',
        'sudo ethtool -S eth0 | grep -vE ": 0$" | head -60', 'sudo ethtool -S eth4 | grep -vE ": 0$" | head -60',
        'sudo ip -s xfrm state | head -40', 'cat /proc/net/xfrm_stat | grep -v " 0$"',
        'echo l | sudo tee /proc/sysrq-trigger >/dev/null; sleep 2', 'echo w | sudo tee /proc/sysrq-trigger >/dev/null; sleep 2',
        'sudo dmesg | tail -n 300', 'echo SERCAP-END']
for c in cmds:
    send(c); rd(b'SERCAP-END\r\n' if 'SERCAP-END' in c else b'$ ', 90)
PY
}

run(){
  mkdir -p "$OUT"; echo "OUT=$OUT MODE=$MODE DIR=$DIR REPS=$REPS DUR=$DUR STREAMS=$STREAMS DISENGAGE=$DISENGAGE"
  scp -q -o BatchMode=yes -o IdentitiesOnly=yes ${RIG_KEY:+-i "$RIG_KEY"} bin/bman-pool-count.py "$DUT:/tmp/"
  d 'uname -r; cat /proc/sys/kernel/random/boot_id; cut -d. -f1 /proc/uptime; for i in eth0 eth3 eth4; do printf "%s " $i; sudo python3 /tmp/bman-pool-count.py $i; done' > "$OUT/dut-before.txt"
  serial log "$OUT/console.log" & slog=$!   # global: the EXIT trap runs after run() returns
  # $slog is the subshell running the function; python is its child
  stoplog(){ pkill -P "$slog" 2>/dev/null; kill "$slog" 2>/dev/null; true; }
  trap stoplog EXIT
  setup | tee "$OUT/setup.txt"
  local i r flag=${IPERF_EXTRA:-}; case $DIR in down) flag+=" -R" ;; bidir) flag+=" --bidir" ;; esac
  for i in $(seq 1 "$REPS"); do
    r=$(g1 "timeout $((DUR + 20)) iperf3 -c $RIN -p 5277 -P $STREAMS -t $DUR $flag -f g 2>&1 | grep -E '(receiver|sender)|error' | tail -2 | tr -s ' ' | tr '\n' ' '" || true)
    if d true 2>/dev/null || { sleep 15; d true 2>/dev/null; }; then
      echo "rep $i $(date -u +%T) ok ${r:-no-result}"; continue
    fi
    echo "WEDGE rep $i $(date -u +%T) last=${r:-none}: collecting over serial"
    stoplog; sleep 1
    serial collect "$OUT/wedge-collect.log" || true   # each command waits at most 90 s
    echo "collected $(wc -l < "$OUT/wedge-collect.log") lines -> $OUT/wedge-collect.log; DUT left wedged (cold power-cycle is the operator's step)"
    exit 1
  done
  teardown
  echo "DONE: no wedge in $REPS reps"
}

case ${1:-} in setup) setup ;; teardown) teardown ;; run) run ;; *) sed -n '2,20p' "$0"; exit 2 ;; esac
