/* Host mocks for fdo.ko's retained FE-delete owner and G3 global revocation. */
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
#define READ_ONCE(x) (x)
typedef struct { int counter; } atomic_t;
#define ATOMIC_INIT(v) { (v) }
static void atomic_inc(atomic_t *a) { a->counter++; }
static int atomic_read(const atomic_t *a) { return a->counter; }
static void atomic_set(atomic_t *a, int v) { a->counter = v; }

struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(n) struct list_head n = { &(n), &(n) }
static bool list_empty(const struct list_head *h) { return h->next == h; }
static void list_add_tail(struct list_head *e, struct list_head *h)
{
	e->prev = h->prev;
	e->next = h;
	h->prev->next = e;
	h->prev = e;
}
static void list_del(struct list_head *e)
{
	e->prev->next = e->next;
	e->next->prev = e->prev;
}
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define list_entry(p, t, m) container_of(p, t, m)
#define list_for_each_entry_safe(pos, n, head, m)                           \
	for (pos = list_entry((head)->next, typeof(*pos), m),               \
	     n = list_entry(pos->m.next, typeof(*pos), m);                  \
	     &pos->m != (head);                                             \
	     pos = n, n = list_entry(n->m.next, typeof(*n), m))
#define list_for_each_entry(pos, head, m)                                  \
	for (pos = list_entry((head)->next, typeof(*pos), m);               \
	     &pos->m != (head);                                             \
	     pos = list_entry(pos->m.next, typeof(*pos), m))

struct mutex { pthread_mutex_t native; bool held; pthread_t owner; };
#define DEFINE_MUTEX(n) struct mutex n = { .native = PTHREAD_MUTEX_INITIALIZER }
#define lockdep_assert_held(m) \
	assert((m)->held && pthread_equal((m)->owner, pthread_self()))
static pthread_mutex_t event_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t event_cond = PTHREAD_COND_INITIALIZER;
static struct mutex *watched_mutex;
static bool watched_waiting;

static void mutex_lock(struct mutex *m)
{
	int rc;

	if (m == watched_mutex) {
		rc = pthread_mutex_trylock(&m->native);
		if (rc == EBUSY) {
			assert(!pthread_mutex_lock(&event_lock));
			watched_waiting = true;
			assert(!pthread_cond_broadcast(&event_cond));
			assert(!pthread_mutex_unlock(&event_lock));
			rc = pthread_mutex_lock(&m->native);
		}
	} else {
		rc = pthread_mutex_lock(&m->native);
	}
	assert(rc == 0);
	m->held = true;
	m->owner = pthread_self();
}
static void mutex_unlock(struct mutex *m)
{
	lockdep_assert_held(m);
	m->held = false;
	assert(pthread_mutex_unlock(&m->native) == 0);
}
static struct mutex *owner_guard;
static bool pause_delete, pause_add, operation_waiting, operation_release;
static bool other_started;

static void pause_operation(void)
{
	assert(pthread_mutex_lock(&event_lock) == 0);
	operation_waiting = true;
	assert(pthread_cond_broadcast(&event_cond) == 0);
	while (!operation_release)
		assert(pthread_cond_wait(&event_cond, &event_lock) == 0);
	assert(pthread_mutex_unlock(&event_lock) == 0);
}

#define pr_info_ratelimited(...) do { } while (0)
#define pr_warn_ratelimited(...) do { warning_count++; } while (0)
#define pr_err_ratelimited(...) do { } while (0)
#define pr_err(...) do { } while (0)
#define pr_info(...) do { } while (0)
#define fdo_pr_info(...) printf(__VA_ARGS__)
#define GFP_KERNEL 0
#define GFP_ATOMIC 0
#define rcu_read_lock() do { } while (0)
#define rcu_read_unlock() do { } while (0)

#define THIS_MODULE NULL
static int module_refs;
static bool module_get_allowed = true;
static bool try_module_get(void *module)
{
	if (!module_get_allowed)
		return false;
	module_refs++;
	return true;
}
static void module_put(void *module)
{
	assert(module_refs > 0);
	module_refs--;
}

static int alloc_fail, live_allocs;
static unsigned int warning_count;
static bool allocator_expect_lock = true;
/* Linux 7.x typed allocators (kzalloc_obj & co.) over the mock kzalloc. */
#ifndef kzalloc_obj
#define kzalloc_obj(x, ...) kzalloc(sizeof(x), 0)
#define kzalloc_objs(x, n, ...) kzalloc(sizeof(x) * (n), 0)
#define kmalloc_obj(x, ...) kzalloc(sizeof(x), 0)
#endif
static void *kzalloc(size_t n, int gfp)
{
	void *p;

	if (allocator_expect_lock) {
		assert(owner_guard);
		lockdep_assert_held(owner_guard);
	}
	if (alloc_fail)
		return NULL;
	p = calloc(1, n);
	live_allocs++;
	return p;
}
static void kfree(void *p)
{
	if (p)
		live_allocs--;
	free(p);
}

#define FDO_FE_KEY_SIZE_DUAL 50
struct fman { int unused; };
struct fman_pcd_fe_flow_action {
	u8 key[FDO_FE_KEY_SIZE_DUAL];
	u64 owner_token;
};
static struct fman the_fman;
static struct fman *fman_ptr = &the_fman;
static struct fman *fdo_hw_get_fman(void) { return fman_ptr; }

#define FDO_FLOW_L3_IPV4 0
#define FDO_FLOW_L3_IPV6 1
#define FDO_NATF_SNAT 1
#define FDO_VLANF_POP 1
#define FDO_VLANF_PUSH 2
#define FDO_VLANF_PPPOE_STRIP 4
#define FDO_VLANF_PPPOE_INSERT 8
#define FDO_IPSEC_OH_PORT 0x05
#define FDO_MAX_BOND_PEERS 4
struct fdo_pppoe_info {
	u16 sid, vid;
	int ifindex, session_ifindex;
	u8 peer_mac[6], src_mac[6];
};
struct fdo_flow_key {
	u8 port_id;
	u8 id;
	u8 l3_proto;
	u8 nat_flags;
	u8 vlan_edit_flags;
	u8 table_idx, n_bond_peers;
	u8 bond_peer_pids[FDO_MAX_BOND_PEERS];
	u8 bond_peer_tidx[FDO_MAX_BOND_PEERS];
	u32 bond_peer_iifs[FDO_MAX_BOND_PEERS];
	u32 iif, nh_ifindex, oif_phys_ifindex, phys_iif, logical_iif;
	u32 br_iif, br_oif;
	u16 egress_mtu;
	u64 xfrm_id, in_xfrm_id, xfrm_policy_epoch;
	u16 in_xfrm_tag;
	struct fdo_pppoe_info pppoe_session;
};
static bool fdo_xfrm_id_live(u64 id) { return true; }
static bool fdo_xfrm_in_id_live(u64 id) { return true; }
static u64 xfrm_fwd_policy_epoch(void) { return 1; }
static int fdo_xfrm_in_flow_check(u64 id, u16 tag, u64 policy_epoch) { return 0; }
static void fdo_fe_build_key_dual(const struct fdo_flow_key *key,
				  u8 k[FDO_FE_KEY_SIZE_DUAL])
{
	memset(k, 0, FDO_FE_KEY_SIZE_DUAL);
	k[0] = key->id;
}

