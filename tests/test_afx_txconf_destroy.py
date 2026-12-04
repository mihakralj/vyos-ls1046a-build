"""Host ASan/UBSan test for af_xdp_pool afx_txconf_destroy() quarantine safety."""

from pathlib import Path
import re
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
AFX_C = ROOT / "kernel/common/files/drivers/net/ethernet/freescale/dpaa/af_xdp_pool/af_xdp_pool_main.c"
HARNESS = ROOT / "tests/dut/afx_txconf_destroy.c"


def _extract_fn(src: str, name: str) -> str:
    m = re.search(
        rf"(?m)^static (?:bool|void|int) {re.escape(name)}\([\s\S]*?\n\}}\n",
        src,
    )
    assert m, f"function {name} not found in af_xdp_pool_main.c"
    return m.group(0)


def test_afx_txconf_destroy_quarantine_asan():
    src = AFX_C.read_text()
    body = _extract_fn(src, "afx_txconf_fqs") + "\n" + _extract_fn(src, "afx_txconf_destroy")
    with tempfile.TemporaryDirectory(prefix="afx-txc-") as td:
        td_p = Path(td)
        (td_p / "afx_txconf_body.h").write_text(body)
        bin_path = td_p / "afx_txconf_destroy"
        subprocess.run(
            [
                "cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-parameter",
                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                "-I", str(td_p), str(HARNESS), "-o", str(bin_path),
            ],
            check=True,
        )
        subprocess.run([str(bin_path)], check=True, timeout=15)


def test_afx_callers_gate_kfree_on_txconf_destroy():
    src = AFX_C.read_text()
    # Both attach error unwind and detach must gate kfree(port) on afx_txconf_destroy()
    assert src.count("afx_txconf_destroy(priv, &port->txc)") == 2
    assert "if (txc_freed)\n\t\tkfree(port);" in src or "if (afx_txconf_destroy(priv, &port->txc))" in src
    # afx_txconf_dqrr must guard on dying flag
    dqrr = re.search(
        r"(?m)^static enum qman_cb_dqrr_result\s+afx_txconf_dqrr\([\s\S]*?\n\}",
        src,
    )
    assert dqrr, "afx_txconf_dqrr not found"
    assert "READ_ONCE(c->dying)" in dqrr.group(0)
