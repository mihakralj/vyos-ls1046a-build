"""P0-6 / T-M6-A4: one-shot FE install refusal on a KUnit (debug) image.

Arms `ask.fault_fe_add_tcp` for one ingress FMan port and TCP destination port,
runs exactly one TCP flow through it and checks that the refused install left no
FE record, kept the flow forwarding in software, consumed the knob, counted one
hardware-error fallback and returned MURAM to its baseline. The flowtable may
retry the install later; the retry and the reverse direction are recorded, not
asserted, because they are separate installs the knob does not target.
"""

import hashlib
import ipaddress
import json
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from ask2_offload import PORT_IDS, _assert_armed, _bench
from ask_orch.artifacts import record

KNOB = "/sys/module/ask/parameters/fault_fe_add_tcp"
DPORT, SPORT, SECONDS = 5397, 45397, 6
REFUSAL = re.compile(r"^\[\s*(\d+)\.(\d{6})\].*injected FE install refusal cookie=0x[0-9a-f]+ "
                     r"hw_port=0x([0-9a-f]{2}) dport=(\d+)", re.MULTILINE)
ROLLBACK = re.compile(r"REPLACE rollback cookie=0x[0-9a-f]+ fe_flow_insert=-11\b")

SERVER = """
import hashlib, json, socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind((sys.argv[1], int(sys.argv[2])))
s.listen(1)
s.settimeout(30)
c, peer = s.accept()
h, n = hashlib.sha256(), 0
while True:
    b = c.recv(1 << 16)
    if not b:
        break
    h.update(b)
    n += len(b)
print(json.dumps({"peer": list(peer), "bytes": n, "sha256": h.hexdigest()}))
"""

CLIENT = """
import hashlib, json, socket, sys, time
src, dst, sport, dport, seconds = sys.argv[1:]
chunk = bytes(range(256)) * 256
h, n = hashlib.sha256(), 0
s = socket.create_connection((dst, int(dport)), timeout=10, source_address=(src, int(sport)))
end = time.monotonic() + float(seconds)
while time.monotonic() < end:
    s.sendall(chunk)
    h.update(chunk)
    n += len(chunk)
    time.sleep(0.005)
s.shutdown(socket.SHUT_WR)
s.recv(1)
s.close()
print(json.dumps({"bytes": n, "sha256": h.hexdigest()}))
"""


def refusal_times_ns(log, hw_port, dport):
    """Boot-clock times of the injected refusals for one port/dport."""
    return [int(m.group(1)) * 10**9 + int(m.group(2)) * 1000 for m in REFUSAL.finditer(log)
            if (int(m.group(3), 16), int(m.group(4))) == (hw_port, dport)]


def refusals(log, hw_port, dport):
    return len(refusal_times_ns(log, hw_port, dport))


def _run(endpoint, *argv, timeout=20):
    result = endpoint.execute(list(argv), timeout=timeout)
    assert result.rc == 0, (endpoint.role, argv, result.stdout)
    return result.stdout


def _info(dut):
    return json.loads(_run(dut, "ynl", "--family", "fdo", "--do", "get-info", "--output-json"))["info"]


def _muram(dut):
    return json.loads(_run(dut, "ynl", "--family", "fdo", "--do", "get-muram", "--output-json"))["muram"]


def _tuple_flows(dut, src, dst, sport, dport):
    flows = json.loads(_run(dut, "ynl", "--family", "fdo", "--dump", "dump-flows", "--output-json"))
    want = (ipaddress.ip_address(src).packed.hex(), ipaddress.ip_address(dst).packed.hex(),
            socket.IPPROTO_TCP, sport, dport)
    return [f for f in flows if (f["src-ip"], f["dst-ip"], f["l4-proto"], f["sport"], f["dport"]) == want]


