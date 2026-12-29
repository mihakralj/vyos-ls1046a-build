/* Host ASan/UBSan behavioral model for F-332 (4-core HW RSS on ehash MISS + F-266 TCP punt). */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define __iomem
#define FM_KG_MAX_NUM_OF_SCHEMES 32
#define BIT(n) (1UL << (n))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define DIV_ROUND_UP(n, d) (((n) + (d) - 1U) / (d))
#define EXPORT_SYMBOL_GPL(x)
#define pr_info(...) ((void)0)
#define pr_warn(...) ((void)0)
#define pr_warn_ratelimited(...) ((void)0)
#define pr_err(...) ((void)0)
#define dev_info(d, ...) ((void)(d))
#define dev_warn(d, ...) ((void)(d))
#define dev_err(d, ...) ((void)(d))

static inline bool is_power_of_2(unsigned long n)
{
	return n != 0 && ((n & (n - 1)) == 0);
}

#define PORT 0x10U
#define NODE 0x57100U
#define FQID 0x200U

#define FMAN_PCD_PUNT_TCP_CTL 0x1U
#define FMAN_PCD_PUNT_TTL     0x2U
#define FMAN_PCD_PUNT_ALL     (FMAN_PCD_PUNT_TCP_CTL | FMAN_PCD_PUNT_TTL)
#define FMAN_PCD_PUNT_OFF     0x040U
#define FMAN_PCD_PUNT_PORTS   16
#define FMAN_PCD_PUNT_NHXS    3
#define FMAN_PCD_G4_PRS_BASE  0x100U
#define FMAN_PCD_G4_PRS_END   0x800U
#define FMAN_PCD_G4_PRS_GRANULE 16U
#define FMAN_PCD_PUNT_TCP_RSS_WORDS 10U
#define FMAN_PCD_PUNT_TCP_RSS_SLOTS 3U

struct mutex { bool held; };
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held = true; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = false; }

struct list_head { bool empty; };
static bool list_empty(const struct list_head *h) { return h->empty; }

struct keygen_scheme {
	bool used;
	u8 hw_port_id;
	u32 base_fqid;
	bool use_hashing;
	u32 hash_fqid_count;
	u8 hashShift;
	bool symmetric_hash;
	u32 match_vector;
	u32 ekfc;
	u8 next_engine;
	u32 cc_base_offset;
	u32 cc_bits_sel;
	bool ekfc_only;
	bool gec_dual_lane;
	bool gec_keep_ekfc;
	bool custom_gec;
	u32 gec[8];
	bool miss_rss;
};

struct fman_keygen {
	struct keygen_scheme schemes[FM_KG_MAX_NUM_OF_SCHEMES];
};
struct fman_port { int dev_id; };
struct muram_info { u32 words[8]; };
#ifdef FMAN_F352
struct fman_pcd_fe_port { u32 scaffold_gro; u8 miss_plcr_profile_id; };
struct fman_pcd_plcr_hw_profile { u32 next_nia; };
#endif
struct fman {
	int dev;
	void *hwp_regs;
	struct fman_keygen *keygen;
	struct fman_port *port;
	struct fman_pcd *pcd;
};
struct fman_pcd {
	struct fman *fman;
	struct mutex lock;
	unsigned long fe_port_armed[1];
	struct list_head fe_ehash_tables;
	unsigned long fe_int_buf_off;
#ifdef FMAN_F352
	struct fman_pcd_fe_port fp;
	struct mutex fe_lock;
#endif
};

static inline bool test_bit(unsigned int bit, const unsigned long *map)
{
	return (map[0] & (1UL << bit)) != 0;
}
static inline void set_bit(unsigned int bit, unsigned long *map)
{
	map[0] |= (1UL << bit);
}
static inline void clear_bit(unsigned int bit, unsigned long *map)
{
	map[0] &= ~(1UL << bit);
}

/* Modelled HW state */
static struct muram_info model_muram;
static u32 rccb;
static bool cc_en;
static bool hw_accc[FM_KG_MAX_NUM_OF_SCHEMES];
static bool hw_bound[FM_KG_MAX_NUM_OF_SCHEMES];
static bool hw_cleared[FM_KG_MAX_NUM_OF_SCHEMES];
static int steps, rss_setup_step, rss_bind_step, node_step, rccb_step, accc_step;
static int detach_step, sync_step, rccb_clear_step, rss_unbind_step, rss_clear_step;
static int fail_verified_setup, fail_clear, fail_bind, fail_unbind, fail_cc, fail_accc;
static int fail_node_rb, fail_sync;
static int udelay_calls;
static u32 muram_write_order[4];
static int muram_write_cnt;

