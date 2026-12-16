"""P0-8 / G3 tail: failed FE delete under policy revocation, then restart persistence.

Runs on a KUnit (debug) image only. One TCP flow is offloaded through the lan
interface; `ask.fault_fe_delete_tcp` is armed for that ingress FMan port and
destination port, then `flush-flows` (ASK_CMD_FLUSH_FLOWS) revokes. The delete
fails, so the record becomes an orphan: revocation must report UNRESOLVED, keep
admission fenced and pin ask.ko. A VyOS firewall commit then recreates the
flowtable (the production policy-change path); the fence, the unresolved count
and the orphan must survive it, and a second flush must stay UNRESOLVED.

The orphaned record may still forward until a cold boot. Cold-boot the board
after this test; do not disengage ports or unload ask.ko first.
"""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from ask2_offload import PORT_IDS, _assert_armed, _bench
from ask_fe_install_fault_board import CLIENT, SERVER, _info, _run, _tuple_flows
from ask_orch.artifacts import record

KNOB = "/sys/module/ask/parameters/fault_fe_delete_tcp"
DPORT, SPORT, SECONDS = 5411, 45411, 14
REVOKE_RETIRED, REVOKE_UNRESOLVED = 2, 4
DELETE_FAILED = re.compile(r"FE delete failed cookie=0x[0-9a-f]+ rc=-110; key quarantined")
UNRESOLVED_LOG = re.compile(r"policy revocation UNRESOLVED \(.*orphans=(\d+)")
COMMIT_RULE = 9411
COMMIT_SCRIPT = """source /opt/vyatta/etc/functions/script-template
configure
set firewall ipv4 forward filter rule {rule} action accept
set firewall ipv4 forward filter rule {rule} protocol tcp
set firewall ipv4 forward filter rule {rule} destination port {port}
commit
delete firewall ipv4 forward filter rule {rule}
commit
exit
"""


def _flush(dut):
    t0 = time.monotonic()
    result = dut.execute(["sudo", "ynl", "--family", "ask", "--do", "flush-flows", "--json", "{}"],
                         timeout=60)
    return result.rc, result.stdout, round(time.monotonic() - t0, 3)


def _refcnt(dut):
    return int(_run(dut, "cat", "/sys/module/ask/refcnt").strip())


def _table_handle(dut):
    head = _run(dut, "nft", "-a", "list", "table", "ip", "vyos_filter").splitlines()[0]
    return int(re.search(r"# handle (\d+)", head).group(1))


def _offloaded(flows):
    return [f for f in flows if f.get("offloaded")]


def _firewall_commit(dut):
    script = COMMIT_SCRIPT.format(rule=COMMIT_RULE, port=DPORT + 9)
    t0 = time.monotonic()
    result = dut.execute(["sg", "vyattacfg", "-c", "/bin/vbash -s"], data=script.encode(),
                         timeout=180, privileged=False)
    assert result.rc == 0, result.stdout[-2000:]
    return round(time.monotonic() - t0, 3), result.stdout[-2000:]


def _flow(pool, lan, wan, src, dst, sport, dport, seconds):
    server = pool.submit(wan.execute, ["python3", "-c", SERVER, dst, str(dport)], timeout=seconds + 60)
    time.sleep(1.5)
    client = pool.submit(lan.execute, ["python3", "-c", CLIENT, src, dst, str(sport), str(dport),
                                       str(seconds)], timeout=seconds + 50)
    return server, client


def _intact(server, client):
    sent, got = client.result(), server.result()
    assert sent.rc == 0 and got.rc == 0, (sent.stdout, got.stdout)
    sent = json.loads(sent.stdout.strip().splitlines()[-1])
    got = json.loads(got.stdout.strip().splitlines()[-1])
    return sent, got, sent == {k: got[k] for k in ("bytes", "sha256")}


def _probe_fenced(pool, dut, lan, wan, src, dst, sport, dport):
    """Run a fresh flow while fenced; return its samples and integrity."""
    server, client = _flow(pool, lan, wan, src, dst, sport, dport, 4)
    samples = []
    while not client.done():
        samples.append(_tuple_flows(dut, src, dst, sport, dport))
        time.sleep(0.25)
    sent, got, ok = _intact(server, client)
    return {"offloaded": [f for s in samples for f in _offloaded(s)], "samples": len(samples),
            "sent": sent, "received": got, "intact": ok}


