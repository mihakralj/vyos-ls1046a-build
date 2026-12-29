// SPDX-License-Identifier: GPL-2.0
/*
 * Host fault-injection tests for T1(a): devchg, fdbchg, and fibchg retirement
 * workers must not silently drop events on GFP_ATOMIC walk OOM, must bound
 * retries on non-OOM hardware delete failure, and must not re-arm after exit.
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
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

typedef struct { int counter; } atomic_t;
#define ATOMIC_INIT(v) { (v) }
static void atomic_inc(atomic_t *a) { a->counter++; }
static int atomic_read(const atomic_t *a) { return a->counter; }
static void atomic_set(atomic_t *a, int v) { a->counter = v; }

#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define min_t(type, a, b) ((type)(a) < (type)(b) ? (type)(a) : (type)(b))
#define ETH_ALEN 6
#define FDO_FLOW_L3_IPV4 0
#define FDO_FLOW_L3_IPV6 1
#define FDO_NATF_DNAT 2
#define FDO_MAX_BOND_PEERS 4
#define GFP_ATOMIC 0
#define pr_info(...) do { } while (0)
#define pr_warn_ratelimited(...) do { warn_count++; } while (0)
#define pr_err_ratelimited(...) do { err_count++; } while (0)

struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(n) struct list_head n = { &(n), &(n) }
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

struct mutex { bool held; };
#define DEFINE_MUTEX(n) struct mutex n = { false }
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held = true; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = false; }
#define lockdep_assert_held(m) assert((m)->held)

struct spinlock { bool held; };
#define DEFINE_SPINLOCK(n) struct spinlock n = { false }
static void spin_lock_bh(struct spinlock *l) { assert(!l->held); l->held = true; }
static void spin_unlock_bh(struct spinlock *l) { assert(l->held); l->held = false; }

#define rcu_read_lock() do { } while (0)
#define rcu_read_unlock() do { } while (0)

static bool ether_addr_equal(const u8 *a, const u8 *b) { return memcmp(a, b, ETH_ALEN) == 0; }
static void ether_addr_copy(u8 *d, const u8 *s) { memcpy(d, s, ETH_ALEN); }
static bool is_zero_ether_addr(const u8 *a)
{
	return (a[0] | a[1] | a[2] | a[3] | a[4] | a[5]) == 0;
}

struct work_struct { int tag; };
struct delayed_work { struct work_struct work; };
#define DECLARE_WORK(n, fn) struct work_struct n = { 0 }
#define DECLARE_DELAYED_WORK(n, fn) struct delayed_work n = { { 0 } }
static unsigned long msecs_to_jiffies(unsigned int ms) { return ms; }

static unsigned int warn_count, err_count;
static int scheduled_work_count;
static int scheduled_delayed_count;
static struct work_struct *last_work;
static struct delayed_work *last_delayed;
static unsigned long last_delay;

static bool schedule_work(struct work_struct *w)
{
	scheduled_work_count++;
	last_work = w;
	return true;
}

static bool schedule_delayed_work(struct delayed_work *dw, unsigned long d)
{
	scheduled_delayed_count++;
	last_delayed = dw;
	last_delay = d;
	return true;
}
/* control work runs on a dedicated FDO queue, never the system queue */
struct workqueue_struct { int id; };
/* A448: the full-table flush workers run on the nice-0 fdo_walk_wq */
static struct workqueue_struct walk_wq_storage, *fdo_walk_wq = &walk_wq_storage;
#define queue_work(wq, w) (assert((wq) == fdo_walk_wq), schedule_work(w))
#define queue_delayed_work(wq, w, d) (assert((wq) == fdo_walk_wq), schedule_delayed_work(w, d))

static int alloc_fail_after = -1;
static int alloc_calls;
static int live_allocs;
/* Linux 7.x typed allocators (kzalloc_obj & co.) over the mock kzalloc. */
#ifndef kzalloc_obj
#define kzalloc_obj(x, ...) kzalloc(sizeof(x), 0)
#define kzalloc_objs(x, n, ...) kzalloc(sizeof(x) * (n), 0)
#define kmalloc_obj(x, ...) kzalloc(sizeof(x), 0)
#endif
static void *kzalloc(size_t sz, int gfp)
{
	void *p;

	alloc_calls++;
	if (alloc_fail_after >= 0 && alloc_calls > alloc_fail_after)
		return NULL;
	p = calloc(1, sz);
	assert(p);
	live_allocs++;
	return p;
}
static void kfree(void *p)
{
	if (p)
		live_allocs--;
	free(p);
}