struct fdo_flow_pending {
	struct list_head node;
	u64 cookie;
	struct fdo_flow_key key;
	u32 oif, action_flags;
	int egress_ifindex, ingress_ifindex, pppoe_session_ifindex;
	u32 dst_ip;
	u64 generation, vlan_epoch, pppoe_epoch, nat44_epoch;
	u64 pppoe_session_epoch, policy_epoch, neigh_epoch;
};
static LIST_HEAD(fdo_flow_pending_list);
static struct mutex fdo_flow_pending_lock = {
	.native = PTHREAD_MUTEX_INITIALIZER,
};
static unsigned int fdo_flow_pending_count;
#define spin_lock_bh(m) mutex_lock(m)
#define spin_unlock_bh(m) mutex_unlock(m)
#define DEFINE_SPINLOCK(n) DEFINE_MUTEX(n)

/* Per-key (k[0]) delete outcome and call count. */
static int del_rc[256], del_calls[256], add_calls;
static bool replacement_present[256];
static u64 replacement_token[256];
static void (*before_fe_delete)(void);
static int fman_pcd_fe_flow_del_identified(struct fman *fm, u8 port, u8 *k,
					   u8 len, u64 token)
{
	assert(fm == &the_fman);
	assert(len == FDO_FE_KEY_SIZE_DUAL);
	assert(owner_guard);
	lockdep_assert_held(owner_guard);
	if (before_fe_delete)
		before_fe_delete();
	del_calls[k[0]]++;
	if (pause_delete && k[0] == 3)
		pause_operation();
	if (!token)
		return -EINVAL;
	if (del_rc[k[0]])
		return del_rc[k[0]];
	if (replacement_present[k[0]] && replacement_token[k[0]] != token)
		return -ESTALE;
	replacement_present[k[0]] = false;
	return 0;
}

static int fman_pcd_fe_flow_add(struct fman *fm, u8 port,
				const struct fman_pcd_fe_flow_action *action)
{
	assert(fm == &the_fman);
	assert(owner_guard);
	lockdep_assert_held(owner_guard);
	add_calls++;
	if (pause_add && action->key[0] == 4)
		pause_operation();
	replacement_present[action->key[0]] = true;
	replacement_token[action->key[0]] = action->owner_token;
	return 0;
}
static int fdo_fe_flow_remove(const struct fdo_flow_key *key, u64 fe_token)
{
	u8 k[FDO_FE_KEY_SIZE_DUAL];

	fdo_fe_build_key_dual(key, k);
	return fman_pcd_fe_flow_del_identified(fdo_hw_get_fman(), key->port_id, k,
					       FDO_FE_KEY_SIZE_DUAL, fe_token);
}

#include "fdo_fe_orphan_body.h"

struct fdo_flow {
	struct fdo_flow_key key;
	u64 cookie;
	u64 fe_token;
	u64 generation;
	bool hw_backed;
	int hw_fallback_rc;	/* why a software-fallback record has no FE entry */
};
struct fdo_flow_table { atomic_t num_hw_backed; };
static struct fdo_flow_table flush_table;
static struct fdo_flow flush_flow;
static bool flush_owner_present;
static u64 current_generation;
static bool generation_tombstoned;
static unsigned int pending_drops, generation_releases;
static int delete_calls_at_removal, sw_removals, sw_remove_result;
static DEFINE_MUTEX(fdo_flow_lifecycle_lock);
static bool vlan_armed;
static bool fdo_hw_vlan_offload_armed(void) { return vlan_armed; }
static bool pppoe_armed;
static bool fdo_hw_pppoe_offload_armed(void) { return pppoe_armed; }
static u64 fdo_vlan_pending_epoch, fdo_pppoe_pending_epoch;

static int fdo_flow_pending_invalidate(u64 *epoch, u8 flags)
{
	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	assert((epoch == &fdo_vlan_pending_epoch &&
		flags == (FDO_VLANF_POP | FDO_VLANF_PUSH)) ||
	       (epoch == &fdo_pppoe_pending_epoch &&
		flags == (FDO_VLANF_PPPOE_STRIP | FDO_VLANF_PPPOE_INSERT)));
	++*epoch;
	return 0;
}

static bool fdo_flow_gen_is_current(struct fdo_flow_table *t, u64 cookie,
				    u64 generation)
{
	assert(t == &flush_table);
	return cookie == flush_flow.cookie && generation &&
	       generation == current_generation && !generation_tombstoned;
}
static bool fdo_flow_gen_tombstone_if_current(struct fdo_flow_table *t,
					       u64 cookie, u64 generation)
{
	assert(t == &flush_table);
	if (cookie != flush_flow.cookie || !generation ||
	    generation != current_generation || generation_tombstoned)
		return false;
	generation_tombstoned = true;
	return true;
}
static void fdo_flow_gen_release(struct fdo_flow_table *t, u64 cookie,
				 u64 generation)
{
	assert(t == &flush_table && cookie == flush_flow.cookie);
	assert(generation == current_generation && generation_tombstoned);
	generation_releases++;
	current_generation = 0;
	generation_tombstoned = false;
}
static bool fdo_flow_pending_drop_cookie(u64 cookie, u64 generation)
{
	assert(cookie == flush_flow.cookie && generation == current_generation);
	pending_drops++;
	return true;
}
static struct fdo_flow *fdo_flow_lookup(struct fdo_flow_table *t, u64 cookie)
{
	assert(t == &flush_table);
	return flush_owner_present && cookie == flush_flow.cookie ?
	       &flush_flow : NULL;
}

static int fdo_flow_remove_owned_identified(struct fdo_flow_table *t, u64 cookie,
					    u64 gen, u64 fe_token);
#include "fdo_fe_owner_status.h"

static struct fdo_flow_table *fdo_flow_default_table(void)
{
	return &flush_table;
}
static int fdo_flow_walk(struct fdo_flow_table *t,
			 int (*collect)(struct fdo_flow *, void *), void *arg)
{
	assert(t == &flush_table);
	return flush_owner_present ? collect(&flush_flow, arg) : 0;
}
static int fdo_flow_walk_resched(struct fdo_flow_table *t,
				 int (*collect)(struct fdo_flow *, void *), void *arg,
				 struct mutex *removal_lock)
{
	lockdep_assert_held(removal_lock);
	return fdo_flow_walk(t, collect, arg);
}
static void cond_resched(void) { }
static int fdo_flow_remove_owned_identified(struct fdo_flow_table *t, u64 cookie,
					    u64 gen, u64 fe_token)
{
	assert(t == &flush_table && cookie == flush_flow.cookie);
	assert(gen == flush_flow.generation && flush_owner_present);
	assert(fe_token == flush_flow.fe_token);
	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	if (sw_remove_result)
		return sw_remove_result;
	delete_calls_at_removal = del_calls[flush_flow.key.id];
	sw_removals++;
	flush_owner_present = false;
	if (flush_flow.hw_backed)
		atomic_set(&t->num_hw_backed, 0);
	return 0;
}

static u64 fdo_pppoe_session_snapshot(void) { return 0; }
static int fdo_pppoe_session_finish_withdrawal(u64 epoch)
{
	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	return 0;
}

