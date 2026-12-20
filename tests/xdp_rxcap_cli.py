import runpy
import socket
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.host
@pytest.mark.parametrize("ifname", ["../eth4", "eth4/peer", "x" * 16])
def test_invalid_interface_is_rejected_by_parser(ifname):
    script = Path(__file__).resolve().parents[1] / "bin/dpaa1-xdp-rxcap.py"
    result = subprocess.run(
        [sys.executable, str(script), ifname], capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 2
    assert "argument iface: invalid network interface name" in result.stderr


@pytest.mark.host
def test_counter_sampling_uses_kernel_interface_name(monkeypatch):
    script = Path(__file__).resolve().parents[1] / "bin/dpaa1-xdp-rxcap.py"
    sample = runpy.run_path(str(script))["read_ethtool_stats"]

    def lookup(ifindex):
        assert ifindex == 42
        return "lo"

    def ethtool(argv, **kwargs):
        assert argv == ["ethtool", "-S", "lo"]
        return b"rx_packets: 13\n"

    monkeypatch.setattr(socket, "if_indextoname", lookup)
    monkeypatch.setattr(subprocess, "check_output", ethtool)
    assert sample(42)["rx_packets"] == 13
