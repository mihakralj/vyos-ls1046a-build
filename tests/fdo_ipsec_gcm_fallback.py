"""G9 W1-0: FDO refuses unqualified AEAD (AES-CCM) packet offload.

AES-128-GCM-16 passed W1-1g and joined the allow-list; this gate checks that
unqualified AEAD suites (AES-128-CCM-16) still refuse packet offload cleanly
and fall back to software XFRM.

Run on a cold-booted rolling FDO image with fdo.ipsec=1 and IPv4 offload on
the test WAN port. This drives the kernel-netlink ``hw_offload = auto``
sequence with ip xfrm; it does not run strongSwan or negotiate an IKE tunnel.
Software here means XFRM owns the SA and ESP path, regardless of which
crypto API provider runs the AEAD. The synthetic peer does not answer: one
outbound probe checks SA accounting and WAN transmit progress, not peer interop.
"""

import re
from contextlib import ExitStack

import pytest

from fdo_offload import _bench

pytestmark = [pytest.mark.fdo, pytest.mark.portable, pytest.mark.backend("fdo")]

LOCAL = "198.18.235.1"
PEER = "198.18.235.2"
INNER = "198.18.236.2"
INNER_DEV = "fdogcm0"
PEER_MAC = "02:00:00:00:eb:02"
SPIS = {"in": "0xa2350001", "out": "0xa2350002"}
REQIDS = {"in": "49333", "out": "49334"}
CCM_KEY = "0x" + "a5" * 19  # 16-byte AES key followed by a 3-byte salt.


def _run(dut, *argv, check=True):
    result = dut.execute(argv, timeout=10)
    if check:
        assert result.rc == 0, (argv, result)
    return result


def _add(dut, cleanup, add, delete, *, check=True):
    result = _run(dut, *add, check=check)
    if result.rc == 0:
        cleanup.callback(_run, dut, *delete)
    return result


def _state_id(direction, *, spi=True):
    src, dst = (LOCAL, PEER) if direction == "out" else (PEER, LOCAL)
    return ("src", src, "dst", dst, "proto", "esp", *(("spi", SPIS[direction]) if spi else ()))


def _install_state(dut, cleanup, wan, direction):
    state_id = _state_id(direction)
    add = ("ip", "xfrm", "state", "add", *state_id, "mode", "tunnel",
           "reqid", REQIDS[direction], "aead", "rfc4309(ccm(aes))", CCM_KEY, "128")
    delete = ("ip", "xfrm", "state", "delete", *state_id)
    offload = ("dev", wan, "dir", direction)
    refused = _add(dut, cleanup, (*add, "offload", "packet", *offload), delete, check=False)
    assert refused.rc != 0 and "fdo: the SEC cannot run this kind of SA" in refused.stdout, (
        direction, refused)

    # XFRM treats EOPNOTSUPP on a crypto-offload request as a software install.
    _add(dut, cleanup, (*add, "offload", *offload), delete)
    shown = _run(dut, "ip", "-d", "xfrm", "state", "get", *state_id).stdout
    assert "offload parameters:" not in shown, (direction, shown)


def _install_policy(dut, cleanup, wan, direction):
    sa_dir = "out" if direction == "out" else "in"
    src, dst = (LOCAL, INNER) if direction == "out" else (INNER, LOCAL)
    selector = ("src", f"{src}/32", "dst", f"{dst}/32", "dir", direction)
    add = ("ip", "xfrm", "policy", "add", *selector, "tmpl",
           *_state_id(sa_dir, spi=direction == "out"), "mode", "tunnel",
           "reqid", REQIDS[sa_dir], "level", "required")
    delete = ("ip", "xfrm", "policy", "delete", *selector)
    if direction == "fwd":
        _add(dut, cleanup, add, delete)
    else:
        result = _add(dut, cleanup, (*add, "offload", "packet", "dev", wan), delete,
                      check=direction == "in")
        if direction == "out":
            assert result.rc != 0 and "fdo: the SA of this policy is not offloaded" in result.stdout, (
                direction, result)
            _add(dut, cleanup, add, delete)
    shown = _run(dut, "ip", "-d", "xfrm", "policy", "get", *selector).stdout
    assert ("offload" in shown) == (direction == "in"), (direction, shown)


def _outbound_packets(dut):
    shown = _run(dut, "ip", "-s", "xfrm", "state", "get", *_state_id("out")).stdout
    current = re.search(r"lifetime current:\s*\d+\(bytes\),\s+(\d+)\(packets\)", shown)
    assert current, shown
    return int(current[1])


def test_auto_unqualified_gcm_suite_falls_back_to_software(lab_report):
    bench = _bench()
    dut, wan = bench.endpoint("dut"), bench.dut["wan_if"]
    cmdline = _run(dut, "cat", "/proc/cmdline").stdout
    stale_ask = [tok for tok in cmdline.split() if re.match(r"^ask\.[A-Za-z0-9_]+=", tok)]
    assert not stale_ask, f"stale ask.*= cmdline parameter(s) ignored by fdo.ko: {stale_ask}"
    ipsec = _run(dut, "cat", "/sys/module/fdo/parameters/ipsec", check=False)
    if ipsec.rc != 0 or ipsec.stdout.strip() != "Y":
        pytest.skip("G9 requires a cold-booted FDO image with fdo.ipsec=1")
    features = _run(dut, "ethtool", "-k", wan).stdout
    assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.M), (wan, features)

    with ExitStack() as cleanup:
        address = (f"{LOCAL}/32", "dev", wan)
        route = (f"{PEER}/32", "dev", wan, "src", LOCAL)
        neigh = (PEER, "dev", wan)
        inner = (f"{INNER}/32", "dev", INNER_DEV)
        _add(dut, cleanup, ("ip", "address", "add", *address), ("ip", "address", "del", *address))
        _add(dut, cleanup, ("ip", "link", "add", INNER_DEV, "type", "dummy"),
             ("ip", "link", "del", INNER_DEV))
        _run(dut, "ip", "link", "set", INNER_DEV, "up")
        _add(dut, cleanup, ("ip", "route", "add", *route), ("ip", "route", "del", *route))
        _add(dut, cleanup, ("ip", "neigh", "add", *neigh, "lladdr", PEER_MAC, "nud", "permanent"),
             ("ip", "neigh", "del", *neigh))
        _add(dut, cleanup, ("ip", "route", "add", *inner), ("ip", "route", "del", *inner))

        for direction in ("in", "out"):
            _install_state(dut, cleanup, wan, direction)
        # Forward policies never request offload. FDO accepts the inbound
        # policy, but the outbound policy names the SPI of the refused SA.
        for direction in ("in", "fwd", "out"):
            _install_policy(dut, cleanup, wan, direction)

        tx_path = f"/sys/class/net/{wan}/statistics/tx_packets"
        before_sa = _outbound_packets(dut)
        before_tx = int(_run(dut, "cat", tx_path).stdout)
        ping = _run(dut, "ping", "-n", "-c", "1", "-W", "1", "-I", LOCAL, INNER, check=False)
        assert ping.rc == 1 and "sendmsg" not in ping.stdout, ping
        assert _outbound_packets(dut) == before_sa + 1
        after_tx = int(_run(dut, "cat", tx_path).stdout)
        assert after_tx > before_tx, (before_tx, after_tx)
