// SPDX-License-Identifier: GPL-2.0
/*
 * Host fault injection for FDO's FE module lease and retained-owner paths.
 */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
#define U64_MAX UINT64_MAX
#define EXPORT_SYMBOL_GPL(sym)
#define THIS_MODULE NULL
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define lockdep_assert_held(m) assert((m)->held)
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define fdo_pr_info(...) ((void)0)
#define fdo_pr_warn(...) ((void)0)
#define fdo_pr_err(...) ((void)0)
#define fdo_pr_dbg(...) ((void)0)
#define pr_warn_ratelimited(...) ((void)0)
#define FDO_HW_MAX_PORTS 8
#define FDO_HW_NOCONF_SLOTS 8
#define FDO_FAM_V4 1
#define FDO_FAM_V6 2
#define FDO_FE_KEY_SIZE_G4_ESP 49
#define FMAN_PCD_FE_CLASS_MAC_MAX 2
#define FMAN_PCD_FE_L2_DA_KEY_SIZE 16
#define FMAN_PCD_FE_L2_DA_EKFC 0x74000000U

typedef int netdevice_tracker;

enum fman_pcd_fe_profile {
	FMAN_PCD_FE_PROFILE_ROUTED,
	FMAN_PCD_FE_PROFILE_L2_DA,
	FMAN_PCD_FE_PROFILE_NR,
};
struct mutex { int held; };
struct fman { int unused; };
struct device { int refs; };
struct xarray { int unused; };
struct kmem_cache { int unused; };
struct fdo_hw_flow_cookie { int unused; };
struct sk_buff { int unused; };
struct net_device { int unused; };
struct nlattr { u8 value; };
#define FDO_ATTR_PORT_ID 0
#define FDO_ATTR_FAMILY_MASK 1
struct genl_info { struct nlattr *attrs[2]; };

struct fdo_hw_port {
	bool in_use;
	u8 port_id;
	bool offload_engaged;
	enum fman_pcd_fe_profile engaged_profile;
	u32 punt_mask;
	u8 g4_udp_class;
	u8 g4_esp_class;
	u8 l2_class;
	bool g4_suspended_for_l2;
	bool g4_esp_suspended_for_l2;
	bool fe_retained;
	bool teardown_in_progress;
	bool l2_tearing_down;
	bool module_pinned;
	u32 punt_plcr_last_red;
	u64 punt_plcr_drops;
};

struct fdo_hw_pcd {
	struct mutex lock;
	struct fman *fman;
	struct fdo_hw_port port[FDO_HW_MAX_PORTS];
	struct xarray flow_cookies;
	struct {
		struct net_device *dev;
		netdevice_tracker dev_tracker;
		u32 ifindex;
		u32 fqid;
		u32 legacy_users;
		u32 l2_users;
		bool unregistered;
		bool retained;
	} noconf_tx[FDO_HW_NOCONF_SLOTS];
};

struct fman_pcd_fe_class_cfg {
	u8 hxs_slot, key_size, hash_shift, code_words, mac_exclude_cnt;
	bool custom_gec;
	u32 hash_mask, ekfc, gec[8];
	u8 mac_exclude[FMAN_PCD_FE_CLASS_MAC_MAX][6];
};

struct fman_pcd_plcr_hw_profile {
	bool trtcm, pkt_mode, no_pmr;
	u32 cir_bps, pir_bps, cbs_bytes, pbs_bytes;
};

static bool fdo_punt_rate_enable, fdo_punt_rate_validate;
static const u32 fdo_punt_rate_cir = 1000, fdo_punt_rate_pir = 2000;
static const u32 fdo_punt_rate_cbs = 8, fdo_punt_rate_pbs = 16;
static struct fdo_hw_pcd *fdo_hw_pcd_inst;
static struct kmem_cache *fdo_hw_cookie_cache;
static unsigned long fdo_hw_port_l2[1];
static unsigned long fdo_hw_port_l2_only[1];
static bool fdo_g4_udp_class;
static u8 fdo_hw_port_udp_class[64];
static unsigned long fdo_hw_enq_fe_off;
static bool fdo_hw_ready;
static u8 families[64];
#define fdo_hw_port_family families
static u64 fdo_hw_family_seq = 1;
static u64 fdo_hw_family_changed[64][2];
static bool fdo_hw_family_seq_exhausted;
static u64 fdo_hw_role_policy_seq[64];
static bool fdo_hw_role_admin_disabled[64];
static struct fman fm;
static struct device fman_dev = { .refs = 1 };

