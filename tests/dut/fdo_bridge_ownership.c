// SPDX-License-Identifier: GPL-2.0
/* Host fault injection for production bridge admission, ageing and deletion. */
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define FMAN_PCD_FE_L2_DA_KEY_SIZE 16
#define FDO_BRIDGE_K_SA 6
#define FDO_BRIDGE_K_TCI 12
#define FDO_BRIDGE_K_DA 0
#define FDO_BRIDGE_REC_MAX 2048
#define FDO_BRIDGE_AGE_PERIOD 5
#define FMAN_PCD_FE_OWNER_FDO 0
#define GFP_KERNEL 0
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define FDO_BRIDGE_ACT_SAME 0
#define FDO_BRIDGE_ACT_POP 1
#define FDO_BRIDGE_ACT_PUSH 2
#define VLAN_HLEN 4
#define SWITCHDEV_FDB_OFFLOADED 1
#define SWITCHDEV_FDB_ADD_TO_BRIDGE 2
#define pr_warn_ratelimited(...) ((void)0)
#define pr_err_ratelimited(...) (token_errors++)
#define fdo_pr_err(...) ((void)0)
#define ASSERT_RTNL() ((void)0)
#define lockdep_assert_held(x) ((void)0)
#define time_after_eq(a, b) ((a) >= (b))

struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(n) struct list_head n = { &(n), &(n) }
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define list_entry(p, t, m) container_of(p, t, m)
#define list_for_each_entry(pos, head, member) \
	for (struct list_head *it = (head)->next; \
	     it != (head) && ((pos) = list_entry(it, typeof(*(pos)), member), 1); \
	     it = it->next)
#define list_for_each_entry_safe(pos, tmp, head, member) \
	for (struct list_head *it = (head)->next, *next = it->next; \
	     it != (head) && ((pos) = list_entry(it, typeof(*(pos)), member), \
			      (tmp) = list_entry(next, typeof(*(tmp)), member), 1); \
	     it = next, next = it->next)

static void list_add_tail(struct list_head *node, struct list_head *head)
{
	node->prev = head->prev;
	node->next = head;
	head->prev->next = node;
	head->prev = node;
}

static void list_del(struct list_head *node)
{
	node->prev->next = node->next;
	node->next->prev = node->prev;
}

static bool list_empty(const struct list_head *head)
{
	return head->next == head;
}

static bool ether_addr_equal(const u8 *a, const u8 *b)
{
	return memcmp(a, b, 6) == 0;
}

static void ether_addr_copy(u8 *dst, const u8 *src)
{
	memcpy(dst, src, 6);
}

static u16 get_unaligned_be16(const u8 *p)
{
	return (u16)(p[0] << 8) | p[1];
}

#include "bridge_type.h"

static LIST_HEAD(fdo_bridge_recs);
static LIST_HEAD(fdo_bridge_owns);
static unsigned int fdo_bridge_n_recs;
static int releases, freed, token_errors;
static atomic_int module_refs;
static bool module_get_allowed = true;
static unsigned long jiffies;
static pthread_mutex_t stage_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t stage_changed = PTHREAD_COND_INITIALIZER;
static bool block_hardware_add, hardware_add_entered, release_hardware_add;
static bool disable_waiting, disable_done;
static _Thread_local bool disabling;

#define THIS_MODULE NULL
static bool try_module_get(void *module)
{
	if (!module_get_allowed)
		return false;
	atomic_fetch_add(&module_refs, 1);
	return true;
}

static void module_put(void *module)
{
	assert(atomic_fetch_sub(&module_refs, 1) > 0);
}

struct mutex { pthread_mutex_t native; bool held; };
static void mutex_lock(struct mutex *lock)
{
	assert(!pthread_mutex_lock(&lock->native));
	assert(!lock->held);
	lock->held = true;
}
static void mutex_unlock(struct mutex *lock)
{
	assert(lock->held);
	lock->held = false;
	assert(!pthread_mutex_unlock(&lock->native));
}
static struct mutex fdo_bridge_lock = { .native = PTHREAD_MUTEX_INITIALIZER };
static bool fdo_bridge_ready = true;
static bool fdo_bridge_vlan_paused;
static bool fdo_bridge_offload = true, fdo_bridge_disable_incomplete;
static bool fdo_hw_ready = true;
static int bridge_kicks;
static pthread_mutex_t rtnl_native = PTHREAD_MUTEX_INITIALIZER;
static _Thread_local bool rtnl_held;
static void rtnl_lock(void)
{
	int rc;

	assert(!rtnl_held);
	rc = disabling ? pthread_mutex_trylock(&rtnl_native) :
			 pthread_mutex_lock(&rtnl_native);
	if (disabling && rc == EBUSY) {
		assert(!pthread_mutex_lock(&stage_lock));
		disable_waiting = true;
		assert(!pthread_cond_broadcast(&stage_changed));
		assert(!pthread_mutex_unlock(&stage_lock));
		rc = pthread_mutex_lock(&rtnl_native);
	}
	assert(!rc);
	rtnl_held = true;
}
static void rtnl_unlock(void)
{
	assert(rtnl_held);
	rtnl_held = false;
	assert(!pthread_mutex_unlock(&rtnl_native));
}
static void fdo_bridge_kick(void) { bridge_kicks++; }
static int fdo_bridge_sync_classes(void) { return 0; }
static int fdo_bridge_sync_classes_rtnl(void) { return 0; }

