#!/usr/bin/env python3
"""dual_trex_ladder.py: flow-admission ladder on two single-port TRex servers (one per generator, each port cabled to
one DUT port), timed on the DUT's own clock. Run it through bin/testrig-dual-trex-ladder.sh, which binds the NICs and
starts TRex.

Per flow count and rep: start a 10 Hz sampler on the DUT (offloaded directions, nf_conntrack_count), wait until the DUT
has drained, hold N bidirectional UDP flows (bin/trex/fdo_udp.py, 64 B) at --hold per side until >= 99.5 % are
offloaded or --max-hold s, stop, run a --trial-s trial at --trial per side. From the samples: t_first_hw and t_full,
both counted from the sample where conntrack jumps (the first packets). A remote poll that stamps the time before a
slow read (the earlier dual-TRex harness: ssh + python + YNL, ~1 s) has 1-2 s resolution and reads early; this
does not, and both DUT kinds are timed the same way. Sampler cost: ~3 % of the four CPUs on either DUT.

Usage: dual_trex_ladder.py --s1 HOST --s2 HOST --dut USER@HOST --kind fdo|ask2|vendor [--key FILE] [--reps N] FLOWS...
"""
import argparse, json, os, subprocess, sys, time
sys.path.insert(0, "/opt/trex/automation/trex_control_plane/interactive")
from trex.stl.api import STLClient, STLProfile

PROFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fdo_udp.py")
GEN_IP = ("10.99.1.112", "10.99.2.113")   # gen1 -> DUT eth3, gen2 -> DUT eth4 (fdo_udp.py addresses)
MAX_S = 600                                # sampler exits by itself after this, whatever happens here

# Each sampler prints "monotonic_s offloaded_directions ct_count" ~10 times a second.
_FDO_SAMPLER = ("/tmp/ladsamp.py", "sudo ", "python3", f"""import sys, time
sys.path.insert(0, "/usr/share/ynl")
from pyynl.lib import YnlFamily
y = YnlFamily("/usr/share/ynl/specs/fdo.yaml", "")
end = time.monotonic() + {MAX_S}
while time.monotonic() < end:
    n = y.do("get-info", {{}})["info"]["num-flows"]
    ct = open("/proc/sys/net/netfilter/nf_conntrack_count").read().strip()
    print(f"{{time.monotonic():.2f}} {{n}} {{ct}}", flush=True)
    time.sleep(0.1)
""")
SAMPLER = {
    "fdo": _FDO_SAMPLER,
    "ask2": _FDO_SAMPLER,
    # OpenWrt: no python3 and busybox has no sub-second sleep; ucode has sleep(ms). /proc/uptime is CLOCK_BOOTTIME.
    "vendor": ("/tmp/ladsamp.uc", "", "ucode", f"""import {{ popen, readfile, stdout }} from 'fs';
let end = time() + {MAX_S};
while (time() < end) {{
	let p = popen('ask-flowtable status'), s = p.read('all');
	p.close();
	let m = match(s, /"entries": ([0-9]+)/);
	print(split(readfile('/proc/uptime'), ' ')[0], ' ', m ? m[1] : -1, ' ',
	      trim(readfile('/proc/sys/net/netfilter/nf_conntrack_count')), '\\n');
	stdout.flush();
	sleep(100);
}}
"""),
}


def ssh(a, cmd, inp=None):
    k = ["-i", a.key, "-o", "IdentitiesOnly=yes"] if a.key else []
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *k, a.dut, cmd],
                          input=inp, capture_output=True, text=True, timeout=60).stdout


def last_sample(a):
    f = ssh(a, "tail -n 1 /tmp/ladsamp.txt").split()
    return (int(f[1]), int(f[2])) if len(f) == 3 else (-1, -1)


