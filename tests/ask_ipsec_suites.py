"""W1-6e: IPsec cipher/HMAC/AEAD suite breadth and gated AES-CCM verification.

Verifies on a cold-booted ASK2 DUT with ask.ipsec=1, ask.ipsec_steer=1, and
esp-hw-offload enabled:
  1. Hardware packet offload across AES-GCM (128/192/256, ICV 8/12/16),
     RFC 3686 AES-CTR (128/192/256), AES-CBC (128/192/256), and 3DES-CBC
     (192) paired with HMAC-MD5/SHA1/SHA256/SHA384/SHA512, verifying active
     hardware FE hits, zero XfrmIn* drops, zero caam_esp_sa errors, and zero
     dmesg warnings.
  2. Default refusal of rfc4309(ccm(aes)) when ask.ipsec_ccm_test=0 (preserving
     tests/fdo_ipsec_gcm_fallback.py), and gated admission + bidirectional
     traffic pass when ask.ipsec_ccm_test=1 (restoring 0 on teardown).
"""

from __future__ import annotations

from contextlib import ExitStack
import json
import re
import secrets

import pytest

from ask2_offload import _assert_armed, _bench, _counted_since, _records

pytestmark = [pytest.mark.ask2, pytest.mark.portable, pytest.mark.backend("ask2")]

INNER_DEV = "asksuite0"
PEER_INNER = "198.18.243.2"
IPERF_PORT = 5519
REQIDS = {"in": "49901", "out": "49902"}
CCM_PARAM = "/sys/module/ask/parameters/ipsec_ccm_test"

SUITES = [
    ("gcm-128-icv8", "aead", "rfc4106(gcm(aes))", 20, None, 0, 64, 0xa36e0100),
    ("gcm-128-icv12", "aead", "rfc4106(gcm(aes))", 20, None, 0, 96, 0xa36e0200),
    ("gcm-192-icv16", "aead", "rfc4106(gcm(aes))", 28, None, 0, 128, 0xa36e0300),
    ("gcm-256-icv16", "aead", "rfc4106(gcm(aes))", 36, None, 0, 128, 0xa36e0400),
    ("gcm-256-icv8", "aead", "rfc4106(gcm(aes))", 36, None, 0, 64, 0xa36e0500),
    ("ctr-128-sha256", "pair", "rfc3686(ctr(aes))", 20, "hmac(sha256)", 32, 128, 0xa36e0600),
    ("ctr-192-sha384", "pair", "rfc3686(ctr(aes))", 28, "hmac(sha384)", 48, 192, 0xa36e0700),
    ("ctr-256-sha512", "pair", "rfc3686(ctr(aes))", 36, "hmac(sha512)", 64, 256, 0xa36e0800),
    ("ctr-128-sha1", "pair", "rfc3686(ctr(aes))", 20, "hmac(sha1)", 20, 96, 0xa36e0900),
    ("ctr-128-md5", "pair", "rfc3686(ctr(aes))", 20, "hmac(md5)", 16, 96, 0xa36e0a00),
    ("cbc-aes128-md5-96", "pair", "cbc(aes)", 16, "hmac(md5)", 16, 96, 0xa36e0b00),
    ("cbc-aes128-md5-128", "pair", "cbc(aes)", 16, "hmac(md5)", 16, 128, 0xa36e0c00),
    ("cbc-aes192-sha1-96", "pair", "cbc(aes)", 24, "hmac(sha1)", 20, 96, 0xa36e0d00),
    ("cbc-aes192-sha1-160", "pair", "cbc(aes)", 24, "hmac(sha1)", 20, 160, 0xa36e0e00),
    ("cbc-aes256-sha256", "pair", "cbc(aes)", 32, "hmac(sha256)", 32, 128, 0xa36e0f00),
    ("cbc-aes256-sha384", "pair", "cbc(aes)", 32, "hmac(sha384)", 48, 192, 0xa36e1000),
    ("cbc-aes256-sha512", "pair", "cbc(aes)", 32, "hmac(sha512)", 64, 256, 0xa36e1100),
    ("cbc-3des-sha1-96", "pair", "cbc(des3_ede)", 24, "hmac(sha1)", 20, 96, 0xa36e1200),
    ("cbc-3des-sha1-160", "pair", "cbc(des3_ede)", 24, "hmac(sha1)", 20, 160, 0xa36e1300),
    ("cbc-3des-sha256", "pair", "cbc(des3_ede)", 24, "hmac(sha256)", 32, 128, 0xa36e1400),
    ("cbc-3des-sha512", "pair", "cbc(des3_ede)", 24, "hmac(sha512)", 64, 256, 0xa36e1500),
]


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