static int disengage_rc, reserve_rc, engage_rc, punt_rc, vlan_rc;
static int disengages, engages, punt_engages, forgets, flushes;
static int punt_calls, vlan_teardowns, prepare_calls;
static int module_refs;
static int prewarms, bridge_kicks;
static bool rtnl_held;
static bool allow_module_get, check_forget_race, expect_unpublished;
static bool expect_disengage_unpublished;
static bool check_flush_family;
static u8 expected_flush_family;
static u8 class_hxs[3];
static int esp_attach_rc;

static int fdo_hw_offload_engage_profile(u8 port,
					 enum fman_pcd_fe_profile profile,
					 bool from_flow, u8 family,
					 u64 expected_role_policy_seq,
					 bool skip_g4);
static int fman_pcd_fe_class_attach(struct fman *fman, u8 port,
				   const struct fman_pcd_fe_class_cfg *cfg,
				   u8 *row)
{
	unsigned int i;

	assert(fman == &fm && port == 0x10 && fdo_hw_pcd_inst->lock.held);
	if (cfg->hxs_slot == 12 && esp_attach_rc)
		return esp_attach_rc;
	for (i = 0; i < ARRAY_SIZE(class_hxs); i++) {
		if (!class_hxs[i]) {
			class_hxs[i] = cfg->hxs_slot + 1;
			*row = i + 1;
			return 0;
		}
	}
	return -ENOSPC;
}

static int fman_pcd_fe_class_detach(struct fman *fman, u8 port, u8 row)
{
	assert(fman == &fm && port == 0x10 && fdo_hw_pcd_inst->lock.held);
	assert(row && row <= ARRAY_SIZE(class_hxs) && class_hxs[row - 1]);
	class_hxs[row - 1] = 0;
	return 0;
}

static int fman_pcd_fe_class_update_macs(struct fman *fman, u8 port, u8 row,
					const u8 macs[][6], u8 cnt)
{
	abort();
}

static bool fdo_bridge_port_wants_l2_class(struct net_device *dev)
{
	(void)dev;
	return false;
}
static int fdo_bridge_sync_port_class(struct net_device *dev)
{
	(void)dev;
	return 0;
}
#define ASSERT_RTNL() assert(rtnl_held)
int fdo_hw_offload_disengage(u8 port);
void fdo_hw_offload_set_family(u8 port, u8 family);

static struct fdo_hw_pcd *fdo_hw_pcd_get(void) { return fdo_hw_pcd_inst; }
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held = 1; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = 0; }
static void mutex_destroy(struct mutex *m) { assert(!m->held); }
static void kernel_param_lock(void *m) { (void)m; }
static void kernel_param_unlock(void *m) { (void)m; }
static void clear_bit(unsigned int nr, unsigned long *map) { map[0] &= ~(1UL << nr); }
static void set_bit(unsigned int nr, unsigned long *map) { map[0] |= 1UL << nr; }
static u8 fdo_hw_port_family_get(u8 port) { return families[port]; }
static struct fdo_hw_port *fdo_hw_port_slot_get(struct fdo_hw_pcd *h, u8 port)
{
	unsigned int i;

	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (!h->port[i].in_use) {
			h->port[i].in_use = true;
			h->port[i].port_id = port;
			return &h->port[i];
		}
		if (h->port[i].port_id == port)
			return &h->port[i];
	}
	return NULL;
}
static bool try_module_get(void *module)
{
	(void)module;
	if (!allow_module_get)
		return false;
	module_refs++;
	return true;
}
static void module_put(void *module)
{
	(void)module;
	assert(module_refs > 0);
	module_refs--;
}
static int fdo_hw_punt_apply(struct fdo_hw_pcd *h, struct fdo_hw_port *p, u32 m)
{
	(void)h;
	punt_calls++;
	if (punt_rc)
		return punt_rc;
	p->punt_mask = m;
	return 0;
}
static u32 fdo_hw_punt_wanted(struct fdo_hw_port *p) { (void)p; return 0; }
static int fdo_vlan_cc_teardown_port(u8 port)
{
	(void)port;
	vlan_teardowns++;
	return vlan_rc;
}
static void fdo_flow_pppoe_flush(void)
{
	if (check_flush_family)
		assert(families[0x10] == expected_flush_family);
	flushes++;
}

