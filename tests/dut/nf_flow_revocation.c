// SPDX-License-Identifier: GPL-2.0
/*
 * Host fault & concurrency harness for Priority 1 nf_flow_table revocation:
 *   1. FLOW_OFFLOAD_XMIT_DIRECT retains dst_cache/dst_cookie and fails
 *      nf_flow_dst_check() when dst_check() returns NULL.
 *   2. nf_flow_offload_gc_step() tears down an XMIT_DIRECT flow on stale dst.
 *   3. nf_flow_table_do_cleanup() matches XMIT_DIRECT out.ifidx/hw_ifidx,
 *      dst_dev_rcu(dst_cache), XMIT_NEIGH ifidx, and stale dst (br0/blackhole).
 *   4. flow_offload_del() double-remove race calls flow_offload_free() once
 *      and defers dst_release() until RCU callback (no pre-RCU NULL deref).
 *   5. nf_flow_table_fence_begin()/end() gates flow_offload_add() and
 *      flow_offload_refresh() (preserving conntrack/NAT).
 *   6. flow_offload_work_add() bails on NF_FLOW_TEARDOWN/NF_FLOW_HW_DYING
 *      without setting NF_FLOW_HW_DEAD, and flow_offload_work_handler() runs
 *      inline delete when NF_FLOW_TEARDOWN races with ADD.
 *   7. nf_flow_table_revoke_match()/all() tears down SW+HW (NAT-preserving),
 *      settles cleanly to 0, and reports -EBUSY + unresolved count on failure.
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
typedef uint16_t __be16;
typedef int32_t __s32;

#define ETH_ALEN 6
#define HZ 250
#define NF_CT_DAY (86400 * HZ)
#define NFPROTO_IPV4 2
#define NFPROTO_IPV6 10
#define NF_FLOW_TABLE_ENCAP_MAX 2
#define NF_FLOWTABLE_HW_OFFLOAD 0x1
#define NF_FLOWTABLE_COUNTER 0x2
#define BIT(n) (1U << (n))
#define EXPORT_SYMBOL_GPL(sym)
#define likely(x) (x)
#define unlikely(x) (x)
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define smp_mb() do { } while (0)
#define smp_mb__before_atomic() do { } while (0)
#define smp_mb__after_atomic() do { } while (0)
#define WARN_ON_ONCE(cond) do { if (cond) warn_count++; } while (0)
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define read_pnet(p) (*(p))
#define net_warn_ratelimited(...) do { } while (0)
#define NF_FLOW_TABLE_STAT_DEC_ATOMIC(net, field) ((void)(net))

static unsigned int warn_count;
static u32 nf_flowtable_time_stamp = 1000;

typedef struct { int v; } atomic_t;
#define ATOMIC_INIT(x) { (x) }
static int atomic_read(const atomic_t *a) { return a->v; }
static int atomic_inc_return(atomic_t *a) { return ++a->v; }
static int atomic_dec_return(atomic_t *a) { return --a->v; }

struct mutex { bool held; };
#define DEFINE_MUTEX(name) struct mutex name = { false }
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held = true; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = false; }

struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(name) struct list_head name = { &(name), &(name) }
static void list_add_tail(struct list_head *e, struct list_head *h)
{
	e->prev = h->prev;
	e->next = h;
	h->prev->next = e;
	h->prev = e;
}
#define list_entry(p, t, m) container_of(p, t, m)
#define list_for_each_entry(pos, head, m) \
	for (pos = list_entry((head)->next, typeof(*pos), m); \
	     &pos->m != (head); \
	     pos = list_entry(pos->m.next, typeof(*pos), m))

static bool test_bit(int n, const unsigned long *v) { return (*v >> n) & 1UL; }
static void set_bit(int n, unsigned long *v) { *v |= 1UL << n; }
static void __set_bit(int n, unsigned long *v) { *v |= 1UL << n; }
static void clear_bit(int n, unsigned long *v) { *v &= ~(1UL << n); }
static bool test_and_set_bit(int n, unsigned long *v)
{
	bool old = test_bit(n, v);
	set_bit(n, v);
	return old;
}

#define xchg(ptr, newval) ({ \
	typeof(*(ptr)) __old = *(ptr); \
	*(ptr) = (newval); \
	__old; \
})

struct net { int id; };
static bool net_eq(const struct net *a, const struct net *b) { return a == b; }

struct net_device {
	int ifindex;
	struct net *net;
	u16 mtu;
	bool no_forwarding;
	int vrf;
};
static int l3mdev_master_ifindex_rcu(const struct net_device *d) { return d->vrf; }
struct in_device { struct net_device *dev; };
static struct in_device *__in_dev_get_rcu(struct net_device *d)
{
	static struct in_device in_devs[8];

	in_devs[d->ifindex & 7].dev = d;
	return &in_devs[d->ifindex & 7];
}
#define IN_DEV_FORWARD(in) (!(in)->dev->no_forwarding)
static struct net *dev_net(const struct net_device *d) { return d->net; }

struct dst_entry {
	struct net_device *dev;
	bool valid;
	u32 cookie;
	u16 mtu;
	int refs;
	int obsolete;
};
#define DST_OBSOLETE_FORCE_CHK -1
#define DST_OBSOLETE_KILL -2

static struct net_device *dst_dev_rcu(const struct dst_entry *dst)
{
	return dst ? dst->dev : NULL;
}

static struct dst_entry *dst_check(struct dst_entry *dst, u32 cookie)
{
	if (!dst || !dst->valid)
		return NULL;
	if (dst->cookie && dst->cookie != cookie)
		return NULL;
	return dst;
}

static unsigned int dst_releases;
static void dst_release(struct dst_entry *dst)
{
	if (!dst)
		return;
	assert(dst->refs > 0);
	dst->refs--;
	dst_releases++;
}

static u16 ip_dst_mtu_maybe_forward(struct dst_entry *dst, bool forwarding)
{
	/* As the kernel: a route MTU if set, else the device's live MTU. */
	if (!dst)
		return 1500;
	return dst->mtu ? dst->mtu : dst->dev->mtu;
}
static u16 ip6_dst_mtu_maybe_forward(struct dst_entry *dst, bool forwarding)
{
	return dst ? dst->mtu : 1500;
}
static struct dst_entry *dst_rt6_info(struct dst_entry *dst) { return dst; }

