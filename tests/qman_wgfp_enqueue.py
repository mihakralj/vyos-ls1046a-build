"""Host tests for QMan enqueue backpressure and WireGuard egress ownership."""

from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
QMAN_PATCH = ROOT / "kernel/common/patches/board/4019-qman-enqueue-fqid.patch"
WGFP = ROOT / "kernel/common/files/drivers/net/ethernet/freescale/dpaa/dpaa_wgfp.c"


def extract(source, start, end):
    offset = source.index(start)
    return source[offset:source.index(end, offset)]


def test_enqueue_backpressure_and_wgfp_no_real_bpid_ownership():
    lines = QMAN_PATCH.read_text().splitlines()
    # The patch only adds, so qman_enqueue() itself stays as upstream wrote it.
    assert not [x for x in lines if x.startswith("-") and not x.startswith("---")]
    qman = "\n".join(x[1:] for x in lines if x.startswith("+"))
    tagged = extract(
        qman, "int qman_enqueue_fqid(", "\nEXPORT_SYMBOL_GPL(qman_enqueue_fqid)"
    )
    assert "return eq ? 0 : -EBUSY;" in tagged
    wgfp = WGFP.read_text()
    xmit = extract(wgfp, "void dpaa_wgfp_xmit(",
                   "\nEXPORT_SYMBOL_GPL(dpaa_wgfp_xmit)")
    assert "qman_enqueue" not in xmit
    assert "qman_enqueue_fqid" not in xmit
    assert "dpaa_wgfp_tx_submit(" in xmit
    assert "dpaa_wgfp_xmit_skb(" in xmit
    submit = extract(wgfp, "void dpaa_wgfp_tx_submit(",
                     "\nEXPORT_SYMBOL_GPL(dpaa_wgfp_tx_submit)")
    assert "fd.bpid = WGFP_BPID_INV;" in submit
    submit_skb = extract(wgfp, "static void wgfp_submit_skb(",
                         "\nvoid dpaa_wgfp_xmit(")
    assert "dev_queue_xmit(skb)" in submit_skb