static bool nat44_armed, nat66_armed, fdo_ipv6_hw_frag;
static bool fdo_hw_nat44_offload_armed(void) { return nat44_armed; }
static bool fdo_hw_nat66_offload_armed(void) { return nat66_armed; }
static int fdo_flow_pending_invalidate_nat44(void)
{
	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	return 0;
}
#define NFPROTO_IPV6 10
enum { FLOW_OFFLOAD_DIR_ORIGINAL = 0, FLOW_OFFLOAD_DIR_REPLY = 1, FLOW_OFFLOAD_DIR_MAX = 2 };
struct flow_offload_tuple { u8 l3proto; };
struct flow_offload_tuple_rhash { struct flow_offload_tuple tuple; };
struct flow_offload { struct flow_offload_tuple_rhash tuplehash[FLOW_OFFLOAD_DIR_MAX]; };
struct net { int id; };
static struct net init_net;
static int nf_fence_depth;
static int nf_fence_rcu_syncs;
static int nf_fence_depth_at_revoke;
static void nf_flow_table_fence_begin(void) { nf_fence_depth++; }
static void nf_flow_table_fence_end(void)
{
	assert(nf_fence_depth > 0);
	nf_fence_depth--;
}
static void synchronize_rcu(void)
{
	if (nf_fence_depth > 0)
		nf_fence_rcu_syncs++;
}
static int nf_flow_table_revoke_match(struct net *net,
				      bool (*match)(const struct flow_offload *, void *),
				      void *data, bool wait_hw,
				      unsigned int *unresolved_out)
{
	(void)net; (void)match; (void)data;
	assert(!fdo_flow_lifecycle_lock.held);
	if (wait_hw) {
		nf_fence_depth_at_revoke = nf_fence_depth;
		assert(nf_fence_depth > 0);
		assert(nf_fence_rcu_syncs > 0);
	}
	if (unresolved_out)
		*unresolved_out = 0;
	return 0;
}

#include "fdo_fe_flush_body.h"
#include "fdo_fe_nat_frag_flush_body.h"

/* G3 fixture has one tracked owner and a successful software-only sweep. */
struct xarray { unsigned long cookie; };
static struct xarray fdo_flow_owner_block;
#define xa_for_each(xa, index, entry) \
	for ((index) = (xa)->cookie; (index) && ((entry) = (xa)); (index) = 0)
static void xa_erase(struct xarray *xa, unsigned long cookie)
{
	assert(xa->cookie == cookie);
	xa->cookie = 0;
}
static u64 fdo_flow_gen_current(struct fdo_flow_table *t, u64 cookie)
{
	assert(t == &flush_table && cookie == flush_flow.cookie);
	return current_generation;
}

#define U32_MAX UINT32_MAX
#define U64_MAX UINT64_MAX
#define EXPORT_SYMBOL_GPL(sym)
enum fdo_g3_subsys { FDO_G3_FIB, FDO_G3_DEV, FDO_G3_FDB };
struct sk_buff;
struct genl_info;

static unsigned int pending_drains, sw_sweeps;
static void fdo_flow_pending_drain_all(void)
{
	assert(nf_fence_depth == 1 && nf_fence_rcu_syncs > 0);
	pending_drains++;
}
static int nf_flow_table_revoke_all(struct net *net, bool wait_hw,
				    unsigned int *unresolved)
{
	assert(net == &init_net && wait_hw);
	sw_sweeps++;
	assert(pending_drains == sw_sweeps);
	return nf_flow_table_revoke_match(net, NULL, NULL, wait_hw, unresolved);
}
static int dpaa_wgfp_policy_revoke(void) { return 0; }
static int __attribute__((unused)) fdo_mc_policy_revoke(void) { return 0; }

#include "fdo_fe_g3_body.h"

static void check_g3_fenced_before_delete(void)
{
	assert(sw_sweeps == 1 && nf_fence_depth == 1);
	assert(fdo_flow_policy_admission_fenced());
	assert(fdo_policy_epoch_snapshot(NULL) == -EAGAIN);
}

static void check_g3_flush_flows(bool fail_delete)
{
	const u8 id = 16;
	u64 before, after;
	u8 state;
	u32 unresolved;

	flush_flow = (struct fdo_flow) {
		.key = { .port_id = 0x10, .id = id, .nat_flags = FDO_NATF_SNAT },
		.cookie = 16, .fe_token = 160, .generation = 4,
		.hw_backed = true,
	};
	flush_owner_present = true;
	current_generation = flush_flow.generation;
	fdo_flow_owner_block.cookie = flush_flow.cookie;
	atomic_set(&flush_table.num_hw_backed, 1);
	replacement_present[id] = true;
	replacement_token[id] = flush_flow.fe_token;
	del_rc[id] = fail_delete ? -ETIMEDOUT : 0;
	allocator_expect_lock = false;
	before_fe_delete = check_g3_fenced_before_delete;

	assert(fdo_policy_epoch_snapshot(&before) == 0);
	assert(fdo_genl_flush_flows_doit(NULL, NULL) == (fail_delete ? -EBUSY : 0));
	assert(sw_sweeps == 1 && del_calls[id] == 1 && pending_drops == 1);
	assert(nf_fence_depth_at_revoke == 1);
	fdo_policy_get_telemetry(&after, &state, &unresolved);
	assert(after > before && !fdo_policy_epoch_is_current(before));

	if (!fail_delete) {
		assert(state == FDO_REVOKE_RETIRED && unresolved == 0);
		assert(!replacement_present[id] && !flush_owner_present);
		assert(!fdo_flow_owner_block.cookie && generation_releases == 1);
		assert(nf_fence_depth == 0 && !fdo_flow_policy_admission_fenced());
		assert(fdo_policy_epoch_snapshot(NULL) == 0);
	} else {
		struct fdo_fe_orphan *orphan;
		struct fman_pcd_fe_flow_action action = { .owner_token = 161 };

		assert(state == FDO_REVOKE_UNRESOLVED && unresolved > 0);
		assert(nf_fence_depth == 1 && fdo_flow_policy_admission_fenced());
		assert(fdo_policy_epoch_snapshot(NULL) == -EBUSY);
		assert(replacement_present[id] && replacement_token[id] == flush_flow.fe_token);
		assert(flush_owner_present && generation_tombstoned && !sw_removals);
		assert(fdo_flow_owner_block.cookie == flush_flow.cookie && !generation_releases);
		assert(fdo_fe_orphan_count == 1 && module_refs == 1);
		orphan = list_entry(fdo_fe_orphans.next, struct fdo_fe_orphan, node);
		assert(orphan->cookie == flush_flow.cookie && orphan->fe_token == flush_flow.fe_token);
		assert(orphan->port_id == flush_flow.key.port_id);
		fdo_fe_build_key_dual(&flush_flow.key, action.key);
		assert(!memcmp(orphan->k, action.key, sizeof(orphan->k)));
		assert(fdo_fe_flow_publish(&the_fman, flush_flow.key.port_id, action.key, &action) == -EBUSY);
		assert(!add_calls);

		/* Removing the injected error isn't settlement of the retained owner. */
		del_rc[id] = 0;
		assert(fdo_genl_flush_flows_doit(NULL, NULL) == -EBUSY);
		fdo_policy_get_telemetry(NULL, &state, &unresolved);
		assert(state == FDO_REVOKE_UNRESOLVED && unresolved > 0);
		assert(sw_sweeps == 2 && del_calls[id] == 1 && fdo_fe_orphan_count == 1);
		assert(nf_fence_depth == 1 && fdo_flow_policy_admission_fenced());
		assert(fdo_policy_epoch_snapshot(NULL) == -EBUSY);
		assert(!fdo_policy_epoch_is_current(after));

		/* Fixture disposal only; not a reconciliation or restart test. */
		fdo_fe_orphan_exit();
		fdo_policy_revoke_exit();
	}
	assert(!live_allocs && !module_refs);
	printf("g3-%s-delete: OK\n", fail_delete ? "failed" : "clean");
}