/* IPv4 route model for nf_flow_dst_revalidate(). */
#define AF_INET 2
#define AF_INET6 10
#define RTN_UNICAST 1
#define FLOWI_FLAG_ANYSRC 0x01
#define MAX_ERRNO 4095
#define IS_ERR(p) ((unsigned long)(p) >= (unsigned long)-MAX_ERRNO)
#define ERR_PTR(e) ((void *)(long)(e))
#define rcu_read_lock() do { } while (0)
#define rcu_read_unlock() do { } while (0)
typedef u8 dscp_t;
struct in6_addr { u32 s6_addr32[4]; };
static bool ipv6_addr_equal(const struct in6_addr *a, const struct in6_addr *b)
{
	return !memcmp(a, b, sizeof(*a));
}
struct rtable {
	struct dst_entry dst;
	int rt_genid;
	u8 rt_type;
	u8 rt_gw_family;
	u32 rt_gw4;
	struct in6_addr rt_gw6;
};
#define dst_rtable(d) container_of(d, struct rtable, dst)
static u32 rt_nexthop(const struct rtable *rt, u32 daddr)
{
	return rt->rt_gw_family == AF_INET ? rt->rt_gw4 : daddr;
}
struct flowi4 {
	u32 daddr, saddr, flowi4_mark;
	dscp_t flowi4_dscp;
	int flowi4_flags;
	int flowi4_l3mdev;
	u8 flowi4_proto;
	u16 fl4_sport, fl4_dport;
};
struct flowi { struct flowi4 ip4; };
#define flowi4_to_flowi(f) ((struct flowi *)(f))

static bool iif_rules;
struct nf_conn;
enum ip_conntrack_dir { IP_CT_DIR_ORIGINAL, IP_CT_DIR_REPLY };
static bool snat_policy;	/* the translated keys of a NATed flow match a policy */
static bool nf_flow_snat_policy_free(struct net *net, const struct nf_conn *ct,
				     enum ip_conntrack_dir dir,
				     struct dst_entry *dst, u32 mark, u8 family)
{
	return !snat_policy;
}
static bool nf_flow_fib4_iif_rules(struct net *net) { (void)net; return iif_rules; }
static int net_rt_genid;
static int rt_genid_ipv4(const struct net *net) { (void)net; return net_rt_genid; }
static struct rtable *route_result;	/* NULL: no route */
static struct dst_entry *xfrm_bundle;	/* non-NULL: an IPsec policy applies */
static unsigned int route_lookups;
static struct flowi4 last_fl4;
static struct rtable *ip_route_output_key(struct net *net, struct flowi4 *fl4)
{
	(void)net;
	route_lookups++;
	last_fl4 = *fl4;
	if (!route_result)
		return ERR_PTR(-101);
	route_result->dst.refs++;
	return route_result;
}
static u8 xfrm_sel_proto;	/* 0: any */
static u16 xfrm_sel_dport;	/* 0: any */
static struct dst_entry *xfrm_lookup(struct net *net, struct dst_entry *dst,
				     const struct flowi *fl, const void *sk, int flags)
{
	(void)net; (void)sk; (void)flags;
	if (!xfrm_bundle ||
	    (xfrm_sel_proto && fl->ip4.flowi4_proto != xfrm_sel_proto) ||
	    (xfrm_sel_dport && fl->ip4.fl4_dport != xfrm_sel_dport))
		return dst;
	dst_release(dst);
	xfrm_bundle->refs++;
	return xfrm_bundle;
}
static u32 rt6_get_cookie(struct dst_entry *dst) { return dst ? dst->cookie : 0; }

enum flow_offload_tuple_dir {
	FLOW_OFFLOAD_DIR_ORIGINAL = 0,
	FLOW_OFFLOAD_DIR_REPLY = 1,
	FLOW_OFFLOAD_DIR_MAX = 2,
};

enum flow_offload_xmit_type {
	FLOW_OFFLOAD_XMIT_UNSPEC = 0,
	FLOW_OFFLOAD_XMIT_NEIGH,
	FLOW_OFFLOAD_XMIT_XFRM,
	FLOW_OFFLOAD_XMIT_DIRECT,
	FLOW_OFFLOAD_XMIT_TC,
};

enum flow_offload_type {
	NF_FLOW_OFFLOAD_UNSPEC = 0,
	NF_FLOW_OFFLOAD_ROUTE,
};

enum nf_flow_flags {
	NF_FLOW_SNAT,
	NF_FLOW_DNAT,
	NF_FLOW_CLOSING,
	NF_FLOW_TEARDOWN,
	NF_FLOW_PENDING,
	NF_FLOW_HW,
	NF_FLOW_HW_DYING,
	NF_FLOW_HW_DEAD,
	NF_FLOW_HW_BIDIRECTIONAL,
	NF_FLOW_HW_ESTABLISHED,
};

enum { IPS_OFFLOAD_BIT = 1, IPS_HW_OFFLOAD_BIT = 2 };
enum flow_cls_command { FLOW_CLS_REPLACE, FLOW_CLS_DESTROY, FLOW_CLS_STATS };

struct nf_conn {
	unsigned long status;
	struct net *net;
	int refs;
	bool dying;
	struct {
		struct {
			struct { struct { u32 ip; } u3; union { u16 all; } u; } src;
			struct { u8 protonum; } dst;
		} tuple;
	} tuplehash[2];
};
static struct net *nf_ct_net(const struct nf_conn *ct) { return ct->net; }
static bool nf_ct_is_dying(const struct nf_conn *ct) { return ct->dying; }
static void nf_ct_refresh(struct nf_conn *ct, u32 timeout) { (void)ct; (void)timeout; }
static unsigned int ct_puts;
static void nf_ct_put(struct nf_conn *ct)
{
	assert(ct->refs > 0);
	ct->refs--;
	ct_puts++;
}