struct fman { int unused; };
struct fdo_hw_pcd { struct mutex lock; struct fman *fman; };
struct fman_pcd_fe_flow_action {
	u8 key[FMAN_PCD_FE_L2_DA_KEY_SIZE];
	u8 table_idx;
	u64 owner_token;
};
static struct fman fman;
static struct fdo_hw_pcd hardware = {
	.lock = { .native = PTHREAD_MUTEX_INITIALIZER },
	.fman = &fman,
};
static bool hw_available = true, l2_available = true, l2_tearing_down = false, flow_valid, debug_direct;
static u8 flow_action = FDO_BRIDGE_ACT_POP;
static int add_result, adds, delete_result, deletes;
static bool live_present;
static u8 live_key[FMAN_PCD_FE_L2_DA_KEY_SIZE];
static u64 live_token, live_pkts, live_bytes, next_token = 1;

static void set_live_record(const u8 *key, u64 token)
{
	memcpy(live_key, key, sizeof(live_key));
	live_token = token;
	live_present = true;
}

static u64 fman_pcd_fe_alloc_token(void)
{
	return next_token ? next_token++ : 0;
}

static struct fdo_hw_pcd *fdo_hw_pcd_get(void)
{
	return hw_available ? &hardware : NULL;
}

static struct fdo_hw_pcd *fdo_hw_l2_port_tbl(struct fdo_hw_pcd *h, u8 port,
					     u8 *table_idx_out)
{
	assert(h->lock.held && port == 0x10);
	if (table_idx_out)
		*table_idx_out = 0;
	return l2_available ? h : NULL;
}

static bool fdo_hw_l2_port_tearing_down(struct fdo_hw_pcd *h, u8 port)
{
	assert(h->lock.held && port == 0x10);
	return l2_tearing_down;
}

static int l2_fq_users;
/* the out_ifindex (4ec2fb73, CEETM) only selects the egress FQ class; not modelled */
static int fdo_hw_l2_fq_get_locked(struct fdo_hw_pcd *h, u32 fqid, int out_ifindex)
{
	assert(h->lock.held && fqid);
	l2_fq_users++;
	return 0;
}
static void fdo_hw_l2_fq_put_locked(struct fdo_hw_pcd *h, u32 fqid, int out_ifindex)
{
	assert(h->lock.held);
	if (!fqid)
		return;
	if (l2_fq_users > 0)
		l2_fq_users--;
}
static void fdo_hw_l2_fq_put(u32 fqid, int out_ifindex)
{
	if (fqid && l2_fq_users > 0)
		l2_fq_users--;
}

static unsigned long fdo_hw_get_enq_fe_off(void) { return 1; }

static int fdo_bridge_fe_action(const u8 *key, u32 fqid, unsigned long off,
				u8 act, u16 vid,
				struct fman_pcd_fe_flow_action *action)
{
	memset(action, 0, sizeof(*action));
	memcpy(action->key, key, sizeof(action->key));
	return 0;
}

static int fman_pcd_fe_flow_add(struct fman *fm, u8 port,
				struct fman_pcd_fe_flow_action *action)
{
	assert(fm == &fman && port == 0x10 && (hardware.lock.held || debug_direct));
	adds++;
	if (block_hardware_add) {
		assert(!pthread_mutex_lock(&stage_lock));
		hardware_add_entered = true;
		assert(!pthread_cond_broadcast(&stage_changed));
		while (!release_hardware_add)
			assert(!pthread_cond_wait(&stage_changed, &stage_lock));
		assert(!pthread_mutex_unlock(&stage_lock));
	}
	if (add_result)
		return add_result;
	if (live_present && !memcmp(live_key, action->key, sizeof(live_key)) &&
	    live_token && !action->owner_token)
		return -EEXIST;
	if (live_present && !memcmp(live_key, action->key, sizeof(live_key)) &&
	    live_token && action->owner_token < live_token)
		return -ESTALE;
	set_live_record(action->key, action->owner_token);
	return 0;
}