static int collect_flush_flow(struct fdo_flow *f, void *arg)
{
	struct fdo_flush_victim *v = calloc(1, sizeof(*v));

	assert(v);
	live_allocs++;
	v->cookie = f->cookie;
	v->fe_token = f->fe_token;
	v->generation = f->generation;
	v->hw_backed = f->hw_backed;
	v->key = f->key;
	list_add_tail(&v->node, arg);
	return 0;
}

static void key_bytes(u8 id, u8 k[FDO_FE_KEY_SIZE_DUAL])
{
	struct fdo_flow_key key = { .port_id = 0x10, .id = id };

	fdo_fe_build_key_dual(&key, k);
}

struct concurrent_case {
	struct fdo_flow_key key;
	u8 bytes[FDO_FE_KEY_SIZE_DUAL];
	struct fman_pcd_fe_flow_action action;
	int remove_rc, publish_rc;
};

static void *remove_thread(void *arg)
{
	struct concurrent_case *c = arg;

	if (pause_add) {
		assert(pthread_mutex_lock(&event_lock) == 0);
		other_started = true;
		assert(pthread_cond_broadcast(&event_cond) == 0);
		assert(pthread_mutex_unlock(&event_lock) == 0);
	}
	c->remove_rc = fdo_fe_flow_remove_retain(&c->key, c->key.id,
						 100 + c->key.id, "race");
	return NULL;
}

static void *publish_thread(void *arg)
{
	struct concurrent_case *c = arg;

	if (pause_delete) {
		assert(pthread_mutex_lock(&event_lock) == 0);
		other_started = true;
		assert(pthread_cond_broadcast(&event_cond) == 0);
		assert(pthread_mutex_unlock(&event_lock) == 0);
	}
	c->publish_rc = fdo_fe_flow_publish(&the_fman, c->key.port_id,
					    c->bytes, &c->action);
	return NULL;
}

static void check_interleaving(u8 id, bool delete_first)
{
	struct concurrent_case c = { .key = { .port_id = 0x10, .id = id } };
	pthread_t first, second;
	int before = add_calls;

	key_bytes(id, c.bytes);
	memcpy(c.action.key, c.bytes, sizeof(c.bytes));
	c.action.owner_token = 200 + id;
	del_rc[id] = -ETIMEDOUT;
	pause_delete = delete_first;
	pause_add = !delete_first;
	operation_waiting = operation_release = other_started = false;
	assert(pthread_create(&first, NULL,
			      delete_first ? remove_thread : publish_thread, &c) == 0);
	assert(pthread_mutex_lock(&event_lock) == 0);
	while (!operation_waiting)
		assert(pthread_cond_wait(&event_cond, &event_lock) == 0);
	assert(pthread_mutex_unlock(&event_lock) == 0);
	assert(pthread_create(&second, NULL,
			      delete_first ? publish_thread : remove_thread, &c) == 0);
	assert(pthread_mutex_lock(&event_lock) == 0);
	while (!other_started)
		assert(pthread_cond_wait(&event_cond, &event_lock) == 0);
	assert(pthread_mutex_trylock(&fdo_fe_orphan_lock.native) == EBUSY);
	operation_release = true;
	assert(pthread_cond_broadcast(&event_cond) == 0);
	assert(pthread_mutex_unlock(&event_lock) == 0);
	assert(pthread_join(first, NULL) == 0);
	assert(pthread_join(second, NULL) == 0);
	assert(c.remove_rc == -EAGAIN);
	assert(c.publish_rc == (delete_first ? -EBUSY : 0));
	assert(add_calls == before + !delete_first);
	pause_delete = pause_add = false;
}

static void *vlan_inflight_publisher(void *arg)
{
	mutex_lock(&fdo_flow_lifecycle_lock);
	pause_operation();
	flush_owner_present = true;
	replacement_present[flush_flow.key.id] = true;
	replacement_token[flush_flow.key.id] = flush_flow.fe_token;
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return NULL;
}

static void *vlan_flush_thread(void *arg)
{
	int *result = arg;

	assert(pthread_mutex_lock(&event_lock) == 0);
	other_started = true;
	assert(pthread_cond_broadcast(&event_cond) == 0);
	assert(pthread_mutex_unlock(&event_lock) == 0);
	*result = fdo_flow_vlan_flush();
	return NULL;
}

static void check_vlan_flush(void)
{
	pthread_t publisher, flusher;
	int result = -1;

	flush_flow = (struct fdo_flow) {
		.key = { .port_id = 0x40, .id = 9,
			 .vlan_edit_flags = FDO_VLANF_POP },
		.cookie = 9, .fe_token = 90, .generation = 2,
		.hw_backed = true,
	};
	flush_owner_present = false;
	current_generation = 2;
	generation_tombstoned = false;
	allocator_expect_lock = false;
	operation_waiting = operation_release = other_started = false;
	assert(pthread_create(&publisher, NULL, vlan_inflight_publisher, NULL) == 0);
	assert(pthread_mutex_lock(&event_lock) == 0);
	while (!operation_waiting)
		assert(pthread_cond_wait(&event_cond, &event_lock) == 0);
	assert(pthread_mutex_unlock(&event_lock) == 0);
	vlan_armed = false;
	assert(pthread_create(&flusher, NULL, vlan_flush_thread, &result) == 0);
	assert(pthread_mutex_lock(&event_lock) == 0);
	while (!other_started)
		assert(pthread_cond_wait(&event_cond, &event_lock) == 0);
	assert(pthread_mutex_trylock(&fdo_flow_lifecycle_lock.native) == EBUSY);
	assert(!del_calls[9]);
	operation_release = true;
	assert(pthread_cond_broadcast(&event_cond) == 0);
	assert(pthread_mutex_unlock(&event_lock) == 0);
	assert(pthread_join(publisher, NULL) == 0);
	assert(pthread_join(flusher, NULL) == 0);
	assert(result == 0 && !flush_owner_present && !replacement_present[9]);
	assert(del_calls[9] == 1 && generation_releases == 1);

	/* A failed snapshot leaves the owner intact and a retry can withdraw it. */
	flush_flow.key.id = 10;
	flush_flow.cookie = 10;
	flush_flow.fe_token = 100;
	flush_flow.generation = 3;
	flush_owner_present = true;
	current_generation = 3;
	alloc_fail = 1;
	assert(fdo_flow_vlan_flush() == -ENOMEM);
	assert(flush_owner_present && !del_calls[10] && !generation_tombstoned);
	alloc_fail = 0;
	assert(fdo_flow_vlan_flush() == 0 && !flush_owner_present);
	assert(del_calls[10] == 1);

	/* Non-VLAN and software-only flows are not removed. */
	flush_flow.key.vlan_edit_flags = 0;
	flush_owner_present = true;
	current_generation = 4;
	assert(fdo_flow_vlan_flush() == 0 && flush_owner_present);
	flush_flow.key.vlan_edit_flags = FDO_VLANF_PUSH;
	flush_flow.hw_backed = false;
	assert(fdo_flow_vlan_flush() == 0 && flush_owner_present);
	vlan_armed = true;
	assert(fdo_flow_vlan_flush() == -EINVAL && flush_owner_present);
	vlan_armed = false;

	/* An uncertain FE unlink is surfaced and blocks a successful retry. */
	flush_flow.key.id = 11;
	flush_flow.cookie = 11;
	flush_flow.fe_token = 110;
	flush_flow.generation = 4;
	flush_flow.hw_backed = true;
	del_rc[11] = -ETIMEDOUT;
	assert(fdo_flow_vlan_flush() == -EAGAIN);
	assert(flush_owner_present && fdo_fe_orphan_count == 1 && module_refs == 1);
	assert(fdo_flow_vlan_flush() == -EBUSY);
	fdo_fe_orphan_exit();
	assert(!module_refs);
	flush_owner_present = false;
	generation_tombstoned = false;
	current_generation = 0;

	/* Ordinary flush still drops its old software owner, not the replacement. */
	flush_flow.key.id = 13;
	flush_flow.cookie = 13;
	flush_flow.fe_token = 130;
	flush_flow.generation = 5;
	flush_owner_present = true;
	current_generation = 5;
	replacement_present[13] = true;
	replacement_token[13] = 131;
	(void)__fdo_flow_flush_matching(collect_flush_flow, "superseded flush", false, NULL);
	assert(!flush_owner_present && replacement_present[13]);
	assert(del_calls[13] == 1 && !current_generation);

	/* A replacement owned outside the collected flow is not withdrawn. */
	flush_flow.key.id = 12;
	flush_flow.cookie = 12;
	flush_flow.fe_token = 120;
	flush_flow.generation = 5;
	flush_owner_present = true;
	current_generation = 5;
	replacement_present[12] = true;
	replacement_token[12] = 121;
	assert(fdo_flow_vlan_flush() == -ESTALE);
	assert(!flush_owner_present && replacement_present[12]);
	assert(del_calls[12] == 1 && !current_generation);
	assert(fdo_flow_vlan_flush() == -ESTALE);
	assert(del_calls[12] == 1 && replacement_present[12]);

	allocator_expect_lock = true;
	sw_removals = delete_calls_at_removal = 0;
	pending_drops = generation_releases = 0;
	del_calls[9] = del_calls[10] = del_calls[11] = 0;
	del_rc[11] = 0;
	assert(!live_allocs);
}