struct rhash_head { bool in_table; };
/* Linux 7.x tunnel offload metadata; unused by older trees. */
struct flow_offload_tunnel { u8 inner_proto; u8 encap_proto; };
struct flow_offload_tuple {
	int iifidx;
	u8 l3proto;
	u8 l4proto;
	struct { u16 id; __be16 proto; } encap[NF_FLOW_TABLE_ENCAP_MAX];
	struct flow_offload_tunnel tun;
	u8 dir, xmit_type, encap_num, in_vlan_ingress;
	u8 needs_gso_segment, tun_num;
	u16 mtu;
	struct dst_entry *dst_cache;
	u32 dst_cookie;
	int dst_gen_ok;
	union {
		struct { u32 ifidx; };
		struct {
			u32 ifidx;
			u32 hw_ifidx;
			u8 h_source[ETH_ALEN];
			u8 h_dest[ETH_ALEN];
		} out;
		struct { u32 iifidx; } tc;
	};
};

struct flow_offload_tuple_rhash {
	struct rhash_head node;
	struct flow_offload_tuple tuple;
};

struct rcu_head { void (*fn)(struct rcu_head *); };
struct flow_offload {
	struct flow_offload_tuple_rhash tuplehash[FLOW_OFFLOAD_DIR_MAX];
	struct nf_conn *ct;
	unsigned long flags;
	u16 type;
	u32 timeout;
	u32 route_mark;
	dscp_t route_dscp;
	struct rcu_head rcu_head;
};

struct nf_flow_route {
	struct {
		struct dst_entry *dst;
		struct {
			u32 ifindex;
			struct { u16 id; __be16 proto; } encap[NF_FLOW_TABLE_ENCAP_MAX];
			struct flow_offload_tunnel tun;
			u8 num_encaps;
			u8 num_tuns;
			u8 ingress_vlans;
		} in;
		struct {
			u32 ifindex;
			u32 hw_ifindex;
			u8 h_source[ETH_ALEN];
			u8 h_dest[ETH_ALEN];
			u8 needs_gso_segment;
		} out;
		enum flow_offload_xmit_type xmit_type;
	} tuple[FLOW_OFFLOAD_DIR_MAX];
};

struct rhashtable {
	struct flow_offload *entries[8];
	unsigned int count;
};
struct rhashtable_params { int dummy; };
static const struct rhashtable_params nf_flow_offload_rhash_params = { 0 };

struct delayed_work { int dummy; };
struct nf_flowtable {
	unsigned int flags;
	struct rhashtable rhashtable;
	struct list_head list;
	struct delayed_work gc_work;
	struct net *net;
};

struct nf_flow_rule { int dummy; };
struct work_struct { void (*func)(struct work_struct *); };
struct flow_offload_work {
	struct work_struct work;
	struct nf_flowtable *flowtable;
	struct flow_offload *flow;
	enum flow_cls_command cmd;
};
#define GFP_ATOMIC 0
#define INIT_WORK(w, fn) ((w)->func = (fn))
static void *kmalloc(size_t sz, int gfp) { (void)gfp; return calloc(1, sz); }
#ifndef kmalloc_obj
#define kmalloc_obj(x, ...) kmalloc(sizeof(x), 0)
#endif
static int system_power_efficient_wq_obj;
static void *system_power_efficient_wq = &system_power_efficient_wq_obj;
static unsigned int gc_cancel_calls, gc_rearm_calls, sync_rcu_calls;
static unsigned int event_seq, last_gc_cancel_seq, last_sync_rcu_seq, last_call_rcu_seq;
static void cancel_delayed_work_sync(struct delayed_work *w)
{
	(void)w;
	gc_cancel_calls++;
	last_gc_cancel_seq = ++event_seq;
}
static void queue_delayed_work(void *wq, struct delayed_work *w, unsigned long d)
{
	(void)wq; (void)w; (void)d;
	gc_rearm_calls++;
}
static void synchronize_rcu(void)
{
	sync_rcu_calls++;
	last_sync_rcu_seq = ++event_seq;
}

static DEFINE_MUTEX(flowtable_lock);
static LIST_HEAD(flowtables);
static atomic_t nf_flow_admission_fence = ATOMIC_INIT(0);

static bool nf_flow_admission_fenced(void)
{
	return atomic_read(&nf_flow_admission_fence) > 0;
}

static struct rcu_head *pending_rcu[16];
static unsigned int pending_rcu_n;
static unsigned int kfree_calls;
static unsigned int call_rcu_calls;
static bool allow_kfree_flow;

static void call_rcu(struct rcu_head *h, void (*fn)(struct rcu_head *))
{
	assert(pending_rcu_n < 16);
	h->fn = fn;
	pending_rcu[pending_rcu_n++] = h;
	call_rcu_calls++;
	last_call_rcu_seq = ++event_seq;
}

static void drain_rcu(void)
{
	unsigned int i;

	for (i = 0; i < pending_rcu_n; i++)
		pending_rcu[i]->fn(pending_rcu[i]);
	pending_rcu_n = 0;
}

static void kfree(void *p)
{
	kfree_calls++;
	if (allow_kfree_flow)
		free(p);
}

static int rhashtable_insert_fast(struct rhashtable *ht, struct rhash_head *node,
				  struct rhashtable_params params)
{
	(void)ht;
	(void)params;
	if (node->in_table)
		return -EEXIST;
	node->in_table = true;
	return 0;
}

static int rhashtable_remove_fast(struct rhashtable *ht, struct rhash_head *node,
				  struct rhashtable_params params)
{
	(void)ht;
	(void)params;
	if (!node->in_table)
		return -ENOENT;
	node->in_table = false;
	return 0;
}

static bool nf_flowtable_hw_offload(struct nf_flowtable *ft)
{
	return !!(ft->flags & NF_FLOWTABLE_HW_OFFLOAD);
}

