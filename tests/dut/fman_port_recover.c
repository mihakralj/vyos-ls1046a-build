// SPDX-License-Identifier: GPL-2.0
/*
 * Host fault-injection harness for the generated fman_pcd_port_recover()
 * (W4-2 / M3-3f). The body is extracted from a generated fman_pcd.c into
 * fman_port_recover_body.h and runs against a fake MURAM laid out like the
 * board (tnums 16, pool 0x54400, index 0x56500).
 */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;

#define __iomem
#define unlikely(x) (x)
#define READ_ONCE(x) (x)
#define IS_ERR_VALUE(x) ((unsigned long)(x) >= (unsigned long)-4095)
#define ALIGN(x, a) (((x) + ((a) - 1)) & ~((unsigned long)(a) - 1))
/* Format strings are type-checked against their arguments, never printed. */
#define pr_fmt_check(...) do { if (0) printf(__VA_ARGS__); } while (0)
#define pr_warn_ratelimited(...) do { warnings++; pr_fmt_check(__VA_ARGS__); } while (0)
#define pr_err(...) do { errors++; pr_fmt_check(__VA_ARGS__); } while (0)
#define pr_info(...) pr_fmt_check(__VA_ARGS__)
#define pr_warn(...) do { warnings++; pr_fmt_check(__VA_ARGS__); } while (0)
#define U32_MAX 0xffffffffU
#define EXPORT_SYMBOL_GPL(x)
#define MODULE_PARM_DESC(n, d)
static bool *opt_in;
#define module_param_named(name, var, type, perm)                          \
	static void __attribute__((constructor)) opt_in_ctor(void)         \
	{ opt_in = &(var); }

static unsigned int warnings __attribute__((unused));
static unsigned int errors __attribute__((unused));

#define FMAN_PP_FE_MGMT_IDX_OFF	0x54
#define FMAN_PP_FE_DEPL_CNT_OFF	0x58
#define FMAN_PCD_BMI_FIFO_UNITS	0x100
#define FMAN_PCD_FE_PARAMS_PAGE_SIZE 256

#define MURAM_SIZE	0x60000
#define POOL_LO		0x4ac00
#define PAGE_OFF	0x4b000
static u8 muram[MURAM_SIZE];
static u8 snapshot[MURAM_SIZE];

struct mutex { int held; };
/* Every other owner of a port's enable bit holds RTNL; it nests outside. */
static int rtnl;
static struct mutex *fe_lock_seen;
static void rtnl_lock(void)
{ assert(!rtnl && !(fe_lock_seen && fe_lock_seen->held)); rtnl = 1; }
static void rtnl_unlock(void) { assert(rtnl && !fe_lock_seen->held); rtnl = 0; }
static void mutex_lock(struct mutex *m)
{ assert(!m->held); fe_lock_seen = m; m->held = 1; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = 0; }

static void set_bit(unsigned int nr, unsigned long *map)
{ map[nr / 64] |= 1UL << (nr % 64); }
static bool test_bit(unsigned int nr, const unsigned long *map)
{ return map[nr / 64] & (1UL << (nr % 64)); }

struct muram_info { int unused; };
struct fman { struct muram_info muram; };
struct fman_port { int enabled; };
struct gen_pool { int unused; };
struct fman_pcd {
	struct fman *fman;
	struct gen_pool *muram_pool;
	struct mutex fe_lock;
	unsigned long fe_port_armed[1];
	unsigned long fe_port_faulted[1];
};
struct fman_pcd_fe_port {
	u8 port_id;
	unsigned long pool_raw_off;
	size_t pool_raw_size;
	unsigned long mgmt_off;
	size_t mgmt_size;
};

static struct fman the_fman;
static struct fman_port rx_port;
static struct gen_pool the_pool;
static struct fman_pcd the_pcd;
static struct fman_pcd_fe_port the_fp;
static bool fp_present = true, rx_present = true;
static u8 port_tnums = 16;
static int disable_rc, enable_calls, disable_calls, sync_rc, sync_calls;
/* FPM status (spec 4.1 A1-A4), read-only from the driver's side. */
static u32 fpm_extc, fpm_ps[50], fpm_ts[128];
static bool inv0_latched;
static int stall_after_sync = -1;	/* set FMFP_TSn.STL when the SYNC runs */
static bool ps_stall_after_sync;
static long corrupt_after_writes = -1;	/* inject a readback mismatch */
static long writes;

