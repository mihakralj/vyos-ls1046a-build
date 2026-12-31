// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - flow_offload subsystem (PR8 / M1.4 + PR14j ingress-only bind).
 *
 * Implements the `flow_block_cb` dispatcher that the in-tree dpaa
 * patch (PR11/M2.2 - `0002-dpaa-eth-flow-block.patch`) plugs into the
 * `dpaa_setup_tc()` path.
 *
 * Ingress-vs-egress binding: the port-bind decision is deferred from
 * FLOW_BLOCK_BIND to FLOW_CLS_REPLACE.  At REPLACE time the rule carries
 * a REDIRECT/MIRRED action with the egress target, so the netdev whose
 * block received the REPLACE is unambiguously the INGRESS netdev (the one
 * that matched the 5-tuple); egress-only netdevs never receive a REPLACE
 * for which they are the source, so they never consume the single-port-
 * per-scheme KGSE_MV slot.  FLOW_BLOCK_BIND only installs the block_cb
 * (so we see the REPLACE events); it does not touch silicon.
 * (Previously a FIRST-BIND scheme bound the wrong netdev - see git log.)
 *
 * Translation shape (FLOW_CLS_* -> fdo_flow_*):
 *
 *   FLOW_CLS_REPLACE: parse match into fdo_flow_key, parse action into
 *     action_flags + oif, resolve neighbour MAC for the egress netdev
 *     (so the OH-port INSRT_GENERIC can push a real L2 header), bind
 *     KG to this netdev's FMan port id (idempotent), then call
 *     fdo_flow_insert().
 *
 *   FLOW_CLS_DESTROY: fdo_flow_remove(table, cookie).
 *
 *   FLOW_CLS_STATS: fdo_flow_get_stats() into flow_stats_update().
 *
 * Spec ref: fdo-rewrite-spec.md §4.3 (flow_block_cb integration),
 * §11.1 (M2 perf gate).
 */

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/mm.h>			/* virt_addr_valid() guard in fdo_z11_other_src_* */
#include <linux/in.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#include <linux/list.h>
#include <linux/jhash.h>
#include <linux/mutex.h>
#include <linux/spinlock.h>
#include <linux/netdevice.h>
#include <net/sch_generic.h>
#include <linux/if_arp.h>		/* ARPHRD_PPP: T-M6-SP4 session-down flush */
#include <linux/if_pppox.h>		/* PPPOE_SES_HLEN: decap MTU bound */
#include <linux/inetdevice.h>
#include <linux/of.h>
#include <linux/string.h>
#include <linux/if_ether.h>
#include <linux/if_bridge.h>
#include <linux/if_vlan.h>
#include <linux/etherdevice.h>
#include <linux/hex.h>
#include <linux/workqueue.h>
#include <linux/jiffies.h>
#include <net/flow_offload.h>
#include <net/pkt_cls.h>
#include <net/tcx.h>
#include <net/arp.h>
#include <net/ndisc.h>
#include <net/neighbour.h>
#include <net/netevent.h>
#include <linux/fsl/dpaa_wgfp.h>
#include <net/ipv6.h>
#include <net/netfilter/nf_conntrack.h>
#include <net/netfilter/nf_conntrack_ecache.h>	/* IPCT_ASSURED for offloaded UDP */
#include <net/netfilter/nf_conntrack_acct.h>	/* S6 volume gate */
#include <net/netfilter/nf_conntrack_timestamp.h>	/* age gate: ct start */
#include <net/route.h>		/* rt_nexthop(): routed-endpoint next hop */
#include <net/ip6_route.h>	/* rt6_nexthop() */
#include <net/addrconf.h>
#include <net/l3mdev.h>
#include <net/fib_notifier.h>	/* G3: route-change retirement */
#include <net/ip_fib.h>
#include <net/ip6_fib.h>
#include <net/net_namespace.h>
#include <net/netfilter/nf_flow_table.h>
#include <net/netfilter/nf_conntrack_zones.h>
#include <net/xfrm.h>
#include <uapi/linux/fdo/fdo.h>
#include "include/fdo_internal.h"
#include "include/fdo_neigh_compat.h"
#include <linux/fs.h>
#include <linux/file.h>
#include <linux/fsl/dpaa_flow_offload.h>
#include <linux/fsl/fman_pcd.h>       /* F-109: fman_pcd_fe_flow_add/del, fman_pcd_fe_flow_action */
#include <linux/unaligned.h>
#include <linux/debugfs.h>	/* X2 natpt probe node */
#include <linux/seq_file.h>
#include <linux/inet.h>		/* in4_pton/in6_pton */
#include <linux/uaccess.h>

/*
 * Single-image OOT re-declares (board patches 0121 + 0104).
 *
 * The retired ask-flavor entry mechanism (<linux/fsl/dpaa_flow_offload.h> +
 * struct dpaa_flow_offload_ops + dpaa_register/unregister_flow_offload_handler)
 * does not exist on the common board substrate.  fdo.ko now enters solely via
 * the mainline flow_indr_dev_register() path and derives a netdev's ingress
 * BMI port id from the board-exported resolvers instead of the retired
 * dpaa_get_fman_port_id():
 *   dpaa_get_rx_fman_port(dev) -> ingress RX struct fman_port   (board 0121)
 *   fman_port_get_id(port)     -> BMI hard port id              (board 0104)
 * fdo_dpaa_get_fman_port_id() keeps the old (dev, *pid) -> 0/err call shape
 * the REPLACE/UNBIND handlers below were written against (NULL/non-dpaa dev
 * -> -ENODEV, which the handlers treat as the graceful SW-only fallback).
 */
struct fman_port;
struct fman_port *dpaa_get_rx_fman_port(struct net_device *dev);
u8 fman_port_get_id(struct fman_port *port);

static inline int fdo_dpaa_get_fman_port_id(struct net_device *dev, u8 *pid)
{
	struct fman_port *port;

	/*
	 * T-M6-8: a routed flow whose ingress/egress is an 802.1Q VLAN
	 * sub-interface (eth3.100) resolves against the VIF netdev, but the
	 * FMan classifier and BMI port live on the PHYSICAL lower device. The
	 * VID and the pop/push intent come from the flow's VLAN match/actions
	 * (F-233), NOT from the netdev identity, so it is always correct to
	 * resolve the physical FMan port from the vif's real device here.
	 * dpaa_get_rx_fman_port() returns NULL for a vif, which previously left
	 * VLAN-routed flows unresolved (stuck pending -> SW fallback).
	 */
	if (is_vlan_dev(dev))
		dev = vlan_dev_real_dev(dev);

	port = dpaa_get_rx_fman_port(dev);
	if (!port)
		return -ENODEV;
	*pid = fman_port_get_id(port);
	return 0;
}

/*
 * PR14z17: file-scope first-arrival latch (hoisted from function-scope
 * static in PR14z5).  The FLOW_BLOCK_UNBIND handler resets this back
 * to 0xff between nft flowtable load cycles so a second `nft -f` run
 * does not see the previous run's pipeline assignment.  cmpxchg on a
 * `u8` is supported on arm64 via __cmpxchg_small (kernel 6.18).
 */
static u8 fdo_flow_first_pid = 0xff;

static bool fdo_vlan_push_only = true;
module_param_named(vlan_push_only, fdo_vlan_push_only, bool, 0644);
MODULE_PARM_DESC(vlan_push_only,
		 "Offload push-only VLAN flows (untagged ingress -> tagged egress); "
		 "needs the RX internal margin from patch 0217 (default on)");

/* W3-1 / W3-2: opt-in hardware offload gates (default off until cold-boot DUT1
 * wire-PCP and FMPR_PxCTPID 0x88A8 verification passes). */
static bool fdo_dscp_pcp_offload;
static int fdo_flow_dscp_pcp_flush(void);

static int fdo_dscp_pcp_offload_set(const char *val, const struct kernel_param *kp)
{
	bool enabled;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	rc = kstrtobool(val ? val : "1", &enabled);
	if (rc)
		goto out;
	mutex_lock(&fdo_killswitch_mutex);
	WRITE_ONCE(fdo_dscp_pcp_offload, enabled);
	if (!enabled)
		rc = fdo_flow_dscp_pcp_flush();
	mutex_unlock(&fdo_killswitch_mutex);
out:
	module_put(THIS_MODULE);
	return rc;
}

static const struct kernel_param_ops fdo_dscp_pcp_offload_ops = {
	.set = fdo_dscp_pcp_offload_set,
	.get = param_get_bool,
};
module_param_cb(dscp_pcp_offload, &fdo_dscp_pcp_offload_ops, &fdo_dscp_pcp_offload, 0644);
MODULE_PARM_DESC(dscp_pcp_offload,
		 "W3-1: enable INSERT_VLAN_HDR bit 30 DSCP->PCP lookup on the "
		 "FMan's registered DSCP->PCP owner port (fman_pcd fe_pcp_map) "
		 "with homogeneous VLAN egress-qos-map (default off)");

static bool fdo_qinq_offload;
module_param_named(qinq_offload, fdo_qinq_offload, bool, 0644);
MODULE_PARM_DESC(qinq_offload,
		 "W3-2: enable 2-tag QinQ (802.1ad/802.1Q) VLAN push offload "
		 "via INSERT_VLAN_HDR num_hdrs=2 (default off)");

/* W3-2: resolve the target egress VLAN upper for single-tag or 2-tag QinQ push. */
static struct net_device *
fdo_find_push_vlan_dev_rcu(struct net_device *base,
			   const struct fdo_flow_key *key)
{
	u16 vid = ntohs(key->vlan_push_tci) & VLAN_VID_MASK;

	if (key->vlan_edit_flags & FDO_VLANF_PUSH2) {
		u16 outer_vid = ntohs(key->vlan_push_tci2) & VLAN_VID_MASK;
		struct net_device *outer;

		outer = __vlan_find_dev_deep_rcu(base, key->vlan_push_tpid2,
						 outer_vid);
		if (!outer)
			return NULL;
		return __vlan_find_dev_deep_rcu(outer, key->vlan_push_tpid, vid);
	}
	return __vlan_find_dev_deep_rcu(base, key->vlan_push_tpid, vid);
}

/* W3-1: compare two VLAN netdevs' full egress_priority_map hash tables under RCU. */
static bool fdo_vlan_egress_maps_equal_rcu(const struct net_device *a,
					   const struct net_device *b)
{
	const struct vlan_dev_priv *pa = vlan_dev_priv(a);
	const struct vlan_dev_priv *pb = vlan_dev_priv(b);
	unsigned int bucket;

	if (pa->nr_egress_mappings != pb->nr_egress_mappings)
		return false;
	for (bucket = 0; bucket < ARRAY_SIZE(pa->egress_priority_map); bucket++) {
		const struct vlan_priority_tci_mapping *mp;

		for (mp = rcu_dereference(pa->egress_priority_map[bucket]);
		     mp;
		     mp = rcu_dereference(mp->next)) {
			if (vlan_dev_get_egress_qos_mask(
				    (struct net_device *)b, mp->priority) !=
			    mp->vlan_qos)
				return false;
		}
	}
	return true;
}

struct fdo_vlan_homog_ctx {
	const struct net_device *ref_vlan;
	bool conflict;
};

static int fdo_vlan_homog_walk_cb(struct net_device *upper,
				  struct netdev_nested_priv *priv)
{
	struct fdo_vlan_homog_ctx *ctx = priv->data;

	if (!is_vlan_dev(upper) || upper == ctx->ref_vlan)
		return 0;
	if (!fdo_vlan_egress_maps_equal_rcu(ctx->ref_vlan, upper)) {
		ctx->conflict = true;
		return 1;
	}
	return 0;
}

/* W3-1: fail-closed per-port DSCP->PCP homogeneity check. Unwraps all nested
 * VLAN levels to the physical port and walks all upper VLAN devices under RCU. */
static bool fdo_vlan_port_dscp_pcp_homogeneous(const struct net_device *phys,
					       const struct net_device *egress_vlan)
{
	struct fdo_vlan_homog_ctx ctx = {
		.ref_vlan = egress_vlan,
		.conflict = false,
	};
	struct netdev_nested_priv priv = {
		.data = &ctx,
	};

	if (!phys || !egress_vlan || !is_vlan_dev(egress_vlan))
		return true;
	while (is_vlan_dev(phys))
		phys = vlan_dev_real_dev(phys);
	netdev_walk_all_upper_dev_rcu((struct net_device *)phys,
				      fdo_vlan_homog_walk_cb, &priv);
	return !ctx.conflict;
}

/* W3-1: bit 30 (1), no bit 30 (0) or software fallback (<0) from the
 * fman_pcd_dscp_pcp_port_state() of the egress port. The hardware map is
 * FMan-global, so only its owner port may set bit 30, and an owner whose
 * map is not constant per DSCP group of 8 stays in software. */
static int fdo_dscp_pcp_decide(bool homogeneous, int port_state)
{
	if (port_state < 0)
		return -EOPNOTSUPP;
	if (!port_state)
		return 0;
	return homogeneous ? 1 : -EOPNOTSUPP;
}

/* Shared with the bridge offload: a bridge access->trunk push is the same
 * frame-growing push-only case. */
bool fdo_vlan_push_only_enabled(void)
{
	return READ_ONCE(fdo_vlan_push_only);
}

static bool fdo_ipv6_hw_frag = true;
static bool fdo_ipv6_hw_frag_disable_incomplete;
static int fdo_flow_v6_frag_flush_sync(void);

static int fdo_ipv6_hw_frag_set(const char *val, const struct kernel_param *kp)
{
	bool enabled, prev;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	rc = kstrtobool(val ? val : "1", &enabled);
	if (rc)
		goto out;
	mutex_lock(&fdo_killswitch_mutex);
	if (enabled && fdo_ipv6_hw_frag_disable_incomplete) {
		rc = -EBUSY;
		goto unlock;
	}
	prev = READ_ONCE(fdo_ipv6_hw_frag);
	WRITE_ONCE(fdo_ipv6_hw_frag, enabled);
	if (fdo_hw_is_ready() && !enabled &&
	    (prev || fdo_ipv6_hw_frag_disable_incomplete)) {
		rc = fdo_flow_v6_frag_flush_sync();
		fdo_ipv6_hw_frag_disable_incomplete = rc != 0;
		if (rc)
			pr_err("fdo: flow_offload: IPv6 HW frag disable incomplete (%d); hardware records may remain, resolve retained owners or cold boot before enabling\n",
			       rc);
	}
unlock:
	mutex_unlock(&fdo_killswitch_mutex);
out:
	module_put(THIS_MODULE);
	return rc;
}

static const struct kernel_param_ops fdo_ipv6_hw_frag_ops = {
	.set = fdo_ipv6_hw_frag_set,
	.get = param_get_bool,
};
module_param_cb(ipv6_hw_frag, &fdo_ipv6_hw_frag_ops, &fdo_ipv6_hw_frag, 0644);
MODULE_PARM_DESC(ipv6_hw_frag,
		 "Offload IPv6 flows whose egress MTU is below the ingress port MTU "
		 "with the microcode fragmenter (default 1 for vendor NXP ASK parity; "
		 "clearing to 0 keeps such flows in software so the kernel sends "
		 "Packet Too Big per RFC 8200, revoking both SW flowtable entries "
		 "and live HW records)");

/*
 * Offload only flows that have lived offload_delay_ms. Short connections then
 * finish in the software fast path, so conntrack sees their FIN/RST (the
 * hardware path swallows them and the entry would linger ESTABLISHED for the
 * whole established timeout), and they cost no hardware insert or delete. A
 * refused REPLACE is retried by nf_flowtable's flow_offload_refresh() at most
 * once a second, and only while packets still pass through software, so any
 * value below ~1000 means "offload at the first retry" (~1 s), unless the
 * conntrack is already older than the gate when its first REPLACE arrives
 * (fdo_offload_ct_older_than(), conntrack timestamps on). VyOS sets it
 * from `firewall global-options hardware-offload-delay` (vyos-1x-055).
 * First-REPLACE times live in a value xarray keyed by cookie until DESTROY
 * or the last block unbind erases them; they are not
 * erased on install, because each REPLACE reaches every bound block and all
 * of them (true ingress and egress-side echo) must judge the age against the
 * same time. 0 = offload at the first REPLACE. Default 0 since 2026-10-15
 * (vendor parity: cmm offloads within the handshake, 7-14 frames reach the
 * kernel; a delay made FDO forward the first ~1 s in software).
 */
static unsigned int fdo_offload_delay_ms;
module_param_named(offload_delay_ms, fdo_offload_delay_ms, uint, 0644);

/* F-266 diagnostics: unratelimited REPLACE/DESTROY trace with 5-tuple ports */
static bool fdo_f266_trace;
module_param_named(f266_trace, fdo_f266_trace, bool, 0644);
MODULE_PARM_DESC(f266_trace,
		 "Trace every flow REPLACE/DESTROY with cookie, ports and ordering (default off)");
MODULE_PARM_DESC(offload_delay_ms,
		 "Minimum flow age before hardware offload, in ms (default 0: "
		 "offload at the first REPLACE, like the vendor, except during a "
		 "new-flow flood, see offload_flood_rate; a nonzero value delays by "
		 "about a second, see the comment above)");

static DEFINE_XARRAY(fdo_offload_first_seen);

/*
 * Flood-adaptive gate: while new connections arrive faster than
 * offload_flood_rate per second, the age gate is at least
 * FDO_OFFLOAD_FLOOD_DELAY_MS, so a mice flood stays in software (S7 rejects it
 * without the lifecycle lock) while a quiet box offloads at the first REPLACE
 * like the vendor. Arrivals are counted when a cookie's first-seen stamp is
 * stored, two cookies (directions) per connection, over one-second windows;
 * the flood state holds for the current and the previous window. 0 = no flood
 * detection, the configured offload_delay_ms alone.
 */
static unsigned int fdo_offload_flood_rate = 1000;
module_param_named(offload_flood_rate, fdo_offload_flood_rate, uint, 0644);
MODULE_PARM_DESC(offload_flood_rate,
		 "New connections per second above which hardware offload waits at "
		 "least 500 ms (mice-flood protection; default 1000, 0 = off)");
/* ponytail: fixed floor, the measured S7/§3.0 setting; a param if a rig needs another */
#define FDO_OFFLOAD_FLOOD_DELAY_MS 500

static atomic_t fdo_offload_new_cur;		/* stamps in the current window */
static unsigned int fdo_offload_new_prev;	/* stamps in the window before */
static unsigned long fdo_offload_win_start;	/* 0 = no window yet */

static void fdo_offload_rate_note(void)
{
	unsigned long start = READ_ONCE(fdo_offload_win_start), now = jiffies;

	if (!(start && time_before(now, start + HZ)) &&
	    cmpxchg(&fdo_offload_win_start, start, now) == start) {
		/* a window followed by a quiet one leaves no flood behind */
		if (start && time_before(now, start + 2 * HZ)) {
			WRITE_ONCE(fdo_offload_new_prev,
				   atomic_xchg(&fdo_offload_new_cur, 0));
		} else {
			atomic_set(&fdo_offload_new_cur, 0);
			WRITE_ONCE(fdo_offload_new_prev, 0);
		}
	}
	atomic_inc(&fdo_offload_new_cur);
}

static bool fdo_offload_flooding(void)
{
	unsigned int thr = READ_ONCE(fdo_offload_flood_rate) * 2;
	unsigned long start = READ_ONCE(fdo_offload_win_start);

	if (!thr || !start || time_after_eq(jiffies, start + 2 * HZ))
		return false;
	return (unsigned int)atomic_read(&fdo_offload_new_cur) > thr ||
	       READ_ONCE(fdo_offload_new_prev) > thr;
}

static unsigned int fdo_offload_gate_ms(unsigned int ms)
{
	return fdo_offload_flooding() ? max(ms, FDO_OFFLOAD_FLOOD_DELAY_MS) : ms;
}

/* The conntrack behind a REPLACE cookie, or NULL. Lifetime: called from
 * the REPLACE work item, whose NF_FLOW_PENDING bit keeps the flow (and its ct
 * reference) alive; no pointer is kept. */
static const struct nf_conn *fdo_cookie_ct(unsigned long cookie)
{
	const struct flow_offload_tuple *t;
	int dir;

	if (!cookie || !virt_addr_valid((void *)cookie))
		return NULL;
	t = (const struct flow_offload_tuple *)cookie;
	dir = t->dir;
	if (dir < 0 || dir >= FLOW_OFFLOAD_DIR_MAX)
		return NULL;
	return container_of(t, struct flow_offload, tuplehash[dir].tuple)->ct;
}

/* True when the connection was confirmed at least @ms ago. Needs the conntrack
 * timestamp extension (net.netfilter.nf_conntrack_timestamp=1, new conntracks
 * only); without it, or if the wall clock stepped back, it answers false and the
 * first-REPLACE stamp alone decides. */
static bool fdo_offload_ct_older_than(unsigned long cookie, unsigned int ms)
{
	const struct nf_conn *ct = fdo_cookie_ct(cookie);
	const struct nf_conn_tstamp *ts = ct ? nf_conn_tstamp_find(ct) : NULL;
	u64 start = ts ? READ_ONCE(ts->start) : 0, now = ktime_get_real_ns();

	return start && now > start && now - start >= (u64)ms * NSEC_PER_MSEC;
}

/* True while @cookie is younger than the gate (offload_delay_ms, raised to the
 * flood floor during a flood). The first REPLACE stores the stamp and counts the
 * arrival; on memory pressure the flow is offloaded at once. Age counts from the
 * conntrack's creation when the timestamp extension has it: the nft packet gate
 * (`ct packets >= N`) makes the first REPLACE late for slow flows, and a refused
 * REPLACE costs a full second before flow_offload_refresh() retries it. The
 * creation time is the same for every bound block and both directions, so the
 * blocks still agree (see the comment above fdo_offload_delay_ms). */
static bool fdo_offload_too_young(unsigned long cookie)
{
	unsigned int ms = READ_ONCE(fdo_offload_delay_ms);
	void *e;

	if (!ms && !READ_ONCE(fdo_offload_flood_rate))
		return false;
	e = xa_load(&fdo_offload_first_seen, cookie);
	if (!xa_is_value(e)) {
		if (xa_err(xa_store(&fdo_offload_first_seen, cookie,
				    xa_mk_value(jiffies), GFP_KERNEL)))
			return false;
		fdo_offload_rate_note();
		ms = fdo_offload_gate_ms(ms);
		return ms && !fdo_offload_ct_older_than(cookie, ms);
	}
	ms = fdo_offload_gate_ms(ms);
	return ms && time_before(jiffies, xa_to_value(e) + msecs_to_jiffies(ms)) &&
	       !fdo_offload_ct_older_than(cookie, ms);
}

/*
 * S6 static volume gate (plans/FDO-FLOW-SCALING-PLAN.md §3.3): keep a flow in
 * software until its connection has carried offload_min_packets OR
 * offload_min_bytes, counted over both directions so the two REPLACEs of a
 * connection decide alike. 0/0 (default) = off. The counters come from conntrack
 * accounting (net.netfilter.nf_conntrack_acct=1, new conntracks only); without
 * it the gate fails open. A deferred flow is retried by flow_offload_refresh()
 * at most once a second while it still passes through software.
 */
static unsigned int fdo_offload_min_packets;
module_param_named(offload_min_packets, fdo_offload_min_packets, uint, 0644);
MODULE_PARM_DESC(offload_min_packets,
		 "Packets (both directions) a connection must carry before hardware offload (default 0: off)");
static unsigned int fdo_offload_min_bytes;
module_param_named(offload_min_bytes, fdo_offload_min_bytes, uint, 0644);
MODULE_PARM_DESC(offload_min_bytes,
		 "Bytes (both directions) a connection must carry before hardware offload (default 0: off)");
static DEFINE_RATELIMIT_STATE(fdo_offload_no_acct_rs, 60 * HZ, 1);

static bool fdo_offload_too_small(unsigned long cookie)
{
	unsigned int mp = READ_ONCE(fdo_offload_min_packets);
	unsigned int mb = READ_ONCE(fdo_offload_min_bytes);
	const struct nf_conn *ct;
	struct nf_conn_acct *acct;
	u64 packets, bytes;

	if (!mp && !mb)
		return false;
	ct = fdo_cookie_ct(cookie);
	acct = ct ? nf_conn_acct_find(ct) : NULL;
	if (!acct) {
		if (__ratelimit(&fdo_offload_no_acct_rs))
			pr_warn("fdo: offload_min_packets/bytes set but conntrack accounting is off (net.netfilter.nf_conntrack_acct=1); offloading ungated\n");
		return false;
	}
	packets = atomic64_read(&acct->counter[0].packets) +
		  atomic64_read(&acct->counter[1].packets);
	bytes = atomic64_read(&acct->counter[0].bytes) +
		atomic64_read(&acct->counter[1].bytes);
	return !((mp && packets >= mp) || (mb && bytes >= mb));
}

/* KUnit drives REPLACE directly and expects an immediate install. */
unsigned int fdo_flow_offload_set_delay_ms(unsigned int ms)
{
	return xchg(&fdo_offload_delay_ms, ms);
}
EXPORT_SYMBOL_GPL(fdo_flow_offload_set_delay_ms);

/* ------------------------------------------------------------------------- */
/* PR14j: direction classification helper                                     */
/*                                                                            */
/* Used by fdo_flow_offload_setup_tc(FLOW_BLOCK_BIND) for logging only;       */
/* the actual ingress-vs-egress decision in PR14j is made at FLOW_CLS_REPLACE */
/* time (see fdo_flow_offload_replace() below) when the REDIRECT target is    */
/* visible.  At FLOW_BLOCK_BIND we don't have enough context to know which    */
/* end of the flow this netdev is going to be.                                */
/*                                                                            */
/* The walk: from dev->dev.parent->of_node (the platform device's DT node)    */
/* walk upward via of_get_next_parent(), looking for a node with the          */
/* "fsl,fman-memac" compatible or "fsl,fman-mac-rx"/"fsl,fman-mac-tx"         */
/* phandle properties.  DPAA1 MACs always have BOTH rx and tx phandles, so    */
/* the helper returns FDO_DIR_INGRESS for any MAC that has an rx phandle      */
/* pointing at a "*-rx" port (= all DPAA1 MACs) and falls back to             */
/* FDO_DIR_EGRESS / FDO_DIR_UNKNOWN otherwise.                                */
/*                                                                            */
/* This is intentionally weak; the real binding decision is in the REPLACE    */
/* path.  The helper exists so kunit can exercise the of_node parsing logic   */
/* and so future PR14k/l revisions can elevate it.                            */
/* ------------------------------------------------------------------------- */

static bool fdo_node_is_rx_port(const struct device_node *np)
{
	if (!np)
		return false;
	return of_device_is_compatible(np, "fsl,fman-port-1g-rx")  ||
	       of_device_is_compatible(np, "fsl,fman-port-10g-rx") ||
	       of_device_is_compatible(np, "fsl,fman-v3-port-rx");
}

static bool fdo_node_is_tx_port(const struct device_node *np)
{
	if (!np)
		return false;
	return of_device_is_compatible(np, "fsl,fman-port-1g-tx")  ||
	       of_device_is_compatible(np, "fsl,fman-port-10g-tx") ||
	       of_device_is_compatible(np, "fsl,fman-v3-port-tx");
}

int fdo_flow_offload_classify_dir(const struct net_device *dev)
{
	struct device_node *mac_np;
	struct device_node *port_np;
	struct device *parent;
	int dir = FDO_DIR_UNKNOWN;

	if (!dev)
		return FDO_DIR_UNKNOWN;

	parent = dev->dev.parent;
	if (!parent || !parent->of_node)
		return FDO_DIR_UNKNOWN;

	/* Walk up to the MAC node carrying the rx/tx phandle properties. */
	mac_np = of_node_get(parent->of_node);
	while (mac_np) {
		struct device_node *tmp;

		if (of_device_is_compatible(mac_np, "fsl,fman-memac") ||
		    of_get_property(mac_np, "fsl,fman-mac-rx", NULL) ||
		    of_get_property(mac_np, "fsl,fman-mac-tx", NULL))
			break;

		tmp = of_get_next_parent(mac_np);
		mac_np = tmp;
	}

	if (!mac_np)
		return FDO_DIR_UNKNOWN;

	port_np = of_parse_phandle(mac_np, "fsl,fman-mac-rx", 0);
	if (port_np) {
		if (fdo_node_is_rx_port(port_np))
			dir = FDO_DIR_INGRESS;
		of_node_put(port_np);
	}

	if (dir == FDO_DIR_UNKNOWN) {
		port_np = of_parse_phandle(mac_np, "fsl,fman-mac-tx", 0);
		if (port_np) {
			if (fdo_node_is_tx_port(port_np))
				dir = FDO_DIR_EGRESS;
			of_node_put(port_np);
		}
	}

	of_node_put(mac_np);
	return dir;
}
EXPORT_SYMBOL_GPL(fdo_flow_offload_classify_dir);

/* ------------------------------------------------------------------------- */
/* PR14j: neighbour resolution for OH-port MANIP_INSRT_GENERIC                */
/*                                                                            */
/* The OH-port chain pushes a fresh 14-byte L2 header onto the rewritten      */
/* IPv4 packet (next_hop_mac, egress_mac, ETH_P_IP).  We need both MACs at    */
/* FLOW_CLS_REPLACE time so the per-flow fman_pcd_manip can be created in    */
/* fdo_hw_flow_insert_v4_tcp().                                               */
/*                                                                            */
/*   egress_mac    = the egress netdev's own MAC (dev_addr)                   */
/*   next_hop_mac  = neigh_lookup(arp_tbl, dst_ip, egress_dev) and check      */
/*                   NUD_CONNECTED|NUD_REACHABLE|NUD_PERMANENT.  If the       */
/*                   neighbour is not yet resolved we leave next_hop_mac      */
/*                   zero; fdo_hw_flow_insert_v4_tcp() returns -EAGAIN and    */
/*                   the SW path handles the flow until the neighbour         */
/*                   resolves and the next retry succeeds.                    */
/* ------------------------------------------------------------------------- */

static void fdo_resolve_neigh_v4(struct net_device *egress_dev,
				 __be32 dst_ip,
				 u8 *out_next_hop_mac,
				 u8 *out_egress_mac)
{
	struct neighbour *n;
	u32 dst_key = (__force u32)dst_ip;

	memset(out_next_hop_mac, 0, ETH_ALEN);
	memset(out_egress_mac,   0, ETH_ALEN);

	if (!egress_dev)
		return;

	memcpy(out_egress_mac, egress_dev->dev_addr, ETH_ALEN);

	n = neigh_lookup(fdo_arp_table(egress_dev), &dst_key, egress_dev);
	if (!n)
		return;

	/*
	 * PR14y: accept any NUD_VALID state (which includes STALE,
	 * DELAY, PROBE in addition to REACHABLE/PERMANENT/NOARP).
	 * A STALE neighbour still has a valid n->ha — STALE only means
	 * "no recent confirmation traffic", not "MAC unknown".  The
	 * earlier PR14j mask of CONNECTED|REACHABLE|PERMANENT rejected
	 * every STALE entry, which is the dominant state for ARP
	 * entries refreshed >30 s ago.  Result was every nft-flowtable
	 * REPLACE returning -EAGAIN ("neigh unresolved") even though
	 * the kernel had a perfectly good lladdr cached.  The full
	 * M2 gate (16 parallel iperf3 streams over a single 5-tuple
	 * pair) measured 6.853 Gbps at 63 % CPU with the narrow mask
	 * because all flows fell back to the SW fastpath.
	 *
	 * Reference: include/net/neighbour.h
	 *   #define NUD_VALID  (NUD_PERMANENT|NUD_NOARP|NUD_REACHABLE| \
	 *                       NUD_PROBE|NUD_STALE|NUD_DELAY)
	 * NUD_VALID is exactly "n->ha is meaningful".  Anything not
	 * in NUD_VALID (NONE/INCOMPLETE/FAILED) has no MAC and must
	 * still bounce to SW.
	 */
	read_lock_bh(&n->lock);
	if (n->nud_state & NUD_VALID)
		memcpy(out_next_hop_mac, n->ha, ETH_ALEN);
	read_unlock_bh(&n->lock);

	neigh_release(n);
}

/*
 * T-M6-1: IPv6 counterpart of fdo_resolve_neigh_v4().  nd_tbl keys are full
 * struct in6_addr values; accept the same NUD_VALID states because n->ha is
 * meaningful for REACHABLE/STALE/DELAY/PROBE/PERMANENT/NOARP.  The egress MAC
 * is the netdev's own source MAC; next-hop MAC comes from IPv6 NDISC.
 *
 * First IPv6 HW-HIT iteration intentionally does synchronous lookup only. If
 * unresolved, the existing preflight returns -EAGAIN and the kernel software
 * path carries the flow; fdo_neigh.c already observes nd_tbl events, but the
 * legacy pending queue is v4/__be32-specific and will be widened only after
 * the direct stable-neighbour path is silicon-proven.
 */
static void fdo_resolve_neigh_v6(struct net_device *egress_dev,
				 const struct in6_addr *dst_ip,
				 u8 *out_next_hop_mac,
				 u8 *out_egress_mac)
{
	struct neighbour *n;

	memset(out_next_hop_mac, 0, ETH_ALEN);
	memset(out_egress_mac,   0, ETH_ALEN);

	if (!egress_dev || !dst_ip)
		return;

	memcpy(out_egress_mac, egress_dev->dev_addr, ETH_ALEN);

	n = neigh_lookup(fdo_nd_table(egress_dev), dst_ip, egress_dev);
	if (!n)
		return;

	read_lock_bh(&n->lock);
	if (n->nud_state & NUD_VALID)
		memcpy(out_next_hop_mac, n->ha, ETH_ALEN);
	read_unlock_bh(&n->lock);

	neigh_release(n);
}

/* ------------------------------------------------------------------------- */
/* PR14y: deferred-insert pending queue + NETEVENT_NEIGH_UPDATE notifier.    */
/*                                                                            */
/* The kernel delivers FLOW_CLS_REPLACE for new flows BEFORE the next-hop    */
/* ARP/ND has resolved.  PR14y catches the unresolved REPLACE, parks the    */
/* cookie in a pending list, and replays the HW insert from the netevent     */
/* notifier the moment the neigh transitions to a NUD_VALID state.  Until   */
/* the retry succeeds the kernel SW flowtable carries the flow (the         */
/* per-flow forwarding decision still works in software, just at higher     */
/* CPU cost).                                                                */
/*                                                                            */
/* Bounded by FDO_FLOW_PENDING_MAX (see the note on that define for the      */
/* current value and how it was sized).  Beyond the cap we drop new          */
/* deferrals on the floor (counter pr_info'd, ratelimited) so a pathological */
/* burst can't pin unbounded memory.                                         */
/*                                                                            */
/* Lifetime: entries live until (a) neigh resolves and HW insert is replayed,*/
/* (b) FLOW_CLS_DESTROY arrives for the same cookie before resolution, or   */
/* (c) module unload.                                                        */
/* ------------------------------------------------------------------------- */

/*
 * PR14z2 (2026-05-18): raised from 256 → 4096 after M2 measurement on
 * 2026-05-18 captured `PR14y queue full (-28)` overflow within the
 * first 100 ms of iperf3 `-P 8` cold-start. With 8 parallel TCP
 * streams the kernel's nft flowtable emits ~16 FLOW_CLS_REPLACE
 * within the first millisecond (forward + reverse direction per
 * stream), and each one whose neigh is still NUD_INCOMPLETE lands
 * here. 256 was sized for steady-state churn, not for a thundering-
 * herd ARP-warmup. 4096 covers a /24 ARP table worst-case, costs
 * ~256 KB peak when fully populated (struct fdo_flow_pending is ~64 B
 * with cacheline padding), and is drained the moment each neigh
 * resolves — so the steady-state count under normal traffic remains
 * effectively zero.
 *
 * If even 4096 overflows, that is a legitimate "router is being DoS'd
 * by SYN flood at unresolvable next-hops" condition and the SW path
 * (which still carries the flow) is the correct backstop.
 */
#define FDO_FLOW_PENDING_MAX 4096

struct fdo_flow_pending {
	struct list_head        node;
	u64                     cookie;
	struct fdo_flow_key     key;
	u32                     oif;
	u32                     action_flags;
	int                     egress_ifindex;
	/*
	 * PR14z10 (2026-05-19): ingress-side ifindex captured at
	 * defer time. M2 telemetry (2026-05-19, PR14z9 build) showed
	 * PR14z9 poll ticking at 100 ms for the full 30 s test with
	 * scanned=227 resolved=0 pending=227 — i.e. the pending list
	 * never drained even though the next-hop ARP had long since
	 * resolved. Root cause: when nft flowtable emits the REPLACE
	 * for the REV direction (eth4 -> eth3 return traffic) the
	 * REDIRECT action's act->dev is eth3 (the egress for the
	 * reply path), so egress_ifindex captured eth3's ifindex.
	 * But the kernel's neigh lookup for the dst_ip in the rule's
	 * key happens against `egress_dev` (eth3) and the dst_ip
	 * itself is 10.99.1.2 (the lxc201 side that lives on eth3),
	 * so neigh resolution should work — yet poll's repeated
	 * dev_get_by_index_rcu(egress_ifindex=5) + neigh_lookup
	 * never returned NUD_VALID, while NETEVENT fired with
	 * dev->ifindex=6 (eth4) for the FORWARD direction's
	 * 10.11.1.2 -> eth4 ARP that resolved fine on its own.
	 *
	 * The asymmetry: nft flowtable delivers the SAME REPLACE
	 * cookie to BOTH block_cbs (the dedup at PR14r line 687
	 * suppresses the second silicon insert, but the FIRST-
	 * arrival can be EITHER block depending on registration
	 * order). For an eth3->eth4 forward stream the first-
	 * arrival block can be eth4 (block-cb registered on eth4
	 * sees the REPLACE first), in which case ingress_dev=eth4
	 * but act->dev=eth4 too (PR14z6 echo filter triggers and
	 * we return early) -- OR ingress_dev=eth3, act->dev=eth4,
	 * defer with egress_ifindex=6. The REV direction symmetric
	 * case: ingress_dev=eth4, act->dev=eth3, defer with
	 * egress_ifindex=5. But the dst_ip stored in the defer
	 * entry comes from the rule's key, which the kernel
	 * computed from the conntrack tuple — and for some REV
	 * cookies that key's dst_ip is the ORIGINAL direction's
	 * dst_ip (the L3 destination of the FORWARD packet that
	 * created the conntrack entry, 10.11.1.2), not the reply's
	 * dst_ip (10.99.1.2). That dst_ip is only resolvable on
	 * eth4, not on the stored egress_ifindex=eth3.
	 *
	 * Mitigation: also store the ingress_dev's ifindex at defer
	 * time, and in BOTH the poll and the netevent fast-path
	 * match against EITHER ifindex. Whichever device the kernel
	 * actually resolves the neighbour on is the one we use to
	 * pick up n->ha. The "wrong" pipeline tagging (FWD vs REV)
	 * is harmless because the PR14z5 first_pid latch already
	 * decided that at synchronous REPLACE time -- by the time
	 * the deferred replay lands, the silicon classifier is
	 * armed and the 5-tuple match still wins regardless of
	 * which cc_tree the cookie's CC slot lives in.
	 */
	int                     ingress_ifindex;
	int                     pppoe_session_ifindex;
	__be32                  dst_ip;
	enum fdo_hw_dir         dir;	/* pipeline bound at REPLACE time */
	unsigned long           jiffies_inserted;
	u64                     generation; /* A3: owner stamp for replay guard */
	u64                     vlan_epoch;
	u64                     pppoe_epoch;
	u64                     nat44_epoch;
	u64                     pppoe_session_epoch;
	u64                     policy_epoch;
	u64                     neigh_epoch;
};

enum fdo_g3_subsys {
	FDO_G3_FIB = 0,
	FDO_G3_DEV = 1,
	FDO_G3_FDB = 2,
};

static int fdo_policy_epoch_snapshot(u64 *epoch_out);
static bool fdo_policy_epoch_is_current(u64 epoch);
static u64 fdo_policy_mark_g3_dirty(enum fdo_g3_subsys subsys);
static void fdo_policy_mark_g3_settled(enum fdo_g3_subsys subsys, u64 epoch);
static void fdo_policy_note_unresolved(u32 count, bool identity_lost);
static void fdo_neigh_epoch_bump(int ifindex, u8 l3_proto, const u8 *ip);
static u64 fdo_neigh_epoch_read(int ifindex, u8 l3_proto, const u8 *ip);
static bool fdo_neigh_epoch_current(int ifindex, u8 l3_proto, const u8 *ip,
				    u64 epoch);
static void fdo_policy_revoke_exit(void);
static void fdo_flow_revoke_neigh_sw(int ifindex, u8 l3_proto,
				     const u8 *dst_ip, const u8 *new_mac,
				     const u8 (*old_macs)[ETH_ALEN],
				     unsigned int n_old_macs,
				     bool old_mac_overflow);

static int fdo_neigh_republish_fenced(struct fdo_flow_table *t, u64 cookie,
				      const struct fdo_flow_key *key, u32 oif,
				      u32 action_flags, enum fdo_hw_dir dir,
				      u64 generation, u64 policy_epoch,
				      u64 neigh_epoch, bool check_neigh);
static int fdo_neigh_republish(struct fdo_flow_table *t, u64 cookie,
			       const struct fdo_flow_key *key, u32 oif,
			       u32 action_flags, enum fdo_hw_dir dir,
			       u64 generation, u64 policy_epoch);
static bool fdo_pppoe_port_armed(int ifindex, u8 l3_proto);

static LIST_HEAD(fdo_flow_pending_list);
static DEFINE_SPINLOCK(fdo_flow_pending_lock);
/* Routed publication and withdrawal may sleep; never acquire RTNL here. */
static DEFINE_MUTEX(fdo_flow_lifecycle_lock);
static u64 fdo_vlan_pending_epoch;
static u64 fdo_pppoe_pending_epoch;
static u64 fdo_nat44_pending_epoch;
/* Session events may arrive under RTNL, independently of the lifecycle lock. */
static u64 fdo_pppoe_session_epoch;
static bool fdo_pppoe_session_epoch_exhausted;
/* Keep all PPPoE admission closed until the latest event has been withdrawn. */
static bool fdo_pppoe_session_dirty;
static bool fdo_pppoe_events_live;
static unsigned int fdo_flow_pending_count;
static atomic_t fdo_flow_pending_deferred = ATOMIC_INIT(0);
static atomic_t fdo_flow_pending_resolved = ATOMIC_INIT(0);
static atomic_t fdo_flow_pending_overflow = ATOMIC_INIT(0);

static u64 fdo_pppoe_session_snapshot(void)
{
	u64 epoch;

	spin_lock_bh(&fdo_flow_pending_lock);
	epoch = fdo_pppoe_session_epoch;
	spin_unlock_bh(&fdo_flow_pending_lock);
	return epoch;
}

static bool fdo_pppoe_session_is_current(u64 epoch)
{
	bool matches;

	spin_lock_bh(&fdo_flow_pending_lock);
	matches = !fdo_pppoe_session_epoch_exhausted &&
		  !fdo_pppoe_session_dirty &&
		  epoch == fdo_pppoe_session_epoch;
	spin_unlock_bh(&fdo_flow_pending_lock);
	return matches;
}

static bool fdo_pppoe_sessions_usable(void)
{
	bool usable;

	spin_lock_bh(&fdo_flow_pending_lock);
	usable = !fdo_pppoe_session_epoch_exhausted &&
		 !fdo_pppoe_session_dirty;
	spin_unlock_bh(&fdo_flow_pending_lock);
	return usable;
}

static bool fdo_pppoe_session_needs_withdrawal(u64 *epoch)
{
	bool dirty;

	spin_lock_bh(&fdo_flow_pending_lock);
	dirty = fdo_pppoe_session_dirty;
	*epoch = fdo_pppoe_session_epoch;
	spin_unlock_bh(&fdo_flow_pending_lock);
	return dirty;
}

static int fdo_pppoe_session_finish_withdrawal(u64 epoch)
{
	int rc = 0;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	spin_lock_bh(&fdo_flow_pending_lock);
	if (fdo_pppoe_session_epoch_exhausted)
		rc = -EOVERFLOW;
	else if (epoch != fdo_pppoe_session_epoch)
		rc = -EAGAIN;
	else
		fdo_pppoe_session_dirty = false;
	spin_unlock_bh(&fdo_flow_pending_lock);
	return rc;
}

/* Epochs also cover entries detached into a worker's private list. */
static bool fdo_flow_pending_eligible(const struct fdo_flow_pending *p)
{
	u8 flags = p->key.vlan_edit_flags;
	u8 vlan_flags = p->key.in_xfrm_id ? (flags & ~FDO_VLANF_POP) : flags;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	if (!fdo_hw_flow_policy_current(&p->key))
		return false;
	if (!fdo_policy_epoch_is_current(p->policy_epoch))
		return false;
	if ((vlan_flags & (FDO_VLANF_POP | FDO_VLANF_PUSH)) &&
	    (!fdo_hw_vlan_offload_armed() ||
	     p->vlan_epoch != fdo_vlan_pending_epoch))
		return false;
	if ((flags & (FDO_VLANF_PPPOE_STRIP | FDO_VLANF_PPPOE_INSERT)) &&
	    (!fdo_hw_pppoe_offload_armed() ||
	     p->pppoe_epoch != fdo_pppoe_pending_epoch ||
	     !fdo_pppoe_session_is_current(p->pppoe_session_epoch) ||
	     !fdo_pppoe_port_armed(p->pppoe_session_ifindex, p->key.l3_proto)))
		return false;
	if (p->key.l3_proto == FDO_FLOW_L3_IPV4 && p->key.nat_flags &&
	    (!fdo_hw_nat44_offload_armed() ||
	     p->nat44_epoch != fdo_nat44_pending_epoch))
		return false;
	if (p->key.xfrm_id && !fdo_xfrm_id_live(p->key.xfrm_id))
		return false;
	if (p->key.xfrm_policy_epoch &&
	    p->key.xfrm_policy_epoch != xfrm_fwd_policy_epoch())
		return false;
	if (p->key.in_xfrm_id &&
	    fdo_xfrm_in_flow_check(p->key.in_xfrm_id, p->key.in_xfrm_tag,
				   p->key.xfrm_policy_epoch))
		return false;
	return true;
}

static int fdo_flow_pending_invalidate_nat44(void)
{
	struct fdo_flow_pending *p, *tmp;
	unsigned int removed = 0;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	if (fdo_nat44_pending_epoch == U64_MAX)
		return -EOVERFLOW;
	++fdo_nat44_pending_epoch;
	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		if (p->key.l3_proto != FDO_FLOW_L3_IPV4 || !p->key.nat_flags)
			continue;
		list_del(&p->node);
		fdo_flow_pending_count--;
		removed++;
		kfree(p);
	}
	spin_unlock_bh(&fdo_flow_pending_lock);
	if (removed)
		pr_info_ratelimited("fdo: flow_offload: cancelled %u pending NAT44 flow(s) on capability disable\n",
				    removed);
	return 0;
}

static int fdo_flow_pending_invalidate(u64 *epoch, u8 flags)
{
	struct fdo_flow_pending *p, *tmp;
	unsigned int removed = 0;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	/* Never wrap into the epoch of an entry still held by a worker. */
	if (*epoch == U64_MAX)
		return -EOVERFLOW;
	++*epoch;
	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		u8 pflags = p->key.in_xfrm_id ?
			    (p->key.vlan_edit_flags & ~FDO_VLANF_POP) :
			    p->key.vlan_edit_flags;

		if (!(pflags & flags))
			continue;
		list_del(&p->node);
		fdo_flow_pending_count--;
		removed++;
		kfree(p);
	}
	spin_unlock_bh(&fdo_flow_pending_lock);
	if (removed)
		pr_info_ratelimited("fdo: flow_offload: cancelled %u pending flow(s) on capability disable\n",
				    removed);
	return 0;
}

/*
 * PR14z10: match on EITHER egress_ifindex OR ingress_ifindex. The
 * netevent fires with dev = the actual device the neigh resolved on,
 * which can be either end of the flow depending on which direction's
 * dst_ip we stored in the defer entry.
 */
static struct fdo_flow_pending *
fdo_flow_pending_take_one(int ifindex, int alt_ifindex, __be32 dst_ip)
{
	struct fdo_flow_pending *p, *tmp;
	struct fdo_flow_pending *ret = NULL;

	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		/* T-M6-8: VLAN neighbour events arrive on the vif while
		 * pending entries may be keyed on the physical lower device.
		 * Match either form (alt_ifindex==ifindex for non-VLAN). */
		if ((p->egress_ifindex == ifindex ||
		     p->ingress_ifindex == ifindex ||
		     p->egress_ifindex == alt_ifindex ||
		     p->ingress_ifindex == alt_ifindex) &&
		    p->dst_ip == dst_ip) {
			list_del(&p->node);
			fdo_flow_pending_count--;
			ret = p;
			break;
		}
	}
	spin_unlock_bh(&fdo_flow_pending_lock);
	return ret;
}

static bool fdo_flow_pending_drop_cookie(u64 cookie, u64 generation)
{
	struct fdo_flow_pending *p, *tmp;
	bool found = false;

	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		if (p->cookie == cookie && p->generation &&
		    p->generation <= generation) {
			list_del(&p->node);
			fdo_flow_pending_count--;
			found = true;
			kfree(p);
			/* A3: do not break — drain every legacy duplicate for
			 * this cookie so none can replay after DESTROY. */
		}
	}
	spin_unlock_bh(&fdo_flow_pending_lock);
	return found;
}

static int fdo_flow_pending_enqueue(u64 cookie,
				    const struct fdo_flow_key *key,
				    u32 oif, u32 action_flags,
				    int egress_ifindex,
				    int ingress_ifindex,
				    __be32 dst_ip,
				    enum fdo_hw_dir dir,
				    u64 generation,
				    int pppoe_session_ifindex,
				    u64 pppoe_session_epoch,
				    u64 policy_epoch)
{
	struct fdo_flow_pending *p, *iter;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	p = kzalloc(sizeof(*p), GFP_ATOMIC);
	if (!p)
		return -ENOMEM;

	p->cookie           = cookie;
	p->key              = *key;
	p->oif              = oif;
	p->action_flags     = action_flags;
	p->egress_ifindex   = egress_ifindex;
	p->ingress_ifindex  = ingress_ifindex;
	p->pppoe_session_ifindex = pppoe_session_ifindex;
	p->dst_ip           = dst_ip;
	p->dir              = dir;
	p->jiffies_inserted = jiffies;
	p->generation       = generation;
	p->vlan_epoch       = fdo_vlan_pending_epoch;
	p->pppoe_epoch      = fdo_pppoe_pending_epoch;
	p->nat44_epoch      = fdo_nat44_pending_epoch;
	p->pppoe_session_epoch = pppoe_session_epoch;
	p->policy_epoch     = policy_epoch;

	spin_lock_bh(&fdo_flow_pending_lock);
	/*
	 * T-M6-A3 (R3): coalesce by cookie. A flapping neighbour or repeated
	 * REPLACE retries for the same cookie must not accumulate multiple
	 * pending entries — otherwise a DESTROY that drops the first leaves a
	 * second that later replays and resurrects the flow. If an entry for
	 * this cookie already exists, overwrite it in place with the newest
	 * key/generation and keep a single entry per cookie.
	 */
	list_for_each_entry(iter, &fdo_flow_pending_list, node) {
		if (iter->cookie == cookie) {
			if (iter->generation > generation) {
				spin_unlock_bh(&fdo_flow_pending_lock);
				kfree(p);
				return -ESTALE;
			}
			iter->key              = *key;
			iter->oif              = oif;
			iter->action_flags     = action_flags;
			iter->egress_ifindex   = egress_ifindex;
			iter->ingress_ifindex  = ingress_ifindex;
			iter->pppoe_session_ifindex = pppoe_session_ifindex;
			iter->dst_ip           = dst_ip;
			iter->dir              = dir;
			iter->jiffies_inserted = jiffies;
			iter->generation       = generation;
			iter->vlan_epoch       = p->vlan_epoch;
			iter->pppoe_epoch      = p->pppoe_epoch;
			iter->nat44_epoch      = p->nat44_epoch;
			iter->pppoe_session_epoch = pppoe_session_epoch;
			iter->policy_epoch     = policy_epoch;
			spin_unlock_bh(&fdo_flow_pending_lock);
			kfree(p);
			return 0;
		}
	}
	if (fdo_flow_pending_count >= FDO_FLOW_PENDING_MAX) {
		spin_unlock_bh(&fdo_flow_pending_lock);
		kfree(p);
		atomic_inc(&fdo_flow_pending_overflow);
		return -ENOSPC;
	}
	list_add_tail(&p->node, &fdo_flow_pending_list);
	fdo_flow_pending_count++;
	spin_unlock_bh(&fdo_flow_pending_lock);
	atomic_inc(&fdo_flow_pending_deferred);
	return 0;
}

/*
 * fdo_flow_neigh_resolved - deferred-insert drain for a resolved next-hop.
 *
 * Called in PROCESS context from fdo_neigh.c's workqueue when an ARP neighbour
 * toward @dst_ip on @dev transitions to NUD_VALID.  Drains every pending cookie
 * waiting on (dev->ifindex, dst_ip) and replays its HW insert.
 *
 * MUST run in process context: fdo_flow_insert() below allocates GFP_KERNEL.
 * The netevent chain is ATOMIC (net/core/netevent.c ATOMIC_NOTIFIER_HEAD), so
 * fdo_neigh defers here via a workqueue rather than calling inline — this also
 * closes the historical PR14z8 "deferred-insert OK=0" gap (the old inline call
 * from the atomic notifier could not complete a GFP_KERNEL insert).
 */
 void fdo_flow_neigh_resolved(struct net_device *dev, __be32 dst_ip)
{
	struct fdo_flow_pending *p;
	struct fdo_flow_table *t;
	int rc;
	unsigned int drained = 0;
	int drain_ifindex;

	if (!dev)
		return;

	/*
	 * T-M6-8: the ARP neighbour for a VLAN-egress next-hop lives on the
	 * 802.1Q vif (e.g. eth3.100), so this callback fires with the vif dev.
	 * But pending entries are keyed on the PHYSICAL egress/ingress ifindex
	 * (META-corrected at REPLACE), so a vif ifindex would never match and
	 * the reverse (PUSH) direction would stay pending forever -> data
	 * stall. Drain against the physical lower-device ifindex. Neighbour
	 * re-resolution below stays on @dev (the vif) where the ARP entry is.
	 */
	drain_ifindex = is_vlan_dev(dev) ? vlan_dev_real_dev(dev)->ifindex
					 : dev->ifindex;

	pr_info_ratelimited("fdo: neigh: resolved dev=%s ifindex=%d (drain_ifindex=%d) dst_ip=%pI4 pending_count=%u\n",
			    netdev_name(dev), dev->ifindex, drain_ifindex, &dst_ip,
			    READ_ONCE(fdo_flow_pending_count));

	t = fdo_flow_default_table();
	if (!t)
		return;

	/*
	 * Drain ALL pending entries waiting on (drain_ifindex, dst_ip) — a
	 * single ARP resolution can unblock multiple cookies if several
	 * flows are heading at the same next-hop.
	 */
	while ((p = fdo_flow_pending_take_one(drain_ifindex, dev->ifindex,
					      dst_ip))) {
		drained++;
		mutex_lock(&fdo_flow_lifecycle_lock);
		if (!fdo_flow_gen_is_current(t, p->cookie, p->generation)) {
			pr_info_ratelimited("fdo: flow_offload: drop stale pending cookie=0x%llx gen=%llu (destroyed/superseded)\n",
					    p->cookie, p->generation);
			goto resolved_next;
		}
		if (!fdo_flow_pending_eligible(p)) {
			pr_info_ratelimited("fdo: flow_offload: drop pending cookie=0x%llx after capability or session change\n",
					    p->cookie);
			goto resolved_next;
		}
		/* Snapshot neigh epoch before re-resolving n->ha. */
		p->neigh_epoch = fdo_neigh_epoch_read(dev->ifindex,
						      FDO_FLOW_L3_IPV4,
						      (const u8 *)&dst_ip);
		fdo_resolve_neigh_v4(dev, dst_ip,
				     p->key.next_hop_mac, p->key.egress_mac);
		p->key.nh_ifindex = dev->ifindex;
		memcpy(p->key.nh_ip, &dst_ip, sizeof(dst_ip));
		/* F-111: Drop pending entries with multicast/broadcast
		 * next-hop — these can never be HW-offloaded. */
		if (is_multicast_ether_addr(p->key.next_hop_mac)) {
			goto resolved_next;
		}
		if (is_zero_ether_addr(p->key.next_hop_mac)) {
			/* Race: neigh went back to INCOMPLETE between
			 * NETEVENT delivery and our re-lookup.  Re-park.
			 */
			if (!fdo_flow_pending_eligible(p))
				goto resolved_next;
			if (fdo_flow_pending_enqueue(p->cookie, &p->key,
						     p->oif, p->action_flags,
						     p->egress_ifindex,
						     p->ingress_ifindex,
						     p->dst_ip, p->dir,
						     p->generation,
						     p->pppoe_session_ifindex,
						     p->pppoe_session_epoch,
						     p->policy_epoch) == 0)
				pr_info_ratelimited("fdo: flow_offload: PR14y re-park cookie=0x%llx dev=%s\n",
						    p->cookie, netdev_name(dev));
			goto resolved_next;
		}

		/*
		 * PR14z5: deferred replay uses FWD by default.  The
		 * direction was effectively decided at REPLACE time
		 * when fdo_hw_port_bind() ran; by the time we get
		 * here the cookie's ingress pipeline is already
		 * armed.  Sub-optimal if the deferred cookie should
		 * have been REV (its CC slot will then live in the
		 * FWD cc_tree), but functionally correct: the
		 * silicon still classifies on 5-tuple, and the
		 * second-arrival REPLACE for the REV direction is
		 * what flips first_pid into the REV pipeline.
		 *
		 * Cookies that arrive after first_pid is locked in
		 * route correctly via the synchronous REPLACE path
		 * above.  Cookies that are deferred (rare: only
		 * those whose neigh is INCOMPLETE at REPLACE time)
		 * may land in the "wrong" pipeline but still hit
		 * silicon.  PR14z6 (future) can capture the dir at
		 * defer time and replay it here.
		 */
		/* F-323/G5b: resample G4 UDP class index in case the port
		 * attached/detached a class while this flow waited for neigh. */
		if (p->key.l4_proto == IPPROTO_UDP && !p->key.in_xfrm_id)
			p->key.table_idx = fdo_hw_get_udp_class(p->key.port_id);
		/* Publish the SW entry AND the FE ehash record, like REPLACE. */
		rc = fdo_neigh_republish_fenced(t, p->cookie, &p->key, p->oif,
						p->action_flags, p->dir,
						p->generation, p->policy_epoch,
						p->neigh_epoch, true);
		if (rc == -EEXIST)
			rc = 0;
		if (rc == 0) {
			atomic_inc(&fdo_flow_pending_resolved);
			pr_info_ratelimited("fdo: flow_offload: PR14y deferred-insert OK cookie=0x%llx dev=%s nh=%pM em=%pM\n",
					    p->cookie, netdev_name(dev),
					    p->key.next_hop_mac,
					    p->key.egress_mac);
		} else {
			pr_info_ratelimited("fdo: flow_offload: PR14y deferred-insert FAIL rc=%d cookie=0x%llx dev=%s\n",
					    rc, p->cookie, netdev_name(dev));
		}
resolved_next:
		mutex_unlock(&fdo_flow_lifecycle_lock);
		kfree(p);
	}

	(void)drained;
	return;
}
EXPORT_SYMBOL_GPL(fdo_flow_neigh_resolved);

/* Collector context for fdo_flow_neigh_mac_changed()'s rhashtable walk. */
struct fdo_neigh_mac_ctx {
	int             ifindex;    /* egress oif the neigh resolved on */
	const u8        *dst_ip;    /* next-hop L3 address that changed */
	unsigned int    addr_len;   /* 4 (arp_tbl) or 16 (nd_tbl)       */
	u8              l3_proto;   /* FDO_FLOW_L3_IPV4 / _IPV6         */
	const u8        *new_mac;   /* fresh lladdr from n->ha          */
	struct list_head fixups;    /* fdo_neigh_mac_fixup, built here  */
	unsigned int    matched;
	bool            incomplete; /* true if any victim skipped on OOM */
};

struct fdo_neigh_mac_fixup {
	struct list_head    node;
	u64                 cookie;
	u64                 fe_token;
	struct fdo_flow_key key;    /* copy with next_hop_mac already patched */
	u8                  old_mac[ETH_ALEN]; /* stale next-hop MAC before patch */
	u32                 oif;
	u32                 action_flags;
	u8                  dir;
	u64                 generation; /* A3: owner stamp snapshotted at collect */
};

/*
 * Walk callback: collect installed flows egressing to (ifindex, dst_ip) whose
 * baked-in next_hop_mac no longer matches the neighbour's new lladdr.
 * We only COLLECT here (GFP_ATOMIC, no sleeping) — the rebuild happens after
 * the walk so fdo_flow_remove()/insert() run outside the rhashtable iterator.
 *
 * Address family comes from the notifier's neigh table (T-M6-1 piece 4): a
 * v4 event must not match a v6 flow whose first 4 dst_ip bytes happen to
 * collide, hence the explicit l3_proto match before the length-aware memcmp.
 */
static int fdo_neigh_mac_collect(struct fdo_flow *f, void *arg)
{
	struct fdo_neigh_mac_ctx *ctx = arg;
	struct fdo_neigh_mac_fixup *fx;

	/*
	 * hw_backed, not hw_flow_id != 0. A SW-fallback flow carries a
	 * non-zero fake id, so the old predicate admitted every flow the HW
	 * gate had rejected (IPv6, and any non-TCP/UDP v4 — fdo_hw.c's
	 * -EOPNOTSUPP arm). Those flows have no silicon state to repair, and
	 * rebuilding them called fdo_flow_remove() -> fdo_hw_flow_remove()
	 * with an id that aliases a live xarray cookie, corrupting an
	 * unrelated offloaded flow on ordinary neighbour churn.
	 */
	if (!f->hw_backed)                          /* no HW backing to fix */
		return 0;
	/* A14: match the resolved next hop on its neighbour netdev, not the
	 * 5-tuple dst on the physical oif (gateway, NAT and VLAN flows). */
	if (!fdo_flow_key_follows_neigh(&f->key, f->oif, ctx->l3_proto,
					ctx->ifindex, ctx->dst_ip,
					ctx->addr_len))
		return 0;
	if (ether_addr_equal(f->key.next_hop_mac, ctx->new_mac))
		return 0;                           /* MAC unchanged */

	fx = kzalloc(sizeof(*fx), GFP_ATOMIC);
	if (!fx) {
		ctx->incomplete = true;
		return 0;                           /* best-effort; skip on OOM */
	}
	fx->cookie       = f->cookie;
	fx->fe_token     = f->fe_token;
	fx->key          = f->key;
	ether_addr_copy(fx->old_mac, f->key.next_hop_mac);
	ether_addr_copy(fx->key.next_hop_mac, ctx->new_mac);
	fx->oif          = f->oif;
	fx->action_flags = f->action_flags;
	fx->dir          = f->dir;
	fx->generation   = f->generation;
	list_add_tail(&fx->node, &ctx->fixups);
	ctx->matched++;
	return 0;
}

static int fdo_fe_flow_insert(const struct fdo_flow_key *key,
			      unsigned long enq_off, u32 tx_fqid,
			      const struct net_device *egress_dev, u64 fe_token);
static int fdo_fe_flow_remove(const struct fdo_flow_key *key, u64 fe_token);
static int fdo_fe_flow_remove_retain(const struct fdo_flow_key *key,
				     u64 cookie, u64 fe_token, const char *what);

#ifdef CONFIG_NET_FDO_DEBUG_FS
static unsigned int fdo_fault_fe_add_tcp;
module_param_named(fault_fe_add_tcp, fdo_fault_fe_add_tcp, uint, 0600);
MODULE_PARM_DESC(fault_fe_add_tcp,
		 "Debug only: refuse one TCP FE install at (ingress hwport << 16) | dport; 0=off.");

static unsigned int fdo_fault_fe_delete_tcp;
module_param_named(fault_fe_delete_tcp, fdo_fault_fe_delete_tcp, uint, 0600);
MODULE_PARM_DESC(fault_fe_delete_tcp,
		 "Debug only: fail one TCP FE delete at (ingress hwport << 16) | dport; 0=off. Cold boot after use.");

static bool fdo_fe_fault_tcp(unsigned int *fault, const struct fdo_flow_key *key)
{
	unsigned int match;

	if (key->l4_proto != IPPROTO_TCP || !key->dport)
		return false;
	match = ((u32)key->port_id << 16) | ntohs(key->dport);
	return cmpxchg(fault, match, 0) == match;
}
#endif

/*
 * Install the FE-VM record for an already-published cookie. Single copy of
 * the sink-FQID lookup + insert shared by REPLACE and the neigh/pending
 * republish path.
 */
static int fdo_fe_flow_remove_one_retain(const struct fdo_flow_key *key,
					 u64 cookie, u64 fe_token,
					 const char *what);

static int fdo_flow_fe_install(const struct fdo_flow_key *key, u32 hw_id,
			       const struct net_device *egress_dev, u64 cookie,
			       u64 fe_token)
{
	unsigned long enq_off;
	u32 tx_fqid = 0;
	u8 i;
	int rc;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	rc = fdo_hw_flow_get_sink_fqid(hw_id, &tx_fqid);

	/* T-M7-2 S1 / 2026-08-21 PANIC FIX: the sink FQID MUST be the
	 * per-egress NO-CONFIRM TX FQ (F-199, B0V=0). Targeting the confirmed
	 * KG-default RX FQID makes FMan emit a TX-confirm FD whose BMan buffer
	 * has no dpaa_eth_swbp -> dpaa_cleanup_tx_fd NULL-derefs xdp_frame.
	 * Fail closed: keep the flow in software.
	 */
	if (rc || !tx_fqid) {
		fdo_pr_warn("flow_offload: cookie=0x%llx no no-confirm TX FQ (rc=%d fqid=0x%x) - keeping flow in SW\n",
			    cookie, rc, tx_fqid);
		return -EAGAIN;
	}
#ifdef CONFIG_NET_FDO_DEBUG_FS
	if (fdo_fe_fault_tcp(&fdo_fault_fe_add_tcp, key)) {
		fdo_pr_warn("flow_offload: injected FE install refusal cookie=0x%llx hw_port=0x%02x dport=%u\n",
			    cookie, key->port_id, ntohs(key->dport));
		/* No FE record was published: roll back only the FDO owner. */
		return -EAGAIN;
	}
#endif
	enq_off = fdo_hw_get_enq_fe_off();
	/* VLAN flows use the same ehash record path; fdo_fe_flow_insert()
	 * populates the VLAN opcode fields when key->vlan_edit_flags is set. */
	rc = fdo_fe_flow_insert(key, enq_off, tx_fqid, egress_dev, fe_token);
	if (rc || !key->n_bond_peers)
		return rc;

	/* Multi-port ingress bond: install sibling FE records on each active
	 * engaged DPAA slave of the ingress bond so return/asymmetric LACP
	 * hashing hits in silicon regardless of ingress member port. */
	for (i = 0; i < key->n_bond_peers && i < FDO_MAX_BOND_PEERS; i++) {
		struct fdo_flow_key peer_key = *key;

		peer_key.port_id = key->bond_peer_pids[i];
		peer_key.table_idx = key->bond_peer_tidx[i];
		peer_key.n_bond_peers = 0;
		rc = fdo_fe_flow_insert(&peer_key, enq_off, tx_fqid, egress_dev,
					fe_token);
		if (rc) {
			bool unsettled = false;
			int rrc;

			while (i > 0) {
				struct fdo_flow_key rb_key = *key;

				i--;
				rb_key.port_id = key->bond_peer_pids[i];
				rb_key.table_idx = key->bond_peer_tidx[i];
				rb_key.n_bond_peers = 0;
				rrc = fdo_fe_flow_remove_one_retain(&rb_key,
								    cookie,
								    fe_token,
								    "bond peer rollback");
				if (rrc && rrc != -ESTALE)
					unsettled = true;
			}
			{
				struct fdo_flow_key prim_key = *key;

				prim_key.n_bond_peers = 0;
				rrc = fdo_fe_flow_remove_one_retain(&prim_key,
								    cookie,
								    fe_token,
								    "bond primary rollback");
				if (rrc && rrc != -ESTALE)
					unsettled = true;
			}
			return unsettled ? -EBUSY : rc;
		}
	}
	return 0;
}

static bool fdo_flow_token_is_current(struct fdo_flow_table *t, u64 cookie,
				      u64 fe_token)
{
	struct fdo_flow *cur;
	bool matches;

	rcu_read_lock();
	cur = fdo_flow_lookup(t, cookie);
	matches = cur && fe_token && cur->fe_token == fe_token;
	rcu_read_unlock();
	return matches;
}

static int fdo_flow_fe_owner_status(struct fdo_flow_table *t, u64 cookie,
				    u64 generation, u64 fe_token)
{
	struct fdo_flow *fl;
	bool matches, hw_backed;
	int fallback_rc = -EOPNOTSUPP;

	if (!fdo_flow_gen_is_current(t, cookie, generation))
		return -ESTALE;
	rcu_read_lock();
	fl = fdo_flow_lookup(t, cookie);
	matches = fl && fl->generation == generation &&
		  fl->fe_token == fe_token && fe_token;
	hw_backed = matches && fl->hw_backed;
	if (matches && !hw_backed && fl->hw_fallback_rc)
		fallback_rc = fl->hw_fallback_rc;
	rcu_read_unlock();
	if (!matches)
		return -ESTALE;
	return hw_backed ? 0 : fallback_rc;
}

static int fdo_flow_withdraw_owned(struct fdo_flow_table *t, u64 cookie,
				   u64 generation, u64 fe_token,
				   const struct fdo_flow_key *key,
				   bool hw_backed, const char *what,
				   bool *superseded)
{
	int rc;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	if (superseded)
		*superseded = false;
	if (!fe_token || !key)
		return -EINVAL;
	if (hw_backed) {
		rc = fdo_fe_flow_remove_retain(key, cookie, fe_token, what);
		if (rc && rc != -ESTALE)
			return rc;
		if (superseded)
			*superseded = rc == -ESTALE;
	}
	return fdo_flow_remove_owned_identified(t, cookie, generation, fe_token);
}

/*
 * A14: publish one cookie with a (possibly new) next-hop MAC. The ehash FE
 * record carries the L2 rewrite, so the SW table entry alone is not enough:
 * the silicon record must be re-created with the new key->next_hop_mac. On
 * any failure the cookie is left out of the HW-backed table (kernel path).
 */
static int fdo_neigh_republish(struct fdo_flow_table *t, u64 cookie,
			       const struct fdo_flow_key *key, u32 oif,
			       u32 action_flags, enum fdo_hw_dir dir,
			       u64 generation, u64 policy_epoch)
{
	return fdo_neigh_republish_fenced(t, cookie, key, oif, action_flags,
					  dir, generation, policy_epoch, 0,
					  false);
}

static int fdo_neigh_republish_fenced(struct fdo_flow_table *t, u64 cookie,
				      const struct fdo_flow_key *key, u32 oif,
				      u32 action_flags, enum fdo_hw_dir dir,
				      u64 generation, u64 policy_epoch,
				      u64 neigh_epoch, bool check_neigh)
{
	struct fdo_flow *cur;
	bool hw_backed = false;
	u32 hw_id = 0;
	u64 fe_token = 0;
	int rc;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	if (!fdo_policy_epoch_is_current(policy_epoch) ||
	    (check_neigh && key->nh_ifindex &&
	     !fdo_neigh_epoch_current(key->nh_ifindex,
				      fdo_flow_key_nh_family(key),
				      key->nh_ip, neigh_epoch)))
		return -EAGAIN;
	rc = fdo_flow_insert_owned_identified(t, cookie, key, oif,
					      action_flags, dir, generation,
					      &hw_id, &fe_token);
	if (rc)
		return rc;

	rcu_read_lock();
	cur = fdo_flow_lookup(t, cookie);
	if (cur && cur->fe_token == fe_token)
		hw_backed = cur->hw_backed;
	else
		rc = -ESTALE;
	rcu_read_unlock();
	if (rc)
		return rc;
	if (!hw_backed)
		return 0;

	if (!fdo_flow_gen_is_current(t, cookie, generation) ||
	    !fdo_policy_epoch_is_current(policy_epoch) ||
	    (check_neigh && key->nh_ifindex &&
	     !fdo_neigh_epoch_current(key->nh_ifindex,
				      fdo_flow_key_nh_family(key),
				      key->nh_ip, neigh_epoch))) {
		(void)fdo_flow_remove_owned_identified(t, cookie, generation,
						       fe_token);
		return -EAGAIN;
	}
	rc = fdo_flow_fe_install(key, hw_id, NULL, cookie, fe_token);
	if (rc) {
		int wrc = fdo_flow_withdraw_owned(t, cookie, generation,
						  fe_token, key,
						  hw_backed && rc != -EAGAIN,
						  "neigh republish rollback",
						  NULL);

		if (wrc && wrc != -ENOENT && wrc != -ESTALE)
			return wrc;
		return rc;
	}
	if (!fdo_flow_gen_is_current(t, cookie, generation) ||
	    !fdo_flow_token_is_current(t, cookie, fe_token)) {
		rc = fdo_flow_withdraw_owned(t, cookie, generation, fe_token,
					     key, true, "stale republish",
					     NULL);
		if (rc && rc != -ENOENT && rc != -ESTALE)
			return rc;
		return -ESTALE;
	}
	if (!fdo_policy_epoch_is_current(policy_epoch) ||
	    (check_neigh && key->nh_ifindex &&
	     !fdo_neigh_epoch_current(key->nh_ifindex,
				      fdo_flow_key_nh_family(key),
				      key->nh_ip, neigh_epoch))) {
		bool superseded = false;

		if (!fdo_flow_gen_tombstone_if_current(t, cookie, generation)) {
			fdo_policy_note_unresolved(1, true);
			return -EINPROGRESS;
		}
		rc = fdo_flow_withdraw_owned(t, cookie, generation, fe_token,
					     key, true, "policy-race republish",
					     &superseded);
		if (rc || superseded) {
			fdo_policy_note_unresolved(1, superseded ||
						   rc == -ESTALE ||
						   rc == -ENOENT);
			return -EINPROGRESS;
		}
		fdo_flow_gen_release(t, cookie, generation);
		return -EAGAIN;
	}
	return 0;
}

/*
 * fdo_flow_neigh_mac_changed - re-point offloaded flows at a next-hop whose
 * MAC changed, killing stale-MAC blackholing (T-M6-3).
 *
 * When a neighbour toward @dst_ip on @dev resolves to a NEW @new_mac, every
 * already-installed flow egressing there still rewrites the OLD MAC in silicon
 * → frames blackhole.  We collect those flows, then rebuild each cookie-stably
 * (remove stale-MAC HW entry + reinsert with the fresh MAC).  During the brief
 * window a rebuilt flow has no HW backing the kernel SW path carries it, so no
 * packet is lost.  Runs in PROCESS context (workqueue) — insert/remove sleep.
 */
#define FDO_NEIGH_OLD_MAC_MAX 16
#define FDO_NEIGH_EPOCH_BUCKETS 64

static atomic64_t fdo_neigh_mac_epoch[FDO_NEIGH_EPOCH_BUCKETS];

static unsigned int fdo_neigh_epoch_slot(int ifindex, u8 l3_proto, const u8 *ip)
{
	u32 h = jhash(ip, fdo_flow_l3_addr_len(l3_proto),
		      ((u32)ifindex << 8) ^ l3_proto);

	return h & (FDO_NEIGH_EPOCH_BUCKETS - 1);
}

static void fdo_neigh_epoch_bump(int ifindex, u8 l3_proto, const u8 *ip)
{
	if (ifindex <= 0 || !ip)
		return;
	atomic64_inc_return(&fdo_neigh_mac_epoch[fdo_neigh_epoch_slot(ifindex,
								      l3_proto,
								      ip)]);
}

static u64 fdo_neigh_epoch_read(int ifindex, u8 l3_proto, const u8 *ip)
{
	if (ifindex <= 0 || !ip)
		return 0;
	return (u64)atomic64_read_acquire(
		&fdo_neigh_mac_epoch[fdo_neigh_epoch_slot(ifindex, l3_proto, ip)]);
}

static bool fdo_neigh_epoch_current(int ifindex, u8 l3_proto, const u8 *ip,
				    u64 epoch)
{
	if (ifindex <= 0 || !ip)
		return true;
	/* Full barrier pairs with fdo_neigh_epoch_bump()'s atomic64_inc_return()
	 * so rhashtable insertion vs fdo_flow_walk() satisfies LKMM Dekker order. */
	smp_mb();
	return (u64)atomic64_read(
		&fdo_neigh_mac_epoch[fdo_neigh_epoch_slot(ifindex, l3_proto, ip)]) ==
	       epoch;
}

static void fdo_neigh_record_old_mac(u8 old_macs[][ETH_ALEN],
				     unsigned int *n_old_macs,
				     bool *overflow, const u8 *mac)
{
	unsigned int i;

	if (*overflow)
		return;
	if (is_zero_ether_addr(mac)) {
		*overflow = true;
		return;
	}
	for (i = 0; i < *n_old_macs; i++)
		if (ether_addr_equal(old_macs[i], mac))
			return;
	if (*n_old_macs < FDO_NEIGH_OLD_MAC_MAX)
		ether_addr_copy(old_macs[(*n_old_macs)++], mac);
	else
		*overflow = true;
}

bool fdo_flow_neigh_mac_changed(struct net_device *dev, const u8 *dst_ip,
				u8 l3_proto, const u8 *new_mac)
{
	struct fdo_flow_table *t = fdo_flow_default_table();
	struct fdo_neigh_mac_fixup *fx, *tmp;
	struct fdo_neigh_mac_ctx ctx;
	u8 old_macs[FDO_NEIGH_OLD_MAC_MAX][ETH_ALEN];
	unsigned int n_old_macs = 0;
	bool old_mac_overflow = false;
	bool complete = true;
	bool need_sw_revoke = false;
	bool can_republish;
	u64 policy_epoch = 0;
	int rc;

	if (!t || !dev || !dst_ip || !new_mac)
		return false;
	/* A multicast/zero lladdr is never an offloadable next-hop. */
	if (is_zero_ether_addr(new_mac) || is_multicast_ether_addr(new_mac))
		return false;

	/* Fence racing REPLACEs for this (ifindex, proto, dst_ip) BEFORE
	 * fdo_flow_walk() without bumping the global fdo_policy_epoch (so
	 * unrelated REPLACEs and parked pending flows are not disturbed). */
	fdo_neigh_epoch_bump(dev->ifindex, l3_proto, dst_ip);
	can_republish = fdo_policy_epoch_snapshot(&policy_epoch) == 0;

	ctx.ifindex      = dev->ifindex;
	ctx.dst_ip       = dst_ip;
	ctx.l3_proto     = l3_proto;
	ctx.addr_len     = fdo_flow_l3_addr_len(l3_proto);
	ctx.new_mac      = new_mac;
	ctx.matched      = 0;
	ctx.incomplete   = false;
	INIT_LIST_HEAD(&ctx.fixups);

	/* The lock keeps every unlink out while the walk pauses (A448). */
	mutex_lock(&fdo_flow_lifecycle_lock);
	if (fdo_flow_walk_resched(t, fdo_neigh_mac_collect, &ctx,
				  &fdo_flow_lifecycle_lock))
		complete = false;
	mutex_unlock(&fdo_flow_lifecycle_lock);
	if (!ctx.matched) {
		if (ctx.incomplete)
			fdo_flow_revoke_neigh_sw(dev->ifindex, l3_proto, dst_ip,
						 new_mac, NULL, 0, true);
		return complete && !ctx.incomplete;
	}

	list_for_each_entry_safe(fx, tmp, &ctx.fixups, node) {
		struct fdo_flow *cur;
		struct fdo_flow_key old_key;
		bool snapshot_ok = false;
		bool hw_backed = false;
		bool replaced;

		mutex_lock(&fdo_flow_lifecycle_lock);
		rcu_read_lock();
		cur = fdo_flow_lookup(t, fx->cookie);
		if (cur && cur->generation == fx->generation &&
		    cur->fe_token == fx->fe_token) {
			old_key = cur->key;
			hw_backed = cur->hw_backed;
			snapshot_ok = true;
		}
		rcu_read_unlock();
		if (!snapshot_ok)
			goto neigh_next;

		/*
		 * T-M6-A3 (R2/R5): only rebuild if the flow we snapshotted at
		 * collect time is still the current owner. If a DESTROY or a
		 * newer REPLACE intervened, rebuilding from the stale fixup
		 * would resurrect a dead flow or clobber the newer one. The
		 * rebuild reuses the SAME generation (a MAC repoint is not a
		 * new ownership epoch), and remove_owned/insert_owned enforce
		 * the bound so a race during the remove->insert window cannot
		 * revive a concurrently-destroyed cookie.
		 */
		if (!fdo_flow_gen_is_current(t, fx->cookie, fx->generation)) {
			pr_info_ratelimited("fdo: neigh: skip stale-MAC rebuild cookie=0x%llx gen=%llu (destroyed/superseded)\n",
					    fx->cookie, fx->generation);
			goto neigh_next;
		}

		/* Preserve the software owner and hardware cookie if FE
		 * withdrawal is uncertain. */
		rc = fdo_flow_withdraw_owned(t, fx->cookie, fx->generation,
					     fx->fe_token, &old_key, hw_backed,
					     "neigh stale-MAC", NULL);
		if (rc) {
			complete = false;
			goto neigh_next;
		}
		rcu_read_lock();
		cur = fdo_flow_lookup(t, fx->cookie);
		replaced = cur != NULL;
		rcu_read_unlock();
		if (replaced)
			goto neigh_next;
		if (!can_republish) {
			need_sw_revoke = true;
			fdo_neigh_record_old_mac(old_macs, &n_old_macs,
						 &old_mac_overflow, fx->old_mac);
			goto neigh_next;
		}
		/* F-323/G5b: resample G4 UDP class index after withdrawing
		 * old_key so SW+HW stay synchronized with current class state. */
		if (fx->key.l4_proto == IPPROTO_UDP && !fx->key.in_xfrm_id)
			fx->key.table_idx = fdo_hw_get_udp_class(fx->key.port_id);
		rc = fdo_neigh_republish(t, fx->cookie, &fx->key, fx->oif,
					 fx->action_flags, fx->dir,
					 fx->generation, policy_epoch);
		if (rc == -EEXIST)
			rc = 0;
		if (rc == -ESTALE) {
			/* cookie destroyed during rebuild; leave it gone */
			pr_info_ratelimited("fdo: neigh: rebuild aborted (destroyed) cookie=0x%llx\n",
					    fx->cookie);
		} else if (rc) {
			/* Do not republish the old key: it carries the stale
			 * MAC and would re-blackhole the flow. Leave it
			 * removed and tear down the XMIT_DIRECT SW flowtable
			 * entry so it cannot forward to the stale out.h_dest. */
			if (rc == -EINPROGRESS)
				complete = false;
			need_sw_revoke = true;
			fdo_neigh_record_old_mac(old_macs, &n_old_macs,
						 &old_mac_overflow, fx->old_mac);
			pr_warn_ratelimited("fdo: neigh: rebuild failed, flow left in software cookie=0x%llx rc=%d\n",
					    fx->cookie, rc);
		}
		if (l3_proto == FDO_FLOW_L3_IPV6)
			pr_info_ratelimited("fdo: neigh: stale-MAC rebuild cookie=0x%llx dev=%s dst_ip=%pI6 nh=%pM rc=%d\n",
					    fx->cookie, netdev_name(dev), dst_ip,
					    fx->key.next_hop_mac, rc);
		else
			pr_info_ratelimited("fdo: neigh: stale-MAC rebuild cookie=0x%llx dev=%s dst_ip=%pI4 nh=%pM rc=%d\n",
					    fx->cookie, netdev_name(dev), dst_ip,
					    fx->key.next_hop_mac, rc);
neigh_next:
		mutex_unlock(&fdo_flow_lifecycle_lock);
		list_del(&fx->node);
		kfree(fx);
		cond_resched();
	}
	if (need_sw_revoke || ctx.incomplete)
		fdo_flow_revoke_neigh_sw(dev->ifindex, l3_proto, dst_ip,
					 new_mac, old_macs, n_old_macs,
					 old_mac_overflow || ctx.incomplete);
	return complete && !ctx.incomplete;
}
EXPORT_SYMBOL_GPL(fdo_flow_neigh_mac_changed);

/* ------------------------------------------------------------------------- */
/* PR14z9 (2026-05-19): active-poll fallback for pending queue drain.        */
/*                                                                            */
/* PR14y's design relied entirely on NETEVENT_NEIGH_UPDATE firing when our   */
/* deferred next-hop ARP resolves.  Empirically (M2 2026-05-19 dmesg:        */
/* defer=141, deferred-insert OK=0) that notifier never delivers a useful   */
/* transition for entries we ourselves created via __neigh_create() +       */
/* neigh_event_send() — either it doesn't fire at all for solicited-by-us   */
/* probes (H1) or the (ifindex, dst_ip) filter inside the notifier misses   */
/* (H2).  PR14z8 instrumentation will tell us which; PR14z9 makes the       */
/* answer irrelevant by polling the pending list ourselves every 100 ms     */
/* and re-running neigh_lookup() on each entry.                              */
/*                                                                            */
/* Why 100 ms: Linux ARP retransmits every ~1 s, neigh_event_send() kicks   */
/* the first solicit immediately, so reply latency on a healthy LAN is      */
/* typically <2 ms.  100 ms gives us ≥10 chances/sec to catch the resolve  */
/* before the kernel's flowtable sweeper expires the cookie.  On a fully   */
/* idle pending list this poll costs one spinlock acquire + list_empty()   */
/* check = ~50 ns per tick, negligible.                                     */
/*                                                                            */
/* When the list is empty the work re-arms anyway; cheaper than maintaining */
/* a "should I run?" signal between enqueue and poller.                     */
/* ------------------------------------------------------------------------- */

#define FDO_FLOW_PENDING_POLL_INTERVAL_MS 100

static struct delayed_work fdo_flow_pending_poll_work;
static atomic_t fdo_flow_pending_poll_runs = ATOMIC_INIT(0);
static atomic_t fdo_flow_pending_poll_resolved = ATOMIC_INIT(0);

static void fdo_flow_pending_poll_fn(struct work_struct *work)
{
	struct fdo_flow_pending *p, *tmp;
	struct fdo_flow_table *t;
	LIST_HEAD(ready);
	unsigned int scanned = 0;
	unsigned int resolved_this_tick = 0;

	atomic_inc(&fdo_flow_pending_poll_runs);

	/* Fast-path bail-out on empty list to avoid log spam. */
	if (list_empty(&fdo_flow_pending_list))
		goto rearm;

	t = fdo_flow_default_table();
	if (!t)
		goto rearm;

	/*
	 * Walk the pending list under the lock and pull out any entry
	 * whose neigh has resolved.  We move ready entries to a local
	 * list so we can replay the HW insert outside the lock (the
	 * insert path takes its own locks / sleeps in PCD CC API).
	 */
	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		struct net_device *dev_try;
		struct neighbour *n;
		u32 dst_key = (__force u32)p->dst_ip;
		bool got_mac = false;
		int tried_ifindex[2];
		int n_tries;
		int i;

		scanned++;

		/*
		 * PR14z10: try BOTH ifindices captured at defer time.
		 * The dst_ip stored in the defer entry may be resolvable
		 * on either end of the flow depending on which direction
		 * the kernel chose to encode in this REPLACE's key.
		 */
		tried_ifindex[0] = p->egress_ifindex;
		n_tries = 1;
		if (p->ingress_ifindex && p->ingress_ifindex != p->egress_ifindex)
			tried_ifindex[n_tries++] = p->ingress_ifindex;

		for (i = 0; i < n_tries && !got_mac; i++) {
			int resolved_ifindex;
			u64 neigh_ep;

			rcu_read_lock();
			dev_try = dev_get_by_index_rcu(&init_net,
						       tried_ifindex[i]);
			if (!dev_try) {
				rcu_read_unlock();
				continue;
			}
			/*
			 * T-M6-8: a reverse VLAN direction that PUSHes a tag
			 * egresses through a VLAN vif (eth3.100), but the
			 * pending entry is keyed on the physical FMan port
			 * (eth3). ARP/ND belongs to the VIF: the physical dev
			 * has a permanent FAILED neigh for the tagged subnet,
			 * so polling it can never resolve and the PUSH record
			 * stays pending forever. Map the physical candidate to
			 * its VLAN upper by the action's TPID/VID, and do ONLY
			 * the neighbour lookup there. FMan port/TX-FQ remain
			 * physical (6faab5aa).
			 */
			if (p->key.vlan_edit_flags & FDO_VLANF_PUSH) {
				struct net_device *vlan_dev =
					fdo_find_push_vlan_dev_rcu(dev_try,
								   &p->key);
				if (vlan_dev)
					dev_try = vlan_dev;
			}
			resolved_ifindex = dev_try->ifindex;
			neigh_ep = fdo_neigh_epoch_read(resolved_ifindex,
							FDO_FLOW_L3_IPV4,
							(const u8 *)&p->dst_ip);
			n = neigh_lookup(fdo_arp_table(dev_try), &dst_key, dev_try);
			rcu_read_unlock();
			if (!n)
				continue;

			read_lock_bh(&n->lock);
			if (n->nud_state & NUD_VALID) {
				memcpy(p->key.next_hop_mac, n->ha, ETH_ALEN);
				p->key.nh_ifindex = resolved_ifindex;
				memcpy(p->key.nh_ip, &p->dst_ip,
				       sizeof(p->dst_ip));
				p->neigh_epoch = neigh_ep;
				got_mac = true;
			}
			read_unlock_bh(&n->lock);
			neigh_release(n);
		}

		if (got_mac) {
			list_del(&p->node);
			fdo_flow_pending_count--;
			list_add_tail(&p->node, &ready);
		}
	}
	spin_unlock_bh(&fdo_flow_pending_lock);

	/* Replay each ready cookie without holding the pending-list spinlock. */
	list_for_each_entry_safe(p, tmp, &ready, node) {
		int rc;

		list_del(&p->node);
		mutex_lock(&fdo_flow_lifecycle_lock);
		if (!fdo_flow_gen_is_current(t, p->cookie, p->generation)) {
			pr_info_ratelimited("fdo: flow_offload: drop stale pending cookie=0x%llx gen=%llu (poll, destroyed/superseded)\n",
					    p->cookie, p->generation);
			goto poll_next;
		}
		if (!fdo_flow_pending_eligible(p)) {
			pr_info_ratelimited("fdo: flow_offload: drop pending cookie=0x%llx after capability or session change (poll)\n",
					    p->cookie);
			goto poll_next;
		}
		/* F-323/G5b: resample G4 UDP class index in case the port
		 * attached/detached a class while this flow waited for neigh. */
		if (p->key.l4_proto == IPPROTO_UDP && !p->key.in_xfrm_id)
			p->key.table_idx = fdo_hw_get_udp_class(p->key.port_id);
		/* Publish the SW entry AND the FE ehash record, like REPLACE. */
		rc = fdo_neigh_republish_fenced(t, p->cookie, &p->key, p->oif,
						p->action_flags, p->dir,
						p->generation, p->policy_epoch,
						p->neigh_epoch, true);
		if (rc == -EEXIST)
			rc = 0;
		if (rc == 0) {
			atomic_inc(&fdo_flow_pending_resolved);
			atomic_inc(&fdo_flow_pending_poll_resolved);
			resolved_this_tick++;
			pr_info_ratelimited("fdo: flow_offload: PR14z10 poll-resolved cookie=0x%llx eg_if=%d in_if=%d nh=%pM em=%pM\n",
					    p->cookie, p->egress_ifindex,
					    p->ingress_ifindex,
					    p->key.next_hop_mac,
					    p->key.egress_mac);
		} else if (rc == -ESTALE) {
			/* superseded between the gen check and publish; benign */
		} else {
			pr_info_ratelimited("fdo: flow_offload: PR14z10 poll-insert FAIL rc=%d cookie=0x%llx eg_if=%d in_if=%d\n",
					    rc, p->cookie, p->egress_ifindex,
					    p->ingress_ifindex);
		}
poll_next:
		mutex_unlock(&fdo_flow_lifecycle_lock);
		kfree(p);
	}

	if (resolved_this_tick || scanned > 0)
		pr_info_ratelimited("fdo: flow_offload: PR14z9 poll tick scanned=%u resolved=%u pending=%u\n",
				    scanned, resolved_this_tick,
				    READ_ONCE(fdo_flow_pending_count));

rearm:
	queue_delayed_work(fdo_ctrl_wq, &fdo_flow_pending_poll_work,
			   msecs_to_jiffies(FDO_FLOW_PENDING_POLL_INTERVAL_MS));
}

/* ------------------------------------------------------------------------- */
/* Per-block state                                                            */
/* ------------------------------------------------------------------------- */

struct fdo_flow_block_priv {
	struct net_device *dev;
	netdevice_tracker dev_tracker;
	u64 id;
	bool indirect;
	bool module_pinned;
	bool bound;
};

/*
 * F-291: cookie -> id of the block whose REPLACE accepted it. nf_tables
 * unbinds a flowtable's blocks before nf_flow_table_free() sends its final
 * DESTROYs, so those DESTROYs never reach FDO. UNBIND withdraws every cookie
 * the block accepted; cookies whose withdrawal did not settle are re-tagged
 * FDO_FLOW_OWNER_ORPHAN and retried on every later UNBIND. Keyed by cookie,
 * so deferred (pending) installs are covered as well.
 */
#define FDO_FLOW_OWNER_ORPHAN	0
static DEFINE_XARRAY(fdo_flow_owner_block);
static atomic64_t fdo_flow_block_next_id = ATOMIC64_INIT(0);

static LIST_HEAD(fdo_flow_block_priv_list);
static DEFINE_SPINLOCK(fdo_flow_block_priv_lock);

struct fdo_flow_block_priv_entry {
	struct list_head node;
	struct fdo_flow_block_priv priv;
};

static struct fdo_flow_block_priv_entry *
fdo_flow_block_priv_alloc(struct net_device *dev)
{
	struct fdo_flow_block_priv_entry *e;

	e = kzalloc(sizeof(*e), GFP_KERNEL);
	if (!e)
		return NULL;

	e->priv.dev = dev;
	if (dev)
		netdev_hold(dev, &e->priv.dev_tracker, GFP_KERNEL);
	e->priv.id = atomic64_inc_return(&fdo_flow_block_next_id) &
		     (LONG_MAX >> 1);
	if (!e->priv.id)
		e->priv.id = 1;
	spin_lock(&fdo_flow_block_priv_lock);
	list_add(&e->node, &fdo_flow_block_priv_list);
	spin_unlock(&fdo_flow_block_priv_lock);
	return e;
}

static void fdo_flow_block_priv_free(void *cb_priv)
{
	struct fdo_flow_block_priv *p = cb_priv;
	struct fdo_flow_block_priv_entry *e, *tmp;

	if (!p)
		return;

	spin_lock(&fdo_flow_block_priv_lock);
	list_for_each_entry_safe(e, tmp, &fdo_flow_block_priv_list, node) {
		if (&e->priv == p) {
			bool module_pinned = p->module_pinned;
			struct net_device *dev = p->dev;
			netdevice_tracker tracker = p->dev_tracker;

			list_del(&e->node);
			spin_unlock(&fdo_flow_block_priv_lock);
			kfree(e);
			if (dev)
				netdev_put(dev, &tracker);
			if (module_pinned)
				module_put(THIS_MODULE);
			return;
		}
	}
	spin_unlock(&fdo_flow_block_priv_lock);
}

static struct net_device *
fdo_flow_block_priv_dev(void *cb_priv)
{
	struct fdo_flow_block_priv *p = cb_priv;

	return p ? p->dev : NULL;
}

static bool fdo_flow_block_priv_bound(void *cb_priv)
{
	struct fdo_flow_block_priv *p = cb_priv;
	bool bound;

	if (!p)
		return false;
	spin_lock(&fdo_flow_block_priv_lock);
	bound = p->bound;
	spin_unlock(&fdo_flow_block_priv_lock);
	return bound;
}

static void fdo_flow_block_priv_unbind(struct fdo_flow_block_priv *p,
				      bool *dev_bound, bool *any_bound)
{
	struct fdo_flow_block_priv_entry *e;

	*dev_bound = false;
	*any_bound = false;
	spin_lock(&fdo_flow_block_priv_lock);
	p->bound = false;
	list_for_each_entry(e, &fdo_flow_block_priv_list, node) {
		if (!e->priv.bound)
			continue;
		*any_bound = true;
		if (e->priv.dev == p->dev)
			*dev_bound = true;
	}
	spin_unlock(&fdo_flow_block_priv_lock);
}

/* ------------------------------------------------------------------------- */
/* Match parsing                                                              */
/* ------------------------------------------------------------------------- */

static int fdo_parse_match_v4(struct flow_cls_offload *f,
			      struct fdo_flow_key *key)
{
	struct flow_rule *rule = flow_cls_offload_flow_rule(f);
	struct flow_dissector *d = rule->match.dissector;

	memset(key, 0, sizeof(*key));
	key->l3_proto = FDO_FLOW_L3_IPV4;

	if (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_BASIC)) {
		struct flow_match_basic m;

		flow_rule_match_basic(rule, &m);
		if (m.key->n_proto != htons(ETH_P_IP))
			return -EOPNOTSUPP;
		key->l4_proto = m.key->ip_proto;
	} else {
		return -EOPNOTSUPP;
	}

	if (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_IPV4_ADDRS)) {
		struct flow_match_ipv4_addrs m;

		flow_rule_match_ipv4_addrs(rule, &m);
		memcpy(&key->src_ip[0], &m.key->src, 4);
		memcpy(&key->dst_ip[0], &m.key->dst, 4);
	} else {
		return -EOPNOTSUPP;
	}

	if (key->l4_proto == IPPROTO_TCP || key->l4_proto == IPPROTO_UDP) {
		struct flow_match_ports m;

		if (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_PORTS))
			return -EOPNOTSUPP;
		flow_rule_match_ports(rule, &m);
		key->sport = m.key->src;
		key->dport = m.key->dst;
	}

	if (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_VLAN)) {
		struct flow_match_vlan m;

		flow_rule_match_vlan(rule, &m);
		key->vlan_id = m.key->vlan_id;
	}

	(void)d;
	return 0;
}

/*
 * T-M6-1 (IPv6, piece 1): parse an IPv6 5-tuple flow_cls match into the shared
 * fdo_flow_key.  Mirror of fdo_parse_match_v4() but copies the full 16-byte v6
 * addresses (the key already reserves src_ip[16]/dst_ip[16]).  Until the v6 HW
 * path (v6 EKFC KeyGen scheme + separate v6 ehash table) lands, fdo_hw.c's
 * insert gate returns -EOPNOTSUPP for l3_proto==IPV6, so parsed v6 flows fall
 * back to the kernel SW path (correct, no blackhole) and are visible in
 * `show flows`.
 */
static int fdo_parse_match_v6(struct flow_cls_offload *f,
			      struct fdo_flow_key *key)
{
	struct flow_rule *rule = flow_cls_offload_flow_rule(f);

	memset(key, 0, sizeof(*key));
	key->l3_proto = FDO_FLOW_L3_IPV6;

	if (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_BASIC)) {
		struct flow_match_basic m;

		flow_rule_match_basic(rule, &m);
		if (m.key->n_proto != htons(ETH_P_IPV6))
			return -EOPNOTSUPP;
		key->l4_proto = m.key->ip_proto;
	} else {
		return -EOPNOTSUPP;
	}

	if (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_IPV6_ADDRS)) {
		struct flow_match_ipv6_addrs m;

		flow_rule_match_ipv6_addrs(rule, &m);
		memcpy(&key->src_ip[0], &m.key->src, 16);
		memcpy(&key->dst_ip[0], &m.key->dst, 16);
	} else {
		return -EOPNOTSUPP;
	}

	if (key->l4_proto == IPPROTO_TCP || key->l4_proto == IPPROTO_UDP) {
		struct flow_match_ports m;

		if (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_PORTS))
			return -EOPNOTSUPP;
		flow_rule_match_ports(rule, &m);
		key->sport = m.key->src;
		key->dport = m.key->dst;
	}

	if (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_VLAN)) {
		struct flow_match_vlan m;

		flow_rule_match_vlan(rule, &m);
		key->vlan_id = m.key->vlan_id;
	}

	return 0;
}

/*
 * Dispatch on the match's EtherType: IPv6 → fdo_parse_match_v6, else v4.
 */
static int fdo_parse_match(struct flow_cls_offload *f,
			   struct fdo_flow_key *key)
{
	struct flow_rule *rule = flow_cls_offload_flow_rule(f);
	struct flow_match_basic m;

	if (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_BASIC))
		return -EOPNOTSUPP;
	flow_rule_match_basic(rule, &m);
	if (m.key->n_proto == htons(ETH_P_IPV6))
		return fdo_parse_match_v6(f, key);
	return fdo_parse_match_v4(f, key);
}

/* ------------------------------------------------------------------------- */
/* Canonical intent lowering (T-M6-A1)                                        */
/*                                                                            */
/* Single translation point from the typed fdo_flow_intent to the legacy      */
/* (oif, action_flags) pair the insert/pending/neigh paths still consume.     */
/* For the plain IPv4-unicast flow this MUST reproduce the exact pre-A1       */
/* values (oif = egress ifindex, action_flags = 0) so the stored fdo_flow     */
/* and the FE record stay byte-for-byte identical. When NAT/VLAN land, the    */
/* future FE action compiler replaces this body; call sites do not change.    */
/* ------------------------------------------------------------------------- */
int fdo_intent_lower(const struct fdo_flow_intent *in,
		     u32 *out_oif, u32 *out_action_flags)
{
	u32 oif = 0;
	u32 flags = 0;
	u8 i;

	for (i = 0; i < in->n_actions; i++) {
		switch (in->actions[i].type) {
		case FDO_ACTION_REDIRECT:
			oif = in->actions[i].oif;
			break;
		case FDO_ACTION_L2_REWRITE:
			/* Performed by the FE-VM INSERT_L2_HDR opcode from the
			 * resolved next-hop MAC in the key; no legacy flag. */
			break;
		case FDO_ACTION_TTL_DEC:
			/* The FE opcode chain always decrements TTL for a
			 * routed flow; it is implicit in the record and,
			 * pre-A1, was never encoded in action_flags. Keep it
			 * out of the legacy flags to preserve byte-identity. */
			break;
		case FDO_ACTION_NAT_SRC:
		case FDO_ACTION_NAT_DST:
		case FDO_ACTION_NAPT_SPORT:
		case FDO_ACTION_NAPT_DPORT:
			/* T-M6-7.1: NAT/PAT. Admitted to the legacy flags only
			 * when the family's NAT gate is enabled (default on); otherwise fail
			 * closed to software (default shipping behaviour). The
			 * actual rewrite values ride the flow key
			 * (key->nat_*), stashed by fdo_parse_action; the
			 * preflight re-checks the gate + eth0 exclusion, and
			 * fdo_fe_flow_insert only fills action.nat_* when
			 * armed, keeping the F-230 emitter dormant otherwise. */
			if (in->match->l3_proto == FDO_FLOW_L3_IPV4) {
				if (!fdo_hw_nat44_offload_armed())
					return -EOPNOTSUPP;
			} else if (in->match->l3_proto == FDO_FLOW_L3_IPV6) {
				if (!fdo_hw_nat66_offload_armed())
					return -EOPNOTSUPP;
			} else {
				return -EOPNOTSUPP;
			}
			if (in->actions[i].type == FDO_ACTION_NAT_SRC)
				flags |= FDO_ACT_NAT_SRC;
			else if (in->actions[i].type == FDO_ACTION_NAT_DST)
				flags |= FDO_ACT_NAT_DST;
			else
				flags |= FDO_ACT_PAT;
			break;
		case FDO_ACTION_VLAN_POP:
		case FDO_ACTION_VLAN_PUSH:
			/* Carry the tag edit to the inline FE action only while
			 * the VLAN kill switch allows offload. */
			if (!fdo_hw_vlan_offload_armed())
				return -EOPNOTSUPP;
			if (in->actions[i].type == FDO_ACTION_VLAN_POP)
				flags |= FDO_ACT_VLAN_POP;
			else
				flags |= FDO_ACT_VLAN_PUSH;
			break;
		default:
			return -EOPNOTSUPP;
		}
	}

	if (oif == 0)
		return -EOPNOTSUPP;

	*out_oif = oif;
	*out_action_flags = flags;
	return 0;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_intent_lower);
#endif

/* ------------------------------------------------------------------------- */
/* Action parsing                                                             */
/*                                                                            */
/* T-M6-A1: builds the canonical fdo_flow_intent (match + typed actions), then*/
/* lowers it to (oif, action_flags). Also returns the egress net_device *     */
/* (act->dev) so the caller can run neigh_lookup() and fill                    */
/* key->next_hop_mac / egress_mac. The pointer is borrowed from the rule and  */
/* is RCU-protected; caller must use it before returning from the             */
/* FLOW_CLS_REPLACE handler.                                                   */
/* ------------------------------------------------------------------------- */

static int fdo_parse_action(struct flow_cls_offload *f,
			    struct fdo_flow_key *key,
			    u32 *out_action_flags, u32 *out_oif,
			    struct net_device **out_egress_dev,
			    struct fdo_tnl_path *tnl_path)
{
	struct flow_rule *rule = flow_cls_offload_flow_rule(f);
	struct fdo_tnl_params *tnl = &tnl_path->p;
	struct flow_action_entry *act;
	struct net_device *egress = NULL;
	struct fdo_flow_intent intent = {
		.match = key,
		.owner = (u64)f->cookie,
		.generation = 0, /* A3 assigns real generations */
	};
	/*
	 * T-M6-7.0: accumulate IPv6 NAT addresses across the 4x 32-bit mangle
	 * chunks the kernel emits (one flow_action per 32-bit word) before
	 * adding a single typed action.
	 */
	u8  v6_snat[16] = {0}, v6_dnat[16] = {0};
	u32 v6_snat_seen = 0, v6_dnat_seen = 0;
	bool seen_l3_nat = false;
	/*
	 * T-M6-8: single-tag depth guard. The kernel flowtable can emit up to
	 * NF_FLOW_TABLE_ENCAP_MAX=2 VLAN_POP/PUSH (QinQ); this release supports
	 * exactly one tag per direction, so a second pop or push fails closed.
	 */
	u8  vlan_pop_seen = 0, vlan_push_seen = 0, pppoe_push_seen = 0;
	u32 oif = 0;
	int i, rc;

	flow_action_for_each(i, act, &rule->action) {
		switch (act->id) {
		case FLOW_ACTION_REDIRECT:
		case FLOW_ACTION_MIRRED:
			if (!act->dev)
				return -EOPNOTSUPP;
			oif = act->dev->ifindex;
			egress = act->dev;
			rc = fdo_intent_add(&intent, FDO_ACTION_REDIRECT, oif);
			if (rc)
				return rc;
			/* Every routed flow decrements TTL in the FE chain. */
			rc = fdo_intent_add(&intent, FDO_ACTION_TTL_DEC, 0);
			if (rc)
				return rc;
			break;
		case FLOW_ACTION_CSUM:
			break;
		case FLOW_ACTION_PTYPE:
		case FLOW_ACTION_ACCEPT:
			break;
		/*
		 * T-M6-A2 (strict action acceptance, 2026-08-18).
		 *
		 * kernel nf_flow_table (nf_flow_rule_route_common) always
		 * emits FLOW_ACTION_MANGLE of htype ETH for the next-hop
		 * L2 src/dst rewrite on EVERY forwarded flow. The FE-VM
		 * hardware path already performs that L2 rewrite via
		 * INSERT_L2_HDR from the resolved neighbour MAC, so an
		 * ETH-type MANGLE is genuinely satisfied by the HW record
		 * and is accepted.
		 *
		 * MANGLE of htype IP4/IP6/TCP/UDP is only emitted when the
		 * flow carries NF_FLOW_SNAT/DNAT — i.e. address/port NAT.
		 * The HW record does NOT apply those rewrites yet (the NAT
		 * compiler is T-M6-7). Accepting them as a no-op would
		 * publish an in_hw record that forwards NAT traffic WITHOUT
		 * translating it — silent misforwarding. Until T-M6-7,
		 * return -EOPNOTSUPP so the flow stays on the kernel SW
		 * fastpath, which translates correctly.
		 *
		 * FLOW_ACTION_ADD is a NAT-adjacent field increment with the
		 * same "not applied in HW" hazard: reject it.
		 *
		 * VLAN push/pop and PPPoE push set encap that the HW record
		 * does not build (VLAN is deferred T-M6-8, PPPoE is M6-C).
		 * Previously VLAN_PUSH/POP only set action_flags bits that
		 * fdo_hw_flow_insert() ignores (fdo_hw.c: (void)action_flags),
		 * so those flows offloaded WITHOUT the tag operation — the
		 * same misforwarding class. Reject until implemented.
		 */
		case FLOW_ACTION_MANGLE:
			if (act->mangle.htype == FLOW_ACT_MANGLE_HDR_TYPE_ETH) {
				/* W3-3: a tunnel flow takes its underlay MACs
				 * from these; others ignore the record. */
				fdo_tnl_eth_mangle(&tnl_path->eth,
						   act->mangle.offset,
						   act->mangle.mask,
						   act->mangle.val);
				rc = fdo_intent_add(&intent,
						    FDO_ACTION_L2_REWRITE, 0);
				if (rc)
					return rc;
				break; /* L2 rewrite done by INSERT_L2_HDR */
			}
			/*
			 * T-M6-7.0: an L3/L4 mangle is a NAT/PAT rewrite. Decode
			 * the translated value straight from the mangle entry
			 * ({htype, offset, mask, val}), which is already the
			 * correct per-direction value (the kernel emits distinct
			 * ORIGINAL/REPLY rules). new = (old & mask) | val, val in
			 * network byte order. This is exactly how in-tree SoC
			 * router drivers (MediaTek/Airoha PPE, bnxt) decode NAT.
			 */
			switch (act->mangle.htype) {
			case FLOW_ACT_MANGLE_HDR_TYPE_IP4: {
				__be32 v = (__be32)act->mangle.val;

				if (act->mangle.offset ==
				    offsetof(struct iphdr, saddr))
					rc = fdo_intent_add_nat(&intent,
						FDO_ACTION_NAT_SRC,
						(const u8 *)&v, 4, 0);
				else if (act->mangle.offset ==
					 offsetof(struct iphdr, daddr))
					rc = fdo_intent_add_nat(&intent,
						FDO_ACTION_NAT_DST,
						(const u8 *)&v, 4, 0);
				else
					rc = -EOPNOTSUPP;
				if (rc)
					return rc;
				seen_l3_nat = true;
				break;
			}
			case FLOW_ACT_MANGLE_HDR_TYPE_IP6: {
				/* One 32-bit chunk per entry; offset is relative
				 * to the ipv6hdr. Accumulate into the 16-byte
				 * src/dst buffer and emit the typed action only
				 * once all four chunks of that address arrive. */
				__be32 v = (__be32)act->mangle.val;
				u32 soff = offsetof(struct ipv6hdr, saddr);
				u32 doff = offsetof(struct ipv6hdr, daddr);

				if (act->mangle.offset >= soff &&
				    act->mangle.offset <  soff + 16 &&
				    !((act->mangle.offset - soff) & 3)) {
					u32 idx = act->mangle.offset - soff;

					memcpy(&v6_snat[idx], &v, 4);
					v6_snat_seen |= 1u << (idx >> 2);
					if (v6_snat_seen == 0xf) {
						rc = fdo_intent_add_nat(&intent,
							FDO_ACTION_NAT_SRC,
							v6_snat, 16, 0);
						if (rc)
							return rc;
						seen_l3_nat = true;
					}
				} else if (act->mangle.offset >= doff &&
					   act->mangle.offset <  doff + 16 &&
					   !((act->mangle.offset - doff) & 3)) {
					u32 idx = act->mangle.offset - doff;

					memcpy(&v6_dnat[idx], &v, 4);
					v6_dnat_seen |= 1u << (idx >> 2);
					if (v6_dnat_seen == 0xf) {
						rc = fdo_intent_add_nat(&intent,
							FDO_ACTION_NAT_DST,
							v6_dnat, 16, 0);
						if (rc)
							return rc;
						seen_l3_nat = true;
					}
				} else {
					return -EOPNOTSUPP;
				}
				break;
			}
			case FLOW_ACT_MANGLE_HDR_TYPE_TCP:
			case FLOW_ACT_MANGLE_HDR_TYPE_UDP: {
				/* offset 0: upper-half mask => source port,
				 * lower-half => dest port (see
				 * flow_offload_port_snat/dnat). The port value
				 * is packed into val at the masked half. */
				u32 hv = ntohl((__be32)act->mangle.val);

				/* Reject L4 port NAT with no L3 NAT context
				 * (bnxt rule) — the FE NAT compiler only
				 * rewrites ports alongside an address xlate. */
				if (!seen_l3_nat)
					return -EOPNOTSUPP;
				if (act->mangle.mask == (u32)~htonl(0xffff0000))
					rc = fdo_intent_add_nat(&intent,
						FDO_ACTION_NAPT_SPORT, NULL, 0,
						htons((u16)(hv >> 16)));
				else if (act->mangle.mask ==
					 (u32)~htonl(0x0000ffff))
					rc = fdo_intent_add_nat(&intent,
						FDO_ACTION_NAPT_DPORT, NULL, 0,
						htons((u16)(hv & 0xffff)));
				else
					rc = -EOPNOTSUPP;
				if (rc)
					return rc;
				break;
			}
			default:
				return -EOPNOTSUPP;
			}
			break;
		case FLOW_ACTION_ADD:
			pr_info_ratelimited("fdo: flow_offload: FLOW_ACTION_ADD (NAT field add) not offloaded — SW fallback (T-M6-7)\n");
			return -EOPNOTSUPP;
		case FLOW_ACTION_VLAN_POP:
			/* T-M6-8: POP has no action fields. Single ingress tag only;
			 * the kernel omits POP when in_vlan_ingress says HW already
			 * stripped it, so every POP reaching us must be represented. */
			if (++vlan_pop_seen > 1)
				return -EOPNOTSUPP;
			rc = fdo_intent_add_vlan(&intent, FDO_ACTION_VLAN_POP,
						 0, 0, 0);
			if (rc)
				return rc;
			break;
		case FLOW_ACTION_VLAN_PUSH:
			/* Linux nf_flow_table_offload emits VLAN_PUSH OUTER-FIRST
			 * (encap[0] = outer S-tag, encap[1] = inner C-tag).
			 * Single 802.1Q tag by default; W3-2 opt-in (qinq_offload)
			 * permits a 2-tag stack (outer 802.1ad/802.1Q + inner 802.1Q). */
			++vlan_push_seen;
			if (vlan_push_seen == 1) {
				bool ok_tpid = (act->vlan.proto == htons(ETH_P_8021Q)) ||
					       (READ_ONCE(fdo_qinq_offload) &&
						act->vlan.proto == htons(ETH_P_8021AD));
				if (!ok_tpid ||
				    act->vlan.vid > VLAN_VID_MASK ||
				    act->vlan.prio > 7)
					return -EOPNOTSUPP;
			} else if (vlan_push_seen == 2 &&
				   READ_ONCE(fdo_qinq_offload)) {
				if (act->vlan.proto != htons(ETH_P_8021Q) ||
				    act->vlan.vid > VLAN_VID_MASK ||
				    act->vlan.prio > 7)
					return -EOPNOTSUPP;
			} else {
				return -EOPNOTSUPP;
			}
			rc = fdo_intent_add_vlan(&intent, FDO_ACTION_VLAN_PUSH,
						 act->vlan.vid, act->vlan.proto,
						 act->vlan.prio);
			if (rc)
				return rc;
			break;
		case FLOW_ACTION_PPPOE_PUSH:
			/* T-M6-SP4: LAN->PPPoE. One session header; the replace
			 * path cross-checks the session against the flow tuple. */
			if (++pppoe_push_seen > 1 || !act->pppoe.sid)
				return -EOPNOTSUPP;
			key->pppoe_push_sid = act->pppoe.sid;
			key->vlan_edit_flags |= FDO_VLANF_PPPOE_INSERT;
			break;
		case FLOW_ACTION_VLAN_MANGLE:
		case FLOW_ACTION_VLAN_PUSH_ETH:
		case FLOW_ACTION_VLAN_POP_ETH:
			/* tc-only VLAN mutation / Ethernet-header actions are not emitted
			 * by the routed nft flowtable path. Fail closed rather than silently
			 * applying incomplete semantics. */
			return -EOPNOTSUPP;
		case FLOW_ACTION_TUNNEL_ENCAP:
			/* W3-3 D1: the outer header for a sit/ip6tnl egress.
			 * One per rule; refused unless tunnel_offload=1. The
			 * replace gate decides whether it is offloadable.
			 * TUNNEL_DECAP stays in the default refusal. */
			if (!fdo_tnl_enabled() || tnl->mode)
				return -EOPNOTSUPP;
			if (fdo_tnl_info_params(act->tunnel, tnl))
				return -EOPNOTSUPP;
			break;
		default:
			pr_info_ratelimited("fdo: flow_offload: parse_action: unhandled act->id=%u (treating as -EOPNOTSUPP)\n",
					    act->id);
			return -EOPNOTSUPP;
		}
	}

	if (oif == 0) {
		pr_info_ratelimited("fdo: flow_offload: parse_action: no REDIRECT/MIRRED found (oif still 0)\n");
		return -EOPNOTSUPP;
	}

	/*
	 * T-M6-7.0: stash any parsed NAT/PAT translation into the flow key so
	 * it round-trips through DESTROY/pending/neighbour rebuilds. This does
	 * NOT change the FE comparison key (still the original ingress tuple);
	 * T-M6-7.1 consumes these as FE opcode rewrite params. The plain routed
	 * flow adds no NAT actions, so key->nat_flags stays 0 and the stored
	 * flow is byte-identical to today.
	 */
	for (i = 0; i < intent.n_actions; i++) {
		const struct fdo_flow_action_ent *e = &intent.actions[i];

		switch (e->type) {
		case FDO_ACTION_NAT_SRC:
			key->nat_flags |= FDO_NATF_SNAT;
			memcpy(key->nat_src_ip, e->nat.addr, 16);
			break;
		case FDO_ACTION_NAT_DST:
			key->nat_flags |= FDO_NATF_DNAT;
			memcpy(key->nat_dst_ip, e->nat.addr, 16);
			break;
		case FDO_ACTION_NAPT_SPORT:
			key->nat_flags |= FDO_NATF_SPAT;
			key->nat_sport = e->nat.port;
			break;
		case FDO_ACTION_NAPT_DPORT:
			key->nat_flags |= FDO_NATF_DPAT;
			key->nat_dport = e->nat.port;
			break;
		case FDO_ACTION_VLAN_POP:
			key->vlan_edit_flags |= FDO_VLANF_POP;
			break;
		case FDO_ACTION_VLAN_PUSH:
			/* Linux emits OUTER-FIRST: when a 2nd push arrives, the
			 * 1st push moves to outer (tci2/tpid2) and the 2nd push
			 * becomes inner (tci/tpid). */
			if (!(key->vlan_edit_flags & FDO_VLANF_PUSH)) {
				key->vlan_edit_flags |= FDO_VLANF_PUSH;
				key->vlan_push_tci = htons(
					((u16)e->nat.vlan.prio << VLAN_PRIO_SHIFT) |
					(e->nat.vlan.vid & VLAN_VID_MASK));
				key->vlan_push_tpid = e->nat.vlan.tpid;
			} else if (!(key->vlan_edit_flags & FDO_VLANF_PUSH2)) {
				key->vlan_edit_flags |= FDO_VLANF_PUSH2;
				key->vlan_push_tci2 = key->vlan_push_tci;
				key->vlan_push_tpid2 = key->vlan_push_tpid;
				key->vlan_push_tci = htons(
					((u16)e->nat.vlan.prio << VLAN_PRIO_SHIFT) |
					(e->nat.vlan.vid & VLAN_VID_MASK));
				key->vlan_push_tpid = e->nat.vlan.tpid;
			} else {
				return -EOPNOTSUPP;
			}
			break;
		default:
			break;
		}
	}

	/* Reject bare single-tag 802.1ad (0x88A8 without inner 802.1Q). */
	if ((key->vlan_edit_flags & FDO_VLANF_PUSH) &&
	    !(key->vlan_edit_flags & FDO_VLANF_PUSH2) &&
	    key->vlan_push_tpid != htons(ETH_P_8021Q))
		return -EOPNOTSUPP;

	/* Lower the canonical intent to the legacy (oif, action_flags) pair.
	 * For the IPv4-unicast flow this yields the exact pre-A1 values.
	 * When NAT actions are present fdo_intent_lower() returns -EOPNOTSUPP
	 * (the FE-VM NAT opcode compiler is T-M6-7.1), so the flow fails closed
	 * to the software fastpath — but its translation is now fully parsed
	 * and carried, ready for 7.1 to consume. */
	rc = fdo_intent_lower(&intent, &oif, out_action_flags);
	if (rc)
		return rc;
	*out_oif = oif;
	if (out_egress_dev)
		*out_egress_dev = egress;
	return 0;
}

/* ------------------------------------------------------------------------- */
/* PR14z11 (2026-05-19): recover the true next-hop dst from flow_offload.    */
/*                                                                            */
/* Root cause of PR14z10's M2 FAIL (6.918 Gbps PASS, 66.76% CPU FAIL):       */
/*                                                                            */
/* nf_flow_table_offload.c line 896 sets                                     */
/*    cls_flow->cookie = (unsigned long)tuple                                 */
/* where `tuple` is `struct flow_offload_tuple *` for ONE direction of the   */
/* conntrack flow.  When the REV direction is offered, the FLOW_DISSECTOR    */
/* key built from `tuple->src_v4 / tuple->dst_v4` encodes the REPLY tuple —  */
/* but conntrack's "reply tuple" semantics swap src/dst, so `dst_v4` for     */
/* the REV REPLACE is the DUT's OWN ip (the original src of the FWD).  That  */
/* address is never resolvable as a neighbour anywhere, so PR14z10's poll    */
/* tried `neigh_lookup(dst=DUT-ip)` 300+ times across both ifindices for    */
/* the full 30 s test and never drained a single REV cookie.  Every REV     */
/* packet fell back to the SW flowtable fast path, pushing CPU to 67%.       */
/*                                                                            */
/* The kernel's own `flow_offload_eth_dst()` (nf_flow_table_offload.c        */
/* line 280) reveals the canonical recipe for the                            */
/* FLOW_OFFLOAD_XMIT_NEIGH path:                                              */
/*                                                                            */
/*   this_tuple  = &flow->tuplehash[dir].tuple;                               */
/*   other_tuple = &flow->tuplehash[!dir].tuple;                              */
/*   daddr       = &other_tuple->src_v4;            <- true next-hop IP     */
/*   n = dst_neigh_lookup(this_tuple->dst_cache, daddr);                     */
/*                                                                            */
/* i.e. the OTHER direction's `src_v4` IS this direction's true L3 next-hop. */
/* For a forwarded TCP stream over a routed segment, the OPPOSITE tuple's    */
/* src_v4 is exactly the next-hop the kernel routed against.                 */
/*                                                                            */
/* Recovery from cookie: the cookie is `(unsigned long)tuple`, where tuple   */
/* is the address of `flow->tuplehash[dir].tuple` (an inner field of         */
/* flow_offload_tuple_rhash, which is in turn an array element of            */
/* flow_offload.tuplehash[]).  Two container_of steps reach the parent:     */
/*                                                                            */
/*   rh   = container_of(t,  struct flow_offload_tuple_rhash, tuple);        */
/*   // tuplehash[dir] == *rh, so:                                          */
/*   flow = (struct flow_offload *)((char *)rh -                             */
/*          offsetof(struct flow_offload, tuplehash[t->dir]));               */
/*                                                                            */
/* `t->dir` is encoded in the bitfield set by the kernel at flow install    */
/* time and is valid for the cookie's lifetime.                              */
/*                                                                            */
/* Safety: the cookie/tuple is valid for the duration of the REPLACE         */
/* callback.  The kernel holds the flowtable's rwlock across the offload    */
/* setup path (see nf_flow_offload_work_alloc + nf_flow_offload_tuple)      */
/* so the flow is guaranteed not to be freed while we read.                 */
/* ------------------------------------------------------------------------- */

/*
 * The netdev a tuple's packets leave by: the device the kernel expects the other
 * direction on, but for IPsec the bundle's. Replies may then come from an XFRM
 * interface. RCU read lock held.
 */
static struct net_device *
fdo_tuple_egress_dev_rcu(const struct flow_offload_tuple *t,
			 const struct flow_offload_tuple *other)
{
	if (t->xmit_type == FLOW_OFFLOAD_XMIT_XFRM && t->dst_cache)
		return dst_dev_rcu(t->dst_cache);
	return dev_get_by_index_rcu(&init_net, other->iifidx);
}

static __be32 fdo_z11_other_src_v4(unsigned long cookie, int *out_dir,
				   struct net_device **out_iif,
				   u8 *out_direct_dst_mac,
				   u8 *out_direct_src_mac,
				   bool *out_direct)
{
	struct flow_offload_tuple *t;
	struct flow_offload_tuple_rhash *rh;
	struct flow_offload *flow;
	struct flow_offload_tuple *other;
	int dir;

	if (out_iif)
		*out_iif = NULL;
	if (out_direct_dst_mac)
		eth_zero_addr(out_direct_dst_mac);
	if (out_direct_src_mac)
		eth_zero_addr(out_direct_src_mac);
	if (out_direct)
		*out_direct = false;

	if (!cookie)
		return 0;

	/*
	 * The cookie in the live nft-flowtable offload path is the kernel
	 * address of flow->tuplehash[dir].tuple (see nf_flow_table_offload.c),
	 * so dereferencing it below is safe.  Defensive guard: if a cookie ever
	 * arrives that is not a valid kernel virtual address (e.g. a synthetic
	 * value fed by the kunit harness, or a malformed/legacy caller) do NOT
	 * dereference it — skip the PR14z11 next-hop override instead of taking
	 * a page fault.  In normal operation this check is always true.
	 */
	if (!virt_addr_valid((void *)cookie))
		return 0;

	t   = (struct flow_offload_tuple *)cookie;
	dir = t->dir;
	if (dir < 0 || dir >= FLOW_OFFLOAD_DIR_MAX)
		return 0;

	rh   = container_of(t, struct flow_offload_tuple_rhash, tuple);
	flow = (struct flow_offload *)((char *)rh -
		offsetof(struct flow_offload, tuplehash[dir]));
	if (!flow)
		return 0;

	other = &flow->tuplehash[!dir].tuple;

	if (out_dir)
		*out_dir = dir;
	if (out_iif) {
		/*
		 * The real egress device for the resolvable next-hop,
		 * via init_net (DPAA1 is always init_net).
		 */
		rcu_read_lock();
		*out_iif = fdo_tuple_egress_dev_rcu(t, other);
		/* No refcount held outside rcu — caller treats as
		 * borrowed and re-resolves under its own rcu/ref. */
		rcu_read_unlock();
	}

	/*
	 * FLOW_OFFLOAD_XMIT_DIRECT: the kernel resolved the policy-aware next
	 * hop into out.h_dest. The tuple keeps the route it used (patch 155,
	 * released only after the flow's grace period), and that route, not a
	 * new lookup without the packet's mark or DSCP, names the gateway.
	 */
	if (t->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT) {
		if (out_direct)
			*out_direct = true;
		if (out_direct_dst_mac)
			ether_addr_copy(out_direct_dst_mac, t->out.h_dest);
		if (out_direct_src_mac)
			ether_addr_copy(out_direct_src_mac, t->out.h_source);
	}

	/*
	 * Routed endpoint: other->src_v4 is the far-end host, which is only
	 * the neighbour when it is on-link. The kernel's own
	 * flow_offload_eth_dst() resolves it through dst_neigh_lookup(), i.e.
	 * the route's gateway when the dst uses one. Do the same.
	 */
	if ((t->xmit_type == FLOW_OFFLOAD_XMIT_NEIGH ||
	     t->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT) && t->dst_cache &&
	    t->l3proto == NFPROTO_IPV4)
		return rt_nexthop((const struct rtable *)t->dst_cache,
				  other->src_v4.s_addr);
	/* fdo_xfrm_flow() has checked it. The packets go to the tunnel's peer. */
	if (t->xmit_type == FLOW_OFFLOAD_XMIT_XFRM && t->dst_cache &&
	    dst_xfrm(t->dst_cache))
		return rt_nexthop((const struct rtable *)xfrm_dst_path(t->dst_cache),
				  dst_xfrm(t->dst_cache)->id.daddr.a4);

	/* No retained dst: ask the main table with what the tuple still has. */
	if (t->l3proto == NFPROTO_IPV4) {
		struct flowi4 fl4 = {
			.saddr = t->src_v4.s_addr,
			.daddr = other->src_v4.s_addr,
			.flowi4_oif = t->ifidx,
			.flowi4_iif = t->iifidx,
			.flowi4_mark = READ_ONCE(flow->ct->mark),
			.flowi4_flags = FLOWI_FLAG_ANYSRC,
		};
		struct rtable *rt = ip_route_output_key(&init_net, &fl4);

		if (!IS_ERR(rt)) {
			__be32 nh = rt_nexthop(rt, other->src_v4.s_addr);

			ip_rt_put(rt);
			return nh;
		}
	}
	return other->src_v4.s_addr;
}

/*
 * T-M6-1: IPv6 counterpart of fdo_z11_other_src_v4(). Recovers the real
 * next-hop from the conntrack opposite-direction tuple's src_v6 (the L3 dest
 * the kernel routed THIS direction's egress against) and the netdev it routed
 * through, so v6 neighbour resolution and egress selection match what
 * nf_flow_table's FLOW_OFFLOAD_XMIT_NEIGH path computes. Writes the 16-byte
 * next-hop into @out (returns true) or leaves it untouched (returns false).
 * Does NOT mutate key.dst_ip — only local routing state, exactly like v4.
 */
static bool fdo_z11_other_src_v6(unsigned long cookie, int *out_dir,
				 struct net_device **out_iif,
				 struct in6_addr *out_nh,
				 u8 *out_direct_dst_mac,
				 u8 *out_direct_src_mac,
				 bool *out_direct)
{
	struct flow_offload_tuple *t;
	struct flow_offload_tuple_rhash *rh;
	struct flow_offload *flow;
	struct flow_offload_tuple *other;
	int dir;

	if (out_iif)
		*out_iif = NULL;
	if (out_direct_dst_mac)
		eth_zero_addr(out_direct_dst_mac);
	if (out_direct_src_mac)
		eth_zero_addr(out_direct_src_mac);
	if (out_direct)
		*out_direct = false;
	if (!cookie || !out_nh)
		return false;

	/*
	 * Mirror the v4 guard: the cookie is a kernel pointer to
	 * flow->tuplehash[dir].tuple in the live offload path.  Skip the
	 * PR14z11/T-M6-1 next-hop override if it is not a valid kernel virtual
	 * address rather than dereferencing a bogus pointer.
	 */
	if (!virt_addr_valid((void *)cookie))
		return false;

	t   = (struct flow_offload_tuple *)cookie;
	dir = t->dir;
	if (dir < 0 || dir >= FLOW_OFFLOAD_DIR_MAX)
		return false;

	rh   = container_of(t, struct flow_offload_tuple_rhash, tuple);
	flow = (struct flow_offload *)((char *)rh -
		offsetof(struct flow_offload, tuplehash[dir]));
	if (!flow)
		return false;

	other = &flow->tuplehash[!dir].tuple;

	if (out_dir)
		*out_dir = dir;
	if (out_iif) {
		rcu_read_lock();
		*out_iif = fdo_tuple_egress_dev_rcu(t, other);
		rcu_read_unlock();
	}
	*out_nh = other->src_v6;
	if (t->xmit_type == FLOW_OFFLOAD_XMIT_XFRM && t->dst_cache) {
		const struct xfrm_state *x = dst_xfrm(t->dst_cache);

		if (x && x->props.family == AF_INET6)
			*out_nh = *rt6_nexthop((const struct rt6_info *)xfrm_dst_path(t->dst_cache),
					       &x->id.daddr.in6);
	} else if ((t->xmit_type == FLOW_OFFLOAD_XMIT_NEIGH ||
		    t->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT) && t->dst_cache &&
		   t->l3proto == NFPROTO_IPV6)
		*out_nh = *rt6_nexthop((const struct rt6_info *)t->dst_cache,
				       &other->src_v6);
	else if (t->l3proto == NFPROTO_IPV6) {
		struct flowi6 fl6 = {
			.daddr = other->src_v6,
			.saddr = t->src_v6,
			.flowi6_oif = t->ifidx,
			.flowi6_iif = t->iifidx,
			.flowi6_mark = READ_ONCE(flow->ct->mark),
			.flowi6_flags = FLOWI_FLAG_ANYSRC,
		};
		struct dst_entry *dst = ip6_route_output(&init_net, NULL, &fl6);

		if (dst && !dst->error)
			*out_nh = *rt6_nexthop(dst_rt6_info(dst),
					       &other->src_v6);
		dst_release(dst);
	}

	if (t->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT) {
		if (out_direct)
			*out_direct = true;
		if (out_direct_dst_mac)
			ether_addr_copy(out_direct_dst_mac, t->out.h_dest);
		if (out_direct_src_mac)
			ether_addr_copy(out_direct_src_mac, t->out.h_source);
	}
	return true;
}

/*
 * Serialise @key into the 14-byte EKFC record the FE-VM comparator matches.
 *
 * Layout is the silicon's MSB-first extraction order for EKFC 0x801C0006
 * (F-163, 2026-08-05: KG_SCH_KN_PORT_ID | IPSRC1 | IPDST1 | PTYPE1 |
 * L4PSRC | L4PDST):
 *   PORT_ID(1) SIP(4) DIP(4) PROTO(1) SPORT(2) DPORT(2)
 *
 * The PORT_ID prefix matches the real vendor cdx.ko external-hash key
 * byte-for-byte (union dpa_key, cdx_common.h, nxp-sdk branch) -- see the
 * FDO_FE_KEY_SIZE comment in fdo_internal.h for the full provenance.
 *
 * ENDIANNESS (CR-002, fixed 2026-07-26): @sport/@dport are __be16, i.e. they
 * already hold the bytes in wire order. They MUST be copied, not shifted.
 * The previous code did
 *
 *      k[9] = (key->sport >> 8) & 0xff;  k[10] = key->sport & 0xff;
 *
 * which reads the __be16 as a native integer. On this little-endian ARM64
 * kernel a port whose wire bytes are AD 9C has the numeric value 0x9CAD, so
 * the shift emitted 9C AD — the bytes backwards. Insert and delete shared the
 * bug, so they agreed with each other and software-only tests passed, but
 * neither agreed with the key the KeyGen actually extracts. Silicon-verified
 * reference (2026-07-13, pre-PORT_ID 13-byte capture):
 * 0a63026a 0a6302b9 06 ad9c d903.
 *
 * One builder for insert, delete and tests so the two can never diverge again.
 * Non-static solely so tests/fdo_test_flow_offload.c can pin the exact bytes.
 */
void fdo_fe_build_key(const struct fdo_flow_key *key, u8 k[FDO_FE_KEY_SIZE])
{
	/* F-188: k[0] = 0x00, NOT key->port_id. The silicon's PORT_ID
	 * extraction reads the scheme's zeroed dv0/dv1 default (0x00) --
	 * the raw FMan hw port id (0x11 for eth4) never matches (E25/E26
	 * brute-force + live-hash verified; see decomp/experiments.md E28).
	 */
	k[0] = 0;
	memcpy(&k[1],  key->src_ip, 4);
	memcpy(&k[5],  key->dst_ip, 4);
	k[9] = key->l4_proto;
	memcpy(&k[10], &key->sport, sizeof(key->sport));
	memcpy(&k[12], &key->dport, sizeof(key->dport));
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_fe_build_key);
#endif

/*
 * M6 Piece 3: v6 ehash key builder.  Same MSB-first EKFC extraction order
 * as v4 (F-163: PORT_ID prefix added), 16-byte addresses:
 * PORT_ID(1)+SIP(16)+DIP(16)+PROTO(1)+SPORT(2)+DPORT(2).
 */
void fdo_fe_build_key_v6(const struct fdo_flow_key *key, u8 k[FDO_FE_KEY_SIZE_V6])
{
	k[0] = 0;   /* F-188: PORT_ID = 0x00 (zeroed dv default), see fdo_fe_build_key() */
	memcpy(&k[1],  key->src_ip, 16);
	memcpy(&k[17], key->dst_ip, 16);
	k[33] = key->l4_proto;
	memcpy(&k[34], &key->sport, sizeof(key->sport));
	memcpy(&k[36], &key->dport, sizeof(key->dport));
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_fe_build_key_v6);
#endif

/*
 * Dual-lane 46-byte key builder (specs/fdo-ipv6-dual-lane-key-design.md).
 * Mirrors the F-224 GEC extraction order byte-for-byte so the software key
 * equals what KeyGen emits. The absent family's lane is zero-filled, exactly
 * as the validated GEC codes (0x0b/0x1b) zero-fill from the reset-0 default
 * register on a wrong-family frame (silicon-proven 2026-08-21: v4 flow -> v6
 * lanes 16+16 zero; v6 flow -> v4 lane 8 zero). fdo_flow_key.src_ip/dst_ip are
 * 16-byte; for a v4 flow the address is in the first 4 bytes.
 */
/* F-259: one routed key size across the kernel and fdo.ko (spec 10.3). */
static_assert(FDO_FE_KEY_SIZE_DUAL == FMAN_PCD_FE_ROUTED_KEY_SIZE);
static_assert(FDO_FE_KEY_SIZE_G4_UDP <= FDO_FE_KEY_SIZE_DUAL);

void fdo_fe_build_key_g4_udp(const struct fdo_flow_key *key,
			     u8 k[FDO_FE_KEY_SIZE_G4_UDP])
{
	memset(k, 0, FDO_FE_KEY_SIZE_G4_UDP);
	if (key->l3_proto == FDO_FLOW_L3_IPV6) {
		k[0] = FDO_FE_FAMILY_V6;
		memcpy(&k[9],  key->src_ip, 16);
		memcpy(&k[25], key->dst_ip, 16);
	} else {
		k[0] = FDO_FE_FAMILY_V4;
		memcpy(&k[1], key->src_ip, 4);
		memcpy(&k[5], key->dst_ip, 4);
	}
	memcpy(&k[41], &key->sport, sizeof(key->sport));
	memcpy(&k[43], &key->dport, sizeof(key->dport));
	put_unaligned_be16(key->vlan_ingress_vid & VLAN_VID_MASK, &k[45]);
	put_unaligned_be16(key->pppoe_sid, &k[47]);
}
/* T-M6-SP4: fdo.ko's L2-edit flag is handed to the emitter unchanged. */
static_assert(FDO_VLANF_PPPOE_STRIP == FMAN_PCD_VLANF_PPPOE_STRIP);
static_assert(FDO_VLANF_PPPOE_INSERT == FMAN_PCD_VLANF_PPPOE_INSERT);

void fdo_fe_build_key_dual(const struct fdo_flow_key *key,
			   u8 k[FDO_FE_KEY_SIZE_DUAL])
{
	memset(k, 0, FDO_FE_KEY_SIZE_DUAL);
	if (key->l3_proto == FDO_FLOW_L3_IPV6) {
		k[0] = FDO_FE_FAMILY_V6;
		/* v4 lane k[1..8] stays zero */
		memcpy(&k[9],  key->src_ip, 16);   /* IPv6 src */
		memcpy(&k[25], key->dst_ip, 16);   /* IPv6 dst */
	} else {
		k[0] = FDO_FE_FAMILY_V4;
		memcpy(&k[1], key->src_ip, 4);     /* IPv4 src */
		memcpy(&k[5], key->dst_ip, 4);     /* IPv4 dst */
		/* v6 lanes k[9..40] stay zero */
	}
	k[41] = key->l4_proto;
	memcpy(&k[42], &key->sport, sizeof(key->sport));
	memcpy(&k[44], &key->dport, sizeof(key->dport));
	/* F-259: ingress L2 context, big-endian like the wire. */
	put_unaligned_be16(key->vlan_ingress_vid & VLAN_VID_MASK, &k[46]);
	put_unaligned_be16(key->pppoe_sid, &k[48]);
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_fe_build_key_dual);
#endif

/* ------------------------------------------------------------------------- */
/* F-269 caller containment: keys whose FE delete failed.                   */
/*                                                                            */
/* A failed delete may be linked or unlinked without a completed barrier.    */
/* Retain its key and exclude FDO flowtable reinsertion. A key-only retry     */
/* cannot distinguish the old record from a same-owner replacement. This    */
/* does not retain the egress FQ or netdevice used by an unsettled record.   */
/* ------------------------------------------------------------------------- */
#define FDO_FE_CAP_VLAN		(1U << 0)
#define FDO_FE_CAP_PPPOE	(1U << 1)
#define FDO_FE_CAP_NAT44	(1U << 2)
#define FDO_FE_CAP_NAT66	(1U << 3)
#define FDO_FE_CAP_V6_FRAG	(1U << 4)
#define FDO_FE_CAP_ALL		0xffU

struct fdo_fe_orphan {
	struct list_head node;
	u64 cookie;
	u64 fe_token;
	u64 xfrm_id;
	u8 port_id;
	u8 cap_mask;
	u8 k[FDO_FE_KEY_SIZE_DUAL];
	bool emergency;
	struct fdo_flow_key *retry_key;	/* W4-3: NULL for emergency slots */
};

static LIST_HEAD(fdo_fe_orphans);
static DEFINE_MUTEX(fdo_fe_orphan_lock);
static struct fdo_fe_orphan fdo_fe_emergency[256];
static unsigned int fdo_fe_orphan_count;
static atomic_t fdo_fe_orphan_retained = ATOMIC_INIT(0);
static unsigned int fdo_fe_orphan_readmitted;

static u8 fdo_fe_key_cap_mask(const struct fdo_flow_key *key)
{
	u8 mask = 0;
	u8 vflags = key->in_xfrm_id ? (key->vlan_edit_flags & ~FDO_VLANF_POP) :
				       key->vlan_edit_flags;

	if (vflags & (FDO_VLANF_POP | FDO_VLANF_PUSH))
		mask |= FDO_FE_CAP_VLAN;
	if (key->vlan_edit_flags &
	    (FDO_VLANF_PPPOE_STRIP | FDO_VLANF_PPPOE_INSERT))
		mask |= FDO_FE_CAP_PPPOE;
	if (key->nat_flags)
		mask |= key->l3_proto == FDO_FLOW_L3_IPV6 ?
			FDO_FE_CAP_NAT66 : FDO_FE_CAP_NAT44;
	if (key->l3_proto == FDO_FLOW_L3_IPV6 && key->egress_mtu &&
	    !key->xfrm_id)
		mask |= FDO_FE_CAP_V6_FRAG;
	return mask;
}

static bool fdo_fe_orphan_blocks_cap(u8 cap_mask)
{
	struct fdo_fe_orphan *o;
	bool blocked = false;

	mutex_lock(&fdo_fe_orphan_lock);
	list_for_each_entry(o, &fdo_fe_orphans, node) {
		if (o->emergency || (o->cap_mask & cap_mask)) {
			blocked = true;
			break;
		}
	}
	mutex_unlock(&fdo_fe_orphan_lock);
	return blocked;
}

/* A mismatch settles the old identity, not the replacement. */
static bool fdo_fe_del_settled(int rc)
{
	return rc == 0 || rc == -ENOENT || rc == -ESTALE;
}

static bool fdo_fe_orphan_present_locked(u8 port_id,
					 const u8 k[FDO_FE_KEY_SIZE_DUAL])
{
	struct fdo_fe_orphan *o;

	lockdep_assert_held(&fdo_fe_orphan_lock);
	list_for_each_entry(o, &fdo_fe_orphans, node)
		if (o->port_id == port_id && !memcmp(o->k, k, sizeof(o->k)))
			return true;
	return false;
}

/* W1-5: inbound steered IPsec records live on O/H 0x05, not the WAN RX port. */
static inline u8 fdo_flow_hw_port(const struct fdo_flow_key *key)
{
	return key->in_xfrm_id ? FDO_IPSEC_OH_PORT : key->port_id;
}

/*
 * Delete the FE record for @key; on failure keep its FE key as an orphan.
 * Returns -ESTALE when a different FE owner has replaced this one, or
 * -EAGAIN when the key is quarantined. The emergency slot blocks the entire
 * port if allocation fails.
 */
static int fdo_fe_flow_remove_one_retain(const struct fdo_flow_key *key,
					 u64 cookie, u64 fe_token,
					 const char *what)
{
	struct fdo_fe_orphan *o;
	u8 k[FDO_FE_KEY_SIZE_DUAL];
	u8 hw_port;
	int rc;

	if (!key)
		return -EINVAL;
	hw_port = fdo_flow_hw_port(key);
	fdo_fe_build_key_dual(key, k);
	mutex_lock(&fdo_fe_orphan_lock);
	if (fdo_fe_emergency[hw_port].emergency ||
	    fdo_fe_orphan_present_locked(hw_port, k)) {
		mutex_unlock(&fdo_fe_orphan_lock);
		return -EAGAIN;
	}
	if (!try_module_get(THIS_MODULE)) {
		mutex_unlock(&fdo_fe_orphan_lock);
		pr_warn_ratelimited("fdo: flow_offload: %s cannot pin module; FE delete skipped cookie=0x%llx\n",
				    what, cookie);
		return -ESHUTDOWN;
	}
	rc = fdo_fe_flow_remove(key, fe_token);
	if (fdo_fe_del_settled(rc)) {
		mutex_unlock(&fdo_fe_orphan_lock);
		module_put(THIS_MODULE);
		return rc == -ESTALE ? -ESTALE : 0;
	}

	/* The orphan owns the module pin until recovery or forced teardown. */
	o = kzalloc(sizeof(*o) + sizeof(*key), GFP_KERNEL);
	if (o) {
		o->retry_key = (struct fdo_flow_key *)(o + 1);
		*o->retry_key = *key;
	}
	if (!o) {
		o = &fdo_fe_emergency[hw_port];
		o->emergency = true;
		o->cap_mask = FDO_FE_CAP_ALL;
		pr_err_ratelimited("fdo: flow_offload: %s FE delete failed cookie=0x%llx rc=%d; no memory, port 0x%02x quarantined (hardware may still forward)\n",
				   what, cookie, rc, hw_port);
	} else {
		o->cap_mask = fdo_fe_key_cap_mask(key);
	}
	o->cookie = cookie;
	o->fe_token = fe_token;
	o->xfrm_id = key->xfrm_id;
	o->port_id = hw_port;
	memcpy(o->k, k, sizeof(o->k));
	list_add_tail(&o->node, &fdo_fe_orphans);
	fdo_fe_orphan_count++;
	atomic_inc(&fdo_fe_orphan_retained);
	mutex_unlock(&fdo_fe_orphan_lock);
	pr_warn_ratelimited("fdo: flow_offload: %s FE delete failed cookie=0x%llx rc=%d; key quarantined without retry\n",
			    what, cookie, rc);
	return -EAGAIN;
}

static int fdo_fe_flow_remove_retain(const struct fdo_flow_key *key,
				     u64 cookie, u64 fe_token, const char *what)
{
	int rc, first_err = 0;
	u8 i;

	if (!key)
		return -EINVAL;

	for (i = 0; i < key->n_bond_peers && i < FDO_MAX_BOND_PEERS; i++) {
		struct fdo_flow_key peer_key = *key;

		peer_key.port_id = key->bond_peer_pids[i];
		peer_key.table_idx = key->bond_peer_tidx[i];
		peer_key.n_bond_peers = 0;
		rc = fdo_fe_flow_remove_one_retain(&peer_key, cookie, fe_token,
						   what);
		if (rc && rc != -ESTALE && !first_err)
			first_err = rc;
	}

	rc = fdo_fe_flow_remove_one_retain(key, cookie, fe_token, what);
	if (first_err)
		return first_err;
	return rc;
}

/* Serialize publication with deletion and orphan registration. */
static int fdo_fe_flow_publish(struct fman *fm, u8 port_id,
			       const u8 k[FDO_FE_KEY_SIZE_DUAL],
			       const struct fman_pcd_fe_flow_action *action)
{
	int rc;

	mutex_lock(&fdo_fe_orphan_lock);
	if (fdo_fe_emergency[port_id].emergency ||
	    fdo_fe_orphan_present_locked(port_id, k))
		rc = -EBUSY;
	else
		rc = fman_pcd_fe_flow_add(fm, port_id, action);
	mutex_unlock(&fdo_fe_orphan_lock);
	return rc;
}

/*
 * W4-3: same-boot readmission of quarantined FE keys, run only on an explicit
 * fe_orphan_readmit write. The retried delete reclaims the table quarantine
 * (fman_pcd_ehash_recover) behind a completed INV0+HC barrier before it can
 * settle; after a natural SYNC timeout INV0 stays latched (F-293), every retry
 * fails and the key stays quarantined until cold boot. Emergency slots never
 * readmit: later deletes on that port were refused without being recorded.
 */
static unsigned int fdo_fe_orphan_readmit(void)
{
	struct fdo_fe_orphan *o, *tmp;
	unsigned int readmitted = 0, held = 0;
	int rc;

	mutex_lock(&fdo_fe_orphan_lock);
	list_for_each_entry_safe(o, tmp, &fdo_fe_orphans, node) {
		if (o->emergency || !o->retry_key) {
			held++;
			continue;
		}
		rc = fdo_fe_flow_remove(o->retry_key, o->fe_token);
		if (!fdo_fe_del_settled(rc)) {
			held++;
			continue;
		}
		list_del(&o->node);
		fdo_fe_orphan_count--;
		fdo_fe_orphan_readmitted++;
		kfree(o);
		module_put(THIS_MODULE);
		readmitted++;
	}
	mutex_unlock(&fdo_fe_orphan_lock);
	if (readmitted || held)
		fdo_pr_info("flow_offload: FE orphan readmit settled=%u held=%u\n",
			    readmitted, held);
	return readmitted;
}

/* Module exit does not prove that retained hardware owners were settled. */
static void fdo_fe_orphan_exit(void)
{
	struct fdo_fe_orphan *o, *tmp;
	unsigned int left = 0;

	mutex_lock(&fdo_fe_orphan_lock);
	list_for_each_entry_safe(o, tmp, &fdo_fe_orphans, node) {
		left++;
		pr_err("fdo: flow_offload: exit with unsettled FE record cookie=0x%llx port=0x%02x; teardown not verified\n",
		       o->cookie, o->port_id);
		list_del(&o->node);
		fdo_fe_orphan_count--;
		if (!o->emergency)
			kfree(o);
		module_put(THIS_MODULE);
	}
	mutex_unlock(&fdo_fe_orphan_lock);
	fdo_pr_info("flow_offload: quarantined FE keys=%d unsettled_at_exit=%u\n",
		    atomic_read(&fdo_fe_orphan_retained), left);
}

static int fdo_fe_orphan_readmit_set(const char *val,
				     const struct kernel_param *kp)
{
	bool run;
	int rc;

	rc = kstrtobool(val ? val : "1", &run);
	if (rc || !run)
		return rc;
	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	fdo_fe_orphan_readmit();
	module_put(THIS_MODULE);
	return 0;
}

static const struct kernel_param_ops fdo_fe_orphan_readmit_ops = {
	.set = fdo_fe_orphan_readmit_set,
	.get = param_get_uint,
};
module_param_cb(fe_orphan_readmit, &fdo_fe_orphan_readmit_ops,
		&fdo_fe_orphan_readmitted, 0600);
MODULE_PARM_DESC(fe_orphan_readmit,
		 "Lab only (W4-3): write 1 to retry quarantined FE deletes; reads the number readmitted. Natural SYNC timeouts still need a cold boot.");

/* X2 NATPT probe: begin */
/*
 * Lab-only probe of the 210.10.1 NATPT_4to6 (0x51) and NATPT_6to4 (0x52)
 * handlers (specs/x2-nat64-probe-abi.md). One UDP flow, one slot, no Jool.
 * The parser and template builder are pure so the KUnit suite can pin them;
 * the node itself exists only in CONFIG_NET_FDO_DEBUG_FS builds.
 */
#if defined(CONFIG_NET_FDO_DEBUG_FS) || defined(FDO_KUNIT_EXPORTS)
#define FDO_NATPT_NTOK		12

static bool fdo_natpt_ifname(const char *s, char out[IFNAMSIZ])
{
	size_t n = strlen(s);

	/* eth0 is the management lifeline and never carries a probe. */
	if (!n || n >= IFNAMSIZ || !strcmp(s, "eth0") || strchr(s, '/'))
		return false;
	memcpy(out, s, n + 1);
	return true;
}

static bool fdo_natpt_addr(const char *s, bool v6, u8 out[16])
{
	const char *end;
	size_t n = strlen(s);

	memset(out, 0, 16);
	if (v6) {
		if (in6_pton(s, n, out, -1, &end) != 1 || end != s + n)
			return false;
		return !ipv6_addr_any((const struct in6_addr *)out) &&
		       !ipv6_addr_is_multicast((const struct in6_addr *)out);
	}
	if (in4_pton(s, n, out, -1, &end) != 1 || end != s + n)
		return false;
	return out[0] && !ipv4_is_multicast(*(__be32 *)out) &&
	       !ipv4_is_lbcast(*(__be32 *)out);
}

static bool fdo_natpt_port(const char *s, __be16 *out)
{
	u16 v;

	if (kstrtou16(s, 10, &v) || !v)
		return false;
	*out = htons(v);
	return true;
}

/*
 * add <iif> <4to6|6to4> udp <src> <sport> <dst> <dport> <tsrc> <tdst>
 *     <oif> <dmac>
 * del
 */
int fdo_natpt_parse(const char *line, struct fdo_natpt_req *req)
{
	char buf[FDO_NATPT_LINE_MAX + 1];
	char *tok[FDO_NATPT_NTOK + 1];
	char *cur, *t;
	unsigned int n = 0;
	bool in6;

	if (!line || !req || strscpy(buf, line, sizeof(buf)) < 0)
		return -EINVAL;
	memset(req, 0, sizeof(*req));
	cur = strim(buf);
	while ((t = strsep(&cur, " \t")) != NULL) {
		if (!*t)
			continue;
		if (n == ARRAY_SIZE(tok))
			return -EINVAL;
		tok[n++] = t;
	}
	if (n == 1 && !strcmp(tok[0], "del")) {
		req->del = true;
		return 0;
	}
	if (n != FDO_NATPT_NTOK || strcmp(tok[0], "add") ||
	    strcmp(tok[3], "udp"))
		return -EINVAL;
	if (!strcmp(tok[2], "4to6"))
		req->dir = FDO_NATPT_4TO6;
	else if (!strcmp(tok[2], "6to4"))
		req->dir = FDO_NATPT_6TO4;
	else
		return -EINVAL;
	in6 = req->dir == FDO_NATPT_6TO4;
	if (!fdo_natpt_ifname(tok[1], req->iif) ||
	    !fdo_natpt_addr(tok[4], in6, req->src) ||
	    !fdo_natpt_port(tok[5], &req->sport) ||
	    !fdo_natpt_addr(tok[6], in6, req->dst) ||
	    !fdo_natpt_port(tok[7], &req->dport) ||
	    !fdo_natpt_addr(tok[8], !in6, req->tsrc) ||
	    !fdo_natpt_addr(tok[9], !in6, req->tdst) ||
	    !fdo_natpt_ifname(tok[10], req->oif) ||
	    strlen(tok[11]) != 3 * ETH_ALEN - 1 ||
	    !mac_pton(tok[11], req->dmac) ||
	    !is_valid_ether_addr(req->dmac))
		return -EINVAL;
	return 0;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_natpt_parse);
#endif

/*
 * Output L3 header template and parameter word, after we-are-mono/ASK
 * cdx_ehash.c create_natpt_hm(). Bit 24 copies TTL/hop limit from the
 * replaced header; [23:16] is the template length. The 6to4 word carries the
 * first IPv4 ID (1). Protocol, length, ID, TTL and checksum stay zero: the
 * microcode adds them to the template's sum.
 */
int fdo_natpt_build(const struct fdo_natpt_req *req, u32 *word,
		    u8 tmpl[FDO_NATPT_TMPL_MAX], u8 *len)
{
	if (!req || req->del || !word || !tmpl || !len)
		return -EINVAL;
	memset(tmpl, 0, FDO_NATPT_TMPL_MAX);
	switch (req->dir) {
	case FDO_NATPT_4TO6:
		tmpl[0] = 0x60;
		tmpl[6] = IPPROTO_UDP;
		memcpy(&tmpl[8], req->tsrc, 16);
		memcpy(&tmpl[24], req->tdst, 16);
		*len = 40;
		*word = BIT(24) | (40U << 16);
		return 0;
	case FDO_NATPT_6TO4:
		tmpl[0] = 0x45;
		tmpl[6] = 0x40;			/* DF */
		memcpy(&tmpl[12], req->tsrc, 4);
		memcpy(&tmpl[16], req->tdst, 4);
		*len = 20;
		*word = BIT(24) | (20U << 16) | 1U;
		return 0;
	}
	return -EINVAL;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_natpt_build);
#endif
#endif /* CONFIG_NET_FDO_DEBUG_FS || FDO_KUNIT_EXPORTS */

#ifdef CONFIG_NET_FDO_DEBUG_FS
enum fdo_natpt_state {
	NATPT_NONE,
	NATPT_LIVE,
	NATPT_ORPHANED,	/* FE delete failed: quarantined until readmitted or cold boot */
};

static struct {
	enum fdo_natpt_state state;
	struct fdo_flow_key key;
	char iif[IFNAMSIZ];
	int iif_ifindex;
	int oif_ifindex;
	u8 dir;
	u32 hw_id;
	u64 token;
	int rc;
} fdo_natpt_slot;
static DEFINE_MUTEX(fdo_natpt_lock);
static bool fdo_natpt_enabled;

/*
 * Delete the live record. A failed delete leaves the key on the F-269
 * orphan list, which owns its own module pin and blocks port disengage.
 */
static int fdo_natpt_teardown_locked(void)
{
	int rc;

	lockdep_assert_held(&fdo_natpt_lock);
	if (fdo_natpt_slot.state != NATPT_LIVE)
		return 0;
	mutex_lock(&fdo_flow_lifecycle_lock);
	rc = fdo_fe_flow_remove_one_retain(&fdo_natpt_slot.key, 0,
					   fdo_natpt_slot.token, "natpt probe");
	fdo_hw_flow_remove(fdo_natpt_slot.hw_id);
	mutex_unlock(&fdo_flow_lifecycle_lock);
	fdo_natpt_slot.hw_id = 0;
	if (fdo_fe_del_settled(rc)) {
		fdo_natpt_slot.state = NATPT_NONE;
		rc = 0;
	} else {
		fdo_natpt_slot.state = NATPT_ORPHANED;
		fdo_natpt_slot.rc = rc;
		pr_err("fdo: natpt: delete failed rc=%d; record quarantined until fe_orphan_readmit or a cold boot\n",
		       rc);
	}
	module_put(THIS_MODULE);
	return rc;
}

/*
 * fe_orphan_readmit may since have settled the quarantined key. Absence from
 * the orphan list proves that only for -EAGAIN: -ESHUTDOWN skipped the delete
 * without recording the key, and neither does a port in emergency.
 */
static void fdo_natpt_settle_locked(void)
{
	u8 port = fdo_natpt_slot.key.port_id;
	u8 k[FDO_FE_KEY_SIZE_DUAL];

	lockdep_assert_held(&fdo_natpt_lock);
	if (fdo_natpt_slot.state != NATPT_ORPHANED ||
	    fdo_natpt_slot.rc != -EAGAIN)
		return;
	fdo_fe_build_key_dual(&fdo_natpt_slot.key, k);
	mutex_lock(&fdo_fe_orphan_lock);
	if (!fdo_fe_emergency[port].emergency &&
	    !fdo_fe_orphan_present_locked(port, k)) {
		fdo_natpt_slot.state = NATPT_NONE;
		fdo_natpt_slot.rc = 0;
	}
	mutex_unlock(&fdo_fe_orphan_lock);
}

static int fdo_natpt_add(const struct fdo_natpt_req *req)
{
	struct fman_pcd_fe_flow_action action;
	struct net_device *idev = NULL, *odev = NULL;
	struct fdo_flow_key key;
	struct fdo_hw_pcd *guard;
	struct fman *fm;
	unsigned long enq_off;
	u32 hw_id = 0, tx_fqid = 0, word;
	u8 k[FDO_FE_KEY_SIZE_DUAL];
	u8 tmpl[FDO_NATPT_TMPL_MAX];
	u8 iport, oport, tlen;
	u64 seq, token;
	bool in6 = req->dir == FDO_NATPT_6TO4;
	int rc;

#ifndef FMAN_PCD_NATPT_4TO6
	return -EOPNOTSUPP;	/* kernel without the F-357 emitter */
#endif
	rc = fdo_natpt_build(req, &word, tmpl, &tlen);
	if (rc)
		return rc;
	idev = dev_get_by_name(&init_net, req->iif);
	odev = dev_get_by_name(&init_net, req->oif);
	rc = -ENODEV;
	if (!idev || !odev || is_vlan_dev(idev) || is_vlan_dev(odev) ||
	    fdo_dpaa_get_fman_port_id(idev, &iport) ||
	    fdo_dpaa_get_fman_port_id(odev, &oport))
		goto put_dev;

	memset(&key, 0, sizeof(key));
	key.l3_proto = in6 ? FDO_FLOW_L3_IPV6 : FDO_FLOW_L3_IPV4;
	key.l4_proto = IPPROTO_UDP;
	key.sport = req->sport;
	key.dport = req->dport;
	key.iif = idev->ifindex;
	key.port_id = iport;
	memcpy(key.src_ip, req->src, 16);
	memcpy(key.dst_ip, req->dst, 16);
	ether_addr_copy(key.next_hop_mac, req->dmac);
	ether_addr_copy(key.egress_mac, odev->dev_addr);
	key.oif_phys_ifindex = odev->ifindex;

	mutex_lock(&fdo_natpt_lock);
	fdo_natpt_settle_locked();
	if (fdo_natpt_slot.state != NATPT_NONE) {
		rc = -EBUSY;
		goto unlock_natpt;
	}
	if (fdo_flow_policy_admission_fenced()) {
		rc = -EBUSY;
		goto unlock_natpt;
	}
	if (!try_module_get(THIS_MODULE)) {
		rc = -ESHUTDOWN;
		goto unlock_natpt;
	}
	rc = fdo_hw_flow_policy_snapshot(&seq);
	if (rc)
		goto put_module;
	key.family_policy_seq = seq;
	enq_off = fdo_hw_get_enq_fe_off();
	if (!enq_off) {
		rc = -ENODEV;
		goto put_module;
	}

	mutex_lock(&fdo_flow_lifecycle_lock);
	rc = fdo_hw_flow_insert(&key, odev->ifindex, 0, FDO_HW_DIR_FWD, &hw_id);
	if (rc)
		goto unlock_lifecycle;
	rc = fdo_hw_flow_get_sink_fqid(hw_id, &tx_fqid);
	if (!rc && (!tx_fqid || (tx_fqid & 0x00F00000U) == 0x00F00000U))
		rc = -EOPNOTSUPP;	/* no-confirm TX FQ only, no CEETM */
	if (rc)
		goto remove_hw;

	token = fman_pcd_fe_alloc_token();
	if (!token) {
		rc = -ENOMEM;
		goto remove_hw;
	}
	fdo_fe_build_key_dual(&key, k);
	memset(&action, 0, sizeof(action));
	memcpy(action.key, k, FDO_FE_KEY_SIZE_DUAL);
	action.key_size = FDO_FE_KEY_SIZE_DUAL;
	action.owner_token = token;
	action.enq_off = enq_off;
	action.table_idx = 0;
	action.tx_fqid = tx_fqid;
	ether_addr_copy(action.next_hop_mac, key.next_hop_mac);
	ether_addr_copy(action.egress_mac, key.egress_mac);
	action.eth_type = in6 ? ETH_P_IP : ETH_P_IPV6;	/* output family */
#ifdef FMAN_PCD_NATPT_4TO6
	BUILD_BUG_ON(FDO_NATPT_4TO6 != FMAN_PCD_NATPT_4TO6 ||
		     FDO_NATPT_6TO4 != FMAN_PCD_NATPT_6TO4 ||
		     FDO_NATPT_TMPL_MAX != FMAN_PCD_NATPT_TMPL_MAX);
	action.natpt_dir = req->dir;
	action.natpt_tmpl_len = tlen;
	action.natpt_word = word;
	memcpy(action.natpt_tmpl, tmpl, sizeof(action.natpt_tmpl));
#endif

	rc = fdo_hw_flow_publish_begin(&key, enq_off, &guard, &fm);
	if (rc)
		goto remove_hw;
	if (!fdo_hw_tx_fqid_live_locked(guard, tx_fqid))
		rc = -ENODEV;
	else if (fdo_hw_get_udp_class(iport))
		rc = -EOPNOTSUPP;	/* G4 UDP class would steer the key away */
	else
		rc = fdo_fe_flow_publish(fm, iport, k, &action);
	fdo_hw_flow_publish_end(guard);
	if (rc)
		goto remove_hw;
	mutex_unlock(&fdo_flow_lifecycle_lock);

	fdo_natpt_slot.state = NATPT_LIVE;
	fdo_natpt_slot.key = key;
	strscpy(fdo_natpt_slot.iif, req->iif, sizeof(fdo_natpt_slot.iif));
	fdo_natpt_slot.iif_ifindex = idev->ifindex;
	fdo_natpt_slot.oif_ifindex = odev->ifindex;
	fdo_natpt_slot.dir = req->dir;
	fdo_natpt_slot.hw_id = hw_id;
	fdo_natpt_slot.token = token;
	fdo_natpt_slot.rc = 0;
	mutex_unlock(&fdo_natpt_lock);
	pr_info("fdo: natpt: %s probe live on %s port=0x%02x token=0x%llx\n",
		req->dir == FDO_NATPT_4TO6 ? "4to6" : "6to4", req->iif, iport,
		token);
	dev_put(odev);
	dev_put(idev);
	return 0;

remove_hw:
	fdo_hw_flow_remove(hw_id);
unlock_lifecycle:
	mutex_unlock(&fdo_flow_lifecycle_lock);
put_module:
	module_put(THIS_MODULE);
unlock_natpt:
	mutex_unlock(&fdo_natpt_lock);
put_dev:
	dev_put(odev);
	dev_put(idev);
	return rc;
}

static int fdo_natpt_del(void)
{
	int rc;

	mutex_lock(&fdo_natpt_lock);
	rc = fdo_natpt_teardown_locked();
	mutex_unlock(&fdo_natpt_lock);
	return rc;
}

/* Called from fdo_flow_port_withdraw() under rtnl, before the lifecycle lock. */
void fdo_natpt_port_withdraw(u8 hw_port_id, int ifindex)
{
	mutex_lock(&fdo_natpt_lock);
	if (fdo_natpt_slot.state == NATPT_LIVE &&
	    ((hw_port_id != 0xff && hw_port_id == fdo_natpt_slot.key.port_id) ||
	     (ifindex > 0 && (ifindex == fdo_natpt_slot.iif_ifindex ||
			      ifindex == fdo_natpt_slot.oif_ifindex))))
		fdo_natpt_teardown_locked();
	mutex_unlock(&fdo_natpt_lock);
}

static int fdo_natpt_param_set(const char *val, const struct kernel_param *kp)
{
	bool on;
	int rc;

	rc = kstrtobool(val, &on);
	if (rc)
		return rc;
	WRITE_ONCE(fdo_natpt_enabled, on);
	if (!on)
		fdo_natpt_del();
	return 0;
}

static const struct kernel_param_ops fdo_natpt_param_ops = {
	.set = fdo_natpt_param_set,
	.get = param_get_bool,
};
module_param_cb(natpt_probe, &fdo_natpt_param_ops, &fdo_natpt_enabled, 0600);
MODULE_PARM_DESC(natpt_probe,
		 "Debug only: enable the X2 NATPT probe node /sys/kernel/debug/fdo/natpt (default N).");

static ssize_t fdo_natpt_write(struct file *file, const char __user *ubuf,
			       size_t len, loff_t *ppos)
{
	struct fdo_natpt_req req;
	char buf[FDO_NATPT_LINE_MAX + 1];
	int rc;

	if (!READ_ONCE(fdo_natpt_enabled))
		return -EPERM;
	if (!len || len > FDO_NATPT_LINE_MAX)
		return -EINVAL;
	if (copy_from_user(buf, ubuf, len))
		return -EFAULT;
	buf[len] = '\0';
	rc = fdo_natpt_parse(buf, &req);
	if (rc)
		return rc;
	rc = req.del ? fdo_natpt_del() : fdo_natpt_add(&req);
	return rc ? rc : len;
}

static int fdo_natpt_show(struct seq_file *m, void *v)
{
	struct fdo_hw_ucode_version uv = {};
	char ucode[24] = "unknown";

	if (!fdo_hw_ucode_get_version(&uv))
		snprintf(ucode, sizeof(ucode), "%u.%u.%u", uv.family, uv.major,
			 uv.minor);
	seq_printf(m, "natpt abi=1 enabled=%d ucode=%s opcodes=0x51,0x52 max=1\n",
		   READ_ONCE(fdo_natpt_enabled), ucode);
	mutex_lock(&fdo_natpt_lock);
	fdo_natpt_settle_locked();
	switch (fdo_natpt_slot.state) {
	case NATPT_NONE:
		seq_puts(m, "record none\n");
		break;
	case NATPT_LIVE: {
		u8 k[FDO_FE_KEY_SIZE_DUAL];

		fdo_fe_build_key_dual(&fdo_natpt_slot.key, k);
		seq_printf(m, "record live iif=%s port=0x%02x dir=%s token=0x%llx key=%*phN\n",
			   fdo_natpt_slot.iif, fdo_natpt_slot.key.port_id,
			   fdo_natpt_slot.dir == FDO_NATPT_4TO6 ? "4to6" : "6to4",
			   fdo_natpt_slot.token, FDO_FE_KEY_SIZE_DUAL, k);
		break;
	}
	case NATPT_ORPHANED:
		seq_printf(m, "record orphaned port=0x%02x rc=%d\n",
			   fdo_natpt_slot.key.port_id, fdo_natpt_slot.rc);
		break;
	}
	mutex_unlock(&fdo_natpt_lock);
	return 0;
}

static int fdo_natpt_open(struct inode *inode, struct file *file)
{
	return single_open(file, fdo_natpt_show, inode->i_private);
}

static const struct file_operations fdo_natpt_fops = {
	.owner	 = THIS_MODULE,
	.open	 = fdo_natpt_open,
	.read	 = seq_read,
	.write	 = fdo_natpt_write,
	.llseek	 = seq_lseek,
	.release = single_release,
};

void fdo_natpt_debugfs_init(struct dentry *root)
{
	if (root)
		debugfs_create_file("natpt", 0600, root, NULL, &fdo_natpt_fops);
}

/*
 * A live record pins the module, so only a forced unload gets here with one.
 * try_module_get() fails while the module is going, so delete directly.
 */
void fdo_natpt_exit(void)
{
	int rc;

	mutex_lock(&fdo_natpt_lock);
	/* -ESHUTDOWN: an earlier teardown skipped the delete (module going). */
	if (fdo_natpt_slot.state == NATPT_LIVE ||
	    (fdo_natpt_slot.state == NATPT_ORPHANED &&
	     fdo_natpt_slot.rc == -ESHUTDOWN)) {
		mutex_lock(&fdo_flow_lifecycle_lock);
		rc = fdo_fe_flow_remove(&fdo_natpt_slot.key,
					fdo_natpt_slot.token);
		if (fdo_natpt_slot.hw_id)
			fdo_hw_flow_remove(fdo_natpt_slot.hw_id);
		mutex_unlock(&fdo_flow_lifecycle_lock);
		if (!fdo_fe_del_settled(rc))
			pr_err("fdo: natpt: exit delete failed rc=%d; teardown not verified, cold boot required\n",
			       rc);
		fdo_natpt_slot.state = NATPT_NONE;
	}
	mutex_unlock(&fdo_natpt_lock);
}
#endif /* CONFIG_NET_FDO_DEBUG_FS */
/* X2 NATPT probe: end */

/*
 * Compare the flowtable snapshot with the live PPP path. This is an
 * admission check, not an exclusion against a subsequent channel teardown.
 */
static bool fdo_pppoe_path_current(const struct fdo_flow_key *key)
{
	const struct fdo_pppoe_info info = key->pppoe_session;
#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 3, 0)
	struct net_device_path_ctx ctx = {
		.ether_type = key->l3_proto == FDO_FLOW_L3_IPV6 ?
			      htons(ETH_P_IPV6) : htons(ETH_P_IP),
	};
#else
	const u8 zero[ETH_ALEN] = {};
#endif
	struct net_device_path_stack stack;
	const struct net_device *dev;
	u8 source[ETH_ALEN] __aligned(2) = {};
	bool seen_pppoe = false, seen_vlan = false, seen_eth = false;
	bool valid = false;
	int i;

	if (!info.session_ifindex || !info.ifindex || !info.sid ||
	    fdo_hw_dev_has_soft_qdisc(info.session_ifindex) ||
	    !fdo_pppoe_session_is_current(key->pppoe_session_epoch) ||
	    !fdo_pppoe_port_armed(info.ifindex, key->l3_proto))
		return false;

	rcu_read_lock();
	dev = dev_get_by_index_rcu(&init_net, info.session_ifindex);
	if (!dev || dev->type != ARPHRD_PPP || !netif_running(dev) ||
	    READ_ONCE(dev->reg_state) != NETREG_REGISTERED)
		goto out;

#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 3, 0)
	ctx.dev = dev;
	if (dev_fill_forward_path(&ctx, &stack) < 0)
		goto out;
#else
	if (dev_fill_forward_path(dev, zero, &stack) < 0)
		goto out;
#endif

	for (i = 0; i < stack.num_paths; i++) {
		const struct net_device_path *path = &stack.path[i];

		if (!path->dev)
			goto out_path;
		if (is_zero_ether_addr(source))
			ether_addr_copy(source, path->dev->dev_addr);
		switch (path->type) {
		case DEV_PATH_PPPOE:
			if (i != 0 || seen_pppoe || path->dev != dev ||
			    path->encap.proto != htons(ETH_P_PPP_SES) ||
			    path->encap.id != info.sid ||
			    !ether_addr_equal(path->encap.h_dest, info.peer_mac))
				goto out_path;
			seen_pppoe = true;
			break;
		case DEV_PATH_VLAN:
			if (!seen_pppoe || seen_vlan || !info.vid ||
			    path->encap.proto != htons(ETH_P_8021Q) ||
			    path->encap.id != info.vid)
				goto out_path;
			seen_vlan = true;
			break;
		case DEV_PATH_ETHERNET:
			if (seen_eth || i != stack.num_paths - 1 ||
			    path->dev->ifindex != info.ifindex)
				goto out_path;
			seen_eth = true;
			break;
		default:
			goto out_path;
		}
	}
	valid = seen_pppoe && seen_eth && seen_vlan == !!info.vid &&
		ether_addr_equal(source, info.src_mac);
out_path:
#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 3, 0)
	dev_fill_forward_path_release(&stack);
#endif
out:
	rcu_read_unlock();
	return valid;
}

/* ------------------------------------------------------------------------- */
/* FE-VM debugfs flow insert helper (Phase 3, 2026-07-07) — converts fdo_flow_key
 * to FMan hash key (L4PDST+L4PSRC+IPDST+IPSRC) and writes fe_flow debugfs. */
/* F-109: Direct kernel API for flow insert — replaces debugfs loopback.
 * Uses fman_pcd_fe_flow_add() with a struct fman_pcd_fe_flow_action
 * instead of filp_open() + kernel_write() to /sys/kernel/debug/.../fe_flow.
 * Key is MSB-first EKFC extraction order: SIP(4)+DIP(4)+PROTO(1)+SPORT(2)+DPORT(2).
 */
static int fdo_fe_flow_insert(const struct fdo_flow_key *key,
			      unsigned long enq_off, u32 tx_fqid,
			      const struct net_device *egress_dev, u64 fe_token)
{
	struct fman_pcd_fe_flow_action action;
	struct fdo_hw_pcd *guard;
	struct fman *fm;
	int rc, table_idx;
	u8 key_buf[FDO_FE_KEY_SIZE_DUAL];
	u8 hw_port;

	if (!key || !fe_token) {
		fdo_pr_warn("fe_flow_insert: missing key or FE owner token\n");
		return -EINVAL;
	}
	hw_port = fdo_flow_hw_port(key);

	rc = fdo_hw_flow_family_ok(key->port_id, key);
	if (rc)
		return rc;

	if (!enq_off) {
		fdo_pr_dbg("fe_flow_insert: invalid ENQ FE offset 0x0\n");
		return -EINVAL;
	}

	memset(&action, 0, sizeof(action));

	/* Dual-lane 46-byte key: ONE key/table/scheme for both families
	 * (specs/fdo-ipv6-dual-lane-key-design.md). The family byte + zeroed
	 * absent lane keep v4 and v6 records disjoint in the one per-port table
	 * (table_idx 0), so no second scheme / parser LCV split. */
	fdo_fe_build_key_dual(key, key_buf);
	if (key->table_idx) {
		table_idx = key->table_idx;
		fdo_fe_build_key_g4_udp(key, action.key);
		action.key_size = FDO_FE_KEY_SIZE_G4_UDP;
	} else {
		table_idx = 0;
		memcpy(action.key, key_buf, FDO_FE_KEY_SIZE_DUAL);
		action.key_size = FDO_FE_KEY_SIZE_DUAL;
	}
	action.owner_token = fe_token;
	action.enq_off   = enq_off;
	/* F-204 / T-M6-1 Phase 2a: explicit ehash selector. This is SEPARATE
	 * from key->port_id, which remains the ingress FMan port for F-195's
	 * own-port miss-FQID resolution. v4 passes 0 exactly as before; v6
	 * would pass 1, but preflight still rejects v6 until Phase 3 dispatch. */
	action.table_idx = (u8)table_idx;

	/* T-M7-2 S1 (2026-08-15): hardware TX terminal. Supply the resolved
	 * per-egress-interface TX FQID plus the routed L2 rewrite (next-hop
	 * MAC as new destination, egress-port MAC as new source, IPv4/IPv6
	 * EtherType). When tx_fqid is non-zero, the FE record (F-198) emits
	 * INSERT_L2_HDR(0x41) + ENQUEUE_PKT(0x01)-to-tx_fqid so a HIT is
	 * forwarded direct-to-wire, bypassing kernel RX reinjection. When it
	 * is zero the record keeps the F-197 own-port RX-FQID reinjection
	 * terminal (observability / fallback). Both MACs are already resolved
	 * in the key by fdo_resolve_neigh_v4() (ARP NUD_VALID) at REPLACE
	 * time; a zero MAC means neigh unresolved and the caller has already
	 * bounced to SW before reaching here. */
	action.tx_fqid = tx_fqid;
	ether_addr_copy(action.next_hop_mac, key->next_hop_mac);
	ether_addr_copy(action.egress_mac, key->egress_mac);
	action.eth_type = (key->l3_proto == FDO_FLOW_L3_IPV6)
				? ETH_P_IPV6 : ETH_P_IP;

	/* F-262: hardware MTU check (05). IPv4: the microcode fragments
	 * DF-clear oversize packets and punts DF-set ones to the host, which
	 * sends ICMP frag-needed (PMTUD intact). IPv6 (measured 2026-10-09):
	 * the microcode always fragments oversize packets and never sends
	 * Packet Too Big, which a router must not do (RFC 8200 4.5). Vendor
	 * parity is the default; an operator who needs RFC behaviour clears the
	 * global ipv6_hw_frag module parameter and such flows stay in software,
	 * where the kernel sends Packet Too Big. There is deliberately no
	 * per-port knob. */
	if (key->egress_mtu) {
		if (key->l3_proto == FDO_FLOW_L3_IPV6 && !key->xfrm_id &&
		    !READ_ONCE(fdo_ipv6_hw_frag))
			return -EOPNOTSUPP;
		action.egress_mtu = key->egress_mtu;
	}

	/* W3-3: approved 6in4/4in6 encap. F-358 emits INSERT_L3_HDR (0x44)
	 * and switches the L2 EtherType to the outer family; eth_type above
	 * stays the inner one. */
	if (key->tnl_type) {
#ifdef FMAN_PCD_FE_TNL_INSERT
		if (!fdo_tnl_enabled() || !tx_fqid || key->egress_mtu ||
		    !fdo_tnl_net_xfrm_allows(&init_net, XFRM_POLICY_OUT) ||
		    key->tnl_hdr_len > sizeof(action.tnl_hdr))
			return -EOPNOTSUPP;
		action.tnl_type = key->tnl_type;
		action.tnl_hdr_len = key->tnl_hdr_len;
		memcpy(action.tnl_hdr, key->tnl_hdr, key->tnl_hdr_len);
#else
		return -EOPNOTSUPP;
#endif
	}

	/*
	 * T-M6-7.1 arming: copy the parsed/carry NAT tuple into the public
	 * FMan action only when the family's NAT gate
	 * is armed. Disarmed (default), action was memset(0) above and these
	 * fields stay zero -> F-230's `if (nat && nat->flags)` is skipped and
	 * the FE record remains byte-identical to F-200/F-226. NAT flag bit
	 * assignments intentionally match FMAN_PCD_NATF_* (1/2/4/8).
	 */
	if (key->nat_flags) {
		/* Close the module-param race between parse/lower/preflight and
		 * record publication: if the gate was cleared after preflight,
		 * NEVER insert a plain routed record for a NAT flow (silent
		 * misforward). Fail closed so the caller removes the tentative
		 * HW-backed SW entry and keeps this flow in the kernel path.
		 * IPv4 uses nat44_offload; IPv6 uses nat66_offload (both default on). */
		bool nat_ok = (key->l3_proto == FDO_FLOW_L3_IPV6)
				      ? fdo_hw_nat66_offload_armed()
				      : fdo_hw_nat44_offload_armed();
		if (!nat_ok)
			return -EOPNOTSUPP;
		action.nat_flags = key->nat_flags;
		memcpy(action.nat_sip, key->nat_src_ip, 16);
		memcpy(action.nat_dip, key->nat_dst_ip, 16);
		action.nat_sport = key->nat_sport;
		action.nat_dport = key->nat_dport;
	}

	/*
	 * T-M6-8d (ehash-vlan-revival, 2026-10-03): R1's "CC leaf AD -> NADEN
	 * -> HMTD" replacement (FDO-VLAN-REARCH.md Option A) turned out to
	 * exercise a CC-tree/AC_CC dispatch mechanism vendor's own FMC policy
	 * (dpa_app/files/etc/cdx_pcd.xml) never uses for ANY traffic class --
	 * independently confirmed unsafe on this silicon (next_engine=3
	 * reliably wedges the port; next_engine=2 is safe but always
	 * dual-delivers to software). Vendor's actual, working, routed-VLAN
	 * mechanism (cdx_ehash.c fill_actions()) is exactly this ehash record
	 * with inline FE-VM opcodes -- the ORIGINAL F-233 approach, just with
	 * the real freeze bug still to characterize/fix. Populate the VLAN
	 * fields below (byte-identical record when vlan_edit_flags==0).
	 */
	if (key->vlan_edit_flags) {
		if ((key->vlan_edit_flags &
		     (FDO_VLANF_PPPOE_STRIP | FDO_VLANF_PPPOE_INSERT)) &&
		    (!fdo_hw_pppoe_offload_armed() ||
		     !fdo_pppoe_sessions_usable() ||
		     !fdo_pppoe_path_current(key)))
			return -EOPNOTSUPP;
		/* Require the VLAN gate on the ingress port for real VLAN edits
		 * (not the internal SEC SA-tag strip on inbound IPsec flows). */
		if (((key->vlan_edit_flags & FDO_VLANF_PUSH) ||
		     ((key->vlan_edit_flags & FDO_VLANF_POP) && !key->in_xfrm_id)) &&
		    !fdo_hw_vlan_offload_armed_port(key->port_id))
			return -EOPNOTSUPP;
		/* Push-only (untagged ingress -> tagged egress) grows the frame
		 * in front of its start; without the vendor 96 B RX internal
		 * margin (patch 0217) it wedged the ingress port RX-deaf. With
		 * 0217 it offloads at line rate (.185, 2026-10-05). The
		 * fdo.vlan_push_only=0 off-switch keeps it in software. */
		if ((key->vlan_edit_flags & FDO_VLANF_PUSH) &&
		    !(key->vlan_edit_flags & FDO_VLANF_POP) &&
		    !fdo_vlan_push_only)
			return -EOPNOTSUPP;
		action.vlan_flags = key->vlan_edit_flags & FDO_VLANF_HW_MASK;
		action.vlan_ingress_vid = key->vlan_ingress_vid;
		/* key holds __be16; the 0209 emitter takes host order and
		 * does its own cpu_to_be*() (raw copy put TPID 0x0081 on the
		 * wire -> every VLAN PUSH HIT frame dropped, 2026-10-04). */
		action.vlan_push_tci = ntohs(key->vlan_push_tci);
		action.vlan_push_tpid = ntohs(key->vlan_push_tpid);
		if (key->vlan_edit_flags & FDO_VLANF_PUSH2) {
			if (!READ_ONCE(fdo_qinq_offload) ||
			    (key->vlan_edit_flags & FDO_VLANF_PPPOE_INSERT))
				return -EOPNOTSUPP;
			action.vlan_push_tci2 = ntohs(key->vlan_push_tci2);
			action.vlan_push_tpid2 = ntohs(key->vlan_push_tpid2);
		}
		action.pppoe_sid = key->pppoe_push_sid;	/* F-261 */
		/* W3-1: opt-in DSCP->PCP lookup on tagged egress through the
		 * egress port when it owns the FMan-global map; fail closed to
		 * software if sibling VLANs on that port have conflicting
		 * egress-qos-map tables or the owner map is not representable. */
		if (READ_ONCE(fdo_dscp_pcp_offload) &&
		    (key->vlan_edit_flags & FDO_VLANF_PUSH) &&
		    !(key->vlan_edit_flags & FDO_VLANF_PUSH2)) {
			bool homogeneous = true;
			u8 opid = 0;
			int pcp;

			rcu_read_lock();
			{
				struct net_device *odev =
					(struct net_device *)egress_dev;
				struct net_device *phys, *vdev;

				if (!odev && key->oif_phys_ifindex)
					odev = dev_get_by_index_rcu(
						&init_net,
						key->oif_phys_ifindex);
				phys = (odev && is_vlan_dev(odev)) ?
				       vlan_dev_real_dev(odev) : odev;
				vdev = (odev && is_vlan_dev(odev)) ?
				       odev :
				       (phys ? fdo_find_push_vlan_dev_rcu(
						       phys, key) : NULL);
				if (phys && vdev)
					homogeneous =
						fdo_vlan_port_dscp_pcp_homogeneous(
							phys, vdev);
				if (phys && fdo_dpaa_get_fman_port_id(phys, &opid))
					opid = 0;
			}
			rcu_read_unlock();
			pcp = fdo_dscp_pcp_decide(homogeneous, opid ?
				fman_pcd_dscp_pcp_port_state(fdo_hw_get_fman(),
							     opid) : 0);
			if (pcp < 0) {
				fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
				return -EOPNOTSUPP;
			}
			action.dscp_pcp_map = pcp > 0;
			action.dscp_pcp_port = opid;
		}
	}

	/* G10 Phase 3: on flows without a live CEETM class match egressing the
	 * port that owns the 210.10.1 MURAM DSCP->CEETM table, enable per-packet
	 * DSCP lookup in ENQUEUE_PKT word2 (live ct->mark / ceetm_classid
	 * strictly outranks DSCP; unrelated non-HTB marks still consult DSCP,
	 * matching dpaa_ceetm_select_queue()). Also resolve oif_phys_ifindex
	 * when egress_dev is NULL (ARP-deferred / neigh-rebuilt paths). */
	if ((action.tx_fqid & 0x00F00000U) == 0x00F00000U) {
		rcu_read_lock();
		{
			const struct net_device *odev = egress_dev;
			const struct net_device *phys;

			if (!odev && key->oif_phys_ifindex)
				odev = dev_get_by_index_rcu(&init_net,
							    key->oif_phys_ifindex);
			phys = (odev && is_vlan_dev(odev)) ?
			       vlan_dev_real_dev(odev) : odev;
			if (phys &&
			    !dpaa_ceetm_classid_is_live((struct net_device *)phys,
							key->ceetm_classid) &&
			    dpaa_ceetm_dscp_map_active((struct net_device *)phys))
				action.dscp_fq_map = true;
		}
		rcu_read_unlock();
	}

	/* F-195/F-204 contract: the second argument remains exclusively the
	 * ingress FMan port for own-port miss-FQID resolution (eth3=0x200,
	 * eth4=0x300). Never overload it with a table index — that historical
	 * bug cross-port dropped eth4 flows. The separate action.table_idx
	 * field now selects ehash table 0/1 inside fman_pcd_fe_flow_add().
	 */
	/* Keep the family and port state stable through FE publication. */
	rc = fdo_hw_flow_publish_begin(key, enq_off, &guard, &fm);
	if (rc)
		return rc;
	/* T1(b): re-validate egress TX FQ is still registered under h->lock. */
	if (!fdo_hw_tx_fqid_live_locked(guard, action.tx_fqid)) {
		fdo_hw_flow_publish_end(guard);
		return -ENODEV;
	}
	if (key->xfrm_id) {
		u8 sec_pp_no = 0;

		/* The lifecycle lock keeps the SA until its flows are flushed. */
		rc = (action.tx_fqid & 0x00F00000U) == 0x00F00000U ? -EOPNOTSUPP :
		     fdo_xfrm_flow_fqid(key->xfrm_id, key->port_id, &action.tx_fqid);
		if (rc) {
			fdo_hw_flow_publish_end(guard);
			return rc;
		}
		if (action.egress_mtu < FDO_IPSEC_MIN_MTU ||
		    action.egress_mtu == 0xffff) {
			fdo_hw_flow_publish_end(guard);
			return -EOPNOTSUPP;
		}
		/* W1-6a: skip pre-SEC fragmentation while preserving DF=1 PMTUD punt;
		 * O/H 0x05 fragments oversize DF=0 ESP after SEC. Applied after
		 * vlan_edit_flags assignment so tagged-LAN POP is preserved. */
		action.vlan_flags |= FMAN_PCD_VLANF_FRAG_DISABLE;
		/* W1-6f: meter outbound LAN->SEC packets via packet-mode profile. */
		if (fdo_hw_sec_plcr_get(&sec_pp_no)) {
			action.sec_police = true;
			action.sec_plcr_pp_no = sec_pp_no;
		}
	}
	if (key->xfrm_policy_epoch &&
	    key->xfrm_policy_epoch != xfrm_fwd_policy_epoch()) {
		fdo_hw_flow_publish_end(guard);
		return -ESTALE;
	}
	if (key->in_xfrm_id) {
		if ((action.tx_fqid & 0x00F00000U) == 0x00F00000U) {
			fdo_hw_flow_publish_end(guard);
			return -EOPNOTSUPP;
		}
		rc = fdo_xfrm_in_flow_check(key->in_xfrm_id, key->in_xfrm_tag,
					    key->xfrm_policy_epoch);
		if (rc) {
			fdo_hw_flow_publish_end(guard);
			return rc;
		}
	}
	/* F-323: re-validate G4 class binding in both directions under h->lock
	 * (closes engage/disengage/pending/neigh-rebuild races). O/H 0x05 only
	 * carries primary row 0 (no G4 UDP class). */
	if (key->in_xfrm_id) {
		if (key->table_idx) {
			fdo_hw_flow_publish_end(guard);
			return -EINVAL;
		}
	} else if (key->l4_proto == IPPROTO_UDP) {
		if (key->table_idx != fdo_hw_get_udp_class(key->port_id)) {
			fdo_hw_flow_publish_end(guard);
			return -EAGAIN;
		}
	} else if (key->table_idx) {
		fdo_hw_flow_publish_end(guard);
		return -EINVAL;
	}
	fdo_pr_dbg("F-195 flow-add call fm=%px action=%px hw_port=0x%02x table_idx=%d key_size=%u sizeof_action=%zu key_size_off=%zu key=%*phN\n",
		   fm, &action, hw_port, table_idx, action.key_size,
		   sizeof(action),
		   offsetof(struct fman_pcd_fe_flow_action, key_size),
		   action.key_size, action.key);
	rc = fdo_fe_flow_publish(fm, hw_port, key_buf, &action);
	fdo_hw_flow_publish_end(guard);
	if (rc)
		fdo_pr_warn("F-195 flow-add return=%d fm=%px action=%px hw_port=0x%02x table_idx=%d key_size=%u\n",
			    rc, fm, &action, hw_port, table_idx,
			    action.key_size);
	return rc;
}

/*
 * Fix B: remove exactly the one FE-VM silicon record for @key. Builds the
 * identical EKFC key fdo_fe_flow_insert() used (including the F-163
 * port_id prefix, preserved in @key since insert time), so fman_pcd_fe_flow_del
 * (per-key, F-117) matches and unlinks just this flow — not clear-all.
 */
static int fdo_fe_flow_remove(const struct fdo_flow_key *key, u64 fe_token)
{
	struct fman *fm;
	u8 k[FDO_FE_KEY_SIZE_DUAL];
	u8 klen;

	if (!key)
		return -EINVAL;
	fm = fdo_hw_get_fman();
	if (!fm)
		return -ENODEV;
	/*
	 * Build the SAME 46-byte dual-lane key the matching insert used, so
	 * per-key fman_pcd_fe_flow_del() unlinks exactly this record. Both
	 * families now share the one 46-byte key/table (the family byte +
	 * zeroed absent lane keep them distinct).
	 */
	if (key->table_idx) {
		fdo_fe_build_key_g4_udp(key, k);
		klen = FDO_FE_KEY_SIZE_G4_UDP;
	} else {
		fdo_fe_build_key_dual(key, k);
		klen = FDO_FE_KEY_SIZE_DUAL;
	}
#ifdef CONFIG_NET_FDO_DEBUG_FS
	/* A retained record can still forward until a cold boot. */
	if (fdo_fe_fault_tcp(&fdo_fault_fe_delete_tcp, key))
		return -ETIMEDOUT;
#endif
	/* Phase 1 (per-port tables) + F-323 (G4 class dispatch) + W1-5 (O/H 0x05):
	 * pass hw_port and key->table_idx (0 = primary 50B, 1..3 = G4 class). */
	return fman_pcd_fe_class_flow_del_identified(fm, fdo_flow_hw_port(key),
						     key->table_idx, k, klen,
						     FMAN_PCD_FE_OWNER_FDO,
						     fe_token);
}


/* FLOW_CLS_* dispatch                                                        */
/* ------------------------------------------------------------------------- */

/*
 * T-M6-8b: does @dev (physical or VLAN vif) own @addr -- i.e. addr falls
 * inside one of dev's own configured subnets? @addr is always the 16-byte
 * fdo_flow_key.src_ip/dst_ip form (v4 packed into the first 4 bytes, v6
 * using all 16). Caller holds rcu_read_lock().
 */
static bool fdo_dev_owns_addr_v4(struct net_device *dev, const u8 *addr16)
{
	struct in_device *in_dev;
	const struct in_ifaddr *ifa;
	__be32 addr;

	memcpy(&addr, addr16, 4);
	if (!addr)
		return false;

	in_dev = __in_dev_get_rcu(dev);
	if (!in_dev)
		return false;

	in_dev_for_each_ifa_rcu(ifa, in_dev) {
		__be32 mask = ifa->ifa_mask;

		if ((addr & mask) == (ifa->ifa_address & mask))
			return true;
	}
	return false;
}

static bool fdo_dev_owns_addr_v6(struct net_device *dev, const u8 *addr16)
{
	const struct in6_addr *addr = (const struct in6_addr *)addr16;
	struct inet6_dev *in6_dev;
	struct inet6_ifaddr *ifa;

	if (ipv6_addr_any(addr))
		return false;

	in6_dev = __in6_dev_get(dev);
	if (!in6_dev)
		return false;

	list_for_each_entry_rcu(ifa, &in6_dev->addr_list, if_list) {
		if (ipv6_prefix_equal(addr, &ifa->addr, ifa->prefix_len))
			return true;
	}
	return false;
}

/*
 * T-M6-8b: unified ingress/egress VLAN-identity resolver.
 *
 * Both the "true ingress" echo-skip filter and the PR14z11 egress
 * override used to compare raw ifindex values (block_cb dev vs. the
 * kernel-reported conntrack-meta ingress_ifindex / the opposite-tuple
 * next-hop iif). That comparison collapses the VLAN-vif-vs-physical
 * distinction: is_vlan_dev(dev) ? vlan_dev_real_dev(dev) : dev always
 * resolves a VLAN vif and its physical parent to the same FMan port,
 * so an ifindex that happens to name the physical device is
 * indistinguishable from one naming its own VLAN vif at the port-ID
 * level -- yet the two need very different treatment for VLAN PUSH/
 * POP tag handling and (for v6 especially) neighbour resolution, whose
 * ND entries live on the VLAN vif, not the physical device.
 *
 * Given a physical net_device and the flow's peer address on that side
 * (src_ip for ingress, next-hop dst for egress), this returns the ONE
 * device -- the physical dev itself, or exactly one of its 802.1Q VLAN
 * uppers -- whose configured subnet actually contains that address.
 * NULL if none owns it (caller fails closed to software, same as
 * today's behaviour when fdo_resolve_ingress_vlan_vid() returned 0).
 *
 * This mirrors the vendor cdx stack's userspace route registration
 * (control_ipv4.c IP_HandleIP_ROUTE_RESOLVE inputDevice/outputDevice/
 * UnderlyingInputDevice: the ingress/egress/VLAN identity is resolved
 * once and stored on the route), except computed live in-kernel per
 * flow instead of pre-resolved once by a userspace connection-manager
 * daemon -- there is no fdo.ko equivalent of that daemon today.
 *
 * Returns a reference-counted device (dev_hold()'d); caller must
 * dev_put() it.
 */
static struct net_device *fdo_resolve_owning_dev(struct net_device *phys,
						  bool is_v6,
						  const u8 *peer_addr16)
{
	struct net_device *upper, *owner = NULL;
	struct list_head *iter;

	if (!phys || !peer_addr16)
		return NULL;

	rcu_read_lock();
	if (is_v6 ? fdo_dev_owns_addr_v6(phys, peer_addr16)
		  : fdo_dev_owns_addr_v4(phys, peer_addr16)) {
		owner = phys;
		goto out;
	}
	netdev_for_each_upper_dev_rcu(phys, upper, iter) {
		if (!is_vlan_dev(upper) ||
		    vlan_dev_vlan_proto(upper) != htons(ETH_P_8021Q))
			continue;
		if (is_v6 ? fdo_dev_owns_addr_v6(upper, peer_addr16)
			  : fdo_dev_owns_addr_v4(upper, peer_addr16)) {
			owner = upper;
			break;
		}
	}
out:
	if (owner)
		dev_hold(owner);
	rcu_read_unlock();
	return owner;
}

/*
 * T-M6-8: resolve the ingress VLAN VID for a POP flow (thin wrapper over
 * fdo_resolve_owning_dev(), preserved for its one existing call site: the
 * POP-direction dissector-empty fallback below). FLOW_ACTION_VLAN_POP
 * carries no VID and the block_cb only gives us the PHYSICAL ingress port
 * (@iif); find the 802.1Q upper of the physical ingress dev whose
 * configured IPv4 subnet contains @peer_v4 (the flow's ingress-side peer
 * address, i.e. key.src_ip for the POP direction). Returns the VID
 * (1..4094) or 0 if no matching vif is found (caller fails closed to SW).
 */
/*
 * Ingress 802.1Q VID straight from the flowtable tuple: encap[] holds this
 * direction's ingress tags, so it is correct even when the flow endpoints
 * are routed (no vif subnet contains the source). 0 = untagged/unknown.
 */
static u16 fdo_cookie_ingress_vid(unsigned long cookie)
{
	const struct flow_offload_tuple *t;
	int i;

	if (!cookie || !virt_addr_valid((void *)cookie))
		return 0;

	t = (const struct flow_offload_tuple *)cookie;
	for (i = 0; i < t->encap_num && i < NF_FLOW_TABLE_ENCAP_MAX; i++)
		if (t->encap[i].proto == htons(ETH_P_8021Q))
			return t->encap[i].id & VLAN_VID_MASK;
	return 0;
}

static u16 fdo_resolve_ingress_vlan_vid(int iif, __be32 peer_v4)
{
	struct net_device *phys, *owner;
	u16 vid = 0;
	u8 addr16[16] = {};

	if (!iif || !peer_v4)
		return 0;

	phys = dev_get_by_index(&init_net, iif);
	if (!phys)
		return 0;

	memcpy(addr16, &peer_v4, 4);
	owner = fdo_resolve_owning_dev(phys, false, addr16);
	if (owner && is_vlan_dev(owner))
		vid = vlan_dev_vlan_id(owner);
	if (owner)
		dev_put(owner);

	dev_put(phys);
	return vid;
}

/*
 * T-M6-SP4: classify a flowtable flow's PPPoE encapsulation.
 *
 * nf_flow_rule_match() only adds a match for 802.1Q encaps, so a flow whose
 * ingress came over PPPoE reaches us as a plain inner-IP match on the
 * physical port; the session lives only in the tuple's encap[] (this
 * direction's ingress encaps). The opposite direction carries
 * FLOW_ACTION_PPPOE_PUSH, built from the OTHER tuple's encap, and transmits
 * FLOW_OFFLOAD_XMIT_DIRECT with the concentrator MAC in this tuple's out.h_dest.
 *
 * Returns 0 when neither tuple has a PPP_SES encap;
 *   FDO_PPPOE_DECAP: this tuple's encap is one PPP_SES (non-zero session)
 *                    plus at most one 802.1Q tag (G2, PPPoE over VLAN), the
 *                    other tuple has none;
 *   FDO_PPPOE_ENCAP: this tuple has no encap, the other tuple's encap is one
 *                    PPP_SES (+ at most one 802.1Q) and this tuple transmits
 *                    DIRECT (concentrator and source MACs filled in);
 *   -EOPNOTSUPP for anything else involving PPPoE (VLAN on the LAN side,
 *                    QinQ, a tag the HW already stripped, session ID 0, which
 *                    would key like a plain frame, F-259).
 * The kernel records the session path outer-last (dev_fill_forward_path()
 * walks ppp -> vlan -> eth, so encap[] = { PPP_SES, 8021Q }); accept either
 * order. pi->vid is the session VLAN (0 = untagged).
 * The cookie is &flow->tuplehash[dir].tuple (nf_flow_offload_init); same
 * guard as fdo_z11_other_src_v4(). A non-kernel cookie is not a flowtable flow.
 */
static bool fdo_tuple_has_pppoe(const struct flow_offload_tuple *t)
{
	int i;

	for (i = 0; i < t->encap_num && i < NF_FLOW_TABLE_ENCAP_MAX; i++)
		if (t->encap[i].proto == htons(ETH_P_PPP_SES))
			return true;
	return false;
}

static bool fdo_tuple_pppoe_encap(const struct flow_offload_tuple *t,
				  u16 *sid, u16 *vid)
{
	int i, n_ses = 0, n_vlan = 0;

	*sid = 0;
	*vid = 0;
	if (t->encap_num < 1 || t->encap_num > NF_FLOW_TABLE_ENCAP_MAX)
		return false;
	for (i = 0; i < t->encap_num; i++) {
		if (t->encap[i].proto == htons(ETH_P_PPP_SES)) {
			n_ses++;
			*sid = t->encap[i].id;
		} else if (t->encap[i].proto == htons(ETH_P_8021Q) &&
			   !(t->in_vlan_ingress & BIT(i))) {
			n_vlan++;
			*vid = t->encap[i].id;
		} else {
			return false;
		}
	}
	return n_ses == 1 && n_vlan <= 1 && *sid &&
	       (!n_vlan || (*vid && *vid < VLAN_VID_MASK));
}

static u32 fdo_tuple_hw_ifindex(const struct flow_offload_tuple *t)
{
#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 3, 0)
	return t->out.ifidx;
#else
	return t->out.hw_ifidx;
#endif
}

static int fdo_tuple_pppoe_ifindex(const struct flow_offload_tuple *t)
{
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 19, 0)
	const struct dst_entry *dst = READ_ONCE(t->dst_cache);
	const struct net_device *dev;
	int ifindex = 0;

	/* The DIRECT tuple names the lower port; the retained route names PPP. */
	rcu_read_lock();
	dev = dst ? dst_dev_rcu(dst) : NULL;
	if (dev && dev->type == ARPHRD_PPP && net_eq(dev_net(dev), &init_net))
		ifindex = dev->ifindex;
	rcu_read_unlock();
	return ifindex;
#else
	return t->out.ifidx;
#endif
}

int fdo_flow_cookie_pppoe(unsigned long cookie, struct fdo_pppoe_info *pi)
{
	const struct flow_offload_tuple *t, *o;
	const struct flow_offload *flow;
	int dir;

	memset(pi, 0, sizeof(*pi));
	if (!cookie || !virt_addr_valid((void *)cookie))
		return 0;

	t = (const struct flow_offload_tuple *)cookie;
	dir = t->dir;
	if (dir < 0 || dir >= FLOW_OFFLOAD_DIR_MAX)
		return 0;
	flow = container_of(t, struct flow_offload, tuplehash[dir].tuple);
	o = &flow->tuplehash[!dir].tuple;

	if (!fdo_tuple_has_pppoe(t) && !fdo_tuple_has_pppoe(o))
		return 0;

	if (!o->encap_num && fdo_tuple_pppoe_encap(t, &pi->sid, &pi->vid)) {
		pi->ifindex = t->iifidx;
		if (o->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT &&
		    (!fdo_tuple_hw_ifindex(o) || fdo_tuple_hw_ifindex(o) == (u32)pi->ifindex)) {
			pi->session_ifindex = fdo_tuple_pppoe_ifindex(o);
			ether_addr_copy(pi->peer_mac, o->out.h_dest);
			ether_addr_copy(pi->src_mac, o->out.h_source);
		}
		return FDO_PPPOE_DECAP;
	}
	if (!t->encap_num && fdo_tuple_pppoe_encap(o, &pi->sid, &pi->vid) &&
	    t->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT &&
	    !is_zero_ether_addr(t->out.h_dest)) {
		pi->ifindex = fdo_tuple_hw_ifindex(t) ?: t->out.ifidx;
		pi->session_ifindex = fdo_tuple_pppoe_ifindex(t);
		ether_addr_copy(pi->peer_mac, t->out.h_dest);
		ether_addr_copy(pi->src_mac, t->out.h_source);
		return FDO_PPPOE_ENCAP;
	}
	return -EOPNOTSUPP;
}
EXPORT_SYMBOL_GPL(fdo_flow_cookie_pppoe);

/*
 * Offloaded UDP is never marked IPS_ASSURED by the kernel: nf_conntrack_udp_packet()
 * sets it only for a packet it processes at least 2 s after the first (stream_ts),
 * and an offloaded flow shows the kernel no packets after hand-over. A non-assured
 * conntrack is an early_drop victim, so when a burst of new flows filled the
 * conntrack table, offloaded UDP elephants were evicted like DNS mice and torn out
 * of hardware (.185, 20k new flows/s: 29-42 % elephant loss; plans/
 * FDO-FLOW-SCALING-PLAN.md §0.3). Apply the kernel's own UDP rule from silicon
 * evidence: called when a stats poll saw the hardware counters advance; the flow
 * must have seen a reply and be past its stream window. TCP is assured at the
 * handshake, before offload, and is left alone.
 *
 * The reply itself is usually never seen by conntrack either: UDP is offload-
 * eligible once confirmed (nft_flow_offload_eval), the flowtable takes the flow on
 * its first packet and both directions then bypass conntrack, so the entry stays
 * [UNREPLIED] (.185 image 1638: all four elephants). Each direction has its own
 * silicon record and stats poll, so packets counted on the REPLY-direction record
 * are a reply seen by the hardware: set IPS_SEEN_REPLY + IPCT_REPLY then, as
 * nf_conntrack_in() does for the first reply packet. One-way UDP stays unassured.
 *
 * Lifetime: runs in the FLOW_CLS_STATS work item, whose NF_FLOW_PENDING bit keeps
 * flowtable gc from freeing the flow (and dropping its ct reference) meanwhile.
 */
static void fdo_flow_cookie_assure_udp(unsigned long cookie)
{
	const struct flow_offload_tuple *t;
	const struct flow_offload *flow;
	struct nf_conn *ct;
	int dir;

	if (!cookie || !virt_addr_valid((void *)cookie))
		return;
	t = (const struct flow_offload_tuple *)cookie;
	dir = t->dir;
	if (dir < 0 || dir >= FLOW_OFFLOAD_DIR_MAX)
		return;
	flow = container_of(t, struct flow_offload, tuplehash[dir].tuple);
	ct = flow->ct;
	if (!ct || nf_ct_protonum(ct) != IPPROTO_UDP)
		return;
	if (dir == FLOW_OFFLOAD_DIR_REPLY &&
	    !test_and_set_bit(IPS_SEEN_REPLY_BIT, &ct->status))
		nf_conntrack_event_cache(IPCT_REPLY, ct);
	if (!test_bit(IPS_SEEN_REPLY_BIT, &ct->status) ||
	    test_bit(IPS_ASSURED_BIT, &ct->status) ||
	    (ct->status & IPS_NAT_CLASH) ||
	    !time_after(jiffies, READ_ONCE(ct->proto.udp.stream_ts)))
		return;
	if (!test_and_set_bit(IPS_ASSURED_BIT, &ct->status))
		nf_conntrack_event_cache(IPCT_ASSURED, ct);
}

/*
 * F-262: the route MTU nf_flow_table recorded for the cookie's direction
 * (flow_offload_fill_route(): egress dst MTU, e.g. 1492 out of a PPPoE
 * session); 0 for a cookie that is not a flowtable tuple.
 */
static u16 fdo_flow_cookie_mtu(unsigned long cookie)
{
	const struct flow_offload_tuple *t;

	if (!cookie || !virt_addr_valid((void *)cookie))
		return 0;
	t = (const struct flow_offload_tuple *)cookie;
	if (t->dir >= FLOW_OFFLOAD_DIR_MAX)
		return 0;
	return t->mtu;
}

/* See fdo_xfrm_flow(). */
static int fdo_flow_cookie_xfrm(unsigned long cookie, u64 *out_id,
				u64 *in_id, u16 *in_tag, u64 *in_epoch)
{
	const struct flow_offload_tuple *t;
	const struct flow_offload *flow;

	*out_id = 0;
	*in_id = 0;
	*in_tag = 0;
	*in_epoch = 0;
	if (!cookie || !virt_addr_valid((void *)cookie))
		return 0;
	t = (const struct flow_offload_tuple *)cookie;
	if (t->dir >= FLOW_OFFLOAD_DIR_MAX)
		return 0;
	flow = container_of(container_of(t, struct flow_offload_tuple_rhash, tuple),
			    struct flow_offload, tuplehash[t->dir]);
	return fdo_xfrm_flow(t, &flow->tuplehash[!t->dir].tuple,
			     out_id, in_id, in_tag, in_epoch);
}

/* G10 Phase 2: read conntrack mark for symmetric SW/HW CEETM class steering. */
static u32 fdo_flow_cookie_mark(unsigned long cookie)
{
#if IS_ENABLED(CONFIG_NF_CONNTRACK_MARK)
	const struct flow_offload_tuple *t;
	const struct flow_offload_tuple_rhash *rh;
	const struct flow_offload *flow;
	const struct nf_conn *ct;

	if (!cookie || !virt_addr_valid((void *)cookie))
		return 0;
	t = (const struct flow_offload_tuple *)cookie;
	if (t->dir >= FLOW_OFFLOAD_DIR_MAX)
		return 0;
	rh = container_of(t, struct flow_offload_tuple_rhash, tuple);
	flow = container_of(rh, struct flow_offload, tuplehash[t->dir]);
	if (!virt_addr_valid(flow))
		return 0;
	ct = READ_ONCE(flow->ct);
	if (!ct || !virt_addr_valid(ct))
		return 0;
	return READ_ONCE(ct->mark);
#else
	return 0;
#endif
}

static bool fdo_flow_cookie_default_zone(unsigned long cookie)
{
	const struct flow_offload_tuple *tuple;
	const struct flow_offload_tuple_rhash *rh;
	const struct flow_offload *flow;
	const struct nf_conn *ct;

	if (!cookie || !virt_addr_valid((void *)cookie))
		return false;
	tuple = (const struct flow_offload_tuple *)cookie;
	if (tuple->dir >= FLOW_OFFLOAD_DIR_MAX)
		return false;
	rh = container_of(tuple, struct flow_offload_tuple_rhash, tuple);
	flow = container_of(rh, struct flow_offload, tuplehash[tuple->dir]);
	if (!virt_addr_valid(flow))
		return false;
	ct = READ_ONCE(flow->ct);
	if (!ct || !virt_addr_valid(ct))
		return false;
	return nf_ct_zone_equal_any(ct, &nf_ct_zone_dflt);
}

/*
 * T-M6-SP4: on a PPPoE session going down, schedule withdrawal of all
 * PPPoE flow records. The kernel does not find them through the PPP netdev
 * because their iifidx is the physical or LAN port; an encap record carries
 * the old session ID and concentrator MAC. Withdrawal is asynchronous and
 * can fail; flowtable fallback and re-offer are not established here.
 */
struct fdo_flush_victim {
	struct list_head node;
	u64 cookie;
	u64 fe_token;
	u64 generation;
	bool hw_backed;
	struct fdo_flow_key key;
};

static int fdo_collect_flush_victim(struct fdo_flow *f, void *arg)
{
	struct fdo_flush_victim *v;

	v = kzalloc(sizeof(*v), GFP_ATOMIC);
	if (!v) {
		pr_warn_ratelimited("fdo: flow_offload: cannot collect cookie=0x%llx for withdrawal; flow retained\n",
				    f->cookie);
		return -ENOMEM;
	}
	v->cookie = f->cookie;
	v->fe_token = f->fe_token;
	v->generation = f->generation;
	v->hw_backed = f->hw_backed;
	v->key = f->key;
	list_add_tail(&v->node, arg);
	return 0;
}

static int fdo_pppoe_collect(struct fdo_flow *f, void *arg)
{
	if (!(f->key.vlan_edit_flags &
	      (FDO_VLANF_PPPOE_STRIP | FDO_VLANF_PPPOE_INSERT)))
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

/* Process context only. The lifecycle lock serializes normal FDO publishers. */
static int __fdo_flow_flush_matching_status(int (*collect)(struct fdo_flow *, void *),
					    const char *what,
					    bool lifecycle_locked,
					    bool *identity_lost,
					    int *walk_rc_out)
{
	struct fdo_flow_table *t = fdo_flow_default_table();
	struct fdo_flush_victim *v, *tmp;
	LIST_HEAD(victims);
	unsigned int n = 0;
	int rc, result = 0;

	if (identity_lost)
		*identity_lost = false;
	if (walk_rc_out)
		*walk_rc_out = 0;
	if (!t)
		return 0;
	/* The lock keeps every unlink out while the walk pauses (A448). */
	if (lifecycle_locked)
		lockdep_assert_held(&fdo_flow_lifecycle_lock);
	else
		mutex_lock(&fdo_flow_lifecycle_lock);
	rc = fdo_flow_walk_resched(t, collect, &victims,
				   &fdo_flow_lifecycle_lock);
	if (!lifecycle_locked)
		mutex_unlock(&fdo_flow_lifecycle_lock);
	if (walk_rc_out)
		*walk_rc_out = rc;
	if (rc) {
		pr_warn_ratelimited("fdo: flow_offload: %s walk failed rc=%d; some flows may remain\n",
				    what, rc);
		result = rc;
	}
	list_for_each_entry_safe(v, tmp, &victims, node) {
		struct fdo_flow *cur;
		bool matches, superseded = false;

		if (lifecycle_locked && result)
			goto free_victim;
		if (!lifecycle_locked)
			mutex_lock(&fdo_flow_lifecycle_lock);
		if (!v->fe_token) {
			pr_warn_ratelimited("fdo: flow_offload: %s cookie=0x%llx lacks an FE token; flow retained\n",
					    what, v->cookie);
			if (!result)
				result = -ESTALE;
			goto next;
		}
		rcu_read_lock();
		cur = fdo_flow_lookup(t, v->cookie);
		matches = cur && cur->generation == v->generation &&
			  cur->fe_token == v->fe_token;
		rcu_read_unlock();
		if (!matches) {
			if (lifecycle_locked && !result)
				result = -ESTALE;
			goto next;
		}
		if (!fdo_flow_gen_tombstone_if_current(t, v->cookie,
						      v->generation)) {
			pr_warn_ratelimited("fdo: flow_offload: %s cookie=0x%llx generation changed; flow retained\n",
					    what, v->cookie);
			if (!result)
				result = -ESTALE;
			goto next;
		}
		fdo_flow_pending_drop_cookie(v->cookie, v->generation);
		rc = fdo_flow_withdraw_owned(t, v->cookie, v->generation,
					     v->fe_token, &v->key, v->hw_backed,
					     what,
					     lifecycle_locked ? &superseded : NULL);
		if (identity_lost && superseded)
			*identity_lost = true;
		if (!rc)
			n++;
		if (!rc || rc == -ENOENT || rc == -ESTALE) {
			fdo_flow_gen_release(t, v->cookie, v->generation);
			if (lifecycle_locked && !result && (rc || superseded))
				result = rc ? rc : -ESTALE;
		} else {
			if (!result)
				result = rc;
			pr_warn_ratelimited("fdo: flow_offload: %s cookie=0x%llx removal failed rc=%d\n",
					    what, v->cookie, rc);
		}
next:
		if (!lifecycle_locked)
			mutex_unlock(&fdo_flow_lifecycle_lock);
free_victim:
		list_del(&v->node);
		kfree(v);
		cond_resched();
	}
	if (n)
		pr_info("fdo: flow_offload: %s, removed %u flow(s)\n",
			what, n);
	return result;
}

static int __fdo_flow_flush_matching(int (*collect)(struct fdo_flow *, void *),
				     const char *what, bool lifecycle_locked,
				     bool *identity_lost)
{
	return __fdo_flow_flush_matching_status(collect, what, lifecycle_locked,
						identity_lost, NULL);
}

static int fdo_vlan_collect(struct fdo_flow *f, void *arg)
{
	u8 vflags = f->key.in_xfrm_id ? (f->key.vlan_edit_flags & ~FDO_VLANF_POP) :
					f->key.vlan_edit_flags;

	if (!f->hw_backed || !(vflags & (FDO_VLANF_POP | FDO_VLANF_PUSH)))
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static int fdo_xfrm_collect_dead(struct fdo_flow *f, void *arg)
{
	bool dead = false;

	if (f->key.xfrm_id && !fdo_xfrm_id_live(f->key.xfrm_id))
		dead = true;
	if (f->key.in_xfrm_id && !fdo_xfrm_in_id_live(f->key.in_xfrm_id))
		dead = true;
	if (!dead)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static int fdo_xfrm_collect_policy(struct fdo_flow *f, void *arg)
{
	u64 cur_epoch = xfrm_fwd_policy_epoch();
	bool drop = false;

	if (f->key.xfrm_id && !fdo_xfrm_id_live(f->key.xfrm_id))
		drop = true;
	if (f->key.in_xfrm_id)
		drop = true;
	if (f->key.xfrm_policy_epoch && f->key.xfrm_policy_epoch != cur_epoch)
		drop = true;
	if (f->key.tnl_type &&
	    !fdo_tnl_net_xfrm_allows(&init_net, XFRM_POLICY_OUT))
		drop = true;
	if (!drop)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static int fdo_xfrm_collect_outbound(struct fdo_flow *f, void *arg)
{
	if (!f->key.xfrm_id)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static bool fdo_fe_xfrm_orphan_present(bool all_out)
{
	struct fdo_fe_orphan *o;
	bool present = false;

	mutex_lock(&fdo_fe_orphan_lock);
	if (fdo_fe_emergency[FDO_IPSEC_OH_PORT].emergency) {
		present = true;
	} else {
		list_for_each_entry(o, &fdo_fe_orphans, node) {
			if (o->emergency || o->port_id == FDO_IPSEC_OH_PORT ||
			    (o->xfrm_id && (all_out || !fdo_xfrm_id_live(o->xfrm_id)))) {
				present = true;
				break;
			}
		}
	}
	mutex_unlock(&fdo_fe_orphan_lock);
	return present;
}

static void fdo_flow_pending_drop_xfrm(bool policy_change, bool all_out)
{
	struct fdo_flow_pending *p, *tmp;
	u64 cur_epoch = xfrm_fwd_policy_epoch();

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		bool drop = false;

		if (p->key.xfrm_id && (all_out || !fdo_xfrm_id_live(p->key.xfrm_id)))
			drop = true;
		if (p->key.in_xfrm_id &&
		    (policy_change || !fdo_xfrm_in_id_live(p->key.in_xfrm_id)))
			drop = true;
		if (policy_change && p->key.xfrm_policy_epoch &&
		    p->key.xfrm_policy_epoch != cur_epoch)
			drop = true;
		if (policy_change && p->key.tnl_type &&
		    !fdo_tnl_net_xfrm_allows(&init_net, XFRM_POLICY_OUT))
			drop = true;
		if (!drop)
			continue;
		list_del(&p->node);
		fdo_flow_pending_count--;
		kfree(p);
	}
	spin_unlock_bh(&fdo_flow_pending_lock);
}

/* 0: no hardware record sends to a deleted SA or uses a stale inbound tag. */
int fdo_flow_xfrm_flush_all(bool policy_change)
{
	int rc;

	mutex_lock(&fdo_flow_lifecycle_lock);
	fdo_flow_pending_drop_xfrm(policy_change, false);
	rc = __fdo_flow_flush_matching(policy_change ? fdo_xfrm_collect_policy :
						       fdo_xfrm_collect_dead,
				       policy_change ? "IPsec FWD policy changed" :
						       "IPsec SA deleted",
				       true, NULL);
	if (!rc && fdo_fe_xfrm_orphan_present(false))
		rc = -EBUSY;
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

/* W1-6a: synchronously drop deferred outbound steered IPsec flows and mark
 * matching hardware entries dead via __fdo_flow_flush_matching() (triggering
 * FE hardware record withdrawal and removing them from the FDO table); SW
 * flowtable revocation via nf_flow_table_revoke_match() (which calls
 * flow_offload_teardown() on matching entries) runs asynchronously via
 * fdo_devchg_flush_work on netdev MTU changes. */
int fdo_flow_xfrm_flush_outbound(void)
{
	int rc;

	mutex_lock(&fdo_flow_lifecycle_lock);
	fdo_flow_pending_drop_xfrm(false, true);
	rc = __fdo_flow_flush_matching(fdo_xfrm_collect_outbound,
				       "IPsec MTU changed", true, NULL);
	if (!rc && fdo_fe_xfrm_orphan_present(true))
		rc = -EBUSY;
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

int fdo_flow_xfrm_flush(void)
{
	return fdo_flow_xfrm_flush_all(false);
}

static int __fdo_flow_capability_flush(int (*collect)(struct fdo_flow *, void *),
				       const char *what, bool *unresolved,
				       u64 *epoch, u8 pending_flags,
				       u8 cap_mask)
{
	bool identity_lost = false;
	int rc;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	rc = fdo_flow_pending_invalidate(epoch, pending_flags);
	if (rc) {
		*unresolved = true;
		pr_err("fdo: flow_offload: %s: pending epoch exhausted; cold boot required\n",
		       what);
		goto out;
	}
	if (*unresolved) {
		rc = -ESTALE;
		goto out;
	}
	rc = fdo_fe_orphan_blocks_cap(cap_mask) ? -EBUSY : 0;
	if (!rc)
		rc = __fdo_flow_flush_matching(collect, what, true,
					       &identity_lost);
	if (identity_lost || rc == -ESTALE || rc == -ENOENT) {
		*unresolved = true;
		pr_err("fdo: flow_offload: %s: withdrawal lost owner identity; a newer hardware record may remain, cold boot required\n",
		       what);
	}
out:
	return rc;
}

static int fdo_flow_capability_flush(int (*collect)(struct fdo_flow *, void *),
				     const char *what, bool *unresolved,
				     u64 *epoch, u8 pending_flags, u8 cap_mask)
{
	int rc;

	mutex_lock(&fdo_flow_lifecycle_lock);
	rc = __fdo_flow_capability_flush(collect, what, unresolved,
					 epoch, pending_flags, cap_mask);
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

/* A replaced owner cannot be identified by retrying the walk. */
static bool fdo_vlan_withdraw_unresolved;
static bool fdo_pppoe_withdraw_unresolved;

int fdo_flow_vlan_flush(void)
{
	if (fdo_hw_vlan_offload_armed())
		return -EINVAL;
	return fdo_flow_capability_flush(fdo_vlan_collect, "VLAN offload disabled",
					 &fdo_vlan_withdraw_unresolved,
					 &fdo_vlan_pending_epoch,
					 FDO_VLANF_POP | FDO_VLANF_PUSH,
					 FDO_FE_CAP_VLAN);
}

int fdo_flow_pppoe_flush_sync(void)
{
	u64 session_epoch;
	int rc;

	if (fdo_hw_pppoe_offload_armed())
		return -EINVAL;
	mutex_lock(&fdo_flow_lifecycle_lock);
	session_epoch = fdo_pppoe_session_snapshot();
	rc = __fdo_flow_capability_flush(fdo_pppoe_collect,
					 "PPPoE offload disabled",
					 &fdo_pppoe_withdraw_unresolved,
					 &fdo_pppoe_pending_epoch,
					 FDO_VLANF_PPPOE_STRIP |
					 FDO_VLANF_PPPOE_INSERT,
					 FDO_FE_CAP_PPPOE);
	if (!rc)
		rc = fdo_pppoe_session_finish_withdrawal(session_epoch);
	if (rc == -EOVERFLOW)
		fdo_pppoe_withdraw_unresolved = true;
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

static void fdo_pppoe_flush_fn(struct work_struct *w)
{
	bool identity_lost = false;
	u64 session_epoch;
	int pending_rc, rc;

	mutex_lock(&fdo_flow_lifecycle_lock);
	if (!fdo_pppoe_session_needs_withdrawal(&session_epoch)) {
		mutex_unlock(&fdo_flow_lifecycle_lock);
		return;
	}
	pending_rc = fdo_flow_pending_invalidate(&fdo_pppoe_pending_epoch,
						 FDO_VLANF_PPPOE_STRIP |
						 FDO_VLANF_PPPOE_INSERT);
	rc = __fdo_flow_flush_matching(fdo_pppoe_collect, "PPPoE session down",
				       true, &identity_lost);
	if (pending_rc || identity_lost || rc == -ESTALE || rc == -ENOENT)
		fdo_pppoe_withdraw_unresolved = true;
	if (!pending_rc && !rc && fdo_pppoe_withdraw_unresolved)
		rc = -ESTALE;
	if (!pending_rc && !rc)
		rc = fdo_fe_orphan_blocks_cap(FDO_FE_CAP_PPPOE) ? -EBUSY : 0;
	if (!pending_rc && !rc)
		rc = fdo_pppoe_session_finish_withdrawal(session_epoch);
	if (rc == -EOVERFLOW)
		fdo_pppoe_withdraw_unresolved = true;
	mutex_unlock(&fdo_flow_lifecycle_lock);
	if (pending_rc || (rc && rc != -EAGAIN) || identity_lost)
		pr_err_ratelimited("fdo: flow_offload: PPPoE session withdrawal incomplete (pending=%d, flows=%d); admission paused, hardware records may remain\n",
				   pending_rc, rc);
}
static DECLARE_WORK(fdo_pppoe_flush_work, fdo_pppoe_flush_fn);

/* Also run after a port disengages. No-op before the flow table exists. */
void fdo_flow_pppoe_flush(void)
{
	bool exhausted = false;

	if (!fdo_flow_default_table())
		return;
	spin_lock_bh(&fdo_flow_pending_lock);
	if (fdo_pppoe_events_live) {
		fdo_pppoe_session_dirty = true;
		if (fdo_pppoe_session_epoch == U64_MAX) {
			fdo_pppoe_session_epoch_exhausted = true;
			exhausted = true;
		} else {
			fdo_pppoe_session_epoch++;
		}
		queue_work(fdo_walk_wq, &fdo_pppoe_flush_work);
	}
	spin_unlock_bh(&fdo_flow_pending_lock);
	if (exhausted)
		pr_err_ratelimited("fdo: flow_offload: PPPoE session epoch exhausted; cold boot required\n");
}
EXPORT_SYMBOL_GPL(fdo_flow_pppoe_flush);

/*
 * F-262: (T1(a)) when the ask.ipv6_hw_frag kill switch is cleared,
 * synchronously withdraw the live IPv6 HW records that carry the microcode
 * MTU check so those flows return to the kernel (Packet Too Big) and report
 * incomplete withdrawal instead of failing silently.
 */
static bool fdo_nat44_withdraw_unresolved;
static bool fdo_nat66_withdraw_unresolved;
static bool fdo_v6_frag_withdraw_unresolved;

static int fdo_nat44_collect(struct fdo_flow *f, void *arg)
{
	if (!f->hw_backed || f->key.l3_proto != FDO_FLOW_L3_IPV4 ||
	    !f->key.nat_flags)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static int fdo_nat66_collect(struct fdo_flow *f, void *arg)
{
	if (!f->hw_backed || f->key.l3_proto != FDO_FLOW_L3_IPV6 ||
	    !f->key.nat_flags)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static int fdo_v6_frag_collect(struct fdo_flow *f, void *arg)
{
	if (!f->hw_backed || f->key.l3_proto != FDO_FLOW_L3_IPV6 ||
	    !f->key.egress_mtu)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static int __fdo_flow_flush_checked(int (*collect)(struct fdo_flow *, void *),
				    const char *what, bool *unresolved,
				    u8 cap_mask)
{
	bool identity_lost = false;
	int rc;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	if (*unresolved)
		return -ESTALE;
	rc = fdo_fe_orphan_blocks_cap(cap_mask) ? -EBUSY : 0;
	if (!rc)
		rc = __fdo_flow_flush_matching(collect, what, true,
					       &identity_lost);
	if (identity_lost || rc == -ESTALE || rc == -ENOENT) {
		*unresolved = true;
		pr_err("fdo: flow_offload: %s: withdrawal lost owner identity; a newer hardware record may remain, cold boot required\n",
		       what);
	}
	return rc;
}

int fdo_flow_nat44_flush(void)
{
	int rc;

	if (fdo_hw_nat44_offload_armed())
		return -EINVAL;
	mutex_lock(&fdo_flow_lifecycle_lock);
	rc = fdo_flow_pending_invalidate_nat44();
	if (rc) {
		fdo_nat44_withdraw_unresolved = true;
		pr_err("fdo: flow_offload: NAT44 offload disabled: pending epoch exhausted; cold boot required\n");
	} else {
		rc = __fdo_flow_flush_checked(fdo_nat44_collect,
					      "NAT44 offload disabled",
					      &fdo_nat44_withdraw_unresolved,
					      FDO_FE_CAP_NAT44);
	}
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

static int fdo_tunnel_collect(struct fdo_flow *f, void *arg)
{
	if (!f->hw_backed || !f->key.tnl_type)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static void fdo_flow_pending_drop_tunnel(void)
{
	struct fdo_flow_pending *p, *tmp;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		if (!p->key.tnl_type)
			continue;
		list_del(&p->node);
		fdo_flow_pending_count--;
		kfree(p);
	}
	spin_unlock_bh(&fdo_flow_pending_lock);
}

int fdo_flow_tunnel_flush(void)
{
	int rc;

	if (!fdo_flow_default_table())
		return 0;
	mutex_lock(&fdo_flow_lifecycle_lock);
	fdo_flow_pending_drop_tunnel();
	rc = __fdo_flow_flush_matching(fdo_tunnel_collect,
				       "W3-3 tunnel offload flush", true, NULL);
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

static int fdo_dscp_pcp_collect(struct fdo_flow *f, void *arg)
{
	if (!f->hw_backed || !(f->key.vlan_edit_flags & FDO_VLANF_PUSH) ||
	    (f->key.vlan_edit_flags & FDO_VLANF_PUSH2))
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static int fdo_flow_dscp_pcp_flush(void)
{
	int rc;

	if (READ_ONCE(fdo_dscp_pcp_offload))
		return -EINVAL;
	if (!fdo_flow_default_table())
		return 0;
	mutex_lock(&fdo_flow_lifecycle_lock);
	rc = __fdo_flow_flush_matching(fdo_dscp_pcp_collect,
				       "W3-1 DSCP->PCP offload disabled",
				       true, NULL);
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

int fdo_flow_nat66_flush(void)
{
	int rc;

	if (fdo_hw_nat66_offload_armed())
		return -EINVAL;
	mutex_lock(&fdo_flow_lifecycle_lock);
	rc = __fdo_flow_flush_checked(fdo_nat66_collect,
				      "NAT66 offload disabled",
				      &fdo_nat66_withdraw_unresolved,
				      FDO_FE_CAP_NAT66);
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

static bool fdo_v6_frag_sw_match(const struct flow_offload *flow, void *data)
{
	(void)data;
	return flow->tuplehash[FLOW_OFFLOAD_DIR_ORIGINAL].tuple.l3proto == NFPROTO_IPV6 ||
	       flow->tuplehash[FLOW_OFFLOAD_DIR_REPLY].tuple.l3proto == NFPROTO_IPV6;
}

static int fdo_flow_v6_frag_flush_sync(void)
{
	unsigned int ft_unres = 0;
	int ft_rc, rc;

	if (READ_ONCE(fdo_ipv6_hw_frag))
		return -EINVAL;
	/* Patch 155: fence SW flowtable admission and drain in-flight adds so
	 * live IPv6 traffic cannot re-admit flows inside the settle loop
	 * (-EBUSY) before fdo_flow_lifecycle_lock withdraws HW records. */
	nf_flow_table_fence_begin();
	synchronize_rcu();
	ft_rc = nf_flow_table_revoke_match(&init_net, fdo_v6_frag_sw_match,
					   NULL, true, &ft_unres);
	mutex_lock(&fdo_flow_lifecycle_lock);
	rc = __fdo_flow_flush_checked(fdo_v6_frag_collect,
				      "IPv6 hardware fragmentation disabled",
				      &fdo_v6_frag_withdraw_unresolved,
				      FDO_FE_CAP_V6_FRAG);
	mutex_unlock(&fdo_flow_lifecycle_lock);
	nf_flow_table_fence_end();
	if (!rc && (ft_rc || ft_unres))
		rc = ft_rc ? ft_rc : -EBUSY;
	return rc;
}

/* T-M6-SP4: is PPPoE offload armed (pppoe_offload on, port engaged) on the
 * session's physical port? */
static bool fdo_pppoe_port_armed(int ifindex, u8 l3_proto)
{
	struct net_device *dev;
	bool armed = false;
	u8 family, pid;

	if (l3_proto == FDO_FLOW_L3_IPV4)
		family = FDO_FAM_V4;
	else if (l3_proto == FDO_FLOW_L3_IPV6)
		family = FDO_FAM_V6;
	else
		return false;

	dev = dev_get_by_index(&init_net, ifindex);
	if (!dev)
		return false;
	if (!fdo_dpaa_get_fman_port_id(dev, &pid))
		armed = fdo_hw_pppoe_offload_armed_port(pid) &&
			(fdo_hw_port_family_mask(pid) & family);
	dev_put(dev);
	return armed;
}

/*
 * G3 (R11 retirement audit, 2026-10-29): the kernel flowtable tears a flow
 * down on NETDEV_DOWN (fdo.ko handles neighbour and route events), but never on
 * an MTU or MAC change of a device the flow uses. The silicon record keeps
 * the egress MTU it was built with (F-262) and the source MAC baked into
 * INSERT_L2_HDR, so it would keep forwarding oversized frames or frames from
 * the old MAC. Remove every routed record whose ingress, egress or next-hop
 * device is the changed device or its real (lower) device; the kernel flow
 * then forwards in software and flow_offload_refresh() reoffloads it with
 * the new values. Bridge records carry neither and are left alone.
 */
static bool fdo_devchg_sw_match(const struct flow_offload *flow, void *data);
static bool fdo_fdbchg_sw_match(const struct flow_offload *flow, void *data);
static bool fdo_fibchg_sw_match(const struct flow_offload *flow, void *data);

#define FDO_DEVCHG_MAX		16
#define FDO_RETIRE_RETRY_MS	100
static atomic_t fdo_retire_incomplete = ATOMIC_INIT(0);
static DEFINE_SPINLOCK(fdo_devchg_lock);
static int fdo_devchg_ifx[FDO_DEVCHG_MAX];
static unsigned int fdo_devchg_n;
static bool fdo_devchg_all;
static bool fdo_devchg_live;
static u64 fdo_devchg_g3_epoch;
/* Snapshot the collector reads; only the (non-reentrant) work item writes it. */
static int fdo_devchg_snap[FDO_DEVCHG_MAX];
static unsigned int fdo_devchg_snap_n;
static bool fdo_devchg_snap_all;
static u64 fdo_devchg_snap_g3_epoch;

static bool fdo_devchg_hit(u32 ifindex)
{
	unsigned int i;

	if (!ifindex)
		return false;
	for (i = 0; i < fdo_devchg_snap_n; i++)
		if ((u32)fdo_devchg_snap[i] == ifindex)
			return true;
	return false;
}

static int fdo_devchg_collect(struct fdo_flow *f, void *arg)
{
	u8 i;

	if (!f->key.l4_proto)
		return 0;
	if (!fdo_devchg_snap_all && !fdo_devchg_hit(f->oif) &&
	    !fdo_devchg_hit(f->key.oif_phys_ifindex) &&
	    !fdo_devchg_hit(f->key.iif) &&
	    !fdo_devchg_hit(f->key.phys_iif) &&
	    !fdo_devchg_hit(f->key.logical_iif) &&
	    !fdo_devchg_hit(f->key.nh_ifindex) &&
	    !fdo_devchg_hit(f->key.br_iif) &&
	    !fdo_devchg_hit(f->key.tnl_ifindex) &&
	    !fdo_devchg_hit(f->key.br_oif)) {
		bool peer_hit = false;

		for (i = 0; i < f->key.n_bond_peers && i < FDO_MAX_BOND_PEERS; i++) {
			if (fdo_devchg_hit(f->key.bond_peer_iifs[i])) {
				peer_hit = true;
				break;
			}
		}
		if (!peer_hit)
			return 0;
	}
	return fdo_collect_flush_victim(f, arg);
}

static void fdo_devchg_queue_locked(int ifindex)
{
	unsigned int i;

	for (i = 0; i < fdo_devchg_n; i++)
		if (fdo_devchg_ifx[i] == ifindex)
			return;
	if (fdo_devchg_n < FDO_DEVCHG_MAX)
		fdo_devchg_ifx[fdo_devchg_n++] = ifindex;
	else
		fdo_devchg_all = true;
}

static void fdo_devchg_flush_fn(struct work_struct *w);
static DECLARE_DELAYED_WORK(fdo_devchg_flush_work, fdo_devchg_flush_fn);

static void fdo_devchg_flush_fn(struct work_struct *w)
{
	int rc, walk_rc = 0;

	spin_lock_bh(&fdo_devchg_lock);
	memcpy(fdo_devchg_snap, fdo_devchg_ifx, sizeof(fdo_devchg_snap));
	fdo_devchg_snap_n = fdo_devchg_n;
	fdo_devchg_snap_all = fdo_devchg_all;
	fdo_devchg_snap_g3_epoch = fdo_devchg_g3_epoch;
	fdo_devchg_n = 0;
	fdo_devchg_all = false;
	spin_unlock_bh(&fdo_devchg_lock);
	if (!fdo_devchg_snap_n && !fdo_devchg_snap_all)
		return;
	(void)nf_flow_table_revoke_match(&init_net, fdo_devchg_sw_match, NULL,
					 false, NULL);
	rc = __fdo_flow_flush_matching_status(fdo_devchg_collect,
					      "device MTU/MAC change",
					      false, NULL, &walk_rc);
	if (walk_rc == -ENOMEM) {
		unsigned int i;

		spin_lock_bh(&fdo_devchg_lock);
		if (fdo_devchg_snap_all)
			fdo_devchg_all = true;
		else
			for (i = 0; i < fdo_devchg_snap_n; i++)
				fdo_devchg_queue_locked(fdo_devchg_snap[i]);
		if (fdo_devchg_live)
			queue_delayed_work(fdo_walk_wq, &fdo_devchg_flush_work,
					   msecs_to_jiffies(FDO_RETIRE_RETRY_MS));
		spin_unlock_bh(&fdo_devchg_lock);
	} else if (rc) {
		atomic_inc(&fdo_retire_incomplete);
		fdo_policy_note_unresolved(1, rc == -ESTALE);
		pr_err_ratelimited("fdo: flow_offload: device MTU/MAC change retirement incomplete rc=%d; stale hardware record(s) may remain\n",
				   rc);
	} else {
		fdo_policy_mark_g3_settled(FDO_G3_DEV, fdo_devchg_snap_g3_epoch);
	}
}

static void fdo_devchg_queue(int ifindex)
{
	spin_lock_bh(&fdo_devchg_lock);
	if (!fdo_devchg_live) {
		spin_unlock_bh(&fdo_devchg_lock);
		return;
	}
	fdo_devchg_queue_locked(ifindex);
	fdo_devchg_g3_epoch = fdo_policy_mark_g3_dirty(FDO_G3_DEV);
	queue_delayed_work(fdo_walk_wq, &fdo_devchg_flush_work, 0);
	spin_unlock_bh(&fdo_devchg_lock);
}

/*
 * G5a bridge egress (2026-10-30): a routed flow into a bridge (routed port ->
 * br0 -> member) carries the member port and the destination MAC that the
 * kernel took from the bridge FDB when it built the flow. The bridge moves or
 * ages that MAC without telling the flow, so the silicon would keep sending to
 * the old member. Retire every routed record whose next-hop MAC is the changed
 * FDB entry, except when the entry was (re)learned on the port the record
 * already uses.
 */
#define FDO_FDBCHG_MAX		256
struct fdo_fdbchg {
	u8 addr[ETH_ALEN];
	int ifindex;		/* port now holding the MAC, 0 = deleted */
};
static DEFINE_SPINLOCK(fdo_fdbchg_lock);
static struct fdo_fdbchg fdo_fdbchg_q[FDO_FDBCHG_MAX];
static unsigned int fdo_fdbchg_n;
static bool fdo_fdbchg_all;
static u64 fdo_fdbchg_g3_epoch;
static struct fdo_fdbchg fdo_fdbchg_snap[FDO_FDBCHG_MAX];
static unsigned int fdo_fdbchg_snap_n;
static bool fdo_fdbchg_snap_all;
static u64 fdo_fdbchg_snap_g3_epoch;
static bool fdo_fdb_live;

static int fdo_fdbchg_collect(struct fdo_flow *f, void *arg)
{
	unsigned int i;
	bool hit = false;

	if (!f->key.l4_proto)
		return 0;
	for (i = 0; !hit && i < fdo_fdbchg_snap_n; i++) {
		const struct fdo_fdbchg *c = &fdo_fdbchg_snap[i];

		hit = ether_addr_equal(c->addr, f->key.next_hop_mac) &&
		      (!c->ifindex || (u32)c->ifindex != f->oif);
	}
	if (!hit && fdo_fdbchg_snap_all)
		hit = !is_zero_ether_addr(f->key.next_hop_mac);
	if (!hit)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static void fdo_fdbchg_requeue_locked(const struct fdo_fdbchg *c)
{
	unsigned int i;

	for (i = 0; i < fdo_fdbchg_n; i++) {
		if (ether_addr_equal(fdo_fdbchg_q[i].addr, c->addr)) {
			if (fdo_fdbchg_q[i].ifindex != c->ifindex)
				fdo_fdbchg_q[i].ifindex = 0;
			return;
		}
	}
	if (fdo_fdbchg_n < FDO_FDBCHG_MAX)
		fdo_fdbchg_q[fdo_fdbchg_n++] = *c;
	else
		fdo_fdbchg_all = true;
}

static void fdo_fdbchg_flush_fn(struct work_struct *w);
static DECLARE_DELAYED_WORK(fdo_fdbchg_flush_work, fdo_fdbchg_flush_fn);

static void fdo_fdbchg_flush_fn(struct work_struct *w)
{
	int rc, walk_rc = 0;

	spin_lock_bh(&fdo_fdbchg_lock);
	memcpy(fdo_fdbchg_snap, fdo_fdbchg_q,
	       fdo_fdbchg_n * sizeof(*fdo_fdbchg_q));
	fdo_fdbchg_snap_n = fdo_fdbchg_n;
	fdo_fdbchg_snap_all = fdo_fdbchg_all;
	fdo_fdbchg_snap_g3_epoch = fdo_fdbchg_g3_epoch;
	fdo_fdbchg_n = 0;
	fdo_fdbchg_all = false;
	spin_unlock_bh(&fdo_fdbchg_lock);
	if (!fdo_fdbchg_snap_n && !fdo_fdbchg_snap_all)
		return;
	(void)nf_flow_table_revoke_match(&init_net, fdo_fdbchg_sw_match, NULL,
					 false, NULL);
	rc = __fdo_flow_flush_matching_status(fdo_fdbchg_collect,
					      "bridge FDB change",
					      false, NULL, &walk_rc);
	if (walk_rc == -ENOMEM) {
		unsigned int i;

		spin_lock_bh(&fdo_fdbchg_lock);
		if (fdo_fdbchg_snap_all)
			fdo_fdbchg_all = true;
		else
			for (i = 0; i < fdo_fdbchg_snap_n; i++)
				fdo_fdbchg_requeue_locked(&fdo_fdbchg_snap[i]);
		if (fdo_fdb_live)
			queue_delayed_work(fdo_walk_wq, &fdo_fdbchg_flush_work,
					   msecs_to_jiffies(FDO_RETIRE_RETRY_MS));
		spin_unlock_bh(&fdo_fdbchg_lock);
	} else if (rc) {
		atomic_inc(&fdo_retire_incomplete);
		fdo_policy_note_unresolved(1, rc == -ESTALE);
		pr_err_ratelimited("fdo: flow_offload: bridge FDB change retirement incomplete rc=%d; stale hardware record(s) may remain\n",
				   rc);
	} else {
		fdo_policy_mark_g3_settled(FDO_G3_FDB, fdo_fdbchg_snap_g3_epoch);
	}
}

/* Bridge FDB add/move/delete of @addr; @ifindex is the port now holding it,
 * 0 when deleted. Called from the switchdev atomic notifier: never sleeps. */
void fdo_flow_fdb_change(const u8 *addr, int ifindex)
{
	unsigned int i;

	if (!fdo_flow_default_table())
		return;
	spin_lock_bh(&fdo_fdbchg_lock);
	/* Checked under the lock so exit's clear-then-cancel cannot race a
	 * schedule_work() that already passed the check. */
	if (!fdo_fdb_live) {
		spin_unlock_bh(&fdo_fdbchg_lock);
		return;
	}
	for (i = 0; i < fdo_fdbchg_n; i++)
		if (ether_addr_equal(fdo_fdbchg_q[i].addr, addr))
			break;
	if (i < fdo_fdbchg_n) {
		fdo_fdbchg_q[i].ifindex = ifindex;
	} else if (fdo_fdbchg_n < FDO_FDBCHG_MAX) {
		ether_addr_copy(fdo_fdbchg_q[fdo_fdbchg_n].addr, addr);
		fdo_fdbchg_q[fdo_fdbchg_n++].ifindex = ifindex;
	} else {
		fdo_fdbchg_all = true;
	}
	fdo_fdbchg_g3_epoch = fdo_policy_mark_g3_dirty(FDO_G3_FDB);
	queue_delayed_work(fdo_walk_wq, &fdo_fdbchg_flush_work, 0);
	spin_unlock_bh(&fdo_fdbchg_lock);
}

/*
 * G3 route retirement (2026-10-29): the kernel checks a flow's cached dst
 * only on the software fast path (nf_flow_dst_check() in nf_flow_table_ip.c);
 * a hardware flow sends no packet there, so a route change never retires it
 * and the silicon keeps forwarding to the old next hop until the flow ages
 * out. Like the vendor's route watch, retire every routed record whose
 * destination (or DNAT destination) falls inside a changed prefix. A rule
 * change can redirect anything, so it retires every routed record. Events
 * are coalesced for FDO_FIBCHG_DELAY_MS so a routing-protocol burst costs one
 * flush pass, and the registration-time route dump is ignored.
 */
#define FDO_FIBCHG_MAX		256
#define FDO_FIBCHG_DELAY_MS	10
struct fdo_fibchg_pfx {
	u8 l3_proto;
	u8 plen;
	u8 addr[16];
};
static DEFINE_SPINLOCK(fdo_fibchg_lock);
static struct fdo_fibchg_pfx fdo_fibchg_q[FDO_FIBCHG_MAX];
static unsigned int fdo_fibchg_n;
static bool fdo_fibchg_all;
static u64 fdo_fibchg_g3_epoch;
static struct fdo_fibchg_pfx fdo_fibchg_snap[FDO_FIBCHG_MAX];
static unsigned int fdo_fibchg_snap_n;
static bool fdo_fibchg_snap_all;
static u64 fdo_fibchg_snap_g3_epoch;
static bool fdo_fib_nb_ok;
static bool fdo_fib_live;

static bool fdo_fibchg_pfx_match(const struct fdo_fibchg_pfx *p, u8 l3,
				 const u8 *addr)
{
	unsigned int bytes = p->plen / 8, bits = p->plen % 8;

	if (p->l3_proto != l3)
		return false;
	if (memcmp(p->addr, addr, bytes))
		return false;
	if (bits) {
		u8 mask = (u8)(0xff << (8 - bits));

		if ((p->addr[bytes] ^ addr[bytes]) & mask)
			return false;
	}
	return true;
}

static int fdo_fibchg_collect(struct fdo_flow *f, void *arg)
{
	unsigned int i;
	bool hit = fdo_fibchg_snap_all;

	if (!f->key.l4_proto)
		return 0;
	for (i = 0; !hit && i < fdo_fibchg_snap_n; i++) {
		const struct fdo_fibchg_pfx *p = &fdo_fibchg_snap[i];

		hit = fdo_fibchg_pfx_match(p, f->key.l3_proto, f->key.dst_ip) ||
		      ((f->key.nat_flags & FDO_NATF_DNAT) &&
		       fdo_fibchg_pfx_match(p, f->key.l3_proto,
					    f->key.nat_dst_ip)) ||
		      /* W3-3: the route to the outer destination moved. */
		      (f->key.tnl_type &&
		       fdo_fibchg_pfx_match(p, f->key.tnl_outer_l3,
					    f->key.tnl_remote));
	}
	if (!hit)
		return 0;
	return fdo_collect_flush_victim(f, arg);
}

static void fdo_fibchg_queue_pfx_locked(const struct fdo_fibchg_pfx *p)
{
	unsigned int i;

	if (fdo_fibchg_all)
		return;
	for (i = 0; i < fdo_fibchg_n; i++)
		if (!memcmp(&fdo_fibchg_q[i], p, sizeof(*p)))
			return;
	if (fdo_fibchg_n < FDO_FIBCHG_MAX)
		fdo_fibchg_q[fdo_fibchg_n++] = *p;
	else
		fdo_fibchg_all = true;
}

static void fdo_fibchg_flush_fn(struct work_struct *w);
static DECLARE_DELAYED_WORK(fdo_fibchg_flush_work, fdo_fibchg_flush_fn);

static void fdo_fibchg_flush_fn(struct work_struct *w)
{
	int rc, walk_rc = 0;

	spin_lock_bh(&fdo_fibchg_lock);
	memcpy(fdo_fibchg_snap, fdo_fibchg_q,
	       fdo_fibchg_n * sizeof(*fdo_fibchg_q));
	fdo_fibchg_snap_n = fdo_fibchg_n;
	fdo_fibchg_snap_all = fdo_fibchg_all;
	fdo_fibchg_snap_g3_epoch = fdo_fibchg_g3_epoch;
	fdo_fibchg_n = 0;
	fdo_fibchg_all = false;
	spin_unlock_bh(&fdo_fibchg_lock);
	if (!fdo_fibchg_snap_n && !fdo_fibchg_snap_all)
		return;
	(void)nf_flow_table_revoke_match(&init_net, fdo_fibchg_sw_match, NULL,
					 false, NULL);
	rc = __fdo_flow_flush_matching_status(fdo_fibchg_collect,
					      "route change",
					      false, NULL, &walk_rc);
	if (walk_rc == -ENOMEM) {
		unsigned int i;

		spin_lock_bh(&fdo_fibchg_lock);
		if (fdo_fibchg_snap_all)
			fdo_fibchg_all = true;
		else
			for (i = 0; i < fdo_fibchg_snap_n; i++)
				fdo_fibchg_queue_pfx_locked(&fdo_fibchg_snap[i]);
		if (READ_ONCE(fdo_fib_live))
			queue_delayed_work(fdo_walk_wq, &fdo_fibchg_flush_work,
					   msecs_to_jiffies(FDO_RETIRE_RETRY_MS));
		spin_unlock_bh(&fdo_fibchg_lock);
	} else if (rc) {
		atomic_inc(&fdo_retire_incomplete);
		fdo_policy_note_unresolved(1, rc == -ESTALE);
		pr_err_ratelimited("fdo: flow_offload: route change retirement incomplete rc=%d; stale hardware record(s) may remain\n",
				   rc);
	} else {
		fdo_policy_mark_g3_settled(FDO_G3_FIB, fdo_fibchg_snap_g3_epoch);
	}
}

static void fdo_fibchg_queue(u8 l3, const void *addr, unsigned int alen,
			     unsigned int plen, bool all)
{
	struct fdo_fibchg_pfx p = { .l3_proto = l3 };

	if (!all) {
		p.plen = min_t(unsigned int, plen, alen * 8);
		memcpy(p.addr, addr, alen);
	}
	spin_lock_bh(&fdo_fibchg_lock);
	if (!READ_ONCE(fdo_fib_live)) {
		spin_unlock_bh(&fdo_fibchg_lock);
		return;
	}
	if (all)
		fdo_fibchg_all = true;
	else
		fdo_fibchg_queue_pfx_locked(&p);
	fdo_fibchg_g3_epoch = fdo_policy_mark_g3_dirty(FDO_G3_FIB);
	queue_delayed_work(fdo_walk_wq, &fdo_fibchg_flush_work,
			   msecs_to_jiffies(FDO_FIBCHG_DELAY_MS));
	spin_unlock_bh(&fdo_fibchg_lock);
}

/* IPv4 calls this under RTNL, IPv6 under the table spinlock: never sleep. */
static int fdo_fib_event(struct notifier_block *nb, unsigned long event,
			 void *ptr)
{
	struct fib_notifier_info *info = ptr;

	if (!READ_ONCE(fdo_fib_live) || !fdo_flow_default_table())
		return NOTIFY_DONE;

	switch (event) {
	case FIB_EVENT_ENTRY_REPLACE:
	case FIB_EVENT_ENTRY_APPEND:
	case FIB_EVENT_ENTRY_ADD:
	case FIB_EVENT_ENTRY_DEL:
		if (info->family == AF_INET) {
			struct fib_entry_notifier_info *fen =
				container_of(info, struct fib_entry_notifier_info,
					     info);
			__be32 dst = htonl(fen->dst);

			fdo_fibchg_queue(FDO_FLOW_L3_IPV4, &dst, sizeof(dst),
					 fen->dst_len, false);
		} else if (info->family == AF_INET6) {
			struct fib6_entry_notifier_info *fen6 =
				container_of(info, struct fib6_entry_notifier_info,
					     info);

			if (fen6->rt)
				fdo_fibchg_queue(FDO_FLOW_L3_IPV6,
						 &fen6->rt->fib6_dst.addr,
						 sizeof(struct in6_addr),
						 fen6->rt->fib6_dst.plen, false);
		}
		break;
	case FIB_EVENT_RULE_ADD:
	case FIB_EVENT_RULE_DEL:
		fdo_fibchg_queue(0, NULL, 0, 0, true);
		break;
	default:
		break;
	}
	return NOTIFY_DONE;
}

static struct notifier_block fdo_fib_nb = {
	.notifier_call = fdo_fib_event,
};

static void fdo_devchg_queue_bridge_lowers(struct net_device *br)
{
	struct net_device *lower;
	struct list_head *iter;

	fdo_devchg_queue(br->ifindex);
	netdev_for_each_lower_dev(br, lower, iter)
		fdo_devchg_queue(lower->ifindex);
}

static void fdo_devchg_queue_bond_family(struct net_device *dev)
{
	struct net_device *bond = NULL, *lower;
	struct list_head *iter;

	if (netif_is_bond_master(dev))
		bond = dev;
	else if (netif_is_bond_slave(dev))
		bond = netdev_master_upper_dev_get(dev);

	fdo_devchg_queue(dev->ifindex);
	if (!bond)
		return;
	fdo_devchg_queue(bond->ifindex);
	netdev_for_each_lower_dev(bond, lower, iter)
		fdo_devchg_queue(lower->ifindex);
}

static int fdo_pppoe_netdev_event(struct notifier_block *nb,
				  unsigned long event, void *ptr)
{
	struct net_device *dev = netdev_notifier_info_to_dev(ptr);

	if (!dev || !net_eq(dev_net(dev), &init_net))
		return NOTIFY_DONE;

	if (event == NETDEV_REGISTER)
		fdo_port_stats_zero(dev->ifindex);

	if (dev->type == ARPHRD_PPP &&
	    (event == NETDEV_DOWN || event == NETDEV_UNREGISTER ||
	     event == NETDEV_CHANGEMTU))
		fdo_flow_pppoe_flush();
	/* W3-3: ip tunnel change (NETDEV_CHANGE) rewrites the outer header a
	 * 0x44 record carries; an MTU change can break the MTU rule. */
	if ((dev->type == ARPHRD_SIT || dev->type == ARPHRD_TUNNEL6) &&
	    (event == NETDEV_DOWN || event == NETDEV_UNREGISTER ||
	     event == NETDEV_CHANGE || event == NETDEV_CHANGEMTU) &&
	    fdo_flow_default_table())
		fdo_devchg_queue(dev->ifindex);
	if (event == NETDEV_CHANGEUPPER && fdo_flow_default_table()) {
		struct netdev_notifier_changeupper_info *cu = ptr;
		struct net_device *lower = is_vlan_dev(dev) ?
					   vlan_dev_real_dev(dev) : dev;

		fdo_devchg_queue(dev->ifindex);
		if (lower != dev)
			fdo_devchg_queue(lower->ifindex);
		if (netif_is_bond_master(lower))
			fdo_devchg_queue_bond_family(lower);
		else if (netif_is_bridge_master(lower))
			fdo_devchg_queue_bridge_lowers(lower);
		if (cu->upper_dev && netif_is_bond_master(cu->upper_dev)) {
			fdo_devchg_queue_bond_family(cu->upper_dev);
		} else if (cu->upper_dev &&
			   netif_is_bridge_master(cu->upper_dev)) {
			fdo_devchg_queue_bridge_lowers(cu->upper_dev);
		} else if (cu->upper_dev) {
			fdo_devchg_queue(cu->upper_dev->ifindex);
		}
	}
	if ((event == NETDEV_CHANGELOWERSTATE ||
	     event == NETDEV_BONDING_FAILOVER) &&
	    fdo_flow_default_table()) {
		if (netif_is_bond_master(dev) || netif_is_bond_slave(dev))
			fdo_devchg_queue_bond_family(dev);
	}
	if ((event == NETDEV_CHANGEMTU || event == NETDEV_CHANGEADDR) &&
	    fdo_flow_default_table()) {
		fdo_devchg_queue(dev->ifindex);
		if (is_vlan_dev(dev)) {
			struct net_device *real = vlan_dev_real_dev(dev);

			if (netif_is_bridge_master(real))
				fdo_devchg_queue_bridge_lowers(real);
			else if (netif_is_bond_master(real))
				fdo_devchg_queue_bond_family(real);
			else
				fdo_devchg_queue(real->ifindex);
		} else if (netif_is_bridge_master(dev)) {
			/* G5b: IRB flows anchor key.iif/oif on bridge member
			 * ports, so a bridge MAC/MTU change must retire flows
			 * on all lower devices too. */
			fdo_devchg_queue_bridge_lowers(dev);
		} else if (netif_is_bond_master(dev) ||
			   netif_is_bond_slave(dev)) {
			fdo_devchg_queue_bond_family(dev);
		}
	}
	/*
	 * T1 / G5b: a VLAN vif (including bridge VLAN SVI br0.<vid> or
	 * bond0.<vid>), bridge master, or bond master/slave going down or away.
	 * nf_flow_table_cleanup() matches the flow's iifidx (the physical lower
	 * device), so retire IRB/VLAN/bond records anchored on lowers too.
	 */
	if ((event == NETDEV_DOWN || event == NETDEV_UNREGISTER) &&
	    fdo_flow_default_table()) {
		if (is_vlan_dev(dev)) {
			struct net_device *real = vlan_dev_real_dev(dev);

			fdo_devchg_queue(dev->ifindex);
			if (netif_is_bridge_master(real))
				fdo_devchg_queue_bridge_lowers(real);
			else if (netif_is_bond_master(real))
				fdo_devchg_queue_bond_family(real);
		} else if (netif_is_bridge_master(dev)) {
			fdo_devchg_queue_bridge_lowers(dev);
		} else if (netif_is_bond_master(dev) ||
			   netif_is_bond_slave(dev)) {
			fdo_devchg_queue_bond_family(dev);
		}
	}
	return NOTIFY_DONE;
}

static struct notifier_block fdo_pppoe_netdev_nb = {
	.notifier_call = fdo_pppoe_netdev_event,
};
static bool fdo_pppoe_nb_ok;

/*
 * F-291 flowtable add contract: a cookie whose previous owner never settled
 * its hardware withdrawal (tombstoned or superseded but still in the table)
 * may still be matched by a live FE record. Report it as hardware-owned
 * (-EINPROGRESS) so nf_flow_table keeps the flow marked offloaded and
 * eventually sends the DESTROY that settles the old owner, instead of
 * treating it as software and freeing the flow under a live record.
 */
static int fdo_flow_retained_owner(struct fdo_flow_table *t,
				   struct flow_cls_offload *f)
{
	struct fdo_flow *existing;
	u64 existing_gen = 0;

	rcu_read_lock();
	existing = fdo_flow_lookup(t, (u64)f->cookie);
	if (existing)
		existing_gen = existing->generation;
	rcu_read_unlock();
	if (!existing ||
	    fdo_flow_gen_is_current(t, (u64)f->cookie, existing_gen))
		return 0;
	pr_warn_ratelimited("fdo: flow_offload: REPLACE cookie=0x%lx has an unsettled owner; hardware ownership retained\n",
			    f->cookie);
	return -EINPROGRESS;
}

static bool fdo_flow_ingress_eligible_rcu(struct net_device *dev)
{
	while (dev) {
		struct net_device *upper;

		if (!net_eq(dev_net(dev), &init_net) ||
		    netif_is_l3_master(dev) || netif_is_l3_slave(dev))
			return false;

		upper = netdev_master_upper_dev_get_rcu(dev);
		if (upper &&
		    ((netif_is_bridge_port(dev) && netif_is_bridge_master(upper)) ||
		     (netif_is_bond_slave(dev) && netif_is_bond_master(upper)))) {
			dev = upper;
			continue;
		}
		if (upper || rcu_access_pointer(dev->rx_handler))
			return false;
		if (!is_vlan_dev(dev))
			return true;
		/* vlan_dev_real_dev() would skip any intermediate VLAN. */
		dev = vlan_dev_priv(dev)->real_dev;
	}
	return false;
}

static bool fdo_flow_ingress_eligible(struct net_device *dev)
{
	bool eligible;

	rcu_read_lock();
	eligible = fdo_flow_ingress_eligible_rcu(dev);
	rcu_read_unlock();
	return eligible;
}

/*
 * The FE key carries only the outer TCI, so a frame tagged 100+10 matches the
 * record of a flow tagged 100 alone. When a second tag is terminated above the
 * ingress VLAN (or above its bridge or bond), keep the VLAN's own flows in
 * software so stacked frames always reach their interface. Linking such an
 * upper raises NETDEV_CHANGEUPPER, which retires the records already installed.
 */
static bool fdo_vlan_ingress_stacked_rcu(struct net_device *vlan)
{
	struct net_device *dev, *upper;
	struct list_head *iter;

	for (dev = vlan; dev; dev = netdev_master_upper_dev_get_rcu(dev))
		netdev_for_each_upper_dev_rcu(dev, upper, iter)
			if (is_vlan_dev(upper))
				return true;
	return false;
}

/*
 * The tuple can name a physical port even for a routed VLAN: find the VLAN
 * device behind @vid on @dev or a master and check it. A bridge PVID has no
 * device of its own (the VID belongs to the bridge itself), so check what is
 * stacked on the bridge instead.
 */
static bool fdo_flow_ingress_vid_ok_rcu(struct net_device *dev, u16 vid)
{
	struct net_device *vlan;
	struct bridge_vlan_info vinfo;
	u16 pvid = 0;

	if (!vid)
		return true;
	if (is_vlan_dev(dev))
		dev = vlan_dev_real_dev(dev);
	for (; dev; dev = netdev_master_upper_dev_get_rcu(dev)) {
		vlan = __vlan_find_dev_deep_rcu(dev, htons(ETH_P_8021Q), vid);
		if (!vlan)
			vlan = __vlan_find_dev_deep_rcu(dev,
							htons(ETH_P_8021AD),
							vid);
		if (vlan) {
			if (!fdo_flow_ingress_eligible_rcu(vlan) ||
			    fdo_vlan_ingress_stacked_rcu(vlan))
				return false;
		} else if (netif_is_bridge_master(dev) &&
			   ((!br_vlan_get_pvid_rcu(dev, &pvid) && pvid == vid) ||
			    (!br_vlan_get_info_rcu(dev, vid, &vinfo) &&
			     (vinfo.flags & BRIDGE_VLAN_INFO_UNTAGGED))) &&
			   fdo_vlan_ingress_stacked_rcu(dev)) {
			return false;
		}
	}
	return true;
}

static bool fdo_flow_resolved_ingress_eligible(const struct fdo_flow_key *key,
					     u32 meta_iif, u16 vid)
{
	struct net_device *dev;
	bool eligible = false;

	rcu_read_lock();
	if (meta_iif && meta_iif != key->iif &&
	    !fdo_flow_ingress_eligible_rcu(dev_get_by_index_rcu(&init_net, meta_iif)))
		goto out;
	if (key->logical_iif &&
	    !fdo_flow_ingress_eligible_rcu(dev_get_by_index_rcu(&init_net, key->logical_iif)))
		goto out;
	dev = dev_get_by_index_rcu(&init_net, key->iif);
	if (!fdo_flow_ingress_eligible_rcu(dev))
		goto out;

	/* The owner heuristic can give the hardware key another VID than the
	 * flow tuple has: check both.
	 */
	eligible = fdo_flow_ingress_vid_ok_rcu(dev, vid) &&
		   fdo_flow_ingress_vid_ok_rcu(dev, key->vlan_ingress_vid);
out:
	rcu_read_unlock();
	return eligible;
}

/* W3-3: with D1 the rule's REDIRECT names the underlay port and the tuple's
 * NEIGH output device is the sit/ip6tnl netdev. */
static struct net_device *fdo_tnl_cookie_dev_rcu(unsigned long cookie)
{
	const struct flow_offload_tuple *t;

	if (!cookie || !virt_addr_valid((void *)cookie))
		return NULL;
	t = (const struct flow_offload_tuple *)cookie;
	if (t->xmit_type != FLOW_OFFLOAD_XMIT_NEIGH)
		return NULL;
	return dev_get_by_index_rcu(&init_net, t->ifidx);
}

/*
 * Underlay next hop for the outer destination. The route must leave by the
 * rule's REDIRECT port and its neighbour, when cached, must be the MAC the
 * rule's ETH mangle wrote. The replace path then resolves and follows that
 * neighbour like any routed next hop. Caller holds rcu_read_lock().
 */
static bool fdo_tnl_underlay_nh(const struct fdo_tnl_params *p,
				struct net_device *egress_dev,
				struct fdo_tnl_path *path)
{
	struct net *net = dev_net(egress_dev);
	struct neighbour *n;
	bool ok = false;

	memset(path->nh, 0, sizeof(path->nh));
	if (p->mode == FDO_TNL_6IN4) {
		struct flowi4 fl4 = {
			.daddr = p->dst.v4,
			.saddr = p->src.v4,
			.flowi4_proto = IPPROTO_IPV6,
			.flowi4_oif = p->link,
		};
		struct rtable *rt = ip_route_output_key(net, &fl4);
		__be32 nh;

		if (IS_ERR(rt))
			return false;
		nh = rt_nexthop(rt, p->dst.v4);
		if (rt->dst.dev == egress_dev && rt->rt_type == RTN_UNICAST) {
			memcpy(path->nh, &nh, sizeof(nh));
			path->nh_v6 = false;
			n = neigh_lookup(fdo_arp_table(egress_dev), &nh, egress_dev);
			ok = true;
		} else {
			n = NULL;
		}
		ip_rt_put(rt);
	} else {
		struct flowi6 fl6 = {
			.daddr = p->dst.v6,
			.saddr = p->src.v6,
			.flowi6_proto = IPPROTO_IPIP,
			.flowi6_oif = p->link,
		};
		struct dst_entry *dst = ip6_route_output(net, NULL, &fl6);
		const struct in6_addr *nh;

		if (dst->error) {
			dst_release(dst);
			return false;
		}
		nh = rt6_nexthop(dst_rt6_info(dst), &fl6.daddr);
		if (dst->dev == egress_dev) {
			memcpy(path->nh, nh, sizeof(*nh));
			path->nh_v6 = true;
			n = neigh_lookup(fdo_nd_table(egress_dev), nh, egress_dev);
			ok = true;
		} else {
			n = NULL;
		}
		dst_release(dst);
	}
	if (n) {
		if ((READ_ONCE(n->nud_state) & NUD_VALID) &&
		    !ether_addr_equal(n->ha, path->eth.hdr))
			ok = false;
		neigh_release(n);
	}
	return ok;
}

/*
 * W3-3 (tunnel_offload=1 only): classify a flow that enters through or
 * leaves by a sit (6in4) or ip6tnl (4in6) netdev. Returns 0 for a
 * non-tunnel flow, 1 for an approved encap flow (key->tnl_* filled, the
 * underlay next hop in @path), and -EOPNOTSUPP for every other tunnel
 * flow, which stays in software. Decap always stays in software: the
 * 0x19 record needs the RFC 6040 ECN/TTL punt (soft parser) first.
 */
static int fdo_tnl_replace_gate(struct fdo_flow_key *key,
				struct net_device *egress_dev,
				unsigned long cookie,
				struct fdo_tnl_path *path)
{
	struct fdo_tnl_params in_p, out_p, *p;
	struct net_device *idev, *tdev = NULL, *link;
	enum fdo_tnl_verdict v;
	bool in_tnl, out_tnl, decap;
	int hdr_len = 0;

	rcu_read_lock();
	idev = dev_get_by_index_rcu(&init_net, key->iif);
	in_tnl = fdo_tnl_dev_params(idev, &in_p);
	if (path->p.mode)
		tdev = fdo_tnl_cookie_dev_rcu(cookie);
	if (!tdev)
		tdev = egress_dev;
	out_tnl = fdo_tnl_dev_params(tdev, &out_p);
	if (!in_tnl && !out_tnl) {
		if (!path->p.mode && key->l4_proto != IPPROTO_IPV6 &&
		    key->l4_proto != IPPROTO_IPIP) {
			rcu_read_unlock();
			return 0;
		}
		/* A TUNNEL_ENCAP for some other device (lwtunnel), or the
		 * outer packets of a tunnel this router only forwards. */
		v = path->p.mode ? FDO_TNL_PATH_MISMATCH : FDO_TNL_TRANSIT;
		decap = false;
		goto out;
	}
	decap = in_tnl;
	p = decap ? &in_p : &out_p;
	if (decap)
		tdev = idev;
	link = p->link ? dev_get_by_index_rcu(dev_net(tdev), p->link) : NULL;

	if (in_tnl && out_tnl)
		v = FDO_TNL_NESTED;
	else
		v = fdo_tnl_check(p);
	/* 6in4 carries IPv6 inside; 4in6 carries IPv4 inside. */
	if (v == FDO_TNL_OK &&
	    ((p->mode == FDO_TNL_6IN4 && key->l3_proto != FDO_FLOW_L3_IPV6) ||
	     (p->mode == FDO_TNL_4IN6 && key->l3_proto != FDO_FLOW_L3_IPV4)))
		v = FDO_TNL_BAD_MODE;
	if (v == FDO_TNL_OK &&
	    (!fdo_flow_ingress_eligible_rcu(tdev) ||
	     (p->link && !fdo_flow_ingress_eligible_rcu(link))))
		v = FDO_TNL_HOLD_PATH;
	/* Decap must honour inbound policy; encap must not leak cleartext. */
	if (v == FDO_TNL_OK &&
	    !fdo_tnl_net_xfrm_allows(dev_net(tdev),
				     decap ? XFRM_POLICY_IN : XFRM_POLICY_OUT))
		v = FDO_TNL_HOLD_XFRM;
	if (v == FDO_TNL_OK && decap)
		v = FDO_TNL_DECAP_SOFTWARE;
	/* Without D1 the kernel hands over the tunnel netdev itself. */
	if (v == FDO_TNL_OK && !path->p.mode)
		v = FDO_TNL_NO_PATH;
	if (v == FDO_TNL_OK &&
	    (!fdo_tnl_eth_ok(&path->eth) ||
	     !fdo_tnl_params_match(p, &path->p) ||
	     !egress_dev || egress_dev == tdev ||
	     egress_dev->type != ARPHRD_ETHER || is_vlan_dev(egress_dev) ||
	     netif_is_bridge_port(egress_dev) || netif_is_bond_slave(egress_dev) ||
	     (p->link && p->link != egress_dev->ifindex)))
		v = FDO_TNL_PATH_MISMATCH;
	if (v == FDO_TNL_OK &&
	    (key->nat_flags || key->vlan_edit_flags || key->xfrm_id ||
	     key->in_xfrm_id || key->pppoe_sid || key->pppoe_push_sid))
		v = FDO_TNL_COMBO;
	if (v == FDO_TNL_OK) {
		hdr_len = p->mode == FDO_TNL_6IN4 ? FDO_TNL_V4_HDR_LEN :
						    FDO_TNL_V6_HDR_LEN;
		if (!fdo_tnl_mtu_ok(idev ? READ_ONCE(idev->mtu) : 0,
				    READ_ONCE(tdev->mtu),
				    READ_ONCE(egress_dev->mtu), hdr_len))
			v = FDO_TNL_MTU;
	}
	if (v == FDO_TNL_OK && !fdo_tnl_underlay_nh(p, egress_dev, path))
		v = FDO_TNL_PATH_MISMATCH;
#ifndef FMAN_PCD_FE_TNL_INSERT
	/* The kernel's fman_pcd lacks F-358: no 0x44 record can be built. */
	if (v == FDO_TNL_OK)
		v = FDO_TNL_NO_EMITTER;
#endif
	if (v == FDO_TNL_OK) {
		if (fdo_tnl_build_outer(p, key->tnl_hdr,
					sizeof(key->tnl_hdr)) != hdr_len)
			v = FDO_TNL_BAD_MODE;
		key->tnl_type = p->mode == FDO_TNL_4IN6 ? 1 : 2;
		key->tnl_hdr_len = hdr_len;
		key->tnl_ifindex = tdev->ifindex;
		key->tnl_outer_l3 = p->mode == FDO_TNL_4IN6 ?
				    FDO_FLOW_L3_IPV6 : FDO_FLOW_L3_IPV4;
		if (p->mode == FDO_TNL_4IN6)
			memcpy(key->tnl_remote, &p->dst.v6, 16);
		else
			memcpy(key->tnl_remote, &p->dst.v4, 4);
	}
out:
	rcu_read_unlock();

	fdo_tnl_count(v);
	if (v != FDO_TNL_OK) {
		key->tnl_type = 0;
		pr_info_ratelimited("fdo: flow_offload: REPLACE %s tunnel flow kept in software (%s) cookie=0x%lx\n",
				    decap ? "decap" : "encap",
				    fdo_tnl_verdict_name(v), cookie);
		return -EOPNOTSUPP;
	}
	return 1;
}

static int fdo_flow_offload_replace(struct net_device *ingress_dev,
				    struct flow_cls_offload *f)
{
	struct fdo_flow_table *t = fdo_flow_default_table();
	struct net_device *egress_dev = NULL;
	struct net_device *neigh_dev = NULL;
	struct fdo_flow_key key;
	__be32 dst_ip = 0;
	struct in6_addr dst_ip6 = {};   /* T-M6-1: v6 next-hop for neigh resolve */
	u8 direct_dst_mac[ETH_ALEN] = {};
	u8 direct_src_mac[ETH_ALEN] = {};
	u64 fe_token = 0;
	u64 family_policy_seq;
	u64 policy_epoch;
	u64 neigh_epoch = 0;
	u64 pppoe_session_epoch;
	bool direct_mac = false;
	bool is_v6, nh_v6;
	bool defer_nh;
	u8 nh_family;
	u32 hw_id = 0;
	u32 action_flags = 0;
	u32 oif = 0;
	u64 generation;
	u32 true_iif = 0;
	u32 meta_iif = 0;
	bool have_meta_iif = false;
	struct fdo_pppoe_info pppoe_info;
	struct fdo_tnl_path tnl_path;
	bool tnl_encap = false;
	int tnl_lower = 0;
	int pppoe;
	int rc;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	memset(&tnl_path, 0, sizeof(tnl_path));
	if (!t) {
		fdo_fallback_inc(FDO_FALLBACK_HW_ERROR);
		pr_info_ratelimited("fdo: flow_offload: REPLACE early-return (no default table) cookie=0x%lx\n",
				    f->cookie);
		return -EOPNOTSUPP;
	}

	if (!smp_load_acquire(&fdo_fib_nb_ok)) {
		fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
		return -EAGAIN;
	}

	rc = fdo_flow_retained_owner(t, f);
	if (rc) {
		fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
		return rc;
	}

	/* software until offload_delay_ms and the S6 volume; nf_flowtable retries */
	if (fdo_offload_too_young(f->cookie) || fdo_offload_too_small(f->cookie)) {
		fdo_fallback_inc(FDO_FALLBACK_ADMISSION_GATE);
		return -EAGAIN;
	}

	/* tc-flower cookies are opaque; flowtable tuple cookies carry conntrack. */
	if (virt_addr_valid((void *)f->cookie) &&
	    !fdo_flow_cookie_default_zone(f->cookie)) {
		fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
		pr_info_ratelimited("fdo: flow_offload: non-default or unreadable conntrack zone; SW fallback cookie=0x%lx\n",
				    f->cookie);
		return -EOPNOTSUPP;
	}
	if (!fdo_flow_ingress_eligible(ingress_dev)) {
		fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
		pr_info_ratelimited("fdo: flow_offload: ingress path has a VRF or receive handler; SW fallback dev=%s cookie=0x%lx\n",
				    ingress_dev ? netdev_name(ingress_dev) : "?",
				    f->cookie);
		return -EOPNOTSUPP;
	}

	rc = fdo_hw_flow_policy_snapshot(&family_policy_seq);
	if (rc) {
		fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
		return rc;
	}
	rc = fdo_policy_epoch_snapshot(&policy_epoch);
	if (rc) {
		fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
		return rc;
	}
	pppoe_session_epoch = fdo_pppoe_session_snapshot();
	pppoe = fdo_flow_cookie_pppoe(f->cookie, &pppoe_info);
	if (pppoe < 0 || (pppoe > 0 && !fdo_pppoe_nb_ok) ||
	    (pppoe > 0 && !fdo_pppoe_session_is_current(pppoe_session_epoch))) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		pr_info_ratelimited("fdo: flow_offload: REPLACE PPPoE flow not offloaded (T-M6-SP4 %s) - SW fallback cookie=0x%lx\n",
				    pppoe < 0 ? "unsupported" :
				    "session notifier unavailable or changed",
				    f->cookie);
		return -EOPNOTSUPP;
	}

	rc = fdo_parse_match(f, &key);
	if (rc) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_PROTO);
		pr_info_ratelimited("fdo: flow_offload: REPLACE early-return (parse_match=%d) cookie=0x%lx\n",
				    rc, f->cookie);
		return rc;
	}
	key.family_policy_seq = family_policy_seq;
	is_v6 = (key.l3_proto == FDO_FLOW_L3_IPV6);
	nh_v6 = is_v6;
	nh_family = key.l3_proto;
	rc = fdo_flow_cookie_xfrm(f->cookie, &key.xfrm_id, &key.in_xfrm_id,
				  &key.in_xfrm_tag, &key.xfrm_policy_epoch);
	if (rc) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		return rc;
	}
	if (key.xfrm_id) {
		nh_v6 = fdo_xfrm_out_is_v6(key.xfrm_id);
		nh_family = nh_v6 ? FDO_FLOW_L3_IPV6 : FDO_FLOW_L3_IPV4;
		key.nh_family = nh_v6 ? FDO_FLOW_NH_IPV6 : FDO_FLOW_NH_IPV4;
	}
	if (pppoe > 0) {
		key.pppoe_session = pppoe_info;
		key.pppoe_session_epoch = pppoe_session_epoch;
		if (!fdo_pppoe_path_current(&key)) {
			fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
			pr_info_ratelimited("fdo: flow_offload: PPPoE session path changed or is unavailable cookie=0x%lx\n",
					    f->cookie);
			return -EOPNOTSUPP;
		}
	}

	/*
	 * PR14z19 (2026-05-25): populate key.iif from the block_cb's
	 * ingress_dev BEFORE handing the key down to fdo_flow_insert()
	 * → fdo_hw_flow_insert().  The HW insert path resolves the
	 * ingress FMan port id via dev_get_by_index(&init_net, key.iif)
	 * and uses that to look up the per-port cc_v4_tcp / cc_v4_udp
	 * node where this 5-tuple's match must land.  Without this
	 * line key.iif stays 0, dev_get_by_index returns NULL, and
	 * every flow falls into the silent SW-fallback path (M2 gate
	 * 2026-05-24 measured 6.950 Gbps / 26.17 % CPU exactly because
	 * of this — every dmesg "hw_insert=-19 (SW-fallback)" entry
	 * was an -ENODEV from that lookup).
	 *
	 * The deferred-insert PR14y / poll-replay PR14z9 paths copy
	 * the key wholesale via `p->key = *key` in
	 * fdo_flow_pending_enqueue(), so setting iif here also
	 * propagates into the replay path automatically — no separate
	 * fix needed in fdo_flow_pending_poll_fn().
	 */
	if (ingress_dev) {
		fdo_pr_dbg("flow_offload: PR14z19 IIF override key.iif=%d (from ingress_dev=%s) cookie=0x%lx\n",
				    ingress_dev->ifindex, netdev_name(ingress_dev), f->cookie);
		key.iif = ingress_dev->ifindex;
	}

	/*
	 * MULTI-PORT INGRESS FIX (2026-08-21): ingress_dev is the block_cb's
	 * netdev, which for an nft flowtable spanning >2 interfaces is NOT
	 * reliably the true ingress — the same cookie is delivered to EVERY
	 * device's block_cb, and the PR14r dedup keeps whichever arrived first
	 * (eth3, alphabetically). That mis-attributed every non-eth3 ingress
	 * (e.g. an eth2->eth4 flow) to eth3, so fman_pcd_fe_flow_add() keyed
	 * the record into eth3's per-port ehash table (F-220) instead of the
	 * true ingress port's table -> the true ingress port's RX classifier
	 * looked up its own (empty) table -> permanent MISS -> software forward
	 * (board .185 2026-08-21: eth2 flow, ingress=eth3, pkt_count=0).
	 *
	 * The kernel already encodes the AUTHORITATIVE true ingress in the
	 * flow rule's FLOW_DISSECTOR_KEY_META.ingress_ifindex (populated from
	 * the conntrack tuple iifidx in nf_flow_table_offload.c), which every
	 * mainline offload driver (mlx5/mtk/ocelot/nfp/...) uses. Prefer it
	 * over the block_cb dev so the record lands in the correct per-port
	 * table for ANY of the five ports. eth3/eth4 flows are unaffected
	 * (meta ingress == ingress_dev there).
	 */
	{
		struct flow_rule *rule = flow_cls_offload_flow_rule(f);

		if (rule && flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_META)) {
			struct flow_match_meta mm;

			flow_rule_match_meta(rule, &mm);
			if (mm.key && mm.mask &&
			    (mm.key->ingress_ifindex & mm.mask->ingress_ifindex)) {
				if (key.iif != mm.key->ingress_ifindex)
					fdo_pr_dbg("flow_offload: META iif correction key.iif %d -> %u (block dev=%s) cookie=0x%lx\n",
							    key.iif,
							    mm.key->ingress_ifindex,
							    ingress_dev ? netdev_name(ingress_dev) : "?",
							    f->cookie);
				meta_iif = mm.key->ingress_ifindex;
				key.iif = meta_iif;
				/* T-M6-8: the authoritative true ingress for
				 * the egress-echo filter below. */
				true_iif = meta_iif;
				have_meta_iif = true;

				/*
				 * T-M6-8b: the kernel's conntrack-meta
				 * ingress_ifindex is reliable at the FMan-port
				 * level (is_vlan_dev collapses a vif and its
				 * physical parent identically), but for a VLAN
				 * flow it can legitimately name either the vif
				 * or the physical parent depending on which
				 * direction's tuple produced it -- ambiguous
				 * exactly where VLAN PUSH/POP tag handling and
				 * neighbour resolution need the vif specifically.
				 * Re-resolve via subnet ownership: find which of
				 * this port's candidates (itself, or one of its
				 * VLAN uppers) actually owns the flow's src_ip,
				 * and use THAT as true_iif/key.iif. When it's a
				 * VLAN vif, thread its VID through directly --
				 * no dependency on the POP-direction dissector
				 * key.vlan_id below being non-zero.
				 *
				 * Cost guard: nft flowtable broadcasts this
				 * REPLACE to every interface in the flowtable's
				 * device list (PR14z6 above), so this function
				 * runs once per registered interface per cookie
				 * -- up to 6x in our topology, only one of which
				 * ever installs. The subnet walk below is cheap
				 * per call but not free; skip it immediately for
				 * every invocation whose OWN physical port isn't
				 * even a candidate, using a plain ifindex compare
				 * (no RCU list walking) before touching it. Only
				 * the (at most two: physical + its own VLAN
				 * sibling) callbacks sharing true_iif's physical
				 * port pay the subnet-walk cost.
				 */
				if (ingress_dev && !key.in_xfrm_id) {
					struct net_device *my_phys =
						is_vlan_dev(ingress_dev) ?
						vlan_dev_real_dev(ingress_dev) : ingress_dev;
					struct net_device *ti_dev, *ti_phys;

					ti_dev = dev_get_by_index(&init_net, true_iif);
					if (ti_dev) {
						ti_phys = is_vlan_dev(ti_dev) ?
							  vlan_dev_real_dev(ti_dev) : ti_dev;
						if (my_phys->ifindex == ti_phys->ifindex) {
							struct net_device *owner =
								fdo_resolve_owning_dev(ti_phys, is_v6,
											key.src_ip);
							if (owner) {
								if (owner->ifindex != true_iif)
									pr_info_ratelimited("fdo: flow_offload: T-M6-8b ingress owner %s (was ifindex %u) cookie=0x%lx\n",
											    netdev_name(owner),
											    true_iif, f->cookie);
								true_iif = owner->ifindex;
								key.iif = owner->ifindex;
								if (is_vlan_dev(owner))
									key.vlan_ingress_vid =
										vlan_dev_vlan_id(owner);
								dev_put(owner);
							} else if (netif_is_bond_slave(ti_phys)) {
								struct net_device *bm = NULL;

								rcu_read_lock();
								bm = netdev_master_upper_dev_get_rcu(ti_phys);
								if (bm && netif_is_bond_master(bm))
									dev_hold(bm);
								else
									bm = NULL;
								rcu_read_unlock();
								if (bm) {
									owner = fdo_resolve_owning_dev(bm, is_v6,
												       key.src_ip);
									dev_put(bm);
									if (owner) {
										if (is_vlan_dev(owner)) {
											key.vlan_ingress_vid =
												vlan_dev_vlan_id(owner);
											key.logical_iif =
												owner->ifindex;
										}
										dev_put(owner);
									}
								}
							} else if (netif_is_bridge_port(ti_phys)) {
								struct net_device *br = NULL;

								rcu_read_lock();
								br = netdev_master_upper_dev_get_rcu(ti_phys);
								if (br && netif_is_bridge_master(br))
									dev_hold(br);
								else
									br = NULL;
								rcu_read_unlock();
								if (br) {
									owner = fdo_resolve_owning_dev(br, is_v6,
												       key.src_ip);
									dev_put(br);
									if (owner) {
										if (is_vlan_dev(owner))
											key.logical_iif =
												owner->ifindex;
										dev_put(owner);
									}
								}
							}
						}
						dev_put(ti_dev);
					}
				}
			}
		}
	}

	rc = fdo_parse_action(f, &key, &action_flags, &oif, &egress_dev,
			      &tnl_path);
	if (rc) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		pr_info_ratelimited("fdo: flow_offload: REPLACE early-return (parse_action=%d) cookie=0x%lx\n",
				    rc, f->cookie);
		return rc;
	}

	if (fdo_tnl_enabled()) {
		rc = fdo_tnl_replace_gate(&key, egress_dev, f->cookie, &tnl_path);
		if (rc < 0) {
			fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
			return rc;
		}
		tnl_encap = rc == 1;
	}
	/* A TUNNEL_ENCAP rule must never install as a plain routed record,
	 * even if tunnel_offload was cleared after fdo_parse_action(). */
	if (tnl_path.p.mode && (!tnl_encap || pppoe)) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		return -EOPNOTSUPP;
	}
	if (tnl_encap)
		tnl_lower = egress_dev->ifindex;

	/* NAT can change which policy applies, and the SEC copies 14 bytes of Ethernet. */
	if (key.xfrm_id && (key.nat_flags || pppoe || key.vlan_edit_flags & ~FDO_VLANF_POP)) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		return -EOPNOTSUPP;
	}
	/* Inbound steered IPsec uses FDO_VLANF_POP for the private SEC SA-tag shim;
	 * reject NAT, PPPoE, and real ingress VLAN POP. */
	if (key.in_xfrm_id && (key.nat_flags || pppoe ||
			       (key.vlan_edit_flags & ~FDO_VLANF_PUSH))) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		return -EOPNOTSUPP;
	}

	/*
	 * T-M6-SP4: a PPPoE->LAN flow. The session ID is part of the FE key
	 * (F-259, bytes 48..49), so the record only matches this session's
	 * frames; the record strips the session header (STRIP_PPPoE_HDR,
	 * F-260) before the TTL/NAT and L2 rebuild. The ingress VID is the
	 * session's own tag (G2 PPPoE over VLAN, pi.vid) or 0, never what the
	 * ingress-owner heuristic above picked. A tagged session arrives with
	 * FLOW_ACTION_VLAN_POP; STRIP_ALL_VLAN validates that VID.
	 */
	/* W3-2: PPPoE-over-QinQ is explicitly refused (vendor pppoe.md:267). */
	if (pppoe && (key.vlan_edit_flags & FDO_VLANF_PUSH2)) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		return -EOPNOTSUPP;
	}
	if (pppoe == FDO_PPPOE_DECAP) {
		key.pppoe_sid = pppoe_info.sid;
		key.vlan_ingress_vid = pppoe_info.vid;
		key.vlan_edit_flags |= FDO_VLANF_PPPOE_STRIP;
	}
	/*
	 * T-M6-SP4: a LAN->PPPoE flow. The PPPOE_PUSH action must name the same
	 * session the tuple does. G2: a tagged session also needs exactly the
	 * VLAN_PUSH of that tag (INSERT_PPPoE_HDR, then INSERT_VLAN_HDR with
	 * inner EtherType 0x8864, F-272); an untagged one no VLAN edit. A
	 * tagged LAN side (POP) stays in software. Any PUSH outside a
	 * classified encap flow is refused.
	 */
	if (pppoe == FDO_PPPOE_ENCAP) {
		bool push = key.vlan_edit_flags & FDO_VLANF_PUSH;

		if (!(key.vlan_edit_flags & FDO_VLANF_PPPOE_INSERT) ||
		    key.pppoe_push_sid != pppoe_info.sid ||
		    (key.vlan_edit_flags & FDO_VLANF_POP) ||
		    push != !!pppoe_info.vid ||
		    (push && (ntohs(key.vlan_push_tci) & VLAN_VID_MASK) !=
			     pppoe_info.vid)) {
			fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
			pr_info_ratelimited("fdo: flow_offload: REPLACE PPPoE encap mismatch (push sid %u, tuple sid %u, flags 0x%x) - SW fallback cookie=0x%lx\n",
					    key.pppoe_push_sid, pppoe_info.sid,
					    key.vlan_edit_flags, f->cookie);
			return -EOPNOTSUPP;
		}
		key.vlan_ingress_vid = 0;
	} else if (key.vlan_edit_flags & FDO_VLANF_PPPOE_INSERT) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		pr_info_ratelimited("fdo: flow_offload: REPLACE PPPoE insert without encap tuple - SW fallback flags=0x%x cookie=0x%lx\n",
				    key.vlan_edit_flags, f->cookie);
		return -EOPNOTSUPP;
	}
	/* G2: a tagged session decap carries exactly the VLAN_POP of its tag,
	 * an untagged one none; never a PUSH (tagged LAN side). */
	if (pppoe == FDO_PPPOE_DECAP &&
	    ((key.vlan_edit_flags & FDO_VLANF_PUSH) ||
	     !!(key.vlan_edit_flags & FDO_VLANF_POP) != !!pppoe_info.vid)) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		pr_info_ratelimited("fdo: flow_offload: REPLACE PPPoE decap with VLAN edit - SW fallback flags=0x%x cookie=0x%lx\n",
				    key.vlan_edit_flags, f->cookie);
		return -EOPNOTSUPP;
	}

	/*
	 * T-M6-8 (2026-08-25): for a POP flow, capture the real ingress VID so
	 * STRIP_ALL_VLAN can validate it (vendor insert_remove_vlan_hm parity).
	 * FLOW_ACTION_VLAN_POP is field-less, and by the time the block_cb runs
	 * key.iif is the PHYSICAL ingress port (e.g. eth3, not the vif eth3.100)
	 * — so dev_get_by_index(key.iif) is never a VLAN dev and the dissector
	 * key.vlan_id comes back 0 for vif-routed flows. The tag being popped is
	 * a property of the ingress VLAN vif; resolve it by finding the 802.1Q
	 * upper of the physical ingress dev whose configured IPv4 subnet contains
	 * the flow's ingress-peer address (key.src_ip for the POP direction, e.g.
	 * 10.99.100.110 on eth3.100's 10.99.100.0/24). Deterministic for routed
	 * VLAN, no cross-cookie state. Try the dissector VID first if present.
	 * A POP with no resolved VID stays in software (fail closed): a zero VID
	 * with VALIDATE rejects the real tag, and zero+SKIP is the broken record
	 * this fix removes.
	 */
	if (key.vlan_edit_flags & FDO_VLANF_POP) {
		__be32 peer_v4 = 0;

		/*
		 * T-M6-8b: the ingress-owning-device resolution in the META
		 * block above already threads key.vlan_ingress_vid through
		 * directly (both families) whenever a VLAN vif genuinely owns
		 * this flow's src_ip -- don't clobber that with the dissector
		 * key.vlan_id (usually 0 for a pure L3-routed VLAN flow, since
		 * VLAN membership isn't part of the 5-tuple match) or the
		 * v4-only subnet-heuristic fallback below.
		 */
		if (!key.vlan_ingress_vid)
			key.vlan_ingress_vid = key.vlan_id & VLAN_VID_MASK;
		if (!key.vlan_ingress_vid)
			key.vlan_ingress_vid = fdo_cookie_ingress_vid(f->cookie);
		if (!key.vlan_ingress_vid && !is_v6 && key.iif) {
			memcpy(&peer_v4, &key.src_ip[0], 4);
			key.vlan_ingress_vid =
				fdo_resolve_ingress_vlan_vid(key.iif, peer_v4);
		}
		if (!key.vlan_ingress_vid) {
			fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
			pr_info_ratelimited("fdo: VLAN POP unresolved ingress VID cookie=0x%lx iif=%u peer=%pI4; software fallback\n",
					    f->cookie, key.iif, &peer_v4);
			return -EOPNOTSUPP;
		}
	}
	if (!fdo_flow_resolved_ingress_eligible(&key, meta_iif,
					      fdo_cookie_ingress_vid(f->cookie) ?:
					      key.vlan_ingress_vid)) {
		fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
		pr_info_ratelimited("fdo: flow_offload: resolved ingress path is unavailable or has a VRF or receive handler; SW fallback iif=%u cookie=0x%lx\n",
				    key.iif, f->cookie);
		return -EOPNOTSUPP;
	}
	/* W1-5: SEC tags inbound decrypted frames with sa->vlan_tag (1..4094).
	 * Key the O/H 0x05 record on that tag (A280) and strip it inline. */
	if (key.in_xfrm_id) {
		key.vlan_ingress_vid = key.in_xfrm_tag;
		key.vlan_edit_flags |= FDO_VLANF_POP;
	}

	memcpy(&dst_ip, &key.dst_ip[0], 4);

	/*
	 * PR14z11 (2026-05-19): resolve the next-hop dst_ip with the
	 * conntrack opposite-direction tuple's src_v4 — this is the
	 * REAL next-hop IP the kernel routed against, and matches
	 * what nf_flow_table_offload.c's own flow_offload_eth_dst()
	 * helper does for the FLOW_OFFLOAD_XMIT_NEIGH case.
	 *
	 * The kernel-encoded FLOW_DISSECTOR dst_ip in the cls_flow
	 * rule encodes the THIS-direction tuple's dst_v4, which under
	 * conntrack's swapped reply-tuple semantics for the REV
	 * direction equals the DUT's own IP (the original FWD src).
	 * That value is never neigh-resolvable, so the PR14z10
	 * pending list never drained REV cookies on the M2 gate.
	 *
	 * We additionally override egress_dev with the opposite-
	 * direction tuple's iifidx — i.e. the netdev the kernel
	 * actually routed THIS direction's TX through. Without this,
	 * the egress_dev that came out of fdo_parse_action() is
	 * whatever act->dev the REDIRECT named, which for some REV
	 * cookies points at the wrong interface (the one that owns
	 * the un-resolvable original-fwd-dst IP).
	 *
	 * CRITICAL: We do NOT mutate key.dst_ip here. The HW CC node
	 * built in fdo_hw_flow_insert_v4_tcp() uses key.dst_ip to build
	 * the 5-tuple match block, which must remain the packet's true
	 * L3 destination IP. We only mutate the local dst_ip variable
	 * for routing/neighbour resolution purposes.
	 */
	if (!tnl_encap) {
		struct net_device *z11_iif = NULL;

		if (nh_v6) {
			struct in6_addr z11_nh6;

			if (fdo_z11_other_src_v6((unsigned long)f->cookie,
						 NULL, &z11_iif, &z11_nh6,
						 direct_dst_mac,
						 direct_src_mac,
						 &direct_mac) &&
			    !ipv6_addr_any(&z11_nh6)) {
				dst_ip6 = z11_nh6;
				if (z11_iif) {
					egress_dev = z11_iif;
					oif = z11_iif->ifindex;
				}
				fdo_pr_dbg("flow_offload: T-M6-1 v6 next-hop cookie=0x%lx nh-dst=%pI6c egress=%s\n",
						    f->cookie, &dst_ip6,
						    egress_dev ? netdev_name(egress_dev) : "?");
			}
		} else {
			__be32 z11_dst;

			z11_dst = fdo_z11_other_src_v4((unsigned long)f->cookie,
						       NULL, &z11_iif,
						       direct_dst_mac,
						       direct_src_mac,
						       &direct_mac);
			if (z11_dst != 0) {
				dst_ip = z11_dst;
				if (z11_iif) {
					egress_dev = z11_iif;
					oif = z11_iif->ifindex;
				}
				fdo_pr_dbg("flow_offload: PR14z11 resolved next-hop cookie=0x%lx nh-dst=%pI4 egress=%s\n",
						    f->cookie, &z11_dst,
						    egress_dev ? netdev_name(egress_dev) : "?");
			}
		}
		if (direct_mac && is_zero_ether_addr(direct_dst_mac)) {
			fdo_fallback_inc(FDO_FALLBACK_NEIGH_UNRESOLVED);
			pr_info_ratelimited("fdo: flow_offload: DIRECT tuple has no resolved destination MAC cookie=0x%lx — SW fallback\n",
					    f->cookie);
			return -EAGAIN;
		}
	} else {
		/* W3-3: resolve and follow the underlay next hop of the
		 * outer header, as for an outbound IPsec flow. */
		nh_v6 = tnl_path.nh_v6;
		nh_family = nh_v6 ? FDO_FLOW_L3_IPV6 : FDO_FLOW_L3_IPV4;
		key.nh_family = nh_v6 ? FDO_FLOW_NH_IPV6 : FDO_FLOW_NH_IPV4;
		if (nh_v6)
			memcpy(&dst_ip6, tnl_path.nh, sizeof(dst_ip6));
		else
			memcpy(&dst_ip, tnl_path.nh, sizeof(dst_ip));
	}

	/*
	 * PR14z6 (2026-05-19): ingress-side filter.
	 *
	 * The kernel's nft flowtable offload delivers every
	 * FLOW_CLS_REPLACE to EVERY netdev in the flowtable's
	 * `devices = { ... }` list, not just the true ingress.  For a
	 * 2-port flowtable (eth3, eth4) each cookie therefore arrives
	 * twice: once with this block_cb's dev == true ingress, once
	 * with this block_cb's dev == the egress (= act->dev).
	 *
	 * The PR14r dedup below silently drops the second delivery
	 * but keeps the FIRST's `ingress_dev` as the "ingress" — and
	 * the first delivery is whichever block_cb was registered
	 * first (eth3, alphabetically).  Result: every cookie gets
	 * tagged with ingress=eth3, the `first_pid` cmpxchg latches
	 * eth3's pid as FWD, and the REV pipeline NEVER receives a
	 * single flow.  The eth4→eth3 reverse-direction traffic
	 * (TCP data return) goes slow-path → ~60% DUT CPU under
	 * iperf3 -P 8 (the M2 2026-05-19 measurement was 6.881 Gbps
	 * / 59.92% CPU, the smoking gun: dmesg shows ALL "REPLACE
	 * installed" entries with `ingress=eth3` regardless of the
	 * cookie's true direction).
	 *
	 * The disambiguator: if this block_cb's dev IS the egress
	 * dev named by the REDIRECT/MIRRED action, this is the
	 * egress-side echo, NOT the true ingress.  Decline; the
	 * other block_cb (true ingress) handles the actual install.
	 * Direction auto-discovery via `first_pid` then sees the
	 * true ingress pid for each cookie and routes FWD vs REV
	 * pipelines correctly.
	 */
	/*
	 * T-M6-8 FIX: the old heuristic `ingress_dev == egress_dev` broke for
	 * VLAN flows. PR14z11 above overrides egress_dev with the opposite
	 * conntrack tuple's iifidx, which is the PHYSICAL device (eth3), while
	 * the block dev is also physical eth3 — so a HELGA(eth4)->.110(eth3.100)
	 * cookie delivered to the eth3 block had ingress_dev==egress_dev==eth3
	 * and was WRONGLY skipped as an echo, collapsing both directions onto
	 * one and cross-assigning the VLAN action (POP vs PUSH). The rule
	 * already carries the AUTHORITATIVE true ingress in
	 * FLOW_DISSECTOR_KEY_META.ingress_ifindex (captured above as true_iif);
	 * the egress-side echo is exactly the delivery whose block dev is NOT
	 * the true ingress. Use that when available; fall back to the old
	 * heuristic only for rules without META (should not happen on 6.18).
	 */
	if (have_meta_iif) {
		if (ingress_dev && ingress_dev->ifindex != true_iif) {
			/*
			 * Flowtable blocks are bound to physical ports only, so a
			 * VLAN vif true ingress (T-M6-8b owner) can never match a
			 * block dev by ifindex; compare the owning physical port
			 * or the VLAN flow is skipped by every block (vlan-v4 ran
			 * SW with zero installs on 2026.10.29-1640).
			 */
			struct net_device *ti = dev_get_by_index(&init_net, true_iif);
			struct net_device *ti_phys = ti && is_vlan_dev(ti) ?
						     vlan_dev_real_dev(ti) : ti;
			bool same_port = ti_phys &&
					 ti_phys->ifindex == ingress_dev->ifindex;

			if (ti)
				dev_put(ti);
			if (!same_port) {
				fdo_pr_dbg("flow_offload: REPLACE skip egress-side echo cookie=0x%lx dev=%s (block!=true-ingress %u — true ingress installs)\n",
						    f->cookie, netdev_name(ingress_dev),
						    true_iif);
				return -EOPNOTSUPP;
			}
		}
	} else if (ingress_dev && egress_dev && ingress_dev == egress_dev) {
		fdo_pr_dbg("flow_offload: REPLACE skip egress-side echo cookie=0x%lx dev=%s (act->dev matches block dev — true ingress will install)\n",
				    f->cookie, netdev_name(ingress_dev));
		return -EOPNOTSUPP;
	}

	/*
	 * T-M6-8b: re-resolve egress_dev through the same subnet-ownership
	 * check as ingress, for the same reason -- whatever set egress_dev
	 * earlier (the REDIRECT/MIRRED action's act->dev, or PR14z11's
	 * opposite-tuple iif) can legitimately be the physical device even
	 * when the real next hop lives on one of its VLAN uppers. Every
	 * downstream consumer of egress_dev (the neighbour-resolution vif
	 * lookup below and FMan TX-FQ resolution in fdo_hw.c) needs the VLAN vif when
	 * one owns the next hop, not just its physical parent.
	 *
	 * Deliberately placed AFTER the echo-skip checks above (unlike the
	 * ingress resolution, which has to run before them so its true_iif
	 * correction feeds the check itself): by this point only the one
	 * surviving block_cb invocation for this cookie is still running,
	 * so the subnet walk below pays its cost once per cookie, not once
	 * per registered interface.
	 */
	if (egress_dev) {
		struct net_device *eg_phys, *owner;
		u8 nh_addr16[16] = {};

		eg_phys = is_vlan_dev(egress_dev) ?
			  vlan_dev_real_dev(egress_dev) : egress_dev;
		if (nh_v6)
			memcpy(nh_addr16, &dst_ip6, 16);
		else
			memcpy(nh_addr16, &dst_ip, 4);

		owner = fdo_resolve_owning_dev(eg_phys, nh_v6, nh_addr16);
		if (owner) {
			if (owner != egress_dev)
				pr_info_ratelimited("fdo: flow_offload: T-M6-8b egress owner %s (was %s) cookie=0x%lx\n",
						    netdev_name(owner),
						    netdev_name(egress_dev),
						    f->cookie);
			egress_dev = owner;
			oif = owner->ifindex;
			dev_put(owner);
		}
	}
	if (key.xfrm_id && (!egress_dev || is_vlan_dev(egress_dev))) {
		fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
		return -EOPNOTSUPP;
	}

	/*
	 * PR14r (2026-05-17): dedupe duplicate REPLACE for the same
	 * cookie BEFORE touching silicon.
	 *
	 * nft flowtable offload registers our block_cb on every netdev
	 * in the flowtable's `devices = { ... }` list.  For a typical
	 * router flowtable that contains BOTH the ingress and the
	 * egress port — so when a flow add fires, the same cookie is
	 * delivered to us TWICE: once via the ingress netdev's block,
	 * once via the egress netdev's block.
	 *
	 * The SW path in fdo_flow_insert() correctly dedupes via the
	 * rhashtable insert (-EEXIST → wrapped to 0 below).  But it
	 * does so AFTER calling fdo_hw_flow_insert(), which means the
	 * second call burns a fresh CC node slot, then rolls it back
	 * by re-programming the slot to DROP via
	 * fdo_hw_flow_remove() — but the FMan PCD CC API has NO key-
	 * removal primitive (see fdo_hw.c PR14r comment + fman_pcd_cc.c
	 * line 882: keys are append-only with DROP tombstones).  So
	 * every duplicate burns ONE permanent slot, doubling slot
	 * consumption per flow.
	 *
	 * Skip the wasted hw_insert by checking the SW table first.
	 * If the cookie already lives there, this is the second-
	 * direction (egress block) replay — treat it as success and
	 * return.  Only the first arrival (ingress) actually drives
	 * hardware.
	 *
	 * PR14p instrumentation on 2026-05-17 caught the smoking-gun
	 * dmesg pattern: every flow shows two consecutive `REPLACE
	 * installed` lines, dev=eth3 then dev=eth4, identical cookie,
	 * consecutive hw_id slots.  After this dedupe only the eth3
	 * line should appear; the eth4 second-replay logs a single
	 * `REPLACE dedup` line instead.
	 *
	 * PR14z4 (2026-05-19) NOTE: an earlier revision hoisted
	 * fdo_hw_port_bind() ABOVE this dedup check on the theory that
	 * the second-arrival netdev (eth4) needed its own KG scheme
	 * for reverse-direction silicon classification.  Empirically
	 * (M2 run 2026-05-19) binding TWO KG schemes to the SAME
	 * cc_tree HALVED forward-direction silicon throughput (eth3
	 * RX dropped fell from 37.9M → 16.0M, eth4 TX from 53.7 GB →
	 * 20.5 GB) without enabling reverse-direction silicon (eth4
	 * RX still kernel-SW-only).  Hypothesis: FMan v3 cannot
	 * usefully share a cc_tree across two schemes — the second
	 * scheme's KG hash either fragments the CC slot population or
	 * starves a shared QBMan resource.  Reverted; reverse-
	 * direction silicon needs a separate cc_tree (PR14z5 future
	 * work), not a second scheme.
	 */
	{
		struct fdo_flow *existing;
		u64 existing_gen = 0;

		rcu_read_lock();
		existing = fdo_flow_lookup(t, (u64)f->cookie);
		if (existing)
			existing_gen = existing->generation;
		rcu_read_unlock();
		if (existing) {
			if (!fdo_flow_gen_is_current(t, (u64)f->cookie,
						     existing_gen)) {
				pr_warn_ratelimited("fdo: flow_offload: REPLACE cookie=0x%lx has an unsettled owner; flow retained\n",
						    f->cookie);
				return -EINPROGRESS;
			}
			fdo_pr_dbg("flow_offload: REPLACE dedup cookie=0x%lx ingress=%s (already installed via first-arrival block)\n",
					    f->cookie,
					    ingress_dev ? netdev_name(ingress_dev) : "?");
			return 0;
		}
	}

	/*
	 * T-M6-A3: claim ownership for this REPLACE. This bumps the cookie's
	 * generation and clears any prior tombstone, so a DESTROY that
	 * arrives while we resolve neighbours / install the FE record is
	 * observed by the pre-publish gen check (insert_owned) and by the
	 * pending/neigh workers. On registry OOM, fail to software rather
	 * than publish an unguarded flow.
	 *
	 * A14 (2026-10-20): claimed only AFTER the egress-echo and dedup
	 * no-op returns. Every REPLACE reaches every bound block; claiming
	 * earlier let those no-op callbacks advance the generation past the
	 * installed flow's stamp, so the neighbour rebuild and pending replay
	 * treated live flows as superseded and never repaired a stale MAC.
	 */
	generation = fdo_flow_gen_next(t, (u64)f->cookie);
	if (generation == 0) {
		fdo_fallback_inc(FDO_FALLBACK_HW_ERROR);
		pr_info_ratelimited("fdo: flow_offload: REPLACE cookie=0x%lx gen-alloc failed — SW fallback\n",
				    f->cookie);
		return -EOPNOTSUPP;
	}

	/*
	 * PR14j: resolve the OH-chain L2 header.  We need
	 *   egress_mac   = egress netdev's own MAC
	 *   next_hop_mac = neigh ARP entry for dst_ip on egress_dev
	 * before handing the key to fdo_flow_insert() -> fdo_hw_flow_insert().
	 * If the neighbour is not yet resolved, the HW path returns -EAGAIN
	 * and the SW path takes the flow until the neighbour completes.
	 */
	/*
	 * T-M6-8: for a reverse VLAN direction that PUSHes a tag, egress_dev is
	 * the PHYSICAL port (eth3, from PR14z11), but the next-hop ARP/ND lives
	 * on the VLAN vif (eth3.100) — the physical port holds only a permanent
	 * FAILED neigh for the tagged subnet. Resolve the neighbour on the vif
	 * (matched by the action's TPID/VID); egress_mac is identical (the vif
	 * inherits the physical MAC, which fdo_resolve_neigh uses). FMan
	 * port/TX-FQ stay physical. If the neigh isn't cached yet the flow
	 * parks pending and the poll (also vif-aware) drains it later.
	 */
	/*
	 * G5b / T-M6-8: resolve the L3 neighbour device (where Linux ARP/ND
	 * entries live). For FLOW_OFFLOAD_XMIT_DIRECT through a bridge VLAN SVI
	 * (br0.<vid>, both v4/v6 and both trunk/access), the kernel's
	 * tuple->out.ifidx names the VLAN SVI directly; for a plain bridge
	 * (br0), egress_dev is the physical member port and ARP/ND lives on its
	 * bridge master upper. Falling through handles non-bridge VLAN PUSH
	 * flows (eth3.<vid>).
	 */
	neigh_dev = egress_dev;
	{
		bool neigh_dev_held = false;

		if (direct_mac && virt_addr_valid((void *)f->cookie)) {
			const struct flow_offload_tuple *dt =
				(const struct flow_offload_tuple *)f->cookie;

			if (dt->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT &&
			    dt->out.ifidx) {
				struct net_device *odev;

				rcu_read_lock();
				odev = dev_get_by_index_rcu(&init_net,
							    dt->out.ifidx);
				if (odev && is_vlan_dev(odev) &&
				    odev != egress_dev) {
					dev_hold(odev);
					neigh_dev = odev;
					neigh_dev_held = true;
				}
				rcu_read_unlock();
			}
		}
		if (!neigh_dev_held && egress_dev &&
		    netif_is_bridge_port(egress_dev)) {
			struct net_device *br;

			rcu_read_lock();
			br = netdev_master_upper_dev_get_rcu(egress_dev);
			if (br && netif_is_bridge_master(br)) {
				key.br_oif = br->ifindex;
				dev_hold(br);
				neigh_dev = br;
				neigh_dev_held = true;
			}
			rcu_read_unlock();
		}
		if (egress_dev && !key.br_oif) {
			struct net_device *eg_p = is_vlan_dev(egress_dev) ?
				vlan_dev_real_dev(egress_dev) : egress_dev;

			if (netif_is_bridge_port(eg_p)) {
				struct net_device *br;

				rcu_read_lock();
				br = netdev_master_upper_dev_get_rcu(eg_p);
				if (br && netif_is_bridge_master(br))
					key.br_oif = br->ifindex;
				rcu_read_unlock();
			}
		}
		if (!neigh_dev_held && egress_dev &&
		    netif_is_bond_slave(egress_dev)) {
			struct net_device *bm, *nd = NULL;

			rcu_read_lock();
			bm = netdev_master_upper_dev_get_rcu(egress_dev);
			if (bm && netif_is_bond_master(bm)) {
				nd = bm;
				if (key.vlan_edit_flags & FDO_VLANF_PUSH) {
					struct net_device *vdev =
						fdo_find_push_vlan_dev_rcu(bm,
									   &key);

					if (vdev)
						nd = vdev;
				}
				dev_hold(nd);
				neigh_dev = nd;
				neigh_dev_held = true;
			}
			rcu_read_unlock();
		}
		if (!neigh_dev_held && !nh_v6 &&
		    (key.vlan_edit_flags & FDO_VLANF_PUSH) &&
		    egress_dev && !is_vlan_dev(egress_dev)) {
			struct net_device *vdev;

			rcu_read_lock();
			vdev = fdo_find_push_vlan_dev_rcu(egress_dev, &key);
			if (vdev) {
				dev_hold(vdev);
				neigh_dev = vdev;
				neigh_dev_held = true;
			}
			rcu_read_unlock();
		}

		if (neigh_dev) {
			key.nh_ifindex = neigh_dev->ifindex;
			if (nh_v6)
				memcpy(key.nh_ip, &dst_ip6, sizeof(dst_ip6));
			else
				memcpy(key.nh_ip, &dst_ip, sizeof(dst_ip));
			neigh_epoch = fdo_neigh_epoch_read(key.nh_ifindex,
							   nh_family,
							   key.nh_ip);
		}

		if (nh_v6)
			fdo_resolve_neigh_v6(neigh_dev, &dst_ip6,
					     key.next_hop_mac, key.egress_mac);
		else
			fdo_resolve_neigh_v4(neigh_dev, dst_ip,
					     key.next_hop_mac, key.egress_mac);

		if (egress_dev)
			key.oif_phys_ifindex = is_vlan_dev(egress_dev) ?
				vlan_dev_real_dev(egress_dev)->ifindex :
				egress_dev->ifindex;

		if (neigh_dev_held)
			dev_put(neigh_dev);
	}

	/* T-M6-SP4: a LAN->PPPoE flow's next hop is the concentrator, which no
	 * neighbour table knows; the kernel's DIRECT xmit tuple carries both
	 * MACs (nf_flow_table_path.c). */
	if (pppoe == FDO_PPPOE_ENCAP) {
		ether_addr_copy(key.next_hop_mac, pppoe_info.peer_mac);
		ether_addr_copy(key.egress_mac, pppoe_info.src_mac);
	} else if (direct_mac) {
		if (!is_zero_ether_addr(key.next_hop_mac) &&
		    !ether_addr_equal(key.next_hop_mac, direct_dst_mac)) {
			fdo_fallback_inc(FDO_FALLBACK_NEIGH_UNRESOLVED);
			return -EAGAIN;
		}
		ether_addr_copy(key.next_hop_mac, direct_dst_mac);
		if (!is_zero_ether_addr(direct_src_mac))
			ether_addr_copy(key.egress_mac, direct_src_mac);
	}

	/* W3-3: the underlay port and MACs must still be the ones the rule's
	 * REDIRECT and ETH mangles named (no VLAN owner, no new neighbour). */
	if (tnl_encap &&
	    (!egress_dev || egress_dev->ifindex != tnl_lower ||
	     (!is_zero_ether_addr(key.next_hop_mac) &&
	      !ether_addr_equal(key.next_hop_mac, tnl_path.eth.hdr)) ||
	     !ether_addr_equal(key.egress_mac, tnl_path.eth.hdr + ETH_ALEN))) {
		fdo_fallback_inc(FDO_FALLBACK_NEIGH_UNRESOLVED);
		return -EAGAIN;
	}

	/*
	 * F-111: Reject multicast/broadcast next-hop MACs before HW insert.
	 * The FMan HM chain writes the next-hop MAC into the L2 header;
	 * multicast or broadcast destinations would produce invalid frames
	 * on the wire.  Return -EAGAIN so the kernel SW fastpath handles
	 * the flow (SW forwarding correctly handles multicast/broadcast).
	 */
	if (is_multicast_ether_addr(key.next_hop_mac)) {
		fdo_fallback_inc(FDO_FALLBACK_NEIGH_UNRESOLVED);
		return -EAGAIN;
	}

	/* T-M6-1 first v6 insert iteration: if NDISC is unresolved, trigger a
	 * neighbour probe and fall back to software. The legacy pending queue
	 * stores a __be32 v4 key; widening/replay is deliberately deferred
	 * until the direct stable-neighbour v6 HIT is proven. Our lab topology
	 * pre-resolves fd99 neighbours, so the HIT path does not take this arm.
	 */
	if (nh_v6 && egress_dev && is_zero_ether_addr(key.next_hop_mac)) {
		struct neigh_table *tbl = fdo_nd_table(egress_dev);
		struct neighbour *n;

		n = neigh_lookup(tbl, &dst_ip6, egress_dev);
		if (!n)
			n = __neigh_create(tbl, &dst_ip6, egress_dev, true);
		if (n && !IS_ERR(n)) {
			neigh_event_send(n, NULL);
			neigh_release(n);
		}
		fdo_fallback_inc(FDO_FALLBACK_NEIGH_UNRESOLVED);
		pr_info_ratelimited("fdo: flow_offload: T-M6-1 v6 neigh unresolved cookie=0x%lx dst=%pI6c dev=%s — SW fallback\n",
				    f->cookie, &dst_ip6,
				    netdev_name(egress_dev));
		return -EAGAIN;
	}

	/*
	 * PR14y: if the next-hop MAC is still all-zero, the ARP entry is
	 * NUD_NONE / NUD_INCOMPLETE / NUD_FAILED.  Don't burn a CC slot on
	 * a guaranteed-failure HW insert — park the cookie on the pending
	 * list and let the NETEVENT_NEIGH_UPDATE notifier replay the
	 * insert the moment the neigh resolves.  The kernel SW flowtable
	 * carries the flow in the meantime, and crucially we send a probe
	 * via neigh_event_send() to accelerate ARP resolution rather than
	 * waiting for the SW path's natural ARP trigger.
	 *
	 * Cookie is NOT inserted into the rhashtable yet; if FLOW_CLS_DESTROY
	 * arrives before the neigh resolves, fdo_flow_offload_destroy()
	 * drops the pending entry instead of trying fdo_flow_remove() on a
	 * cookie that was never installed.
	 */
		/* PR14y BUG #2: ARP TOCTOU — neighbour resolved but evicted
		 * before insert.  Deferred to pending queue; residual risk
		 * of indefinite pinning if ARP churns.  M3 eviction policy
		 * will age out entries stuck > 30 s and force SW path.
		 */
	defer_nh = !nh_v6 && egress_dev && is_zero_ether_addr(key.next_hop_mac);
	if (defer_nh) {
		struct neigh_table *tbl = fdo_arp_table(egress_dev);
		struct neighbour *n;
		u32 dst_key = (__force u32)dst_ip;

		n = neigh_lookup(tbl, &dst_key, egress_dev);
		if (!n)
			n = __neigh_create(tbl, &dst_key, egress_dev, true);
		if (n && !IS_ERR(n)) {
			neigh_event_send(n, NULL);
			neigh_release(n);
		}
	}

	/*
	 * PR14z5 (2026-05-19): dual-pipeline ingress KG port-bind.
	 *
	 * Each direction now has its own independent cc_tree + KG
	 * scheme.  We decide which pipeline (FWD vs REV) the current
	 * REPLACE belongs to by auto-discovering the first-arrival
	 * ingress port: the very first ingress pid we ever see is
	 * tagged FWD; any other pid is tagged REV.  This is
	 * direction-agnostic with respect to physical port wiring —
	 * either eth3 or eth4 can be "forward" depending on which
	 * iperf stream lands first.
	 *
	 * `first_pid` is static so it persists across calls.
	 * 0xff = uninitialised.  Once locked in at first arrival it
	 * never changes for the lifetime of the module.  On rmmod
	 * the variable resets to 0xff via the .data zero-init on
	 * next insmod (file-scope static in BSS-equivalent storage),
	 * giving a clean slate for the next session.
	 *
	 * Concurrency: multiple FLOW_CLS_REPLACE callbacks can race
	 * here under different ingress dev locks.  The READ_ONCE +
	 * cmpxchg pattern ensures the first writer wins and all
	 * subsequent readers see the same value.  Worst case under
	 * extreme race: two REPLACEs both see first_pid==0xff and
	 * one of them wins the cmpxchg; the loser proceeds with the
	 * winner's value and may be tagged REV when it should have
	 * been FWD (or vice versa).  This is acceptable because the
	 * two pipelines are functionally symmetric — only the
	 * physical port assignment differs.
	 */
	{
		enum fdo_hw_dir __dir = FDO_HW_DIR_FWD;
		/*
		 * MULTI-PORT INGRESS FIX (2026-08-21): resolve the ingress
		 * hwport from the META-corrected key.iif (the true ingress),
		 * NOT the block_cb's ingress_dev. key.port_id set below is what
		 * fman_pcd_fe_flow_add() uses to pick the per-port ehash table
		 * (F-220); using the block dev put an eth2 flow's record into
		 * eth3's table -> MISS. Look up the true-ingress netdev by
		 * key.iif (ref held only within this scope, released before any
		 * exit). Falls back to ingress_dev if the lookup fails.
		 */
		struct net_device *true_iif_dev =
			key.iif ? dev_get_by_index(&init_net, key.iif) : NULL;
		struct net_device *bind_dev = true_iif_dev ? true_iif_dev
							   : ingress_dev;

		if (bind_dev) {
			u8 pid;
			int prc = fdo_dpaa_get_fman_port_id(bind_dev, &pid);

			if (prc == 0) {
				u8 expected = 0xff;
				u8 winner;

				/*
				 * F-163 (2026-08-05): stash the real
				 * ingress hwport id in the key so
				 * fdo_fe_build_key()/_v6() can prefix
				 * it onto the FE-VM ehash key (matches
				 * the vendor cdx.ko key format). This is
				 * this flow's own physical ingress port,
				 * independent of the FWD/REV pipeline-
				 * slot winner decided below.
				 */
				key.port_id = pid;

				/*
				 * F-262: only a direction whose route MTU is
				 * below what this port can deliver needs the
				 * hardware MTU check; every other record stays
				 * byte-identical.
				 */
				{
					u16 emtu = fdo_flow_cookie_mtu(f->cookie);
					unsigned int in_mtu = bind_dev->mtu;

					/* A PPPoE session carries at most port MTU - 8
					 * of IP (RFC 4638: 1508 -> 1500), so a decap
					 * flow into a 1500 LAN needs no check. */
					if (key.vlan_edit_flags & FDO_VLANF_PPPOE_STRIP)
						in_mtu -= PPPOE_SES_HLEN;
					if (key.in_xfrm_id && emtu &&
					    (emtu < in_mtu ||
					     emtu < fdo_xfrm_in_max_ip(key.in_xfrm_id, in_mtu))) {
						/* O/H 0x05 PREEMPTIVE_CHECKS (05) punts
						 * DF=1 oversize to fmbm_oefqid (drop);
						 * keep MTU-constrained inbound flows in SW
						 * so Linux generates ICMP Frag-Needed. The
						 * MAC takes 1508 B at any smaller WAN MTU. */
						if (true_iif_dev)
							dev_put(true_iif_dev);
						fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
						return -EOPNOTSUPP;
					}
					if (key.tnl_type && emtu &&
					    emtu < fdo_tnl_rx_max_ip(in_mtu)) {
						/* W3-3: 0x44 neither fragments nor
						 * checks DF; Linux must see oversize. */
						if (true_iif_dev)
							dev_put(true_iif_dev);
						fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
						return -EOPNOTSUPP;
					}
					if (key.xfrm_id) {
						/* W1-6a/W1-6c/W1-6d: bound both logical ingress and
						 * physical LAN port MTU so DF=0 frames fit
						 * inside SEC's 2048B steer.pool buffer after
						 * ESP (+ optional 8B NAT-T UDP) encap. For outer
						 * IPv6 (RFC 8200: no post-SEC frag) or inner
						 * IPv6 (210.10.1 05 drops oversize instead of
						 * PTB), offload only if no packet the LAN
						 * MAC admits exceeds emtu: it takes 1508 B
						 * at any smaller port MTU. */
						const struct net_device *phys_in =
							is_vlan_dev(bind_dev) ?
							vlan_dev_real_dev(bind_dev) : bind_dev;
						unsigned int max_in_mtu =
							fdo_xfrm_out_max_in_mtu(key.xfrm_id);
						unsigned int log_mtu = READ_ONCE(bind_dev->mtu);
						unsigned int phys_mtu = READ_ONCE(phys_in->mtu);

						if (!max_in_mtu ||
						    log_mtu > max_in_mtu ||
						    phys_mtu > max_in_mtu ||
						    ((nh_v6 || is_v6) &&
						     fdo_tnl_rx_max_ip(max(log_mtu, phys_mtu)) > emtu) ||
						    emtu < FDO_IPSEC_MIN_MTU ||
						    emtu == 0xffff) {
							if (true_iif_dev)
								dev_put(true_iif_dev);
							fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);
							return -EOPNOTSUPP;
						}
						key.egress_mtu = emtu;
					} else if (emtu && emtu < in_mtu) {
						key.egress_mtu = emtu;
					}
				}
				key.ceetm_classid = fdo_flow_cookie_mark(f->cookie);

				/*
				 * Race-free first-arrival latch:
				 * cmpxchg succeeds (returns expected)
				 * only if fdo_flow_first_pid was
				 * still 0xff at the moment of the
				 * swap.  PR14z17 (2026-05-22): the
				 * latch is now file-scope so the
				 * FLOW_BLOCK_UNBIND handler can
				 * reset it back to 0xff between nft
				 * flowtable load cycles.
				 */
				if (cmpxchg(&fdo_flow_first_pid, expected, pid) == expected)
					winner = pid;
				else
					winner = READ_ONCE(fdo_flow_first_pid);

				/*
				 * PR14z14 candidate fix (symmetric graft):
				 * Ensure BOTH directions/ports are grafted.
				 * We call fdo_hw_port_bind separately for BOTH
				 * the winner AND the current pid when they differ,
				 * but the logic here handles current 'pid'.
				 * Wait, fdo_hw_port_bind handles idempotent binds,
				 * but earlier we bound ONLY one side.
				 */
				__dir = (pid == winner) ? FDO_HW_DIR_FWD
							: FDO_HW_DIR_REV;

				prc = fdo_hw_port_bind(pid, __dir, bind_dev);
				if (prc) {
					fdo_fallback_inc(FDO_FALLBACK_PORT_UNENGAGED);
					if (prc == -EBUSY)
						fdo_pr_dbg("flow_offload: REPLACE %s pid=%u dir=%u: pipeline busy, SW fallback\n",
							   netdev_name(bind_dev),
							   pid, __dir);
					else if (prc != -ENODEV)
						fdo_pr_warn("flow_offload: REPLACE %s (pid %u dir %u) port-bind failed: %d\n",
							    netdev_name(bind_dev),
							    pid, __dir, prc);
					if (true_iif_dev)
						dev_put(true_iif_dev);
					return prc;
				}
				/* F-323 (G4): sample active UDP class AFTER port-bind
				 * (which may lazily engage the port and attach G4).
				 * The 49B G4 UDP key includes VLAN1 TCI + PPPoE SID so
				 * all routed UDP flows (plain/NAT/VLAN/PPPoE) route here.
				 * O/H 0x05 carries only primary row 0 (no G4 UDP class). */
				if (key.l4_proto == IPPROTO_UDP && !key.in_xfrm_id)
					key.table_idx = fdo_hw_get_udp_class(pid);

				{
					struct net_device *phys_in =
						is_vlan_dev(bind_dev) ?
						vlan_dev_real_dev(bind_dev) :
						bind_dev;

					key.phys_iif = phys_in->ifindex;
					if (netif_is_bridge_port(phys_in)) {
						struct net_device *br;

						rcu_read_lock();
						br = netdev_master_upper_dev_get_rcu(phys_in);
						if (br && netif_is_bridge_master(br))
							key.br_iif = br->ifindex;
						rcu_read_unlock();
					}
					if (!key.in_xfrm_id &&
					    netif_is_bond_slave(phys_in)) {
						struct net_device *peers[FDO_MAX_BOND_PEERS];
						struct net_device *bm, *sdev;
						struct list_head *iter;
						unsigned int np = 0, pi;
						u8 fam = is_v6 ? FDO_FAM_V6 : FDO_FAM_V4;

						rcu_read_lock();
						bm = netdev_master_upper_dev_get_rcu(phys_in);
						if (bm && netif_is_bond_master(bm)) {
							iter = &bm->adj_list.lower;
							while ((sdev = netdev_next_lower_dev_rcu(bm, &iter)) != NULL) {
								if (sdev == phys_in ||
								    !netif_running(sdev) ||
								    !netif_carrier_ok(sdev) ||
								    np >= FDO_MAX_BOND_PEERS)
									continue;
								dev_hold(sdev);
								peers[np++] = sdev;
							}
						}
						rcu_read_unlock();

						for (pi = 0; pi < np; pi++) {
							u8 spid = 0;

							sdev = peers[pi];
							if (!fdo_dpaa_get_fman_port_id(sdev, &spid) &&
							    spid != pid &&
							    (fdo_hw_port_family_mask(spid) & fam)) {
								enum fdo_hw_dir sdir =
									(spid == winner) ?
									FDO_HW_DIR_FWD :
									FDO_HW_DIR_REV;

								if (!fdo_hw_port_bind(spid, sdir, sdev) &&
								    key.n_bond_peers < FDO_MAX_BOND_PEERS) {
									u8 slot = key.n_bond_peers++;

									key.bond_peer_pids[slot] = spid;
									key.bond_peer_tidx[slot] =
										(key.l4_proto == IPPROTO_UDP) ?
										fdo_hw_get_udp_class(spid) : 0;
									key.bond_peer_iifs[slot] = sdev->ifindex;
								}
							}
							dev_put(sdev);
						}
					}
				}
			} else if (prc != -ENODEV && prc != -ERANGE) {
				fdo_pr_dbg("flow_offload: REPLACE port-id resolve(%s) failed: %d\n",
					   netdev_name(bind_dev), prc);
			}
		}
		if (true_iif_dev)
			dev_put(true_iif_dev);

		if (pppoe > 0 &&
		    (!fdo_pppoe_session_is_current(pppoe_session_epoch) ||
		     !fdo_pppoe_port_armed(pppoe_info.ifindex, key.l3_proto))) {
			fdo_fallback_inc(FDO_FALLBACK_PORT_UNENGAGED);
			return -EOPNOTSUPP;
		}
		if (!fdo_hw_flow_policy_current(&key)) {
			if (key.l4_proto != IPPROTO_TCP &&
			    key.l4_proto != IPPROTO_UDP)
				fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_PROTO);
			else if (fdo_hw_flow_family_ok(key.port_id, &key))
				fdo_fallback_inc(FDO_FALLBACK_PORT_UNENGAGED);
			else
				fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
			return -ESTALE;
		}
		if (!fdo_policy_epoch_is_current(policy_epoch)) {
			fdo_fallback_inc(FDO_FALLBACK_POLICY_FENCED);
			return -EAGAIN;
		}
		if (!defer_nh && key.nh_ifindex &&
		    !fdo_neigh_epoch_current(key.nh_ifindex, nh_family,
					     key.nh_ip, neigh_epoch)) {
			fdo_fallback_inc(FDO_FALLBACK_NEIGH_UNRESOLVED);
			return -EAGAIN;
		}

		/*
		 * Next hop unresolved: park the cookie, but only now that the
		 * key carries port_id/egress_mtu and the pipeline dir is bound,
		 * so the replay installs the same record a resolved REPLACE
		 * would. On queue overflow decline offload (-EOPNOTSUPP): the
		 * flow stays on the software flowtable.
		 */
		if (defer_nh) {
			int qrc = fdo_flow_pending_enqueue((u64)f->cookie, &key,
							   oif, action_flags,
							   egress_dev->ifindex,
							   key.iif, dst_ip,
							   __dir, generation,
							   pppoe > 0 ?
							   pppoe_info.ifindex : 0,
							   pppoe_session_epoch,
							   policy_epoch);

			if (qrc == 0) {
				fdo_fallback_inc(FDO_FALLBACK_NEIGH_UNRESOLVED);
				pr_info_ratelimited("fdo: flow_offload: PR14z10 defer cookie=0x%lx oif=%u eg_if=%d in_if=%d dst=%pI4 (neigh unresolved, ARP probed)\n",
						    f->cookie, oif,
						    egress_dev->ifindex,
						    ingress_dev ? ingress_dev->ifindex : 0,
						    &dst_ip);
				return 0;
			}
			fdo_fallback_inc(FDO_FALLBACK_HW_ERROR);
			pr_info_ratelimited("fdo: flow_offload: PR14z2 queue full (%d) — declining HW offload, kernel SW flowtable retains cookie=0x%lx\n",
					    qrc, f->cookie);
			return -EOPNOTSUPP;
		}

		rc = fdo_flow_insert_owned_identified(t, (u64)f->cookie, &key,
						      oif, action_flags, __dir,
						      generation, &hw_id,
						      &fe_token);
	}
	if (rc == -EEXIST)
		return 0;
	if (rc == -ESTALE) {
		/* A3: a DESTROY superseded this REPLACE before publish; the
		 * flow was intentionally not offloaded and its HW rolled back.
		 * Report success — the desired end state (cookie gone) holds. */
		pr_info_ratelimited("fdo: flow_offload: REPLACE cookie=0x%lx superseded by DESTROY — left in SW\n",
				    f->cookie);
		return 0;
	}
	if (rc) {
		if (rc == -EAGAIN)
			fdo_fallback_inc(FDO_FALLBACK_NEIGH_UNRESOLVED);
		else if (rc != -ENOSPC)
			fdo_fallback_inc(FDO_FALLBACK_HW_ERROR);
		pr_info_ratelimited("fdo: flow_offload: REPLACE flow_insert=%d cookie=0x%lx oif=%u nh=%pM em=%pM\n",
				    rc, f->cookie, oif,
				    key.next_hop_mac, key.egress_mac);
		return rc;
	}

	if (READ_ONCE(fdo_f266_trace))
		pr_info("fdo: f266: REPLACE done cookie=0x%lx l3=%u sport=%u dport=%u hw_id=0x%08x\n",
			f->cookie, key.l3_proto, ntohs(key.sport),
			ntohs(key.dport), hw_id);
	fdo_pr_dbg("flow_offload: REPLACE staged cookie=0x%lx hw_id=0x%08x ingress=%s oif=%u nh=%pM em=%pM\n",
			    f->cookie, hw_id,
			    ingress_dev ? netdev_name(ingress_dev) : "?", oif,
			    key.next_hop_mac, key.egress_mac);
	/* Reject stale or software-only owners before using hw_id as a cookie. */
	rc = fdo_flow_fe_owner_status(t, (u64)f->cookie, generation, fe_token);
	if (rc) {
		int rrc = fdo_flow_remove_owned_identified(t, (u64)f->cookie,
							 generation, fe_token);

		if (rc != -ESTALE)
			fdo_fallback_inc(rc == -ENODEV ?
					 FDO_FALLBACK_PORT_UNENGAGED :
					 FDO_FALLBACK_UNSUPPORTED_ACTION);
		if (rrc && rrc != -ENOENT && rrc != -ESTALE) {
			fdo_pr_warn("flow_offload: REPLACE owner cleanup=%d cookie=0x%lx\n",
				    rrc, f->cookie);
			return -EINPROGRESS;
		}
		return rc == -ESTALE ? 0 : rc;
	}
	/* Keep offload ownership transactional: only keep the flow in the
	 * HW-backed table if the FE-VM record was actually installed. */
	rc = fdo_flow_fe_install(&key, hw_id, egress_dev, f->cookie, fe_token);
	if (rc) {
		bool pre_hw_refusal = (rc == -EAGAIN || rc == -EOPNOTSUPP);
		int rrc = fdo_flow_withdraw_owned(t, (u64)f->cookie, generation,
						  fe_token, &key,
						  !pre_hw_refusal,
						  "REPLACE rollback", NULL);

		if (rc != -EOPNOTSUPP) {
			fdo_fallback_inc(FDO_FALLBACK_HW_ERROR);
			fdo_pr_warn("flow_offload: REPLACE rollback cookie=0x%lx fe_flow_insert=%d\n",
				    f->cookie, rc);
		}
		if (rrc && rrc != -ENOENT && rrc != -ESTALE) {
			fdo_pr_warn("flow_offload: REPLACE rollback remove=%d cookie=0x%lx\n",
				    rrc, f->cookie);
			return -EINPROGRESS;
		}
		return rc;
	}

	/*
	 * T-M6-A3 (R4): a DESTROY may have raced during fdo_fe_flow_insert().
	 * If we are no longer the owner, delete the FE record we just wrote
	 * and drop our SW entry so no orphan silicon record survives.
	 */
	if (!fdo_flow_gen_is_current(t, (u64)f->cookie, generation) ||
	    !fdo_flow_token_is_current(t, (u64)f->cookie, fe_token)) {
		rc = fdo_flow_withdraw_owned(t, (u64)f->cookie, generation,
					     fe_token, &key, true, "stale REPLACE",
					     NULL);
		if (rc && rc != -ENOENT && rc != -ESTALE)
			return -EINPROGRESS;
		pr_info_ratelimited("fdo: flow_offload: REPLACE cookie=0x%lx destroyed during FE install — %s\n",
				    f->cookie, rc ? "owner superseded" : "FE record removed");
		return 0;
	}
	if (!fdo_policy_epoch_is_current(policy_epoch) ||
	    (key.nh_ifindex &&
	     !fdo_neigh_epoch_current(key.nh_ifindex, nh_family,
				      key.nh_ip, neigh_epoch))) {
		bool superseded = false;

		if (!fdo_flow_gen_tombstone_if_current(t, (u64)f->cookie,
						      generation)) {
			fdo_policy_note_unresolved(1, true);
			return -EINPROGRESS;
		}
		rc = fdo_flow_withdraw_owned(t, (u64)f->cookie, generation,
					     fe_token, &key, true,
					     "policy-race REPLACE",
					     &superseded);
		if (rc || superseded) {
			fdo_policy_note_unresolved(1, superseded ||
						   rc == -ESTALE ||
						   rc == -ENOENT);
			return -EINPROGRESS;
		}
		fdo_flow_gen_release(t, (u64)f->cookie, generation);
		fdo_fallback_inc(fdo_policy_epoch_is_current(policy_epoch) ?
				 FDO_FALLBACK_NEIGH_UNRESOLVED :
				 FDO_FALLBACK_POLICY_FENCED);
		return -EAGAIN;
	}

	return 0;
}

static int fdo_flow_offload_destroy(struct flow_cls_offload *f)
{
	struct fdo_flow_table *t = fdo_flow_default_table();
	u64 destroy_gen;
	int rc;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	xa_erase(&fdo_offload_first_seen, f->cookie);
	if (!t)
		return -EOPNOTSUPP;

	/*
	 * T-M6-A3: tombstone the cookie FIRST, before touching the pending
	 * queue or the rht. This is the ordering that closes CR-004: once the
	 * tombstone is set, any concurrent pending replay or neigh rebuild
	 * that reads the generation will discard rather than resurrect, and a
	 * REPLACE still in flight for this cookie fails its pre-publish gen
	 * check. Snapshot the generation we are destroying so the owned-remove
	 * below cannot tear down a NEWER REPLACE that raced in after us.
	 */
	destroy_gen = fdo_flow_gen_tombstone(t, (u64)f->cookie);
	if (!destroy_gen) {
		bool has_flow;

		rcu_read_lock();
		has_flow = fdo_flow_lookup(t, (u64)f->cookie) != NULL;
		rcu_read_unlock();
		if (has_flow) {
			fdo_pr_warn("flow_offload: DESTROY cookie=0x%lx has no generation; retaining flow\n",
				    f->cookie);
			return -ESTALE;
		}
		return 0;
	}

	/*
	 * PR14y: drop any pending deferred-insert entry for this cookie
	 * BEFORE attempting the flow-table remove.  If the cookie was
	 * still pending (never made it to fdo_flow_insert), the rht
	 * lookup below would return -ENOENT and we'd silently succeed,
	 * but the pending entry would leak until module unload.
	 */
	if (fdo_flow_pending_drop_cookie((u64)f->cookie, destroy_gen)) {
		fdo_pr_dbg("flow_offload: DESTROY drop pending cookie=0x%lx\n",
			   f->cookie);
		/* Fall through — also try the rht remove in case the
		 * cookie was simultaneously promoted by the notifier. */
	}

	/* Fix B: capture the flow's 5-tuple BEFORE removing it from the rht,
	 * so we can delete exactly its FE-VM silicon record (not clear-all). */
	{
		struct fdo_flow *fl;
		struct fdo_flow_key dkey;
		u64 fe_token = 0;
		u64 flow_gen = 0;
		bool have_key = false;
		bool hw_backed = false;
		bool destroy_warned = false;

		rcu_read_lock();
		fl = fdo_flow_lookup(t, (u64)f->cookie);
		if (fl) {
			flow_gen = fl->generation;
			dkey = fl->key;
			fe_token = fl->fe_token;
			hw_backed = fl->hw_backed;
			destroy_warned = READ_ONCE(fl->destroy_warned);
			have_key = true;
		}
		rcu_read_unlock();

		if (!have_key) {
			fdo_flow_gen_release(t, (u64)f->cookie, destroy_gen);
			return 0;
		}
		if (flow_gen != destroy_gen) {
			if (flow_gen < destroy_gen) {
				fdo_pr_warn("flow_offload: DESTROY cookie=0x%lx has older live flow; retaining ownership\n",
					    f->cookie);
				return -ESTALE;
			}
			return 0;
		}
		if (!fe_token) {
			fdo_pr_warn("flow_offload: DESTROY cookie=0x%lx has no FE token; retaining ownership\n",
				    f->cookie);
			return -EBUSY;
		}

		/* Do not release the software owner or its hardware cookie
		 * until the identified FE deletion has settled. */
		rc = fdo_flow_withdraw_owned(t, (u64)f->cookie, destroy_gen,
					     fe_token, &dkey, hw_backed, "DESTROY",
					     NULL);
		if (rc == -ENOENT) {
			if (READ_ONCE(fdo_f266_trace))
				pr_info("fdo: f266: DESTROY no-flow (ENOENT) cookie=0x%lx\n",
					f->cookie);
			fdo_flow_gen_release(t, (u64)f->cookie, destroy_gen);
			return 0;
		}
		if (rc == -ESTALE) {
			if (READ_ONCE(fdo_f266_trace))
				pr_info("fdo: f266: DESTROY stale (ESTALE) cookie=0x%lx\n",
					f->cookie);
			pr_info_ratelimited("fdo: flow_offload: DESTROY cookie=0x%lx superseded by newer owner — preserving it\n",
					    f->cookie);
			return 0;
		}
		if (rc) {
			if (!destroy_warned) {
				rcu_read_lock();
				fl = fdo_flow_lookup(t, (u64)f->cookie);
				if (fl && fl->generation == destroy_gen)
					WRITE_ONCE(fl->destroy_warned, true);
				rcu_read_unlock();
				pr_warn_ratelimited("fdo: flow_offload: DESTROY cookie=0x%lx withdrawal failed rc=%d; owner and tombstone retained\n",
						    f->cookie, rc);
			} else {
				fdo_pr_dbg("flow_offload: DESTROY cookie=0x%lx retry still unsettled rc=%d\n",
					   f->cookie, rc);
			}
			return rc;
		}

		fdo_pr_dbg("flow_offload: DESTROY cookie=0x%lx\n", f->cookie);
		if (READ_ONCE(fdo_f266_trace) && hw_backed)
			pr_info("fdo: f266: DESTROY fe-removed cookie=0x%lx l3=%u sport=%u dport=%u\n",
				f->cookie, dkey.l3_proto, ntohs(dkey.sport),
				ntohs(dkey.dport));
		fdo_flow_gen_release(t, (u64)f->cookie, destroy_gen);
	}
	return 0;
}

/*
 * F-315: batched hardware stats. nf_flowtable polls every offloaded flow once
 * 10 % of its timeout has passed (every 3 s at 30 s; ~44k polls/s at 131,072
 * flows), and each poll used to hash the key, take fe_stats_lock and walk the
 * bucket in DMA memory. Instead, one pass every FDO_STATS_SCAN_PERIOD reads every FDO record's
 * counters (fman_pcd_fe_stats_scan, read-only, under fe_stats_lock, at most
 * FDO_STATS_SCAN_BUDGET records per hold) into its flow through the fe_token
 * index, and the poll answers from that cache while it is fresh
 * (FDO_STATS_SCAN_FRESH); otherwise (scan not run yet, record missed, scan stalled) it reads the
 * record itself as before. Design review 2026-11-14 (plans/FDO-FLOW-SCALING-PLAN.md).
 */
#define FDO_STATS_SCAN_BUDGET	256	/* records per fe_stats_lock hold */
/*
 * One pass per poll interval: nf_flowtable polls each flow once 10 % of its
 * timeout has passed (3 s at the 30 s default), so a pass every second read
 * every record three times per poll it served (0328 profile, 131,072 flows:
 * the scan was 31 % of busy CPU). A cached value up to 4 s old is fine: the
 * counters only grow and the timeout is 30 s.
 */
#define FDO_STATS_SCAN_PERIOD	(3 * HZ)
#define FDO_STATS_SCAN_FRESH	(4 * HZ)
static void fdo_stats_scan_fn(struct work_struct *w);
static DECLARE_DELAYED_WORK(fdo_stats_scan_work, fdo_stats_scan_fn);
static bool fdo_stats_scan_stopped;

/* Runs under fe_stats_lock and the caller's rcu_read_lock(): no sleeping,
 * no FMan PCD calls. Multi-port bond ingress flows share fe_token across
 * sibling port tables and bypass this single-slot cache. */
static void fdo_stats_scan_record(void *arg, u64 fe_token, u64 packets, u64 bytes)
{
	struct fdo_flow *f = fdo_flow_by_token(arg, fe_token);

	if (f && !f->key.n_bond_peers) {
		WRITE_ONCE(f->hw_scan_packets, packets);
		WRITE_ONCE(f->hw_scan_bytes, bytes);
		smp_store_release(&f->hw_scan_jiffies, jiffies | 1);
	}
}

/* Caller holds rcu_read_lock() and a looked-up @f. */
static bool fdo_stats_scan_fresh(struct fdo_flow *f, u64 *packets, u64 *bytes)
{
	unsigned long at;

	if (f->key.n_bond_peers)
		return false;
	at = smp_load_acquire(&f->hw_scan_jiffies);
	if (!at || !time_before(jiffies, at + FDO_STATS_SCAN_FRESH))
		return false;
	*packets = READ_ONCE(f->hw_scan_packets);
	*bytes = READ_ONCE(f->hw_scan_bytes);
	return true;
}

/*
 * A record costs 1-3 us under 3 Mpps (DMA-memory miss plus the fe_token
 * lookup; softirq is <10 % of that), so a pass over 262,144 records is ~0.5 s
 * of CPU. The fdo_ctrl_wq worker is nice -20 in the root cgroup, while every
 * systemd service and login session competes at the root with its cgroup's
 * weight (cpu.weight 100, about nice 0) whatever its own nice value
 * (FAIR_GROUP_SCHED), so the worker gets ~99 % of a CPU while it is runnable
 * and cond_resched() does not yield to them. Scanned in one go it held a CPU
 * up to 112 ms, and in 32-chunk slices 9-25 ms (A448, DUT1 131,072 flows).
 * So one run scans until the jiffy turns over (at most one jiffy plus one
 * chunk) and requeues itself a jiffy later; the cursor carries over, and
 * fman_pcd_fe_stats_scan() re-checks it against the tables on every resume.
 * The period counts from the start of a pass, so a record is refreshed every
 * FDO_STATS_SCAN_PERIOD as long as a pass takes less than that. The work item
 * never runs concurrently with itself, so static cursor state is safe.
 */
static u32 fdo_stats_scan_cursor;
static unsigned long fdo_stats_scan_pass_start;

static void fdo_stats_scan_fn(struct work_struct *w)
{
	struct fdo_flow_table *t = fdo_flow_default_table();
	struct fman *fm = fdo_hw_get_fman();
	unsigned long next = FDO_STATS_SCAN_PERIOD, start = jiffies;
	int rc;

	if (t && fm && atomic_read(&t->num_hw_backed)) {
		if (!fdo_stats_scan_cursor)
			fdo_stats_scan_pass_start = start;
		do {
			/* one RCU section per chunk, not per record */
			rcu_read_lock();
			rc = fman_pcd_fe_stats_scan(fm, FMAN_PCD_FE_OWNER_FDO,
						    &fdo_stats_scan_cursor,
						    FDO_STATS_SCAN_BUDGET,
						    fdo_stats_scan_record, t);
			rcu_read_unlock();
			cond_resched();
		} while (rc == 0 && jiffies == start &&
			 !READ_ONCE(fdo_stats_scan_stopped));
		if (rc == 0) {
			next = 1;	/* pass not finished: next slice */
		} else if (rc > 0) {
			long left = (long)(fdo_stats_scan_pass_start +
					   FDO_STATS_SCAN_PERIOD - jiffies);

			next = left > 0 ? left : 1;
		}
	} else {
		fdo_stats_scan_cursor = 0;
	}
	if (!READ_ONCE(fdo_stats_scan_stopped))
		queue_delayed_work(fdo_ctrl_wq, &fdo_stats_scan_work, next);
}

/*
 * T-M8-3: refresh a HW-backed flow's cached counters from the silicon FE
 * ehash record so offloaded flows (whose frames bypass the kernel) report
 * real packet/byte totals to nft and to `dump-flows`.
 *
 * Lifetime/locking: the fman_pcd stats getter takes pcd->fe_stats_lock (a
 * spinlock since F-312, not fe_lock); it is still called outside RCU because
 * the record walk is the getter's business, not ours. We (1) snapshot the flow's
 * key/port/hw_backed under RCU, (2) drop RCU and read the silicon counters,
 * (3) re-look-up the cookie under RCU and store the result only if the SAME
 * live flow is still present — a concurrent DESTROY that freed the original
 * (call_rcu) simply means we skip the store. Process context (nft STATS
 * callback) only; the RCU-held genl dump path reads the last cached snapshot.
 */
static bool fdo_fe_flow_refresh_hw_stats(struct fdo_flow_table *t, u64 cookie,
					 u64 *d_packets, u64 *d_bytes,
					 bool *is_hw_backed)
{
	struct fdo_flow_key key;
	u8 kbuf[FDO_FE_KEY_SIZE_DUAL];
	u64 hw_pkts = 0, hw_bytes = 0;
	u64 prim_pkts = 0, prim_bytes = 0;
	u64 peer_pkts[FDO_MAX_BOND_PEERS] = {};
	u64 peer_bytes[FDO_MAX_BOND_PEERS] = {};
	struct fdo_flow *fl;
	struct fman *fm;
	u64 generation, fe_token;
	bool cached;
	u8 port_id, hw_port, i;

	*d_packets = 0;
	*d_bytes = 0;
	*is_hw_backed = false;

	rcu_read_lock();
	fl = fdo_flow_lookup(t, cookie);
	if (!fl || !fl->hw_backed) {
		rcu_read_unlock();
		return false;
	}
	*is_hw_backed = true;
	key = fl->key;          /* value copy; safe to use after unlock */
	port_id = fl->key.port_id;
	hw_port = fdo_flow_hw_port(&key);
	generation = fl->generation;
	fe_token = fl->fe_token;
	cached = fdo_stats_scan_fresh(fl, &hw_pkts, &hw_bytes);
	rcu_read_unlock();

	/* F-315: the per-flow read only when the batched scan has not
	 * reported this record within FDO_STATS_SCAN_FRESH. */
	if (!cached) {
		u8 klen;

		fm = fdo_hw_get_fman();
		if (!fm)
			return false;

		if (key.table_idx) {
			fdo_fe_build_key_g4_udp(&key, kbuf);
			klen = FDO_FE_KEY_SIZE_G4_UDP;
		} else {
			fdo_fe_build_key_dual(&key, kbuf);
			klen = FDO_FE_KEY_SIZE_DUAL;
		}
		if (fman_pcd_fe_class_flow_get_stats_identified(fm, hw_port,
								key.table_idx,
								kbuf, klen,
								FMAN_PCD_FE_OWNER_FDO,
								fe_token,
								&prim_pkts,
								&prim_bytes,
								NULL) != 0)
			return false;
		hw_pkts = prim_pkts;
		hw_bytes = prim_bytes;

		for (i = 0; i < key.n_bond_peers && i < FDO_MAX_BOND_PEERS; i++) {
			struct fdo_flow_key pkey = key;
			u8 pkbuf[FDO_FE_KEY_SIZE_DUAL];
			u8 pklen;

			pkey.port_id = key.bond_peer_pids[i];
			pkey.table_idx = key.bond_peer_tidx[i];
			if (pkey.table_idx) {
				fdo_fe_build_key_g4_udp(&pkey, pkbuf);
				pklen = FDO_FE_KEY_SIZE_G4_UDP;
			} else {
				fdo_fe_build_key_dual(&pkey, pkbuf);
				pklen = FDO_FE_KEY_SIZE_DUAL;
			}
			if (fman_pcd_fe_class_flow_get_stats_identified(
					fm, pkey.port_id, pkey.table_idx,
					pkbuf, pklen, FMAN_PCD_FE_OWNER_FDO,
					fe_token, &peer_pkts[i],
					&peer_bytes[i], NULL) == 0) {
				hw_pkts += peer_pkts[i];
				hw_bytes += peer_bytes[i];
			}
		}
	} else {
		prim_pkts = hw_pkts;
		prim_bytes = hw_bytes;
	}
	if (key.in_xfrm_id) {
		u64 shim = hw_pkts * VLAN_HLEN;

		hw_bytes = hw_bytes > shim ? hw_bytes - shim : 0;
	}

	/*
	 * Re-look-up and store only if the SAME live flow still owns the
	 * cookie. The cookie is a recycled slab pointer; a DESTROY->REPLACE
	 * during the getter's fe_lock window can hand it to a NEWER flow. The
	 * generation stamp (immutable per flow) is the identity check every
	 * other path here uses (fdo_flow_gen_is_current); without it we would
	 * write one flow's silicon totals onto an unrelated recycled flow.
	 */
	rcu_read_lock();
	fl = fdo_flow_lookup(t, cookie);
	if (fl && fl->hw_backed && fl->generation == generation &&
	    fl->fe_token == fe_token) {
		u32 rx_ifindex, tx_ifindex, phys_iif, phys_oif;
		u64 d_prim_pkts = 0, d_prim_bytes = 0;
		u64 d_peer_pkts[FDO_MAX_BOND_PEERS] = {};
		u64 d_peer_bytes[FDO_MAX_BOND_PEERS] = {};

		fdo_flow_set_hw_stats(fl, hw_pkts, hw_bytes,
				      d_packets, d_bytes);
		if (key.n_bond_peers) {
			if (prim_pkts >= fl->primary_reported_packets) {
				d_prim_pkts = prim_pkts - fl->primary_reported_packets;
				d_prim_bytes = prim_bytes > fl->primary_reported_bytes ?
					       prim_bytes - fl->primary_reported_bytes : 0;
				fl->primary_reported_packets = prim_pkts;
				fl->primary_reported_bytes = prim_bytes;
			}
			for (i = 0; i < key.n_bond_peers && i < FDO_MAX_BOND_PEERS; i++) {
				if (peer_pkts[i] >= fl->bond_peer_reported_packets[i]) {
					d_peer_pkts[i] = peer_pkts[i] -
							 fl->bond_peer_reported_packets[i];
					d_peer_bytes[i] = peer_bytes[i] >
							  fl->bond_peer_reported_bytes[i] ?
							  peer_bytes[i] -
							  fl->bond_peer_reported_bytes[i] : 0;
					fl->bond_peer_reported_packets[i] = peer_pkts[i];
					fl->bond_peer_reported_bytes[i] = peer_bytes[i];
				}
			}
		}
		rx_ifindex = fl->key.iif;
		tx_ifindex = fl->oif;
		phys_iif = fl->key.phys_iif ? fl->key.phys_iif : rx_ifindex;
		phys_oif = fl->key.oif_phys_ifindex ?
			   fl->key.oif_phys_ifindex : tx_ifindex;
		rcu_read_unlock();

		/*
		 * Design 2 + Tier 1.2: attribute offloaded deltas to BOTH the
		 * physical DPAA port(s) AND any distinct logical upper netdevs
		 * (802.1Q VLAN vifs, PPPoE sessions, IRB bridge/SVI). Bond
		 * masters are never directly credited because bond_get_stats()
		 * already sums slave dev_get_stats().
		 */
		if (!key.in_xfrm_id) {
			if (key.n_bond_peers) {
				fdo_port_stats_add(phys_iif, d_prim_pkts,
						   d_prim_bytes, 0, 0);
				for (i = 0; i < key.n_bond_peers &&
					    i < FDO_MAX_BOND_PEERS; i++)
					fdo_port_stats_add(key.bond_peer_iifs[i],
							   d_peer_pkts[i],
							   d_peer_bytes[i], 0, 0);
			} else {
				fdo_port_stats_add(phys_iif, *d_packets,
						   *d_bytes, 0, 0);
			}
			if (rx_ifindex && rx_ifindex != phys_iif)
				fdo_port_stats_add(rx_ifindex, *d_packets,
						   *d_bytes, 0, 0);
			if (key.logical_iif && key.logical_iif != phys_iif &&
			    key.logical_iif != rx_ifindex)
				fdo_port_stats_add(key.logical_iif, *d_packets,
						   *d_bytes, 0, 0);
			if (key.br_iif && key.br_iif != phys_iif &&
			    key.br_iif != rx_ifindex)
				fdo_port_stats_add(key.br_iif, *d_packets,
						   *d_bytes, 0, 0);
			if ((key.vlan_edit_flags & FDO_VLANF_PPPOE_STRIP) &&
			    key.pppoe_session.session_ifindex > 0) {
				u64 hdr = *d_packets *
					  (22U + (key.pppoe_session.vid ? 4U : 0U));
				u64 pbytes = *d_bytes > hdr ? *d_bytes - hdr : *d_bytes;

				fdo_port_stats_add(key.pppoe_session.session_ifindex,
						   *d_packets, pbytes, 0, 0);
			}
		}
		fdo_port_stats_add(phys_oif, 0, 0, *d_packets, *d_bytes);
		if (tx_ifindex && tx_ifindex != phys_oif)
			fdo_port_stats_add(tx_ifindex, 0, 0, *d_packets, *d_bytes);
		if (key.br_oif && key.br_oif != phys_oif &&
		    key.br_oif != tx_ifindex)
			fdo_port_stats_add(key.br_oif, 0, 0, *d_packets, *d_bytes);
		if (key.nh_ifindex && key.nh_ifindex != phys_oif &&
		    key.nh_ifindex != tx_ifindex && key.nh_ifindex != key.br_oif) {
			struct net_device *nhd;
			bool credit_nh = false;

			rcu_read_lock();
			nhd = dev_get_by_index_rcu(&init_net, key.nh_ifindex);
			if (nhd && !netif_is_bond_master(nhd))
				credit_nh = true;
			rcu_read_unlock();
			if (credit_nh)
				fdo_port_stats_add(key.nh_ifindex, 0, 0,
						   *d_packets, *d_bytes);
		}
		if ((key.vlan_edit_flags & FDO_VLANF_PPPOE_INSERT) &&
		    key.pppoe_session.session_ifindex > 0) {
			u64 hdr = *d_packets *
				  (22U + (key.pppoe_session.vid ? 4U : 0U));
			u64 pbytes = *d_bytes > hdr ? *d_bytes - hdr : *d_bytes;

			fdo_port_stats_add(key.pppoe_session.session_ifindex,
					   0, 0, *d_packets, pbytes);
		}
		/* Adaptive RX alignment: bytes per ingress port and edit class. */
		if (!key.in_xfrm_id) {
			if (key.n_bond_peers) {
				fdo_align_account(port_id, key.vlan_edit_flags,
						  d_prim_bytes);
				for (i = 0; i < key.n_bond_peers &&
					    i < FDO_MAX_BOND_PEERS; i++)
					fdo_align_account(key.bond_peer_pids[i],
							  key.vlan_edit_flags,
							  d_peer_bytes[i]);
			} else {
				fdo_align_account(port_id, key.vlan_edit_flags,
						  *d_bytes);
			}
		}
		return true;
	}
	rcu_read_unlock();
	return false;
}

static int fdo_flow_offload_stats(struct flow_cls_offload *f)
{
	struct fdo_flow_table *t = fdo_flow_default_table();
	u64 packets = 0, bytes = 0, last_seen_ns = 0;
	u64 d_packets = 0, d_bytes = 0;
	bool is_hw_backed = false, refreshed;
	int rc;

	if (!t)
		return -EOPNOTSUPP;

	/*
	 * T-M8-3: for a HW-backed flow, pull the silicon counters into the
	 * cached absolute stats (for `dump-flows`/`get-flow`) and get back the
	 * per-poll DELTA to feed the nft flowtable's ACCUMULATING
	 * flow_stats_update(). For a software-fallback flow (no silicon
	 * record) the cached fdo_flow.stats already carry SW-path counters, so
	 * fall back to reporting those.
	 */
	refreshed = fdo_fe_flow_refresh_hw_stats(t, (u64)f->cookie,
						 &d_packets, &d_bytes,
						 &is_hw_backed);

	rc = fdo_flow_get_stats(t, (u64)f->cookie,
				&packets, &bytes, &last_seen_ns);
	if (rc)
		return rc;

	if (!is_hw_backed) {
		/* SW-fallback: no per-poll HW delta exists. Report the cached
		 * absolute totals (legacy behaviour; these are the SW-path
		 * counts maintained by fdo_flow_update_stats). */
		d_packets = packets;
		d_bytes = bytes;
	} else if (!refreshed) {
		/* HW-backed but the silicon read missed this poll (transient):
		 * keepalive only, no counter delta. */
		d_packets = 0;
		d_bytes = 0;
	}

	/*
	 * PR14z3 (2026-05-19): keep offloaded flows alive against the
	 * netfilter flowtable's idle-timeout sweeper.
	 *
	 * Root cause of the PR14z2 throughput regression (0.941 Gbps /
	 * 2.08% CPU on the M2 gate): once a cookie is successfully
	 * installed in silicon, ALL data-plane packets bypass the kernel
	 * and never touch nf_flow_table_lookup(). The flowtable code in
	 * net/netfilter/nf_flow_table_core.c uses `flow->timeout` —
	 * driven exclusively by `flow_stats_update(..., lastused, ...)`
	 * — to decide when to garbage-collect the entry. With no SW
	 * packets and fdo_flow_update_stats() never invoked from the
	 * production datapath (it's only called from selftests, see
	 * grep), `last_seen_ns` stays frozen at install time. The
	 * sweeper then runs (~every 30 s on the established-flow path),
	 * sees `lastused` lagging by >30 s, calls flow_offload_teardown()
	 * → FLOW_CLS_DESTROY arrives, fdo_flow_offload_destroy() removes
	 * the silicon entry, and the next packet of the same conntrack
	 * gets re-offered as FLOW_CLS_REPLACE. The PR14r dedup logic
	 * blocks the re-install because the cookie pointer recycled
	 * from slab matches one still in our rhashtable for ~1 RCU
	 * grace period. Result: install→destroy→reinstall-blocked churn
	 * at ~1 Hz, traffic falls to slow path, throughput collapses to
	 * single-core forward rate.
	 *
	 * Fix: report `jiffies` (the kernel-time the flowtable code
	 * actually compares against, see nf_flow_offload_gc_step()) as
	 * the lastused value. As long as the HW slot still holds this
	 * cookie — and we know it does because fdo_flow_get_stats() just
	 * returned 0 — the flow IS alive, regardless of whether we can
	 * read a packet counter back from FMan PCD CC. The kernel
	 * flowtable interprets this as a refresh and re-arms the timer.
	 *
	 * Side-note on units: the prior code passed last_seen_ns
	 * (nanoseconds, from ktime_get_ns()) as `lastused`, but the
	 * flow_stats_update() lastused parameter is documented in
	 * jiffies (see include/net/flow_offload.h and the call sites
	 * in mlx5/mlxsw/sfc drivers). Even if fdo_flow_update_stats()
	 * were wired into a polling loop, the unit was wrong. Passing
	 * `jiffies` directly is both semantically correct and decouples
	 * keep-alive from per-flow HW counter polling (which we will
	 * still want eventually for accurate Gbps reporting via
	 * `nft list flowtable`, but is orthogonal to M2 gate pass).
	 */
	/*
	 * Idle aging (2026-10-06): the unconditional jiffies keep-alive above
	 * predates per-flow silicon counters (T-M8-3) and kept every offloaded
	 * flow alive forever -- conntrack and the ehash table grew by every
	 * connection ever offloaded (churn gate: 2074 -> 4518 records in 41
	 * cycles, none freed after idle). Now that the silicon delta is real,
	 * refresh only on observed activity, like mlx5/mtk/sfc: a HW-backed
	 * flow with a successful read and zero new packets reports lastused 0
	 * (no timeout extension) and the flowtable tears it down after its
	 * normal idle timeout. A missed read or a SW-fallback flow keeps the
	 * old keep-alive.
	 */
	{
		unsigned long lastused = jiffies;

		if (is_hw_backed && refreshed && !d_packets)
			lastused = 0;
		/* Silicon saw this flow's packets: same evidence the kernel's
		 * UDP tracker needs to mark it assured (early_drop protection). */
		if (is_hw_backed && refreshed && d_packets)
			fdo_flow_cookie_assure_udp((unsigned long)f->cookie);

		/* flow_stats_update() ACCUMULATES; cumulative silicon totals
		 * must never be passed directly. d_* is current minus the
		 * previous poll's per-flow baseline (or current after a
		 * silicon record reset). */
		flow_stats_update(&f->stats, d_bytes, d_packets, 0, lastused,
				  FLOW_ACTION_HW_STATS_DELAYED);
	}
	return 0;
}

/*
 * The single flow_block_cb consumed by both nf_flow_table and tc-flower.
 *
 * PR14o instrumentation: emit a ratelimited pr_info on first entry per
 * netdev so a production build with no dyndbg still proves whether our
 * cb is being invoked at all. The M2 verification on 2026-05-17 showed
 * BIND events firing but no REPLACE events — this trace is what we need
 * to confirm whether nf_flow_table_offload reaches us or silently aborts
 * in nf_flow_offload_alloc().
 */
/*
 * S7 (plans/FDO-FLOW-SCALING-PLAN.md): decide REPLACE/DESTROY for a cookie FDO has
 * never installed without fdo_flow_lifecycle_lock. Under a flood of short flows with
 * offload_delay_ms set, every flow cost two lock round trips with no hardware work
 * (.185, 20k new flows/s: ~34 % CPU in the delete jobs, the destroy handler and mutex
 * spinning).
 *
 * A cookie is unknown when it has no flow, no generation (live or tombstoned) and no
 * owner entry; the route/VLAN/PPPoE flush releases the generation but keeps the owner
 * entry, so the owner entry must be part of the test. Only a REPLACE in the cookie's
 * own flowtable work item creates any of the three; every other context only removes
 * state, and nf_flowtable runs at most one work item per flow (NF_FLOW_PENDING) and
 * does not free or reuse the flow (its tuple address is the cookie) before its DESTROY
 * completes. So "unknown" stays true until the caller acts, and the results equal the
 * locked path's for an unknown cookie (independent review 2026-11-13).
 */
static bool fdo_flow_cookie_unknown(struct fdo_flow_table *t, unsigned long cookie)
{
	bool known;

	rcu_read_lock();
	known = fdo_flow_lookup(t, (u64)cookie) != NULL;
	rcu_read_unlock();
	return !known && !fdo_flow_gen_current(t, (u64)cookie) &&
	       !xa_load(&fdo_flow_owner_block, cookie);
}

/* REPLACE: true = reject with -EAGAIN without the lock (too young, or below the
 * S6 volume). fdo_offload_too_young() stores the first-seen timestamp, so it runs
 * only after every other condition; anything else (admitted, gates off, retained
 * owner, unbound) takes the locked path. */
static bool fdo_flow_replace_deferred_unlocked(void *cb_priv,
					       struct flow_cls_offload *f)
{
	struct fdo_flow_table *t = fdo_flow_default_table();

	return t && cb_priv &&
	       (READ_ONCE(fdo_offload_delay_ms) || READ_ONCE(fdo_offload_flood_rate) ||
		READ_ONCE(fdo_offload_min_packets) || READ_ONCE(fdo_offload_min_bytes)) &&
	       fdo_flow_block_priv_bound(cb_priv) &&
	       fdo_flow_cookie_unknown(t, f->cookie) &&
	       (fdo_offload_too_young(f->cookie) || fdo_offload_too_small(f->cookie));
}

/* DESTROY: true = done (first-seen erased, whatever the current delay), return 0. */
static bool fdo_flow_destroy_unknown_unlocked(struct flow_cls_offload *f)
{
	struct fdo_flow_table *t = fdo_flow_default_table();

	if (!t || !fdo_flow_cookie_unknown(t, f->cookie))
		return false;
	xa_erase(&fdo_offload_first_seen, f->cookie);
	return true;
}

/*
 * S8(3): skip egress-side echo REPLACE deliveries before taking
 * fdo_flow_lifecycle_lock or parsing keys/actions. On a multi-port flowtable
 * every REPLACE is broadcast to every bound member port, so (N - 1) / N of
 * callbacks are echoes whose block dev does not match META.ingress_ifindex
 * (or its physical lower for a VLAN vif). Preserve F-291 by falling through
 * to the locked path if the cookie has an unsettled owner.
 */
static bool fdo_flow_cookie_unsettled(struct fdo_flow_table *t,
				      unsigned long cookie)
{
	struct fdo_flow *existing;
	u64 existing_gen = 0;

	if (!t)
		return false;
	rcu_read_lock();
	existing = fdo_flow_lookup(t, (u64)cookie);
	if (existing)
		existing_gen = existing->generation;
	rcu_read_unlock();
	return existing && !fdo_flow_gen_is_current(t, (u64)cookie,
						    existing_gen);
}

static bool fdo_flow_replace_echo_unlocked(struct net_device *dev,
					   struct flow_cls_offload *f)
{
	struct flow_rule *rule;
	struct flow_match_meta mm;
	struct net_device *my_phys, *ti, *ti_phys;
	int meta_iif;
	bool same_port;

	if (!dev || !f)
		return false;
	rule = flow_cls_offload_flow_rule(f);
	if (!rule || !flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_META))
		return false;
	flow_rule_match_meta(rule, &mm);
	if (!mm.key || !mm.mask ||
	    !(mm.key->ingress_ifindex & mm.mask->ingress_ifindex))
		return false;
	meta_iif = mm.key->ingress_ifindex;
	if (meta_iif <= 0 || dev->ifindex == meta_iif)
		return false;

	my_phys = is_vlan_dev(dev) ? vlan_dev_real_dev(dev) : dev;
	if (my_phys->ifindex == meta_iif)
		return false;
	ti = dev_get_by_index(&init_net, meta_iif);
	ti_phys = ti && is_vlan_dev(ti) ? vlan_dev_real_dev(ti) : ti;
	same_port = ti_phys && ti_phys->ifindex == my_phys->ifindex;
	if (ti)
		dev_put(ti);
	if (same_port)
		return false;

	fdo_pr_dbg("flow_offload: REPLACE skip egress-side echo cookie=0x%lx dev=%s (meta iif=%d — true ingress installs)\n",
		   f->cookie, netdev_name(dev), meta_iif);
	return true;
}

static void fdo_flow_owner_forget_settled(u64 cookie)
{
	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	if (!fdo_flow_gen_current(fdo_flow_default_table(), cookie))
		xa_erase(&fdo_flow_owner_block, (unsigned long)cookie);
}

/*
 * Record the owning block before REPLACE can publish anything, so an
 * accepted cookie is never untracked; a REPLACE that cannot be tracked
 * stays in software. An UNBIND clears priv->bound before taking the
 * lifecycle lock, so a REPLACE racing the unbind either completes (and is
 * withdrawn by it) or declines here.
 */
static int fdo_flow_owned_replace(void *cb_priv, struct net_device *dev,
				  struct flow_cls_offload *f)
{
	struct fdo_flow_block_priv *p = cb_priv;
	unsigned long cookie = f->cookie;
	bool fresh;
	int rc;

	lockdep_assert_held(&fdo_flow_lifecycle_lock);
	/* KUnit dispatches without a block; there is nothing to unbind. */
	if (!p)
		return fdo_flow_offload_replace(dev, f);
	if (!fdo_flow_block_priv_bound(p))
		return -EOPNOTSUPP;
	rc = xa_insert(&fdo_flow_owner_block, cookie, xa_mk_value(p->id),
		       GFP_KERNEL);
	if (rc && rc != -EBUSY)
		return -EOPNOTSUPP;
	fresh = !rc;
	rc = fdo_flow_offload_replace(dev, f);
	if (!rc || rc == -EINPROGRESS) {
		if (!fresh)
			xa_store(&fdo_flow_owner_block, cookie,
				 xa_mk_value(p->id), GFP_KERNEL);
	} else if (fresh) {
		fdo_flow_owner_forget_settled((u64)cookie);
	}
	return rc;
}

/*
 * Withdraw every cookie accepted through the block being unbound, plus any
 * orphan left by an earlier unbind. Withdrawal uses the DESTROY path, so a
 * failure keeps the flow tombstoned with its FE record and the cookie is
 * kept as an orphan for the next attempt.
 */
static void fdo_flow_block_withdraw(struct fdo_flow_block_priv *p)
{
	struct flow_cls_offload f = {};
	unsigned int withdrawn = 0, orphaned = 0;
	unsigned long cookie;
	void *entry;
	int rc;

	mutex_lock(&fdo_flow_lifecycle_lock);
	xa_for_each(&fdo_flow_owner_block, cookie, entry) {
		u64 owner = xa_to_value(entry);

		if (owner != p->id && owner != FDO_FLOW_OWNER_ORPHAN)
			continue;
		f.cookie = cookie;
		rc = fdo_flow_offload_destroy(&f);
		if (!rc && !fdo_flow_gen_current(fdo_flow_default_table(),
						 (u64)cookie)) {
			xa_erase(&fdo_flow_owner_block, cookie);
			withdrawn++;
			continue;
		}
		xa_store(&fdo_flow_owner_block, cookie,
			 xa_mk_value(FDO_FLOW_OWNER_ORPHAN), GFP_KERNEL);
		orphaned++;
	}
	mutex_unlock(&fdo_flow_lifecycle_lock);
	if (orphaned)
		pr_warn("fdo: flow_offload: UNBIND %s withdrew %u flow(s); %u unsettled flow(s) retained as orphans\n",
			netdev_name(p->dev), withdrawn, orphaned);
	else if (withdrawn)
		pr_info("fdo: flow_offload: UNBIND %s withdrew %u flow(s)\n",
			netdev_name(p->dev), withdrawn);
}

int fdo_flow_offload_setup_tc_block_cb(enum tc_setup_type type, void *type_data,
				       void *cb_priv)
{
	struct flow_cls_offload *f = type_data;
	struct net_device *dev = fdo_flow_block_priv_dev(cb_priv);
	int rc;

	/*
	 * TC_SETUP_CLSMATCHALL is owned by the DPAA1 ingress-policer block
	 * handler (board patch 0104 dpaa_setup_tc_block_cb). Both that cb and
	 * this FDO flow-offload cb are registered on the same ingress tcf
	 * block; when a 'tc ... matchall action police' filter is added the tc
	 * core fans TC_SETUP_CLSMATCHALL out to every registered cb. Decline it
	 * silently here so the policer cb is the one that returns success —
	 * otherwise this cb's -EOPNOTSUPP + a noisy warn is the only verdict
	 * the core sees and the hardware policer never installs (skip_sw ->
	 * EOPNOTSUPP). See 2026-08-23 policer root-cause.
	 */
	if (type == TC_SETUP_CLSMATCHALL)
		return -EOPNOTSUPP;

	if (type != TC_SETUP_CLSFLOWER) {
		pr_warn_ratelimited("fdo: flow_offload: unexpected tc_setup_type=%u (expected CLSFLOWER)\n",
				    type);
		return -EOPNOTSUPP;
	}

	switch (f->command) {
	case FLOW_CLS_REPLACE:
		fdo_pr_dbg("flow_offload: cb invoked REPLACE cookie=0x%lx dev=%s\n",
			   f->cookie, dev ? netdev_name(dev) : "?");
		if (fdo_flow_replace_echo_unlocked(dev, f) &&
		    !fdo_flow_cookie_unsettled(fdo_flow_default_table(),
					       f->cookie))
			return -EOPNOTSUPP;	/* S8: non-ingress echo */
		if (fdo_flow_replace_deferred_unlocked(cb_priv, f)) {
			fdo_fallback_inc(FDO_FALLBACK_ADMISSION_GATE);
			return -EAGAIN;	/* S7: never-installed, too young */
		}
		mutex_lock(&fdo_flow_lifecycle_lock);
		rc = fdo_flow_owned_replace(cb_priv, dev, f);
		mutex_unlock(&fdo_flow_lifecycle_lock);
		return rc;
	case FLOW_CLS_DESTROY:
		fdo_pr_dbg("flow_offload: cb invoked DESTROY cookie=0x%lx\n",
			   f->cookie);
		if (fdo_flow_destroy_unknown_unlocked(f))
			return 0;	/* S7: never installed */
		mutex_lock(&fdo_flow_lifecycle_lock);
		rc = fdo_flow_offload_destroy(f);
		if (!rc)
			fdo_flow_owner_forget_settled((u64)f->cookie);
		mutex_unlock(&fdo_flow_lifecycle_lock);
		return rc;
	case FLOW_CLS_STATS:
		/* STATS fires once per refresh interval per flow; keep at
		 * dbg level to avoid spam. */
		return fdo_flow_offload_stats(f);
	default:
		pr_warn_ratelimited("fdo: flow_offload: unexpected flow_cls command=%u\n",
				    f->command);
		return -EOPNOTSUPP;
	}
}
EXPORT_SYMBOL_GPL(fdo_flow_offload_setup_tc_block_cb);

/* ------------------------------------------------------------------------- */
/* Priority 1: SW flowtable match helpers + policy revocation state machine   */
/* ------------------------------------------------------------------------- */

static bool fdo_devchg_sw_match(const struct flow_offload *flow, void *data)
{
	unsigned int dir;

	if (fdo_devchg_snap_all)
		return true;
	for (dir = 0; dir < FLOW_OFFLOAD_DIR_MAX; dir++) {
		const struct flow_offload_tuple *t = &flow->tuplehash[dir].tuple;
		struct dst_entry *dst;

		if (fdo_devchg_hit((u32)t->iifidx))
			return true;
		if (t->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT &&
		    (fdo_devchg_hit(t->out.ifidx) ||
		     fdo_devchg_hit(fdo_tuple_hw_ifindex(t))))
			return true;
		if ((t->xmit_type == FLOW_OFFLOAD_XMIT_NEIGH ||
		     t->xmit_type == FLOW_OFFLOAD_XMIT_XFRM) &&
		    fdo_devchg_hit(t->ifidx))
			return true;
		dst = READ_ONCE(t->dst_cache);
		if (dst) {
			struct net_device *d = dst_dev_rcu(dst);

			if (d && fdo_devchg_hit((u32)d->ifindex))
				return true;
		}
	}
	return false;
}

static bool fdo_fdbchg_sw_match(const struct flow_offload *flow, void *data)
{
	unsigned int dir, i;

	for (dir = 0; dir < FLOW_OFFLOAD_DIR_MAX; dir++) {
		const struct flow_offload_tuple *t = &flow->tuplehash[dir].tuple;

		if (t->xmit_type != FLOW_OFFLOAD_XMIT_DIRECT)
			continue;
		if (fdo_fdbchg_snap_all && !is_zero_ether_addr(t->out.h_dest))
			return true;
		for (i = 0; i < fdo_fdbchg_snap_n; i++) {
			const struct fdo_fdbchg *c = &fdo_fdbchg_snap[i];

			if (ether_addr_equal(c->addr, t->out.h_dest) &&
			    (!c->ifindex || (u32)c->ifindex != fdo_tuple_hw_ifindex(t)))
				return true;
		}
	}
	return false;
}

static bool fdo_fibchg_sw_match(const struct flow_offload *flow, void *data)
{
	unsigned int dir, i;

	if (fdo_fibchg_snap_all)
		return true;
	for (dir = 0; dir < FLOW_OFFLOAD_DIR_MAX; dir++) {
		struct flow_offload_tuple *t =
			(struct flow_offload_tuple *)&flow->tuplehash[dir].tuple;
		u8 l3;
		const u8 *src, *dst;

		if (!nf_flow_dst_check(t))
			return true;
		if (t->l3proto == NFPROTO_IPV4) {
			l3 = FDO_FLOW_L3_IPV4;
			src = (const u8 *)&t->src_v4;
			dst = (const u8 *)&t->dst_v4;
		} else if (t->l3proto == NFPROTO_IPV6) {
			l3 = FDO_FLOW_L3_IPV6;
			src = (const u8 *)&t->src_v6;
			dst = (const u8 *)&t->dst_v6;
		} else {
			continue;
		}
		for (i = 0; i < fdo_fibchg_snap_n; i++) {
			const struct fdo_fibchg_pfx *p = &fdo_fibchg_snap[i];

			if (fdo_fibchg_pfx_match(p, l3, dst) ||
			    fdo_fibchg_pfx_match(p, l3, src))
				return true;
		}
	}
	return false;
}

struct fdo_neigh_sw_ctx {
	int ifindex;
	u8 l3_proto;
	const u8 *dst_ip;
	const u8 *new_mac;
	const u8 (*old_macs)[ETH_ALEN];
	unsigned int n_old_macs;
	bool old_mac_overflow;
};

static bool fdo_neigh_sw_match(const struct flow_offload *flow, void *data)
{
	const struct fdo_neigh_sw_ctx *ctx = data;
	unsigned int dir, i;

	for (dir = 0; dir < FLOW_OFFLOAD_DIR_MAX; dir++) {
		const struct flow_offload_tuple *t = &flow->tuplehash[dir].tuple;
		struct dst_entry *dst;
		bool dev_hit = false;

		if (t->xmit_type != FLOW_OFFLOAD_XMIT_DIRECT)
			continue;
		if (ether_addr_equal(t->out.h_dest, ctx->new_mac))
			continue;
		if (ctx->ifindex > 0 &&
		    (t->out.ifidx == (u32)ctx->ifindex ||
		     fdo_tuple_hw_ifindex(t) == (u32)ctx->ifindex))
			dev_hit = true;
		/* G5b: plain-bridge IRB DIRECT tuples have out.ifidx and
		 * out.hw_ifidx set to the bridge member port while ARP/ND
		 * events arrive on the bridge master. */
		if (!dev_hit && ctx->ifindex > 0 && fdo_tuple_hw_ifindex(t)) {
			struct net_device *hw_dev =
				dev_get_by_index_rcu(&init_net,
						     fdo_tuple_hw_ifindex(t));

			if (hw_dev && netif_is_bridge_port(hw_dev)) {
				struct net_device *br =
					netdev_master_upper_dev_get_rcu(hw_dev);

				if (br && br->ifindex == ctx->ifindex)
					dev_hit = true;
			}
		}
		if (!dev_hit) {
			dst = READ_ONCE(t->dst_cache);
			if (dst) {
				struct net_device *d = dst_dev_rcu(dst);

				if (d && d->ifindex == ctx->ifindex)
					dev_hit = true;
			}
		}
		if (!dev_hit)
			continue;
		if (ctx->old_mac_overflow || (!ctx->n_old_macs && !ctx->dst_ip))
			return true;
		for (i = 0; i < ctx->n_old_macs; i++)
			if (ether_addr_equal(t->out.h_dest, ctx->old_macs[i]))
				return true;
		if (ctx->dst_ip) {
			if (ctx->l3_proto == FDO_FLOW_L3_IPV4 &&
			    t->l3proto == NFPROTO_IPV4 &&
			    (!memcmp(&t->dst_v4, ctx->dst_ip, 4) ||
			     !memcmp(&t->src_v4, ctx->dst_ip, 4)))
				return true;
			if (ctx->l3_proto == FDO_FLOW_L3_IPV6 &&
			    t->l3proto == NFPROTO_IPV6 &&
			    (!memcmp(&t->dst_v6, ctx->dst_ip, 16) ||
			     !memcmp(&t->src_v6, ctx->dst_ip, 16)))
				return true;
		}
	}
	return false;
}

static void fdo_flow_revoke_neigh_sw(int ifindex, u8 l3_proto,
				     const u8 *dst_ip, const u8 *new_mac,
				     const u8 (*old_macs)[ETH_ALEN],
				     unsigned int n_old_macs,
				     bool old_mac_overflow)
{
	struct fdo_neigh_sw_ctx ctx = {
		.ifindex = ifindex,
		.l3_proto = l3_proto,
		.dst_ip = dst_ip,
		.new_mac = new_mac,
		.old_macs = old_macs,
		.n_old_macs = n_old_macs,
		.old_mac_overflow = old_mac_overflow,
	};

	(void)nf_flow_table_revoke_match(&init_net, fdo_neigh_sw_match, &ctx,
					 false, NULL);
}

static void fdo_flow_pending_drain_all(void)
{
	struct fdo_flow_pending *p, *tmp;

	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		list_del(&p->node);
		fdo_flow_pending_count--;
		kfree(p);
	}
	spin_unlock_bh(&fdo_flow_pending_lock);
}

static unsigned int fdo_fe_orphan_count_get(void)
{
	unsigned int n;

	mutex_lock(&fdo_fe_orphan_lock);
	n = fdo_fe_orphan_count;
	mutex_unlock(&fdo_fe_orphan_lock);
	return n;
}

static int fdo_policy_all_collect(struct fdo_flow *f, void *arg)
{
	return fdo_collect_flush_victim(f, arg);
}

static int fdo_flow_policy_sweep_hw(bool *identity_lost)
{
	unsigned long cookie;
	void *entry;
	int rc;

	mutex_lock(&fdo_flow_lifecycle_lock);
	rc = __fdo_flow_flush_matching(fdo_policy_all_collect,
				       "policy revocation", true,
				       identity_lost);
	xa_for_each(&fdo_flow_owner_block, cookie, entry)
		fdo_flow_owner_forget_settled((u64)cookie);
	mutex_unlock(&fdo_flow_lifecycle_lock);
	return rc;
}

/* Policy revocation and G3 admission fence state (Priority 1, §3.1.1). */
static DEFINE_MUTEX(fdo_policy_revoke_mutex);
static DEFINE_SPINLOCK(fdo_policy_lock);
static u64 fdo_policy_epoch = 1;
static bool fdo_policy_epoch_exhausted;
static unsigned int fdo_policy_fence_depth;
static u8 fdo_policy_revoke_state = FDO_REVOKE_IDLE;
static u32 fdo_policy_unresolved_count;
static u64 fdo_policy_unresolved_seq;
static bool fdo_policy_identity_lost;
static bool fdo_policy_nf_fence_held;
static bool fdo_policy_self_fence_held;
static u64 fdo_g3_fib_epoch;
static u64 fdo_g3_fib_settled;
static u64 fdo_g3_dev_epoch;
static u64 fdo_g3_dev_settled;
static u64 fdo_g3_fdb_epoch;
static u64 fdo_g3_fdb_settled;

static u32 fdo_u32_sat_add(u32 a, u32 b)
{
	return (U32_MAX - a < b) ? U32_MAX : (a + b);
}

static void fdo_policy_bump_epoch_locked(void)
{
	if (fdo_policy_epoch == U64_MAX)
		fdo_policy_epoch_exhausted = true;
	else
		fdo_policy_epoch++;
}

static u64 fdo_policy_mark_g3_dirty(enum fdo_g3_subsys subsys)
{
	u64 ep = 0;

	spin_lock_bh(&fdo_policy_lock);
	fdo_policy_bump_epoch_locked();
	switch (subsys) {
	case FDO_G3_FIB:
		if (fdo_g3_fib_epoch == U64_MAX)
			fdo_policy_epoch_exhausted = true;
		else
			fdo_g3_fib_epoch++;
		ep = fdo_g3_fib_epoch;
		break;
	case FDO_G3_DEV:
		if (fdo_g3_dev_epoch == U64_MAX)
			fdo_policy_epoch_exhausted = true;
		else
			fdo_g3_dev_epoch++;
		ep = fdo_g3_dev_epoch;
		break;
	case FDO_G3_FDB:
		if (fdo_g3_fdb_epoch == U64_MAX)
			fdo_policy_epoch_exhausted = true;
		else
			fdo_g3_fdb_epoch++;
		ep = fdo_g3_fdb_epoch;
		break;
	}
	spin_unlock_bh(&fdo_policy_lock);
	return ep;
}

static void fdo_policy_mark_g3_settled(enum fdo_g3_subsys subsys, u64 epoch)
{
	spin_lock_bh(&fdo_policy_lock);
	switch (subsys) {
	case FDO_G3_FIB:
		if (epoch > fdo_g3_fib_settled)
			fdo_g3_fib_settled = epoch;
		break;
	case FDO_G3_DEV:
		if (epoch > fdo_g3_dev_settled)
			fdo_g3_dev_settled = epoch;
		break;
	case FDO_G3_FDB:
		if (epoch > fdo_g3_fdb_settled)
			fdo_g3_fdb_settled = epoch;
		break;
	}
	spin_unlock_bh(&fdo_policy_lock);
}

static void fdo_policy_note_unresolved(u32 count, bool identity_lost)
{
	spin_lock_bh(&fdo_policy_lock);
	fdo_policy_unresolved_seq++;
	if (identity_lost)
		fdo_policy_identity_lost = true;
	if (count)
		fdo_policy_unresolved_count =
			fdo_u32_sat_add(fdo_policy_unresolved_count, count);
	else if (!fdo_policy_unresolved_count)
		fdo_policy_unresolved_count = 1;
	fdo_policy_revoke_state = FDO_REVOKE_UNRESOLVED;
	spin_unlock_bh(&fdo_policy_lock);
}

static bool fdo_policy_g3_dirty_locked(void)
{
	return fdo_g3_fib_settled != fdo_g3_fib_epoch ||
	       fdo_g3_dev_settled != fdo_g3_dev_epoch ||
	       fdo_g3_fdb_settled != fdo_g3_fdb_epoch;
}

static int fdo_policy_epoch_snapshot(u64 *epoch_out)
{
	int rc = 0;

	spin_lock_bh(&fdo_policy_lock);
	if (fdo_policy_epoch_exhausted)
		rc = -EOVERFLOW;
	else if (fdo_policy_revoke_state == FDO_REVOKE_UNRESOLVED ||
		 fdo_policy_unresolved_count || fdo_policy_identity_lost)
		rc = -EBUSY;
	else if (fdo_policy_fence_depth || fdo_policy_g3_dirty_locked())
		rc = -EAGAIN;
	else if (epoch_out)
		*epoch_out = fdo_policy_epoch;
	spin_unlock_bh(&fdo_policy_lock);
	return rc;
}

static bool fdo_policy_epoch_is_current(u64 epoch)
{
	bool ok;

	if (!epoch)
		return false;
	spin_lock_bh(&fdo_policy_lock);
	ok = !fdo_policy_epoch_exhausted &&
	     fdo_policy_revoke_state != FDO_REVOKE_UNRESOLVED &&
	     !fdo_policy_unresolved_count &&
	     !fdo_policy_identity_lost &&
	     !fdo_policy_fence_depth &&
	     !fdo_policy_g3_dirty_locked() &&
	     epoch == fdo_policy_epoch;
	spin_unlock_bh(&fdo_policy_lock);
	return ok;
}

void fdo_policy_get_telemetry(u64 *epoch, u8 *state, u32 *unresolved)
{
	spin_lock_bh(&fdo_policy_lock);
	if (epoch)
		*epoch = fdo_policy_epoch;
	if (state)
		*state = fdo_policy_revoke_state;
	if (unresolved)
		*unresolved = fdo_policy_unresolved_count;
	spin_unlock_bh(&fdo_policy_lock);
}
EXPORT_SYMBOL_GPL(fdo_policy_get_telemetry);

/*
 * Explicit NAT-preserving L3 policy revocation (FDO_CMD_FLUSH_FLOWS).
 * Fences SW+HW admission, drains deferred replay, tears down all flowtable
 * entries (preserving conntrack + NAT), sweeps remaining routed FDO owners,
 * including WireGuard and routed multicast,
 * and reports RETIRED only when both directions and all in-flight work have
 * settled with zero orphans. Any failure or unrecoverable orphan transitions
 * to sticky UNRESOLVED with admission kept fenced (never falsely claims
 * CONTAINED). L2 bridge FDB records in fdo_bridge.c are outside L3 flowtable
 * scope.
 */
int fdo_flow_policy_revoke(void)
{
	struct fdo_flow_table *t = fdo_flow_default_table();
	unsigned int ft_unresolved = 0, orphans;
	u64 fib_ep, dev_ep, fdb_ep, unres_seq;
	int hw_cnt;
	u32 rem_hw, unresolved;
	bool sweep_identity_lost = false, exhausted, sticky_id_lost;
	bool concurrent_unresolved;
	int ft_rc, sweep_rc, wgfp_rc, mc_rc, natpt_rc = 0;

	mutex_lock(&fdo_policy_revoke_mutex);

	spin_lock_bh(&fdo_policy_lock);
	fdo_policy_bump_epoch_locked();
	if (fdo_policy_revoke_state != FDO_REVOKE_UNRESOLVED)
		fdo_policy_revoke_state = FDO_REVOKE_FENCED;
	if (!fdo_policy_self_fence_held) {
		fdo_policy_fence_depth++;
		fdo_policy_self_fence_held = true;
	}
	fib_ep = fdo_g3_fib_epoch;
	dev_ep = fdo_g3_dev_epoch;
	fdb_ep = fdo_g3_fdb_epoch;
	unres_seq = fdo_policy_unresolved_seq;
	spin_unlock_bh(&fdo_policy_lock);

	if (!fdo_policy_nf_fence_held) {
		nf_flow_table_fence_begin();
		fdo_policy_nf_fence_held = true;
	}

	/* Drain any in-flight nft_flow_offload_eval() -> flow_offload_add(). */
	synchronize_rcu();
	fdo_flow_pending_drain_all();

	ft_rc = nf_flow_table_revoke_all(&init_net, true, &ft_unresolved);
	sweep_rc = fdo_flow_policy_sweep_hw(&sweep_identity_lost);
	wgfp_rc = dpaa_wgfp_policy_revoke();
	mc_rc = fdo_mc_policy_revoke();
#ifdef CONFIG_NET_FDO_DEBUG_FS
	natpt_rc = fdo_natpt_del();
#endif
	orphans = fdo_fe_orphan_count_get();
	hw_cnt = t ? atomic_read(&t->num_hw_backed) : 0;
	rem_hw = hw_cnt > 0 ? (u32)hw_cnt : 0;

	spin_lock_bh(&fdo_policy_lock);
	if (sweep_identity_lost || sweep_rc == -ESTALE || sweep_rc == -ENOENT)
		fdo_policy_identity_lost = true;
	exhausted = fdo_policy_epoch_exhausted;
	sticky_id_lost = fdo_policy_identity_lost;
	concurrent_unresolved = (fdo_policy_unresolved_seq != unres_seq);

	unresolved = fdo_u32_sat_add((u32)ft_unresolved, rem_hw);
	unresolved = fdo_u32_sat_add(unresolved, (u32)orphans);
	if (ft_rc && !ft_unresolved)
		unresolved = fdo_u32_sat_add(unresolved, 1);
	if (natpt_rc)
		unresolved = fdo_u32_sat_add(unresolved, 1);
	if (sweep_rc && !rem_hw)
		unresolved = fdo_u32_sat_add(unresolved, 1);
	if (wgfp_rc)
		unresolved = fdo_u32_sat_add(unresolved, 1);
	if (mc_rc)
		unresolved = fdo_u32_sat_add(unresolved, 1);
	if ((sticky_id_lost || exhausted || concurrent_unresolved) && !unresolved)
		unresolved = 1;

	if (!unresolved && !sticky_id_lost && !exhausted &&
	    !concurrent_unresolved) {
		/* A clean full SW+HW revocation supersedes any prior G3
		 * non-OOM failure up to the snapshotted epochs, without
		 * masking any newer G3 event that fired during the sweep.
		 */
		if (fib_ep > fdo_g3_fib_settled)
			fdo_g3_fib_settled = fib_ep;
		if (dev_ep > fdo_g3_dev_settled)
			fdo_g3_dev_settled = dev_ep;
		if (fdb_ep > fdo_g3_fdb_settled)
			fdo_g3_fdb_settled = fdb_ep;
		fdo_policy_unresolved_count = 0;
		fdo_policy_revoke_state = FDO_REVOKE_RETIRED;
		if (fdo_policy_self_fence_held) {
			fdo_policy_fence_depth--;
			fdo_policy_self_fence_held = false;
		}
		spin_unlock_bh(&fdo_policy_lock);
		if (fdo_policy_nf_fence_held) {
			nf_flow_table_fence_end();
			fdo_policy_nf_fence_held = false;
		}
		mutex_unlock(&fdo_policy_revoke_mutex);
		return 0;
	}

	if (concurrent_unresolved && fdo_policy_unresolved_count > unresolved)
		unresolved = fdo_policy_unresolved_count;
	fdo_policy_unresolved_count = unresolved;
	fdo_policy_revoke_state = FDO_REVOKE_UNRESOLVED;
	spin_unlock_bh(&fdo_policy_lock);
	pr_err("fdo: policy revocation UNRESOLVED (ft=%u hw=%u orphans=%u ft_rc=%d sweep_rc=%d wgfp_rc=%d mc_rc=%d id_lost=%u exhausted=%u race=%u); admission stays fenced\n",
	       ft_unresolved, rem_hw, orphans, ft_rc, sweep_rc, wgfp_rc,
	       mc_rc, sticky_id_lost, exhausted, concurrent_unresolved);
	mutex_unlock(&fdo_policy_revoke_mutex);
	return -EBUSY;
}
EXPORT_SYMBOL_GPL(fdo_flow_policy_revoke);

static void fdo_policy_revoke_exit(void)
{
	mutex_lock(&fdo_policy_revoke_mutex);
	spin_lock_bh(&fdo_policy_lock);
	if (fdo_policy_self_fence_held) {
		fdo_policy_fence_depth--;
		fdo_policy_self_fence_held = false;
	}
	spin_unlock_bh(&fdo_policy_lock);
	if (fdo_policy_nf_fence_held) {
		nf_flow_table_fence_end();
		fdo_policy_nf_fence_held = false;
	}
	mutex_unlock(&fdo_policy_revoke_mutex);
}
/* End of policy revocation state machine. */

bool fdo_flow_policy_admission_fenced(void)
{
	return READ_ONCE(fdo_policy_fence_depth) > 0 ||
	       READ_ONCE(fdo_policy_revoke_state) == FDO_REVOKE_UNRESOLVED;
}

static bool fdo_ifindex_uses_phys_rcu(u32 idx, int phys_ifindex)
{
	struct net_device *d, *phys;

	if (!idx || phys_ifindex <= 0)
		return false;
	if (idx == (u32)phys_ifindex)
		return true;
	d = dev_get_by_index_rcu(&init_net, idx);
	if (!d)
		return false;
	/* One level at a time: @phys_ifindex may be the S-VLAN of a QinQ vif. */
	while (is_vlan_dev(d)) {
		d = vlan_dev_priv(d)->real_dev;
		if (d->ifindex == phys_ifindex)
			return true;
	}
	if (netif_is_bond_master(d)) {
		phys = dev_get_by_index_rcu(&init_net, phys_ifindex);
		if (phys && netdev_master_upper_dev_get_rcu(phys) == d)
			return true;
	}
	return false;
}

static bool fdo_port_withdraw_sw_match(const struct flow_offload *flow,
				       void *data)
{
	int phys_ifindex = *(const int *)data;
	int dir;

	if (phys_ifindex <= 0)
		return false;
	for (dir = 0; dir < FLOW_OFFLOAD_DIR_MAX; dir++) {
		const struct flow_offload_tuple *t = &flow->tuplehash[dir].tuple;
		struct net_device *dst_dev;

		if (fdo_ifindex_uses_phys_rcu(t->iifidx, phys_ifindex))
			return true;
		if (t->xmit_type == FLOW_OFFLOAD_XMIT_DIRECT &&
		    (fdo_ifindex_uses_phys_rcu(t->out.ifidx, phys_ifindex) ||
		     fdo_ifindex_uses_phys_rcu(fdo_tuple_hw_ifindex(t), phys_ifindex)))
			return true;
		if (t->dst_cache) {
			dst_dev = dst_dev_rcu(t->dst_cache);
			if (dst_dev &&
			    fdo_ifindex_uses_phys_rcu(dst_dev->ifindex,
						      phys_ifindex))
				return true;
		}
	}
	return false;
}

/* Guarded by fdo_flow_lifecycle_lock during fdo_flow_port_withdraw(). */
static u8 fdo_port_withdraw_pid = 0xff;
static int fdo_port_withdraw_ifindex;

static bool fdo_key_has_bond_peer_pid(const struct fdo_flow_key *key, u8 pid)
{
	u8 i;

	if (pid == 0xff)
		return false;
	for (i = 0; i < key->n_bond_peers && i < FDO_MAX_BOND_PEERS; i++)
		if (key->bond_peer_pids[i] == pid)
			return true;
	return false;
}

static bool fdo_key_has_bond_peer_iif(const struct fdo_flow_key *key,
				      int ifindex)
{
	u8 i;

	if (ifindex <= 0)
		return false;
	for (i = 0; i < key->n_bond_peers && i < FDO_MAX_BOND_PEERS; i++)
		if (key->bond_peer_iifs[i] == (u32)ifindex)
			return true;
	return false;
}

static int fdo_port_withdraw_collect(struct fdo_flow *f, void *arg)
{
	bool match = false;

	if (fdo_port_withdraw_pid != 0xff &&
	    (f->key.port_id == fdo_port_withdraw_pid ||
	     fdo_key_has_bond_peer_pid(&f->key, fdo_port_withdraw_pid))) {
		match = true;
	} else if (fdo_port_withdraw_ifindex > 0) {
		rcu_read_lock();
		match = f->key.oif_phys_ifindex == (u32)fdo_port_withdraw_ifindex ||
			f->key.phys_iif == (u32)fdo_port_withdraw_ifindex ||
			fdo_key_has_bond_peer_iif(&f->key,
						  fdo_port_withdraw_ifindex) ||
			fdo_ifindex_uses_phys_rcu(f->key.iif,
						  fdo_port_withdraw_ifindex) ||
			fdo_ifindex_uses_phys_rcu(f->key.logical_iif,
						  fdo_port_withdraw_ifindex) ||
			fdo_ifindex_uses_phys_rcu(f->oif,
						  fdo_port_withdraw_ifindex) ||
			fdo_ifindex_uses_phys_rcu(f->key.nh_ifindex,
						  fdo_port_withdraw_ifindex) ||
			f->key.tnl_ifindex == (u32)fdo_port_withdraw_ifindex ||
			fdo_ifindex_uses_phys_rcu(f->key.pppoe_session.ifindex,
						  fdo_port_withdraw_ifindex);
		rcu_read_unlock();
	}
	return match ? fdo_collect_flush_victim(f, arg) : 0;
}

static void fdo_flow_pending_drop_port(u8 hw_port_id, int ifindex)
{
	struct fdo_flow_pending *p, *tmp;

	spin_lock_bh(&fdo_flow_pending_lock);
	rcu_read_lock();
	list_for_each_entry_safe(p, tmp, &fdo_flow_pending_list, node) {
		bool match = (hw_port_id != 0xff &&
			      (p->key.port_id == hw_port_id ||
			       fdo_key_has_bond_peer_pid(&p->key, hw_port_id))) ||
			     (ifindex > 0 &&
			      (p->key.oif_phys_ifindex == (u32)ifindex ||
			       p->key.phys_iif == (u32)ifindex ||
			       fdo_key_has_bond_peer_iif(&p->key, ifindex) ||
			       fdo_ifindex_uses_phys_rcu(p->key.iif, ifindex) ||
			       fdo_ifindex_uses_phys_rcu(p->key.logical_iif, ifindex) ||
			       fdo_ifindex_uses_phys_rcu(p->oif, ifindex) ||
			       fdo_ifindex_uses_phys_rcu(p->key.nh_ifindex, ifindex) ||
			       p->key.tnl_ifindex == (u32)ifindex ||
			       fdo_ifindex_uses_phys_rcu(p->key.pppoe_session.ifindex,
							 ifindex)));
		if (!match)
			continue;
		list_del(&p->node);
		fdo_flow_pending_count--;
		kfree(p);
	}
	rcu_read_unlock();
	spin_unlock_bh(&fdo_flow_pending_lock);
}

/*
 * T1(b)/T1(f): synchronously withdraw every SW flowtable entry, deferred
 * pending flow, and FDO hardware flow touching @hw_port_id or @ifindex
 * (including VLAN vifs stacked on @ifindex and PPPoE sessions on it).
 */
int fdo_flow_port_withdraw(u8 hw_port_id, int ifindex)
{
	unsigned int ft_unres = 0;
	bool identity_lost = false;
	int ft_rc = 0, rc;

	fdo_natpt_port_withdraw(hw_port_id, ifindex);
	/* Fence SW flowtable admission and drain in-flight adds across revoke
	 * and HW flush so live traffic on this or a peer port cannot re-admit
	 * matching flows inside patch 155's settle loop (-EBUSY). */
	nf_flow_table_fence_begin();
	synchronize_rcu();
	if (ifindex > 0)
		ft_rc = nf_flow_table_revoke_match(&init_net,
						   fdo_port_withdraw_sw_match,
						   &ifindex, true, &ft_unres);

	mutex_lock(&fdo_flow_lifecycle_lock);
	fdo_flow_pending_drop_port(hw_port_id, ifindex);
	fdo_port_withdraw_pid = hw_port_id;
	fdo_port_withdraw_ifindex = ifindex;
	rc = __fdo_flow_flush_matching(fdo_port_withdraw_collect,
				       "port quiesce", true, &identity_lost);
	fdo_port_withdraw_pid = 0xff;
	fdo_port_withdraw_ifindex = 0;
	mutex_unlock(&fdo_flow_lifecycle_lock);
	nf_flow_table_fence_end();

	if (rc)
		return rc;
	if (identity_lost)
		return -ESTALE;
	if (fdo_flow_has_port_orphan(hw_port_id, ifindex))
		return -EBUSY;
	if (ft_rc)
		return ft_rc;
	if (ft_unres)
		return -EBUSY;
	return 0;
}

bool fdo_flow_has_port_orphan(u8 hw_port_id, int ifindex)
{
	bool blocked;

	(void)hw_port_id;
	(void)ifindex;
	/* Fail closed: any unsettled FE orphan (even on another ingress port)
	 * may target this port's egress TX FQ. */
	mutex_lock(&fdo_fe_orphan_lock);
	blocked = !list_empty(&fdo_fe_orphans);
	mutex_unlock(&fdo_fe_orphan_lock);
	return blocked;
}

/* ------------------------------------------------------------------------- */
/* Public block-bind helper                                                   */
/*                                                                            */
/* PR14j change: no longer calls fdo_hw_port_bind() here.  We register the    */
/* block_cb for every netdev (so we'll see REPLACE / DESTROY / STATS) but     */
/* defer the silicon port-bind to fdo_flow_offload_replace(), which knows    */
/* the actual ingress direction.                                             */
/*                                                                            */
/* PR14n note: kernel 6.18 nft flowtable offload (nf_flow_table_offload.c)   */
/* sets bo->binder_type = FLOW_BLOCK_BINDER_TYPE_CLSACT_INGRESS — there is   */
/* no FLOW_BLOCK_BINDER_TYPE_FT enumerator in this kernel (the value was     */
/* never landed upstream by the time of 6.18).  Both tc-flower and nft       */
/* flowtable therefore arrive with binder_type==CLSACT_INGRESS, so a single  */
/* equality check suffices.  The real PR14n fix is the flow_indr_dev         */
/* registration below — that's what unblocks the nft-flowtable bind path,   */
/* not a binder-type widening.                                                */
/* ------------------------------------------------------------------------- */

static LIST_HEAD(fdo_flow_block_cb_list);

/*
 * PR14z17 (2026-05-22): hoisted from FLOW_CLS_REPLACE function-scope
 * to file scope so the FLOW_BLOCK_UNBIND handler can reset it.
 *
 * `first_pid` latches the first ingress hwport_id observed via the
 * REPLACE path (cmpxchg from 0xff -> pid).  Subsequent REPLACEs on
 * the same pid get tagged FDO_HW_DIR_FWD; any other pid is tagged
 * FDO_HW_DIR_REV.  This is direction-agnostic with respect to
 * physical port wiring — either eth3 or eth4 can be "forward"
 * depending on which iperf stream lands first.
 *
 * On the last FLOW_BLOCK_UNBIND we reset to 0xff so a fresh nft flowtable
 * load can re-latch from scratch (without this, the second nft
 * `add flowtable` cycle in the same module lifetime would inherit
 * the previous session's FWD/REV assignment, mis-routing the bind
 * if the iperf direction was reversed between runs).
 *
 * 0xff = unlatched / no pipeline bound.
 */

static int fdo_flow_offload_setup_tc_common(struct net_device *dev,
					  struct Qdisc *sch,
					  struct flow_block_offload *fbo,
					  void *data,
					  void (*cleanup)(struct flow_block_cb *))
{
	struct fdo_flow_block_priv_entry *e;
	struct fdo_flow_block_priv *priv;
	struct flow_block_cb *block_cb;
	bool dev_bound, any_bound;

	if (!dev || fbo->binder_type != FLOW_BLOCK_BINDER_TYPE_CLSACT_INGRESS)
		return -EOPNOTSUPP;

	fbo->driver_block_list = &fdo_flow_block_cb_list;

	switch (fbo->command) {
	case FLOW_BLOCK_BIND:
		if (flow_block_cb_lookup(fbo->block,
					fdo_flow_offload_setup_tc_block_cb, dev))
			return -EEXIST;

		e = fdo_flow_block_priv_alloc(dev);
		if (!e)
			return -ENOMEM;

		e->priv.indirect = !!cleanup;
		if (cleanup) {
			block_cb = flow_indr_block_cb_alloc(
				fdo_flow_offload_setup_tc_block_cb, dev, &e->priv,
				fdo_flow_block_priv_free, fbo, dev, sch, data,
				NULL, cleanup);
		} else {
			/* Native DPAA callbacks have no provider cleanup hook. */
			if (!try_module_get(THIS_MODULE)) {
				fdo_flow_block_priv_free(&e->priv);
				return -ENODEV;
			}
			e->priv.module_pinned = true;
			block_cb = flow_block_cb_alloc(
				fdo_flow_offload_setup_tc_block_cb,
				dev, &e->priv, fdo_flow_block_priv_free);
		}
		if (IS_ERR(block_cb)) {
			fdo_flow_block_priv_free(&e->priv);
			return PTR_ERR(block_cb);
		}
		flow_block_cb_add(block_cb, fbo);
		list_add_tail(&block_cb->driver_list,
			      &fdo_flow_block_cb_list);
		spin_lock(&fdo_flow_block_priv_lock);
		e->priv.bound = true;
		spin_unlock(&fdo_flow_block_priv_lock);

		pr_info_ratelimited("fdo: flow_offload: BIND %s (dir=%d; PR14j defers KG bind to REPLACE)\n",
				    netdev_name(dev),
				    fdo_flow_offload_classify_dir(dev));
		return 0;

	case FLOW_BLOCK_UNBIND:
		block_cb = flow_block_cb_lookup(
			fbo->block,
			fdo_flow_offload_setup_tc_block_cb,
			dev);
		if (!block_cb)
			return -ENOENT;
		priv = flow_block_cb_priv(block_cb);
		if (priv->indirect)
			flow_indr_block_cb_remove(block_cb, fbo);
		else
			flow_block_cb_remove(block_cb, fbo);
		list_del(&block_cb->driver_list);

		fdo_flow_block_priv_unbind(priv, &dev_bound, &any_bound);
		fdo_flow_block_withdraw(priv);
		if (!dev_bound) {
			u8 pid;
			int prc = fdo_dpaa_get_fman_port_id(dev, &pid);

			if (prc == 0) {
				int urc = fdo_hw_port_unbind(pid);

				if (urc && urc != -ENODEV)
					fdo_pr_warn("flow_offload: UNBIND %s (pid 0x%02x) port-unbind failed: %d\n",
						    netdev_name(dev), pid, urc);
			} else if (prc != -ENODEV && prc != -ERANGE) {
				fdo_pr_dbg("flow_offload: UNBIND port-id resolve(%s) failed: %d\n",
					   netdev_name(dev), prc);
			}
			fdo_port_stats_zero(dev->ifindex);
		}
		if (!any_bound) {
			WRITE_ONCE(fdo_flow_first_pid, 0xff);
			/* nf_tables unbinds before nf_flow_table_free(), so the
			 * DESTROY of a flow still in the age gate reaches no
			 * callback: drop its stamp here, or the entry leaks and a
			 * recycled cookie inherits its age. */
			xa_destroy(&fdo_offload_first_seen);
		}

		fdo_pr_dbg("flow_offload: UNBIND %s\n",
			   netdev_name(dev));
		return 0;

	default:
		return -EOPNOTSUPP;
	}
}

int fdo_flow_offload_setup_tc(struct net_device *dev,
			      struct flow_block_offload *fbo)
{
	return fdo_flow_offload_setup_tc_common(dev, NULL, fbo, NULL, NULL);
}
EXPORT_SYMBOL_GPL(fdo_flow_offload_setup_tc);

/* ------------------------------------------------------------------------- */
/* PR14n: flow_indr_dev callback for nft-flowtable bind                       */
/*                                                                            */
/* nft flowtables with `flags offload` deliver their FLOW_BLOCK_BIND through  */
/* the flow_indr_dev_register() path (see net/core/flow_offload.c             */
/* flow_indr_dev_setup_offload()), NOT through ndo_setup_tc().  Without a    */
/* registered indr callback fdo.ko never sees the bind and the kernel falls  */
/* back to the SW flowtable fast path (~6 Gbps / 60% CPU on LS1046A).        */
/*                                                                            */
/* The indr core invokes our callback once per (netdev, flowtable) pair when */
/* the userspace `nft flow add` -> nf_flow_table_offload_setup() machinery   */
/* arrives.  We accept any netdev the indr core hands us and dispatch         */
/* TC_SETUP_BLOCK + TC_SETUP_FT to the same fdo_flow_offload_setup_tc()       */
/* helper.  The binder-type widening for FT was done above (PR14n change to   */
/* fdo_flow_offload_setup_tc).                                                */
/*                                                                            */
/* Filtering by netdev: rather than maintaining a separate "is this our      */
/* netdev" predicate (the bnxt / mlx5 / nfp drivers each carry a private one */
/* keyed on their tunnel-device type), we let the per-flow REPLACE handler   */
/* self-filter.  In practice the indr core only reaches us when nft has      */
/* matched a device whose flowtable is bound, so the check is rarely         */
/* exercised; when it is, fdo_flow_offload_setup_tc silently no-ops on a     */
/* non-dpaa netdev because the per-block priv allocation succeeds but the    */
/* block_cb's REPLACE handler then fails to resolve the ingress BMI port id  */
/* (-ENODEV) and the flow stays SW-only (same graceful degradation as PR14j  */
/* ingress-only bind).                                                        */
/* ------------------------------------------------------------------------- */

static int fdo_flow_indr_setup_block_cb(struct net_device *dev,
					struct Qdisc *sch,
					struct flow_block_offload *fbo,
					void *data,
					void (*cleanup)(struct flow_block_cb *block_cb))
{
	return fdo_flow_offload_setup_tc_common(dev, sch, fbo, data, cleanup);
}

static int fdo_flow_indr_setup_cb(struct net_device *dev, struct Qdisc *sch,
				  void *cb_priv, enum tc_setup_type type,
				  void *type_data, void *data,
				  void (*cleanup)(struct flow_block_cb *block_cb))
{
	if (!dev)
		return -EOPNOTSUPP;
#if IS_ENABLED(CONFIG_CFG80211)
	/*
	 * mac80211 swaps netdev_ops on an iftype change: a monitor vif has no
	 * ndo_setup_tc, so its BIND arrives here, but the UNBIND after the
	 * change goes to ieee80211_netdev_setup_tc and never reaches ask.
	 * The priv and its netdev_hold would leak and unregister_netdevice
	 * waits forever. FDO offloads no Wi-Fi port, so decline the bind.
	 */
	if (dev->ieee80211_ptr)
		return -EOPNOTSUPP;
#endif

	switch (type) {
	case TC_SETUP_BLOCK:
	case TC_SETUP_FT:
		return fdo_flow_indr_setup_block_cb(dev, sch, type_data, data,
						    cleanup);
	default:
		return -EOPNOTSUPP;
	}
}

/* ------------------------------------------------------------------------- */
/* Lifecycle                                                                  */
/* ------------------------------------------------------------------------- */

/*
 * Backend slot wrapper for dpaa_setup_tc_flow_block().  When
 * nf_flow_table_offload_setup() calls ndo_setup_tc(dev, TC_SETUP_FT),
 * the in-tree dpaa driver routes to dpaa_setup_tc_flow_block() (patch
 * 0145), which looks up the registered ops and calls setup_tc_block().
 * This wrapper delegates to fdo_flow_indr_setup_cb().
 */
static int fdo_flow_offload_setup_tc_block(struct net_device *dev,
					   struct flow_block_offload *fbo)
{
	return fdo_flow_indr_setup_cb(dev, NULL, NULL, TC_SETUP_FT,
				      fbo, NULL, NULL);
}

/*
 * DPAA ndo_get_stats64 fold-in hook (Design 2). dpaa_get_stats64() sums the
 * software per-CPU counters first, then calls this with the netdev whose
 * stats are being read. We add only the OFFLOADED deltas accumulated for that
 * ifindex — disjoint from the software counters, so there is no double count,
 * and /proc/net/dev (btop, ip -s, vnstat, ...) sees software + offloaded
 * totals. Runs under rcu_read_lock from the dpaa driver (non-sleeping path),
 * so only xa_load + atomic64 reads happen here.
 */
static void fdo_flow_offload_stats_cb(struct net_device *dev,
				      struct rtnl_link_stats64 *hw)
{
	if (dev && net_eq(dev_net(dev), &init_net))
		fdo_port_stats_get(dev->ifindex, hw);
}

static bool fdo_tc_qdisc_is_soft(struct net_device *dev);
static bool fdo_tc_qdisc_withdraw_dev(struct net_device *dev);
static bool fdo_tc_qdisc_withdraw_retry;

static int fdo_flow_offload_egress_change(struct net_device *dev,
					  enum dpaa_egress_event ev, u32 fqid)
{
	int rc;

	/* G10 Phase 3 / Phase 5a: synchronously refresh soft-qdisc state BEFORE
	 * lifting ceetm_transitioning on POST_CHANGE; if a qdisc replacement
	 * (e.g. offloaded RED -> cake/fq_codel/red-ecn) transitioned the port
	 * to soft_qdisc == true, withdraw existing HW flows synchronously and
	 * arm retry on any incomplete withdrawal (P0-1 fix). */
	if (ev == DPAA_EGRESS_CEETM_POST_CHANGE && dev) {
		bool soft = fdo_tc_qdisc_is_soft(dev);
		bool changed = fdo_hw_set_dev_soft_qdisc(dev->ifindex, soft);

		if (soft && changed && !fdo_tc_qdisc_withdraw_dev(dev))
			WRITE_ONCE(fdo_tc_qdisc_withdraw_retry, true);
	}
	rc = fdo_hw_egress_ceetm_event(dev, (int)ev, fqid);
	if (ev == DPAA_EGRESS_CEETM_PRE_CHANGE && rc)
		WRITE_ONCE(fdo_tc_qdisc_withdraw_retry, true);
	return rc;
}

/*
 * G10 software-qdisc bypass guard: runs once a second under RTNL to detect
 * non-offload software egress qdiscs (cake, fq_codel root, non-offload htb,
 * tbf, netem, etc.) or egress tcx/clsact filters on DPAA ports and stacked
 * VLAN vifs. Flows egressing such a device are kept in software (and existing
 * HW records are retired) so FDO never silently bypasses an operator's qdisc.
 */
#ifdef CONFIG_NET_XGRESS
struct fdo_tc_egress_walk_ctx {
	struct tcf_walker w;
	struct net_device *dev;
	bool unoffloaded;
};

static int fdo_tc_egress_walk_fn(struct tcf_proto *tp, void *fh,
				 struct tcf_walker *arg)
{
	struct fdo_tc_egress_walk_ctx *ctx =
		container_of(arg, struct fdo_tc_egress_walk_ctx, w);

	if (!dpaa_ceetm_dscp_cookie_offloaded(ctx->dev, (unsigned long)fh)) {
		ctx->unoffloaded = true;
		arg->stop = 1;
		return -ECANCELED;
	}
	return 0;
}
#endif

#ifdef CONFIG_NET_XGRESS
/*
 * The filter block of @dev's clsact egress hook. sch_ingress.c sets
 * mini_Qdisc::block for the ingress hook only, so ask the qdisc. A clsact
 * qdisc and its blocks go away only under rtnl.
 */
static struct tcf_block *fdo_tc_clsact_egress_block(struct net_device *dev)
{
	struct netdev_queue *queue = dev_ingress_queue(dev);
	const struct Qdisc_class_ops *cops;
	struct Qdisc *sch;
	unsigned long cl;

	ASSERT_RTNL();
	sch = queue ? rtnl_dereference(queue->qdisc_sleeping) : NULL;
	if (!sch || !sch->ops || strcmp(sch->ops->id, "clsact"))
		return NULL;
	cops = sch->ops->cl_ops;
	if (!cops || !cops->find || !cops->tcf_block)
		return NULL;
	cl = cops->find(sch, TC_H_MIN_EGRESS);
	return cl ? cops->tcf_block(sch, cl, NULL) : NULL;
}
#endif

static bool fdo_tc_qdisc_is_soft(struct net_device *dev)
{
	struct Qdisc *q;
	unsigned int i;

	ASSERT_RTNL();
	if (!dev)
		return false;
#ifdef CONFIG_NET_XGRESS
	{
		struct bpf_mprog_entry *entry =
			rcu_dereference_rtnl(dev->tcx_egress);

		if (entry) {
			struct tcx_entry *tcx = tcx_entry(entry);
			struct tcf_block *block;

			if (bpf_mprog_total(entry))
				return true;
			/* A filter is attached: without its block nothing can
			 * show that it runs in hardware. */
			block = fdo_tc_clsact_egress_block(dev);
			if (!block && rcu_access_pointer(tcx->miniq))
				return true;
			/* clsact + flower are DOIT_UNLOCKED: walk chains and
			 * protos with refcounted iterators, draining to NULL so
			 * refs always drop. */
			if (block) {
				struct tcf_chain *chain;
				bool soft = false;

				for (chain = tcf_get_next_chain(block, NULL);
				     chain;
				     chain = tcf_get_next_chain(block, chain)) {
					struct tcf_proto *tp;

					for (tp = tcf_get_next_proto(chain, NULL);
					     tp;
					     tp = tcf_get_next_proto(chain, tp)) {
						struct fdo_tc_egress_walk_ctx ctx = {
							.w = { .fn = fdo_tc_egress_walk_fn },
							.dev = dev,
						};

						if (soft)
							continue;
						if (!tp->ops ||
						    strcmp(tp->ops->kind, "flower") ||
						    !tp->ops->walk) {
							soft = true;
							continue;
						}
						tp->ops->walk(tp, &ctx.w, true);
						if (ctx.unoffloaded)
							soft = true;
					}
				}
				if (soft)
					return true;
			}
		}
	}
#endif
	q = rtnl_dereference(dev->qdisc);
	/* Linux noqueue_qdisc_ops clears q->enqueue=NULL without setting
	 * TCQ_F_BUILTIN (used by VLAN vifs, PPPoE, and bridges by default). */
	if (!q || !q->enqueue || (q->flags & TCQ_F_BUILTIN) ||
	    !strcmp(q->ops->id, "noqueue"))
		return false;
	if ((q->flags & TCQ_F_MQROOT) && q->handle == 0) {
		for (i = 0; i < dev->num_tx_queues; i++) {
			struct Qdisc *cq;

			cq = rtnl_dereference(netdev_get_tx_queue(dev, i)->qdisc_sleeping);
			if (cq && cq->enqueue && !(cq->flags & TCQ_F_BUILTIN) &&
			    cq->handle != 0)
				return true;
		}
		return false;
	}
	if ((!strcmp(q->ops->id, "pfifo_fast") ||
	     !strcmp(q->ops->id, "fq_codel") ||
	     !strcmp(q->ops->id, "fq")) && q->handle == 0)
		return false;
	if (!strcmp(q->ops->id, "htb") && (q->flags & TCQ_F_OFFLOADED) &&
	    dpaa_ceetm_is_active(dev)) {
		/* Fail closed if a rejected leaf RED (e.g. ECN) is pending
		 * graft before dev_queue->qdisc_sleeping is updated (P0-2). */
		if (dpaa_ceetm_red_soft_pending(dev))
			return true;
		/* An offloaded HTB root is safe only if no user-configured
		 * software child qdisc (non-zero handle) sits on its leaves;
		 * hardware-offloaded CEETM WRED (sch_red) leaves stay HW. */
		for (i = 0; i < dev->num_tx_queues; i++) {
			struct Qdisc *cq;

			cq = rtnl_dereference(netdev_get_tx_queue(dev, i)->qdisc_sleeping);
			if (cq && cq->enqueue && !(cq->flags & TCQ_F_BUILTIN) &&
			    cq->handle != 0 &&
			    !(cq->ops && !strcmp(cq->ops->id, "red") &&
			      dpaa_ceetm_red_qdisc_offloaded(dev, cq->handle)))
				return true;
		}
		return false;
	}
	return true;
}

static bool fdo_tc_qdisc_stopped;
static void fdo_tc_qdisc_workfn(struct work_struct *work);
static void fdo_fib_nb_try(void);
static DECLARE_DELAYED_WORK(fdo_tc_qdisc_work, fdo_tc_qdisc_workfn);

static bool fdo_tc_qdisc_withdraw_dev(struct net_device *dev)
{
	int brc, frc, mrc;

	brc = fdo_bridge_dev_quiesce(0xff, dev->ifindex);
	frc = fdo_flow_port_withdraw(0xff, dev->ifindex);
	mrc = fdo_mc_dev_quiesce(0xff, dev->ifindex);
	/* Drops the WireGuard forward records to @dev, whatever it returns
	 * (-EBUSY is about records arriving on it).  Transmit templates follow
	 * within a second: their refresh asks the egress policy. */
	(void)dpaa_wgfp_port_quiesce(dev);
	if (brc || frc || mrc) {
		fdo_pr_warn("flow_offload: G10 soft-qdisc withdraw on %s incomplete (bridge=%d flow=%d mc=%d); will retry\n",
			    netdev_name(dev), brc, frc, mrc);
		return false;
	}
	return true;
}

static void fdo_tc_qdisc_workfn(struct work_struct *work)
{
	struct net_device *dev;
	bool need_retry = false;
	bool retry_pass = xchg(&fdo_tc_qdisc_withdraw_retry, false);
	u8 pid;

	if (READ_ONCE(fdo_tc_qdisc_stopped))
		return;
	fdo_fib_nb_try();
	if (!fdo_tnl_net_xfrm_allows(&init_net, XFRM_POLICY_OUT))
		(void)fdo_flow_tunnel_flush();

	rtnl_lock();
	if (!READ_ONCE(fdo_tc_qdisc_stopped)) {
		fdo_hw_soft_qdisc_scan(true);
		for_each_netdev(&init_net, dev) {
			struct net_device *phys = dev;
			bool is_dpaa, is_br, is_ppp, is_tnl;
			bool soft, changed;

			while (phys && is_vlan_dev(phys))
				phys = vlan_dev_real_dev(phys);
			is_dpaa = phys && !fdo_hw_dev_port(phys, &pid);
			is_br = netif_is_bridge_master(dev) ||
				(is_vlan_dev(dev) && phys &&
				 netif_is_bridge_master(phys));
			is_ppp = (dev->type == ARPHRD_PPP);
			is_tnl = dev->type == ARPHRD_SIT ||
				 dev->type == ARPHRD_TUNNEL6 ||
				 (dev->rtnl_link_ops &&
				  !strcmp(dev->rtnl_link_ops->kind,
					  "wireguard"));

			if (!is_dpaa && !is_br && !is_ppp && !is_tnl)
				continue;
			soft = fdo_tc_qdisc_is_soft(dev);
			if (!soft && is_dpaa) {
				struct net_device *master = netdev_master_upper_dev_get(phys);

				if (master && netif_is_bridge_master(master) &&
				    fdo_tc_qdisc_is_soft(master))
					soft = true;
			}
			changed = fdo_hw_set_dev_soft_qdisc(dev->ifindex, soft);
			if (changed) {
				fdo_pr_info("flow_offload: G10 %s %s software egress qdisc; flows egressing it %s\n",
					    netdev_name(dev),
					    soft ? "runs" : "no longer runs",
					    soft ? "stay in software" : "may offload again");
			}
			if (soft && (changed || retry_pass)) {
				if (is_ppp) {
					fdo_flow_pppoe_flush();
				} else if (is_br) {
					struct net_device *br = netif_is_bridge_master(dev) ? dev : phys;
					struct net_device *lower;
					struct list_head *iter;

					if (!fdo_tc_qdisc_withdraw_dev(dev))
						need_retry = true;
					netdev_for_each_lower_dev(br, lower, iter) {
						if (!fdo_hw_dev_port(lower, &pid) &&
						    !fdo_tc_qdisc_withdraw_dev(lower))
							need_retry = true;
					}
				} else if (!fdo_tc_qdisc_withdraw_dev(dev)) {
					need_retry = true;
				}
			}
		}
		fdo_hw_soft_qdisc_scan(false);
	}
	rtnl_unlock();

	if (need_retry)
		WRITE_ONCE(fdo_tc_qdisc_withdraw_retry, true);

	if (!READ_ONCE(fdo_tc_qdisc_stopped))
		queue_delayed_work(fdo_ctrl_wq, &fdo_tc_qdisc_work, HZ);
}

static const struct dpaa_flow_offload_ops fdo_flow_offload_ops = {
	.owner          = THIS_MODULE,
	.setup_tc_block = fdo_flow_offload_setup_tc_block,
	.offload_stats  = fdo_flow_offload_stats_cb,
	.egress_change  = fdo_flow_offload_egress_change,
};

static bool fdo_flow_offload_registered;

int fdo_flow_offload_register(void)
{
	int rc;

	/*
	 * Single-image entry: fdo.ko registers TWO paths for flow offload:
	 *
	 * 1. flow_indr_dev_register() — the generic kernel indr path (used
	 *    when ndo_setup_tc is NULL on the netdev).
	 * 2. dpaa_register_flow_offload_handler() — the DPAA1 backend slot
	 *    (patch 0145), used when ndo_setup_tc IS present (which DPAA1
	 *    has via board patch 0104).  The slot bridges the gap between
	 *    nf_flow_table_offload_setup()'s ndo_setup_tc(TC_SETUP_FT) and
	 *    our flow_block_cb chain.
	 *
	 * Path 1 handles non-DPAA netdevs; path 2 handles DPAA1 eth ports.
	 * A non-DPAA netdev degrades gracefully to SW-only when the REPLACE
	 * handler cannot resolve an ingress BMI port id.
	 */
	rc = flow_indr_dev_register(fdo_flow_indr_setup_cb, NULL);
	if (rc) {
		fdo_pr_err("flow_offload: flow_indr_dev_register failed: %d\n", rc);
		return rc;
	}

	rc = dpaa_register_flow_offload_handler(&fdo_flow_offload_ops);
	if (rc) {
		fdo_pr_err("flow_offload: dpaa_register_flow_offload_handler failed: %d\n",
			   rc);
		flow_indr_dev_unregister(fdo_flow_indr_setup_cb, NULL,
					 fdo_flow_block_priv_free);
		return rc;
	}

	fdo_flow_offload_registered = true;
	return 0;
}

/*
 * Without this notifier a route change would never retire a hardware flow,
 * so REPLACE refuses flows until it is registered. register_fib_notifier()
 * can fail with -EBUSY while routes churn: fdo_tc_qdisc_work tries again.
 */
static void fdo_fib_nb_try(void)
{
	int rc;

	if (READ_ONCE(fdo_fib_nb_ok))
		return;
	rc = register_fib_notifier(&init_net, &fdo_fib_nb, NULL, NULL);
	if (rc) {
		pr_warn_ratelimited("fdo: flow_offload: FIB notifier failed: %d; flows stay in software until it registers\n",
				    rc);
		return;
	}
	spin_lock_bh(&fdo_fibchg_lock);
	WRITE_ONCE(fdo_fib_live, true);
	spin_unlock_bh(&fdo_fibchg_lock);
	smp_store_release(&fdo_fib_nb_ok, true);
}

int fdo_flow_offload_init(void)
{
	int rc;

	/*
	 * T-M6-3: the NETEVENT_NEIGH_UPDATE notifier now lives in fdo_neigh.c
	 * (mainline-aligned single owner for neigh events), which calls
	 * fdo_flow_neigh_resolved() (deferred-insert drain) and
	 * fdo_flow_neigh_mac_changed() (stale-MAC rebuild) from a workqueue in
	 * process context.  Only the PR14z9 active-poll fallback stays here.
	 */

	/*
	 * PR14z9 (2026-05-19): arm the active-poll fallback that re-runs
	 * neigh_lookup() on the pending list every 100 ms.  Defends
	 * against any case where NETEVENT_NEIGH_UPDATE fails to fire
	 * (or fails to match our filter) for cookies we deferred.
	 */
	INIT_DELAYED_WORK(&fdo_flow_pending_poll_work, fdo_flow_pending_poll_fn);
	queue_delayed_work(fdo_ctrl_wq, &fdo_flow_pending_poll_work,
			   msecs_to_jiffies(FDO_FLOW_PENDING_POLL_INTERVAL_MS));

	/* F-315: batched hardware stats, a pass every 3 s while flows are offloaded. */
	fdo_stats_scan_cursor = 0;
	WRITE_ONCE(fdo_stats_scan_stopped, false);
	queue_delayed_work(fdo_ctrl_wq, &fdo_stats_scan_work, HZ);

	/* G10: 1-Hz software-qdisc bypass guard. */
	WRITE_ONCE(fdo_tc_qdisc_stopped, false);
	queue_delayed_work(fdo_ctrl_wq, &fdo_tc_qdisc_work, HZ);

	/* T-M6-SP4: PPPoE session-down flush. */
	spin_lock_bh(&fdo_flow_pending_lock);
	fdo_pppoe_events_live = true;
	spin_unlock_bh(&fdo_flow_pending_lock);
	spin_lock_bh(&fdo_devchg_lock);
	fdo_devchg_live = true;
	spin_unlock_bh(&fdo_devchg_lock);
	rc = register_netdevice_notifier(&fdo_pppoe_netdev_nb);
	if (rc)
		fdo_pr_warn("flow_offload: PPPoE netdev notifier failed: %d (PPPoE offload refused)\n",
			    rc);
	fdo_pppoe_nb_ok = !rc;

	/* G3: retire HW flows on route changes (the dump replay is ignored). */
	fdo_fib_nb_try();

	/* G5a: fdo_bridge's FDB notifier feeds fdo_flow_fdb_change(). */
	spin_lock_bh(&fdo_fdbchg_lock);
	fdo_fdb_live = true;
	spin_unlock_bh(&fdo_fdbchg_lock);

	fdo_pr_info("flow_offload: ready (PR14y deferred-insert + PR14z9 active poll %d ms + PR14z10 dual-ifindex match + PR14z11 cookie-recovered next-hop)\n",
		    FDO_FLOW_PENDING_POLL_INTERVAL_MS);
	return 0;
}

void fdo_flow_offload_exit(void)
{
	struct fdo_flow_pending *p, *ptmp;

	/*
	 * F-315: stop the stats scan first, before any flow or the flow table
	 * goes away (fdo_flow_exit runs after this): block its re-arm, then wait
	 * for a pass in flight.
	 */
	WRITE_ONCE(fdo_stats_scan_stopped, true);
	cancel_delayed_work_sync(&fdo_stats_scan_work);

	/* G10: stop the software-qdisc bypass guard before unregistering. */
	WRITE_ONCE(fdo_tc_qdisc_stopped, true);
	cancel_delayed_work_sync(&fdo_tc_qdisc_work);

	/*
	 * PR14z9: stop the active poller before draining the list.  cancel_delayed_work_sync
	 * guarantees no poll callback is in flight when we return.
	 */
	cancel_delayed_work_sync(&fdo_flow_pending_poll_work);

	spin_lock_bh(&fdo_flow_pending_lock);
	fdo_pppoe_events_live = false;
	spin_unlock_bh(&fdo_flow_pending_lock);
	spin_lock_bh(&fdo_devchg_lock);
	fdo_devchg_live = false;
	spin_unlock_bh(&fdo_devchg_lock);
	if (fdo_pppoe_nb_ok)
		unregister_netdevice_notifier(&fdo_pppoe_netdev_nb);
	cancel_work_sync(&fdo_pppoe_flush_work);
	cancel_delayed_work_sync(&fdo_devchg_flush_work);
	spin_lock_bh(&fdo_fdbchg_lock);
	fdo_fdb_live = false;
	spin_unlock_bh(&fdo_fdbchg_lock);
	cancel_delayed_work_sync(&fdo_fdbchg_flush_work);
	spin_lock_bh(&fdo_fibchg_lock);
	WRITE_ONCE(fdo_fib_live, false);
	spin_unlock_bh(&fdo_fibchg_lock);
	if (fdo_fib_nb_ok)
		unregister_fib_notifier(&init_net, &fdo_fib_nb);
	fdo_fib_nb_ok = false;
	cancel_delayed_work_sync(&fdo_fibchg_flush_work);

	if (fdo_flow_offload_registered) {
		dpaa_unregister_flow_offload_handler(&fdo_flow_offload_ops);
		flow_indr_dev_unregister(fdo_flow_indr_setup_cb, NULL,
					 fdo_flow_block_priv_free);
		fdo_flow_offload_registered = false;
	}
	fdo_fe_orphan_exit();
	fdo_policy_revoke_exit();
	xa_destroy(&fdo_offload_first_seen);
	xa_destroy(&fdo_flow_owner_block);
	/*
	 * PR14y: drain any still-pending deferred-insert entries.
	 * fdo_neigh_exit() ran first (fdo_main.c), so no neighbour event can
	 * park or publish one now; the kernel SW flowtable will continue to carry the
	 * flow until userspace tears down the rule.  Just free memory.
	 */
	spin_lock_bh(&fdo_flow_pending_lock);
	list_for_each_entry_safe(p, ptmp, &fdo_flow_pending_list, node) {
		list_del(&p->node);
		fdo_flow_pending_count--;
		kfree(p);
	}
	spin_unlock_bh(&fdo_flow_pending_lock);

	fdo_pr_info("flow_offload: PR14y stats deferred=%d resolved=%d overflow=%d  PR14z9 poll runs=%d poll-resolved=%d\n",
		    atomic_read(&fdo_flow_pending_deferred),
		    atomic_read(&fdo_flow_pending_resolved),
		    atomic_read(&fdo_flow_pending_overflow),
		    atomic_read(&fdo_flow_pending_poll_runs),
		    atomic_read(&fdo_flow_pending_poll_resolved));

	spin_lock(&fdo_flow_block_priv_lock);
	WARN_ON(!list_empty(&fdo_flow_block_priv_list));
	spin_unlock(&fdo_flow_block_priv_lock);

	fdo_pr_dbg("flow_offload: exit\n");
}