#ifdef FMAN_F352
static u8 plcr_rss_sid;
static int fail_plcr_alloc, fail_plcr_commit, fail_drain, fail_plcr_destroy, plcr_retire_step;
static int verify_step, drain_step;
#endif
static struct fman_keygen *model_kg;
static struct fman_pcd *model_pcd;

static void check_invariants(void)
{
	if (!model_kg)
		return;
	for (int i = 0; i < FM_KG_MAX_NUM_OF_SCHEMES; i++) {
		if (model_kg->schemes[i].hw_port_id == PORT && hw_accc[i]) {
			assert(rccb != 0 && "AC_CC live with RCCB 0");
			if ((model_muram.words[0] >> 30) == 1U) {
				u8 sid = model_muram.words[3] & 0x1FU;
#ifdef FMAN_F352
				if ((model_muram.words[3] & 0x007c0000U) == 0x004c0000U) {
					assert(model_pcd->fp.miss_plcr_profile_id ==
					       (u8)model_muram.words[3]);
					sid = plcr_rss_sid;
				}
#endif
				assert(hw_bound[sid] && !hw_cleared[sid] &&
				       "AC_CC live while miss_rss scheme unbound/cleared");
			}
		}
	}
}

static struct fman *fman_pcd_get_fman(struct fman_pcd *pcd) { return pcd->fman; }
static struct mutex *fman_pcd_get_lock(struct fman_pcd *pcd) { return &pcd->lock; }
static struct fman_pcd *fman_get_pcd(struct fman *fm) { return fm->pcd; }
static struct muram_info *fman_get_muram(struct fman *fm) { (void)fm; return &model_muram; }
static void *fman_muram_offset_to_vbase(struct muram_info *m, u32 off)
{
	assert(off == NODE);
	return m->words;
}
static struct fman_port *fman_port_lookup_rx(struct fman *fm, u8 id)
{
	return id == PORT ? fm->port : NULL;
}
static bool fman_pcd_fe_port_ekfc_only(struct fman_pcd *pcd, u8 port) { return false; }
static bool fman_pcd_port_wants_v6(struct fman_pcd *pcd, u8 port) { return false; }
static int fman_port_disable(struct fman_port *port) { return 0; }
static int fman_port_enable(struct fman_port *port) { return 0; }
static int keygen_cls_plan0_passall(struct fman_keygen *kg, u8 port) { return 0; }
static int fman_port_set_lcv_split(struct fman_port *port, u32 a, u32 b, u32 c) { return 0; }
static int fman_port_clear_lcv_split(struct fman_port *port) { return 0; }
static void fman_pcd_fe_v6node_set_miss_nia(struct fman_pcd *pcd, u32 node, u32 nia) {}
static void fman_port_clear_kg_direct_scheme(struct fman_port *port) {}
#ifdef FMAN_F352
static int fman_port_verify_fe_detached(struct fman_port *port)
{
	verify_step = ++steps;
	return 0;
}
#else
static int fman_port_verify_fe_detached(struct fman_port *port) { return 0; }
#endif
static void udelay(unsigned long us) { (void)us; udelay_calls++; }
static void iowrite32be(u32 val, void *addr)
{
	u32 *p = (u32 *)addr;
	unsigned int idx = (unsigned int)(p - model_muram.words);
	assert(idx < 4);
	if (muram_write_cnt < 4)
		muram_write_order[muram_write_cnt++] = idx;
	*p = val;
	if (idx == 0)
		node_step = ++steps;
}

static u32 ioread32be(const void *addr)
{
	const u32 *p = (const u32 *)addr;
	unsigned int idx = (unsigned int)(p - model_muram.words);
	assert(idx < 4);
	if (fail_node_rb && idx == 3)
		return *p ^ 1U;
	return *p;
}

static void fman_pcd_fe_node_set_miss_nia(struct fman_pcd *pcd, u32 node, u32 nia)
{
	(void)pcd;
	assert(node == NODE);
	model_muram.words[3] = nia;
	node_step = ++steps;
}