static struct fman *fman_pcd_get_fman(struct fman_pcd *pcd) { return pcd->fman; }
static struct muram_info *fman_get_muram(struct fman *f) { return f ? &f->muram : NULL; }
static struct fman_port *fman_port_lookup_rx(struct fman *f, u8 id)
{
	return rx_present && f == &the_fman ? &rx_port : NULL;
}
static u32 fman_port_get_params_page(struct fman_port *p) { return PAGE_OFF; }
static u8 fman_port_get_total_tnums(struct fman_port *p) { return port_tnums; }
static struct fman_pcd_fe_port *fman_pcd_fe_port_find(struct fman_pcd *pcd, u8 id)
{
	assert(pcd->fe_lock.held);
	return fp_present && id == the_fp.port_id ? &the_fp : NULL;
}
/* [hole_lo, hole_hi) is no longer covered by the gen_pool record. */
static unsigned long hole_lo, hole_hi;
static bool gen_pool_has_addr(struct gen_pool *pool, unsigned long start, size_t size)
{
	if (start < hole_hi && start + size > hole_lo)
		return false;
	return pool == &the_pool && start >= POOL_LO && start + size <= MURAM_SIZE;
}
static unsigned long fman_muram_offset_to_vbase(struct muram_info *m, unsigned long off)
{
	assert(off < MURAM_SIZE);
	return (unsigned long)(muram + off);
}
static bool inv0_faulted_called;
static bool fman_fpm_inv0_faulted(struct fman *f)
{
	inv0_faulted_called = true;
	return !f || inv0_latched;
}
static u32 fman_get_fpm_extc(struct fman *f) { return fpm_extc; }
static u32 fman_get_fpm_port_status(struct fman *f, u8 id)
{
	return id < 50 ? fpm_ps[id] : U32_MAX;
}
static u32 fman_get_fpm_task_status(struct fman *f, u8 tnum)
{
	return tnum < 128 ? fpm_ts[tnum] : U32_MAX;
}
static bool fman_port_rx_enabled(struct fman_port *p) { return p && p->enabled; }
static int fman_port_disable(struct fman_port *p)
{
	assert(rtnl);
	disable_calls++;
	p->enabled = 0;
	return disable_rc;
}
static int fman_port_enable(struct fman_port *p)
{
	assert(rtnl);
	enable_calls++;
	p->enabled = 1;
	return 0;
}
static int fman_pcd_fe_teardown_sync(struct fman_pcd *pcd)
{
	assert(pcd->fe_lock.held);
	assert(!rx_port.enabled);
	sync_calls++;
	if (stall_after_sync >= 0)
		fpm_ts[stall_after_sync] = 0x02000000U;
	if (ps_stall_after_sync)
		fpm_ps[0x11] = 0x80800000U;
	if (sync_rc == -ETIMEDOUT || sync_rc == -EBUSY)
		inv0_latched = true;	/* fman_fpm_extc_sync() latches both */
	return sync_rc;
}

static bool inject_mode;
static void note_write(volatile u8 *p)
{
	assert(inject_mode || (!rx_port.enabled && sync_calls));
	if (corrupt_after_writes >= 0 && writes++ == corrupt_after_writes)
		*p ^= 0x5a;
}
static void iowrite8(u8 v, volatile void *p)
{ *(volatile u8 *)p = v; note_write(p); }
static u8 ioread8(const volatile void *p) { return *(const volatile u8 *)p; }
static void iowrite32be(u32 v, volatile void *p)
{
	volatile u8 *b = p;

	b[0] = v >> 24; b[1] = v >> 16; b[2] = v >> 8; b[3] = v;
	note_write(b + 3);
}
static u32 ioread32be(const volatile void *p)
{
	const volatile u8 *b = p;

	return (u32)b[0] << 24 | (u32)b[1] << 16 | (u32)b[2] << 8 | b[3];
}
static void memset_io(volatile void *p, int c, size_t n)
{
	memset((void *)p, c, n);
	note_write(p);
}

#include "fman_port_recover_body.h"

