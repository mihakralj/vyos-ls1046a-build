"""Host regression test: a port going down must not leave the QMan portal masked."""

from pathlib import Path
import os
import re
import subprocess

import pytest


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
TREE = Path(os.environ.get("KERNEL_TREE", ROOT / "work/linux-roundtrip"))
SOURCE = TREE / "drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"
HARNESS = ROOT / "tests/dut/dpaa_napi_stop.c"


def test_port_stop_releases_portal(tmp_path):
    if not SOURCE.exists():
        pytest.skip("no patched kernel tree; set KERNEL_TREE")
    functions = re.findall(
        r"^static \w+ dpaa_(?:eth_poll|eth_napi_enable|eth_napi_disable|"
        r"napi_release_portal|napi_resume_portal)\([^;{]*\)\n\{.*?^\}\n",
        SOURCE.read_text(), re.M | re.S)
    assert len(functions) >= 3
    (tmp_path / "driver.h").write_text("\n".join(functions))
    binary = tmp_path / "napi_stop"
    subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-misleading-indentation",
         f"-I{tmp_path}", str(HARNESS), "-o", str(binary)],
        check=True, text=True)
    result = subprocess.run([str(binary)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
