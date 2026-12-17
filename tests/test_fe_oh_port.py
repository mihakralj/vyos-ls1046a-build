"""Host test for F-339: a flow table on an O/H port, every step failing once."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
FMAN = "drivers/net/ethernet/freescale/fman"

HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8; typedef uint32_t u32;
#define __iomem
#define EXPORT_SYMBOL_GPL(x)
#define pr_info(...) ((void)0)
#define pr_err(...) ((void)0)
#define IS_ERR_VALUE(x) ((unsigned long)(x) >= (unsigned long)-4095)
#define FM_KG_MAX_NUM_OF_SCHEMES 32
#define FMAN_PCD_FE_PROFILE_ROUTED 0
struct mutex { int held; };
static void mutex_lock(struct mutex *m) { assert(!m->held++); }
static void mutex_unlock(struct mutex *m) { assert(!--m->held); }
#define test_bit(n, p) (!!(*(p) & (1UL << (n))))
#define set_bit(n, p) (*(p) |= 1UL << (n))
#define clear_bit(n, p) (*(p) &= ~(1UL << (n)))

struct keygen_scheme { bool used, miss_rss, use_hashing, bound; u8 hw_port_id, next_engine, cc_base_offset; u32 base_fqid, ekfc; };
struct fman_keygen { struct keygen_scheme schemes[32]; };
struct muram_info { int x; };
struct fman_pcd_ehash_table { bool per_port; };
struct fman_port { u32 occb; };
struct fman { struct fman_keygen *keygen; };
struct fman_pcd {
	struct fman *fman; struct mutex lock, fe_lock;
	unsigned long fe_port_armed[1], fe_port_faulted[1];
	bool fe_vm_chain_built, fe_vm_chain_faulted, fe_obs_armed;
	unsigned long fe_scaffold_gro, fe_scaffold_mto, fe_scaffold_ato, fe_int_buf_off;
	struct fman_pcd_ehash_table *fe_arming_v4_table; u8 fe_arming_port_id;
	int fe_ehash_tables;
};
static const struct { u32 ekfc; u8 key_size; } fman_pcd_fe_profiles[1] = { { 0x80180006, 50 } };

static struct fman_keygen kg; static struct fman fm = { &kg };
static struct fman_pcd pcd; static struct muram_info mur; static struct fman_port oh;
static struct fman_pcd_ehash_table tbl;
static char arena[4096];
static int step, fail_at, fail_at2, muram, tables; static bool owned; static u32 node_miss;
static int hit(void) { step++; return step == fail_at || step == fail_at2 ? -EIO : 0; }

static struct fman *fman_pcd_get_fman(struct fman_pcd *p) { return p->fman; }
static struct mutex *fman_pcd_get_lock(struct fman_pcd *p) { return &p->lock; }
static struct fman_pcd *fman_get_pcd(struct fman *f) { (void)f; return &pcd; }
static struct muram_info *fman_get_muram(struct fman *f) { (void)f; return &mur; }
static struct fman_port *fman_port_lookup_oh(struct fman *f, u8 id) { (void)f; return id == 4 ? &oh : NULL; }
static int fman_pcd_fe_retained_check(struct fman_pcd *p, u8 id)
{ return p->fe_arming_v4_table || test_bit(id, p->fe_port_faulted) ? -ESHUTDOWN : 0; }
static int fman_pcd_port_ensure_params_page(struct fman_pcd *p, struct fman_port *o) { (void)p; (void)o; return hit(); }
static unsigned long fman_pcd_muram_alloc(struct fman_pcd *p, size_t n)
{ static unsigned long next; (void)p; if (hit()) return -ENOMEM; muram += n; next = (next + 256) % 2048; return next + 256; }
static void fman_pcd_muram_free(struct fman_pcd *p, unsigned long o, size_t n) { (void)p; assert(o); muram -= n; }
static void *fman_muram_offset_to_vbase(struct muram_info *m, unsigned long o) { (void)m; return arena + o; }
#define memset_io memset
static int fman_pcd_ehash_table_set(struct fman_pcd *p, u32 mask, u8 ks, u8 sh)
{ (void)p; assert(mask == 0x7fff && ks == 50 && !sh); if (hit()) return -ENOMEM; tables++; return 0; }
static int fman_pcd_ehash_table_free(struct fman_pcd *p, struct fman_pcd_ehash_table *t)
{ (void)p; assert(t == &tbl); if (hit()) return -EIO; tables--; return 0; }
#define list_last_entry(a, b, c) (&tbl)
static int fman_pcd_fe_class_write_node(struct muram_info *m, unsigned long g, u8 row, struct fman_pcd_ehash_table *t,
					unsigned long ib, bool nia, u32 v)
{ (void)m; (void)t; (void)ib; assert(g && !row && nia); node_miss = v; return hit(); }
static void *fman_pcd_fe_port_find(struct fman_pcd *p, u8 id) { (void)p; (void)id; return owned ? &owned : NULL; }
static int fman_pcd_fe_port_set(struct fman_pcd *p, u8 id)
{
	assert(p->fe_arming_v4_table == &tbl && p->fe_arming_port_id == id && p->fe_scaffold_gro &&
	       p->fe_scaffold_mto && p->fe_scaffold_ato);
	if (hit()) return -ENOMEM;		/* before the hand-over */
	owned = true; p->fe_arming_v4_table = NULL; p->fe_arming_port_id = 0;
	p->fe_scaffold_gro = p->fe_scaffold_mto = p->fe_scaffold_ato = 0;
	return hit();				/* after it */
}
static int schemes(void) { int i, n = 0; for (i = 0; i < 32; i++) n += kg.schemes[i].used && kg.schemes[i].hw_port_id == 4; return n; }
static int fman_pcd_fe_port_del(struct fman_pcd *p, u8 id)
{ (void)p; (void)id; assert(!oh.occb && !schemes()); if (hit()) return -EIO; owned = false; muram -= 352; tables--; return 0; }
static int fman_pcd_fe_disarm_preflight_locked(struct fman_pcd *p, u8 id)
{ return test_bit(id, p->fe_port_faulted) ? -ESHUTDOWN : 0; }
static int __attribute__((unused))
fman_pcd_fe_class_detach_port_locked(struct fman_pcd *p, u8 id)
{ (void)p; (void)id; return 0; }
static int fman_port_set_oh_cc_base(struct fman_port *o, u32 off)
{
	assert(!pcd.lock.held);			/* F-311: never under pcd->lock */
	if (off) assert(owned && schemes() == 2);
	if (hit()) return -EIO;
	o->occb = off; return 0;
}
static int keygen_scheme_setup_verified(struct fman_keygen *k, u8 i)
{ assert(!k->schemes[i].used); if (hit()) return -EIO; k->schemes[i].used = true; return 0; }
static int keygen_scheme_clear(struct fman_keygen *k, u8 i)
{ if (hit()) return -EIO; memset(&k->schemes[i], 0, sizeof(k->schemes[i])); return 0; }
static int keygen_bind_port_to_schemes(struct fman_keygen *k, u8 i, bool b)
{ if (hit()) return -EIO; k->schemes[i].bound = b; return 0; }

#include "kg.h"
#include "pcd.h"

static void reset(void)
{
	memset(&kg, 0, sizeof(kg)); memset(&pcd, 0, sizeof(pcd)); memset(&oh, 0, sizeof(oh));
	pcd.fman = &fm; pcd.fe_vm_chain_built = true;
	kg.schemes[0].used = kg.schemes[2].used = true;		/* Rx ports */
	kg.schemes[0].hw_port_id = 9; kg.schemes[2].hw_port_id = 16;
	step = fail_at = fail_at2 = muram = tables = 0; owned = false; tbl.per_port = false;
}
static void check_rx(void)
{
	assert(kg.schemes[0].used && kg.schemes[2].used && !pcd.fe_lock.held && !pcd.lock.held);
	/* whatever failed, an Rx port can still be engaged */
	assert(!pcd.fe_arming_v4_table && !pcd.fe_scaffold_gro && !pcd.fe_arming_port_id);
}
int main(void)
{
	int n, m, attach_steps, detach_steps;
	struct keygen_scheme *t = &kg.schemes[1], *miss = &kg.schemes[3];

	reset();
	assert(fman_pcd_fe_oh_attach(&fm, 1, 5) == -EINVAL && fman_pcd_fe_oh_attach(&fm, 8, 5) == -EINVAL);
	assert(fman_pcd_fe_oh_attach(&fm, 4, 0) == -EINVAL && fman_pcd_fe_oh_attach(&fm, 3, 5) == -ENODEV);
	pcd.fe_vm_chain_built = false;
	assert(fman_pcd_fe_oh_attach(&fm, 4, 5) == -EAGAIN && !step);
	pcd.fe_vm_chain_built = true;
	assert(!fman_pcd_fe_oh_attach(&fm, 4, 0x777));
	attach_steps = step;
	check_rx();
	assert(t->used && t->bound && t->next_engine == 3 && t->ekfc == 0x80180006 && !t->miss_rss && !t->cc_base_offset);
	assert(miss->used && miss->bound && !miss->next_engine && !miss->ekfc && miss->miss_rss && !miss->use_hashing);
	assert(t->base_fqid == 0x777 && miss->base_fqid == 0x777 && node_miss == 0x00480103);
	assert(oh.occb && tbl.per_port && test_bit(4, pcd.fe_port_armed) && muram == 352 && tables == 1);
	assert(fman_pcd_fe_oh_attach(&fm, 4, 5) == -EBUSY && test_bit(4, pcd.fe_port_armed));
	step = 0;
	assert(!fman_pcd_fe_oh_detach(&fm, 4));
	detach_steps = step;
	check_rx();
	assert(!oh.occb && !muram && !tables && !schemes() && !pcd.fe_port_armed[0] && !pcd.fe_port_faulted[0]);
	assert(!fman_pcd_fe_oh_detach(&fm, 4));		/* nothing attached */

	/* One or two failing steps: all is released, or the port is marked and its owners are kept. */
	for (n = 1; n <= attach_steps; n++)
		for (m = n; m <= n + 12; m++) {
			reset(); fail_at = n; fail_at2 = m;
			assert(fman_pcd_fe_oh_attach(&fm, 4, 0x777) < 0);
			check_rx();
			assert(!oh.occb && !pcd.fe_port_armed[0]);
			if (!pcd.fe_port_faulted[0]) {
				assert(!muram && !tables && !owned);
				if (m == n) assert(!schemes());
			} else {
				assert(muram == 352 || m > n);
				assert(fman_pcd_fe_oh_attach(&fm, 4, 0x777) == -ESHUTDOWN);
			}
		}
	for (n = 1; n <= detach_steps; n++) {
		reset(); assert(!fman_pcd_fe_oh_attach(&fm, 4, 0x777));
		step = 0; fail_at = n;
		assert(fman_pcd_fe_oh_detach(&fm, 4) < 0);
		check_rx();
		assert(owned && muram == 352 && tables == 1 && test_bit(4, pcd.fe_port_faulted) && !pcd.fe_port_armed[0]);
	}
	/* no room for two schemes */
	reset(); for (n = 0; n < 31; n++) kg.schemes[n].used = true;
	assert(fman_pcd_fe_oh_attach(&fm, 4, 5) == -ENOSPC && !muram && !tables && !pcd.fe_port_faulted[0]);
	return 0;
}
"""