#define PORT	0x11
#define TNUMS	16
#define POOL	0x54400UL
#define MGMT	0x56500UL

static void put_be32(unsigned long off, u32 v)
{
	muram[off] = v >> 24; muram[off + 1] = v >> 16;
	muram[off + 2] = v >> 8; muram[off + 3] = v;
}

/* State as fman_pcd_fe_port_set() leaves it, then wedged by FE traffic. */
static void setup(void)
{
	memset(muram, 0xee, sizeof(muram));
	memset(&the_pcd, 0, sizeof(the_pcd));
	the_pcd.fman = &the_fman;
	the_pcd.muram_pool = &the_pool;
	set_bit(PORT, the_pcd.fe_port_armed);
	the_fp = (struct fman_pcd_fe_port) {
		.port_id = PORT,
		.pool_raw_off = POOL - 0x80,
		.pool_raw_size = TNUMS * 512 + 0x100,
		.mgmt_off = MGMT,
		.mgmt_size = 5 + TNUMS,
	};
	fp_present = rx_present = true;
	port_tnums = TNUMS;
	rx_port.enabled = 1;
	disable_rc = sync_rc = 0;
	enable_calls = disable_calls = sync_calls = 0;
	corrupt_after_writes = -1;
	writes = 0;
	hole_lo = hole_hi = 0;
	fpm_extc = 0;
	memset(fpm_ps, 0, sizeof(fpm_ps));
	fpm_ps[PORT] = 0x80000000U;	/* FMan_v3 reset value: CPA only */
	memset(fpm_ts, 0, sizeof(fpm_ts));
	fpm_ts[4] = 0x81000000U;	/* parked FM_CTL task, never STL */
	fpm_ts[9] = 0x00880003U;	/* a healthy in-flight task */
	inv0_latched = false;
	inv0_faulted_called = false;
	stall_after_sync = -1;
	ps_stall_after_sync = false;
	inject_mode = false;
	put_be32(MGMT, POOL);			/* cursor exhausted (count = 0) */
	muram[MGMT + 4 + TNUMS] = 0xff;
	put_be32(PAGE_OFF + FMAN_PP_FE_MGMT_IDX_OFF, MGMT);
	put_be32(PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF, 7);
	memcpy(snapshot, muram, sizeof(muram));
	*opt_in = true;
}

static void expect_untouched(void)
{
	assert(!memcmp(snapshot, muram, sizeof(muram)));
	assert(!test_bit(PORT, the_pcd.fe_port_faulted));
}

static void expect_refused(int want, bool port_stopped)
{
	int rc = fman_pcd_port_recover(&the_pcd, PORT);

	if (rc != want) {
		fprintf(stderr, "FAIL: expected %d, got %d\n", want, rc);
		exit(1);
	}
	expect_untouched();
	assert(!the_pcd.fe_lock.held);
	/* A refused recovery leaves the RX port as it found it. */
	assert(rx_port.enabled);
	assert(port_stopped ? disable_calls == 1 && enable_calls == 1 :
			      !disable_calls && !enable_calls);
}

static void check_recovered_layout(void)
{
	unsigned long off;
	unsigned int i;

	for (off = 0; off < MURAM_SIZE; off++) {
		bool pool = off >= POOL && off < POOL + TNUMS * 512;
		bool mgmt = off >= MGMT && off < MGMT + 5 + TNUMS;
		bool depl = off >= PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF &&
			    off < PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF + 4;

		if (pool)
			assert(muram[off] == 0);
		else if (!mgmt && !depl && muram[off] != snapshot[off]) {
			fprintf(stderr, "FAIL: wrote outside the owned workspace at 0x%lx\n", off);
			exit(1);
		}
	}
	assert(ioread32be(muram + MGMT) == (0x04000000U | POOL));
	for (i = 0; i < TNUMS; i++)
		assert(muram[MGMT + 4 + i] == i);
	assert(muram[MGMT + 4 + TNUMS] == 0xff);
	assert(ioread32be(muram + PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF) == 0);
	assert(ioread32be(muram + PAGE_OFF + FMAN_PP_FE_MGMT_IDX_OFF) == MGMT);
}

