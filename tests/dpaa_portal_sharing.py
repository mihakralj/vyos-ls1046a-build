"""Host regression tests for dpaa_eth's use of the QMan portal all ports share."""

from pathlib import Path
import os
import re
import subprocess

import pytest


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
TREE = Path(os.environ.get("KERNEL_TREE", ROOT / "work/linux-roundtrip"))
SOURCE = TREE / "drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"


def run(tmp_path, harness, names, minimum):
    if not SOURCE.exists():
        pytest.skip("no patched kernel tree; set KERNEL_TREE")
    functions = re.findall(
        rf"^static \w+ (?:{names})\([^;{{]*\)\n\{{.*?^\}}\n",
        SOURCE.read_text(), re.M | re.S)
    assert len(functions) >= minimum
    (tmp_path / "driver.h").write_text("\n".join(functions))
    binary = tmp_path / "harness"
    subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-misleading-indentation",
         f"-I{tmp_path}", str(ROOT / "tests/dut" / harness), "-o", str(binary)],
        check=True, text=True)
    result = subprocess.run([str(binary)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_port_stop_releases_portal(tmp_path):
    run(tmp_path, "dpaa_napi_stop.c",
        "dpaa_eth_poll|dpaa_eth_napi_enable|dpaa_eth_napi_disable|"
        "dpaa_napi_release_portal|dpaa_napi_resume_portal", 3)


def test_redirect_is_flushed_whoever_polls(tmp_path):
    run(tmp_path, "dpaa_xdp_flush.c", "dpaa_run_xdp", 1)