static void check_vlan_mismatch_with_sw_failure(void)
{
	flush_flow = (struct fdo_flow) {
		.key = { .port_id = 0x40, .id = 14,
			 .vlan_edit_flags = FDO_VLANF_PUSH },
		.cookie = 14, .fe_token = 140, .generation = 6,
		.hw_backed = true,
	};
	flush_owner_present = true;
	current_generation = 6;
	replacement_present[14] = true;
	replacement_token[14] = 141;
	sw_remove_result = -EIO;
	allocator_expect_lock = false;
	assert(fdo_flow_vlan_flush() == -EIO);
	assert(flush_owner_present && replacement_present[14]);
	assert(del_calls[14] == 1 && generation_tombstoned);
	sw_remove_result = 0;
	assert(fdo_flow_vlan_flush() == -ESTALE);
	assert(flush_owner_present && replacement_present[14]);
	assert(del_calls[14] == 1);
}

static void *pppoe_flush_thread(void *arg)
{
	int *result = arg;

	*result = fdo_flow_pppoe_flush_sync();
	return NULL;
}

static void check_pppoe_flush(void)
{
	pthread_t publisher, flusher;
	int result = -1;

	flush_flow = (struct fdo_flow) {
		.key = { .port_id = 0x40, .id = 20,
			 .vlan_edit_flags = FDO_VLANF_PPPOE_STRIP },
		.cookie = 20, .fe_token = 200, .generation = 2,
		.hw_backed = true,
	};
	flush_owner_present = false;
	current_generation = 2;
	allocator_expect_lock = false;
	pppoe_armed = true;
	assert(fdo_flow_pppoe_flush_sync() == -EINVAL);
	pppoe_armed = false;
	operation_waiting = operation_release = watched_waiting = false;
	assert(!pthread_create(&publisher, NULL, vlan_inflight_publisher, NULL));
	assert(!pthread_mutex_lock(&event_lock));
	while (!operation_waiting)
		assert(!pthread_cond_wait(&event_cond, &event_lock));
	assert(!pthread_mutex_unlock(&event_lock));
	watched_mutex = &fdo_flow_lifecycle_lock;
	assert(!pthread_create(&flusher, NULL, pppoe_flush_thread, &result));
	assert(!pthread_mutex_lock(&event_lock));
	while (!watched_waiting)
		assert(!pthread_cond_wait(&event_cond, &event_lock));
	assert(!del_calls[20]);
	operation_release = true;
	assert(!pthread_cond_broadcast(&event_cond));
	assert(!pthread_mutex_unlock(&event_lock));
	assert(!pthread_join(publisher, NULL));
	assert(!pthread_join(flusher, NULL));
	watched_mutex = NULL;
	assert(result == 0 && !flush_owner_present && !replacement_present[20]);
	assert(del_calls[20] == 1 && generation_releases == 1);

	flush_flow.key.id = 21;
	flush_flow.key.vlan_edit_flags = FDO_VLANF_PPPOE_INSERT | FDO_VLANF_PUSH;
	flush_flow.cookie = 21;
	flush_flow.fe_token = 210;
	flush_flow.generation = 3;
	flush_owner_present = true;
	current_generation = 3;
	replacement_present[21] = true;
	replacement_token[21] = 210;
	alloc_fail = 1;
	assert(fdo_flow_pppoe_flush_sync() == -ENOMEM);
	assert(flush_owner_present && !del_calls[21] && !generation_tombstoned);
	alloc_fail = 0;
	assert(!fdo_flow_pppoe_flush_sync());
	assert(!flush_owner_present && !replacement_present[21]);

	flush_flow.key.id = 22;
	flush_flow.key.vlan_edit_flags = FDO_VLANF_POP;
	flush_flow.cookie = 22;
	flush_flow.fe_token = 220;
	flush_flow.generation = 4;
	flush_owner_present = true;
	current_generation = 4;
	assert(!fdo_flow_pppoe_flush_sync() && flush_owner_present);
	flush_flow.key.vlan_edit_flags = FDO_VLANF_PPPOE_STRIP;
	flush_flow.hw_backed = false;
	assert(!fdo_flow_pppoe_flush_sync() && !flush_owner_present);
	assert(!del_calls[22]);

	flush_flow.key.id = 23;
	flush_flow.cookie = 23;
	flush_flow.fe_token = 230;
	flush_flow.generation = 5;
	flush_flow.hw_backed = true;
	flush_owner_present = true;
	current_generation = 5;
	del_rc[23] = -ETIMEDOUT;
	assert(fdo_flow_pppoe_flush_sync() == -EAGAIN);
	assert(flush_owner_present && fdo_fe_orphan_count == 1 && module_refs == 1);
	assert(fdo_flow_pppoe_flush_sync() == -EBUSY);
	fdo_fe_orphan_exit();
	assert(!module_refs);
	flush_owner_present = false;
	generation_tombstoned = false;
	current_generation = 0;

	flush_flow.key.id = 24;
	flush_flow.cookie = 24;
	flush_flow.fe_token = 240;
	flush_flow.generation = 6;
	flush_owner_present = true;
	current_generation = 6;
	replacement_present[24] = true;
	replacement_token[24] = 241;
	assert(fdo_flow_pppoe_flush_sync() == -ESTALE);
	assert(!flush_owner_present && replacement_present[24]);
	assert(fdo_flow_pppoe_flush_sync() == -ESTALE);
	assert(del_calls[24] == 1 && replacement_present[24]);
	assert(!live_allocs);
}