static int fman_pcd_fe_flow_del_identified(struct fman *fm, u8 port,
					  const u8 *key, u8 len, u32 owner,
					  u64 token)
{
	assert(fm == &fman && port == 0x10 && len == FMAN_PCD_FE_L2_DA_KEY_SIZE);
	assert(hardware.lock.held && owner == FMAN_PCD_FE_OWNER_FDO && token);
	deletes++;
	if (delete_result)
		return delete_result;
	if (!live_present || memcmp(live_key, key, sizeof(live_key)))
		return 0;
	if (live_token != token)
		return -ESTALE;
	live_present = false;
	return 0;
}

static int fman_pcd_fe_flow_get_stats_identified(struct fman *fm, u8 port,
						const u8 *key, u8 len, u32 owner,
						u64 token, u64 *pkts, u64 *bytes,
						u32 *ts)
{
	assert(fm == &fman && port == 0x10 && len == FMAN_PCD_FE_L2_DA_KEY_SIZE);
	assert(hardware.lock.held && owner == FMAN_PCD_FE_OWNER_FDO && token);
	if (!live_present || memcmp(live_key, key, sizeof(live_key)))
		return -ENOENT;
	if (live_token != token)
		return -ESTALE;
	*pkts = live_pkts;
	*bytes = live_bytes;
	*ts = 0;
	return 0;
}

static int fman_pcd_fe_class_flow_del_identified(struct fman *fm, u8 port,
						 u8 table_idx, const u8 *key,
						 u8 len, u32 owner, u64 token)
{
	assert(table_idx == 0);
	return fman_pcd_fe_flow_del_identified(fm, port, key, len, owner, token);
}

static int fman_pcd_fe_class_flow_get_stats_identified(struct fman *fm, u8 port,
						       u8 table_idx,
						       const u8 *key, u8 len,
						       u32 owner, u64 token,
						       u64 *pkts, u64 *bytes,
						       u32 *ts)
{
	assert(table_idx == 0);
	return fman_pcd_fe_flow_get_stats_identified(fm, port, key, len, owner,
						     token, pkts, bytes, ts);
}

/* egress devices for the CEETM DSCP-map refusal (4ec2fb73): ifindex 5 is a port with an
 * active DSCP map, 6 a VLAN on it, 2 a plain port */
struct net_device { int ifindex; bool dscp_map; struct net_device *real; };
static int init_net;
static struct net_device debug_egress = { .ifindex = 2 };
static struct net_device dscp_port = { .ifindex = 5, .dscp_map = true };
static struct net_device dscp_vlan = { .ifindex = 6, .real = &dscp_port };
#define rcu_read_lock() do { } while (0)
#define rcu_read_unlock() do { } while (0)
static struct net_device *dev_get_by_index_rcu(int *net, int ifindex)
{
	return ifindex == 5 ? &dscp_port : ifindex == 6 ? &dscp_vlan :
	       ifindex == 2 ? &debug_egress : NULL;
}
static bool is_vlan_dev(const struct net_device *dev) { return dev->real; }
static struct net_device *vlan_dev_real_dev(const struct net_device *dev) { return dev->real; }
static bool dpaa_ceetm_dscp_map_active(const struct net_device *dev) { return dev->dscp_map; }
#include "bridge_hw.h"

static void fdo_bridge_sa_release(int bridge, int ingress, const u8 *sa, u16 vid)
{
	releases++;
}

static void kfree(void *p)
{
	freed++;
	free(p);
}

/* Linux 7.x typed allocators (kzalloc_obj & co.) over the mock kzalloc. */
#ifndef kzalloc_obj
#define kzalloc_obj(x, ...) kzalloc(sizeof(x), 0)
#define kzalloc_objs(x, n, ...) kzalloc(sizeof(x) * (n), 0)
#define kmalloc_obj(x, ...) kzalloc(sizeof(x), 0)
#endif
static void *kzalloc(size_t size, int flags)
{
	return calloc(1, size);
}

static bool fdo_bridge_flow_ok(int bridge, int in, int out, const u8 *key,
			       u16 vid, bool filtering, u8 *port, u32 *fqid,
			       u8 *act)
{
	*port = 0x10;
	*fqid = 9;
	*act = flow_action;
	return flow_valid && fdo_bridge_offload;
}

static void fdo_port_stats_add(int ifindex, u64 rx_packets, u64 rx_bytes,
			      u64 tx_packets, u64 tx_bytes)
{
}

