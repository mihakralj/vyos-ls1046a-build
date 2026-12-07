"""Host regression test for F-338: arm64 must clean the zeroed QMan private memory (FQD/PFDR) to PoC before QMan uses it."""

import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_privmem_clean(ktree: Path | None = None):
    base = ktree or Path(os.environ.get("KSRC", ROOT / "work/linux-6.18.65"))
    src = (base / "drivers/soc/fsl/qbman/qman_ccsr.c").read_text()
    m = re.search(r"static int qm_set_memory\(enum qm_memory memory, u64 ba, u32 size\)\n\{\n(.*?)\n\}\n", src, re.S)
    assert m, "qm_set_memory not found"
    body = m.group(1)
    zero, unmap = body.find("memset(ptr, 0, size);"), body.find("memunmap(ptr);")
    assert 0 <= zero < unmap, "qm_set_memory must zero through ptr and then unmap it"
    between = body[zero:unmap]
    assert "#elif defined(CONFIG_ARM64)" in between, "arm64 branch missing between memset and memunmap"
    assert "dcache_clean_inval_poc((unsigned long)ptr, (unsigned long)ptr + size);" in between, \
        "arm64 must clean+invalidate the whole zeroed range to PoC before memunmap"
    assert body.find("dcache_clean_inval_poc") < body.find("qm_ccsr_out(offset,"), "clean must precede the BAR writes"
    assert body.count("dcache_clean_inval_poc") == 1


if __name__ == "__main__":
    test_privmem_clean(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print("PASS test_qman_privmem_clean (1/1)")