static void check_pppoe_mismatch_with_sw_failure(void)
{
	flush_flow = (struct fdo_flow) {
		.key = { .port_id = 0x40, .id = 25,
			 .vlan_edit_flags = FDO_VLANF_PPPOE_INSERT },
		.cookie = 25, .fe_token = 250, .generation = 7,
		.hw_backed = true,
	};
	flush_owner_present = true;
	current_generation = 7;
	replacement_present[25] = true;
	replacement_token[25] = 251;
	sw_remove_result = -EIO;
	allocator_expect_lock = false;
	assert(fdo_flow_pppoe_flush_sync() == -EIO);
	assert(flush_owner_present && replacement_present[25]);
	assert(del_calls[25] == 1 && generation_tombstoned);
	sw_remove_result = 0;
	assert(fdo_flow_pppoe_flush_sync() == -ESTALE);
	assert(flush_owner_present && replacement_present[25]);
	assert(del_calls[25] == 1);
}

static void check_orphan_cap_scope(void)
{
	struct fdo_flow_key plain = { .port_id = 0x10, .id = 30, .l3_proto = FDO_FLOW_L3_IPV4 };
	struct fdo_flow_key vlan = {
		.port_id = 0x10, .id = 31, .l3_proto = FDO_FLOW_L3_IPV4,
		.vlan_edit_flags = FDO_VLANF_POP,
	};
	struct fdo_flow_key pppoe_vlan = {
		.port_id = 0x10, .id = 32, .l3_proto = FDO_FLOW_L3_IPV4,
		.vlan_edit_flags = FDO_VLANF_POP | FDO_VLANF_PPPOE_STRIP,
	};
	struct fdo_flow_key v6frag = {
		.port_id = 0x10, .id = 33, .l3_proto = FDO_FLOW_L3_IPV6,
		.egress_mtu = 1492,
	};
	struct fdo_flow_key emerg = { .port_id = 0x22, .id = 34, .l3_proto = FDO_FLOW_L3_IPV4 };

	flush_owner_present = false;
	vlan_armed = pppoe_armed = nat44_armed = nat66_armed = fdo_ipv6_hw_frag = false;

	/* 1. An unrelated plain-routed orphan must not block capability flushes. */
	del_rc[30] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&plain, 30, 300, "plain") == -EAGAIN);
	assert(fdo_fe_orphan_count == 1);
	assert(fdo_flow_vlan_flush() == 0);
	assert(fdo_flow_pppoe_flush_sync() == 0);
	assert(fdo_flow_nat44_flush() == 0);
	assert(fdo_flow_nat66_flush() == 0);
	assert(fdo_flow_v6_frag_flush_sync() == 0);

	/* 2. A VLAN-only orphan blocks VLAN withdrawal, not PPPoE/NAT/v6-frag. */
	del_rc[31] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&vlan, 31, 310, "vlan") == -EAGAIN);
	assert(fdo_flow_vlan_flush() == -EBUSY);
	assert(fdo_flow_pppoe_flush_sync() == 0);
	assert(fdo_flow_nat44_flush() == 0);
	assert(fdo_flow_nat66_flush() == 0);
	assert(fdo_flow_v6_frag_flush_sync() == 0);

	/* 3. A PPPoE-over-VLAN orphan blocks both VLAN and PPPoE, not NAT/v6-frag. */
	fdo_fe_orphan_exit();
	del_rc[32] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&pppoe_vlan, 32, 320, "pppoe-vlan") == -EAGAIN);
	assert(fdo_flow_vlan_flush() == -EBUSY);
	assert(fdo_flow_pppoe_flush_sync() == -EBUSY);
	assert(fdo_flow_nat44_flush() == 0);
	assert(fdo_flow_nat66_flush() == 0);
	assert(fdo_flow_v6_frag_flush_sync() == 0);

	/* 4. An IPv6-frag orphan blocks v6-frag, not VLAN/PPPoE/NAT. */
	fdo_fe_orphan_exit();
	del_rc[33] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&v6frag, 33, 330, "v6frag") == -EAGAIN);
	assert(fdo_flow_v6_frag_flush_sync() == -EBUSY);
	assert(fdo_flow_vlan_flush() == 0);
	assert(fdo_flow_pppoe_flush_sync() == 0);
	assert(fdo_flow_nat44_flush() == 0);
	assert(fdo_flow_nat66_flush() == 0);

	/* 5. Emergency OOM orphan fails closed and blocks every capability flush. */
	fdo_fe_orphan_exit();
	alloc_fail = 1;
	del_rc[34] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&emerg, 34, 340, "emerg") == -EAGAIN);
	alloc_fail = 0;
	assert(fdo_flow_vlan_flush() == -EBUSY);
	assert(fdo_flow_pppoe_flush_sync() == -EBUSY);
	assert(fdo_flow_nat44_flush() == -EBUSY);
	assert(fdo_flow_nat66_flush() == -EBUSY);
	assert(fdo_flow_v6_frag_flush_sync() == -EBUSY);

	fdo_fe_orphan_exit();
	assert(live_allocs == 0 && !module_refs);
}

