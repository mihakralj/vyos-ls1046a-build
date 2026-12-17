"""W1-6f: SEC packet-mode policer (qm sec_rate / devlink trap policer 2).

Verifies on a cold-booted ASK2 DUT with ask.ipsec=1, ask.ipsec_steer=1, and
esp-hw-offload enabled:
  1. Default sysfs/module parameters (sec_rate=Y, cir=740000, pir=1060000,
     cbs=32, pbs=64) and devlink trap policer id 2 on platform/1a00000.fman
     plus boundary rejection (0, 14880953, burst 2049).
  2. Runtime packet-rate enforcement via devlink trap policer set (rate/burst),
     hardware drop counter accumulation (stats.dropped), runtime sec_rate=0
     bypass toggle + restore, and safe FMPL_PMR coexistence alongside an
     installed F-329 tc matchall ingress policer.
"""

from __future__ import annotations

from contextlib import ExitStack
import json
import re
import secrets

import pytest

from ask2_offload import _assert_armed, _bench, _counted_since, _records

pytestmark = [pytest.mark.ask2, pytest.mark.portable, pytest.mark.backend("ask2")]

DL_DEV = "platform/1a00000.fman"
DL_POLICER_ID = "2"
INNER_DEV = "asksecrate0"
PEER_INNER = "198.18.244.2"
IPERF_PORT = 5529
REQIDS = {"in": "50001", "out": "50002"}
SYSFS_BASE = "/sys/module/ask/parameters"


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


def _dl_policer(dut):
    res = _run(dut, "devlink", "-j", "-s", "trap", "policer", "show",
               DL_DEV, "policer", DL_POLICER_ID, check=False)
    if res.rc != 0:
        return None
    data = json.loads(res.stdout)
    policers = data["trap_policer"][DL_DEV]
    return next(p for p in policers if str(p["policer"]) == DL_POLICER_ID)


def _require_sec_rate_dut(bench, *, require_steer=False):
    dut, wan_if = bench.endpoint("dut"), bench.dut["wan_if"]
    ipsec = _run(dut, "cat", f"{SYSFS_BASE}/ipsec", check=False)
    if ipsec.rc != 0 or ipsec.stdout.strip() != "Y":
        pytest.skip("W1-6f requires a cold-booted ASK2 image with ask.ipsec=1")
    if require_steer:
        steer = _run(dut, "cat", f"{SYSFS_BASE}/ipsec_steer", check=False)
        if steer.rc != 0 or steer.stdout.strip() != "Y":
            pytest.skip("W1-6f steered test requires ask.ipsec_steer=1")
        _assert_armed(bench)
    features = _run(dut, "ethtool", "-k", wan_if).stdout
    assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M), (wan_if, features)
    pol = _dl_policer(dut)
    if pol is None:
        pytest.skip(f"devlink trap policer {DL_DEV} policer {DL_POLICER_ID} unavailable")
    return dut, wan_if, pol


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


def test_w1_6f_sec_rate_defaults_and_devlink_bounds(lab_report):
    bench = _bench()
    dut, _wan_if, pol = _require_sec_rate_dut(bench)

    assert _run(dut, "cat", f"{SYSFS_BASE}/sec_rate").stdout.strip() == "Y"
    assert _run(dut, "cat", f"{SYSFS_BASE}/sec_rate_cir").stdout.strip() == "740000"
    assert _run(dut, "cat", f"{SYSFS_BASE}/sec_rate_pir").stdout.strip() == "1060000"
    assert _run(dut, "cat", f"{SYSFS_BASE}/sec_rate_cbs").stdout.strip() == "32"
    assert _run(dut, "cat", f"{SYSFS_BASE}/sec_rate_pbs").stdout.strip() == "64"
    assert int(pol["rate"]) == 1060000 and int(pol["burst"]) == 64, pol

    with ExitStack() as cleanup:
        cleanup.callback(
            _run, dut, "devlink", "trap", "policer", "set",
            DL_DEV, "policer", DL_POLICER_ID, "rate", "1060000", "burst", "64", check=False,
        )
        for bad_rate, bad_burst in (("0", "64"), ("14880953", "64"), ("10000", "0"), ("10000", "2049")):
            res = _run(dut, "devlink", "trap", "policer", "set",
                       DL_DEV, "policer", DL_POLICER_ID,
                       "rate", bad_rate, "burst", bad_burst, check=False)
            assert res.rc != 0, (bad_rate, bad_burst, res)

        _run(dut, "devlink", "trap", "policer", "set",
             DL_DEV, "policer", DL_POLICER_ID, "rate", "500000", "burst", "32")
        updated = _dl_policer(dut)
        assert int(updated["rate"]) == 500000 and int(updated["burst"]) == 32, updated


