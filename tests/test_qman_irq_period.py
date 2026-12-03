"""Host regression test for F-336 (QMan portal DQRR interrupt period 100 -> 40 us)."""

import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_qman_pirq_iperiod_40(ktree: Path | None = None):
    base = ktree or Path(os.environ.get("KSRC", ROOT / "work/linux-6.18.65"))
    src = (base / "drivers/soc/fsl/qbman/qman.c").read_text()
    vals = re.findall(r"(?m)^#define QMAN_PIRQ_IPERIOD (\d+)\b", src)
    assert vals == ["40"], f"QMAN_PIRQ_IPERIOD must be defined once as 40, found {vals}"
    assert "qm_out(p, QM_REG_ITPR, QMAN_PIRQ_IPERIOD);" in src, "portal init no longer writes ITPR"


if __name__ == "__main__":
    test_qman_pirq_iperiod_40(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print("PASS test_qman_irq_period (1/1)")