/* W4-3: same-boot readmission only after a retried delete settles. */
static void check_orphan_readmit(void)
{
	struct fdo_flow_key a = { .port_id = 0x10, .id = 40 };
	struct fdo_flow_key b = { .port_id = 0x10, .id = 41 };
	struct fdo_flow_key e = { .port_id = 0x30, .id = 42 };
	struct fman_pcd_fe_flow_action action = { .owner_token = 9 };
	u8 ka[FDO_FE_KEY_SIZE_DUAL];
	int allocs = live_allocs;

	key_bytes(40, ka);
	memcpy(action.key, ka, sizeof(ka));
	assert(fdo_fe_orphan_readmit() == 0);

	/* Unproven deletes are quarantined and block republication. */
	del_rc[40] = -ETIMEDOUT;
	del_rc[41] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&a, 40, 7, "t") == -EAGAIN);
	assert(fdo_fe_flow_remove_retain(&b, 41, 8, "t") == -EAGAIN);
	assert(fdo_fe_orphan_count == 2 && module_refs == 2);
	assert(fdo_fe_flow_publish(&the_fman, 0x10, ka, &action) == -EBUSY);

	/* INV0 latched (F-293): the retry cannot reclaim, keys stay held. */
	del_rc[40] = -ESHUTDOWN;
	del_rc[41] = -ESHUTDOWN;
	assert(fdo_fe_orphan_readmit() == 0);
	assert(fdo_fe_orphan_count == 2 && module_refs == 2);
	assert(!fdo_fe_orphan_readmitted);
	assert(fdo_fe_flow_publish(&the_fman, 0x10, ka, &action) == -EBUSY);

	/* A retry that times out again proves nothing; keys stay held. */
	del_rc[40] = -ETIMEDOUT;
	del_rc[41] = -ETIMEDOUT;
	assert(fdo_fe_orphan_readmit() == 0);
	assert(fdo_fe_orphan_count == 2 && module_refs == 2);
	assert(del_calls[40] == 3 && del_calls[41] == 3);

	/* A settled retry (0 or -ENOENT) releases exactly that owner. */
	del_rc[40] = 0;
	assert(fdo_fe_orphan_readmit() == 1);
	assert(fdo_fe_orphan_count == 1 && module_refs == 1);
	assert(fdo_fe_orphan_readmitted == 1);
	assert(fdo_fe_flow_publish(&the_fman, 0x10, ka, &action) == 0);
	del_rc[41] = -ENOENT;
	assert(fdo_fe_orphan_readmit() == 1);
	assert(!fdo_fe_orphan_count && !module_refs && fdo_fe_orphan_readmitted == 2);
	assert(live_allocs == allocs);

	/* The retry deletes with the recorded owner token. */
	replacement_present[40] = true;
	replacement_token[40] = 9;
	del_rc[40] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&a, 40, 9, "t") == -EAGAIN);
	del_rc[40] = 0;
	assert(fdo_fe_orphan_readmit() == 1 && !replacement_present[40]);
	assert(!fdo_fe_orphan_count && !module_refs);

	/* -ESTALE: a different owner replaced this one, so the old one is gone. */
	{
		struct fdo_flow_key c = { .port_id = 0x10, .id = 43 };

		del_rc[43] = -ETIMEDOUT;
		assert(fdo_fe_flow_remove_retain(&c, 43, 11, "t") == -EAGAIN);
		del_rc[43] = -ESTALE;
		assert(fdo_fe_orphan_readmit() == 1);
		assert(!fdo_fe_orphan_count && !module_refs);
		assert(fdo_fe_orphan_readmitted == 4);
	}

	/* An emergency slot covers untracked deletes; it is never readmitted. */
	alloc_fail = 1;
	del_rc[42] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&e, 42, 10, "t") == -EAGAIN);
	alloc_fail = 0;
	del_rc[42] = 0;
	{
		int calls = del_calls[42];

		assert(fdo_fe_orphan_readmit() == 0);
		assert(del_calls[42] == calls);
	}
	assert(fdo_fe_orphan_count == 1 && module_refs == 1);
	assert(fdo_fe_emergency[0x30].emergency);
	puts("readmit: OK");
}

