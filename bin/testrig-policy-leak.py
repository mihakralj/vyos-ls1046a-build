#!/usr/bin/env python3
"""Request-to-containment leakage of an offloaded flow after a policy change (ASK2 plan Priority 1, §3.1.1).

Runs on dell2 (the receiver, 10.99.2.113 behind the DUT's eth4). dell1 (10.99.1.112, behind eth3) sends a
sequence-numbered UDP stream at RATE packets/s through the DUT; dell2 sends a REV_RATE reverse stream stamped with
its own send time, so conntrack sees replies, the flow is offloaded and both directions' records are measured. Once the DUT shows the flow [HW_OFFLOAD], dell2 fires the policy change on
the DUT over ssh and keeps receiving. Receive times and the trigger's start/return times all come from dell2's
clock, so no clock sync is needed.

Leakage = forward packets dell2 receives, plus reverse packets dell1 receives that dell2 sent, more than GRACE_MS
after the trigger command has returned (the policy must be in force by then; GRACE_MS covers frames already in
flight). A pass is 0 leaked packets in both directions.

Scenarios:
  commit  VyOS firewall commit adding forward rule 5 'drop udp dport PORT' (production path: the vyos_filter table,
          and its flowtable, are deleted and recreated, so the flow block unbinds and ask.ko withdraws its records)
  flush   nft insert of the same drop rule into the live chain, then ynl ask flush-flows (the revocation API)
  ctl     nft insert only: a positive control. The flowtable keeps bypassing the new rule, so this must leak;
          if it does not, the test cannot see a bypass and the other results mean nothing.

usage: testrig-policy-leak.py run SCENARIO [REPS]     (on dell2)
       testrig-policy-leak.py send DST PORT RATE SECS (started on dell1 by 'run')
env:   DUT=user@dut D1=user@dell1 (required for run), FAM=4|6 RATE=20000 REV_RATE=2000 GRACE_MS=5 PORT=40000+rep OUTDIR=~/testrig/out
"""
import json, os, socket, struct, subprocess, sys, threading, time

