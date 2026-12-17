"""W1-6b: Extended Sequence Numbers (ESN, RFC 4303 / 4304) packet offload gate.

Verifies on a cold-booted ASK2 DUT with ask.ipsec=1 and esp-hw-offload enabled:
  1. ESN without replay-window / replay_esn is refused safely.
  2. Bidirectional AES-128-GCM-16 ESN SAs (flag esn, replay-window 32,
     offload packet dev <wan> dir in|out) install and pass real encrypted
     ping traffic with a software Linux XFRM peer across the 32-bit sequence
     rollover (outbound initialized at 0xfffffff8 -> wraps past 0xffffffff
     to 0x1_00000008+).
  3. xdo_dev_state_update_stats syncs 64-bit oseq_hi >= 1 back to XFRM without
     lockdep, KASAN, or XFRM MIB errors, and tears down cleanly.
"""

from contextlib import ExitStack
import json
import re
import secrets

import pytest

from ask2_offload import _bench

pytestmark = [pytest.mark.ask2, pytest.mark.portable, pytest.mark.backend("ask2")]

DUT_INNER = "198.18.239.1"
PEER_INNER = "198.18.239.2"
INNER_DEV = "askesn0"
SPIS = {"in": "0xa26b0001", "out": "0xa26b0002"}
REQIDS = {"in": "49601", "out": "49602"}
WRAP_START_OSEQ = "0xfffffff8"
PROBE_COUNT = 16


def _run(ep, *argv, check=True, timeout=15):
    result = ep.execute(list(argv), timeout=timeout)
    if check:
        assert result.rc == 0, (argv, result)
    return result


def _add(ep, cleanup, add, delete, *, check=True):
    result = _run(ep, *add, check=check)
    if result.rc == 0:
        cleanup.callback(_run, ep, *delete, check=False)
    return result


def _dut_wan_v4(dut, wan_if):
    data = json.loads(_run(dut, "ip", "-j", "-4", "addr", "show", "dev", wan_if).stdout)
    return next(a["local"] for a in data[0]["addr_info"] if a.get("scope") == "global")


def _peer_if_for(wan_ep, dut_v4):
    route, = json.loads(_run(wan_ep, "ip", "-j", "route", "get", dut_v4).stdout)
    return route["dev"]


def _xfrm_stat(ep):
    out = _run(ep, "cat", "/proc/net/xfrm_stat", check=False).stdout
    return {m[1]: int(m[2]) for m in re.finditer(r"^(\S+)\s+(\d+)$", out, re.M)}


def parse_esn_counters(state_text):
    """Extract (oseq_hi, oseq, seq_hi, seq) from `ip -d -s xfrm state get` output."""
    marker = "anti-replay esn context:"
    scope = state_text.split(marker, 1)[1] if marker in state_text else state_text

    def grab(name):
        m = re.search(rf"\b{name}\s+(0x[0-9a-fA-F]+|\d+)\b", scope)
        return int(m[1], 0) if m else 0

    return {
        "oseq_hi": grab("oseq-hi"),
        "oseq": grab("oseq"),
        "seq_hi": grab("seq-hi"),
        "seq": grab("seq"),
    }


def _dmesg_bad_lines(dut):
    out = _run(dut, "dmesg", "-t", check=False).stdout
    pat = re.compile(r"BUG:|KASAN:|possible recursive locking|WARNING: CPU:|lockdep", re.I)
    return [line for line in out.splitlines() if pat.search(line)]


def _state_id(local_outer, peer_outer, direction, *, spi=True):
    src, dst = (local_outer, peer_outer) if direction == "out" else (peer_outer, local_outer)
    return ("src", src, "dst", dst, "proto", "esp", *(("spi", SPIS[direction]) if spi else ()))