def timeline(rows, flows, start):
    """t_first_hw and t_full in s from the conntrack jump at or after row index start (None if not reached)."""
    jump = min(500, max(1, flows // 4))
    t0 = next((rows[i][0] for i in range(max(1, start), len(rows)) if rows[i][2] - rows[i - 1][2] >= jump), None)
    if t0 is None:
        return None, None
    after = [r for r in rows if r[0] >= t0]
    first = next((r[0] for r in after if r[1] > 0), None)
    full = next((r[0] for r in after if r[1] // 2 >= flows * 0.995), None)
    rnd = lambda t: None if t is None else round(t - t0, 2)
    return rnd(first), rnd(full)


def step(a, c, flows, rep):
    path, sudo, interp, text = SAMPLER[a.kind]
    ssh(a, f"cat > {path}", text)
    ssh(a, f"{sudo}setsid sh -c 'echo $$ > /tmp/ladsamp.pid; exec {interp} {path}' > /tmp/ladsamp.txt 2>&1 < /dev/null &")
    try:
        t = time.monotonic()                              # drain: nothing offloaded, conntrack (almost) empty
        while time.monotonic() - t < 300:
            dirs, ct = last_sample(a)
            if dirs == 0 and 0 <= ct < 300:
                break
            time.sleep(2)
        else:   # a full conntrack table also starves ssh to the DUT; a later step would start on stale flows
            raise RuntimeError(f"DUT did not drain in 300 s (last sample: {dirs} directions, {ct} conntracks)")
        drain_s = round(time.monotonic() - t)
        start = int(ssh(a, "wc -l < /tmp/ladsamp.txt").strip() or 0)
        for i, cl in enumerate(c):
            cl.reset(ports=[0])
            cl.add_streams(STLProfile.load_py(PROFILE, port_id=i, size=64, flows=flows).get_streams(), ports=[0])
        for cl in c:
            cl.start(ports=[0], mult=a.hold)
        t, best, since = time.monotonic(), -1, time.monotonic()
        while time.monotonic() - t < a.max_hold:
            time.sleep(1)
            dirs, _ = last_sample(a)
            if dirs // 2 >= flows * 0.995:
                break
            if dirs > best:
                best, since = dirs, time.monotonic()
            elif time.monotonic() - since > 20:          # no progress for 20 s: report what was reached
                break
        for cl in c:
            cl.stop(ports=[0])
        time.sleep(0.5)
        for cl in c:
            cl.clear_stats()
            cl.start(ports=[0], mult=a.trial)
        time.sleep(a.trial_s)
        for cl in c:
            cl.stop(ports=[0])
        time.sleep(1)
        s = [cl.get_stats()[0] for cl in c]
    finally:
        ssh(a, f"{sudo}kill $(cat /tmp/ladsamp.pid) 2>/dev/null")
    rows = []
    for line in ssh(a, "cat /tmp/ladsamp.txt").splitlines():
        f = line.split()
        if len(f) == 3 and f[1].lstrip("-").isdigit() and f[2].isdigit():
            rows.append((float(f[0]), int(f[1]), int(f[2])))
    if len(rows) <= start:
        raise RuntimeError(f"sampler file unreadable or truncated ({len(rows)} rows, traffic began at row {start})")
    first, full = timeline(rows, flows, start)
    tx, rx = sum(x["opackets"] for x in s), sum(x["ipackets"] for x in s)
    return dict(kind=a.kind, flows=flows, rep=rep, drain_s=drain_s, t_first_hw_s=first, t_full_s=full,
                max_offloaded=max((r[1] // 2 for r in rows[start:]), default=0), samples=len(rows) - start,
                trial_rx_mpps=round(rx / a.trial_s / 1e6, 4), trial_drop_pct=round(100.0 * max(0, tx - rx) / max(1, tx), 5))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--s1", required=True)
    ap.add_argument("--s2", required=True)
    ap.add_argument("--dut", required=True)
    ap.add_argument("--kind", choices=SAMPLER, required=True)
    ap.add_argument("--key", default="")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--hold", default="100kpps")
    ap.add_argument("--max-hold", type=int, default=120)
    ap.add_argument("--trial", default="1.5mpps")
    ap.add_argument("--trial-s", type=int, default=30)
    ap.add_argument("flows", type=int, nargs="+")
    a = ap.parse_args()
    sudo = SAMPLER[a.kind][1]
    c = [STLClient(server=h, verbose_level="error") for h in (a.s1, a.s2)]
    for cl in c:
        cl.connect()
    try:
        for cl in c:
            cl.reset(ports=[0])
            cl.set_service_mode(ports=[0], enabled=True)
            cl.resolve(ports=[0])                         # ARP for the DUT gateway: TRex resolves only at startup
            cl.set_service_mode(ports=[0], enabled=False)
        macs = [cl.get_port_attr(0)["src_mac"] for cl in c]
        ssh(a, "; ".join(f"{sudo}ip neigh replace {ip} lladdr {m} dev {d} nud permanent"
                         for ip, m, d in zip(GEN_IP, macs, ("eth3", "eth4"))))
        for flows in a.flows:
            for rep in range(1, a.reps + 1):
                print("LADDER:", json.dumps(step(a, c, flows, rep)), flush=True)
    finally:
        ssh(a, "; ".join(f"{sudo}ip neigh del {ip} dev {d}" for ip, d in zip(GEN_IP, ("eth3", "eth4"))))
        for cl in c:
            cl.disconnect()


if __name__ == "__main__":
    main()
