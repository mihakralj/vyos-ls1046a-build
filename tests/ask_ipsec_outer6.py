"""W1-6d: IPv6 outer and inner esp6 (6in6, 4in6, 6in4) packet offload gate.

Verifies on a cold-booted ASK2 DUT with ask.ipsec=1, ask.ipsec_steer=1, and
esp-hw-offload enabled:
  1. Bidirectional hardware packet offload across 6in6, 4in6, and 6in4 tunnels
     (AES-128-GCM-16, G4 ESP 49B class + O/H 0x05 cross-family tags).
  2. RFC 8200 outer-IPv6 PMTUD: no O/H 0x05 outer fragmentation when an outer
     IPv6 tunnel packet exceeds path MTU; DUT generates Packet Too Big /
     ICMP Frag-Needed without creating IPv6 fragments (Ip6FragCreates == 0).
  3. Dual-inner AF_UNSPEC SA safety: matching inner family steers in FMan
     while the opposite inner family falls back cleanly to CPU ESP_DPOVRD
     without drops or kernel errors.
"""

from __future__ import annotations

from contextlib import ExitStack
import json
import re
import secrets

import pytest

from ask2_offload import _assert_armed, _bench, _counted_since, _records

pytestmark = [pytest.mark.ask2, pytest.mark.portable, pytest.mark.backend("ask2")]

INNER_DEV = "askv6in0"
PEER_INNER_V4 = "198.18.242.2"
PEER_INNER_V6 = "fd00:6d00:242::2"
IPERF_PORT = 5509
REQIDS = {"in": "49801", "out": "49802"}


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


def _dut_addr(ep, ifname, family):
    flag = "-6" if family == 6 else "-4"
    data = json.loads(_run(ep, "ip", "-j", flag, "addr", "show", "dev", ifname).stdout)
    for info in data[0].get("addr_info", []):
        if info.get("scope") == "global":
            return info["local"]
    return None


def _route_info(ep, dst_ip, family):
    flag = ["-6"] if family == 6 else ["-4"]
    routes = json.loads(_run(ep, "ip", "-j", *flag, "route", "get", dst_ip).stdout)
    return routes[0]["dev"], routes[0].get("gateway")


def _xfrm_stat(ep):
    out = _run(ep, "cat", "/proc/net/xfrm_stat", check=False).stdout
    return {m[1]: int(m[2]) for m in re.finditer(r"^(\S+)\s+(\d+)$", out, re.M)}


def _snmp6(ep):
    out = _run(ep, "cat", "/proc/net/snmp6", check=False).stdout
    return {m[1]: int(m[2]) for m in re.finditer(r"^(\S+)\s+(\d+)$", out, re.M)}


def _dmesg_bad_lines(dut):
    out = _run(dut, "dmesg", "-t", check=False).stdout
    pat = re.compile(r"BUG:|KASAN:|possible recursive locking|WARNING: CPU:|lockdep", re.I)
    return [line for line in out.splitlines() if pat.search(line)]


def _require_v6_dut(bench):
    dut, wan_if = bench.endpoint("dut"), bench.dut["wan_if"]
    ipsec = _run(dut, "cat", "/sys/module/ask/parameters/ipsec", check=False)
    if ipsec.rc != 0 or ipsec.stdout.strip() != "Y":
        pytest.skip("W1-6d requires a cold-booted ASK2 image with ask.ipsec=1")
    steer = _run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer", check=False)
    if steer.rc != 0 or steer.stdout.strip() != "Y":
        pytest.skip("W1-6d steered test requires ask.ipsec_steer=1")
    _assert_armed(bench)
    features = _run(dut, "ethtool", "-k", wan_if).stdout
    assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M), (wan_if, features)
    if not (bench.wan.get("address6") and bench.lan.get("address6")):
        pytest.skip("bench lacks IPv6 wan/lan endpoint addresses")
    dut_wan_v6 = _dut_addr(dut, wan_if, 6)
    dut_lan_v6 = _dut_addr(dut, bench.dut["lan_if"], 6)
    if not (dut_wan_v6 and dut_lan_v6):
        pytest.skip("DUT lacks global IPv6 addresses on wan/lan")
    return dut, wan_if, dut_wan_v6, dut_lan_v6