struct fdo_flow_key {
	u8 l3_proto;
	u8 l4_proto;
	u8 nat_flags;
	u32 iif, oif_phys_ifindex, phys_iif, logical_iif, br_iif, br_oif;
	u32 nh_ifindex;
	u8 dst_ip[16];
	u8 nat_dst_ip[16];
	u8 tnl_type, tnl_outer_l3;
	u32 tnl_ifindex;
	u8 tnl_remote[16];
	u8 next_hop_mac[ETH_ALEN];
	u8 n_bond_peers;
	u32 bond_peer_iifs[FDO_MAX_BOND_PEERS];
};

struct fdo_flow {
	bool present;
	bool tombstoned;
	bool hw_backed;
	u64 cookie;
	u64 fe_token;
	u64 generation;
	u32 oif;
	struct fdo_flow_key key;
};

struct fdo_flow_table { int unused; };
static struct fdo_flow_table default_table;
static struct fdo_flow_table *fdo_flow_default_table(void) { return &default_table; }

#define MAX_FLOWS 8
static struct fdo_flow flows[MAX_FLOWS];
static int withdraw_rc_by_cookie[16];
static int withdraw_calls;
static DEFINE_MUTEX(fdo_flow_lifecycle_lock);

static int fdo_flow_walk(struct fdo_flow_table *t,
			 int (*fn)(struct fdo_flow *, void *), void *arg)
{
	unsigned int i;

	for (i = 0; i < MAX_FLOWS; i++) {
		int rc;

		if (!flows[i].present)
			continue;
		rc = fn(&flows[i], arg);
		if (rc)
			return rc;
	}
	return 0;
}
static int fdo_flow_walk_resched(struct fdo_flow_table *t,
				 int (*fn)(struct fdo_flow *, void *), void *arg,
				 struct mutex *removal_lock)
{
	lockdep_assert_held(removal_lock);
	return fdo_flow_walk(t, fn, arg);
}
static void cond_resched(void) { }

static struct fdo_flow *fdo_flow_lookup(struct fdo_flow_table *t, u64 cookie)
{
	unsigned int i;

	for (i = 0; i < MAX_FLOWS; i++)
		if (flows[i].present && flows[i].cookie == cookie)
			return &flows[i];
	return NULL;
}

static bool fdo_flow_gen_tombstone_if_current(struct fdo_flow_table *t,
					      u64 cookie, u64 gen)
{
	struct fdo_flow *f = fdo_flow_lookup(t, cookie);

	if (!f || f->generation != gen || f->tombstoned)
		return false;
	f->tombstoned = true;
	return true;
}

static void fdo_flow_pending_drop_cookie(u64 cookie, u64 gen) { }

static int fdo_flow_withdraw_owned(struct fdo_flow_table *t, u64 cookie,
				   u64 gen, u64 fe_token,
				   const struct fdo_flow_key *key,
				   bool hw_backed, const char *what,
				   bool *superseded)
{
	struct fdo_flow *f = fdo_flow_lookup(t, cookie);
	int rc;

	withdraw_calls++;
	if (superseded)
		*superseded = false;
	rc = withdraw_rc_by_cookie[cookie & 15];
	if (!rc && f)
		f->present = false;
	return rc;
}

static void fdo_flow_gen_release(struct fdo_flow_table *t, u64 cookie, u64 gen) { }