static unsigned long flow_offload_get_timeout(struct flow_offload *flow)
{
	(void)flow;
	return 30 * HZ;
}

static bool nf_flow_has_expired(const struct flow_offload *flow)
{
	(void)flow;
	return false;
}
static bool nf_flow_custom_gc(struct nf_flowtable *ft, const struct flow_offload *flow)
{
	(void)ft; (void)flow;
	return false;
}
static void nf_flow_table_extend_ct_timeout(struct nf_conn *ct) { (void)ct; }
static void nf_flow_offload_stats(struct nf_flowtable *ft, struct flow_offload *flow)
{
	(void)ft; (void)flow;
}

static unsigned int teardowns, add_queues, del_queues, offload_flushes, del_wq_flushes;
static unsigned int rule_adds, work_dels, work_stats;
static bool fail_hw_del;
static bool set_teardown_during_add;
static bool set_ips_hw_on_add = true;

static void flow_offload_teardown(struct flow_offload *flow)
{
	teardowns++;
	clear_bit(IPS_OFFLOAD_BIT, &flow->ct->status);
	set_bit(NF_FLOW_TEARDOWN, &flow->flags);
}

static void nf_flow_offload_add(struct nf_flowtable *ft, struct flow_offload *flow)
{
	(void)ft; (void)flow;
	add_queues++;
}

/* Linux 7.x: flow_offload_refresh() re-queues ADD via nf_flow_offload_refresh(). */
static void nf_flow_offload_refresh(struct nf_flowtable *ft, struct flow_offload *flow)
{
	(void)ft; (void)flow;
	add_queues++;
}

static struct flow_offload *queued_del_flows[16];
static unsigned int queued_del_n;

static void nf_flow_offload_del(struct nf_flowtable *ft, struct flow_offload *flow)
{
	(void)ft;
	if (test_and_set_bit(NF_FLOW_PENDING, &flow->flags))
		return;
	set_bit(NF_FLOW_HW_DYING, &flow->flags);
	assert(queued_del_n < 16);
	queued_del_flows[queued_del_n++] = flow;
	del_queues++;
}

static void flush_del_wq_impl(void)
{
	unsigned int i;

	del_wq_flushes++;
	for (i = 0; i < queued_del_n; i++) {
		struct flow_offload *f = queued_del_flows[i];

		if (fail_hw_del) {
			clear_bit(NF_FLOW_HW_DYING, &f->flags);
		} else {
			clear_bit(IPS_HW_OFFLOAD_BIT, &f->ct->status);
			set_bit(NF_FLOW_HW_DEAD, &f->flags);
		}
		clear_bit(NF_FLOW_PENDING, &f->flags);
	}
	queued_del_n = 0;
}

static void nf_flow_table_offload_flush(struct nf_flowtable *ft)
{
	(void)ft;
	offload_flushes++;
	flush_del_wq_impl();
}

static void nf_flow_table_offload_flush_del(struct nf_flowtable *ft)
{
	(void)ft;
	flush_del_wq_impl();
}

static int nf_flow_table_iterate(struct nf_flowtable *ft,
				 void (*iter)(struct nf_flowtable *,
					      struct flow_offload *, void *),
				 void *data)
{
	unsigned int i;

	for (i = 0; i < ft->rhashtable.count; i++) {
		struct flow_offload *f = ft->rhashtable.entries[i];

		if (f && f->tuplehash[FLOW_OFFLOAD_DIR_ORIGINAL].node.in_table)
			iter(ft, f, data);
	}
	return 0;
}

static int nf_flow_offload_alloc(struct flow_offload_work *offload,
				 struct nf_flow_rule *rules[])
{
	(void)offload;
	rules[0] = NULL;
	rules[1] = NULL;
	return 0;
}

static int flow_offload_rule_add(struct flow_offload_work *offload,
				 struct nf_flow_rule *rules[])
{
	(void)rules;
	rule_adds++;
	if (set_teardown_during_add)
		set_bit(NF_FLOW_TEARDOWN, &offload->flow->flags);
	return set_ips_hw_on_add ? 0 : -ENOENT;
}

static void nf_flow_offload_destroy(struct nf_flow_rule *rules[]) { (void)rules; }

static void flow_offload_work_del(struct flow_offload_work *offload)
{
	work_dels++;
	if (fail_hw_del) {
		clear_bit(NF_FLOW_HW_DYING, &offload->flow->flags);
		return;
	}
	clear_bit(IPS_HW_OFFLOAD_BIT, &offload->flow->ct->status);
	set_bit(NF_FLOW_HW_DEAD, &offload->flow->flags);
}

static void flow_offload_work_stats(struct flow_offload_work *offload)
{
	(void)offload;
	work_stats++;
}

static u32 flow_offload_dst_cookie(struct flow_offload_tuple *t)
{
	if (t->l3proto == NFPROTO_IPV6 && t->dst_cache)
		return rt6_get_cookie(dst_rt6_info(t->dst_cache));
	return 0;
}

#include "nf_revalidate.h"
#include "nf_dst_check.h"
#include "nf_fill_route.h"
#include "nf_free_fns.h"
#include "nf_add_del.h"
#include "nf_gc_step.h"
#include "nf_do_cleanup.h"
#include "nf_revoke_fns.h"
#include "nf_quarantine_fn.h"
#include "nf_work_fns.h"

static void reset_counters(void)
{
	warn_count = 0;
	dst_releases = 0;
	ct_puts = 0;
	kfree_calls = 0;
	call_rcu_calls = 0;
	pending_rcu_n = 0;
	teardowns = 0;
	add_queues = 0;
	del_queues = 0;
	offload_flushes = 0;
	del_wq_flushes = 0;
	rule_adds = 0;
	work_dels = 0;
	work_stats = 0;
	queued_del_n = 0;
	fail_hw_del = false;
	set_teardown_during_add = false;
	set_ips_hw_on_add = true;
	allow_kfree_flow = false;
	gc_cancel_calls = 0;
	gc_rearm_calls = 0;
	sync_rcu_calls = 0;
	event_seq = last_gc_cancel_seq = last_sync_rcu_seq = last_call_rcu_seq = 0;
	nf_flow_admission_fence.v = 0;
	flowtables.next = &flowtables;
	flowtables.prev = &flowtables;
}

