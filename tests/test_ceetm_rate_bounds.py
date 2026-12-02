"""Host regression test for CEETM HTB rate overflow and 11-bit token-rate ceiling."""

from pathlib import Path
import re
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
QMAN_CEETM = ROOT / "kernel/common/files/drivers/soc/fsl/qbman/qman_ceetm.c"
DPAA_CEETM = ROOT / "kernel/common/files/drivers/net/ethernet/freescale/dpaa/dpaa_ceetm.c"
HARNESS = ROOT / "tests/dut/ceetm_rate_bounds.c"


def _extract_fn(source: str, name: str) -> str:
    m = re.search(rf"(?m)^int {re.escape(name)}\([\s\S]*?\n\}}\n", source)
    assert m, f"{name} not found"
    return m.group(0)


def test_qman_ceetm_bps2tokenrate_bounds():
    src = QMAN_CEETM.read_text()
    fn = _extract_fn(src, "qman_ceetm_bps2tokenrate")
    with tempfile.TemporaryDirectory(prefix="ceetm-rate-") as tmp:
        tmp = Path(tmp)
        (tmp / "bps2tokenrate_body.h").write_text(fn)
        bin_path = tmp / "ceetm_rate_bounds"
        subprocess.run(
            [
                "cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-Wno-type-limits", "-fsanitize=address,undefined",
                "-I", str(tmp), str(HARNESS), "-o", str(bin_path),
            ],
            check=True,
        )
        subprocess.run([str(bin_path)], check=True, timeout=15)


def test_dpaa_ceetm_no_unchecked_mul8():
    src = DPAA_CEETM.read_text()
    # Must not have bare `opt->rate * 8` or `opt->ceil * 8`
    assert not re.search(r"opt->(?:rate|ceil)\s*\*\s*8\b", src), (
        "dpaa_ceetm.c still has unchecked opt->rate/ceil * 8 multiplication"
    )
    assert "check_mul_overflow" in src