def _xfrm_stat(ep):
    out = _run(ep, "cat", "/proc/net/xfrm_stat", check=False).stdout
    return {m[1]: int(m[2]) for m in re.finditer(r"^(\S+)\s+(\d+)$", out, re.M)}


def _dmesg_bad_lines(dut):
    out = _run(dut, "dmesg", "-t", check=False).stdout
    pat = re.compile(
        r"BUG:|KASAN:|possible recursive locking|WARNING: CPU:|lockdep|caam_esp|esp_sa",
        re.I,
    )
    return [line for line in out.splitlines() if pat.search(line)]


def _require_suites_dut(bench):
    dut, wan_if = bench.endpoint("dut"), bench.dut["wan_if"]
    ipsec = _run(dut, "cat", "/sys/module/ask/parameters/ipsec", check=False)
    if ipsec.rc != 0 or ipsec.stdout.strip() != "Y":
        pytest.skip("W1-6e requires a cold-booted ASK2 image with ask.ipsec=1")
    steer = _run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer", check=False)
    if steer.rc != 0 or steer.stdout.strip() != "Y":
        pytest.skip("W1-6e suite traffic gate requires ask.ipsec_steer=1")
    _assert_armed(bench)
    features = _run(dut, "ethtool", "-k", wan_if).stdout
    assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M), (wan_if, features)
    return dut, wan_if


def _algo_args(kind, cipher, key_bytes, auth, auth_bytes, icv_bits):
    enc_key = "0x" + secrets.token_hex(key_bytes)
    if kind == "aead":
        return ["aead", cipher, enc_key, str(icv_bits)]
    auth_key = "0x" + secrets.token_hex(auth_bytes)
    return ["enc", cipher, enc_key, "auth-trunc", auth, auth_key, str(icv_bits)]


def _install_sa(ep, cleanup, src, dst, direction, spi, reqid, algo_args,
                *, offload_dev=None, check=True):
    state_id = ("src", src, "dst", dst, "proto", "esp", "spi", spi)
    cmd = [
        "ip", "xfrm", "state", "add", *state_id,
        "mode", "tunnel", "reqid", reqid,
        *algo_args,
    ]
    if direction == "in":
        cmd += ["replay-window", "32"]
    if offload_dev:
        cmd += ["offload", "packet", "dev", offload_dev, "dir", direction]
    return _add(ep, cleanup, cmd, ("ip", "xfrm", "state", "delete", *state_id), check=check)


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


def _verify_bidirectional_suite(bench, dut, wan_if, lan, wan, dut_v4, dut_lan_v4,
                                peer_v4, lan_v4, cleanup, label, out_algo, in_algo,
                                spi_out, spi_in):
    wan_if_peer, _ = _route_info(wan, dut_v4)
    lan_if, lan_gw = _route_info(lan, peer_v4)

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
                out_algo, offload_dev=wan_if)
    _install_sa(dut, cleanup, peer_v4, dut_v4, "in", spi_in, REQIDS["in"],
                in_algo, offload_dev=wan_if)
    _install_policies(dut, cleanup, dut_v4, peer_v4, lan_v4, PEER_INNER,
                      spi_out, offload_dev=wan_if)

    _install_sa(wan, cleanup, dut_v4, peer_v4, "in", spi_out, REQIDS["in"], out_algo)
    _install_sa(wan, cleanup, peer_v4, dut_v4, "out", spi_in, REQIDS["out"], in_algo)
    _install_policies(wan, cleanup, peer_v4, dut_v4, PEER_INNER, lan_v4, spi_in)

    for direction, src, dst, spi in (("out", dut_v4, peer_v4, spi_out),
                                     ("in", peer_v4, dut_v4, spi_in)):
        st = _run(dut, "ip", "-d", "xfrm", "state", "get",
                  "src", src, "dst", dst, "proto", "esp", "spi", spi).stdout
        assert f"offload parameters: dev {wan_if} dir {direction} mode packet" in st, (label, st)

    srv = _run(wan, "iperf3", "-s", "-D", "-B", PEER_INNER, "-p", str(IPERF_PORT))
    assert srv.rc == 0
    cleanup.callback(_run, wan, "pkill", "-f", f"iperf3 -s -D -B {PEER_INNER} -p {IPERF_PORT}", check=False)

    for extra in ([], ["-R"]):
        before_rec = _records(bench)
        res = _run(lan, "iperf3", "-4", "-c", PEER_INNER, "-p", str(IPERF_PORT),
                   "-u", "-b", "100M", "-l", "1100", "-t", "2", *extra, "-J", timeout=25)
        summary = json.JSONDecoder().raw_decode(res.stdout[res.stdout.index("{"):])[0]["end"]["sum"]
        assert summary["packets"] > 200 and summary["lost_packets"] == 0, (label, extra, summary)
        assert _counted_since(bench, before_rec) >= 0.5 * summary["packets"], (
            label, extra, summary["packets"], "suite flow did not hit hardware FE records")


