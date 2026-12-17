"""W1-6c: NAT-T UDP encapsulation (RFC 3948) packet offload gate.

Verifies on a cold-booted ASK2 DUT with ask.ipsec=1, ask.ipsec_steer=1, and
esp-hw-offload enabled:
  1. UDP_ENCAP_ESPINUDP_NON_IKE, zero ports, and transport-mode NAT-T are refused.
  2. Bidirectional UDP 4500 NAT-T ESP SAs offload in hardware across both
     outbound (LAN -> SEC -> O/H 0x05 Row 0 -> WAN) and inbound
     (WAN 0x06+0x17+0x03 -> SEC -> O/H 0x05 -> LAN) while W1-4 IKE (UDP 500,
     UDP 4500 0x00000000) and 0xff keepalives continue reaching the host.
  3. Outbound NAT-T shared O/H 0x05 refcounting survives rekey overlap, and
     >16 inbound NAT-T SPIs on the same 5-tuple fall back cleanly to CPU
     on the 17th+ SPI without tearing down existing SPIs or KASAN splats.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import re
import secrets
import time

import pytest

from ask2_offload import _assert_armed, _bench, _counted_since, _records

pytestmark = [pytest.mark.ask2, pytest.mark.portable, pytest.mark.backend("ask2")]

PEER_INNER = "198.18.241.2"
INNER_DEV = "asknatt0"
NATT_PORT = 4500
IPERF_PORT = 5499
REQIDS = {"in": "49701", "out": "49702", "out2": "49703"}

W14_PROBE_RX = r"""
import json, select, socket, sys, time

bind_ip = sys.argv[1]
exp_500 = int(sys.argv[2])
exp_4500_ike = int(sys.argv[3])
exp_4500_ka = int(sys.argv[4])
timeout_s = float(sys.argv[5])

s500 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s4500 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for s in (s500, s4500):
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s500.bind((bind_ip, 500))
s4500.bind((bind_ip, 4500))

got = {"udp500": 0, "udp4500_ike": 0, "udp4500_ka": 0, "bad": 0}
want = exp_500 + exp_4500_ike + exp_4500_ka
print("READY", flush=True)
deadline = time.monotonic() + timeout_s
seen = 0
while seen < want and time.monotonic() < deadline:
    r, _, _ = select.select([s500, s4500], [], [], 0.2)
    for sock in r:
        data, _ = sock.recvfrom(4096)
        if sock is s500:
            if data[:8] == b"W16CNAT5":
                got["udp500"] += 1
            else:
                got["bad"] += 1
        else:
            if data == b"\xff":
                got["udp4500_ka"] += 1
            elif data[:4] == b"\x00\x00\x00\x00" and data[4:12] == b"W16CNAT4":
                got["udp4500_ike"] += 1
            else:
                got["bad"] += 1
        seen += 1
s500.close()
s4500.close()
print(json.dumps(got), flush=True)
"""

W14_PROBE_TX = r"""
import socket, struct, sys, time

src_ip, dst_ip = sys.argv[1], sys.argv[2]
n_500, n_4500_ike, n_ka = map(int, sys.argv[3:6])

s500 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s4500 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s500.bind((src_ip, 500))
s4500.bind((src_ip, 4500))
for i in range(n_500):
    s500.sendto(b"W16CNAT5" + struct.pack("!I", i) + b"A" * 200, (dst_ip, 500))
for i in range(n_4500_ike):
    s4500.sendto(b"\x00\x00\x00\x00W16CNAT4" + struct.pack("!I", i) + b"B" * 200, (dst_ip, 4500))
for _ in range(n_ka):
    s4500.sendto(b"\xff", (dst_ip, 4500))
    time.sleep(0.001)