static void test_direct_dst_check_and_gc(void)
{
	struct net net = { .id = 1 };
	struct net_device dev_in = { .ifindex = 3, .net = &net };
	struct net_device dev_out = { .ifindex = 4, .net = &net };
	struct dst_entry dst0 = { .dev = &dev_out, .valid = true, .cookie = 7, .mtu = 1500, .refs = 1 };
	struct dst_entry dst1 = { .dev = &dev_in, .valid = true, .cookie = 9, .mtu = 1500, .refs = 1 };
	struct nf_conn ct = { .net = &net, .refs = 1, .status = 1UL << IPS_OFFLOAD_BIT };
	struct flow_offload flow = { .ct = &ct, .type = NF_FLOW_OFFLOAD_ROUTE };
	struct nf_flow_route route = {};
	struct nf_flowtable ft = { .flags = NF_FLOWTABLE_HW_OFFLOAD, .net = &net };

	reset_counters();
	flow.tuplehash[0].tuple.l3proto = NFPROTO_IPV6;
	flow.tuplehash[1].tuple.l3proto = NFPROTO_IPV6;
	route.tuple[0].dst = &dst0;
	route.tuple[0].xmit_type = FLOW_OFFLOAD_XMIT_DIRECT;
	route.tuple[0].out.ifindex = 4;
	route.tuple[0].out.hw_ifindex = 4;
	route.tuple[1].dst = &dst1;
	route.tuple[1].xmit_type = FLOW_OFFLOAD_XMIT_DIRECT;
	route.tuple[1].out.ifindex = 3;
	route.tuple[1].out.hw_ifindex = 3;

	flow_offload_fill_route(&flow, &route, FLOW_OFFLOAD_DIR_ORIGINAL);
	flow_offload_fill_route(&flow, &route, FLOW_OFFLOAD_DIR_REPLY);

	/* Both XMIT_DIRECT tuples retain dst_cache + dst_cookie without releasing. */
	assert(dst_releases == 0);
	assert(flow.tuplehash[0].tuple.dst_cache == &dst0);
	assert(flow.tuplehash[0].tuple.dst_cookie == 7);
	assert(flow.tuplehash[1].tuple.dst_cache == &dst1);
	assert(flow.tuplehash[1].tuple.dst_cookie == 9);
	assert(nf_flow_dst_check(&flow.tuplehash[0].tuple));
	assert(nf_flow_dst_check(&flow.tuplehash[1].tuple));

	/* Route invalidation makes nf_flow_dst_check fail on XMIT_DIRECT! */
	dst0.valid = false;
	assert(!nf_flow_dst_check(&flow.tuplehash[0].tuple));

	/* GC tears down the XMIT_DIRECT flow even if packets never hit SW hook. */
	set_bit(NF_FLOW_HW, &flow.flags);
	nf_flow_offload_gc_step(&ft, &flow, NULL);
	assert(teardowns == 1);
	assert(test_bit(NF_FLOW_TEARDOWN, &flow.flags));
	assert(del_queues == 1);

	/* RCU-deferred release: dst_cache stays intact until drain_rcu(). */
	flow.tuplehash[0].node.in_table = true;
	flow.tuplehash[1].node.in_table = true;
	flow_offload_del(&ft, &flow);
	/* Concurrent second flow_offload_del() must be a safe no-op. */
	flow_offload_del(&ft, &flow);
	assert(call_rcu_calls == 1);
	assert(dst_releases == 0);
	assert(flow.tuplehash[0].tuple.dst_cache == &dst0);
	drain_rcu();
	assert(dst_releases == 2);
	assert(dst0.refs == 0 && dst1.refs == 0);
	assert(ct_puts == 1 && kfree_calls == 1);
	assert(warn_count == 0);
}

static void test_do_cleanup_vlan_and_bridge_blackhole(void)
{
	struct net net = { .id = 1 };
	struct net_device phys = { .ifindex = 3, .net = &net };
	struct net_device vif = { .ifindex = 30, .net = &net };
	struct net_device br0 = { .ifindex = 40, .net = &net };
	struct net_device blackhole = { .ifindex = 99, .net = &net };
	struct dst_entry dst_vif = { .dev = &vif, .valid = true, .refs = 1 };
	struct dst_entry dst_bh = { .dev = &blackhole, .valid = false, .refs = 1 };
	struct nf_conn ct1 = { .net = &net, .refs = 1 };
	struct nf_conn ct2 = { .net = &net, .refs = 1 };
	struct flow_offload f_vif = { .ct = &ct1 };
	struct flow_offload f_br = { .ct = &ct2 };
	struct nf_flowtable ft = { .net = &net };

	reset_counters();
	/* VLAN vif down: iifidx is physical port 3, out.ifidx + dst->dev is vif 30. */
	f_vif.tuplehash[0].tuple.iifidx = phys.ifindex;
	f_vif.tuplehash[0].tuple.xmit_type = FLOW_OFFLOAD_XMIT_DIRECT;
	f_vif.tuplehash[0].tuple.out.ifidx = vif.ifindex;
	f_vif.tuplehash[0].tuple.out.hw_ifidx = phys.ifindex;
	f_vif.tuplehash[0].tuple.dst_cache = &dst_vif;
	nf_flow_table_do_cleanup(&ft, &f_vif, &vif);
	assert(teardowns == 1);

	/* br0 down after dst_dev_put() replaced dst->dev with blackhole_netdev. */
	f_br.tuplehash[0].tuple.iifidx = phys.ifindex;
	f_br.tuplehash[0].tuple.xmit_type = FLOW_OFFLOAD_XMIT_DIRECT;
	f_br.tuplehash[0].tuple.out.ifidx = 4;
	f_br.tuplehash[0].tuple.out.hw_ifidx = 4;
	f_br.tuplehash[0].tuple.dst_cache = &dst_bh;
	nf_flow_table_do_cleanup(&ft, &f_br, &br0);
	assert(teardowns == 2);
}

