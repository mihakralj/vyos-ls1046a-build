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
    code = "\n".join(functions)
    if "dpaa_eth_napi_enable(" in code:     # the design that failed this test
        code = "#define OPEN_ENABLES_NAPI\n" + code
    (tmp_path / "driver.h").write_text(code)
    binary = tmp_path / "harness"
    subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-misleading-indentation",
         f"-I{tmp_path}", str(ROOT / "tests/dut" / harness), "-o", str(binary)],
        check=True, text=True)
    result = subprocess.run([str(binary)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_stopped_port_never_blocks_the_portal(tmp_path):
    run(tmp_path, "dpaa_napi_stop.c",
        "dpaa_eth_poll|dpaa_napi_add|dpaa_eth_napi_enable|dpaa_eth_napi_disable|"
        "dpaa_napi_release_portal|dpaa_napi_resume_portal", 2)


def test_redirect_is_flushed_whoever_polls(tmp_path):
    run(tmp_path, "dpaa_xdp_flush.c", "dpaa_run_xdp", 1)


def body(name):
    if not SOURCE.exists():
        pytest.skip("no patched kernel tree; set KERNEL_TREE")
    found = re.findall(rf"^static [^;{{}}]*\b{name}\([^;{{]*\)\n\{{.*?^\}}\n",
                       SOURCE.read_text(), re.M | re.S)
    assert len(found) == 1, name
    return found[0]


def test_open_and_stop_leave_the_napi_enabled():
    for name in ("dpaa_open", "dpaa_stop"):
        assert not re.search(r"napi_(en|dis)able", body(name)), name


def test_stopped_port_drops_before_touching_the_buffer():
    rx = body("rx_default_dqrr")
    drop = re.search(r"if \(unlikely\(!netif_running\(net_dev\)\)\) \{(.*?)\n\t\}", rx, re.S)
    assert drop and drop[1].count("dpaa_fd_release(net_dev, fd);") == 1
    assert drop[1].rstrip().endswith("return qman_cb_dqrr_consume;")
    assert rx.index("dpaa_eth_napi_schedule(") < drop.start()
    assert drop.end() < rx.index("dpaa_eth_refill_bpools(") < rx.index("\tdma_unmap_page(")


def test_xdp_swap_cannot_fail_after_publishing_the_program():
    """The core puts the program when the driver returns an error."""
    after = body("dpaa_setup_xdp").split("xchg(&priv->xdp_prog", 1)[1]
    assert re.findall(r"return [^;]+;", after) == ["return 0;"]


def test_stopped_port_sends_no_zero_copy_frames():
    source = (ROOT / "kernel/common/files/drivers/net/ethernet/freescale/dpaa"
              / "af_xdp_pool/af_xdp_pool_main.c").read_text()
    tx = source.split("\nstatic void af_xdp_pool_napi_tx_zc(struct dpaa_priv *priv)\n{", 1)[1]
    assert "!netif_running(priv->net_dev)" in tx[:tx.index("rcu_dereference(priv->xsk_pool")]


def test_hashed_rx_queues_do_not_share_one_xdp_queue():
    """The hashed queues run on four CPUs. As one XDP queue they all fed one
    copy-mode AF_XDP socket without a lock and corrupted its flush list."""
    if not SOURCE.exists():
        pytest.skip("no patched kernel tree; set KERNEL_TREE")
    index = re.findall(r"xdp_rxq_info_reg\(&dpaa_fq->xdp_rxq,\s*dpaa_fq->net_dev,\s*([^,]*?),",
                       SOURCE.read_text())
    assert index == ["dpaa_fq->fqid"]