@pytest.mark.portable
@pytest.mark.ask2
def test_failed_delete_stays_unresolved_across_firewall_commit(lab_report):
    bench = _bench()
    dut, lan, wan = (bench.endpoint(r) for r in ("dut", "lan", "wan"))
    if dut.execute(["test", "-w", KNOB]).rc:
        pytest.skip("FE delete fault needs a kunit=true (debug) image")
    _assert_armed(bench)
    hw_port = int(PORT_IDS[bench.dut["lan_if"]], 16)
    src, dst = bench.lan["address"], bench.wan["address"]
    assert _run(dut, "cat", KNOB).strip() == "0", "delete fault already armed"
    base = _info(dut)
    assert base["unresolved-flows"] == 0 and base["revoke-state"] != REVOKE_UNRESOLVED, base
    base_ref = _refcnt(dut)
    marker = f"ask-p0-8-{time.time_ns()}"
    _run(dut, "sh", "-c", f"echo {marker} > /dev/kmsg")

    with ThreadPoolExecutor(max_workers=4) as pool:
        server, client = _flow(pool, lan, wan, src, dst, SPORT, DPORT, SECONDS)
        deadline, pre = time.monotonic() + 6, []
        while time.monotonic() < deadline and not pre:
            pre = _offloaded(_tuple_flows(dut, src, dst, SPORT, DPORT))
            time.sleep(0.25)
        assert pre, "test flow never reached hardware"
        _run(dut, "sh", "-c", f"echo {(hw_port << 16) | DPORT} | sudo tee {KNOB} >/dev/null")
        armed = _run(dut, "cat", KNOB).strip()
        try:
            flush1 = _flush(dut)
        finally:
            knob_after = _run(dut, "cat", KNOB).strip()
            if knob_after != "0":
                _run(dut, "sh", "-c", f"echo 0 | sudo tee {KNOB} >/dev/null")
        after1 = _info(dut)
        ref1 = _refcnt(dut)
        post_tuple = _tuple_flows(dut, src, dst, SPORT, DPORT)
        probe1 = _probe_fenced(pool, dut, lan, wan, src, dst, SPORT + 1, DPORT + 1)
        sent, got, intact = _intact(server, client)

        handle_before = _table_handle(dut)
        commit_s, commit_out = _firewall_commit(dut)
        handle_after = _table_handle(dut)
        after_commit = _info(dut)
        ref2 = _refcnt(dut)
        probe2 = _probe_fenced(pool, dut, lan, wan, src, dst, SPORT + 2, DPORT + 2)
        flush2 = _flush(dut)
        after2 = _info(dut)

    log = _run(dut, "dmesg")
    log = log[log.rfind(marker):]
    unresolved_logs = [int(n) for n in UNRESOLVED_LOG.findall(log)]
    record("p0-8-result", {
        "hw_port": hw_port, "dport": DPORT, "armed": armed, "knob_after": knob_after,
        "base": base, "base_refcnt": base_ref, "pre": pre, "flush1": flush1, "after1": after1,
        "refcnt_after1": ref1, "tuple_after_flush": post_tuple, "probe_fenced": probe1,
        "victim_sent": sent, "victim_received": got, "victim_intact": intact,
        "commit_s": commit_s, "table_handles": [handle_before, handle_after], "commit_out": commit_out, "after_commit": after_commit,
        "refcnt_after_commit": ref2, "probe_after_commit": probe2, "flush2": flush2,
        "after2": after2, "unresolved_logs": unresolved_logs,
        "log": [line for line in log.splitlines() if "ask" in line][-60:],
    })

    assert armed == str((hw_port << 16) | DPORT), armed
    assert knob_after == "0", "the one-shot delete fault was not consumed"
    assert DELETE_FAILED.search(log), "no injected FE delete failure was logged"
    assert flush1[0] != 0, ("flush reported success over an orphan", flush1)
    assert after1["revoke-state"] == REVOKE_UNRESOLVED and after1["unresolved-flows"] >= 1, after1
    assert unresolved_logs and unresolved_logs[0] >= 1, unresolved_logs
    assert ref1 > base_ref, ("orphan did not pin ask.ko", base_ref, ref1)
    assert not probe1["offloaded"] and probe1["intact"], probe1
    assert intact, (sent, got)
    # Restart persistence: recreating the flowtable must not clear the fence.
    assert handle_after != handle_before, "firewall commit did not recreate vyos_filter"
    assert after_commit["revoke-state"] == REVOKE_UNRESOLVED, after_commit
    assert after_commit["unresolved-flows"] >= after1["unresolved-flows"], (after1, after_commit)
    assert ref2 >= ref1, (ref1, ref2)
    assert not probe2["offloaded"] and probe2["intact"], probe2
    assert flush2[0] != 0 and after2["revoke-state"] == REVOKE_UNRESOLVED, (flush2, after2)
    assert after2["unresolved-flows"] >= 1, after2


@pytest.mark.host
def test_log_matchers_parse_the_kernel_lines():
    log = ("[  9.1] ask: flow_offload: policy revoke FE delete failed cookie=0x2a rc=-110; "
           "key quarantined without retry\n"
           "[  9.2] ask: policy revocation UNRESOLVED (ft=0 hw=0 orphans=1 ft_rc=0 sweep_rc=-11 "
           "wgfp_rc=0 id_lost=0 exhausted=0 race=0); admission stays fenced\n")
    assert DELETE_FAILED.search(log)
    assert [int(n) for n in UNRESOLVED_LOG.findall(log)] == [1]
    assert REVOKE_RETIRED < REVOKE_UNRESOLVED