static void fdo_bridge_forget_port(u8 port)
{
	assert(port == 0x10);
	assert(!fdo_hw_pcd_inst || !fdo_hw_pcd_inst->lock.held);
	assert(module_refs > 0);
	if (check_forget_race) {
		assert(fdo_hw_offload_engage_profile(port,
			   FMAN_PCD_FE_PROFILE_ROUTED, false, FDO_FAM_V6,
			   0, false) == -EAGAIN);
		fdo_hw_offload_set_family(port, FDO_FAM_V6);
		assert(!families[port]);
	}
	forgets++;
}

static int fman_pcd_fe_disengage(struct fman *f, u8 port)
{
	assert(f == &fm && port == 0x10);
	assert(module_refs > 0);
	if (expect_disengage_unpublished)
		assert(!families[port]);
	disengages++;
	return disengage_rc;
}

static int fman_pcd_fe_disengage_prepared(struct fman *f, u8 port,
					  int (*prepare)(void *), void *data)
{
	int rc;

	if (reserve_rc)
		return reserve_rc;
	prepare_calls++;
	rc = prepare(data);
	if (rc)
		return rc;
	return fman_pcd_fe_disengage(f, port);
}

static int fman_pcd_fe_engage(struct fman *f, u8 port, u32 fqid)
{
	assert(f == &fm && port == 0x10 && fqid == 0);
	assert(module_refs > 0);
	if (expect_unpublished)
		assert(!families[port]);
	engages++;
	return engage_rc;
}

static int fman_pcd_fe_engage_profile(struct fman *f, u8 port, u32 fqid,
				      enum fman_pcd_fe_profile profile)
{
	(void)profile;
	return fman_pcd_fe_engage(f, port, fqid);
}

static int fman_pcd_fe_engage_routed_punt(struct fman *f, u8 port,
					 const struct fman_pcd_plcr_hw_profile *hw)
{
	assert(hw->trtcm && hw->pkt_mode && hw->no_pmr);
	assert(hw->cir_bps == fdo_punt_rate_cir && hw->pir_bps == fdo_punt_rate_pir);
	assert(hw->cbs_bytes == fdo_punt_rate_cbs && hw->pbs_bytes == fdo_punt_rate_pbs);
	punt_engages++;
	return fman_pcd_fe_engage(f, port, 0);
}

static unsigned long fman_pcd_fe_enq_get_offset(struct fman *f) { (void)f; return 0x40; }
static struct device *fman_get_dev(struct fman *f) { (void)f; return &fman_dev; }
static void put_device(struct device *d) { d->refs--; }
static void xa_destroy(struct xarray *xa) { (void)xa; }
static void *xa_erase(struct xarray *xa, unsigned long idx) { (void)xa; (void)idx; return NULL; }
static void kmem_cache_free(struct kmem_cache *c, void *p) { (void)c; free(p); }
static void kmem_cache_destroy(struct kmem_cache *c) { (void)c; }
static void kfree(void *p) { free(p); }
static u8 nla_get_u8(struct nlattr *attr) { return attr->value; }
static void rtnl_lock(void) { assert(!rtnl_held); rtnl_held = true; }
static void rtnl_unlock(void) { assert(rtnl_held); rtnl_held = false; }
static struct net_device *fdo_hw_port_netdev(u8 port)
{
	assert(rtnl_held && port == 0x10);
	return NULL;
}
static enum fman_pcd_fe_profile fdo_bridge_port_profile(struct net_device *dev)
{
	(void)dev;
	return FMAN_PCD_FE_PROFILE_L2_DA;
}
static void fdo_hw_prewarm_egress_fq(u8 port)
{
	assert(!rtnl_held && port == 0x10);
	prewarms++;
}
static void fdo_bridge_kick(void) { bridge_kicks++; }
static u32 fdo_hw_noconf_slot_users_locked(const struct fdo_hw_pcd *h,
					   unsigned int slot)
{
	return h->noconf_tx[slot].legacy_users + h->noconf_tx[slot].l2_users;
}
static int netdev_puts;
static void netdev_put(struct net_device *dev, netdevice_tracker *t)
{
	(void)dev; (void)t;
	netdev_puts++;
}
static int quiesce_owners_rc, quiesce_owners_calls, restore_family_calls;
static int fdo_hw_offload_quiesce_port_owners(u8 port)
{
	(void)port;
	quiesce_owners_calls++;
	return quiesce_owners_rc;
}
static void fdo_hw_role_restore_family(struct fdo_hw_pcd *h, u8 port,
				       u8 fam, u64 policy_seq)
{
	(void)h; (void)port; (void)fam; (void)policy_seq;
	restore_family_calls++;
}
/* No cookies survive to teardown in these scenarios. */
#define xa_for_each(xa, idx, entry) \
	for ((idx) = 0, (entry) = NULL; (void)(xa), (entry); )

