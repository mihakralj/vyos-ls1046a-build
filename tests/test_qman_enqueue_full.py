#!/usr/bin/env python3
"""F-340: qman_enqueue() must report a full ring instead of dropping the frame.

Compiles the function from a kernel tree against a stub portal.
Usage: test_qman_enqueue_full.py <kernel tree>
"""

from pathlib import Path
import subprocess
import sys
import tempfile

STUB = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stddef.h>
typedef uint8_t u8; typedef uint32_t u32;
#define unlikely(x) (x)
#define cpu_to_be32(x) (x)
#define QM_EQCR_VERB_CMD_ENQUEUE 1
#define local_irq_save(f) ((f) = 0, irq++)
#define local_irq_restore(f) ((void)(f), irq--)
struct qm_fd { u32 cmd; };
struct qm_eqcr_entry { u32 fqid, tag; struct qm_fd fd; };
struct qman_fq { u32 fqid; };
struct qman_portal { int use_eqcr_ci_stashing; int p; };
static struct qman_portal portal;
static struct qm_eqcr_entry slot;
static int irq, refs, full, commits;
static struct qman_portal *get_affine_portal(void) { refs++; return &portal; }
static void put_affine_portal(void) { refs--; }
static struct qm_eqcr_entry *qm_eqcr_start_stash(int *p) { return full ? NULL : &slot; }
static struct qm_eqcr_entry *qm_eqcr_start_no_stash(int *p) { return full ? NULL : &slot; }
static u8 qm_eqcr_get_avail(int *p) { return full ? 0 : 7; }
static void update_eqcr_ci(struct qman_portal *p, u8 avail) { }
static void qm_fqid_set(struct qm_eqcr_entry *e, u32 fqid) { e->fqid = fqid; }
static u32 fq_to_tag(struct qman_fq *fq) { return 42; }
static void qm_eqcr_pvb_commit(int *p, u8 verb) { commits++; }
"""
MAIN = r"""
int main(void)
{
	struct qman_fq fq = { 7 };
	struct qm_fd fd = { 9 };

	for (portal.use_eqcr_ci_stashing = 0; portal.use_eqcr_ci_stashing < 2; portal.use_eqcr_ci_stashing++) {
		commits = 0;
		full = 1;
		assert(qman_enqueue(&fq, &fd) == -EBUSY && !commits);
		full = 0;
		assert(qman_enqueue(&fq, &fd) == 0 && commits == 1);
		assert(slot.fqid == 7 && slot.tag == 42 && slot.fd.cmd == 9);
		assert(!irq && !refs);
	}
	return 0;
}
"""


def main(tree):
    src = (Path(tree) / "drivers/soc/fsl/qbman/qman.c").read_text()
    start = src.index("int qman_enqueue(struct qman_fq *fq")
    body = src[start:src.index("EXPORT_SYMBOL(qman_enqueue);", start)]
    with tempfile.TemporaryDirectory() as tmp:
        c = Path(tmp) / "t.c"
        c.write_text(STUB + body + MAIN)
        subprocess.run(["cc", "-std=gnu11", "-o", f"{tmp}/t", str(c)], check=True)
        if subprocess.run([f"{tmp}/t"]).returncode:
            sys.exit("FAIL: qman_enqueue() does not report a full ring")
    print("### F-340: qman_enqueue() reports a full ring")


if __name__ == "__main__":
    main(sys.argv[1])