enum fdo_g3_subsys { FDO_G3_FIB = 0, FDO_G3_DEV = 1, FDO_G3_FDB = 2 };
struct net { int id; };
struct flow_offload { int unused; };
static struct net init_net = { 1 };
static unsigned int sw_revoke_calls;
static u64 g3_dirty_calls, g3_settled_calls, unresolved_notes;
static bool fdo_devchg_sw_match(const struct flow_offload *flow, void *data) { (void)flow; (void)data; return true; }
static bool fdo_fdbchg_sw_match(const struct flow_offload *flow, void *data) { (void)flow; (void)data; return true; }
static bool fdo_fibchg_sw_match(const struct flow_offload *flow, void *data) { (void)flow; (void)data; return true; }
static int nf_flow_table_revoke_match(struct net *net,
				      bool (*match)(const struct flow_offload *, void *),
				      void *data, bool wait_hw,
				      unsigned int *unresolved_out)
{
	(void)net; (void)match; (void)data; (void)wait_hw; (void)unresolved_out;
	sw_revoke_calls++;
	return 0;
}
static u64 fdo_policy_mark_g3_dirty(enum fdo_g3_subsys subsys)
{
	(void)subsys;
	return ++g3_dirty_calls;
}
static void fdo_policy_mark_g3_settled(enum fdo_g3_subsys subsys, u64 epoch)
{
	(void)subsys; (void)epoch;
	g3_settled_calls++;
}
static void fdo_policy_note_unresolved(u32 count, bool identity_lost)
{
	(void)identity_lost;
	unresolved_notes += count;
}

#include "fdo_retire_flush_body.h"
#include "fdo_retire_workers_body.h"

static void reset_state(void)
{
	memset(flows, 0, sizeof(flows));
	memset(withdraw_rc_by_cookie, 0, sizeof(withdraw_rc_by_cookie));
	withdraw_calls = 0;
	alloc_fail_after = -1;
	alloc_calls = 0;
	warn_count = err_count = 0;
	scheduled_work_count = scheduled_delayed_count = 0;
	last_work = NULL;
	last_delayed = NULL;
	last_delay = 0;

	fdo_devchg_n = 0;
	fdo_devchg_all = false;
	fdo_devchg_snap_n = 0;
	fdo_devchg_snap_all = false;
	fdo_fdbchg_n = 0;
	fdo_fdbchg_all = false;
	fdo_fdbchg_snap_n = 0;
	fdo_fdbchg_snap_all = false;
	fdo_fibchg_n = 0;
	fdo_fibchg_all = false;
	fdo_fibchg_snap_n = 0;
	fdo_fibchg_snap_all = false;
	fdo_fdb_live = true;
	fdo_fib_live = true;
	(void)fdo_fib_nb_ok;
}

static void add_flow(unsigned int idx, u64 cookie, u32 iif, u32 oif,
		     const u8 *mac, u8 ip_last)
{
	flows[idx] = (struct fdo_flow) {
		.present = true,
		.hw_backed = true,
		.cookie = cookie,
		.fe_token = 100 + cookie,
		.generation = 1,
		.oif = oif,
		.key = {
			.l3_proto = FDO_FLOW_L3_IPV4,
			.l4_proto = 6,
			.iif = iif,
			.nh_ifindex = oif,
			.dst_ip = { 10, 99, 2, ip_last },
		},
	};
	if (mac)
		memcpy(flows[idx].key.next_hop_mac, mac, ETH_ALEN);
}

static unsigned int live_flow_count(void)
{
	unsigned int i, n = 0;

	for (i = 0; i < MAX_FLOWS; i++)
		if (flows[i].present)
			n++;
	return n;
}