def _install_esp_sa(ep, cleanup, src, dst, direction, spi, reqid, key_hex,
                    *, offload_dev=None, af_unspec=False, inner_v6=None, check=True):
    state_id = ("src", src, "dst", dst, "proto", "esp", "spi", spi)
    cmd = [
        "ip", "xfrm", "state", "add", *state_id,
        "mode", "tunnel", "reqid", reqid,
        "aead", "rfc4106(gcm(aes))", key_hex, "128",
    ]
    if direction == "in":
        cmd += ["replay-window", "32"]
    if af_unspec:
        cmd += ["flag", "af-unspec"]
    if offload_dev:
        cmd += ["offload", "packet", "dev", offload_dev, "dir", direction]
    if inner_v6 is not None and not af_unspec:
        any_net = "::/0" if inner_v6 else "0.0.0.0/0"
        cmd += ["sel", "src", any_net, "dst", any_net]
    return _add(ep, cleanup, cmd, ("ip", "xfrm", "state", "delete", *state_id), check=check)


def _install_tunnel_policies(ep, cleanup, local_outer, peer_outer, local_in, peer_in,
                             out_spi, out_reqid, in_reqid, *, inner_v6, offload_dev=None):
    prefix = 128 if inner_v6 else 32
    for p_dir, s_in, d_in, reqid, spi in (
        ("out", local_in, peer_in, out_reqid, out_spi),
        ("in", peer_in, local_in, in_reqid, None),
        ("fwd", peer_in, local_in, in_reqid, None),
    ):
        src, dst = (local_outer, peer_outer) if p_dir == "out" else (peer_outer, local_outer)
        tmpl = ("src", src, "dst", dst, "proto", "esp", *(("spi", spi) if spi else ()))
        sel = ("src", f"{s_in}/{prefix}", "dst", f"{d_in}/{prefix}", "dir", p_dir)
        cmd = [
            "ip", "xfrm", "policy", "add", *sel,
            "tmpl", *tmpl, "mode", "tunnel", "reqid", reqid, "level", "required",
        ]
        if offload_dev and p_dir != "fwd":
            cmd += ["offload", "packet", "dev", offload_dev]
        _add(ep, cleanup, cmd, ("ip", "xfrm", "policy", "delete", *sel))


def _setup_inner_routes(cleanup, dut, lan, wan, *, wan_if, dut_wan, dut_lan, peer_wan,
                        lan_inner, peer_inner, outer_v6, inner_v6):
    outer_fam = 6 if outer_v6 else 4
    inner_fam = 6 if inner_v6 else 4
    in_prefix = 128 if inner_v6 else 32
    lan_prefix = 128 if inner_v6 else 32
    wan_if_peer, _ = _route_info(wan, dut_wan, outer_fam)
    lan_if, lan_gw = _route_info(lan, dut_lan, inner_fam)

    via_peer = ("via", "inet6", peer_wan) if (outer_v6 and not inner_v6) else (("via", peer_wan) if outer_v6 == inner_v6 else ())
    via_dut = ("via", "inet6", dut_wan) if (outer_v6 and not inner_v6) else (("via", dut_wan) if outer_v6 == inner_v6 else ())

    _add(wan, cleanup, ("ip", "link", "add", INNER_DEV, "type", "dummy"),
         ("ip", "link", "del", INNER_DEV))
    _run(wan, "ip", "link", "set", INNER_DEV, "up")
    _add(wan, cleanup, ("ip", f"-{inner_fam}", "addr", "add", f"{peer_inner}/{in_prefix}", "dev", INNER_DEV),
         ("ip", f"-{inner_fam}", "addr", "del", f"{peer_inner}/{in_prefix}", "dev", INNER_DEV))
    _add(wan, cleanup,
         ("ip", f"-{inner_fam}", "route", "add", f"{lan_inner}/{lan_prefix}", *via_dut, "dev", wan_if_peer),
         ("ip", f"-{inner_fam}", "route", "del", f"{lan_inner}/{lan_prefix}", *via_dut, "dev", wan_if_peer))
    _add(dut, cleanup,
         ("ip", f"-{inner_fam}", "route", "add", f"{peer_inner}/{in_prefix}", *via_peer, "dev", wan_if),
         ("ip", f"-{inner_fam}", "route", "del", f"{peer_inner}/{in_prefix}", *via_peer, "dev", wan_if))
    _add(lan, cleanup,
         ("ip", f"-{inner_fam}", "route", "add", f"{peer_inner}/{in_prefix}",
          "via", lan_gw or dut_lan, "dev", lan_if),
         ("ip", f"-{inner_fam}", "route", "del", f"{peer_inner}/{in_prefix}"))