static void test_fence_blocks_add_and_refresh(void)
{
	struct net net = { .id = 1 };
	struct nf_conn ct = { .net = &net, .refs = 1 };
	struct flow_offload flow = { .ct = &ct };
	struct nf_flowtable ft = { .flags = NF_FLOWTABLE_HW_OFFLOAD, .net = &net };

	reset_counters();
	nf_flow_table_fence_begin();
	assert(nf_flow_admission_fenced());
	assert(flow_offload_add(&ft, &flow) == -EBUSY);
	assert(!flow.tuplehash[0].node.in_table && !flow.tuplehash[1].node.in_table);
	assert(add_queues == 0);

	/* Refresh must not queue ADD while fenced or tearing down. */
	flow_offload_refresh(&ft, &flow, true);
	assert(add_queues == 0);

	nf_flow_table_fence_end();
	assert(!nf_flow_admission_fenced());
	assert(flow_offload_add(&ft, &flow) == 0);
	assert(add_queues == 1);

	/* Refresh must not queue ADD once NF_FLOW_TEARDOWN is set. */
	set_bit(NF_FLOW_TEARDOWN, &flow.flags);
	flow_offload_refresh(&ft, &flow, true);
	assert(add_queues == 1);
	assert(warn_count == 0);
}

static void test_work_add_teardown_race(void)
{
	struct net net = { .id = 1 };
	struct nf_conn ct = { .net = &net, .refs = 1 };
	struct flow_offload flow = { .ct = &ct };
	struct nf_flowtable ft = { .flags = NF_FLOWTABLE_HW_OFFLOAD, .net = &net };
	struct flow_offload_work *w;

	/* Case A: TEARDOWN already set before work_add runs -> bail, no rule_add, no HW_DEAD. */
	reset_counters();
	set_bit(NF_FLOW_HW, &flow.flags);
	set_bit(NF_FLOW_TEARDOWN, &flow.flags);
	set_bit(NF_FLOW_PENDING, &flow.flags);
	w = calloc(1, sizeof(*w));
	w->flowtable = &ft;
	w->flow = &flow;
	w->cmd = FLOW_CLS_REPLACE;
	allow_kfree_flow = true;
	flow_offload_work_handler(&w->work);
	assert(rule_adds == 0);
	assert(!test_bit(IPS_HW_OFFLOAD_BIT, &ct.status));
	assert(!test_bit(NF_FLOW_HW_DEAD, &flow.flags));
	assert(!test_bit(NF_FLOW_PENDING, &flow.flags));

	/* Case B: TEARDOWN set concurrently during rule_add -> inline delete runs before PENDING clears. */
	reset_counters();
	memset(&flow, 0, sizeof(flow));
	flow.ct = &ct;
	ct.status = 0;
	set_bit(NF_FLOW_HW, &flow.flags);
	set_bit(NF_FLOW_PENDING, &flow.flags);
	set_teardown_during_add = true;
	w = calloc(1, sizeof(*w));
	w->flowtable = &ft;
	w->flow = &flow;
	w->cmd = FLOW_CLS_REPLACE;
	allow_kfree_flow = true;
	flow_offload_work_handler(&w->work);
	assert(rule_adds == 1);
	assert(work_dels == 1);
	assert(test_bit(NF_FLOW_HW_DEAD, &flow.flags));
	assert(!test_bit(IPS_HW_OFFLOAD_BIT, &ct.status));
	assert(!test_bit(NF_FLOW_PENDING, &flow.flags));
}

static bool match_ifidx_3(const struct flow_offload *flow, void *data)
{
	int target = *(int *)data;
	return flow->tuplehash[0].tuple.iifidx == target;
}