def _install_sa(ep, cleanup, local_outer, peer_outer, direction, spi, reqid, key_hex, *,
                offload_dev=None, init_oseq=None, init_seq=None):
    src, dst = (local_outer, peer_outer) if direction == "out" else (peer_outer, local_outer)
    state_id = ("src", src, "dst", dst, "proto", "esp", "spi", spi)
    cmd = [
        "ip", "xfrm", "state", "add", *state_id,
        "mode", "tunnel", "reqid", reqid,
        "aead", "rfc4106(gcm(aes))", key_hex, "128",
        "flag", "esn", "replay-window", "0" if (offload_dev and direction == "out") else "32",
    ]
    if init_oseq is not None:
        cmd += ["replay-oseq", init_oseq, "replay-oseq-hi", "0"]
    if init_seq is not None:
        cmd += ["replay-seq", init_seq, "replay-seq-hi", "0"]
    if offload_dev:
        cmd += ["offload", "packet", "dev", offload_dev, "dir", direction]
    _add(ep, cleanup, cmd, ("ip", "xfrm", "state", "delete", *state_id))


def _install_policies(ep, cleanup, local_outer, peer_outer, local_in, peer_in,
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


def test_esn_requires_replay_window_and_rejects_bad_state(lab_report):
    bench = _bench()
    dut, wan_if = bench.endpoint("dut"), bench.dut["wan_if"]
    ipsec = _run(dut, "cat", "/sys/module/ask/parameters/ipsec", check=False)
    if ipsec.rc != 0 or ipsec.stdout.strip() != "Y":
        pytest.skip("W1-6b requires a cold-booted ASK2 image with ask.ipsec=1")
    features = _run(dut, "ethtool", "-k", wan_if).stdout
    assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M), (wan_if, features)

    dut_v4 = _dut_wan_v4(dut, wan_if)
    peer_v4 = bench.wan["address"]
    key_hex = "0x" + secrets.token_hex(20)
    bad = _run(
        dut, "ip", "xfrm", "state", "add",
        "src", peer_v4, "dst", dut_v4, "proto", "esp", "spi", "0xa26b0099",
        "mode", "tunnel", "reqid", "49699",
        "aead", "rfc4106(gcm(aes))", key_hex, "128",
        "flag", "esn", "offload", "packet", "dev", wan_if, "dir", "in",
        check=False,
    )
    if bad.rc == 0:
        _run(dut, "ip", "xfrm", "state", "delete",
             "src", peer_v4, "dst", dut_v4, "proto", "esp", "spi", "0xa26b0099", check=False)
    assert bad.rc != 0, "inbound ESN state without replay-window must be refused"


