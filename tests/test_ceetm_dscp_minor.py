"""Host test: DSCP class lookup of tagged and non-linear locally sent frames."""

from pathlib import Path
import subprocess

import pytest


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "kernel/common/files/drivers/net/ethernet/freescale/dpaa/dpaa_ceetm.c"


def test_dscp_minor_lookup(tmp_path):
    text = SOURCE.read_text()
    start = text.rindex("static u32 dpaa_ceetm_dscp_sw_minor_lookup(")
    (tmp_path / "minor.h").write_text(text[start:text.index("\n}\n", start) + 3])
    binary = tmp_path / "minor"
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", f"-I{tmp_path}",
                    str(ROOT / "tests/dut/dpaa_ceetm_dscp_minor.c"), "-o", str(binary)],
                   check=True)
    subprocess.run([str(binary)], check=True, timeout=30)