#include "bridge_delete.h"

struct kernel_param { void *arg; };
static int kstrtobool(const char *val, bool *enabled)
{
	if (!strcmp(val, "N"))
		*enabled = false;
	else if (!strcmp(val, "Y") || !strcmp(val, "1"))
		*enabled = true;
	else
		return -EINVAL;
	return 0;
}
#include "bridge_switch.h"

static __attribute__((unused)) int fdo_hw_b2_port_of(const char *name, u8 *port)
{
	*port = 0x10;
	return 0;
}
static __attribute__((unused)) struct net_device *dev_get_by_name(void *net,
								 const char *name)
{
	return &debug_egress;
}
static __attribute__((unused)) void dev_put(struct net_device *dev) {}
static __attribute__((unused)) int fdo_hw_resolve_oif_fqid(int ifindex, u32 *fqid,
							  bool create)
{
	*fqid = 9;
	return 0;
}
static __attribute__((unused)) int fman_pcd_fe_flow_del(struct fman *fm, u8 port,
							const u8 *key, u8 len)
{
	deletes++;
	return 0;
}
#include "bridge_debug.h"

struct fdo_bridge_own {
	struct list_head node;
	int br_ifindex, port_ifindex;
	u8 addr[6];
	u16 vid;
};
static struct fdo_bridge_own existing_own;

static bool fdo_bridge_vid(struct net_device *br, struct net_device *in,
			   u16 tci, u16 *vid)
{
	*vid = 4;
	return true;
}
static bool br_vlan_enabled(struct net_device *br) { return false; }
static struct fdo_bridge_own *fdo_bridge_own_find(int br, int in, const u8 *sa,
						  u16 vid)
{
	return &existing_own;
}
static bool fdo_bridge_user_mac(const u8 *sa) { return false; }
static int fdo_bridge_fdb_call(unsigned long event, int in, const u8 *sa,
			       u16 vid, bool offloaded)
{
	return 0;
}

#include "bridge_admit.h"

struct work_struct { int unused; };
struct delayed_work { int unused; };
struct fdo_bridge_cand { int unused; };
static struct delayed_work fdo_bridge_age_work;
static struct fdo_bridge_cand fdo_bridge_cand[1], fdo_bridge_cand_work[1];
static unsigned int fdo_bridge_n_cand;
static int fdo_bridge_cand_lock, candidate_admits;
#define spin_lock_bh(lock) ((void)(lock))
#define spin_unlock_bh(lock) ((void)(lock))
/* bridge work runs on fdo_ctrl_wq (63f84dd2) */
struct workqueue_struct { int unused; };
static struct workqueue_struct ctrl_wq, *fdo_ctrl_wq = &ctrl_wq;
static struct net_device bridge_dev = { .ifindex = 1 };
static unsigned long bridge_age = 1000;
static int age_queues;

static struct net_device *__dev_get_by_index(int *net, int ifindex)
{
	return ifindex == bridge_dev.ifindex ? &bridge_dev : NULL;
}
static unsigned long br_get_ageing_time(struct net_device *br)
{
	return bridge_age;
}
static unsigned long clock_t_to_jiffies(unsigned long age) { return age; }
static void queue_delayed_work(struct workqueue_struct *wq, struct delayed_work *work,
			       unsigned long delay) { assert(wq == fdo_ctrl_wq); age_queues++; }
static void fdo_bridge_admit(const struct fdo_bridge_cand *candidate)
{
	candidate_admits++;
}
static void fdo_bridge_reconcile_roles(void) {}

#include "bridge_work.h"
#include "bridge_age.h"
#include "bridge_forget.h"

struct bridge_race {
	struct net_device in;
	u8 key[FMAN_PCD_FE_L2_DA_KEY_SIZE];
	int rc;
};

static void *admit_in_flight(void *arg)
{
	struct bridge_race *race = arg;

	rtnl_lock();
	mutex_lock(&fdo_bridge_lock);
	fdo_bridge_admit_key(&bridge_dev, &race->in, 3, race->key);
	mutex_unlock(&fdo_bridge_lock);
	rtnl_unlock();
	return NULL;
}

static void *disable_in_flight(void *arg)
{
	struct bridge_race *race = arg;
	struct kernel_param kp = { .arg = &fdo_bridge_offload };

	disabling = true;
	race->rc = fdo_bridge_offload_set("N", &kp);
	assert(!pthread_mutex_lock(&stage_lock));
	disable_done = true;
	assert(!pthread_cond_broadcast(&stage_changed));
	assert(!pthread_mutex_unlock(&stage_lock));
	return NULL;
}