static void test_revoke_match_settled_and_unsettled(void)
{
	struct net net = { .id = 1 };
	struct nf_conn ct_a = { .net = &net, .refs = 1, .status = (1UL << IPS_OFFLOAD_BIT) | (1UL << IPS_HW_OFFLOAD_BIT) };
	struct nf_conn ct_b = { .net = &net, .refs = 1, .status = (1UL << IPS_OFFLOAD_BIT) | (1UL << IPS_HW_OFFLOAD_BIT) };
	struct flow_offload fa = { .ct = &ct_a };
	struct flow_offload fb = { .ct = &ct_b };
	struct nf_flowtable ft = { .flags = NF_FLOWTABLE_HW_OFFLOAD, .net = &net };
	unsigned int unresolved = 99;
	int target = 3;
	int rc;

	/* Settled match: only matching flow torn down & retired, NAT/ct preserved! */
	reset_counters();
	fa.tuplehash[0].tuple.iifidx = 3;
	fb.tuplehash[0].tuple.iifidx = 4;
	fa.tuplehash[0].node.in_table = fa.tuplehash[1].node.in_table = true;
	fb.tuplehash[0].node.in_table = fb.tuplehash[1].node.in_table = true;
	set_bit(NF_FLOW_HW, &fa.flags);
	set_bit(NF_FLOW_HW, &fb.flags);
	ft.rhashtable.entries[0] = &fa;
	ft.rhashtable.entries[1] = &fb;
	ft.rhashtable.count = 2;
	list_add_tail(&ft.list, &flowtables);

	rc = nf_flow_table_revoke_match(&net, match_ifidx_3, &target, true, &unresolved);
	assert(rc == 0 && unresolved == 0);
	/* Finding 1: gc_work cancelled before revoke, synchronize_rcu() before call_rcu(), gc re-armed. */
	assert(gc_cancel_calls == 1 && gc_rearm_calls == 1 && sync_rcu_calls >= 1);
	assert(last_gc_cancel_seq < last_sync_rcu_seq);
	assert(last_sync_rcu_seq < last_call_rcu_seq);
	assert(test_bit(NF_FLOW_TEARDOWN, &fa.flags));
	assert(!test_bit(IPS_OFFLOAD_BIT, &ct_a.status));
	assert(test_bit(NF_FLOW_HW_DEAD, &fa.flags));
	assert(!fa.tuplehash[0].node.in_table);
	assert(!test_bit(NF_FLOW_TEARDOWN, &fb.flags));
	assert(test_bit(IPS_OFFLOAD_BIT, &ct_b.status));
	assert(fb.tuplehash[0].node.in_table);
	drain_rcu();
	assert(ct_a.refs == 0 && ct_b.refs == 1); /* ct_a not destroyed; only flow ref put */

	/* Finding 1 defense-in-depth: work_alloc refuses NF_FLOW_HW_DEAD and clears PENDING. */
	{
		struct flow_offload dead = { .ct = &ct_b };

		set_bit(NF_FLOW_HW_DEAD, &dead.flags);
		assert(nf_flow_offload_work_alloc(&ft, &dead, FLOW_CLS_STATS) == NULL);
		assert(!test_bit(NF_FLOW_PENDING, &dead.flags));
	}

	/* Finding 6: quarantine RCU defers route dst_release() until RCU callback fires. */
	{
		struct dst_entry qdst = { .valid = true, .refs = 1 };
		struct nf_conn qct = { .net = &net, .refs = 1 };
		struct flow_offload qflow = { .ct = &qct, .type = NF_FLOW_OFFLOAD_ROUTE };

		dst_releases = 0;
		ct_puts = 0;
		qflow.tuplehash[0].tuple.dst_cache = &qdst;
		call_rcu(&qflow.rcu_head, flow_offload_quarantine_rcu);
		assert(dst_releases == 0 && qdst.refs == 1 && qct.refs == 1);
		drain_rcu();
		assert(dst_releases == 1 && qdst.refs == 0 && qct.refs == 0 && qflow.ct == NULL);
	}

	/* Unsettled HW delete: returns -EBUSY, unresolved == 1, flow retained. */
	reset_counters();
	ct_b.status = (1UL << IPS_OFFLOAD_BIT) | (1UL << IPS_HW_OFFLOAD_BIT);
	fb.flags = 0;
	set_bit(NF_FLOW_HW, &fb.flags);
	fb.tuplehash[0].node.in_table = fb.tuplehash[1].node.in_table = true;
	ft.rhashtable.entries[0] = &fb;
	ft.rhashtable.count = 1;
	list_add_tail(&ft.list, &flowtables);
	fail_hw_del = true;

	rc = nf_flow_table_revoke_all(&net, true, &unresolved);
	assert(rc == -EBUSY && unresolved == 1);
	assert(test_bit(NF_FLOW_TEARDOWN, &fb.flags));
	assert(!test_bit(NF_FLOW_HW_DEAD, &fb.flags));
	assert(fb.tuplehash[0].node.in_table);
	assert(warn_count == 0);
}

/*
 * A route-generation bump (rt_cache_flush on any link, MTU or address change,
 * an IPsec policy insert, a next-hop change) makes every IPv4 dst stale. A flow
 * whose route is unchanged must survive it; a flow whose route changed, or that
 * an IPsec policy now covers, must not.
 */
