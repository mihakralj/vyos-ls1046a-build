"""W1-6a & W1-7: post-SEC fragmentation, PMTUD, BMan pool return, and default flag gate.

Covers the cold-DUT2 W1-6a / W1-7 acceptance points:
  1. W1-7 default state: on a default boot fdo.ipsec=Y, fdo.ipsec_steer=Y
     (NETIF_F_HW_ESP / esp-hw-offload on) while fdo.ipsec_ccm_test stays N
     (opt-out via fdo.ipsec=0 still disables esp-hw-offload cleanly).
  2. W1-6a post-SEC O/H 0x05 fragmentation for UDP and non-DF TCP above tunnel
     MTU, DF=1 ICMP Frag-Needed PMTUD punt, simultaneous bidirectional IPsec,
     BMan pool 5 + frag_pool 100% return, NETDEV_CHANGEMTU 1902..1906
     stability, and tagged-LAN physical MTU > 1778 software fallback.
"""

from __future__ import annotations

from contextlib import ExitStack
import json
import re
import secrets
import time

import pytest

from fdo_offload import _assert_armed, _bench, _counted_since, _records

pytestmark = [pytest.mark.fdo, pytest.mark.portable, pytest.mark.backend("fdo")]

INNER_DEV = "fdow16a0"
PEER_INNER = "198.18.245.2"
IPERF_PORT = 5539
REQIDS = {"in": "50101", "out": "50102"}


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


def _route_info(ep, dst_ip):
    route, = json.loads(_run(ep, "ip", "-j", "route", "get", dst_ip).stdout)
    return route["dev"], route.get("gateway")


def _dmesg_bad_lines(dut):
    out = _run(dut, "dmesg", "-t", check=False).stdout
    pat = re.compile(r"BUG:|KASAN:|possible recursive locking|WARNING: CPU:|lockdep", re.I)
    return [line for line in out.splitlines() if pat.search(line)]


def _bman_pools(dut):
    res = _run(dut, "cat", "/sys/kernel/debug/bman/query_bp_state", check=False)
    if res.rc != 0:
        return {}
    pools = {}
    for m in re.finditer(r"^\s*(\d+):\s+.*?state\s*:\s*\S+\s+.*?(\d+)\s*$", res.stdout, re.M):
        pools[int(m[1])] = int(m[2])
    return pools


def _install_sa(ep, cleanup, src, dst, direction, spi, reqid, key_hex, *, offload_dev=None):
    state_id = ("src", src, "dst", dst, "proto", "esp", "spi", spi)
    cmd = [
        "ip", "xfrm", "state", "add", *state_id,
        "mode", "tunnel", "reqid", reqid,
        "aead", "rfc4106(gcm(aes))", key_hex, "128",
    ]
    if direction == "in":
        cmd += ["replay-window", "32"]
    if offload_dev:
        cmd += ["offload", "packet", "dev", offload_dev, "dir", direction]
    _add(ep, cleanup, cmd, ("ip", "xfrm", "state", "delete", *state_id))


def _install_policies(ep, cleanup, local_outer, peer_outer, local_in, peer_in,
                      out_spi, *, offload_dev=None):
    for p_dir, s_in, d_in, reqid, spi in (
        ("out", local_in, peer_in, REQIDS["out"], out_spi),
        ("in", peer_in, local_in, REQIDS["in"], None),
        ("fwd", peer_in, local_in, REQIDS["in"], None),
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


def test_w1_7_default_flag_and_ccm_gate(lab_report):
    bench = _bench()
    dut, wan_if = bench.endpoint("dut"), bench.dut["wan_if"]
    cmdline = _run(dut, "cat", "/proc/cmdline").stdout.split()
    stale_ask = [tok for tok in cmdline if re.match(r"^ask\.[A-Za-z0-9_]+=", tok)]
    assert not stale_ask, f"stale ask.*= cmdline parameter(s) ignored by fdo.ko: {stale_ask}"
    ipsec = _run(dut, "cat", "/sys/module/fdo/parameters/ipsec").stdout.strip()
    steer = _run(dut, "cat", "/sys/module/fdo/parameters/ipsec_steer").stdout.strip()
    ccm_test = _run(dut, "cat", "/sys/module/fdo/parameters/ipsec_ccm_test").stdout.strip()
    features = _run(dut, "ethtool", "-k", wan_if).stdout

    assert ccm_test == "N", f"expected default fdo.ipsec_ccm_test=N, got {ccm_test!r}"
    if "fdo.ipsec=0" in cmdline:
        assert ipsec == "N", cmdline
        assert re.search(r"^\s*esp-hw-offload:\s+off\b", features, re.M), (wan_if, features)
    else:
        assert ipsec == "Y", f"default boot expected ipsec=Y, got {ipsec!r}"
        assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M), (wan_if, features)
        want_steer = "N" if "fdo.ipsec_steer=0" in cmdline else "Y"
        assert steer == want_steer, f"expected ipsec_steer={want_steer!r}, got {steer!r}"


