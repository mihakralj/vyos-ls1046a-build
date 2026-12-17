"""Host test for the queues of IPsec steering in ask_xfrm.c."""

from pathlib import Path
import re
import subprocess
import tempfile

SRC = Path(__file__).resolve().parents[1] / "kernel/ask/oot-modules/ask/ask_xfrm.c"

HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64;
#define cpu_to_be16(x) (x)
#define cpu_to_be32(x) (x)
#define QMAN_FQ_FLAG_DYNAMIC_FQID 1
#define QMAN_FQ_FLAG_NO_ENQUEUE 2
#define QMAN_FQ_FLAG_TO_DCPORTAL 4
#define QM_INITFQ_WE_FQCTRL 1
#define QM_INITFQ_WE_DESTWQ 2
#define QM_INITFQ_WE_CONTEXTA 4
#define QM_INITFQ_WE_CONTEXTB 8
#define QM_INITFQ_WE_CGID 16
#define QM_FQCTRL_PREFERINCACHE 1
#define QM_FQCTRL_CGE 2
#define QMAN_INITFQ_FLAG_SCHED 1
struct qman_fq { u32 fqid; };
struct qm_mcc_initfq { u16 we_mask; struct { u16 fq_ctrl; u64 a; u32 context_b; u8 cgid; } fqd; };
static struct qm_mcc_initfq last;
static int qman_create_fq(u32 id, u32 flags, struct qman_fq *fq) { (void)id; (void)flags; fq->fqid = 9; return 0; }
static void qman_destroy_fq(struct qman_fq *fq) { (void)fq; }
static void qm_fqd_set_destwq(void *fqd, u16 ch, int wq) { (void)fqd; (void)ch; (void)wq; }
#define qm_fqd_context_a_set64(fqd, v) ((fqd)->a = (v))
static int qman_init_fq(struct qman_fq *fq, u32 flags, struct qm_mcc_initfq *o)
{ (void)fq; (void)flags; last = *o; return 0; }

#include "fq.h"

int main(void)
{
	struct qman_fq fq = { 0 };

	/* QMan maps the queue object for DMA when Context A is set: not possible for a static one */
	assert(!ask_steer_fq(&fq, 0, 1, 0, 0, false, 0));
	assert(last.we_mask == (QM_INITFQ_WE_FQCTRL | QM_INITFQ_WE_DESTWQ));
	assert(last.fqd.fq_ctrl == QM_FQCTRL_PREFERINCACHE);
	assert(!ask_steer_fq(&fq, QMAN_FQ_FLAG_TO_DCPORTAL, 1, 0xa000000200000000ULL, 0x77, false, 0));
	assert(last.we_mask == 15 && last.fqd.a == 0xa000000200000000ULL && last.fqd.context_b == 0x77);
	assert(!ask_steer_fq(&fq, 0, 1, 0, 0, true, 42));
	assert(last.we_mask == (QM_INITFQ_WE_FQCTRL | QM_INITFQ_WE_DESTWQ | QM_INITFQ_WE_CGID));
	assert(last.fqd.fq_ctrl == (QM_FQCTRL_PREFERINCACHE | QM_FQCTRL_CGE) && last.fqd.cgid == 42);

	return 0;
}
"""


def function(src: str, head: str) -> str:
    found = re.findall(re.escape(head) + r"[^;{]*\n\{\n.*?\n\}\n", src, re.S)
    assert len(found) == 1, f"{head!r} defined {len(found)} times"
    return found[0]


def test_ask_steer():
    src = SRC.read_text()
    with tempfile.TemporaryDirectory() as d:
        Path(d, "fq.h").write_text(function(src, "static int ask_steer_fq("))
        Path(d, "t.c").write_text(HARNESS)
        subprocess.run(["gcc", "-Wall", "-Werror", "-o", f"{d}/t", f"{d}/t.c"], check=True)
        subprocess.run([f"{d}/t"], check=True)


if __name__ == "__main__":
    test_ask_steer()
    print("PASS test_ask_steer")
