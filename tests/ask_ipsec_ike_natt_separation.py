"""G9 W1-4 / T-M6-SP3: IKE and NAT-T control packet separation on an engaged WAN port.

Proves that UDP 500 IKE, UDP 4500 non-ESP-marker IKE (0x00000000), UDP 4500
1-byte NAT-T keepalives (0xff, 60-byte wire-padded on IPv4), UDP 4500 NAT-T
ESP-shaped frames (non-zero SPI) and raw ESP (proto 50) reach the kernel on an
engaged ASK2 WAN port before any inbound ESP record exists — both idle and
while the port is actively forwarding hardware-offloaded traffic. Also proves a
real UDP_ENCAP_ESPINUDP socket delivers non-ESP-marker IKE intact while
consuming 0xff keepalives in xfrm4_udp_encap_rcv() with zero XFRM errors.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import re
import time

import pytest

from ask2_offload import _assert_armed, _bench, _counted_since, _records

pytestmark = [pytest.mark.ask2, pytest.mark.portable, pytest.mark.backend("ask2")]

TABLE = "ask_w14_natt"
CONCURRENT_PORT = 5498

DUT_RECEIVER = r"""
import json, select, socket, struct, sys, time

af = socket.AF_INET if int(sys.argv[1]) == 4 else socket.AF_INET6
bind_ip = sys.argv[2]
exp_500 = int(sys.argv[3])
exp_4500_ike = int(sys.argv[4])
exp_4500_ka = int(sys.argv[5])
exp_4500_esp = int(sys.argv[6])
exp_raw_esp = int(sys.argv[7])
timeout_s = float(sys.argv[8])

s500 = socket.socket(af, socket.SOCK_DGRAM)
s4500 = socket.socket(af, socket.SOCK_DGRAM)
sesp = socket.socket(af, socket.SOCK_RAW, socket.IPPROTO_ESP)
for s in (s500, s4500, sesp):
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
s500.bind((bind_ip, 500))
s4500.bind((bind_ip, 4500))
sesp.bind((bind_ip, 0))

got = {"udp500": 0, "udp4500_ike": 0, "udp4500_ka": 0, "udp4500_esp": 0,
       "raw_esp": 0, "bad": 0, "sizes_500": [], "sizes_4500_ike": []}
want = exp_500 + exp_4500_ike + exp_4500_ka + exp_4500_esp + exp_raw_esp
print("READY", flush=True)
deadline = time.monotonic() + timeout_s
seen = 0
while seen < want and time.monotonic() < deadline:
    r, _, _ = select.select([s500, s4500, sesp], [], [], 0.2)
    for sock in r:
        data, _ = sock.recvfrom(4096)
        if sock is s500:
            if data[:8] == b"W14IKE50" and len(data) in (240, 1200):
                got["udp500"] += 1
                got["sizes_500"].append(len(data))
            else:
                got["bad"] += 1
            seen += 1
        elif sock is s4500:
            if data == b"\xff":
                got["udp4500_ka"] += 1
            elif data[:4] == b"\x00\x00\x00\x00" and data[4:12] == b"W14IKE45" and len(data) in (240, 1200):
                got["udp4500_ike"] += 1
                got["sizes_4500_ike"].append(len(data))
            elif data[:4] == b"\xa1\x04\x00\x01" and data[8:16] == b"W14NATTE":
                got["udp4500_esp"] += 1
            else:
                got["bad"] += 1
            seen += 1
        else:
            payload = data[(data[0] & 0x0f) * 4:] if af == socket.AF_INET else data
            if payload[:4] == b"\xa1\x04\x00\x02" and payload[8:16] == b"W14RAWES":
                got["raw_esp"] += 1
                seen += 1
for s in (s500, s4500, sesp):
    s.close()
got["sizes_500"] = sorted(set(got["sizes_500"]))
got["sizes_4500_ike"] = sorted(set(got["sizes_4500_ike"]))
print(json.dumps(got), flush=True)
"""

PEER_SENDER = r"""
import socket, struct, sys, time

