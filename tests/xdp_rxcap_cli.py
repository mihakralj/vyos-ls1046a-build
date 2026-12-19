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