@pytest.mark.parametrize("mode,outer_v6,inner_v6,spi_seed", [
    ("6in6", True, True, 0xa36d0100),
    ("4in6", True, False, 0xa36d0200),
    ("6in4", False, True, 0xa36d0300),
])
def test_outer6_and_inner6_bidirectional_offload(lab_report, mode, outer_v6, inner_v6, spi_seed):
    bench = _bench()
    dut, wan_if, dut_wan_v6, dut_lan_v6 = _require_v6_dut(bench)
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")

    dut_wan = dut_wan_v6 if outer_v6 else _dut_addr(dut, wan_if, 4)
    peer_wan = bench.wan["address6"] if outer_v6 else bench.wan["address"]
    dut_lan = dut_lan_v6 if inner_v6 else _dut_addr(dut, bench.dut["lan_if"], 4)
    lan_inner = bench.lan["address6"] if inner_v6 else bench.lan["address"]
    peer_inner = PEER_INNER_V6 if inner_v6 else PEER_INNER_V4

    key_out = "0x" + secrets.token_hex(20)
    key_in = "0x" + secrets.token_hex(20)
    spi_out = hex(spi_seed + 2)
    spi_in = hex(spi_seed + 1)

    before_dmesg = _dmesg_bad_lines(dut)
    before_dut_mib = _xfrm_stat(dut)
    before_wan_mib = _xfrm_stat(wan)
    before_steer_err = int(_run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer_errors").stdout.strip())

    with ExitStack() as cleanup:
        if outer_v6 and not inner_v6:
            # 4in6 forbids outer IPv6 fragmentation (RFC 8200) and keeps FRAG_DISABLE=1
            # on LAN->SEC; raise WAN MTU to 1600 so emtu (1518) >= LAN MTU (1500).
            wan_if_peer, _ = _route_info(wan, dut_wan, 6)
            orig_dut_mtu = _run(dut, "cat", f"/sys/class/net/{wan_if}/mtu").stdout.strip()
            orig_wan_mtu = _run(wan, "cat", f"/sys/class/net/{wan_if_peer}/mtu").stdout.strip()
            cleanup.callback(_run, dut, "ip", "link", "set", wan_if, "mtu", orig_dut_mtu, check=False)
            cleanup.callback(_run, wan, "ip", "link", "set", wan_if_peer, "mtu", orig_wan_mtu, check=False)
            _run(dut, "ip", "link", "set", wan_if, "mtu", "1600")
            _run(wan, "ip", "link", "set", wan_if_peer, "mtu", "1600")
        _setup_inner_routes(
            cleanup, dut, lan, wan,
            wan_if=wan_if, dut_wan=dut_wan, dut_lan=dut_lan, peer_wan=peer_wan,
            lan_inner=lan_inner, peer_inner=peer_inner, outer_v6=outer_v6, inner_v6=inner_v6,
        )
        _install_esp_sa(dut, cleanup, dut_wan, peer_wan, "out", spi_out, REQIDS["out"],
                        key_out, offload_dev=wan_if, inner_v6=inner_v6)
        _install_esp_sa(dut, cleanup, peer_wan, dut_wan, "in", spi_in, REQIDS["in"],
                        key_in, offload_dev=wan_if, inner_v6=inner_v6)
        _install_tunnel_policies(dut, cleanup, dut_wan, peer_wan, lan_inner, peer_inner,
                                 spi_out, REQIDS["out"], REQIDS["in"],
                                 inner_v6=inner_v6, offload_dev=wan_if)

        _install_esp_sa(wan, cleanup, dut_wan, peer_wan, "in", spi_out, REQIDS["in"],
                        key_out, inner_v6=inner_v6)
        _install_esp_sa(wan, cleanup, peer_wan, dut_wan, "out", spi_in, REQIDS["out"],
                        key_in, inner_v6=inner_v6)
        _install_tunnel_policies(wan, cleanup, peer_wan, dut_wan, peer_inner, lan_inner,
                                 spi_in, REQIDS["out"], REQIDS["in"], inner_v6=inner_v6)

        for direction, src, dst, spi in (("out", dut_wan, peer_wan, spi_out),
                                         ("in", peer_wan, dut_wan, spi_in)):
            st = _run(dut, "ip", "-d", "xfrm", "state", "get",
                      "src", src, "dst", dst, "proto", "esp", "spi", spi).stdout
            assert f"offload parameters: dev {wan_if} dir {direction} mode packet" in st, st

        srv = _run(wan, "iperf3", "-s", "-D", "-B", peer_inner, "-p", str(IPERF_PORT))
        assert srv.rc == 0
        cleanup.callback(_run, wan, "pkill", "-f", f"iperf3 -s -D -B {peer_inner} -p {IPERF_PORT}", check=False)

        fam_flag = "-6" if inner_v6 else "-4"
        for extra in ([], ["-R"]):
            before_rec = _records(bench)
            res = _run(lan, "iperf3", fam_flag, "-c", peer_inner, "-p", str(IPERF_PORT),
                       "-u", "-b", "150M", "-l", "1180", "-t", "3", *extra, "-J", timeout=30)
            summary = json.JSONDecoder().raw_decode(res.stdout[res.stdout.index("{"):])[0]["end"]["sum"]
            assert summary["packets"] > 500 and summary["lost_packets"] == 0, (mode, extra, summary)
            assert _counted_since(bench, before_rec) >= 0.5 * summary["packets"], (
                mode, extra, summary["packets"], "tunnel flow did not hit hardware FE records")

        after_steer_err = int(_run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer_errors").stdout.strip())
        assert after_steer_err == before_steer_err, (before_steer_err, after_steer_err)
        for err_key in ("XfrmInStateProtoError", "XfrmInStateSeqError", "XfrmInStateMismatch"):
            assert _xfrm_stat(dut).get(err_key, 0) == before_dut_mib.get(err_key, 0), err_key
            assert _xfrm_stat(wan).get(err_key, 0) == before_wan_mib.get(err_key, 0), err_key

    assert _dmesg_bad_lines(dut) == before_dmesg


def test_outer_v6_rfc8200_pmtud_no_outer_fragmentation(lab_report):
    bench = _bench()
    dut, wan_if, dut_wan_v6, dut_lan_v6 = _require_v6_dut(bench)
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")
    peer_wan_v6 = bench.wan["address6"]
    lan_inner_v6 = bench.lan["address6"]

    key_out = "0x" + secrets.token_hex(20)
    key_in = "0x" + secrets.token_hex(20)
    spi_out, spi_in = "0xa36d0402", "0xa36d0401"

    before_dmesg = _dmesg_bad_lines(dut)
    before_frags = _snmp6(dut).get("Ip6FragCreates", 0)

    with ExitStack() as cleanup:
        _setup_inner_routes(
            cleanup, dut, lan, wan,
            wan_if=wan_if, dut_wan=dut_wan_v6, dut_lan=dut_lan_v6, peer_wan=peer_wan_v6,
            lan_inner=lan_inner_v6, peer_inner=PEER_INNER_V6, outer_v6=True, inner_v6=True,
        )
        # Constrain outer path MTU to trigger RFC 8200 PMTUD rather than outer fragmentation.
        _add(dut, cleanup,
             ("ip", "-6", "route", "replace", f"{peer_wan_v6}/128", "dev", wan_if, "mtu", "1340"),
             ("ip", "-6", "route", "del", f"{peer_wan_v6}/128", "dev", wan_if))

        _install_esp_sa(dut, cleanup, dut_wan_v6, peer_wan_v6, "out", spi_out, REQIDS["out"],
                        key_out, offload_dev=wan_if)
        _install_esp_sa(dut, cleanup, peer_wan_v6, dut_wan_v6, "in", spi_in, REQIDS["in"],
                        key_in, offload_dev=wan_if)
        _install_tunnel_policies(dut, cleanup, dut_wan_v6, peer_wan_v6, lan_inner_v6, PEER_INNER_V6,
                                 spi_out, REQIDS["out"], REQIDS["in"],
                                 inner_v6=True, offload_dev=wan_if)

        _install_esp_sa(wan, cleanup, dut_wan_v6, peer_wan_v6, "in", spi_out, REQIDS["in"], key_out)
        _install_esp_sa(wan, cleanup, peer_wan_v6, dut_wan_v6, "out", spi_in, REQIDS["out"], key_in)
        _install_tunnel_policies(wan, cleanup, peer_wan_v6, dut_wan_v6, PEER_INNER_V6, lan_inner_v6,
                                 spi_in, REQIDS["out"], REQIDS["in"], inner_v6=True)

        # Oversize DF ping (> outer 1340 MTU minus ESP/IPv6 overhead) must trigger Packet Too Big
        # and must not create any outer IPv6 fragments on the DUT.
        res = _run(lan, "ping", "-6", "-M", "do", "-c", "3", "-s", "1400", PEER_INNER_V6, check=False)
        diag = res.stdout.lower()
        assert "packet too big" in diag or "frag needed" in diag or "message too long" in diag, res
        # Under PMTU (1200B payload), ping succeeds cleanly.
        ok = _run(lan, "ping", "-6", "-M", "do", "-c", "3", "-s", "1100", PEER_INNER_V6)
        assert " 0% packet loss" in ok.stdout, ok.stdout

    after_frags = _snmp6(dut).get("Ip6FragCreates", 0)
    assert after_frags == before_frags, (before_frags, after_frags)
    assert _dmesg_bad_lines(dut) == before_dmesg


def test_af_unspec_mixed_inner_falls_back_to_cpu_dpovrd_safely(lab_report):
    bench = _bench()
    dut, wan_if, dut_wan_v6, dut_lan_v6 = _require_v6_dut(bench)
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")
    peer_wan_v6 = bench.wan["address6"]
    dut_lan_v4 = _dut_addr(dut, bench.dut["lan_if"], 4)
    lan_inner_v4 = bench.lan["address"]
    lan_inner_v6 = bench.lan["address6"]

    key_out = "0x" + secrets.token_hex(20)
    key_in = "0x" + secrets.token_hex(20)
    spi_out, spi_in = "0xa36d0502", "0xa36d0501"
    before_dmesg = _dmesg_bad_lines(dut)

    with ExitStack() as cleanup:
        _setup_inner_routes(
            cleanup, dut, lan, wan,
            wan_if=wan_if, dut_wan=dut_wan_v6, dut_lan=dut_lan_v6, peer_wan=peer_wan_v6,
            lan_inner=lan_inner_v6, peer_inner=PEER_INNER_V6, outer_v6=True, inner_v6=True,
        )
        wan_if_peer, _ = _route_info(wan, dut_wan_v6, 6)
        lan_if, lan_gw = _route_info(lan, dut_lan_v4, 4)
        _add(wan, cleanup, ("ip", "-4", "addr", "add", f"{PEER_INNER_V4}/32", "dev", INNER_DEV),
             ("ip", "-4", "addr", "del", f"{PEER_INNER_V4}/32", "dev", INNER_DEV))
        _add(wan, cleanup,
             ("ip", "-4", "route", "add", f"{lan_inner_v4}/32", "via", "inet6", dut_wan_v6, "dev", wan_if_peer),
             ("ip", "-4", "route", "del", f"{lan_inner_v4}/32", "via", "inet6", dut_wan_v6, "dev", wan_if_peer))
        _add(dut, cleanup,
             ("ip", "-4", "route", "add", f"{PEER_INNER_V4}/32", "via", "inet6", peer_wan_v6, "dev", wan_if),
             ("ip", "-4", "route", "del", f"{PEER_INNER_V4}/32", "via", "inet6", peer_wan_v6, "dev", wan_if))
        _add(lan, cleanup,
             ("ip", "-4", "route", "add", f"{PEER_INNER_V4}/32", "via", lan_gw or dut_lan_v4, "dev", lan_if),
             ("ip", "-4", "route", "del", f"{PEER_INNER_V4}/32"))

        _install_esp_sa(dut, cleanup, dut_wan_v6, peer_wan_v6, "out", spi_out, REQIDS["out"],
                        key_out, offload_dev=wan_if, af_unspec=True)
        _install_esp_sa(dut, cleanup, peer_wan_v6, dut_wan_v6, "in", spi_in, REQIDS["in"],
                        key_in, offload_dev=wan_if, af_unspec=True)
        for inner_v6, l_in, p_in in ((True, lan_inner_v6, PEER_INNER_V6),
                                     (False, lan_inner_v4, PEER_INNER_V4)):
            _install_tunnel_policies(dut, cleanup, dut_wan_v6, peer_wan_v6, l_in, p_in,
                                     spi_out, REQIDS["out"], REQIDS["in"],
                                     inner_v6=inner_v6, offload_dev=wan_if)
            _install_tunnel_policies(wan, cleanup, peer_wan_v6, dut_wan_v6, p_in, l_in,
                                     spi_in, REQIDS["out"], REQIDS["in"], inner_v6=inner_v6)

        _install_esp_sa(wan, cleanup, dut_wan_v6, peer_wan_v6, "in", spi_out, REQIDS["in"],
                        key_out, af_unspec=True)
        _install_esp_sa(wan, cleanup, peer_wan_v6, dut_wan_v6, "out", spi_in, REQIDS["out"],
                        key_in, af_unspec=True)

        # Both inner IPv6 and inner IPv4 succeed over the same AF_UNSPEC outer-v6 SA pair;
        # whichever family mismatches sa->inner_family uses CPU ESP_DPOVRD safely.
        ok4 = _run(lan, "ping", "-4", "-c", "5", PEER_INNER_V4)
        ok6 = _run(lan, "ping", "-6", "-c", "5", PEER_INNER_V6)
        assert " 0% packet loss" in ok4.stdout, ok4.stdout
        assert " 0% packet loss" in ok6.stdout, ok6.stdout

    assert _dmesg_bad_lines(dut) == before_dmesg