static int keygen_scheme_setup(struct fman_keygen *kg, u8 id, bool enable)
{
	assert(!(enable && kg->schemes[id].used));
	if (fail_accc && kg->schemes[id].next_engine == 3) {
		hw_accc[id] = true;
		check_invariants();
		return -ETIMEDOUT;
	}
	if (kg->schemes[id].next_engine == 3 && enable)
		accc_step = ++steps;
	if (kg->schemes[id].next_engine == 0 && enable && !kg->schemes[id].miss_rss)
		detach_step = ++steps;
	hw_accc[id] = enable && kg->schemes[id].next_engine == 3;
	kg->schemes[id].used = enable;
	hw_cleared[id] = !enable;
	check_invariants();
	return 0;
}

static int keygen_scheme_setup_verified(struct fman_keygen *kg, u8 id)
{
	rss_setup_step = ++steps;
	if (fail_verified_setup)
		return -EIO;
	kg->schemes[id].used = true;
	hw_cleared[id] = false;
	return 0;
}

static int keygen_scheme_clear(struct fman_keygen *kg, u8 id)
{
	/* Never clear while still bound in SPB! */
	assert(!hw_bound[id] && "keygen_scheme_clear called while still bound");
	rss_clear_step = ++steps;
	if (fail_clear)
		return -EIO;
	memset(&kg->schemes[id], 0, sizeof(kg->schemes[id]));
	hw_cleared[id] = true;
	check_invariants();
	return 0;
}

static int keygen_bind_port_to_schemes(struct fman_keygen *kg, u8 id, bool bind)
{
	(void)kg;
	if (bind) {
		rss_bind_step = ++steps;
		if (fail_bind)
			return -EIO;
		hw_bound[id] = true;
	} else {
		rss_unbind_step = ++steps;
		if (fail_unbind)
			return -EIO;
		hw_bound[id] = false;
	}
	check_invariants();
	return 0;
}

static int fman_port_set_cc_base(struct fman_port *port, u32 base)
{
	(void)port;
	/* F-329 lock order: pcd->lock MUST NOT be held here! */
	assert(model_pcd && !model_pcd->lock.held);
	rccb = base;
	if (base) {
		rccb_step = ++steps;
		if (fail_cc) {
			check_invariants();
			return -ETIMEDOUT;
		}
		cc_en = true;
	} else {
		rccb_clear_step = ++steps;
		cc_en = false;
	}
	check_invariants();
	return 0;
}

static struct fman_pcd pcd;

static int fman_fpm_extc_sync(struct fman *fm, u32 *extc, unsigned int *polls)
{
	(void)fm;
	assert(!pcd.lock.held);
	sync_step = ++steps;
	*extc = 0;
	*polls = 1;
	if (fail_sync)
		return -ETIMEDOUT;
	return 0;
}

/* Forward decl for f332_kg_body.h */
static int fman_pcd_fe_node_set_miss_kg(struct fman_pcd *pcd, u32 node_off, u8 rss_sid);
#ifdef FMAN_F352
int fman_pcd_fe_prepare_punt(struct fman_pcd *pcd, u8 port, u32 node, u8 sid,
			    const struct fman_pcd_plcr_hw_profile *punt, bool *unowned);
int fman_pcd_fe_retire_punt(struct fman_pcd *pcd, u8 port);
#endif

#include "f332_kg_body.h"

#ifdef FMAN_F352
static struct fman_pcd_fe_port *fman_pcd_fe_port_find(struct fman_pcd *pcd, u8 port)
{
	return port == PORT ? &pcd->fp : NULL;
}

#define lockdep_assert_held(m) assert((m)->held)

static int fman_pcd_plcr_alloc_punt(struct fman_pcd *pcd, u8 port,
				   const struct fman_pcd_plcr_hw_profile *hw, u8 *id)
{
	assert(port == PORT && !rccb && !rccb_step && rss_bind_step);
	plcr_rss_sid = hw->next_nia & 0x1fU;
	assert(hw->next_nia == (0x00480100U | plcr_rss_sid));
	assert(hw_bound[plcr_rss_sid]);
	if (fail_plcr_alloc)
		return fail_plcr_alloc;
	*id = 240;
	return fail_plcr_commit ? -EUCLEAN : 0;
}