af = socket.AF_INET if int(sys.argv[1]) == 4 else socket.AF_INET6
src_ip, dst_ip = sys.argv[2], sys.argv[3]
n_ike_small, n_ike_large, n_ka, n_natt_esp, n_raw_esp = map(int, sys.argv[4:9])

s500 = socket.socket(af, socket.SOCK_DGRAM)
s4500 = socket.socket(af, socket.SOCK_DGRAM)
sesp = socket.socket(af, socket.SOCK_RAW, socket.IPPROTO_ESP)
s500.bind((src_ip, 500))
s4500.bind((src_ip, 4500))
sesp.bind((src_ip, 0))

for i in range(n_ike_small):
    s500.sendto(b"W14IKE50" + struct.pack("!I", i) + b"A" * (240 - 12), (dst_ip, 500))
for i in range(n_ike_large):
    s500.sendto(b"W14IKE50" + struct.pack("!I", i) + b"B" * (1200 - 12), (dst_ip, 500))
for i in range(n_ike_small):
    s4500.sendto(b"\x00\x00\x00\x00W14IKE45" + struct.pack("!I", i) + b"C" * (240 - 16), (dst_ip, 4500))
for i in range(n_ike_large):
    s4500.sendto(b"\x00\x00\x00\x00W14IKE45" + struct.pack("!I", i) + b"D" * (1200 - 16), (dst_ip, 4500))
for _ in range(n_ka):
    s4500.sendto(b"\xff", (dst_ip, 4500))
    time.sleep(0.001)
for i in range(n_natt_esp):
    s4500.sendto(b"\xa1\x04\x00\x01" + struct.pack("!I", i + 1) + b"W14NATTE" + b"E" * 120, (dst_ip, 4500))
for i in range(n_raw_esp):
    sesp.sendto(b"\xa1\x04\x00\x02" + struct.pack("!I", i + 1) + b"W14RAWES" + b"F" * 120, (dst_ip, 0))

for s in (s500, s4500, sesp):
    s.close()
print("SENT", flush=True)
"""

ENCAP_RECEIVER = r"""
import json, select, socket, sys, time

bind_ip = sys.argv[1]
exp_ike = int(sys.argv[2])
timeout_s = float(sys.argv[3])

SOL_UDP = 17
UDP_ENCAP = 100
UDP_ENCAP_ESPINUDP = 2

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.setsockopt(SOL_UDP, UDP_ENCAP, UDP_ENCAP_ESPINUDP)
s.bind((bind_ip, 4500))
print("READY", flush=True)

ike = bad = 0
deadline = time.monotonic() + timeout_s
while time.monotonic() < deadline:
    r, _, _ = select.select([s], [], [], 0.25)
    if not r:
        if ike >= exp_ike:
            # Drain briefly to ensure 0xff keepalives were not delivered to userspace.
            r2, _, _ = select.select([s], [], [], 0.5)
            if not r2:
                break
            r = r2
        else:
            continue
    for sock in r:
        data, _ = sock.recvfrom(4096)
        if data[:4] == b"\x00\x00\x00\x00" and data[4:12] == b"W14ENCAP" and len(data) == 240:
            ike += 1
        else:
            bad += 1