#include "fdo_hw_disengage_body.h"
#include "fdo_genl_engage_body.h"

static struct fdo_hw_pcd *new_pcd(void)
{
	struct fdo_hw_pcd *h = calloc(1, sizeof(*h));

	assert(h);
	h->fman = &fm;
	h->port[0].in_use = true;
	h->port[0].port_id = 0x10;
	h->port[0].engaged_profile = FMAN_PCD_FE_PROFILE_ROUTED;
	fdo_hw_pcd_inst = h;
	return h;
}

static void reset(void)
{
	disengage_rc = reserve_rc = engage_rc = punt_rc = vlan_rc = 0;
	disengages = engages = punt_engages = forgets = flushes = 0;
	fdo_punt_rate_enable = fdo_punt_rate_validate = false;
	punt_calls = vlan_teardowns = prepare_calls = 0;
	module_refs = 0;
	prewarms = bridge_kicks = 0;
	rtnl_held = false;
	allow_module_get = fdo_hw_ready = true;
	check_forget_race = expect_unpublished = false;
	expect_disengage_unpublished = false;
	check_flush_family = false;
	expected_flush_family = 0;
	families[0x10] = 0;
	fdo_hw_family_seq = 1;
	memset(fdo_hw_family_changed, 0, sizeof(fdo_hw_family_changed));
	fdo_hw_family_seq_exhausted = false;
	memset(fdo_hw_role_policy_seq, 0, sizeof(fdo_hw_role_policy_seq));
	memset(fdo_hw_role_admin_disabled, 0, sizeof(fdo_hw_role_admin_disabled));
	fdo_hw_port_l2[0] = 0;
	memset(class_hxs, 0, sizeof(class_hxs));
	esp_attach_rc = 0;
	fman_dev.refs = 1;
}

static void discard_retained_fixture(struct fdo_hw_pcd *h)
{
	assert(fdo_hw_pcd_inst == h && module_refs == 1);
	fdo_hw_pcd_inst = NULL;
	free(h);
}

static void check_bridge_esp_restore(bool bridge_attached, bool retry_on_demand)
{
	const u8 router_mac[1][6] = { { 2, 0, 0, 0, 0, 1 } };
	struct fdo_hw_pcd *h;
	u8 esp_row;

	reset();
	h = new_pcd();
	h->port[0].offload_engaged = true;
	families[0x10] = FDO_FAM_V4;
	assert(!fdo_g4_udp_class);
	assert(fdo_hw_g4_esp_ensure(0x10, &esp_row) == 0);
	assert(fdo_hw_g4_detach_port(0x10) == 0);
	if (bridge_attached)
		assert(fdo_hw_l2_class_attach(0x10, router_mac, 1) == 0);
	assert(!h->port[0].g4_esp_class);
	assert(!fdo_hw_port_wants_g4_udp_restore(0x10));

	if (bridge_attached) {
		esp_attach_rc = -ENOSPC;
		assert(fdo_hw_l2_class_detach(0x10) == 0);
		assert(!h->port[0].l2_class && !h->port[0].g4_esp_class);
		esp_attach_rc = 0;
	} else {
		fdo_hw_role_admin_disabled[0x10] = true;
		assert(fdo_hw_l2_class_detach(0x10) == 0);
		assert(!h->port[0].g4_esp_class);
		fdo_hw_role_admin_disabled[0x10] = false;
	}

	if (retry_on_demand) {
		u8 row;

		assert(fdo_hw_g4_esp_ensure(0x10, &row) == 0 && row == esp_row);
		assert(!h->port[0].g4_esp_suspended_for_l2);
	}
	assert(fdo_hw_l2_class_detach(0x10) == 0);
	assert(h->port[0].g4_esp_class == esp_row && class_hxs[esp_row - 1] == 13);
	assert(!h->port[0].g4_udp_class && !h->port[0].l2_class);
	assert(!h->port[0].g4_esp_suspended_for_l2);
	free(h);
	fdo_hw_pcd_inst = NULL;
}