/* The drain is a second SYNC, issued only once the port is proven detached. */
static int fman_pcd_fe_teardown_sync(struct fman_pcd *pcd)
{
	assert(!rccb && !pcd->lock.held && hw_bound[plcr_rss_sid]);
	assert(detach_step < sync_step && sync_step < rccb_clear_step &&
	       rccb_clear_step < verify_step);
	drain_step = ++steps;
	return fail_drain ? -ETIMEDOUT : 0;
}

static int fman_pcd_plcr_destroy_punt(struct fman_pcd *pcd, u8 port, u8 id)
{
	assert(port == PORT && id == pcd->fp.miss_plcr_profile_id);
	assert(!fail_drain && drain_step && hw_bound[plcr_rss_sid]);
	plcr_retire_step = ++steps;
	return fail_plcr_destroy ? -EIO : 0;
}

#define fman_pcd_kg_port_arm_fe(...) fman_pcd_kg_port_arm_fe(__VA_ARGS__, NULL)
#endif

/* F-266 + F-323 parser arena stubs for f332_pcd_body.h */
static const u32 fman_pcd_punt_code[34] = { 0x0000b78a };
static const struct {
	u32 feature;
	u8 hxs;
	u16 label;
} fman_pcd_punt_hxs[FMAN_PCD_PUNT_NHXS] = {
	{ FMAN_PCD_PUNT_TCP_CTL, 10, 0x020 },
	{ FMAN_PCD_PUNT_TTL, 5, 0x033 },
	{ FMAN_PCD_PUNT_TTL, 6, 0x04b },
};

struct fman_pcd_punt_port {
	struct fman_port *port;
	u8 hw_port_id;
	u8 attached;
	u32 saved_ssa[FMAN_PCD_PUNT_NHXS];
	bool tcp_rss_active;
	u8 tcp_rss_sid;
	u16 tcp_prs_off;
	u32 tcp_prev_code[FMAN_PCD_PUNT_TCP_RSS_WORDS];
};

static struct mutex fman_pcd_punt_lock;
static struct fman *fman_pcd_punt_fm;
static unsigned int fman_pcd_punt_users;
static bool fman_pcd_punt_loaded;
static u32 fman_pcd_punt_prev[ARRAY_SIZE(fman_pcd_punt_code)];
static struct fman_pcd_punt_port fman_pcd_punt_ports[FMAN_PCD_PUNT_PORTS];

static u32 prs_ram[0x800 / 4];
static u32 attached_label[16];
static bool attached_hxs[16];
static int prs_slots_allocated;
static int fail_prs_write_call, fail_prs_write_err, prs_write_calls;
static int fail_sp_attach, fail_sp_disarm, fail_prs_alloc_nospc;

static bool fman_pcd_g4_hxs_busy_locked(u8 hw_port_id, u8 hxs_slot) { return false; }
static int fman_pcd_g4_prs_alloc_locked(unsigned int nslots, u16 *off_out)
{
	assert(nslots == FMAN_PCD_PUNT_TCP_RSS_SLOTS);
	if (fail_prs_alloc_nospc)
		return -ENOSPC;
	prs_slots_allocated += (int)nslots;
	*off_out = 0x100U;
	return 0;
}
static void fman_pcd_g4_prs_free_locked(u16 off, unsigned int nslots)
{
	assert(off == 0x100U && nslots == FMAN_PCD_PUNT_TCP_RSS_SLOTS);
	prs_slots_allocated -= (int)nslots;
	assert(prs_slots_allocated >= 0);
}
static int fman_pcd_prs_write(struct fman *fm, unsigned int off,
			      const u32 *code, u32 *prev, unsigned int n)
{
	(void)fm;
	prs_write_calls++;
	if (fail_prs_write_call && prs_write_calls == fail_prs_write_call)
		return fail_prs_write_err ? fail_prs_write_err : -EIO;
	assert((off & 3U) == 0 && off + n * 4U <= sizeof(prs_ram));
	for (unsigned int i = 0; i < n; i++) {
		if (prev)
			prev[i] = prs_ram[off / 4U + i];
		prs_ram[off / 4U + i] = code[i];
	}
	return 0;
}
static bool fman_pcd_punt_resident(struct fman *fm) { (void)fm; return true; }
static void fman_pcd_punt_unload(struct fman *fm)
{
	(void)fm;
	fman_pcd_punt_loaded = false;
	fman_pcd_punt_fm = NULL;
}
static int fman_port_sp_attach(struct fman_port *port, u32 hxs, u32 label, u32 *saved)
{
	(void)port;
	if (fail_sp_attach)
		return -EIO;
	*saved = 0x80000000U;
	attached_hxs[hxs] = true;
	attached_label[hxs] = label;
	return 0;
}
static int fman_port_sp_disarm(struct fman_port *port, u32 hxs, u32 saved)
{
	(void)port; (void)saved;
	if (fail_sp_disarm)
		return -EIO;
	attached_hxs[hxs] = false;
	attached_label[hxs] = 0;
	return 0;
}