int main(void)
{
	static const u8 mac_a[ETH_ALEN] = { 0x02, 0, 0, 0, 0, 0xaa };
	static const u8 dst_pfx[4] = { 10, 99, 2, 0 };

	/* 1. devchg OOM mid-walk must restore snapshot, schedule retry, and drain on retry. */
	reset_state();
	fdo_devchg_live = true;
	add_flow(0, 1, 10, 20, mac_a, 1);
	add_flow(1, 2, 10, 20, mac_a, 2);
	add_flow(2, 3, 10, 20, mac_a, 3);
	fdo_devchg_queue(10);
	assert(scheduled_delayed_count == 1 && last_delayed == &fdo_devchg_flush_work);
	scheduled_delayed_count = 0;
	alloc_fail_after = 1; /* flow 0 collected, flow 1 hits -ENOMEM */
	fdo_devchg_flush_fn(&fdo_devchg_flush_work.work);
	assert(sw_revoke_calls > 0);
	assert(live_flow_count() == 2); /* flow 0 retired; flows 1 and 2 still need retry */
	assert(fdo_devchg_n == 1 && fdo_devchg_ifx[0] == 10);
	assert(scheduled_delayed_count == 1 && last_delayed == &fdo_devchg_flush_work);

	alloc_fail_after = -1;
	fdo_devchg_flush_fn(&fdo_devchg_flush_work.work);
	assert(live_flow_count() == 0);
	assert(fdo_devchg_n == 0 && !fdo_devchg_all);
	assert(scheduled_delayed_count == 1);
	assert(live_allocs == 0);

	/* 2. fdbchg OOM mid-walk must restore snapshot, schedule retry, and drain on retry. */
	reset_state();
	add_flow(0, 1, 10, 20, mac_a, 1);
	add_flow(1, 2, 10, 20, mac_a, 2);
	add_flow(2, 3, 10, 20, mac_a, 3);
	fdo_flow_fdb_change(mac_a, 0);
	scheduled_delayed_count = 0;
	alloc_fail_after = 1;
	fdo_fdbchg_flush_fn(&fdo_fdbchg_flush_work.work);
	assert(live_flow_count() == 2);
	assert(fdo_fdbchg_n == 1 && ether_addr_equal(fdo_fdbchg_q[0].addr, mac_a));
	assert(scheduled_delayed_count == 1 && last_delayed == &fdo_fdbchg_flush_work);

	alloc_fail_after = -1;
	fdo_fdbchg_flush_fn(&fdo_fdbchg_flush_work.work);
	assert(live_flow_count() == 0);
	assert(fdo_fdbchg_n == 0 && !fdo_fdbchg_all);
	assert(scheduled_delayed_count == 1);
	assert(live_allocs == 0);

	/* 3. fibchg OOM mid-walk + concurrent queue overflow degrades to all=true and drains. */
	reset_state();
	add_flow(0, 1, 10, 20, mac_a, 1);
	add_flow(1, 2, 10, 20, mac_a, 2);
	add_flow(2, 3, 10, 20, mac_a, 3);
	fdo_fibchg_queue(FDO_FLOW_L3_IPV4, dst_pfx, 4, 24, false);
	scheduled_delayed_count = 0;
	alloc_fail_after = 1;
	fdo_fibchg_flush_fn(&fdo_fibchg_flush_work.work);
	assert(live_flow_count() == 2);
	assert(fdo_fibchg_n == 1);
	assert(scheduled_delayed_count == 1 && last_delayed == &fdo_fibchg_flush_work);

	alloc_fail_after = -1;
	fdo_fibchg_flush_fn(&fdo_fibchg_flush_work.work);
	assert(live_flow_count() == 0);
	assert(fdo_fibchg_n == 0 && !fdo_fibchg_all);
	assert(scheduled_delayed_count == 1);
	assert(live_allocs == 0);

	/* 4. Non-OOM HW delete failure: other victims retire, no retry storm, error accounted. */
	reset_state();
	fdo_devchg_live = true;
	atomic_set(&fdo_retire_incomplete, 0);
	add_flow(0, 1, 10, 20, mac_a, 1);
	add_flow(1, 2, 10, 20, mac_a, 2);
	withdraw_rc_by_cookie[1] = -ETIMEDOUT;
	fdo_devchg_queue(10);
	scheduled_delayed_count = 0;
	fdo_devchg_flush_fn(&fdo_devchg_flush_work.work);
	assert(flows[0].present && flows[0].tombstoned); /* stuck flow retained */
	assert(!flows[1].present);                       /* sibling flow still retired */
	assert(scheduled_delayed_count == 0);            /* no infinite retry storm */
	assert(atomic_read(&fdo_retire_incomplete) == 1);
	assert(err_count >= 1);

	/* 5. Module exit (live=false) must not reschedule retry even on walk OOM. */
	reset_state();
	fdo_devchg_live = false;
	add_flow(0, 1, 10, 20, mac_a, 1);
	fdo_devchg_ifx[0] = 10;
	fdo_devchg_n = 1;
	alloc_fail_after = 0;
	fdo_devchg_flush_fn(&fdo_devchg_flush_work.work);
	assert(scheduled_delayed_count == 0);
	assert(live_allocs == 0);

	puts("fdo_retire_fault: OK");
	return 0;
}
