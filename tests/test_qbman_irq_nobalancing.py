"""Host regression test for F-333 (QBMan portal IRQF_NOBALANCING + WQ_HIGHPRI)."""

import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]


def _qbman_dir(ktree: Path | None = None) -> Path:
    base = ktree or Path(os.environ.get("KSRC", ROOT / "work/linux-6.18.62"))
    return base / "drivers/soc/fsl/qbman"


def _read(name: str, ktree: Path | None = None) -> str:
    return (_qbman_dir(ktree) / name).read_text()


def test_qman_portal_irq_nobalancing(ktree: Path | None = None):
    src = _read("qman.c", ktree)
    assert re.search(
        r"request_irq\s*\(\s*c->irq\s*,\s*portal_isr\s*,\s*IRQF_NOBALANCING\s*,",
        src,
    ), "qman.c portal_isr must request IRQF_NOBALANCING"


def test_bman_portal_irq_nobalancing(ktree: Path | None = None):
    src = _read("bman.c", ktree)
    assert re.search(
        r"request_irq\s*\(\s*c->irq\s*,\s*portal_isr\s*,\s*IRQF_NOBALANCING\s*,",
        src,
    ), "bman.c portal_isr must request IRQF_NOBALANCING"


def test_dpaa_set_portal_irq_affinity_no_can_set_guard(ktree: Path | None = None):
    src = _read("dpaa_sys.h", ktree)
    m = re.search(
        r"static inline int dpaa_set_portal_irq_affinity\([\s\S]*?\n\}",
        src,
    )
    assert m, "dpaa_set_portal_irq_affinity not found in dpaa_sys.h"
    body = re.sub(r"/\*[\s\S]*?\*/", "", m.group(0))
    assert "irq_can_set_affinity" not in body, (
        "dpaa_set_portal_irq_affinity must not guard on irq_can_set_affinity() "
        "(returns false for IRQF_NOBALANCING interrupts)"
    )
    assert "irq_set_affinity(" in body


def test_qman_portal_wq_highpri(ktree: Path | None = None):
    src = _read("qman.c", ktree)
    assert re.search(
        r'alloc_workqueue\s*\(\s*"qman_portal_wq"\s*,\s*(?:WQ_PERCPU\s*\|\s*)?WQ_HIGHPRI\s*\|\s*WQ_MEM_RECLAIM\s*,\s*1\s*\)',
        src,
    ), "qman_portal_wq must use WQ_HIGHPRI | WQ_MEM_RECLAIM (max_active=1)"


if __name__ == "__main__":
    ktree = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    test_qman_portal_irq_nobalancing(ktree)
    test_bman_portal_irq_nobalancing(ktree)
    test_dpaa_set_portal_irq_affinity_no_can_set_guard(ktree)
    test_qman_portal_wq_highpri(ktree)
    print("PASS test_qbman_irq_nobalancing (4/4)")