static void test_ipv4_route_revalidation(void)
{
	struct net net = { .id = 1 };
	struct net_device dev_out = { .ifindex = 3, .net = &net };
	struct net_device dev_alt = { .ifindex = 4, .net = &net };
	struct net_device dev_in = { .ifindex = 2, .net = &net };
	struct rtable old = { .dst = { .dev = &dev_out, .valid = false, .mtu = 1500, .refs = 1,
				       .obsolete = DST_OBSOLETE_FORCE_CHK },
			      .rt_genid = 5, .rt_type = RTN_UNICAST,
			      .rt_gw_family = AF_INET, .rt_gw4 = 0xc0000201 };
	struct rtable back = { .dst = { .dev = &dev_in, .valid = true, .mtu = 1500, .refs = 1,
					.obsolete = DST_OBSOLETE_FORCE_CHK },
			       .rt_genid = 5, .rt_type = RTN_UNICAST };
	struct rtable same = old, moved = old, other_gw = old, small = old;
	struct dst_entry bundle = { .dev = &dev_out, .valid = true, .refs = 1 };
	struct nf_conn ct = { .net = &net, .refs = 1 };
	struct flow_offload flow = { .ct = &ct, .type = NF_FLOW_OFFLOAD_ROUTE,
				     .route_mark = 7, .route_dscp = 10 };
	struct flow_offload_tuple *t = &flow.tuplehash[0].tuple;

	same.dst.valid = true;
	same.rt_genid = 6;
	moved.dst.dev = &dev_alt;
	other_gw.rt_gw4 = 0xc0000202;
	small.dst.mtu = 1400;
	ct.tuplehash[0].tuple.src.u3.ip = 0x0a000002;	/* LAN host */
	ct.tuplehash[1].tuple.src.u3.ip = 0xc633640a;	/* server */
	ct.tuplehash[0].tuple.src.u.all = 40000;	/* client port */
	ct.tuplehash[1].tuple.src.u.all = 443;		/* server port */
	ct.tuplehash[0].tuple.dst.protonum = 6;
	ct.tuplehash[1].tuple.dst.protonum = 6;
	t->mtu = 1500;

	t->l3proto = NFPROTO_IPV4;
	t->dir = FLOW_OFFLOAD_DIR_ORIGINAL;
	t->xmit_type = FLOW_OFFLOAD_XMIT_DIRECT;
	t->dst_cache = &old.dst;
	t->dst_gen_ok = 5;
	flow.tuplehash[1].tuple.dir = FLOW_OFFLOAD_DIR_REPLY;
	flow.tuplehash[1].tuple.dst_cache = &back.dst;
	net_rt_genid = 6;
	route_lookups = 0;
	xfrm_bundle = NULL;

	/* Same device, next hop and MTU: valid, recorded for this generation. */
	route_result = &same;
	assert(nf_flow_dst_check(t));
	assert(route_lookups == 1 && t->dst_gen_ok == 6);
	assert(last_fl4.daddr == 0xc633640a && last_fl4.saddr == 0x0a000002);
	assert(last_fl4.flowi4_mark == 7 && last_fl4.flowi4_dscp == 10);
	assert(!last_fl4.flowi4_l3mdev);
	assert(last_fl4.flowi4_flags & FLOWI_FLAG_ANYSRC);
	assert(last_fl4.flowi4_proto == 6 && last_fl4.fl4_sport == 40000 &&
	       last_fl4.fl4_dport == 443);
	assert(same.dst.refs == 1);
	assert(t->dst_cache == &old.dst);	/* dst is kept, not swapped */
	/* Confirmed for this generation: no second lookup. */
	assert(nf_flow_dst_check(t) && route_lookups == 1);

	/* Each change after the next flush is a real one. */
	struct rtable *changed[] = { &moved, &other_gw, &small, NULL };
	for (unsigned int i = 0; i < sizeof(changed) / sizeof(changed[0]); i++) {
		net_rt_genid++;
		route_result = changed[i];
		assert(!nf_flow_dst_check(t));
		assert(t->dst_gen_ok == 6);
	}
	assert(moved.dst.refs == 1 && other_gw.dst.refs == 1 && small.dst.refs == 1);

	/* An IPsec policy now covers the flow: the plaintext path is stale. */
	net_rt_genid++;
	route_result = &same;
	xfrm_bundle = &bundle;
	assert(!nf_flow_dst_check(t));
	assert(same.dst.refs == 1 && bundle.refs == 1);
	xfrm_bundle = NULL;

	/* An IPsec policy for tcp/443 only must still match this flow. */
	net_rt_genid++;
	route_result = &same;
	xfrm_bundle = &bundle;
	xfrm_sel_proto = 6;
	xfrm_sel_dport = 443;
	assert(!nf_flow_dst_check(t));
	xfrm_bundle = NULL;
	xfrm_sel_proto = 0;
	xfrm_sel_dport = 0;

	/* The device MTU dropped: both dsts read the live MTU, the flow's is stale. */
	net_rt_genid++;
	old.dst.mtu = 0;
	same.dst.mtu = 0;
	dev_out.mtu = 1400;
	assert(!nf_flow_dst_check(t));
	dev_out.mtu = 1500;
	assert(nf_flow_dst_check(t));
	old.dst.mtu = 1500;
	same.dst.mtu = 1500;

	/* Forwarding turned off on the ingress device. */
	net_rt_genid++;
	dev_in.no_forwarding = true;
	assert(!nf_flow_dst_check(t));
	dev_in.no_forwarding = false;

	/* A policy rule that matches the input interface: output lookups cannot see it. */
	net_rt_genid++;
	iif_rules = true;
	assert(!nf_flow_dst_check(t));
	iif_rules = false;

	/* Inside one VRF the route is looked up in that VRF... */
	net_rt_genid++;
	dev_in.vrf = dev_out.vrf = 50;
	assert(nf_flow_dst_check(t));
	assert(last_fl4.flowi4_l3mdev == 50);
	/* ...and a flow that crosses VRFs is not confirmed from either table. */
	net_rt_genid++;
	dev_out.vrf = 0;
	assert(!nf_flow_dst_check(t));
	dev_out.vrf = 51;
	assert(!nf_flow_dst_check(t));
	dev_in.vrf = dev_out.vrf = 0;

	/* A NATed flow whose translated keys now match an IPsec policy. */
	net_rt_genid++;
	snat_policy = true;
	assert(!nf_flow_dst_check(t));
	snat_policy = false;

	/* A killed dst (PMTU or redirect exception, device gone) is not rescued. */
	route_lookups = 0;
	old.dst.obsolete = DST_OBSOLETE_KILL;
	assert(!nf_flow_dst_check(t) && route_lookups == 0);
	old.dst.obsolete = DST_OBSOLETE_FORCE_CHK;

	/* IPv6 and IPsec-transmit tuples keep the plain check. */
	t->l3proto = NFPROTO_IPV6;
	assert(!nf_flow_dst_check(t) && route_lookups == 0);
	t->l3proto = NFPROTO_IPV4;
	t->xmit_type = FLOW_OFFLOAD_XMIT_XFRM;
	assert(!nf_flow_dst_check(t) && route_lookups == 0);
	t->xmit_type = FLOW_OFFLOAD_XMIT_DIRECT;
	/* Tunnel tuples: dst_cache is the outer route, not this flow's. */
	t->tun_num = 1;
	assert(!nf_flow_dst_check(t) && route_lookups == 0);
	t->tun_num = 0;

	/* GC keeps a hardware flow whose route only went stale... */
	{
		struct nf_flowtable ft = { .flags = NF_FLOWTABLE_HW_OFFLOAD, .net = &net };

		reset_counters();
		net_rt_genid++;
		route_result = &same;
		set_bit(NF_FLOW_HW, &flow.flags);
		ct.status = 1UL << IPS_OFFLOAD_BIT;
		flow.timeout = nf_flowtable_time_stamp + 100;
		nf_flow_offload_gc_step(&ft, &flow, NULL);
		assert(teardowns == 0 && !test_bit(NF_FLOW_TEARDOWN, &flow.flags));

		/* ...and tears it down when the route changed. */
		net_rt_genid++;
		route_result = &moved;
		nf_flow_offload_gc_step(&ft, &flow, NULL);
		assert(teardowns == 1 && test_bit(NF_FLOW_TEARDOWN, &flow.flags));
	}
	route_result = NULL;
	assert(warn_count == 0);
}

int main(void)
{
	test_direct_dst_check_and_gc();
	test_do_cleanup_vlan_and_bridge_blackhole();
	test_fence_blocks_add_and_refresh();
	test_work_add_teardown_race();
	test_revoke_match_settled_and_unsettled();
	test_ipv4_route_revalidation();
	puts("nf_flow_revocation: OK (6/6 suites)");
	return 0;
}
