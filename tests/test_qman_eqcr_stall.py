"""Host regression test for F-337 (EQCR full-ring stall instrumentation, read-only)."""

import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]


def body(src: str, sig: str) -> str:
    m = re.search(re.escape(sig) + r"\n\{\n(.*?)\n\}\n", src, re.S)
    assert m, f"{sig} not found"
    return m.group(1)


def test_eqcr_stall(ktree: Path | None = None):
    base = ktree or Path(os.environ.get("KSRC", ROOT / "work/linux-6.18.65"))
    src = (base / "drivers/soc/fsl/qbman/qman.c").read_text()
    upd = body(src, "static void update_eqcr_ci(struct qman_portal *p, u8 avail)")
    assert "eqstall_note(p, qm_eqcr_cce_update(&p->p));" in upd, "update_eqcr_ci must feed eqstall_note"
    assert "qm_eqcr_cce_prefetch(&p->p);" in upd, "prefetch path must be unchanged"
    note = body(src, "static void eqstall_note(struct qman_portal *p, u8 diff)")
    for w in ("qm_out(", "iowrite", "writel", "qm_eqcr_pvb_commit"):
        assert w not in note, f"instrumentation must only read hardware, found {w}"
    assert note.count("s->drops++;") == 1 and "if (!diff)" in note, "drops must count failed refreshes"
    assert len(re.findall(r"\bupdate_eqcr_ci\(p, avail\);", src)) == 3, "three enqueue variants must use update_eqcr_ci"
    assert 'debugfs_create_file("qman_eqcr_stall", 0444' in src, "debugfs file missing"


if __name__ == "__main__":
    test_eqcr_stall(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print("PASS test_qman_eqcr_stall (1/1)")