def test_esn_offload_32bit_sequence_wrap_and_stats_sync(lab_report):
    bench = _bench()
    dut, wan_ep, wan_if = bench.endpoint("dut"), bench.endpoint("wan"), bench.dut["wan_if"]
    ipsec = _run(dut, "cat", "/sys/module/ask/parameters/ipsec", check=False)
    if ipsec.rc != 0 or ipsec.stdout.strip() != "Y":
        pytest.skip("W1-6b requires a cold-booted ASK2 image with ask.ipsec=1")
    features = _run(dut, "ethtool", "-k", wan_if).stdout
    assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M), (wan_if, features)

    dut_v4 = _dut_wan_v4(dut, wan_if)
    peer_v4 = bench.wan["address"]
    peer_if = _peer_if_for(wan_ep, dut_v4)
    key_out = "0x" + secrets.token_hex(20)
    key_in = "0x" + secrets.token_hex(20)

    before_dmesg = _dmesg_bad_lines(dut)
    before_dut_mib = _xfrm_stat(dut)
    before_wan_mib = _xfrm_stat(wan_ep)

    with ExitStack() as cleanup:
        # Provision inner loopbacks/dummy endpoints & routes on DUT and peer.
        _add(dut, cleanup, ("ip", "link", "add", INNER_DEV, "type", "dummy"),
             ("ip", "link", "del", INNER_DEV))
        _run(dut, "ip", "link", "set", INNER_DEV, "up")
        _add(dut, cleanup, ("ip", "addr", "add", f"{DUT_INNER}/32", "dev", INNER_DEV),
             ("ip", "addr", "del", f"{DUT_INNER}/32", "dev", INNER_DEV))
        _add(dut, cleanup, ("ip", "route", "add", f"{PEER_INNER}/32", "dev", wan_if, "src", DUT_INNER),
             ("ip", "route", "del", f"{PEER_INNER}/32", "dev", wan_if, "src", DUT_INNER))

        _add(wan_ep, cleanup, ("ip", "link", "add", INNER_DEV, "type", "dummy"),
             ("ip", "link", "del", INNER_DEV))
        _run(wan_ep, "ip", "link", "set", INNER_DEV, "up")
        _add(wan_ep, cleanup, ("ip", "addr", "add", f"{PEER_INNER}/32", "dev", INNER_DEV),
             ("ip", "addr", "del", f"{PEER_INNER}/32", "dev", INNER_DEV))
        _add(wan_ep, cleanup, ("ip", "route", "add", f"{DUT_INNER}/32", "dev", peer_if, "src", PEER_INNER),
             ("ip", "route", "del", f"{DUT_INNER}/32", "dev", peer_if, "src", PEER_INNER))

        # Install DUT packet-offloaded ESN SAs (outbound starts at 0xfffffff8 to force 32-bit wrap).
        _install_sa(dut, cleanup, dut_v4, peer_v4, "out", SPIS["out"], REQIDS["out"],
                    key_out, offload_dev=wan_if, init_oseq=WRAP_START_OSEQ)
        _install_sa(dut, cleanup, dut_v4, peer_v4, "in", SPIS["in"], REQIDS["in"],
                    key_in, offload_dev=wan_if, init_seq="0")
        _install_policies(dut, cleanup, dut_v4, peer_v4, DUT_INNER, PEER_INNER,
                          SPIS["out"], REQIDS["out"], REQIDS["in"], offload_dev=wan_if)

        # Install matching software ESN SAs on peer (peer "in" mirrors DUT "out", peer "out" mirrors DUT "in").
        _install_sa(wan_ep, cleanup, peer_v4, dut_v4, "in", SPIS["out"], REQIDS["in"],
                    key_out, init_seq=WRAP_START_OSEQ)
        _install_sa(wan_ep, cleanup, peer_v4, dut_v4, "out", SPIS["in"], REQIDS["out"],
                    key_in, init_oseq="0")
        _install_policies(wan_ep, cleanup, peer_v4, dut_v4, PEER_INNER, DUT_INNER,
                          SPIS["in"], REQIDS["out"], REQIDS["in"])

        # Verify DUT states show ESN + packet offload before traffic.
        out_before = _run(dut, "ip", "-d", "-s", "xfrm", "state", "get",
                          *_state_id(dut_v4, peer_v4, "out")).stdout
        in_before = _run(dut, "ip", "-d", "-s", "xfrm", "state", "get",
                         *_state_id(dut_v4, peer_v4, "in")).stdout
        assert f"offload parameters: dev {wan_if} dir out mode packet" in out_before, out_before
        assert f"offload parameters: dev {wan_if} dir in mode packet" in in_before, in_before
        assert re.search(r"\bflag\b[^\n]*\besn\b", out_before), out_before
        assert re.search(r"\bflag\b[^\n]*\besn\b", in_before), in_before

        # Send PROBE_COUNT pings across 0xffffffff -> 0x100000008+.
        ping = _run(dut, "ping", "-n", "-c", str(PROBE_COUNT), "-i", "0.05", "-W", "2",
                    "-I", DUT_INNER, PEER_INNER, timeout=20)
        assert f"{PROBE_COUNT} received" in ping.stdout, ping.stdout

        # Dump stats (exercises xdo_dev_state_update_stats) and verify 64-bit oseq_hi rollover.
        out_after = _run(dut, "ip", "-d", "-s", "xfrm", "state", "get",
                         *_state_id(dut_v4, peer_v4, "out")).stdout
        in_after = _run(dut, "ip", "-d", "-s", "xfrm", "state", "get",
                        *_state_id(dut_v4, peer_v4, "in")).stdout
        c_out = parse_esn_counters(out_after)
        c_in = parse_esn_counters(in_after)
        assert c_out["oseq_hi"] == 1 and c_out["oseq"] >= (PROBE_COUNT - 8), (c_out, out_after)
        assert c_in["seq"] >= PROBE_COUNT, (c_in, in_after)

        for err_key in ("XfrmInStateProtoError", "XfrmInStateSeqError", "XfrmInStateMismatch"):
            assert _xfrm_stat(dut).get(err_key, 0) == before_dut_mib.get(err_key, 0), err_key
            assert _xfrm_stat(wan_ep).get(err_key, 0) == before_wan_mib.get(err_key, 0), err_key

    after_dmesg = _dmesg_bad_lines(dut)
    assert after_dmesg == before_dmesg, after_dmesg
