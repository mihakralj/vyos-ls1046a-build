"""F-338: clean QMan private memory (FQD/PFDR) to PoC after zeroing on arm64.

Root cause of the IPsec FMan-global wedge. qm_set_memory() zeroes the FQD and
PFDR windows through a write-back cacheable memremap() and cleans the cache
only on PPC (since 97777078d695, v5.4). QMan accesses both windows
non-coherently (DPAA RM), so zero lines still dirty in L2 when INIT_PFDR
builds the PFDR free list are written back later over some list nodes. When
the free-list head pops a zeroed node it becomes 0 while PFDR_FPC stays large,
no error fires (PEBI/PLWI test only the count), and every enqueue that needs a
PFDR stops: all DPAA ports die once an FQ backlog reaches that node. On LS1046A
cold boots, 11-17 nodes were zeroed per boot; whether a boot wedged was
predicted 10/10 from their depth, with head=0 at every wedge.

Fix: dcache_clean_inval_poc() over the zeroed range before memunmap(), ahead
of the BAR writes and INIT_PFDR. Covers FQD as well.

Idempotent; count-gated anchor.
"""

import sys

QMAN_CCSR = "drivers/soc/fsl/qbman/qman_ccsr.c"
MARK = "F-338"

OLD = """	flush_dcache_range((unsigned long) ptr, (unsigned long) ptr+size);
#endif
	memunmap(ptr);
"""

NEW = """	flush_dcache_range((unsigned long) ptr, (unsigned long) ptr+size);
#elif defined(CONFIG_ARM64)
	/*
	 * F-338: likewise on arm64. Dirty zero lines written back after
	 * INIT_PFDR erase PFDR free-list nodes and stall QMan globally.
	 */
	dcache_clean_inval_poc((unsigned long)ptr, (unsigned long)ptr + size);
#endif
	memunmap(ptr);
"""


def main():
    try:
        with open(QMAN_CCSR) as f:
            src = f.read()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {QMAN_CCSR} not found")
        return 1

    if src.count(NEW) == 1:
        print(f"### {MARK}: already applied")
        return 0
    if src.count(OLD) != 1:
        print(f"### {MARK}: FATAL: anchor count {src.count(OLD)} != 1 in {QMAN_CCSR}")
        return 1
    with open(QMAN_CCSR, "w") as f:
        f.write(src.replace(OLD, NEW, 1))
    print(f"### {MARK}: arm64 cleans zeroed QMan FQD/PFDR memory to PoC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