@pytest.mark.portable
@pytest.mark.ask2
def test_fe_install_refusal_publishes_nothing(lab_report):
    bench = _bench()
    dut, lan, wan = (bench.endpoint(r) for r in ("dut", "lan", "wan"))
    if dut.execute(["test", "-w", KNOB]).rc:
        pytest.skip("FE install fault needs a kunit=true (debug) image")
    _assert_armed(bench)
    hw_port = int(PORT_IDS[bench.dut["lan_if"]], 16)
    src, dst = bench.lan["address"], bench.wan["address"]
    assert _run(dut, "cat", KNOB).strip() == "0", "fault knob already armed"
    assert not _tuple_flows(dut, src, dst, SPORT, DPORT), "stale record for the test tuple"

    base_info, base_muram = _info(dut), _muram(dut)
    marker = f"ask-p0-6-{time.time_ns()}"
    _run(dut, "sh", "-c", f"echo {marker} > /dev/kmsg")
    _run(dut, "sh", "-c", f"echo {(hw_port << 16) | DPORT} > {KNOB}")
    record("p0-6-armed", {"knob": _run(dut, "cat", KNOB).strip(), "hw_port": hw_port,
                          "dport": DPORT, "info": base_info, "muram": base_muram})
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            server = pool.submit(wan.execute, ["python3", "-c", SERVER, dst, str(DPORT)],
                                 timeout=SECONDS + 40)
            time.sleep(1.5)
            client = pool.submit(lan.execute, ["python3", "-c", CLIENT, src, dst, str(SPORT),
                                               str(DPORT), str(SECONDS)], timeout=SECONDS + 30)
            deadline, refused_at, during = time.monotonic() + SECONDS, None, []
            while time.monotonic() < deadline and not client.done():
                log = _run(dut, "dmesg")
                log = log[log.rfind(marker):]
                if refused_at is None and refusals(log, hw_port, DPORT):
                    refused_at = time.monotonic()
                    during.append({"after_refusal": _tuple_flows(dut, src, dst, SPORT, DPORT)})
                time.sleep(0.25)
            sent, got = client.result(), server.result()
    finally:
        knob_after = _run(dut, "cat", KNOB).strip()
        if knob_after != "0":
            _run(dut, "sh", "-c", f"echo 0 > {KNOB}")
    assert sent.rc == 0 and got.rc == 0, (sent.stdout, got.stdout)
    sent, got = json.loads(sent.stdout.strip().splitlines()[-1]), json.loads(got.stdout.strip().splitlines()[-1])

    log = _run(dut, "dmesg")
    log = log[log.rfind(marker):]
    time.sleep(3)
    end_info, end_muram = _info(dut), _muram(dut)
    reverse = _tuple_flows(dut, dst, src, DPORT, SPORT)
    record("p0-6-result", {
        "knob_after": knob_after, "refusals": refusals(log, hw_port, DPORT),
        "rollbacks": len(ROLLBACK.findall(log)), "during": during,
        "refused_ns": refusal_times_ns(log, hw_port, DPORT),
        "info_after": end_info, "muram_after": end_muram, "reverse_after_close": reverse,
        "sent": sent, "received": got,
        "log": [line for line in log.splitlines() if "flow_offload" in line][-40:],
    })

    assert knob_after == "0", "the one-shot fault was not consumed"
    assert refusals(log, hw_port, DPORT) == 1, "expected exactly one injected refusal"
    assert ROLLBACK.search(log), "refusal did not roll back the ASK owner"
    # The flowtable retries the install once the refusal returns -EAGAIN; the
    # one-shot is spent, so the retry may publish. Nothing may predate the refusal.
    refused_ns = refusal_times_ns(log, hw_port, DPORT)[0]
    assert during, "no sample was taken after the refusal"
    early = [f for f in during[0]["after_refusal"]
             if f.get("offloaded") and f["first-seen-ns"] <= refused_ns]
    assert not early, ("a record predates the refused install", refused_ns, early)
    assert (end_info["fallback"]["hw-error"] - base_info["fallback"]["hw-error"]) >= 1
    assert end_info["unresolved-flows"] == base_info["unresolved-flows"] == 0, end_info
    assert sent == {k: got[k] for k in ("bytes", "sha256")}, (sent, got)
    assert end_muram == base_muram, (base_muram, end_muram)