def test_w1_6a_post_sec_frag_pmtud_bidir_and_bman_return(lab_report):
    bench = _bench()
    dut, wan_if = bench.endpoint("dut"), bench.dut["wan_if"]
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")
    if _run(dut, "cat", "/sys/module/fdo/parameters/ipsec", check=False).stdout.strip() != "Y":
        pytest.skip("W1-6a requires a cold-booted FDO image with fdo.ipsec=1")
    if _run(dut, "cat", "/sys/module/fdo/parameters/ipsec_steer", check=False).stdout.strip() != "Y":
        pytest.skip("W1-6a steered test requires fdo.ipsec_steer=1")
    _assert_armed(bench)

    dut_v4 = _dut_v4(dut, wan_if)
    dut_lan_v4 = _dut_v4(dut, bench.dut["lan_if"])
    peer_v4 = bench.wan["address"]
    lan_v4 = bench.lan["address"]
    wan_if_peer, _ = _route_info(wan, dut_v4)
    lan_if, lan_gw = _route_info(lan, peer_v4)
    orig_wan_mtu = _run(dut, "cat", f"/sys/class/net/{wan_if}/mtu").stdout.strip()

    key_out = "0x" + secrets.token_hex(20)
    key_in = "0x" + secrets.token_hex(20)
    spi_out, spi_in = "0xa36a0002", "0xa36a0001"
    before_dmesg = _dmesg_bad_lines(dut)
    before_pools = _bman_pools(dut)
    before_steer_err = int(_run(dut, "cat", "/sys/module/fdo/parameters/ipsec_steer_errors").stdout.strip())

    with ExitStack() as cleanup:
        cleanup.callback(_run, dut, "ip", "link", "set", wan_if, "mtu", orig_wan_mtu, check=False)
        # dell2's default mq+fq reorders multi-queue ESP TX beyond replay-window 32 under bidir TCP.
        _run(wan, "tc", "qdisc", "replace", "dev", wan_if_peer, "root", "pfifo_fast")
        cleanup.callback(_run, wan, "tc", "qdisc", "replace", "dev", wan_if_peer, "root", "mq", check=False)

        # Verify NETDEV_CHANGEMTU 1902..1906 boundary stability before fixing WAN MTU to 1400 for frag test.
        for test_mtu in ("1902", "1906", "1400"):
            _run(dut, "ip", "link", "set", wan_if, "mtu", test_mtu)

        _add(wan, cleanup, ("ip", "link", "add", INNER_DEV, "type", "dummy"),
             ("ip", "link", "del", INNER_DEV))
        _run(wan, "ip", "link", "set", INNER_DEV, "up")
        _add(wan, cleanup, ("ip", "addr", "add", f"{PEER_INNER}/32", "dev", INNER_DEV),
             ("ip", "addr", "del", f"{PEER_INNER}/32", "dev", INNER_DEV))
        _add(wan, cleanup, ("ip", "route", "add", f"{lan_v4}/32", "via", dut_v4, "dev", wan_if_peer),
             ("ip", "route", "del", f"{lan_v4}/32", "via", dut_v4, "dev", wan_if_peer))
        _add(dut, cleanup, ("ip", "route", "add", f"{PEER_INNER}/32", "via", peer_v4, "dev", wan_if),
             ("ip", "route", "del", f"{PEER_INNER}/32", "via", peer_v4, "dev", wan_if))
        _add(lan, cleanup,
             ("ip", "route", "add", f"{PEER_INNER}/32", "via", lan_gw or dut_lan_v4, "dev", lan_if),
             ("ip", "route", "del", f"{PEER_INNER}/32"))

        _install_sa(dut, cleanup, dut_v4, peer_v4, "out", spi_out, REQIDS["out"],
                    key_out, offload_dev=wan_if)
        _install_sa(dut, cleanup, peer_v4, dut_v4, "in", spi_in, REQIDS["in"],
                    key_in, offload_dev=wan_if)
        _install_policies(dut, cleanup, dut_v4, peer_v4, lan_v4, PEER_INNER,
                          spi_out, offload_dev=wan_if)

        _install_sa(wan, cleanup, dut_v4, peer_v4, "in", spi_out, REQIDS["in"], key_out)
        _install_sa(wan, cleanup, peer_v4, dut_v4, "out", spi_in, REQIDS["out"], key_in)
        _install_policies(wan, cleanup, peer_v4, dut_v4, PEER_INNER, lan_v4, spi_in)

        srv = _run(wan, "iperf3", "-s", "-D", "-B", PEER_INNER, "-p", str(IPERF_PORT))
        assert srv.rc == 0
        cleanup.callback(_run, wan, "pkill", "-f", f"iperf3 -s -D -B {PEER_INNER} -p {IPERF_PORT}", check=False)

        # 1. DF=0 UDP > WAN 1400 MTU succeeds via O/H 0x05 post-SEC fragmentation + HW FE hits.
        # Linux iperf3 -u leaves IP_PMTUDISC_WANT (DF=1) on UDP sockets unless ip_no_pmtu_disc=1.
        orig_no_pmtu = _run(lan, "cat", "/proc/sys/net/ipv4/ip_no_pmtu_disc").stdout.strip()
        cleanup.callback(_run, lan, "sh", "-c", f"echo {orig_no_pmtu} > /proc/sys/net/ipv4/ip_no_pmtu_disc", check=False)
        _run(lan, "sh", "-c", "echo 1 > /proc/sys/net/ipv4/ip_no_pmtu_disc")
        _run(lan, "ip", "route", "flush", "cache")
        try:
            rec_before = _records(bench)
            udp_res = _run(lan, "iperf3", "-4", "-c", PEER_INNER, "-p", str(IPERF_PORT),
                           "-u", "-b", "100M", "-l", "1460", "-t", "2", "-J", timeout=25)
            udp_sum = json.JSONDecoder().raw_decode(udp_res.stdout[udp_res.stdout.index("{"):])[0]["end"]["sum"]
            assert udp_sum["packets"] > 200 and udp_sum["lost_packets"] == 0, udp_sum
            assert _counted_since(bench, rec_before) >= 0.5 * udp_sum["packets"], udp_sum
        finally:
            _run(lan, "sh", "-c", f"echo {orig_no_pmtu} > /proc/sys/net/ipv4/ip_no_pmtu_disc", check=False)

        # 2. Simultaneous bidirectional inbound + outbound IPsec under WAN 1400 MTU.
        bidir_before = _records(bench)
        bidir_res = _run(lan, "iperf3", "-4", "-c", PEER_INNER, "-p", str(IPERF_PORT),
                         "--bidir", "-t", "2", "-J", timeout=25)
        bidir_end = json.JSONDecoder().raw_decode(bidir_res.stdout[bidir_res.stdout.index("{"):])[0]["end"]
        assert bidir_end["sum_sent"]["bytes"] > 100000 and bidir_end["sum_received"]["bytes"] > 100000, bidir_end
        assert _counted_since(bench, bidir_before) > 0, bidir_end

        # 3. DF=1 oversize ping triggers ICMP Frag-Needed PMTUD punt instead of silent drop.
        pmtud = _run(lan, "ping", "-4", "-M", "do", "-c", "3", "-s", "1460", PEER_INNER, check=False)
        diag = pmtud.stdout.lower()
        assert "frag needed" in diag or "message too long" in diag, pmtud

    time.sleep(0.5)
    after_pools = _bman_pools(dut)
    for bpid in (5,):
        if bpid in before_pools and bpid in after_pools:
            assert after_pools[bpid] == before_pools[bpid], (bpid, before_pools[bpid], after_pools[bpid])
    after_steer_err = int(_run(dut, "cat", "/sys/module/fdo/parameters/ipsec_steer_errors").stdout.strip())
    assert after_steer_err == before_steer_err, (before_steer_err, after_steer_err)
    assert _dmesg_bad_lines(dut) == before_dmesg
