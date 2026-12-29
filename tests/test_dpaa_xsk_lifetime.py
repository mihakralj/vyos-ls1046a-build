"""Host tests for the AF_XDP pool attach order and detach lifetime."""

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
DPAA = ROOT / "kernel/common/files/drivers/net/ethernet/freescale/dpaa"
SOURCE = (DPAA / "af_xdp_pool/af_xdp_pool_main.c").read_text()
SETUP_PATCH = (ROOT / "kernel/common/patches/board"
               / "0069-dpaa-flavor-ops-hooks-xsk-wakeup-pool-setup-scaffold.patch").read_text()


def func(signature):
    start = SOURCE.index(signature)
    return SOURCE[start:SOURCE.index("\n}\n", start) + 3]


def test_detach_defers_intact_and_completes_on_retry(tmp_path):
    (tmp_path / "detach.h").write_text(func("static int af_xdp_pool_xsk_pool_detach("))
    binary = tmp_path / "detach"
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", f"-I{tmp_path}",
                    str(ROOT / "tests/dut/dpaa_xsk_detach.c"), "-o", str(binary)],
                   check=True)
    subprocess.run([str(binary)], check=True, timeout=30)


def test_attach_publishes_only_after_the_port_uses_the_pool():
    attach = func("static int af_xdp_pool_xsk_pool_attach(")
    programmed = attach.index("fman_port_set_rx_bpool(")
    rxq_bound = attach.index("xsk_pool_set_rxq_info(")
    published = attach.index("smp_store_release(&priv->xsk_port, port)")
    assert programmed < rxq_bound < published < attach.index("afx_fill_locked(priv, port)")
    # Nothing after publication may fail, so no error path has to undo it.
    assert "goto" not in attach[rxq_bound:attach.index("return 0;", published)]


def test_module_cannot_unload_under_a_pool_or_callback():
    assert ".owner                  = THIS_MODULE" in SOURCE
    attach = func("static int af_xdp_pool_xsk_pool_attach(")
    assert attach.count("__module_get(THIS_MODULE)") == 1
    assert "try_module_get(THIS_MODULE)" in func("static bool afx_txconf_destroy(")
    setup = SETUP_PATCH[SETUP_PATCH.index("+static int dpaa_setup_xsk_pool("):]
    setup = setup[:setup.index("static int dpaa_xdp(")]
    get = setup.index("try_module_get(ops->owner)")
    assert get < setup.index("attach_fn(priv, pool") < setup.index("module_put(owner)")