@pytest.mark.host
def test_refusal_matcher_counts_only_the_armed_port_and_dport():
    log = ("[ 1264.831872] ask: flow_offload: injected FE install refusal cookie=0x1a hw_port=0x10 dport=5397\n"
           "[ 1265.000001] ask: flow_offload: injected FE install refusal cookie=0x1b hw_port=0x11 dport=5397\n"
           "[ 1266.5] ask: flow_offload: injected FE install refusal cookie=0x1c hw_port=0x10 dport=53970\n")
    assert refusal_times_ns(log, 0x10, 5397) == [1264831872000]
    assert refusals(log, 0x11, 5397) == 1
    assert refusals(log, 0x10, 5398) == 0


COOKIE_KNOB = "/sys/module/ask/parameters/fault_cookie_nth"


@pytest.mark.portable
@pytest.mark.ask2
def test_cookie_allocation_failure_keeps_flow_in_software(lab_report):
    """`fault_cookie_nth=1` fails every cookie allocation while armed (global)."""
    bench = _bench()
    dut, lan, wan = (bench.endpoint(r) for r in ("dut", "lan", "wan"))
    if dut.execute(["test", "-w", COOKIE_KNOB]).rc:
        pytest.skip("cookie fault needs a kunit=true (debug) image")
    _assert_armed(bench)
    src, dst, sport, dport, armed_s = bench.lan["address"], bench.wan["address"], SPORT + 1, DPORT + 1, 3
    assert _run(dut, "cat", COOKIE_KNOB).strip() == "0", "cookie fault already armed"
    base_info, base_muram = _info(dut), _muram(dut)
    errors = ["dmesg", "--level=err,crit,alert,emerg"]
    base_errors = _run(dut, *errors)
    armed, disarmed = [], []
    _run(dut, "sh", "-c", f"echo 1 > {COOKIE_KNOB}")
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            server = pool.submit(wan.execute, ["python3", "-c", SERVER, dst, str(dport)],
                                 timeout=SECONDS + 40)
            time.sleep(1.5)
            client = pool.submit(lan.execute, ["python3", "-c", CLIENT, src, dst, str(sport),
                                               str(dport), str(SECONDS)], timeout=SECONDS + 30)
            end = time.monotonic() + armed_s
            while time.monotonic() < end:
                armed.append(_tuple_flows(dut, src, dst, sport, dport))
                time.sleep(0.25)
            _run(dut, "sh", "-c", f"echo 0 > {COOKIE_KNOB}")
            while not client.done():
                disarmed.append(_tuple_flows(dut, src, dst, sport, dport))
                time.sleep(0.25)
            sent, got = client.result(), server.result()
    finally:
        _run(dut, "sh", "-c", f"echo 0 > {COOKIE_KNOB}")
    assert sent.rc == 0 and got.rc == 0, (sent.stdout, got.stdout)
    sent, got = json.loads(sent.stdout.strip().splitlines()[-1]), json.loads(got.stdout.strip().splitlines()[-1])
    time.sleep(3)
    end_info, end_muram = _info(dut), _muram(dut)
    record("p0-6-cookie-result", {
        "armed_samples": armed, "retry_after_disarm": any(f.get("offloaded") for s in disarmed for f in s),
        "info_before": base_info, "info_after": end_info, "muram_before": base_muram,
        "muram_after": end_muram, "sent": sent, "received": got,
    })

    assert armed and not any(f.get("offloaded") for s in armed for f in s), armed
    assert sent == {k: got[k] for k in ("bytes", "sha256")}, (sent, got)
    assert _run(dut, "cat", COOKIE_KNOB).strip() == "0"
    assert end_info["num-flows"] == base_info["num-flows"], (base_info, end_info)
    assert end_info["unresolved-flows"] == 0, end_info
    assert end_muram == base_muram, (base_muram, end_muram)
    assert _run(dut, *errors) == base_errors, "new kernel errors during the cookie fault"
