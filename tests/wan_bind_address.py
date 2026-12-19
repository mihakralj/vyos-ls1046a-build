import pytest

from _topology import wan_bind_address


pytestmark = pytest.mark.host


@pytest.mark.parametrize("address", ["", "0.0.0.0", "127.1", "::"])
def test_refuses_wildcard_or_non_ipv4_address(address):
    with pytest.raises(ValueError, match="ASK_WAN_IPERF_IP"):
        wan_bind_address(address)


def test_preserves_explicit_ipv4_address():
    assert wan_bind_address("192.0.2.8") == "192.0.2.8"