static void expect_rc(int want, int rc)
{
	if (rc != want) {
		fprintf(stderr, "FAIL: expected %d, got %d\n", want, rc);
		exit(1);
	}
}

/* Refusals before the port is touched (ownership, applicability). */
static void refuse_early(int want)
{
	memcpy(snapshot, muram, sizeof(muram));
	expect_refused(want, false);
	assert(!sync_calls);
}

int main(void)
{
	if (!opt_in) {
		fprintf(stderr, "FAIL: no opt-in fman_pcd fe_port_recover parameter; recovery is permanently refused\n");
		return 1;
	}

	/* T1: default off, the F-291 cold-boot refusal, no hardware access. */
	setup();
	*opt_in = false;
	expect_refused(-EOPNOTSUPP, false);
	assert(!inv0_faulted_called);
	setup();
	*opt_in = false;
	expect_rc(-EOPNOTSUPP, fman_pcd_port_recover_inject(&the_pcd, PORT));
	expect_untouched();
	setup();
	assert(fman_pcd_port_recover(&the_pcd, 0x07) == -EINVAL);
	assert(fman_pcd_port_recover(NULL, PORT) == -EINVAL);
	expect_untouched();

	/* Ownership 3.2(1)/(2): armed, a recorded workspace and RX port. */
	setup();
	the_pcd.fe_port_armed[0] = 0;
	refuse_early(-EINVAL);
	setup();
	fp_present = false;
	refuse_early(-EINVAL);
	setup();
	rx_present = false;
	refuse_early(-ENODEV);

	/* T10: a faulted port stays down until a cold boot. */
	setup();
	set_bit(PORT, the_pcd.fe_port_faulted);
	memcpy(snapshot, muram, sizeof(muram));
	expect_rc(-EINVAL, fman_pcd_port_recover(&the_pcd, PORT));
	assert(!memcmp(snapshot, muram, sizeof(muram)) && !disable_calls);

	/* T2: the published +0x54 must be this port's owned index. */
	setup();
	put_be32(PAGE_OFF + FMAN_PP_FE_MGMT_IDX_OFF, MGMT + 0x40);
	refuse_early(-ESTALE);
	setup();
	put_be32(PAGE_OFF + FMAN_PP_FE_MGMT_IDX_OFF, 0);
	refuse_early(-ESTALE);

	/*
	 * T3/T11: a pool offset derived as idx - tnums*512 is 0x54500 on the
	 * board layout (0163). Index bytes 1-3 must name the owned, aligned
	 * pool, and the pool must stay inside the raw allocation.
	 */
	setup();
	put_be32(MGMT, 0x04000000U | ((MGMT - TNUMS * 512) & ~0xffUL));
	refuse_early(-ESTALE);
	setup();
	put_be32(MGMT, 0x04000000U | (POOL + 0x10));
	refuse_early(-ESTALE);
	setup();
	put_be32(MGMT, 0x04000000U);
	refuse_early(-ESTALE);

	/* T5: the gen_pool record must still cover both owned allocations. */
	setup();
	hole_lo = POOL + 0x1000;
	hole_hi = hole_lo + 1;
	refuse_early(-EINVAL);
	setup();
	hole_lo = MGMT + 4;
	hole_hi = hole_lo + 1;
	refuse_early(-EINVAL);
	setup();
	hole_lo = PAGE_OFF + 0x10;
	hole_hi = hole_lo + 1;
	refuse_early(-EINVAL);
	setup();
	the_fp.pool_raw_off = POOL_LO - 0x100;
	refuse_early(-EINVAL);

	/* T4: tnums and sizes must agree with the allocation record. */
	setup();
	port_tnums = TNUMS + 1;
	refuse_early(-EINVAL);
	setup();
	the_fp.pool_raw_size -= 0x100;
	refuse_early(-EINVAL);
	setup();
	the_fp.mgmt_size += 1;
	refuse_early(-EINVAL);

	/* T6: the FMan-wide wedge class refuses before the port is stopped. */
	setup();
	fpm_extc = 0x80000000U;
	refuse_early(-EHOSTDOWN);
	setup();
	inv0_latched = true;
	refuse_early(-EHOSTDOWN);
	setup();
	fpm_ps[PORT] = 0x80800000U;
	refuse_early(-EHOSTDOWN);
	for (int n = 0; n < 128; n += 127) {
		setup();
		fpm_ts[n] = 0x00990004U | 0x02000000U;
		refuse_early(-EHOSTDOWN);
	}
	/* An unreadable status (out-of-range port) is treated as stalled. */
	setup();
	fpm_ps[PORT] = U32_MAX;
	refuse_early(-EHOSTDOWN);

	/* A5: no depletion counted, nothing to recover. */
	setup();
	put_be32(PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF, 0);
	refuse_early(-ENODATA);

	/* A port that is already stopped is left stopped and untouched. */
	setup();
	rx_port.enabled = 0;
	memcpy(snapshot, muram, sizeof(muram));
	expect_rc(-ENETDOWN, fman_pcd_port_recover(&the_pcd, PORT));
	expect_untouched();
	assert(!rx_port.enabled && !disable_calls && !enable_calls);

	/* T7: F-274, a busy BMI stop leaves a task in flight; no MURAM write. */
	setup();
	disable_rc = -EBUSY;
	expect_refused(-EBUSY, true);
	assert(!sync_calls);

	/* T8: the INV0+HC barrier must complete before the workspace is reused. */
	setup();
	sync_rc = -ETIMEDOUT;
	expect_refused(-ETIMEDOUT, true);
	assert(inv0_latched);
	setup();
	sync_rc = -EBUSY;
	expect_refused(-EBUSY, true);
	assert(inv0_latched);
	setup();
	sync_rc = -ESHUTDOWN;
	expect_refused(-ESHUTDOWN, true);

	/* A task or the port that stalled behind the barrier refuses too. */
	setup();
	stall_after_sync = 33;
	expect_refused(-EHOSTDOWN, true);
	assert(sync_calls == 1);
	setup();
	ps_stall_after_sync = true;
	expect_refused(-EHOSTDOWN, true);

	/* T9: every written byte is read back (pool, index, +0x58). */
	for (long n = 0; n < 5 + TNUMS; n++) {
		setup();
		corrupt_after_writes = n;
		expect_rc(-EIO, fman_pcd_port_recover(&the_pcd, PORT));
		assert(test_bit(PORT, the_pcd.fe_port_faulted));
		assert(!rx_port.enabled && disable_calls == 1 && !enable_calls);
		assert(!the_pcd.fe_lock.held);
	}

	/* T11: success rewrites exactly the owned pool, index and +0x58. */
	setup();
	expect_rc(0, fman_pcd_port_recover(&the_pcd, PORT));
	check_recovered_layout();
	assert(rx_port.enabled && disable_calls == 1 && enable_calls == 1);
	assert(sync_calls == 1 && !test_bit(PORT, the_pcd.fe_port_faulted));
	assert(!the_pcd.fe_lock.held);
	/* A second call finds nothing depleted. */
	expect_rc(-ENODATA, fman_pcd_port_recover(&the_pcd, PORT));

	/* D3: lab depletion injection writes only +0x58 of an owned port. */
	setup();
	put_be32(PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF, 0);
	memcpy(snapshot, muram, sizeof(muram));
	inject_mode = true;
	expect_rc(0, fman_pcd_port_recover_inject(&the_pcd, PORT));
	assert(ioread32be(muram + PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF) == 1);
	put_be32(PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF, 0);
	expect_untouched();
	assert(!disable_calls && !enable_calls && !sync_calls);
	assert(!the_pcd.fe_lock.held);
	setup();
	inject_mode = true;
	put_be32(PAGE_OFF + FMAN_PP_FE_MGMT_IDX_OFF, MGMT + 0x40);
	put_be32(PAGE_OFF + FMAN_PP_FE_DEPL_CNT_OFF, 0);
	memcpy(snapshot, muram, sizeof(muram));
	expect_rc(-ESTALE, fman_pcd_port_recover_inject(&the_pcd, PORT));
	expect_untouched();
	setup();
	inject_mode = true;
	memcpy(snapshot, muram, sizeof(muram));
	expect_rc(-EEXIST, fman_pcd_port_recover_inject(&the_pcd, PORT));
	expect_untouched();

	assert(!rtnl);
	puts("fman_port_recover: OK");
	return 0;
}