#include "f332_pcd_body.h"

static struct fman_keygen kg;
static struct fman_port rxport;
static struct fman fm;
static void reset_all(void)
{
	memset(&kg, 0, sizeof(kg));
	memset(&model_muram, 0, sizeof(model_muram));
	memset(hw_accc, 0, sizeof(hw_accc));
	memset(hw_bound, 0, sizeof(hw_bound));
	memset(hw_cleared, 0, sizeof(hw_cleared));
	memset(prs_ram, 0, sizeof(prs_ram));
	memset(attached_hxs, 0, sizeof(attached_hxs));
	memset(attached_label, 0, sizeof(attached_label));
	memset(fman_pcd_punt_ports, 0, sizeof(fman_pcd_punt_ports));
	fman_pcd_punt_lock.held = false;
	fman_pcd_punt_fm = NULL;
	fman_pcd_punt_users = 0;
	fman_pcd_punt_loaded = false;
	prs_slots_allocated = 0;
	prs_write_calls = fail_prs_write_call = fail_prs_write_err = 0;
	fail_sp_attach = fail_sp_disarm = fail_prs_alloc_nospc = 0;

	kg.schemes[3] = (struct keygen_scheme) {
		.used = true,
		.hw_port_id = PORT,
		.base_fqid = FQID,
		.use_hashing = true,
		.hash_fqid_count = 128,
		.hashShift = 0,
		.symmetric_hash = false,
		.next_engine = 0,
	};
	hw_bound[3] = true;
	/* Initial row-0 node as written by scaffold (miss_action = ENQUE = 2U << 30) */
	model_muram.words[0] = (2U << 30) | (50U << 24) | (4U << 20);
	model_muram.words[1] = 0x12340000U;
	model_muram.words[2] = 0x0400080fU;
	model_muram.words[3] = 0;

	pcd = (struct fman_pcd) {
		.fman = &fm,
		.fe_ehash_tables = { .empty = false },
		.fe_int_buf_off = 0x40000U,
	};
	fm = (struct fman) {
		.hwp_regs = prs_ram,
		.keygen = &kg,
		.port = &rxport,
		.pcd = &pcd,
	};
	model_kg = &kg;
	model_pcd = &pcd;
	rccb = 0;
	cc_en = false;
	steps = rss_setup_step = rss_bind_step = node_step = rccb_step = accc_step = 0;
	detach_step = sync_step = rccb_clear_step = rss_unbind_step = rss_clear_step = 0;
	fail_verified_setup = fail_clear = fail_bind = fail_unbind = fail_cc = fail_accc = 0;
	fail_node_rb = fail_sync = udelay_calls = muram_write_cnt = 0;
#ifdef FMAN_F352
	pcd.fe_lock.held = true;
	pcd.fp.scaffold_gro = NODE;
	plcr_rss_sid = 0;
	fail_plcr_alloc = fail_plcr_commit = fail_drain = fail_plcr_destroy = plcr_retire_step = 0;
	verify_step = drain_step = 0;
#endif
}