@pytest.mark.parametrize("label,kind,cipher,key_bytes,auth,auth_bytes,icv_bits,spi_seed", SUITES,
                         ids=[s[0] for s in SUITES])
def test_w1_6e_supported_suites_bidirectional_offload(lab_report, label, kind, cipher, key_bytes,
                                                      auth, auth_bytes, icv_bits, spi_seed):
    bench = _bench()
    dut, wan_if = _require_suites_dut(bench)
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")
    dut_v4 = _dut_v4(dut, wan_if)
    dut_lan_v4 = _dut_v4(dut, bench.dut["lan_if"])
    peer_v4 = bench.wan["address"]
    lan_v4 = bench.lan["address"]

    before_dmesg = _dmesg_bad_lines(dut)
    before_dut_mib = _xfrm_stat(dut)
    before_wan_mib = _xfrm_stat(wan)
    before_steer_err = int(_run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer_errors").stdout.strip())

    out_algo = _algo_args(kind, cipher, key_bytes, auth, auth_bytes, icv_bits)
    in_algo = _algo_args(kind, cipher, key_bytes, auth, auth_bytes, icv_bits)

    with ExitStack() as cleanup:
        _verify_bidirectional_suite(
            bench, dut, wan_if, lan, wan, dut_v4, dut_lan_v4, peer_v4, lan_v4,
            cleanup, label, out_algo, in_algo, hex(spi_seed + 2), hex(spi_seed + 1),
        )

    after_steer_err = int(_run(dut, "cat", "/sys/module/ask/parameters/ipsec_steer_errors").stdout.strip())
    assert after_steer_err == before_steer_err, (label, before_steer_err, after_steer_err)
    for err_key in ("XfrmInStateProtoError", "XfrmInStateSeqError", "XfrmInStateMismatch"):
        assert _xfrm_stat(dut).get(err_key, 0) == before_dut_mib.get(err_key, 0), (label, err_key)
        assert _xfrm_stat(wan).get(err_key, 0) == before_wan_mib.get(err_key, 0), (label, err_key)
    assert _dmesg_bad_lines(dut) == before_dmesg, label


def test_w1_6e_ccm_gate_default_refused_and_opt_in(lab_report):
    bench = _bench()
    dut, wan_if = _require_suites_dut(bench)
    lan, wan = bench.endpoint("lan"), bench.endpoint("wan")
    dut_v4 = _dut_v4(dut, wan_if)
    dut_lan_v4 = _dut_v4(dut, bench.dut["lan_if"])
    peer_v4 = bench.wan["address"]
    lan_v4 = bench.lan["address"]

    # Default must remain N so unqualified CCM falls back to SW (tests/fdo_ipsec_gcm_fallback.py).
    default_val = _run(dut, "cat", CCM_PARAM).stdout.strip()
    assert default_val == "N", f"expected {CCM_PARAM} == N by default, got {default_val!r}"

    before_dmesg = _dmesg_bad_lines(dut)
    with ExitStack() as cleanup:
        refused_algo = _algo_args("aead", "rfc4309(ccm(aes))", 19, None, 0, 128)
        refused = _install_sa(
            dut, cleanup, dut_v4, peer_v4, "out", "0xa36e9001", REQIDS["out"],
            refused_algo, offload_dev=wan_if, check=False,
        )
        assert refused.rc != 0 and "ask: the SEC cannot run this kind of SA" in refused.stdout, refused

        _run(dut, "sh", "-c", f"echo 1 > {CCM_PARAM}")
        cleanup.callback(_run, dut, "sh", "-c", f"echo 0 > {CCM_PARAM}", check=False)
        assert _run(dut, "cat", CCM_PARAM).stdout.strip() == "Y"

        for idx, (key_bytes, icv_bits, spi_base) in enumerate((
            (19, 128, 0xa36e9100),
            (27, 96, 0xa36e9200),
            (35, 64, 0xa36e9300),
        )):
            with ExitStack() as inner:
                out_algo = _algo_args("aead", "rfc4309(ccm(aes))", key_bytes, None, 0, icv_bits)
                in_algo = _algo_args("aead", "rfc4309(ccm(aes))", key_bytes, None, 0, icv_bits)
                _verify_bidirectional_suite(
                    bench, dut, wan_if, lan, wan, dut_v4, dut_lan_v4, peer_v4, lan_v4,
                    inner, f"ccm-{idx}", out_algo, in_algo, hex(spi_base + 2), hex(spi_base + 1),
                )

    assert _run(dut, "cat", CCM_PARAM).stdout.strip() == "N"
    assert _dmesg_bad_lines(dut) == before_dmesg