int main(int argc, char **argv)
{
	struct fdo_flow_key a = { .port_id = 0x10, .id = 1 };
	struct fdo_flow_key b = { .port_id = 0x10, .id = 2 };
	struct fdo_flow_key c = { .port_id = 0x20, .id = 5 };
	u8 ka[FDO_FE_KEY_SIZE_DUAL], kb[FDO_FE_KEY_SIZE_DUAL];
	struct fman_pcd_fe_flow_action action = { .owner_token = 42 };
	int calls;
	unsigned int warnings;

	owner_guard = &fdo_fe_orphan_lock;
	if (argc == 2 && !strcmp(argv[1], "g3-clean-delete")) {
		check_g3_flush_flows(false);
		return 0;
	}
	if (argc == 2 && !strcmp(argv[1], "g3-failed-delete")) {
		check_g3_flush_flows(true);
		return 0;
	}
	if (argc > 1 && !strcmp(argv[1], "sw-remove-failure")) {
		check_vlan_mismatch_with_sw_failure();
		return 0;
	}
	if (argc > 1 && !strcmp(argv[1], "pppoe")) {
		check_pppoe_flush();
		return 0;
	}
	if (argc > 1 && !strcmp(argv[1], "pppoe-sw-remove-failure")) {
		check_pppoe_mismatch_with_sw_failure();
		return 0;
	}
	if (argc > 1 && !strcmp(argv[1], "readmit")) {
		check_orphan_readmit();
		return 0;
	}
	if (argc > 1 && !strcmp(argv[1], "cap-scope")) {
		check_orphan_cap_scope();
		return 0;
	}
	key_bytes(1, ka);
	key_bytes(2, kb);

	/* Do not mutate an FE owner if its module cannot be pinned. */
	module_get_allowed = false;
	calls = del_calls[1];
	assert(fdo_fe_flow_remove_retain(&a, 1, 1, "t") == -ESHUTDOWN);
	assert(del_calls[1] == calls && !fdo_fe_orphan_count && !module_refs);
	module_get_allowed = true;

	check_vlan_flush();

	assert(fdo_fe_flow_remove_retain(NULL, 0, 1, "t") == -EINVAL);

	/* Settled deletes keep no owner. */
	assert(fdo_fe_flow_remove_retain(&a, 1, 1, "t") == 0);
	del_rc[1] = -ENOENT;
	assert(fdo_fe_flow_remove_retain(&a, 1, 1, "t") == 0);
	assert(fdo_fe_orphan_count == 0 && !module_refs);

	/* A failed delete retains the key; do not retry an uncertain unlink. */
	del_rc[1] = -ETIMEDOUT;
	assert(fdo_fe_flow_remove_retain(&a, 1, 1, "t") == -EAGAIN);
	assert(fdo_fe_orphan_count == 1 && module_refs == 1);

	/* A same-owner caller can publish a replacement after recovery. */
	replacement_present[1] = true;
	replacement_token[1] = 2;
	del_rc[1] = 0;
	calls = del_calls[1];
	memcpy(action.key, ka, sizeof(ka));
	assert(fdo_fe_flow_publish(&the_fman, 0x10, ka, &action) == -EBUSY);
	assert(fdo_fe_flow_remove_retain(&a, 1, 1, "t") == -EAGAIN);
	assert(del_calls[1] == calls && replacement_present[1]);
	assert(fdo_fe_orphan_count == 1 && add_calls == 0);

	/* A different key or port remains usable. */
	memcpy(action.key, kb, sizeof(kb));
	assert(fdo_fe_flow_publish(&the_fman, 0x10, kb, &action) == 0);
	memcpy(action.key, ka, sizeof(ka));
	assert(fdo_fe_flow_publish(&the_fman, 0x11, ka, &action) == 0);
	assert(del_calls[1] == calls && add_calls == 2);

	/* A settled delete needs no allocation even under memory pressure. */
	alloc_fail = 1;
	c.id = 7;
	assert(fdo_fe_flow_remove_retain(&c, 7, 7, "t") == 0);
	assert(!fdo_fe_emergency[0x20].emergency);
	alloc_fail = 0;
	c.id = 5;

	/* A legacy owner without a token must not disappear silently. */
	flush_flow.key = c;
	flush_flow.cookie = 5;
	flush_flow.fe_token = 0;
	flush_flow.generation = 1;
	flush_flow.hw_backed = true;
	flush_owner_present = true;
	current_generation = 1;
	calls = del_calls[5];
	assert(fdo_flow_fe_owner_status(&flush_table, 5, 1, 0) == -ESTALE);
	flush_flow.fe_token = 50;
	assert(fdo_flow_fe_owner_status(&flush_table, 5, 1, 50) == 0);
	assert(fdo_flow_fe_owner_status(&flush_table, 5, 1, 51) == -ESTALE);
	assert(fdo_flow_fe_owner_status(&flush_table, 5, 2, 50) == -ESTALE);
	flush_flow.hw_backed = false;
	assert(fdo_flow_fe_owner_status(&flush_table, 5, 1, 50) == -EOPNOTSUPP);
	flush_flow.hw_fallback_rc = -ENODEV;	/* the recorded fallback reason is reported */
	assert(fdo_flow_fe_owner_status(&flush_table, 5, 1, 50) == -ENODEV);
	flush_flow.hw_fallback_rc = 0;
	flush_flow.hw_backed = true;
	flush_flow.fe_token = 0;
	warnings = warning_count;
	(void)__fdo_flow_flush_matching(collect_flush_flow, "legacy flush", false, NULL);
	assert(flush_owner_present && del_calls[5] == calls);
	assert(fdo_fe_orphan_count == 1);
	assert(warning_count == warnings + 1);

	/* A software-only identified flow has no FE entry to withdraw. */
	flush_flow.fe_token = 50;
	flush_flow.hw_backed = false;
	(void)__fdo_flow_flush_matching(collect_flush_flow, "software-only flush", false, NULL);
	assert(!flush_owner_present && del_calls[5] == calls);
	assert(fdo_fe_orphan_count == 1 && generation_releases == 1);
	alloc_fail = 0;

	/* Collection OOM is reported and leaves the owner intact. */
	flush_flow.hw_backed = true;
	flush_owner_present = true;
	current_generation = 1;
	allocator_expect_lock = false;
	alloc_fail = 1;
	warnings = warning_count;
	(void)__fdo_flow_flush_matching(fdo_collect_flush_victim, "collector OOM", false, NULL);
	assert(flush_owner_present && del_calls[5] == calls);
	assert(warning_count == warnings + 2);
	allocator_expect_lock = true;
	alloc_fail = 0;

	/* A failed FE delete retains the SW owner even if orphan allocation fails. */
	flush_flow.key = c;
	flush_flow.cookie = 5;
	flush_flow.fe_token = 50;
	flush_flow.generation = 1;
	flush_flow.hw_backed = true;
	flush_owner_present = true;
	del_rc[5] = -ETIMEDOUT;
	alloc_fail = 1;
	calls = sw_removals;
	(void)__fdo_flow_flush_matching(collect_flush_flow, "flush", false, NULL);
	alloc_fail = 0;
	assert(flush_owner_present && sw_removals == calls);
	assert(generation_tombstoned && fdo_fe_orphan_count == 2);
	assert(module_refs == 2);
	assert(fdo_fe_emergency[0x20].emergency);
	assert(fdo_fe_emergency[0x20].cookie == 5);
	key_bytes(5, kb);
	assert(!memcmp(fdo_fe_emergency[0x20].k, kb, sizeof(kb)));
	memcpy(action.key, kb, sizeof(kb));
	assert(fdo_fe_flow_publish(&the_fman, 0x20, kb, &action) == -EBUSY);
	key_bytes(6, kb);
	memcpy(action.key, kb, sizeof(kb));
	assert(fdo_fe_flow_publish(&the_fman, 0x20, kb, &action) == -EBUSY);
	c.id = 6;
	assert(fdo_fe_flow_remove_retain(&c, 6, 6, "t") == -EAGAIN);
	assert(del_calls[6] == 0);
	assert(fdo_fe_flow_publish(&the_fman, 0x21, kb, &action) == 0);

	/* A successful withdrawal unlinks FE before releasing its SW owner. */
	flush_flow.key.port_id = 0x40;
	flush_flow.key.id = 9;
	flush_flow.cookie = 9;
	flush_flow.fe_token = 90;
	flush_flow.generation = 2;
	flush_owner_present = true;
	current_generation = 2;
	generation_tombstoned = false;
	calls = del_calls[9];
	(void)__fdo_flow_flush_matching(collect_flush_flow, "settled flush", false, NULL);
	assert(!flush_owner_present && del_calls[9] == calls + 1);
	assert(delete_calls_at_removal == calls + 1);
	assert(generation_releases == 2 && !current_generation);
	assert(pending_drops == 3);

	/* An outdated generation must not tombstone or remove its successor. */
	flush_owner_present = true;
	current_generation = 3;
	calls = del_calls[9];
	warnings = warning_count;
	(void)__fdo_flow_flush_matching(collect_flush_flow, "stale flush", false, NULL);
	assert(flush_owner_present && !generation_tombstoned);
	assert(del_calls[9] == calls && warning_count == warnings + 1);

	/* Even a rejected delete does not prove that the old key is gone. */
	key_bytes(2, kb);
	del_rc[2] = -EINVAL;
	assert(fdo_fe_flow_remove_retain(&b, 2, 2, "t") == -EAGAIN);
	assert(fdo_fe_orphan_count == 3);
	del_rc[2] = 0;
	calls = del_calls[2];
	memcpy(action.key, kb, sizeof(kb));
	assert(fdo_fe_flow_publish(&the_fman, 0x10, kb, &action) == -EBUSY);
	assert(fdo_fe_flow_remove_retain(&b, 2, 2, "t") == -EAGAIN);
	assert(del_calls[2] == calls);

	/* Exercise both publication/delete interleavings against the real lock. */
	check_interleaving(3, true);
	check_interleaving(4, false);
	assert(fdo_fe_orphan_count == 5 && module_refs == 5);

	/* An old cookie's settled mismatch must leave the new FE owner live. */
	c.port_id = 0x30;
	c.id = 8;
	key_bytes(8, kb);
	memcpy(action.key, kb, sizeof(kb));
	action.owner_token = 200;
	assert(fdo_fe_flow_publish(&the_fman, c.port_id, kb, &action) == 0);
	assert(fdo_fe_flow_remove_retain(&c, 80, 100, "stale") == -ESTALE);
	assert(replacement_present[8] && replacement_token[8] == 200);
	assert(fdo_fe_flow_remove_retain(&c, 81, 200, "current") == 0);
	assert(!replacement_present[8] && fdo_fe_orphan_count == 5);

	/* fdo_flow_v6_frag_flush_sync fences SW admission across revoke + flush
	 * and never leaks the fence on early -EINVAL, -EBUSY, or success. */
	nf_fence_depth = 0;
	nf_fence_rcu_syncs = 0;
	nf_fence_depth_at_revoke = 0;
	fdo_ipv6_hw_frag = true;
	assert(fdo_flow_v6_frag_flush_sync() == -EINVAL);
	assert(nf_fence_depth == 0 && nf_fence_rcu_syncs == 0);
	fdo_ipv6_hw_frag = false;
	flush_owner_present = false;
	assert(fdo_flow_v6_frag_flush_sync() == -EBUSY);
	assert(nf_fence_depth == 0 && nf_fence_depth_at_revoke == 1 &&
	       nf_fence_rcu_syncs == 1);

	/* Exit must not attempt a key-only delete of either replacement. */
	calls = del_calls[1] + del_calls[2] + del_calls[3] +
		del_calls[4] + del_calls[5];
	fdo_fe_orphan_exit();
	assert(del_calls[1] + del_calls[2] + del_calls[3] +
	       del_calls[4] + del_calls[5] == calls);
	assert(replacement_present[1] && fdo_fe_orphan_count == 0);
	assert(live_allocs == 0 && !module_refs);

	/* With orphans cleared, fdo_flow_v6_frag_flush_sync succeeds and un-fences. */
	nf_fence_rcu_syncs = 0;
	nf_fence_depth_at_revoke = 0;
	assert(fdo_flow_v6_frag_flush_sync() == 0);
	assert(nf_fence_depth == 0 && nf_fence_depth_at_revoke == 1 &&
	       nf_fence_rcu_syncs == 1);

	printf("fdo_fe_orphan: all checks passed\n");
	return 0;
}