s.close()
print(json.dumps({"ike": ike, "bad": bad}), flush=True)
"""


def _run(ep, *argv, check=True, timeout=20):
    res = ep.execute(list(argv), timeout=timeout)
    if check:
        assert res.rc == 0, (argv, res)
    return res


def _dut_wan_ips(dut, wan_if):
    data = json.loads(_run(dut, "ip", "-j", "addr", "show", "dev", wan_if).stdout)
    v4 = next(a["local"] for a in data[0]["addr_info"]
              if a["family"] == "inet" and a.get("scope") == "global")
    v6 = next(a["local"] for a in data[0]["addr_info"]
              if a["family"] == "inet6" and a.get("scope") == "global")
    return v4, v6


def _wan_rx_errors(dut, wan_if):
    out = _run(dut, "/sbin/ethtool", "-S", wan_if).stdout
    errs = {}
    for key in ("rx dma error", "rx frame physical error", "rx frame size error",
                "rx header error", "rx dropped [TOTAL]"):
        m = re.search(rf"^\s*{re.escape(key)}:\s*(\d+)\s*$", out, re.M)
        if m:
            errs[key] = int(m.group(1))
    return errs


def _xfrm_stat(dut):
    out = _run(dut, "cat", "/proc/net/xfrm_stat", check=False).stdout
    return {m[1]: int(m[2]) for m in re.finditer(r"^(\S+)\s+(\d+)$", out, re.M)}


def _assert_no_ike_listeners(dut):
    out = _run(dut, "ss", "-Hlun", "( sport = :500 or sport = :4500 )").stdout.strip()
    assert not out, f"unexpected UDP 500/4500 listener on DUT:\n{out}"


def _probe_family(bench, family, dut_ip, peer_ip):
    dut, wan = bench.endpoint("dut"), bench.endpoint("wan")
    n_small, n_large, n_ka, n_natt_esp, n_raw_esp = 20, 20, 50, 20, 20
    with ThreadPoolExecutor(max_workers=2) as pool:
        rx_fut = pool.submit(
            _run, dut, "python3", "-c", DUT_RECEIVER,
            str(family), dut_ip,
            str(n_small + n_large), str(n_small + n_large),
            str(n_ka), str(n_natt_esp), str(n_raw_esp), "10",
            timeout=20,
        )
        time.sleep(0.8)
        tx_res = _run(
            wan, "python3", "-c", PEER_SENDER,
            str(family), peer_ip, dut_ip,
            str(n_small), str(n_large), str(n_ka), str(n_natt_esp), str(n_raw_esp),
            timeout=20,
        )
        assert "SENT" in tx_res.stdout, tx_res
        rx_res = rx_fut.result()
    lines = [l.strip() for l in rx_res.stdout.splitlines() if l.strip()]
    assert lines and lines[0] == "READY", rx_res.stdout
    got = json.loads(lines[-1])
    assert got == {
        "udp500": n_small + n_large,
        "udp4500_ike": n_small + n_large,
        "udp4500_ka": n_ka,
        "udp4500_esp": n_natt_esp,
        "raw_esp": n_raw_esp,
        "bad": 0,
        "sizes_500": [240, 1200],
        "sizes_4500_ike": [240, 1200],
    }, (family, got)
    return got


@pytest.mark.parametrize("family", [4, 6])
def test_ike_and_natt_control_reach_kernel_on_engaged_wan(lab_report, family):
    bench = _bench()
    _assert_armed(bench)
    dut, wan_if = bench.endpoint("dut"), bench.dut["wan_if"]
    _assert_no_ike_listeners(dut)
    dut_v4, dut_v6 = _dut_wan_ips(dut, wan_if)
    dut_ip = dut_v4 if family == 4 else dut_v6
    peer_ip = bench.wan["address" if family == 4 else "address6"]

    before_err = _wan_rx_errors(dut, wan_if)
    before_rec = _records(bench)
    got = _probe_family(bench, family, dut_ip, peer_ip)
    after_err = _wan_rx_errors(dut, wan_if)
    assert after_err == before_err, (before_err, after_err)
    assert _counted_since(bench, before_rec) == 0, "control packets must not hit routed ehash"
    assert got["bad"] == 0


def test_udp_encap_espinudp_socket_separates_ike_and_keepalive(lab_report):
    bench = _bench()
    _assert_armed(bench)
    dut, wan, wan_if = bench.endpoint("dut"), bench.endpoint("wan"), bench.dut["wan_if"]
    _assert_no_ike_listeners(dut)
    dut_v4, _ = _dut_wan_ips(dut, wan_if)
    peer_v4 = bench.wan["address"]
    n_ike, n_ka = 20, 20

    with ExitStack() as cleanup:
        _run(dut, "nft", "delete", "table", "inet", TABLE, check=False)
        _run(dut, "nft", f"add table inet {TABLE}")
        cleanup.callback(_run, dut, "nft", "delete", "table", "inet", TABLE, check=False)
        _run(dut, "nft", f"add counter inet {TABLE} udp4500_in")
        _run(dut, "nft", f"add chain inet {TABLE} input {{ type filter hook input priority -10; policy accept; }}")
        _run(dut, "nft", f"add rule inet {TABLE} input iifname \"{wan_if}\" ip saddr {peer_v4} ip daddr {dut_v4} udp dport 4500 counter name udp4500_in")

        before_xfrm = _xfrm_stat(dut)
        before_err = _wan_rx_errors(dut, wan_if)
        with ThreadPoolExecutor(max_workers=2) as pool:
            rx_fut = pool.submit(
                _run, dut, "python3", "-c", ENCAP_RECEIVER, dut_v4, str(n_ike), "10", timeout=20,
            )
            time.sleep(0.8)
            _run(
                wan, "python3", "-c",
                f"import socket, struct, time; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); "
                f"s.bind(({peer_v4!r}, 4500)); "
                f"[s.sendto(b'\\x00\\x00\\x00\\x00W14ENCAP' + struct.pack('!I', i) + b'K' * 224, ({dut_v4!r}, 4500)) for i in range({n_ike})]; "
                f"[(s.sendto(b'\\xff', ({dut_v4!r}, 4500)), time.sleep(0.002)) for _ in range({n_ka})]; s.close()",
                timeout=20,
            )
            rx_res = rx_fut.result()

        lines = [l.strip() for l in rx_res.stdout.splitlines() if l.strip()]
        assert lines and lines[0] == "READY", rx_res.stdout
        got = json.loads(lines[-1])
        assert got == {"ike": n_ike, "bad": 0}, got

        nft_out = json.loads(_run(dut, "nft", "-j", "list", "counter", "inet", TABLE, "udp4500_in").stdout)
        pkts = [item["counter"]["packets"] for item in nft_out["nftables"] if "counter" in item]
        assert pkts == [n_ike + n_ka], (pkts, nft_out)
        assert _wan_rx_errors(dut, wan_if) == before_err
        after_xfrm = _xfrm_stat(dut)
        in_err_deltas = {k: after_xfrm.get(k, 0) - before_xfrm.get(k, 0)
                         for k in after_xfrm if k.startswith("XfrmIn") and after_xfrm.get(k, 0) != before_xfrm.get(k, 0)}
        assert not in_err_deltas, in_err_deltas


def test_ike_and_natt_control_under_concurrent_hw_offload(lab_report):
    bench = _bench()
    _assert_armed(bench)
    dut, lan, wan = bench.endpoint("dut"), bench.endpoint("lan"), bench.endpoint("wan")
    wan_if = bench.dut["wan_if"]
    _assert_no_ike_listeners(dut)
    dut_v4, _ = _dut_wan_ips(dut, wan_if)
    peer_v4 = bench.wan["address"]

    with ExitStack() as cleanup:
        srv = _run(wan, "iperf3", "-s", "-D", "-p", str(CONCURRENT_PORT))
        assert srv.rc == 0
        cleanup.callback(_run, wan, "pkill", "-f", f"iperf3 -s -D -p {CONCURRENT_PORT}", check=False)

        before_err = _wan_rx_errors(dut, wan_if)
        before_rec = _records(bench)
        with ThreadPoolExecutor(max_workers=2) as pool:
            load_fut = pool.submit(
                _run, lan, "iperf3", "-4", "-c", peer_v4, "-p", str(CONCURRENT_PORT),
                "-u", "-b", "400M", "-l", "1200", "-t", "6", "-J", timeout=30,
            )
            time.sleep(2.0)
            got = _probe_family(bench, 4, dut_v4, peer_v4)
            load_res = load_fut.result()

        summary = json.loads(load_res.stdout)["end"]["sum"]
        assert summary["packets"] > 5000, summary
        assert _counted_since(bench, before_rec) >= 0.5 * summary["packets"], "background flow did not hit hardware"
        assert _wan_rx_errors(dut, wan_if) == before_err
        assert got["bad"] == 0