static struct fdo_bridge_rec *new_record(u8 da)
{
	struct fdo_bridge_rec *r = calloc(1, sizeof(*r));

	assert(r);
	assert(try_module_get(THIS_MODULE));
	r->port = 0x10;
	r->key[0] = da;
	r->key[FDO_BRIDGE_K_SA] = 0x42;
	r->br_ifindex = 1;
	r->in_ifindex = 2;
	r->out_ifindex = 3;
	r->vid = 4;
	r->fqid = 9;
	r->act = 1;
	r->fe_token = 1000 + da;
	list_add_tail(&r->node, &fdo_bridge_recs);
	fdo_bridge_n_recs++;
	return r;
}

static void discard_record(struct fdo_bridge_rec *r)
{
	list_del(&r->node);
	fdo_bridge_n_recs--;
	free(r);
	module_put(THIS_MODULE);
}

static void assert_unsettled(struct fdo_bridge_rec *r, int expected_deletes)
{
	u8 key[FMAN_PCD_FE_L2_DA_KEY_SIZE];

	memcpy(key, r->key, sizeof(key));
	assert(fdo_bridge_n_recs == 1 && releases == 0);
	assert(fdo_bridge_rec_find(0x10, key) == r);
	assert(fdo_bridge_sa_in_use(1, 2, key + FDO_BRIDGE_K_SA, 4));

	/* A different FDO caller can publish the same key after recovery. */
	flow_valid = true;
	delete_result = 0;
	set_live_record(key, r->fe_token + 1);
	fdo_bridge_resync();
	assert(deletes == expected_deletes && live_present);
	assert(fdo_bridge_n_recs == 1 && releases == 0);
	assert(fdo_bridge_rec_find(0x10, key) == r);
	fdo_bridge_rec_del(r);
	assert(deletes == expected_deletes && live_present);
	/* A void port-disengage result cannot settle an earlier failed delete. */
	fdo_bridge_forget_port(0x10);
	fdo_bridge_resync();
	assert(deletes == expected_deletes && live_present);
	assert(fdo_bridge_n_recs == 1 && releases == 0);
	assert(fdo_bridge_rec_find(0x10, key) == r);
}

