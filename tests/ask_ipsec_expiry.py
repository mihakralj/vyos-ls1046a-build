"""W1-1: an ASK2 CBC packet-offloaded SA expires on its own XFRM timer."""

import re
import secrets
import time

import pytest

from ask2_offload import _bench

pytestmark = [pytest.mark.ask2, pytest.mark.portable, pytest.mark.backend("ask2")]

HARD_LIFETIME = 10
OUTER = ("198.18.237.1", "198.18.237.2")


def _run(dut, *argv):
    result = dut.execute(argv, timeout=5)
    assert result.rc == 0, (argv[:4], result.stdout)
    return result.stdout.strip()


@pytest.mark.parametrize(("direction", "spi"), [("out", "0xa2370001"), ("in", "0xa2370002")])
def test_packet_offloaded_cbc_sa_hard_expires(lab_report, direction, spi):
    bench = _bench()
    dut, port = bench.endpoint("dut"), bench.dut["lan_if"]
    params = "/sys/module/ask/parameters"
    if _run(dut, "cat", f"{params}/ipsec") != "Y":
        pytest.skip("W1-1 requires a cold-booted DUT with ASK IPsec enabled")
    assert _run(dut, "cat", f"{params}/ipsec_steer") == "N"
    features = _run(dut, "ethtool", "-k", port)
    assert re.search(r"^\s*esp-hw-offload:\s+on\b", features, re.MULTILINE), (port, features)

    src, dst = OUTER if direction == "out" else OUTER[::-1]
    identity = ("src", src, "dst", dst, "proto", "esp", "spi", spi)

    def state():
        return _run(dut, "ip", "-d", "-s", "xfrm", "state", "list", "nokeys", *identity)

    assert not state(), "test SA identity is already in use"
    started = time.monotonic()
    _run(dut, "ip", "xfrm", "state", "add", *identity, "mode", "tunnel",
         "enc", "cbc(aes)", "0x" + secrets.token_hex(16),
         "auth-trunc", "hmac(sha256)", "0x" + secrets.token_hex(32), "128",
         "limit", "time-hard", str(HARD_LIFETIME),
         "offload", "packet", "dev", port, "dir", direction)
    try:
        before = state()
        assert f"crypto offload parameters: dev {port} dir {direction} mode packet" in before, before
        assert re.search(rf"\bhard {HARD_LIFETIME}\(sec\)", before), before
        deadline = time.monotonic() + HARD_LIFETIME + 5
        while state():
            assert time.monotonic() < deadline, "SA remained installed after hard expiry"
            time.sleep(0.25)
        # XFRM stores add_time with second granularity.
        elapsed = time.monotonic() - started
        assert elapsed >= HARD_LIFETIME - 1, f"SA disappeared early ({elapsed:.2f}s)"
        print(f"{direction} {spi}: packet-offloaded SA expired after {elapsed:.2f}s")
    finally:
        if state():
            _run(dut, "ip", "xfrm", "state", "delete", *identity)