int main(void)
{
	struct fdo_hw_pcd *h;
	struct nlattr port = { .value = 0x10 };
	struct nlattr family = { .value = FDO_FAM_V4 };
	struct genl_info info = { .attrs = { &port, &family } };

	check_bridge_esp_restore(true, false);
	check_bridge_esp_restore(true, true);
	check_bridge_esp_restore(false, false);

	/* Init and module-unload windows never enter the FMan API. */
	reset();
	h = new_pcd();
	fdo_hw_ready = false;
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == -EAGAIN);
	fdo_hw_ready = true;
	allow_module_get = false;
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == -ENODEV);
	assert(!engages && !module_refs && !families[0x10]);
	allow_module_get = true;

	/* Publish the requested family only after successful hardware engage. */
	expect_unpublished = true;
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == 0);
	expect_unpublished = false;
	assert(h->port[0].offload_engaged && h->port[0].module_pinned);
	assert(engages == 1 && module_refs == 1 && families[0x10] == FDO_FAM_V4);
	check_flush_family = true;
	expected_flush_family = FDO_FAM_V6;
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V6, 0, false) == 0);
	assert(engages == 1 && module_refs == 1 && families[0x10] == FDO_FAM_V6 &&
	       flushes == 1);
	fdo_hw_offload_set_family(0x10, FDO_FAM_V6);
	assert(flushes == 1);
	expected_flush_family = FDO_FAM_V4;
	fdo_hw_offload_set_family(0x10, FDO_FAM_V4);
	assert(families[0x10] == FDO_FAM_V4 && flushes == 2);

	/* A busy FE owner must leave every dependent FDO state unchanged. */
	h->port[0].punt_mask = 0x5;
	fdo_hw_port_l2[0] = 1UL << 0x10;
	reserve_rc = -EBUSY;
	{
		int old_punts = punt_calls;
		int old_flushes = flushes;

		assert(fdo_hw_offload_disengage(0x10) == -EBUSY);
		assert(h->port[0].offload_engaged && !h->port[0].fe_retained);
		assert(h->port[0].module_pinned && module_refs == 1);
		assert(families[0x10] == FDO_FAM_V4 && h->port[0].punt_mask == 0x5);
		assert(fdo_hw_port_l2[0] == (1UL << 0x10));
		assert(punt_calls == old_punts && !vlan_teardowns && !prepare_calls);
		assert(!disengages && !forgets && flushes == old_flushes);
	}
	reserve_rc = 0;

	/* Re-engage and public family updates are fenced through bridge cleanup. */
	fdo_hw_port_l2[0] = 1UL << 0x10;
	check_forget_race = true;
	expected_flush_family = 0;
	assert(fdo_hw_offload_disengage(0x10) == 0);
	assert(!h->port[0].offload_engaged && !h->port[0].fe_retained);
	assert(forgets == 1 && flushes == 4 && !fdo_hw_port_l2[0] && !module_refs);
	assert(!h->port[0].teardown_in_progress && !h->port[0].module_pinned);
	fdo_hw_pcd_teardown();
	assert(fman_dev.refs == 0 && !fdo_hw_pcd_inst);

	/* An engage error may leave hardware state: retain the module and stop
	 * both new arms and teardown, without pretending rollback succeeded. */
	reset();
	h = new_pcd();
	engage_rc = -ETIMEDOUT;
	expect_unpublished = true;
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == -ETIMEDOUT);
	expect_unpublished = false;
	assert(h->port[0].fe_retained && h->port[0].module_pinned);
	assert(!h->port[0].offload_engaged && module_refs == 1);
	assert(!families[0x10]);
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V6, 0, false) == -ESHUTDOWN);
	/* A bridge re-role (if_engaged) of a retained, unengaged port is a
	 * no-op: it must neither veto the topology change nor republish. */
	assert(fdo_hw_offload_engage_role(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					  true, FDO_FAM_V6) == 0);
	assert(!families[0x10] && h->port[0].fe_retained);
	fdo_hw_offload_set_family(0x10, FDO_FAM_V6);
	assert(!families[0x10]);
	assert(fdo_hw_offload_disengage(0x10) == -ESHUTDOWN);
	fdo_hw_pcd_teardown();
	assert(!disengages && fdo_hw_pcd_inst == h && fman_dev.refs == 1);
	discard_retained_fixture(h);

	/* A failed disengage must retain owners and resources; family removal
	 * still queues asynchronous PPPoE withdrawal. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, 0, 0, false) == 0);
	disengage_rc = -ETIMEDOUT;
	assert(fdo_hw_offload_disengage(0x10) == -ETIMEDOUT);
	assert(!h->port[0].offload_engaged && h->port[0].fe_retained);
	assert(!forgets && flushes == 1 && module_refs == 1 && !h->lock.held);
	assert(fdo_hw_offload_disengage(0x10) == -ESHUTDOWN);
	assert(disengages == 1);
	fdo_hw_pcd_teardown();
	assert(fdo_hw_pcd_inst == h && fman_dev.refs == 1);
	assert(fdo_hw_offload_disengage(0x11) == 0);
	discard_retained_fixture(h);

	/* Only a busy result before preparation is retryable. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == 0);
	disengage_rc = -EBUSY;
	assert(fdo_hw_offload_disengage(0x10) == -EBUSY);
	assert(prepare_calls == 1 && disengages == 1 && vlan_teardowns == 1);
	assert(!families[0x10] && !h->port[0].offload_engaged);
	assert(h->port[0].fe_retained && module_refs == 1);
	assert(!forgets && flushes == 1);
	discard_retained_fixture(h);

	/* An uncertain preflight fault is fenced even without a callback. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == 0);
	reserve_rc = -ESHUTDOWN;
	assert(fdo_hw_offload_disengage(0x10) == -ESHUTDOWN);
	assert(!prepare_calls && !disengages && !vlan_teardowns);
	assert(!families[0x10] && h->port[0].fe_retained && module_refs == 1 &&
	       flushes == 1);
	discard_retained_fixture(h);

	/* A failed punt detach must not proceed into CC or FE teardown. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == 0);
	punt_rc = -ETIMEDOUT;
	assert(fdo_hw_offload_disengage(0x10) == -ETIMEDOUT);
	assert(prepare_calls == 1 && !disengages && !vlan_teardowns);
	assert(!families[0x10] && h->port[0].fe_retained && module_refs == 1);
	assert(!forgets && flushes == 1);
	discard_retained_fixture(h);

	/* Legacy CC owners remain pinned if their teardown cannot be proved. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_L2_DA,
					     false, FDO_FAM_V4, 0, false) == 0);
	assert(fdo_hw_port_l2[0] == (1UL << 0x10));
	vlan_rc = -EOPNOTSUPP;
	assert(fdo_hw_offload_disengage(0x10) == -EOPNOTSUPP);
	assert(prepare_calls == 1 && vlan_teardowns == 1 && !disengages);
	assert(!families[0x10] && h->port[0].fe_retained && module_refs == 1);
	assert(!fdo_hw_port_l2[0]);
	assert(!forgets && flushes == 1);
	assert(fdo_hw_offload_disengage(0x10) == -ESHUTDOWN);
	fdo_hw_pcd_teardown();
	assert(fdo_hw_pcd_inst == h && fman_dev.refs == 1);
	discard_retained_fixture(h);

	/* Netlink failures never publish the requested family, including a
	 * subsequent attempt against a retained port. */
	reset();
	h = new_pcd();
	engage_rc = -ETIMEDOUT;
	expect_unpublished = true;
	assert(fdo_genl_engage_doit(NULL, &info) == -ETIMEDOUT);
	expect_unpublished = false;
	assert(!families[0x10] && !rtnl_held && !prewarms && !bridge_kicks);
	family.value = FDO_FAM_V6;
	assert(fdo_genl_engage_doit(NULL, &info) == -ESHUTDOWN);
	assert(!families[0x10] && !prewarms && !bridge_kicks);
	discard_retained_fixture(h);

	/* A valid netlink request publishes the exact family after arm. */
	reset();
	h = new_pcd();
	expect_unpublished = true;
	assert(fdo_genl_engage_doit(NULL, &info) == 0);
	expect_unpublished = false;
	assert(families[0x10] == FDO_FAM_V6 && prewarms == 1 && bridge_kicks == 2);
	assert(fdo_hw_offload_disengage(0x10) == 0);
	/* Its bridge is no longer offloaded: recheck the records now. */
	assert(!families[0x10] && bridge_kicks == 3);
	fdo_hw_pcd_teardown();

	reset();
	h = new_pcd();
	h->port[0].teardown_in_progress = true;
	assert(fdo_genl_engage_doit(NULL, &info) == -EAGAIN);
	assert(!families[0x10] && !prewarms && !bridge_kicks);
	h->port[0].teardown_in_progress = false;
	fdo_hw_pcd_teardown();

	/* Re-engage closes admission throughout the disarm/re-arm window. */
	reset();
	h = new_pcd();
	fdo_punt_rate_enable = true;
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == 0);
	reserve_rc = -EBUSY;
	assert(fdo_hw_fe_reengage(0x10) == -EBUSY);
	assert(families[0x10] == FDO_FAM_V4 && h->port[0].offload_engaged);
	assert(!h->port[0].fe_retained && !disengages && !prepare_calls);
	reserve_rc = 0;
	expect_disengage_unpublished = expect_unpublished = true;
	assert(fdo_hw_fe_reengage(0x10) == 0);
	expect_disengage_unpublished = expect_unpublished = false;
	assert(families[0x10] == FDO_FAM_V4 && h->port[0].offload_engaged &&
	       flushes == 1);
	assert(punt_engages == 2 && engages == punt_engages);
	assert(fdo_hw_offload_disengage(0x10) == 0);
	fdo_hw_pcd_teardown();

	/* The load-time validation switch alone selects the punt policer. */
	reset();
	h = new_pcd();
	fdo_punt_rate_validate = true;
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == 0);
	assert(punt_engages == 1 && engages == 1);
	assert(fdo_hw_offload_disengage(0x10) == 0);
	fdo_hw_pcd_teardown();

	/* With both switches off the port arms without a policer. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == 0);
	assert(!punt_engages && engages == 1);
	assert(fdo_hw_offload_disengage(0x10) == 0);
	fdo_hw_pcd_teardown();

	/* VLAN's re-engage path must stop immediately on teardown failure. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, 0, 0, false) == 0);
	disengage_rc = -ETIMEDOUT;
	expect_disengage_unpublished = true;
	assert(fdo_hw_fe_reengage(0x10) == -ETIMEDOUT);
	assert(!h->port[0].offload_engaged && h->port[0].fe_retained);
	assert(engages == 1 && module_refs == 1 && !families[0x10]);
	discard_retained_fixture(h);

	/* A failed second arm after a clean disarm is retained too. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, 0, 0, false) == 0);
	engage_rc = -EIO;
	expect_disengage_unpublished = expect_unpublished = true;
	assert(fdo_hw_fe_reengage(0x10) == -EIO);
	assert(engages == 2 && h->port[0].fe_retained && module_refs == 1 &&
	       !families[0x10]);
	discard_retained_fixture(h);

	/* Saturation is reported before changing the requested family or FE. */
	reset();
	h = new_pcd();
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == 0);
	fdo_hw_family_seq = U64_MAX;
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V6, 0, false) == -EOVERFLOW);
	assert(families[0x10] == FDO_FAM_V4 && engages == 1);
	assert(fdo_hw_fe_reengage(0x10) == -EOVERFLOW && !disengages);
	fdo_hw_offload_set_family(0x10, 0);
	assert(fdo_hw_family_seq_exhausted);
	assert(fdo_hw_offload_engage_profile(0x10, FMAN_PCD_FE_PROFILE_ROUTED,
					     false, FDO_FAM_V4, 0, false) == -EOVERFLOW);
	discard_retained_fixture(h);

	puts("OK: FDO pins FE owners and fences failed or concurrent teardown");
	return 0;
}