int main(void)
{
	static const int errors[] = { -ETIMEDOUT, -EIO, -ESHUTDOWN };
	struct net_device in = { .ifindex = 2 };
	u8 key[FMAN_PCD_FE_L2_DA_KEY_SIZE] = { 10 };
	struct fdo_bridge_rec *r;
	int before_adds;

	/* Manual debugfs records are not in the bridge withdrawal list. */
	fdo_bridge_offload = false;
	debug_direct = true;
	assert(fdo_hw_b2_l2_record("eth3", key, "eth4", true) == -EOPNOTSUPP);
	assert(!adds && !live_present);
	assert(fdo_hw_b2_l2_record("eth3", key, NULL, false) == -EOPNOTSUPP);
	assert(!deletes);
	fdo_bridge_offload = true;
	assert(fdo_hw_b2_l2_record("eth3", key, "eth4", true) == -EOPNOTSUPP);
	assert(!adds && !live_present);
	debug_direct = false;

	key[FDO_BRIDGE_K_SA] = 0x42;
	flow_valid = true;
	assert(list_empty(&fdo_bridge_recs));
	module_get_allowed = false;
	before_adds = adds;
	fdo_bridge_admit_key(&bridge_dev, &in, 3, key);
	assert(adds == before_adds && !fdo_bridge_n_recs && !module_refs);
	module_get_allowed = true;

	add_result = -ENOMEM;
	fdo_bridge_admit_key(&bridge_dev, &in, 3, key);
	assert(adds == before_adds + 1 && !fdo_bridge_n_recs && !module_refs);
	add_result = 0;
	fdo_bridge_admit_key(&bridge_dev, &in, 3, key);
	r = fdo_bridge_rec_find(0x10, key);
	assert(r && live_present && module_refs == 1);
	delete_result = -ETIMEDOUT;
	assert(fdo_bridge_rec_del(r) == -ETIMEDOUT);
	fdo_bridge_forget_port(0x10);
	assert(r->unsettled && !r->dead && live_present && module_refs == 1);
	delete_result = 0;
	discard_record(r);
	live_present = false;
	assert(!module_refs);
	adds = deletes = releases = freed = 0;
	next_token = 1;
	flow_valid = false;

	r = new_record(1);

	hw_available = false;
	fdo_bridge_rec_del(r);
	hw_available = true;
	assert_unsettled(r, 0);
	discard_record(r);

	r = new_record(2);
	l2_available = false;
	l2_tearing_down = false;
	fdo_bridge_rec_del(r);
	l2_available = true;
	assert_unsettled(r, 0);
	discard_record(r);

	/* T1(c): delete racing a clean port disengage must defer (-EAGAIN) rather
	 * than permanently poisoning the record as unsettled before forget_port. */
	r = new_record(2);
	l2_available = false;
	l2_tearing_down = true;
	assert(fdo_bridge_rec_del(r) == -EAGAIN);
	assert(!r->unsettled && !r->dead && fdo_bridge_n_recs == 1 && module_refs == 1);
	fdo_bridge_forget_port(0x10);
	l2_tearing_down = false;
	l2_available = true;
	assert(r->dead && !r->unsettled);
	fdo_bridge_resync();
	assert(fdo_bridge_n_recs == 0 && module_refs == 0);
	releases = 0;
	freed = 0;

	for (unsigned int i = 0; i < sizeof(errors) / sizeof(errors[0]); i++) {
		r = new_record(3 + i);
		delete_result = errors[i];
		fdo_bridge_rec_del(r);
		assert_unsettled(r, i + 1);
		discard_record(r);
	}
	live_present = false;

	/* An SA stays owned until its final record is removed. */
	r = new_record(7);
	struct fdo_bridge_rec *other = new_record(8);
	fdo_bridge_rec_del(r);
	assert(fdo_bridge_n_recs == 1 && releases == 0);
	fdo_bridge_rec_del(other);
	assert(fdo_bridge_n_recs == 0 && releases == 1 && freed == 2);

	/* The existing successful-disengage bookkeeping remains unchanged. */
	r = new_record(9);
	int before = deletes;
	fdo_bridge_forget_port(0x10);
	fdo_bridge_resync();
	assert(deletes == before && fdo_bridge_n_recs == 0);
	assert(releases == 2 && freed == 3);

	/* Exhaustion and failed admission must not publish a software owner. */
	before_adds = adds;
	next_token = 0;
	fdo_bridge_admit_key(&bridge_dev, &in, 3, key);
	assert(token_errors == 1 && adds == before_adds && !fdo_bridge_n_recs);
	next_token = 2000;
	add_result = -ENOMEM;
	fdo_bridge_admit_key(&bridge_dev, &in, 3, key);
	assert(adds == before_adds + 1 && !fdo_bridge_n_recs && !live_present);
	add_result = 0;

	/* Admission, ageing and deletion carry the same nonzero FE identity. */
	assert(fdo_hw_l2_record(0x10, key, 9, 1, 4, 0, 2, true) == -EINVAL);
	assert(fdo_hw_l2_record(0x10, key, 0, 1, 4, 0, 2, false) == -EINVAL);
	/* an egress with an active CEETM DSCP map, directly or under a VLAN, stays in software */
	before_adds = adds;
	assert(fdo_hw_l2_record(0x10, key, 9, 1, 4, 77, 5, true) == -EOPNOTSUPP);
	assert(fdo_hw_l2_record(0x10, key, 9, 1, 4, 77, 6, true) == -EOPNOTSUPP);
	assert(adds == before_adds && !l2_fq_users);
	u64 packets = 999, bytes = 999;
	assert(fdo_hw_l2_record_hits(0x10, key, 0, &packets, &bytes) == -EINVAL);
	jiffies = 10;
	fdo_bridge_admit_key(&bridge_dev, &in, 3, key);
	r = fdo_bridge_rec_find(0x10, key);
	assert(r && r->fe_token == 2001 && live_token == r->fe_token);
	live_pkts = 7;
	live_bytes = 700;
	jiffies = 20;
	fdo_bridge_age_fn(NULL);
	assert(r->pkts == 7 && r->bytes == 700 && r->last_hit == 20);

	/* Legacy key-only publishers cannot replace a tokenized bridge record. */
	struct fman_pcd_fe_flow_action action = { .owner_token = 0 };
	memcpy(action.key, key, sizeof(action.key));
	mutex_lock(&hardware.lock);
	assert(fman_pcd_fe_flow_add(&fman, 0x10, &action) == -EEXIST);
	action.owner_token = fman_pcd_fe_alloc_token();
	assert(action.owner_token > r->fe_token);
	assert(!fman_pcd_fe_flow_add(&fman, 0x10, &action));
	mutex_unlock(&hardware.lock);
	live_pkts = 99;
	live_bytes = 9900;
	jiffies = 30;
	before = deletes;
	fdo_bridge_age_fn(NULL);
	assert(r->pkts == 7 && r->bytes == 700 && r->last_hit == 20 && r->unsettled);
	assert(deletes == before && live_present && releases == 2);
	assert(fdo_hw_l2_record_hits(0x10, key, r->fe_token, &packets, &bytes) == -ESTALE);
	assert(packets == 999 && bytes == 999);
	assert(live_token == action.owner_token);
	fdo_bridge_forget_port(0x10);
	fdo_bridge_rec_del(r);
	assert(deletes == before && live_present && !r->dead);
	discard_record(r);
	live_present = false;

	/* An old record cannot delete a newer identified replacement. */
	key[0] = 11;
	jiffies = 40;
	fdo_bridge_admit_key(&bridge_dev, &in, 3, key);
	r = fdo_bridge_rec_find(0x10, key);
	assert(r);
	memcpy(action.key, key, sizeof(action.key));
	action.owner_token = fman_pcd_fe_alloc_token();
	mutex_lock(&hardware.lock);
	assert(!fman_pcd_fe_flow_add(&fman, 0x10, &action));
	mutex_unlock(&hardware.lock);
	before = deletes;
	fdo_bridge_rec_del(r);
	assert(deletes == before + 1 && r->unsettled);
	assert(fdo_bridge_n_recs == 1 && releases == 2 && live_present);
	assert(live_token == action.owner_token);
	discard_record(r);
	live_present = false;

	/* Matching identity still permits normal deletion and FDB release. */
	key[0] = 12;
	jiffies = 50;
	fdo_bridge_admit_key(&bridge_dev, &in, 3, key);
	r = fdo_bridge_rec_find(0x10, key);
	assert(r && live_present && live_token == r->fe_token);
	fdo_bridge_rec_del(r);
	assert(!live_present && !fdo_bridge_n_recs && releases == 3);

	/* The VLAN switch removes only pop/push entries, synchronously. */
	r = new_record(20);
	r->act = FDO_BRIDGE_ACT_SAME;
	other = new_record(21);
	other->act = FDO_BRIDGE_ACT_POP;
	struct fdo_bridge_rec *push = new_record(22);
	push->act = FDO_BRIDGE_ACT_PUSH;
	before = deletes;
	assert(fdo_bridge_vlan_flush() == 0);
	assert(deletes == before + 2 && fdo_bridge_n_recs == 1);
	assert(fdo_bridge_rec_find(0x10, r->key) == r && !rtnl_held);
	fdo_bridge_rec_del(r);
	assert(!fdo_bridge_n_recs);

	/* An uncertain deletion retains its owner and remains an error. */
	r = new_record(23);
	r->act = FDO_BRIDGE_ACT_POP;
	set_live_record(r->key, r->fe_token);
	delete_result = -ETIMEDOUT;
	before = deletes;
	assert(fdo_bridge_vlan_flush() == -ETIMEDOUT);
	assert(deletes == before + 1 && r->unsettled && live_present);
	delete_result = 0;
	assert(fdo_bridge_vlan_flush() == -EBUSY);
	assert(deletes == before + 1 && r->unsettled && live_present);
	fdo_bridge_ready = false;
	assert(fdo_bridge_vlan_flush() == -ESHUTDOWN && r->unsettled);
	fdo_bridge_ready = true;
	discard_record(r);
	live_present = false;
	fdo_bridge_ready = false;
	assert(fdo_bridge_vlan_flush() == 0);
	fdo_bridge_ready = true;

	/* The bridge switch withdraws unchanged and VLAN-edit records alike. */
	r = new_record(25);
	r->act = FDO_BRIDGE_ACT_SAME;
	other = new_record(26);
	other->act = FDO_BRIDGE_ACT_POP;
	before = deletes;
	assert(fdo_bridge_flush_all() == 0);
	assert(deletes == before + 2 && !fdo_bridge_n_recs && !module_refs);

	/* An unsettled record prevents a partial all-record withdrawal. */
	r = new_record(27);
	other = new_record(28);
	r->unsettled = true;
	before = deletes;
	assert(fdo_bridge_flush_all() == -EBUSY);
	assert(deletes == before && fdo_bridge_n_recs == 2);
	fdo_bridge_ready = false;
	assert(fdo_bridge_flush_all() == -ESHUTDOWN && !rtnl_held);
	fdo_bridge_ready = true;
	discard_record(r);
	discard_record(other);
	fdo_bridge_ready = false;
	assert(fdo_bridge_flush_all() == 0 && !rtnl_held);
	fdo_bridge_ready = true;

	r = new_record(29);
	r->act = FDO_BRIDGE_ACT_SAME;
	set_live_record(r->key, r->fe_token);
	delete_result = -ETIMEDOUT;
	before = deletes;
	assert(fdo_bridge_flush_all() == -ETIMEDOUT);
	assert(r->unsettled && live_present && deletes == before + 1);
	delete_result = 0;
	assert(fdo_bridge_flush_all() == -EBUSY && deletes == before + 1);
	discard_record(r);
	live_present = false;

	/* Pausing admission must not pause stale-record revalidation. */
	r = new_record(24);
	r->act = FDO_BRIDGE_ACT_SAME;
	set_live_record(r->key, r->fe_token);
	flow_valid = false;
	fdo_bridge_n_cand = 1;
	before = deletes;
	int kicks = bridge_kicks;
	fdo_bridge_vlan_pause();
	fdo_bridge_work_fn(NULL);
	assert(!fdo_bridge_n_recs && !live_present && deletes == before + 1);
	assert(bridge_kicks == kicks + 1);
	assert(fdo_bridge_n_cand == 1 && !candidate_admits);
	fdo_bridge_vlan_resume();
	fdo_bridge_work_fn(NULL);
	assert(!fdo_bridge_n_cand && candidate_admits == 1);

	/* Ageing and periodic resync remain active while admission is paused. */
	r = new_record(25);
	r->act = FDO_BRIDGE_ACT_SAME;
	set_live_record(r->key, r->fe_token);
	flow_valid = true;
	flow_action = FDO_BRIDGE_ACT_SAME;
	live_pkts = 8;
	jiffies = 60;
	fdo_bridge_n_cand = 1;
	int admits = candidate_admits;
	before = age_queues;
	fdo_bridge_vlan_pause();
	fdo_bridge_work_fn(NULL);
	assert(fdo_bridge_n_recs == 1 && live_present);
	assert(age_queues == before + 1);
	assert(fdo_bridge_n_cand == 1 && candidate_admits == admits);
	before = age_queues;
	fdo_bridge_age_fn(NULL);
	assert(fdo_bridge_n_recs == 1 && live_present && r->last_hit == 60);
	assert(age_queues == before + 1);
	flow_valid = false;
	before = deletes;
	fdo_bridge_age_fn(NULL);
	assert(!fdo_bridge_n_recs && !live_present && deletes == before + 1);
	fdo_bridge_vlan_resume();
	fdo_bridge_work_fn(NULL);
	assert(!fdo_bridge_n_cand && candidate_admits == admits + 1);

	/* A failed paused resync keeps the owner and does not retry deletion. */
	r = new_record(26);
	r->act = FDO_BRIDGE_ACT_SAME;
	set_live_record(r->key, r->fe_token);
	delete_result = -ETIMEDOUT;
	before = deletes;
	fdo_bridge_vlan_pause();
	fdo_bridge_work_fn(NULL);
	assert(r->unsettled && live_present && deletes == before + 1);
	delete_result = 0;
	fdo_bridge_age_fn(NULL);
	assert(r->unsettled && live_present && deletes == before + 1);
	fdo_bridge_vlan_resume();
	discard_record(r);
	live_present = false;
	assert(!module_refs);

	/* Disable waits for an admission already past its switch check. */
	struct bridge_race race = { .in = { .ifindex = 2 } };
	pthread_t publisher, disabler;
	bool waited;

	race.key[0] = 30;
	race.key[FDO_BRIDGE_K_SA] = 0x42;
	flow_valid = true;
	flow_action = FDO_BRIDGE_ACT_SAME;
	block_hardware_add = true;
	assert(!pthread_create(&publisher, NULL, admit_in_flight, &race));
	assert(!pthread_mutex_lock(&stage_lock));
	while (!hardware_add_entered)
		assert(!pthread_cond_wait(&stage_changed, &stage_lock));
	assert(!pthread_mutex_unlock(&stage_lock));
	assert(!pthread_create(&disabler, NULL, disable_in_flight, &race));
	assert(!pthread_mutex_lock(&stage_lock));
	while (!disable_waiting && !disable_done)
		assert(!pthread_cond_wait(&stage_changed, &stage_lock));
	waited = disable_waiting;
	release_hardware_add = true;
	assert(!pthread_cond_broadcast(&stage_changed));
	assert(!pthread_mutex_unlock(&stage_lock));
	assert(!pthread_join(publisher, NULL));
	assert(!pthread_join(disabler, NULL));
	assert(waited && !race.rc && !fdo_bridge_offload);
	assert(!fdo_bridge_n_recs && !live_present && !module_refs);

	puts("bridge identity: admission, ageing, replacement and failure containment pass");
	return 0;
}