#ifdef FMAN_F352
static void check_punt_lifecycle(void)
{
	const struct fman_pcd_plcr_hw_profile requested = {0};
	bool started;
	u8 saved;

	reset_all();
	kg.schemes[3].use_hashing = false;
	assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == -EOPNOTSUPP);
	assert(!started && !pcd.fp.miss_plcr_profile_id && !rccb_step);

	reset_all();
	fail_plcr_alloc = -ENOSPC;
	assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == -ENOSPC);
	assert(!started && !pcd.fp.miss_plcr_profile_id && !rccb_step);
	assert(rss_unbind_step && rss_unbind_step < sync_step && sync_step < rss_clear_step &&
	       !kg.schemes[plcr_rss_sid].used);
	fail_plcr_alloc = 0;
	assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == 0);

	reset_all();
	fail_plcr_alloc = -ERANGE;
	fail_unbind = 1;
	assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == -EIO);
	assert(started && hw_bound[plcr_rss_sid] && !rss_clear_step && !rccb_step);

	/* A rollback SYNC failure keeps the scheme owned and the lock released. */
	reset_all();
	fail_plcr_alloc = -ENOSPC;
	fail_sync = 1;
	assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == -ETIMEDOUT);
	assert(started && !pcd.lock.held && !rss_clear_step && !rccb_step);
	assert(kg.schemes[plcr_rss_sid].used && kg.schemes[plcr_rss_sid].miss_rss);

	reset_all();
	assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == 0);
	assert(started && model_muram.words[3] == (FE_MISS_PLCR_NIA | 240U));
	assert(rss_bind_step < node_step && node_step < rccb_step);
	assert(fman_pcd_kg_port_disarm_fe(&pcd, PORT, 0) == 0);
	assert(verify_step < drain_step && drain_step < plcr_retire_step &&
	       plcr_retire_step < rss_unbind_step);
	assert(!pcd.fp.miss_plcr_profile_id && hw_cleared[plcr_rss_sid]);

	reset_all();
	fail_plcr_commit = 1;
	assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == -EUCLEAN);
	assert(!rccb_step && !node_step && pcd.fp.miss_plcr_profile_id && hw_bound[plcr_rss_sid]);

	reset_all();
	fail_cc = 1;
	assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == -ETIMEDOUT);
	assert(rccb == NODE && pcd.fp.miss_plcr_profile_id && hw_bound[plcr_rss_sid]);

	for (int failure = 0; failure < 2; failure++) {
		reset_all();
		assert((fman_pcd_kg_port_arm_fe)(&pcd, PORT, NODE, &saved, 1, &started, &requested) == 0);
		fail_drain = failure == 0;
		fail_plcr_destroy = failure == 1;
		assert(fman_pcd_kg_port_disarm_fe(&pcd, PORT, 0) == (fail_drain ? -ETIMEDOUT : -EIO));
		assert(pcd.fp.miss_plcr_profile_id && hw_bound[plcr_rss_sid] && !rss_unbind_step);
		assert(!fail_drain || !plcr_retire_step);
	}
}
#endif