def test_w1_6f_sec_rate_drops_bypass_and_f329_coexistence(lab_report):
    bench = _bench()
    dut, wan_if, _pol = _require_sec_rate_dut(bench, require_steer=True)
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")
    dut_v4 = _dut_v4(dut, wan_if)
    dut_lan_v4 = _dut_v4(dut, bench.dut["lan_if"])
    peer_v4 = bench.wan["address"]
    lan_v4 = bench.lan["address"]
    wan_if_peer, _ = _route_info(wan, dut_v4)
    lan_if, lan_gw = _route_info(lan, peer_v4)

    key_out = "0x" + secrets.token_hex(20)
    key_in = "0x" + secrets.token_hex(20)
    spi_out, spi_in = "0xa36f0002", "0xa36f0001"
    before_dmesg = _dmesg_bad_lines(dut)

    with ExitStack() as cleanup:
        cleanup.callback(
            _run, dut, "devlink", "trap", "policer", "set",
            DL_DEV, "policer", DL_POLICER_ID, "rate", "1060000", "burst", "64", check=False,
        )
        cleanup.callback(_run, dut, "sh", "-c", f"echo 1 > {SYSFS_BASE}/sec_rate", check=False)

        # Install an F-329 ingress tc matchall policer on wan_if to prove FMPL_PMR isolation
        # (never flood-test the F-329 ingress policer: verify presence + 3-ping sanity only).
        _add(dut, cleanup, ("tc", "qdisc", "add", "dev", wan_if, "clsact"),
             ("tc", "qdisc", "del", "dev", wan_if, "clsact"))
        _run(dut, "tc", "filter", "add", "dev", wan_if, "ingress", "matchall",
             "action", "police", "rate", "100mbit", "burst", "1m", "drop")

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

        # 1. Cap SEC rate at 2000 pps and drive ~20 kpps outbound LAN->SEC UDP: red drops increment.
        _run(dut, "devlink", "trap", "policer", "set",
             DL_DEV, "policer", DL_POLICER_ID, "rate", "2000", "burst", "16")
        drops_before = int(_dl_policer(dut)["stats"]["rx"]["dropped"])
        rec_before = _records(bench)
        res = _run(lan, "iperf3", "-4", "-c", PEER_INNER, "-p", str(IPERF_PORT),
                   "-u", "-b", "30M", "-l", "128", "-t", "2", "-J", timeout=25)
        summary = json.JSONDecoder().raw_decode(res.stdout[res.stdout.index("{"):])[0]["end"]["sum"]
        assert summary["packets"] > 5000, summary
        assert _counted_since(bench, rec_before) > 0, "outbound flow did not hit hardware FE"
        drops_after = int(_dl_policer(dut)["stats"]["rx"]["dropped"])
        assert drops_after > drops_before, (drops_before, drops_after)

        # F-329 ingress policer on wan_if must remain completely intact (3-ping sanity only).
        tc_out = _run(dut, "tc", "-s", "filter", "show", "dev", wan_if, "ingress").stdout
        assert "police" in tc_out, tc_out
        ping = _run(lan, "ping", "-4", "-c", "3", PEER_INNER)
        assert " 0% packet loss" in ping.stdout, ping.stdout

        # 2. Disabling sec_rate flushes outbound flows and stops SEC policing drops.
        _run(dut, "sh", "-c", f"echo 0 > {SYSFS_BASE}/sec_rate")
        drops_bypass_before = int(_dl_policer(dut)["stats"]["rx"]["dropped"])
        res_bypass = _run(lan, "iperf3", "-4", "-c", PEER_INNER, "-p", str(IPERF_PORT),
                          "-u", "-b", "30M", "-l", "128", "-t", "2", "-J", timeout=25)
        bypass_sum = json.JSONDecoder().raw_decode(res_bypass.stdout[res_bypass.stdout.index("{"):])[0]["end"]["sum"]
        assert bypass_sum["lost_packets"] == 0, bypass_sum
        drops_bypass_after = int(_dl_policer(dut)["stats"]["rx"]["dropped"])
        assert drops_bypass_after == drops_bypass_before, (drops_bypass_before, drops_bypass_after)

    assert _dmesg_bad_lines(dut) == before_dmesg