KEY = os.path.expanduser('~/.ssh/vyos_key')
SSH = ['ssh', '-n', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', '-i', KEY]
DUT = SSH + [os.environ.get('DUT', '')]
D1 = SSH + [os.environ.get('D1', '')]
FAM = os.environ.get('FAM', '4')
AF = socket.AF_INET6 if FAM == '6' else socket.AF_INET
SRC, DST = ('fd99:1::112', 'fd99:2::113') if FAM == '6' else ('10.99.1.112', '10.99.2.113')
RATE = int(os.environ.get('RATE', '20000'))
REV_RATE = int(os.environ.get('REV_RATE', '2000'))
GRACE = float(os.environ.get('GRACE_MS', '5')) / 1000
OUTDIR = os.environ.get('OUTDIR', os.path.expanduser('~/testrig/out'))
PKT = struct.Struct('!QQ')
CHAIN = 'ip6 vyos_filter VYOS_IPV6_FORWARD_filter' if FAM == '6' else 'ip vyos_filter VYOS_FORWARD_filter'


def send(dst, port, rate, secs):
    s = socket.socket(AF, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
    s.bind((SRC, port))
    s.connect((dst, port))
    log = open(os.path.expanduser(f'~/testrig/leak-rev-{port}.txt'), 'w')

    def rev():
        # Reverse packets carry dell2's send time, so dell2 can judge them on its own clock.
        while True:
            try:
                d = s.recv(64)
            except OSError:
                continue
            if len(d) >= PKT.size:
                log.write('%d\n' % PKT.unpack_from(d)[1])

    threading.Thread(target=rev, daemon=True).start()
    pad = b'\0' * 6
    gap, t0, n = 1.0 / rate, time.perf_counter(), 0
    end = t0 + secs
    while True:
        now = time.perf_counter()
        if now >= end:
            break
        due = int((now - t0) / gap)
        while n <= due:
            try:
                s.send(PKT.pack(n, time.time_ns()) + pad)
            except OSError:
                pass  # ENOBUFS / ICMP-induced errors: keep the pace
            n += 1
    log.flush()
    print(n)


def dut(cmd, check=True):
    r = subprocess.run(DUT + [cmd], capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f'DUT command failed ({r.returncode}): {cmd}\n{r.stdout}{r.stderr}')
    return r.stdout


def hw_offloaded(port):
    out = dut(f'sudo conntrack -L -f ipv{FAM} -p udp --dport {port} 2>/dev/null', check=False)
    return 'HW_OFFLOAD' in out, out.strip()


def vyos_cfg(cmds):
    body = '\n'.join(['source /opt/vyatta/etc/functions/script-template', 'configure', *cmds,
                      'commit || exit 1', 'exit'])
    return (f"cat > /tmp/leakcfg.sh <<'EOF'\n{body}\nEOF\n"
            "sg vyattacfg -c '/bin/vbash /tmp/leakcfg.sh'")


def trigger_cmd(scen, port):
    rule = f'udp dport {port} counter drop comment leakprobe{port}'
    if scen == 'commit':
        base = f'firewall ipv{FAM} forward filter rule 5'
        return vyos_cfg([f'set {base} action drop', f'set {base} protocol udp',
                         f'set {base} destination port {port}'])
    if scen == 'flush':
        return f"sudo nft insert rule {CHAIN} {rule} && sudo ynl --family fdo --do flush-flows --json '{{}}'"
    if scen == 'ctl':
        return f'sudo nft insert rule {CHAIN} {rule}'
    raise SystemExit(f'unknown scenario {scen}')


def cleanup(scen, port):
    if scen == 'commit':
        dut(vyos_cfg([f'delete firewall ipv{FAM} forward filter rule 5']), check=False)
    else:
        dut(f"h=$(sudo nft -a list chain {CHAIN} | sed -n 's/.*leakprobe{port} # handle \\([0-9]*\\)/\\1/p'); "
            f"[ -z \"$h\" ] || sudo nft delete rule {CHAIN} handle $h", check=False)
    dut(f'sudo conntrack -D -f ipv{FAM} -p udp --dport {port} >/dev/null 2>&1; true', check=False)


def one(scen, port):
    r = socket.socket(AF, socket.SOCK_DGRAM)
    r.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
    r.bind((DST, port))
    r.settimeout(0.2)
    rx, stop, peer = [], threading.Event(), []

    def recv():
        while not stop.is_set():
            try:
                d, a = r.recvfrom(64)
            except socket.timeout:
                continue
            seq = PKT.unpack_from(d)[0]
            rx.append((time.time(), seq))
            if not peer:
                peer.append(a)

    def reverse():
        # Constant-rate reverse stream: keeps conntrack replying and measures the reverse record.
        pad, gap, n = b'\0' * 6, 1.0 / REV_RATE, 0
        while not peer and not stop.is_set():
            time.sleep(0.01)
        t0 = time.perf_counter()
        while not stop.is_set():
            if time.perf_counter() - t0 >= n * gap:
                try:
                    r.sendto(PKT.pack(n, time.time_ns()) + pad, peer[0])
                except OSError:
                    pass
                n += 1
            else:
                time.sleep(gap / 4)
        rev_sent.append(n)

    rev_sent = []
    th = threading.Thread(target=recv, daemon=True)
    th.start()
    rth = threading.Thread(target=reverse, daemon=True)
    rth.start()
    secs = 60
    sender = subprocess.Popen(D1 + [f'FAM={FAM} python3 ~/testrig/testrig-policy-leak.py send {DST} {port} {RATE} {secs}'],
                              stdout=subprocess.PIPE, text=True)
    res = {'scenario': scen, 'fam': FAM, 'port': port, 'rate': RATE, 'grace_ms': GRACE * 1000}
    try:
        t_go = time.time()
        while time.time() - t_go < 30:
            hw, ct = hw_offloaded(port)
            if hw:
                break
            time.sleep(0.5)
        res['hw_before'] = hw
        res['ct_before'] = ct
        if not hw:
            res['verdict'] = 'NOT-OFFLOADED'
            return res
        time.sleep(2)
        t0 = time.time()
        out = dut(trigger_cmd(scen, port))
        t1 = time.time()
        time.sleep(8)
        res['ct_after'] = hw_offloaded(port)[1]
    finally:
        stop.set()
        cleanup(scen, port)
        sender.kill()
        subprocess.run(D1 + [f"pkill -f '^python3 .*testrig-policy-leak.py send {DST} {port} '"], capture_output=True)
    th.join()
    rth.join()
    rev = subprocess.run(D1 + [f'cat ~/testrig/leak-rev-{port}.txt; rm -f ~/testrig/leak-rev-{port}.txt'],
                         capture_output=True, text=True).stdout.split()
    rev = [int(x) / 1e9 for x in rev if x.isdigit()]
    rev_after = [t for t in rev if t > t1 + GRACE]
    res.update({'rev_sent': rev_sent[0] if rev_sent else None, 'rev_rx_before': len([t for t in rev if t < t0]),
                'rev_leaked': len(rev_after)})
    before = [s for t, s in rx if t < t0]
    during = [s for t, s in rx if t0 <= t <= t1 + GRACE]
    after = [(t, s) for t, s in rx if t > t1 + GRACE]
    res.update({'trigger_s': round(t1 - t0, 3), 'trigger_out': out.strip()[-300:],
                'rx_before': len(before), 'rx_during': len(during), 'leaked': len(after),
                'last_leak_after_return_ms': round((after[-1][0] - t1) * 1000, 1) if after else None,
                'rx_rate_before': round(len([1 for t, s in rx if t0 - 1 <= t < t0])),
                'verdict': ('PASS' if not after and not rev_after else 'LEAK') if scen != 'ctl' else
                           ('CONTROL-OK (leaks as expected)' if after and rev_after
                            else 'CONTROL-FAIL (no bypass seen in both directions)')})
    return res


def run(scen, reps):
    os.makedirs(OUTDIR, exist_ok=True)
    base = int(os.environ.get('PORT', '40000'))
    results = []
    for k in range(reps):
        res = one(scen, base + k)
        results.append(res)
        print(json.dumps({x: res.get(x) for x in ('scenario', 'fam', 'port', 'hw_before', 'trigger_s', 'rx_rate_before',
                                                  'rx_during', 'leaked', 'rev_rx_before', 'rev_leaked',
                                                  'last_leak_after_return_ms', 'verdict')}),
              flush=True)
        time.sleep(3)
    path = f'{OUTDIR}/policy-leak-{scen}-v{FAM}-{time.strftime("%Y%m%d-%H%M%S")}.json'
    json.dump(results, open(path, 'w'), indent=1)
    print('wrote', path)
    bad = [r for r in results if r['verdict'] not in ('PASS', 'CONTROL-OK (leaks as expected)')]
    return 1 if bad else 0


if __name__ == '__main__':
    if len(sys.argv) >= 6 and sys.argv[1] == 'send':
        send(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5]))
    elif len(sys.argv) >= 3 and sys.argv[1] == 'run':
        if not (os.environ.get('DUT') and os.environ.get('D1')):
            sys.exit('set DUT and D1 (ssh targets of the DUT and dell1)')
        sys.exit(run(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 3))
    else:
        print(__doc__)
        sys.exit(2)