int main(void)
{
	bool started;
	u8 saved, sid;

#ifdef FMAN_F352
	check_punt_lifecycle();
#endif
	/* 1. Happy path: arm + verify node + verify ordering + TCP RSS punt + disarm */
	reset_all();
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == 0);
	assert(started && !pcd.lock.held);
	assert(fman_pcd_kg_port_get_miss_rss_scheme(&pcd, PORT, &sid) == 0 && sid == 31);
	assert(kg.schemes[31].used && kg.schemes[31].miss_rss && kg.schemes[31].hw_port_id == PORT);
	assert(kg.schemes[31].next_engine == 0 && kg.schemes[31].use_hashing &&
	       kg.schemes[31].hash_fqid_count == 128 && kg.schemes[31].base_fqid == FQID &&
	       kg.schemes[31].ekfc == 0 && kg.schemes[31].match_vector == 0);
	assert(hw_bound[31] && !hw_cleared[31]);
	/* Node w0[31:30] = 0b01 (NIA), w3 = 0x00480100 | 31, written w3 before w0 */
	assert((model_muram.words[0] >> 30) == 1U);
	assert(model_muram.words[3] == (0x00480100U | 31U));
	assert(muram_write_cnt == 2 && muram_write_order[0] == 3 && muram_write_order[1] == 0);
	/* Ordering: rss_setup < rss_bind < node < rccb < accc */
	assert(rss_setup_step < rss_bind_step && rss_bind_step < node_step &&
	       node_step < rccb_step && rccb_step < accc_step);

	/* 2. F-266 TCP punt uses per-port 4-core RSS RETURN_HXS at 0x100 (label 0x80) */
	set_bit(PORT, pcd.fe_port_armed);
	assert(fman_pcd_ctl_punt_set(&fm, PORT, FMAN_PCD_PUNT_ALL) == 0);
	/* Disarm punt fence refuses FE disarm while TCP RSS punt is active */
	assert(fman_pcd_fe_begin_disarm_punt_fence(&pcd, PORT) == -EBUSY);
	assert(test_bit(PORT, pcd.fe_port_armed));
	assert(attached_hxs[10] && attached_label[10] == 0x080U);
	assert(attached_hxs[5] && attached_label[5] == 0x033U);
	assert(attached_hxs[6] && attached_label[6] == 0x04bU);
	assert(prs_slots_allocated == 3);
	/* Verify exact authentic fmc words at 0x100 for sid=31, base_pc=0x80 (ret_pc=0x8f) */
	assert(prs_ram[0x100 / 4 + 0] == 0x0000b78aU);
	assert(prs_ram[0x100 / 4 + 3] == 0x0000408fU);
	assert(prs_ram[0x100 / 4 + 4] == 0x0000095fU);
	assert(prs_ram[0x100 / 4 + 5] == 0x011f0048U);
	assert(prs_ram[0x100 / 4 + 6] == 0x094f011fU);
	assert(prs_ram[0x100 / 4 + 7] == 0x00480001U);
	assert(prs_ram[0x100 / 4 + 8] == 0x1bfe0001U);
	assert(prs_ram[0x100 / 4 + 9] == 0x1bfe0000U);

	/* Disarm punt cleanly -> restores 0x100 to zeros & frees 3 slots */
	assert(fman_pcd_ctl_punt_set(&fm, PORT, 0) == 0);
	assert(!attached_hxs[10] && prs_slots_allocated == 0);
	for (unsigned int i = 0; i < FMAN_PCD_PUNT_TCP_RSS_WORDS; i++)
		assert(prs_ram[0x100 / 4 + i] == 0);

	/* TOCTOU fence: begin_disarm clears fe_port_armed atomically under punt_lock;
	 * a concurrent ctl_punt_set while miss_rss still exists MUST use static 0x020. */
	assert(fman_pcd_fe_begin_disarm_punt_fence(&pcd, PORT) == 0);
	assert(!test_bit(PORT, pcd.fe_port_armed));
	assert(fman_pcd_ctl_punt_set(&fm, PORT, FMAN_PCD_PUNT_TCP_CTL) == 0);
	assert(attached_hxs[10] && attached_label[10] == 0x020U && prs_slots_allocated == 0);
	assert(fman_pcd_ctl_punt_set(&fm, PORT, 0) == 0);

	/* Disarm KG cleanly: detach < sync < rccb_clear < rss_unbind < rss_clear */
	assert(fman_pcd_kg_port_disarm_fe(&pcd, PORT, 0) == 0);
	assert(!pcd.lock.held && !hw_bound[31] && hw_cleared[31] && !kg.schemes[31].used);
	assert(detach_step < sync_step && sync_step < rccb_clear_step &&
	       rccb_clear_step < rss_unbind_step && rss_unbind_step < rss_clear_step);
	assert(udelay_calls >= 1);

	/* 3. Fault path: setup_verified fails AND clear fails -> slot retained (used+miss_rss) */
	reset_all();
	fail_verified_setup = 1;
	fail_clear = 1;
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == -EIO);
	assert(started && kg.schemes[31].used && kg.schemes[31].miss_rss && !rccb);

	/* 4. Fault path: node readback mismatch -> unbinds & clears rss_sid, RCCB untouched */
	reset_all();
	fail_node_rb = 1;
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == -EIO);
	assert(started && !rccb && !hw_bound[31] && hw_cleared[31] && !kg.schemes[31].used);

	/* 5. Fault path: set_cc_base fails -> clears RCCB, unbinds+clears rss_sid */
	reset_all();
	fail_cc = 1;
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == -ETIMEDOUT);
	assert(started && !rccb && !hw_bound[31] && hw_cleared[31] && !kg.schemes[31].used);

	/* 6. Fault path: primary AC_CC setup fails -> fail-closed keeps BOTH RCCB and rss_sid */
	reset_all();
	fail_accc = 1;
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == -ETIMEDOUT);
	assert(started && rccb == NODE && hw_bound[31] && !hw_cleared[31] && kg.schemes[31].used);

	/* 7. Fault path: disarm unbind fails -> MUST NOT call clear, retains slot */
	reset_all();
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == 0);
	fail_unbind = 1;
	assert(fman_pcd_kg_port_disarm_fe(&pcd, PORT, 0) == -EIO);
	assert(hw_bound[31] && !hw_cleared[31] && kg.schemes[31].used && !rss_clear_step);

	/* 8. Fallback when use_hashing=false -> ENQUE (2U << 30) + FQID, no rss_sid */
	reset_all();
	kg.schemes[3].use_hashing = false;
	kg.schemes[3].hash_fqid_count = 0;
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == 0);
	assert(fman_pcd_kg_port_get_miss_rss_scheme(&pcd, PORT, &sid) == -ENOENT);
	assert((model_muram.words[0] >> 30) == 2U && model_muram.words[3] == FQID);

	/* 9. Punt disarm restore failure retains parser slots and returns -EIO */
	reset_all();
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == 0);
	set_bit(PORT, pcd.fe_port_armed);
	assert(fman_pcd_ctl_punt_set(&fm, PORT, FMAN_PCD_PUNT_TCP_CTL) == 0);
	fail_prs_write_call = prs_write_calls + 1;
	fail_prs_write_err = -EIO;
	assert(fman_pcd_ctl_punt_set(&fm, PORT, 0) == -EIO);
	assert(prs_slots_allocated == 3);

	/* 10. Punt attach prs_write -EIO fails attach and quarantines slots; -ETIMEDOUT frees slots */
	reset_all();
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == 0);
	set_bit(PORT, pcd.fe_port_armed);
	/* First write is shared F-266 image (call 1); second is per-port TCP RSS (call 2). */
	fail_prs_write_call = 2;
	fail_prs_write_err = -EIO;
	assert(fman_pcd_ctl_punt_set(&fm, PORT, FMAN_PCD_PUNT_TCP_CTL) == -EIO);
	assert(!attached_hxs[10] && prs_slots_allocated == 3);

	reset_all();
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == 0);
	set_bit(PORT, pcd.fe_port_armed);
	fail_prs_write_call = 2;
	fail_prs_write_err = -ETIMEDOUT;
	assert(fman_pcd_ctl_punt_set(&fm, PORT, FMAN_PCD_PUNT_TCP_CTL) == -ETIMEDOUT);
	assert(!attached_hxs[10] && prs_slots_allocated == 0);

	/* 11. Parser arena -ENOSPC gracefully falls back to static F-266 label 0x020 */
	reset_all();
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == 0);
	set_bit(PORT, pcd.fe_port_armed);
	fail_prs_alloc_nospc = 1;
	assert(fman_pcd_ctl_punt_set(&fm, PORT, FMAN_PCD_PUNT_TCP_CTL) == 0);
	assert(attached_hxs[10] && attached_label[10] == 0x020U && prs_slots_allocated == 0);

	/* 13. No free scheme above the primary -> arm succeeds with single-FQ ENQUE miss */
	reset_all();
	for (int i = 4; i < FM_KG_MAX_NUM_OF_SCHEMES; i++)
		kg.schemes[i].used = true;
	assert(fman_pcd_kg_port_arm_fe(&pcd, PORT, NODE, &saved, 0x801C0006, &started) == 0);
	assert(fman_pcd_kg_port_get_miss_rss_scheme(&pcd, PORT, &sid) == -ENOENT);
	assert((model_muram.words[0] >> 30) == 2U && model_muram.words[3] == FQID);
	assert(rccb == NODE && !pcd.lock.held);

	/* 12. Bounds & 4-byte alignment checks in fman_pcd_punt_build_tcp_rss */
	{
		u32 tmp_code[FMAN_PCD_PUNT_TCP_RSS_WORDS];

		assert(fman_pcd_punt_build_tcp_rss(0x102U, 31, tmp_code) == -EINVAL);
		assert(fman_pcd_punt_build_tcp_rss(0x7DAU, 31, tmp_code) == -EINVAL);
		assert(fman_pcd_punt_build_tcp_rss(0x7DCU, 31, tmp_code) == -EINVAL);
		assert(fman_pcd_punt_build_tcp_rss(0x7D8U, 31, tmp_code) == 0);
	}

	puts("fman_miss_rss: ALL PASS");
	return 0;
}
