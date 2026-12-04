"""Host regression test for F-335 (dpaa_wgfp_fd_release S/G BMan leak fix)."""

import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]


def _dpaa_eth_c(ktree: Path | None = None) -> Path:
    base = ktree or Path(os.environ.get("KSRC", ROOT / "work/linux-6.18.62"))
    return base / "drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"


def test_dpaa_wgfp_fd_release_handles_sg(ktree: Path | None = None):
    src = _dpaa_eth_c(ktree).read_text()
    m = re.search(
        r"(?m)^void dpaa_wgfp_fd_release\(const struct qm_fd \*fd\)\n\{[\s\S]*?\n\}",
        src,
    )
    assert m, "dpaa_wgfp_fd_release() not found in dpaa_eth.c"
    body = m.group(0)
    assert "qm_fd_addr(fd)" in body, "must guard against zero-address FD"
    assert "dpaa_fd_release(" in body or "qm_fd_sg" in body, (
        "dpaa_wgfp_fd_release() must release SGT data fragments for qm_fd_sg FDs "
        "(delegate to dpaa_fd_release())"
    )


if __name__ == "__main__":
    ktree = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    test_dpaa_wgfp_fd_release_handles_sg(ktree)
    print("PASS test_wgfp_sg_release (1/1)")