def section(text: str, name: str) -> str:
    begin, end = f"/* F-339-{name}-BEGIN */", f"/* F-339-{name}-END */"
    assert text.count(begin) == text.count(end) == 1, f"F-339 {name} code missing"
    return text.split(begin)[1].split(end)[0]


def test_fe_oh_port(ktree: Path | None = None):
    base = (ktree or Path(os.environ.get("KERNEL_TREE", ROOT / "work/linux-roundtrip"))) / FMAN
    pcd = (base / "fman_pcd.c").read_text()
    with tempfile.TemporaryDirectory() as d:
        Path(d, "kg.h").write_text(section((base / "fman_pcd_kg.c").read_text(), "KG"))
        Path(d, "pcd.h").write_text(section(pcd, "PCD"))
        Path(d, "t.c").write_text(HARNESS)
        subprocess.run(["gcc", "-Wall", "-Werror", "-o", f"{d}/t", f"{d}/t.c"], check=True)
        subprocess.run([f"{d}/t"], check=True)
    # A record on an O/H port must name its queue: the fallback is FQ 0x200.
    add = pcd.split("int fman_pcd_fe_flow_add(")[1].split("\n}\n")[0]
    guard = add.index("if (hw_port_id < 0x08 && !action->drop_action &&")
    assert guard < add.index("target_fqid = fman_pcd_resolve_miss_fqid(")
    # The Rx disengage path must not touch an O/H port.
    dis = pcd.split("static int __fman_pcd_fe_arm_disengage(")[1].split("\n}\n")[0]
    assert dis.index("if (port_id < 0x08)") < dis.index("fman_pcd_fe_disarm_preflight_locked")


if __name__ == "__main__":
    test_fe_oh_port(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print("PASS test_fe_oh_port")