s500.close()
s4500.close()
print("SENT", flush=True)
"""


NATT_SOCK_DAEMON = (
    "import socket, sys, time; "
    "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); "
    "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); "
    "s.setsockopt(socket.IPPROTO_UDP, 100, 2); "
    "s.bind((sys.argv[1], int(sys.argv[2]))); "
    "time.sleep(120)"
)


def _start_espinudp_socket(ep, cleanup, ip_addr, port=NATT_PORT):
    tag = f"ask_natt_espinudp_{port}"
    res = _run(
        ep, "sh", "-c",
        f"nohup python3 -c '{NATT_SOCK_DAEMON}' {ip_addr} {port} {tag} >/dev/null 2>&1 & echo $!",
    )
    pid = res.stdout.strip().splitlines()[-1]
    cleanup.callback(_run, ep, "kill", pid, check=False)


def _run(ep, *argv, check=True, timeout=20):
    res = ep.execute(list(argv), timeout=timeout)
    if check:
        assert res.rc == 0, (argv, res)
    return res


def _add(ep, cleanup, add, delete, *, check=True):
    res = _run(ep, *add, check=check)
    if res.rc == 0:
        cleanup.callback(_run, ep, *delete, check=False)
    return res


def _dut_v4(ep, ifname):
    data = json.loads(_run(ep, "ip", "-j", "-4", "addr", "show", "dev", ifname).stdout)
    return next(a["local"] for a in data[0]["addr_info"] if a.get("scope") == "global")


def _dut_v6(ep, ifname):
    data = json.loads(_run(ep, "ip", "-j", "-6", "addr", "show", "dev", ifname).stdout)
    return next(a["local"] for a in data[0]["addr_info"] if a.get("scope") == "global")


def _route_info(ep, dst_ip):
    route, = json.loads(_run(ep, "ip", "-j", "route", "get", dst_ip).stdout)
    return route["dev"], route.get("gateway")


def _xfrm_stat(ep):
    out = _run(ep, "cat", "/proc/net/xfrm_stat", check=False).stdout
    return {m[1]: int(m[2]) for m in re.finditer(r"^(\S+)\s+(\d+)$", out, re.M)}


def _dmesg_bad_lines(dut):
    out = _run(dut, "dmesg", "-t", check=False).stdout
    pat = re.compile(r"BUG:|KASAN:|possible recursive locking|WARNING: CPU:|lockdep", re.I)
    return [line for line in out.splitlines() if pat.search(line)]


def _require_natt_dut(bench, *, require_steer=False):
    dut, wan_if = bench.endpoint("dut"), bench.dut["wan_if"]
    ipsec = _run(dut, "cat", "/sys/module/ask/parameters/ipsec", check=False)
    if ipsec.rc != 0 or ipsec.stdout.strip() != "Y":
        pytest.skip("W1-6c requires a cold-booted ASK2 image with ask.ipsec=1")
    if require_steer:
        steer = _run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer", check=False)
        if steer.rc != 0 or steer.stdout.strip() != "Y":
            pytest.skip("W1-6c steered test requires ask.ipsec_steer=1")
        _assert_armed(bench)
    features = _run(dut, "ethtool", "-k", wan_if).stdout
    assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M), (wan_if, features)
    return dut, wan_if


def _install_natt_sa(ep, cleanup, src, dst, direction, spi, reqid, key_hex,
                     *, sport=NATT_PORT, dport=NATT_PORT, offload_dev=None,
                     mode="tunnel", encap_type="espinudp", check=True):
    state_id = ("src", src, "dst", dst, "proto", "esp", "spi", spi)
    cmd = [
        "ip", "xfrm", "state", "add", *state_id,
        "mode", mode, "reqid", reqid,
        "aead", "rfc4106(gcm(aes))", key_hex, "128",
        "encap", encap_type, str(sport), str(dport), "0.0.0.0",
    ]
    if direction == "in":
        cmd += ["replay-window", "32"]
    if offload_dev:
        cmd += ["offload", "packet", "dev", offload_dev, "dir", direction]
    return _add(ep, cleanup, cmd, ("ip", "xfrm", "state", "delete", *state_id), check=check)


def _install_tunnel_policies(ep, cleanup, local_outer, peer_outer, local_in, peer_in,
                             out_spi, out_reqid, in_reqid, *, offload_dev=None):
    for p_dir, s_in, d_in, reqid, spi in (
        ("out", local_in, peer_in, out_reqid, out_spi),
        ("in", peer_in, local_in, in_reqid, None),
        ("fwd", peer_in, local_in, in_reqid, None),
    ):
        src, dst = (local_outer, peer_outer) if p_dir == "out" else (peer_outer, local_outer)
        tmpl = ("src", src, "dst", dst, "proto", "esp", *(("spi", spi) if spi else ()))
        sel = ("src", f"{s_in}/32", "dst", f"{d_in}/32", "dir", p_dir)
        cmd = [
            "ip", "xfrm", "policy", "add", *sel,
            "tmpl", *tmpl, "mode", "tunnel", "reqid", reqid, "level", "required",
        ]
        if offload_dev and p_dir != "fwd":
            cmd += ["offload", "packet", "dev", offload_dev]
        _add(ep, cleanup, cmd, ("ip", "xfrm", "policy", "delete", *sel))


def test_natt_refuses_non_ike_zero_ports_and_transport_mode(lab_report):
    bench = _bench()
    dut, wan_if = _require_natt_dut(bench)
    dut_v4 = _dut_v4(dut, wan_if)
    peer_v4 = bench.wan["address"]
    key_hex = "0x" + secrets.token_hex(20)

    with ExitStack() as cleanup:
        for spi, mode, encap_type, sport, dport in (
            ("0xa36c0091", "tunnel", "espinudp-nonike", NATT_PORT, NATT_PORT),
            ("0xa36c0092", "tunnel", "espinudp", 0, NATT_PORT),
            ("0xa36c0093", "tunnel", "espinudp", NATT_PORT, 0),
            ("0xa36c0094", "transport", "espinudp", NATT_PORT, NATT_PORT),
        ):
            res = _install_natt_sa(
                dut, cleanup, dut_v4, peer_v4, "out", spi, "49799", key_hex,
                sport=sport, dport=dport, offload_dev=wan_if,
                mode=mode, encap_type=encap_type, check=False,
            )
            assert res.rc != 0, (spi, mode, encap_type, sport, dport, res)

        # Outer-IPv6 NAT-T (UDP 4500 over IPv6) must be refused cleanly for SW fallback.
        dut_v6 = _dut_v6(dut, wan_if)
        peer_v6 = bench.wan.get("address6")
        if peer_v6:
            res6 = _install_natt_sa(
                dut, cleanup, dut_v6, peer_v6, "out", "0xa36c0095", "49799", key_hex,
                sport=NATT_PORT, dport=NATT_PORT, offload_dev=wan_if,
                mode="tunnel", encap_type="espinudp", check=False,
            )
            assert res6.rc != 0, ("outer_v6+natt", res6)


def test_natt_bidirectional_udp4500_offload_and_w14_separation(lab_report):
    bench = _bench()
    dut, wan_if = _require_natt_dut(bench, require_steer=True)
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")
    dut_v4 = _dut_v4(dut, wan_if)
    dut_lan_v4 = _dut_v4(dut, bench.dut["lan_if"])
    peer_v4 = bench.wan["address"]
    lan_v4 = bench.lan["address"]
    wan_if_peer, _ = _route_info(wan, dut_v4)
    lan_if, lan_gw = _route_info(lan, peer_v4)

    key_out = "0x" + secrets.token_hex(20)
    key_in = "0x" + secrets.token_hex(20)
    spi_out, spi_in = "0xa36c0002", "0xa36c0001"

    before_dmesg = _dmesg_bad_lines(dut)
    before_dut_mib = _xfrm_stat(dut)
    before_wan_mib = _xfrm_stat(wan)
    before_steer_err = int(_run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer_errors").stdout.strip())

    with ExitStack() as cleanup:
        _add(wan, cleanup, ("ip", "link", "add", INNER_DEV, "type", "dummy"),
             ("ip", "link", "del", INNER_DEV))
        _run(wan, "ip", "link", "set", INNER_DEV, "up")
        _add(wan, cleanup, ("ip", "addr", "add", f"{PEER_INNER}/32", "dev", INNER_DEV),
             ("ip", "addr", "del", f"{PEER_INNER}/32", "dev", INNER_DEV))
        _add(wan, cleanup, ("ip", "route", "add", f"{lan_v4}/32", "via", dut_v4, "dev", wan_if_peer),
             ("ip", "route", "del", f"{lan_v4}/32", "via", dut_v4, "dev", wan_if_peer))
        _add(dut, cleanup, ("ip", "route", "add", f"{PEER_INNER}/32", "via", peer_v4, "dev", wan_if),
             ("ip", "route", "del", f"{PEER_INNER}/32", "via", peer_v4, "dev", wan_if))
        lan_rt = ("ip", "route", "add", f"{PEER_INNER}/32",
                  *(("via", lan_gw) if lan_gw else ("via", dut_lan_v4)), "dev", lan_if)
        _add(lan, cleanup, lan_rt, ("ip", "route", "del", f"{PEER_INNER}/32"))

        _install_natt_sa(dut, cleanup, dut_v4, peer_v4, "out", spi_out, REQIDS["out"],
                         key_out, offload_dev=wan_if)
        _install_natt_sa(dut, cleanup, peer_v4, dut_v4, "in", spi_in, REQIDS["in"],
                         key_in, offload_dev=wan_if)
        _install_tunnel_policies(dut, cleanup, dut_v4, peer_v4, lan_v4, PEER_INNER,
                                 spi_out, REQIDS["out"], REQIDS["in"], offload_dev=wan_if)

        _install_natt_sa(wan, cleanup, dut_v4, peer_v4, "in", spi_out, REQIDS["in"], key_out)
        _install_natt_sa(wan, cleanup, peer_v4, dut_v4, "out", spi_in, REQIDS["out"], key_in)
        _install_tunnel_policies(wan, cleanup, peer_v4, dut_v4, PEER_INNER, lan_v4,
                                 spi_in, REQIDS["out"], REQIDS["in"])

        for direction, src, dst, spi in (
            ("out", dut_v4, peer_v4, spi_out),
            ("in", peer_v4, dut_v4, spi_in),
        ):
            st = _run(dut, "ip", "-d", "xfrm", "state", "get",
                      "src", src, "dst", dst, "proto", "esp", "spi", spi).stdout
            assert f"encap type espinudp sport {NATT_PORT} dport {NATT_PORT}" in st, st
            assert f"offload parameters: dev {wan_if} dir {direction} mode packet" in st, st

        srv = _run(wan, "iperf3", "-s", "-D", "-B", PEER_INNER, "-p", str(IPERF_PORT))
        assert srv.rc == 0
        cleanup.callback(_run, wan, "pkill", "-f", f"iperf3 -s -D -B {PEER_INNER} -p {IPERF_PORT}", check=False)

        # Outbound LAN -> SEC -> O/H 0x05 Row 0 -> WAN (UDP 4500) + Inbound WAN 0x06 -> SEC -> O/H -> LAN.
        # Linux requires a UDP_ENCAP_ESPINUDP socket bound to 4500 to decapsulate NAT-T on CPU/peer.
        with ExitStack() as udp_cleanup:
            _start_espinudp_socket(wan, udp_cleanup, peer_v4, NATT_PORT)
            _start_espinudp_socket(dut, udp_cleanup, dut_v4, NATT_PORT)
            time.sleep(0.3)
            for extra in ([], ["-R"]):
                before_rec = _records(bench)
                res = _run(lan, "iperf3", "-4", "-c", PEER_INNER, "-p", str(IPERF_PORT),
                           "-u", "-b", "150M", "-l", "1200", "-t", "3", *extra, "-J", timeout=30)
                summary = json.JSONDecoder().raw_decode(res.stdout[res.stdout.index("{"):])[0]["end"]["sum"]
                assert summary["packets"] > 500 and summary["lost_packets"] == 0, (extra, summary)
                assert _counted_since(bench, before_rec) >= 0.5 * summary["packets"], (
                    extra, summary["packets"], "NAT-T flow did not hit hardware FE records")

        # Concurrent W1-4 check: while 0x06 NAT-T inbound record is live on wan_if,
        # UDP 500, UDP 4500 0x00000000 IKE, and 0xff keepalives must still reach Linux.
        n_500, n_4500_ike, n_ka = 16, 16, 20
        with ThreadPoolExecutor(max_workers=2) as pool:
            rx_fut = pool.submit(
                _run, dut, "python3", "-c", W14_PROBE_RX,
                dut_v4, str(n_500), str(n_4500_ike), str(n_ka), "10", timeout=20,
            )
            time.sleep(0.6)
            tx_res = _run(
                wan, "python3", "-c", W14_PROBE_TX,
                peer_v4, dut_v4, str(n_500), str(n_4500_ike), str(n_ka), timeout=20,
            )
            assert "SENT" in tx_res.stdout, tx_res
            rx_res = rx_fut.result()
        lines = [l.strip() for l in rx_res.stdout.splitlines() if l.strip()]
        assert lines and lines[0] == "READY", rx_res.stdout
        got = json.loads(lines[-1])
        assert got == {"udp500": n_500, "udp4500_ike": n_4500_ike, "udp4500_ka": n_ka, "bad": 0}, got

        after_steer_err = int(_run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer_errors").stdout.strip())
        assert after_steer_err == before_steer_err, (before_steer_err, after_steer_err)
        for err_key in ("XfrmInStateProtoError", "XfrmInStateSeqError", "XfrmInStateMismatch"):
            assert _xfrm_stat(dut).get(err_key, 0) == before_dut_mib.get(err_key, 0), err_key
            assert _xfrm_stat(wan).get(err_key, 0) == before_wan_mib.get(err_key, 0), err_key

    assert _dmesg_bad_lines(dut) == before_dmesg


def test_natt_outbound_rekey_refcount_and_inbound_16_spi_fallback(lab_report):
    bench = _bench()
    dut, wan_if = _require_natt_dut(bench, require_steer=True)
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")
    dut_v4 = _dut_v4(dut, wan_if)
    dut_lan_v4 = _dut_v4(dut, bench.dut["lan_if"])
    peer_v4 = bench.wan["address"]
    lan_v4 = bench.lan["address"]
    wan_if_peer, _ = _route_info(wan, dut_v4)
    lan_if, lan_gw = _route_info(lan, peer_v4)

    key_out1 = "0x" + secrets.token_hex(20)
    key_out2 = "0x" + secrets.token_hex(20)
    key_in = "0x" + secrets.token_hex(20)
    before_dmesg = _dmesg_bad_lines(dut)

    with ExitStack() as cleanup:
        _add(wan, cleanup, ("ip", "link", "add", INNER_DEV, "type", "dummy"),
             ("ip", "link", "del", INNER_DEV))
        _run(wan, "ip", "link", "set", INNER_DEV, "up")
        _add(wan, cleanup, ("ip", "addr", "add", f"{PEER_INNER}/32", "dev", INNER_DEV),
             ("ip", "addr", "del", f"{PEER_INNER}/32", "dev", INNER_DEV))
        _add(wan, cleanup, ("ip", "route", "add", f"{lan_v4}/32", "via", dut_v4, "dev", wan_if_peer),
             ("ip", "route", "del", f"{lan_v4}/32", "via", dut_v4, "dev", wan_if_peer))
        _add(dut, cleanup, ("ip", "route", "add", f"{PEER_INNER}/32", "via", peer_v4, "dev", wan_if),
             ("ip", "route", "del", f"{PEER_INNER}/32", "via", peer_v4, "dev", wan_if))
        lan_rt = ("ip", "route", "add", f"{PEER_INNER}/32",
                  *(("via", lan_gw) if lan_gw else ("via", dut_lan_v4)), "dev", lan_if)
        _add(lan, cleanup, lan_rt, ("ip", "route", "del", f"{PEER_INNER}/32"))

        # 1. Outbound 5-tuple shared O/H 0x05 Row 0 refcounting across rekey overlap.
        with ExitStack() as part1_cleanup:
            spi1, spi2, spi_in = "0xa36c0101", "0xa36c0102", "0xa36c0103"
            _install_natt_sa(dut, part1_cleanup, dut_v4, peer_v4, "out", spi1, REQIDS["out"],
                             key_out1, offload_dev=wan_if)
            _install_natt_sa(dut, part1_cleanup, dut_v4, peer_v4, "out", spi2, REQIDS["out2"],
                             key_out2, offload_dev=wan_if)
            _install_natt_sa(dut, part1_cleanup, peer_v4, dut_v4, "in", spi_in, REQIDS["in"],
                             key_in, offload_dev=wan_if)
            _install_tunnel_policies(dut, part1_cleanup, dut_v4, peer_v4, lan_v4, PEER_INNER,
                                     spi2, REQIDS["out2"], REQIDS["in"], offload_dev=wan_if)

            _install_natt_sa(wan, part1_cleanup, dut_v4, peer_v4, "in", spi1, REQIDS["in"], key_out1)
            _install_natt_sa(wan, part1_cleanup, dut_v4, peer_v4, "in", spi2, REQIDS["in"], key_out2)
            _install_natt_sa(wan, part1_cleanup, peer_v4, dut_v4, "out", spi_in, REQIDS["out"], key_in)
            _install_tunnel_policies(wan, part1_cleanup, peer_v4, dut_v4, PEER_INNER, lan_v4,
                                     spi_in, REQIDS["out"], REQIDS["in"])

            # Delete overlapping SA #1 while SA #2 stays live on shared O/H 0x05 Row 0 record.
            _run(dut, "ip", "xfrm", "state", "delete",
                 "src", dut_v4, "dst", peer_v4, "proto", "esp", "spi", spi1)
            srv = _run(wan, "iperf3", "-s", "-D", "-B", PEER_INNER, "-p", str(IPERF_PORT))
            assert srv.rc == 0
            part1_cleanup.callback(_run, wan, "pkill", "-f", f"iperf3 -s -D -B {PEER_INNER} -p {IPERF_PORT}", check=False)

            _start_espinudp_socket(wan, part1_cleanup, peer_v4, NATT_PORT)
            _start_espinudp_socket(dut, part1_cleanup, dut_v4, NATT_PORT)
            time.sleep(0.3)
            before_rec = _records(bench)
            res = _run(lan, "iperf3", "-4", "-c", PEER_INNER, "-p", str(IPERF_PORT),
                       "-u", "-b", "150M", "-l", "1200", "-t", "3", "-J", timeout=30)
            summary = json.JSONDecoder().raw_decode(res.stdout[res.stdout.index("{"):])[0]["end"]["sum"]
            assert summary["packets"] > 500 and summary["lost_packets"] == 0, summary
            assert _counted_since(bench, before_rec) >= 0.5 * summary["packets"]

        # 2. Inbound 16-SPI limit: 17th inbound NAT-T SA on same 5-tuple falls back to CPU cleanly.
        for idx in range(17):
            spi = f"0xa36c10{idx:02x}"
            _install_natt_sa(dut, cleanup, peer_v4, dut_v4, "in", spi, str(49800 + idx),
                             "0x" + secrets.token_hex(20), sport=14500, dport=NATT_PORT,
                             offload_dev=wan_if)
            st = _run(dut, "ip", "-d", "xfrm", "state", "get",
                      "src", peer_v4, "dst", dut_v4, "proto", "esp", "spi", spi).stdout
            assert f"offload parameters: dev {wan_if} dir in mode packet" in st, (idx, st)

        dmesg_tail = _run(dut, "dmesg", "-t", check=False).stdout
        assert re.search(r"inbound NAT-T SA 0xa36c100f steered", dmesg_tail), dmesg_tail
        assert re.search(r"inbound SA 0xa36c1010 is not steered \(-28\)", dmesg_tail), dmesg_tail

    assert _dmesg_bad_lines(dut) == before_dmesg
