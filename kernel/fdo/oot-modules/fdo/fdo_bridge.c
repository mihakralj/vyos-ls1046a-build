// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - bridge subsystem: forwarded bridge flows -> FMan L2 records
 * (T-M6-2 B6/B7a, plans/FDO-BRIDGE-OFFLOAD-PLAN.md §13.30, §13.32).
 *
 * A record is one flow: (ingress port, DA, SA, TCI, EtherType) -> the egress
 * port's no-confirm TX FQ, in the ingress port's L2_DA table (F-255 16-byte
 * key; TCI 0 = untagged). A bridge NF_BR_FORWARD hook, after the bridge
 * filter like the vendor's auto_bridge, notes IPv4/IPv6 unicast frames
 * between two L2 ports. The worker (rtnl) installs a record when the live
 * FDB puts DA behind the egress port and SA behind the ingress port in the
 * frame's VLAN, so flooded frames never qualify. Only IPv4/IPv6: a short
 * non-IP frame hitting a record wedges the FE hit path (§13.16), and ARP etc.
 * belong to the kernel (D5). A hit forwards the frame unchanged when its
 * ingress and egress tagging agree (B7a); on a VLAN-filtering bridge an
 * access <-> trunk pair pops or pushes the 802.1Q tag in hardware (B7b,
 * F-268: 04 11 12 [42] 41 01 with the frame's own DA/SA, no TTL change,
 * under the fdo.vlan_offload kill switch).
 *
 * VLANs: the hook sees the egress VLAN state (__br_forward() runs
 * br_handle_vlan() first), so the ingress form is inferred. A tagged egress
 * frame whose VID is the ingress port's PVID (PCP 0) is taken as untagged
 * ingress (a push), any other as the same tag on ingress. An untagged
 * egress frame is tried as untagged ingress in the ingress PVID and as
 * tagged ingress in the egress port's PVID (a pop); the live FDB in each
 * VLAN keeps only the true one. The action follows from the record's
 * ingress tag and the egress port's untagged flag for the VLAN. A wrong
 * guess cannot misforward: the record is validated against what the bridge
 * does with frames carrying exactly its key, so at worst it never hits and
 * ages out. A pop record's key has PCP 0: prioritized frames stay in
 * software.
 *
 * The CPU no longer sees a hardware-forwarded source, so a learned SA is
 * taken over as externally learned: the bridge does not age those and takes
 * them back by itself when the MAC moves (br_fdb_update()). fdo.ko deletes
 * records idle for the bridge's ageing time (hardware hit counts), and an SA
 * whose last record goes is handed back by deleting its entry. User-added
 * and local entries are never taken over: br_fdb_external_learn_del() would
 * delete them.
 *
 * The live FDB, VLAN and port state are the authority. Every FDB event,
 * port or VLAN change, engage or kill-switch change revalidates all records
 * and deletes the stale ones; traffic re-creates records.
 *
 * A pair (in, out) qualifies when both are DPAA ports of the same bridge,
 * engaged as L2_DA, FORWARDING, neither isolated nor locked; out's TX FQ is
 * already cached (never allocated under rtnl, CR-012); every port of the
 * bridge is offloaded for the EtherType's family (`offload ipv4|ipv6`), so
 * one port that is not keeps the whole bridge in software; and a tagged record's VID has no
 * VLAN device on in (frames for a vif never reach the bridge).
 *
 * Not covered: frames the bridge filter would drop later in the same flow
 * (the record bypasses it, as on the vendor), 802.1ad, stacked tags.
 *
 * Lock order: rtnl -> fdo_bridge_lock -> fdo_hw h->lock -> FMan fe_lock.
 */

#include <linux/kernel.h>
#include <linux/slab.h>
#include <linux/list.h>
#include <linux/mutex.h>
#include <linux/spinlock.h>
#include <linux/workqueue.h>
#include <linux/notifier.h>
#include <linux/netdevice.h>
#include <linux/etherdevice.h>
#include <linux/if_bridge.h>
#include <linux/if_vlan.h>
#include <linux/jhash.h>
#include <linux/netfilter.h>
#include <linux/netfilter_bridge.h>
#include <linux/rtnetlink.h>
#include <linux/module.h>
#include <linux/unaligned.h>
#include <net/switchdev.h>
#if IS_ENABLED(CONFIG_NF_TABLES)
#include <net/netfilter/nf_tables.h>
#include <net/netfilter/nf_tables_core.h>
#endif
#include <linux/fsl/fman_pcd.h>
#include <uapi/linux/fdo/fdo.h>	/* FDO_FAM_V4/V6 */

#include "include/fdo_internal.h"

/* F-255 L2 key layout (MSB-first EKFC extraction). */
#define FDO_BRIDGE_K_DA		0
#define FDO_BRIDGE_K_SA		ETH_ALEN
#define FDO_BRIDGE_K_TCI	(2 * ETH_ALEN)
#define FDO_BRIDGE_K_ET		(2 * ETH_ALEN + 2)

/* One installed record in ingress port @port's L2_DA table. */
struct fdo_bridge_rec {
	struct list_head node;
	int              br_ifindex;
	int              in_ifindex;
	int              out_ifindex;
	u8               port;		/* ingress hw port: the record's table */
	u8               key[FMAN_PCD_FE_L2_DA_KEY_SIZE];
	u16              vid;		/* bridge VLAN (0: not filtering) */
	bool             filtering;	/* learned on a VLAN-filtering bridge */
	u8               act;		/* enum fdo_bridge_act */
	u32              fqid;		/* out's no-confirm TX FQ */
	u64              fe_token;	/* identity of the installed FE record */
	u64              pkts;		/* last hardware hit count read */
	u64              bytes;		/* last hardware byte count read */
	unsigned long    last_hit;	/* jiffies of the last count change */
	bool             unsettled;	/* deletion or reclamation unresolved */
	bool             dead;		/* disengage bookkeeping assumes table gone */
};

/* A learned SA taken over as externally learned; fdo.ko hands it back. */
struct fdo_bridge_own {
	struct list_head node;
	int              br_ifindex;
	int              port_ifindex;
	u8               addr[ETH_ALEN];
	u16              vid;
};

/* A bridged frame the hook saw; admitted by the worker. */
struct fdo_bridge_cand {
	int              in_ifindex;
	int              out_ifindex;
	u8               key[FMAN_PCD_FE_L2_DA_KEY_SIZE];
};

#define FDO_BRIDGE_REC_MAX	2048
#define FDO_BRIDGE_CAND_MAX	256
#define FDO_BRIDGE_SEEN		1024	/* hook dedup slots, power of 2 */
#define FDO_BRIDGE_AGE_PERIOD	(5 * HZ)

static struct work_struct fdo_bridge_work;
static struct delayed_work fdo_bridge_age_work;
static bool fdo_bridge_ready;
static bool fdo_bridge_vlan_paused;

static DEFINE_MUTEX(fdo_bridge_lock);	/* recs, owns, cand_work */
static LIST_HEAD(fdo_bridge_recs);
static LIST_HEAD(fdo_bridge_owns);
static unsigned int fdo_bridge_n_recs;

static DEFINE_SPINLOCK(fdo_bridge_cand_lock);
static struct fdo_bridge_cand fdo_bridge_cand[FDO_BRIDGE_CAND_MAX];
static unsigned int fdo_bridge_n_cand;
static struct fdo_bridge_cand fdo_bridge_cand_work[FDO_BRIDGE_CAND_MAX];

/* Best-effort hook dedup: one slot per hash, retried after a second. */
static struct {
	u32           hash;
	unsigned long at;
} fdo_bridge_seen[FDO_BRIDGE_SEEN];

/*
 * MACs ever seen as user-added or local FDB entries, hashed, never cleared:
 * a set bit only means "not taken over", so a collision is safe and nothing
 * can be lost (no allocation in the atomic notifier).
 * ponytail: sticky 4096-bit filter; a churn of many static MACs slowly
 * stops takeovers for colliding learned MACs (those then age in the bridge).
 */
static DECLARE_BITMAP(fdo_bridge_user_macs, 4096);

static bool fdo_bridge_notifiers_registered;
static bool fdo_bridge_blocking_registered;
static bool fdo_bridge_netdev_registered;
static bool fdo_bridge_hook_registered;

/*
 * One unsettled role generation per port, reconciled to the port's live
 * membership. needs_prepare: the FE detach did not complete (failed join, or
 * a leave the kernel completed despite our failure). policy_seq 0 means
 * family_mask is unset and the live family is used.
 */
struct fdo_bridge_role_state {
	bool pending;
	bool needs_prepare;
	int dev_ifindex;
	u64 generation;
	u64 policy_seq;
	u8 family_mask;
};

static struct fdo_bridge_role_state fdo_bridge_role[256];
static u64 fdo_bridge_role_generation;
static void fdo_bridge_reconcile_roles(void);

/* F-255 L2 key: DA(6) | SA(6) | TCI(2) | EtherType(2), MSB-first (plan
 * §13.32). @tci is the frame's first VLAN TCI, 0 when untagged. */
void fdo_bridge_key(u8 *key, const u8 *da, const u8 *sa, u16 tci,
		    __be16 eth_type)
{
	BUILD_BUG_ON(FMAN_PCD_FE_L2_DA_KEY_SIZE != FDO_BRIDGE_K_ET + 2);
	ether_addr_copy(key + FDO_BRIDGE_K_DA, da);
	ether_addr_copy(key + FDO_BRIDGE_K_SA, sa);
	put_unaligned_be16(tci, key + FDO_BRIDGE_K_TCI);
	memcpy(key + FDO_BRIDGE_K_ET, &eth_type, sizeof(eth_type));
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_bridge_key);
#endif

/*
 * One bridge flow -> one FE record on the ingress port's L2_DA table.
 * Folding EtherType into the key means a record installed for one EtherType
 * cannot be hit by a frame of another EtherType between the same MACs:
 * ARP/other non-IP frames miss to the kernel FQ by construction instead of
 * wedging the FE-VM hit path (plan §13.16). Only unicast, non-zero MACs:
 * BUM keeps missing to the bridge.
 *
 * FDO_BRIDGE_ACT_SAME (B7a): HIT = plain ENQUEUE_PKT to @egress_tx_fqid;
 * rx_fqid carries it, tx_fqid stays 0 so no L2 rewrite is emitted.
 * FDO_BRIDGE_ACT_POP/PUSH (B7b): the L2/TX terminal with the frame's own
 * DA/SA and FMAN_PCD_VLANF_BRIDGE (F-268: no TTL change, mtu 0xffff). A pop
 * needs a tagged key in bridge VLAN @vid; a push an untagged key, and tags
 * the frame with @vid, PCP 0 (as br_allowed_ingress() does). IPv4/IPv6 only.
 */
/*
 * W3-4: PPPoE-session bridging (ETH_P_PPP_SES 0x8864) stays opt-in (default
 * false) until W2-3 clears short non-IP bridge frames on cold silicon.
 * PPPoE discovery/control (ETH_P_PPP_DISC 0x8863) is NEVER offloaded so
 * PADI/PADO/PADR/PADS/PADT always reach the Linux kernel.
 */
static bool fdo_bridge_pppoe_session;

static int fdo_bridge_pppoe_session_set(const char *val,
					const struct kernel_param *kp)
{
	int rc = param_set_bool(val, kp);

	if (!rc)
		fdo_bridge_kick();
	return rc;
}

static const struct kernel_param_ops fdo_bridge_pppoe_session_ops = {
	.set = fdo_bridge_pppoe_session_set,
	.get = param_get_bool,
};
module_param_cb(bridge_pppoe_session, &fdo_bridge_pppoe_session_ops,
		&fdo_bridge_pppoe_session, 0644);
MODULE_PARM_DESC(bridge_pppoe_session,
		 "Opt-in W3-4: offload bridged PPPoE session frames (0x8864; requires W2-3; default false)");

static bool fdo_bridge_ethertype_ok(u16 et)
{
	if (et == ETH_P_IP || et == ETH_P_IPV6)
		return true;
	return READ_ONCE(fdo_bridge_pppoe_session) && et == ETH_P_PPP_SES;
}

int fdo_bridge_fe_action(const u8 *key, u32 egress_tx_fqid,
			 unsigned long enq_off, u8 act, u16 vid,
			 struct fman_pcd_fe_flow_action *a)
{
	u16 tci, et;

	if (!key || !a || !is_valid_ether_addr(key + FDO_BRIDGE_K_DA) ||
	    !is_valid_ether_addr(key + FDO_BRIDGE_K_SA) || !egress_tx_fqid ||
	    egress_tx_fqid > 0xffffff || !enq_off)
		return -EINVAL;
	tci = get_unaligned_be16(key + FDO_BRIDGE_K_TCI);
	et = get_unaligned_be16(key + FDO_BRIDGE_K_ET);
	if (!fdo_bridge_ethertype_ok(et))
		return -EINVAL;
	switch (act) {
	case FDO_BRIDGE_ACT_SAME:
		break;
	case FDO_BRIDGE_ACT_POP:
		if (!tci || (tci & VLAN_VID_MASK) != vid)
			return -EINVAL;
		fallthrough;
	case FDO_BRIDGE_ACT_PUSH:
		if ((act == FDO_BRIDGE_ACT_PUSH && tci) || !vid ||
		    vid >= VLAN_VID_MASK)
			return -EINVAL;
		break;
	default:
		return -EINVAL;
	}
	memset(a, 0, sizeof(*a));
	memcpy(a->key, key, FMAN_PCD_FE_L2_DA_KEY_SIZE);
	a->key_size  = FMAN_PCD_FE_L2_DA_KEY_SIZE;
	a->enq_off   = enq_off;
	a->table_idx = 0;		/* the ingress port's own table */
	if (act == FDO_BRIDGE_ACT_SAME) {
		a->rx_fqid = egress_tx_fqid;
		return 0;
	}
	a->tx_fqid = egress_tx_fqid;
	ether_addr_copy(a->next_hop_mac, key + FDO_BRIDGE_K_DA);
	ether_addr_copy(a->egress_mac, key + FDO_BRIDGE_K_SA);
	a->eth_type = et;
	a->vlan_flags = FMAN_PCD_VLANF_BRIDGE;
	if (act == FDO_BRIDGE_ACT_POP) {
		a->vlan_flags |= FMAN_PCD_VLANF_POP;
		a->vlan_ingress_vid = vid;
	} else {
		a->vlan_flags |= FMAN_PCD_VLANF_PUSH;
		a->vlan_push_tci = vid;
		a->vlan_push_tpid = ETH_P_8021Q;
	}
	return 0;
}
EXPORT_SYMBOL_GPL(fdo_bridge_fe_action);

void fdo_bridge_kick(void)
{
	if (READ_ONCE(fdo_bridge_ready))
		queue_work(fdo_ctrl_wq, &fdo_bridge_work);
}

/* D1 / G5b: in mixed-profile IRB mode (default), bridge members keep ROUTED on
 * row 0 and carry their 16B L2_DA table as a secondary ETH-HXS class. Legacy
 * irb_mixed_profile=0 falls back to pure L2_DA on row 0. */
static enum fman_pcd_fe_profile fdo_bridge_profile_for(struct net_device *br)
{
	if (fdo_hw_irb_mixed_enabled())
		return FMAN_PCD_FE_PROFILE_ROUTED;
	return br && fdo_hw_bridge_offload_armed() ?
		FMAN_PCD_FE_PROFILE_L2_DA : FMAN_PCD_FE_PROFILE_ROUTED;
}

/* Collect up to 2 valid unicast router MACs (bridge master + port own MAC if
 * distinct) that must stay on row 0 (ROUTED) for IRB/local delivery. rtnl held. */
static u8 fdo_bridge_collect_router_macs(struct net_device *dev,
					 struct net_device *br,
					 u8 macs[FMAN_PCD_FE_CLASS_MAC_MAX][6])
{
	u8 cnt = 0;

	if (br && is_valid_ether_addr(br->dev_addr))
		ether_addr_copy(macs[cnt++], br->dev_addr);
	if (dev && is_valid_ether_addr(dev->dev_addr) &&
	    cnt < FMAN_PCD_FE_CLASS_MAC_MAX &&
	    (!cnt || !ether_addr_equal(macs[0], dev->dev_addr)))
		ether_addr_copy(macs[cnt++], dev->dev_addr);
	return cnt;
}

/* True when @dev will hold a G5b ETH-HXS L2_DA secondary class (so engage
 * should skip G4 UDP/ESP attachment). rtnl held. */
bool fdo_bridge_port_wants_l2_class(struct net_device *dev)
{
	struct net_device *br;

	ASSERT_RTNL();
	if (!dev || !fdo_hw_irb_mixed_enabled() || !fdo_hw_bridge_offload_armed())
		return false;
	if (!netif_is_bridge_port(dev))
		return false;
	br = netdev_master_upper_dev_get(dev);
	return br && netif_is_bridge_master(br);
}

/* Synchronize @dev's G5b secondary L2_DA class with its live bridge membership,
 * router MACs and ask.bridge_offload switch. rtnl held. */
int fdo_bridge_sync_port_class(struct net_device *dev)
{
	u8 macs[FMAN_PCD_FE_CLASS_MAC_MAX][6];
	struct net_device *br;
	u8 port, cnt;
	int rc;

	ASSERT_RTNL();
	if (!dev || !fdo_hw_irb_mixed_enabled() || fdo_hw_dev_port(dev, &port))
		return 0;
	if (!fdo_hw_port_family_mask(port))
		return 0;

	br = netif_is_bridge_port(dev) ? netdev_master_upper_dev_get(dev) : NULL;
	if (br && netif_is_bridge_master(br) && fdo_hw_bridge_offload_armed()) {
		cnt = fdo_bridge_collect_router_macs(dev, br, macs);
		if (!cnt)
			return 0;
		/* If G4 UDP/ESP classes are active on this port (e.g.
		 * bridge_offload 0->1 while g4_udp_class=1), pause G4
		 * admission and withdraw routed flows before detaching
		 * G4 so L2_DA attach does not fail -EBUSY. */
		if (fdo_hw_port_has_g4(port)) {
			fdo_hw_g4_pause_port(port);
			rc = fdo_flow_port_withdraw(port, dev->ifindex);
			if (rc)
				fdo_hw_g4_resume_port(port);
			else
				rc = fdo_hw_g4_detach_port(port);
			if (rc) {
				pr_warn_ratelimited("fdo: bridge: G5b G4 quiesce on %s (port 0x%02x) failed: %d\n",
						    netdev_name(dev), port, rc);
				return rc;
			}
		}
		rc = fdo_hw_l2_class_attach(port, macs, cnt);
		if (rc && rc != -ENODEV)
			pr_warn_ratelimited("fdo: bridge: G5b class sync on %s (port 0x%02x) failed: %d\n",
					    netdev_name(dev), port, rc);
		return rc == -ENODEV ? 0 : rc;
	}
	/* HXS 11 would divert live row-0 UDP flows. HXS 12 only sees ESP/AH. */
	if (fdo_hw_port_wants_g4_udp_restore(port)) {
		rc = fdo_flow_port_withdraw(port, dev->ifindex);
		if (rc) {
			pr_warn_ratelimited("fdo: bridge: G5b routed withdraw before G4 restore on %s (port 0x%02x) failed: %d\n",
					    netdev_name(dev), port, rc);
			return rc;
		}
	}
	rc = fdo_hw_l2_class_detach(port);
	if (rc)
		pr_warn_ratelimited("fdo: bridge: G5b class detach on %s (port 0x%02x) failed: %d\n",
				    netdev_name(dev), port, rc);
	return rc;
}

static int fdo_bridge_sync_classes_rtnl(void)
{
	struct net_device *dev;
	int first_err = 0;

	ASSERT_RTNL();
	if (!fdo_hw_irb_mixed_enabled())
		return 0;
	for_each_netdev(&init_net, dev) {
		int rc = fdo_bridge_sync_port_class(dev);

		if (rc && !first_err)
			first_err = rc;
	}
	return first_err;
}

int fdo_bridge_sync_classes(void)
{
	int rc;

	if (!fdo_hw_irb_mixed_enabled())
		return 0;
	rtnl_lock();
	rc = fdo_bridge_sync_classes_rtnl();
	rtnl_unlock();
	return rc;
}

/* Role for an engage of @dev from its current membership (rtnl held). */
enum fman_pcd_fe_profile fdo_bridge_port_profile(struct net_device *dev)
{
	ASSERT_RTNL();
	return fdo_bridge_profile_for(netif_is_bridge_port(dev) ?
				      netdev_master_upper_dev_get(dev) : NULL);
}

/* Is all traffic of @dev offloaded for @fam?  A VLAN follows its parent, a
 * bridge or bond needs every port. */
static bool fdo_bridge_dev_offloaded(struct net_device *dev, u8 fam)
{
	struct net_device *lower;
	struct list_head *iter;
	bool any = false;
	u8 port;

	ASSERT_RTNL();
	while (dev && is_vlan_dev(dev))
		dev = vlan_dev_real_dev(dev);
	if (!dev)
		return false;
	if (!netif_is_bridge_master(dev) && !netif_is_bond_master(dev))
		return !fdo_hw_dev_port(dev, &port) &&
		       (fdo_hw_port_family_mask(port) & fam);
	netdev_for_each_lower_dev(dev, lower, iter) {
		if (!fdo_bridge_dev_offloaded(lower, fam))
			return false;
		any = true;
	}
	return any;
}

/* @dev is a usable, L2_DA-engaged member of @br; returns its port id. */
static bool fdo_bridge_member_ok(struct net_device *dev,
				 struct net_device *br, u8 *port)
{
	return READ_ONCE(fdo_bridge_ready) && netif_is_bridge_port(dev) &&
	       netdev_master_upper_dev_get(dev) == br &&
	       !fdo_hw_dev_port(dev, port) && fdo_hw_port_is_l2(*port) &&
	       br_port_get_stp_state(dev) == BR_STATE_FORWARDING &&
	       !br_port_flag_is_set(dev, BR_ISOLATED | BR_PORT_LOCKED);
}

static bool fdo_bridge_user_mac(const u8 *addr)
{
	return test_bit(jhash(addr, ETH_ALEN, 0) & 4095, fdo_bridge_user_macs);
}

/*
 * The bridge VLAN a frame with @tci arriving on @in belongs to: its VID,
 * or @in's PVID when untagged; false if unsupported (802.1ad, priority
 * tag, no PVID). rtnl held.
 */
static bool fdo_bridge_vid(struct net_device *br, struct net_device *in,
			   u16 tci, u16 *vid)
{
	u16 pvid = 0, proto;

	if (!br_vlan_enabled(br)) {
		*vid = 0;
		return true;
	}
	if (br_vlan_get_proto(br, &proto) || proto != ETH_P_8021Q)
		return false;
	br_vlan_get_pvid(in, &pvid);
	*vid = tci ? tci & VLAN_VID_MASK : pvid;
	return *vid;
}

/* On a VLAN-filtering bridge: is @in still a member of VLAN @vid (the PVID
 * already is for an untagged record) and @out too? @out_tagged: @out sends
 * @vid tagged. */
static bool fdo_bridge_vlan_ok(struct net_device *in, struct net_device *out,
			       u16 vid, u16 tci, bool *out_tagged)
{
	struct bridge_vlan_info info;

	if ((tci && br_vlan_get_info(in, vid, &info)) ||
	    br_vlan_get_info(out, vid, &info))
		return false;
	*out_tagged = !(info.flags & BRIDGE_VLAN_INFO_UNTAGGED);
	return true;
}

static const struct nf_hook_ops fdo_bridge_nf_ops;

/*
 * Return true if any bridge-family filter hook (nftables bridge chain, BPF,
 * ebtables, or unknown module) is registered on PRE_ROUTING, FORWARD, or
 * POST_ROUTING of init_net.  An L2_DA hardware entry matches only
 * (DA, SA, VID, EtherType), so any L3/L4 bridge rule would be bypassed
 * (we-are-mono/ASK A476).  br_netfilter's own default hooks (loaded on VyOS
 * with call-iptables=0, call-ip6tables=0) are allowed here and checked
 * per-frame via fdo_skb_has_nf_bridge(skb) in fdo_bridge_hook(). Note:
 * brnet->call_iptables is module-private in br_netfilter, so toggling
 * bridge-nf-call-iptables 0->1 at runtime blocks all new offloads
 * immediately while existing hardware records age out after bridge_idle_sec.
 * nftables chains that cannot drop or change a frame are allowed too (see
 * fdo_bridge_nft_chain_noop()).
 */
static inline bool fdo_skb_has_nf_bridge(const struct sk_buff *skb)
{
#if IS_ENABLED(CONFIG_BRIDGE_NETFILTER)
	return nf_bridge_info_exists(skb);
#else
	return false;
#endif
}

/*
 * True when an nf_tables bridge base chain cannot drop or change a frame:
 * policy accept and no active rule, or the first active rule is an
 * unconditional accept (optionally after a counter). VyOS renders such a
 * chain for every unconfigured `firewall bridge <hook> filter` (default
 * action accept), so it must not block bridge offload. Offloaded frames
 * skip the chain's counter. RCU read side.
 */
static bool fdo_bridge_nft_chain_noop(const struct nf_hook_ops *op)
{
#if IS_ENABLED(CONFIG_NF_TABLES)
	const struct nft_chain *chain = op->priv;
	const struct nft_expr *expr, *last;
	const struct nft_rule *rule;

	if (!chain || nft_base_chain(chain)->policy != NF_ACCEPT)
		return false;
	list_for_each_entry_rcu(rule, &chain->rules, list) {
		if (!nft_is_active(&init_net, rule))
			continue;
		nft_rule_for_each_expr(expr, last, rule) {
			const struct nft_immediate_expr *imm;

			if (!strcmp(expr->ops->type->name, "counter"))
				continue;
			if (strcmp(expr->ops->type->name, "immediate"))
				return false;
			imm = nft_expr_priv(expr);
			return imm->dreg == NFT_REG_VERDICT &&
			       imm->data.verdict.code == NF_ACCEPT;
		}
		return false;
	}
	return true;
#else
	return false;
#endif
}

static bool fdo_bridge_nf_filtered(void)
{
#if IS_ENABLED(CONFIG_NETFILTER_FAMILY_BRIDGE)
	static const unsigned int mask = BIT(NF_BR_PRE_ROUTING) |
					 BIT(NF_BR_FORWARD) |
					 BIT(NF_BR_POST_ROUTING);
	const struct nf_hook_entries *e;
	struct nf_hook_ops **ops;
	unsigned int i, j;
	bool filtered = false;

	rcu_read_lock();
	for (i = 0; i < ARRAY_SIZE(init_net.nf.hooks_bridge) && !filtered; i++) {
		if (!(mask & BIT(i)))
			continue;
		e = rcu_dereference(init_net.nf.hooks_bridge[i]);
		if (!e)
			continue;
		ops = nf_hook_entries_get_hook_ops(e);
		for (j = 0; j < e->num_hook_entries; j++) {
			const struct nf_hook_ops *op = READ_ONCE(ops[j]);

			if (op == &fdo_bridge_nf_ops)
				continue;
			if (op->hook_ops_type == NF_HOOK_OP_NF_TABLES &&
			    fdo_bridge_nft_chain_noop(op))
				continue;
			if (op->hook_ops_type != NF_HOOK_OP_UNDEFINED) {
				filtered = true;
				break;
			}
			/* Permit only br_netfilter's own fixed priorities. */
			if ((i == NF_BR_PRE_ROUTING || i == NF_BR_FORWARD) &&
			    op->priority == NF_BR_PRI_BRNF)
				continue;
			if (i == NF_BR_POST_ROUTING &&
			    op->priority == NF_BR_PRI_LAST)
				continue;
			filtered = true;
			break;
		}
	}
	rcu_read_unlock();
	return filtered;
#else
	return false;
#endif
}

/*
 * Would a record with @key (in -> out, bridge VLAN @vid) be correct now?
 * Fills the ingress port, the egress FQ and the action (what the bridge
 * does to the tag). rtnl held.
 */
static bool fdo_bridge_flow_ok(int br_ifindex, int in_ifindex, int out_ifindex,
			       const u8 *key, u16 vid, bool filtering,
			       u8 *iport, u32 *fqid, u8 *act)
{
	struct net_device *br = __dev_get_by_index(&init_net, br_ifindex);
	struct net_device *in = __dev_get_by_index(&init_net, in_ifindex);
	struct net_device *out = __dev_get_by_index(&init_net, out_ifindex);
	u16 tci = get_unaligned_be16(key + FDO_BRIDGE_K_TCI), v;
	u16 et = get_unaligned_be16(key + FDO_BRIDGE_K_ET);
	u8 fam = (et == ETH_P_IP) ? FDO_FAM_V4 :
		 (et == ETH_P_IPV6) ? FDO_FAM_V6 :
		 (FDO_FAM_V4 | FDO_FAM_V6);
	bool out_tagged = tci;
	bool vif = false;
	u8 eport;

	if (!READ_ONCE(fdo_bridge_ready) || !fdo_hw_bridge_offload_armed() ||
	    !fdo_bridge_ethertype_ok(et) ||
	    fdo_bridge_nf_filtered() ||
	    !br || !in || !out || in == out || !netif_is_bridge_master(br) ||
	    br_vlan_enabled(br) != filtering ||
	    !fdo_bridge_member_ok(in, br, iport) ||
	    !fdo_bridge_member_ok(out, br, &eport) ||
	    !fdo_bridge_dev_offloaded(br, fam) ||
	    fdo_hw_oif_fqid_cached(out_ifindex, fqid) ||
	    !fdo_bridge_vid(br, in, tci, &v) || v != vid ||
	    (filtering && !fdo_bridge_vlan_ok(in, out, vid, tci, &out_tagged)))
		return false;
	*act = out_tagged == !!tci ? FDO_BRIDGE_ACT_SAME :
	       tci ? FDO_BRIDGE_ACT_POP : FDO_BRIDGE_ACT_PUSH;
	if (*act != FDO_BRIDGE_ACT_SAME &&
	    !fdo_hw_bridge_vlan_armed_port(*iport))
		return false;
	if (*act == FDO_BRIDGE_ACT_PUSH && !fdo_vlan_push_only_enabled())
		return false;
	if (tci) {
		struct net_device *v;

		/* Reject only a VLAN vif stacked directly on @in (eth4.<vid>);
		 * __vlan_find_dev_deep_rcu() falls back to the bridge master
		 * and would match an IRB SVI (br0.<vid>), blocking tagged L2
		 * bridging whenever an SVI exists for that VLAN. */
		rcu_read_lock();
		v = __vlan_find_dev_deep_rcu(in, htons(ETH_P_8021Q),
					     tci & VLAN_VID_MASK);
		if (!v)
			v = __vlan_find_dev_deep_rcu(in, htons(ETH_P_8021AD),
						     tci & VLAN_VID_MASK);
		vif = v && vlan_dev_real_dev(v) == in;
		rcu_read_unlock();
	}
	return !vif &&
	       br_fdb_find_port(br, key + FDO_BRIDGE_K_DA, vid) == out &&
	       br_fdb_find_port(br, key + FDO_BRIDGE_K_SA, vid) == in;
}

static struct fdo_bridge_own *fdo_bridge_own_find(int br_ifindex,
						  int port_ifindex,
						  const u8 *addr, u16 vid)
{
	struct fdo_bridge_own *o;

	list_for_each_entry(o, &fdo_bridge_owns, node)
		if (o->br_ifindex == br_ifindex &&
		    o->port_ifindex == port_ifindex && o->vid == vid &&
		    ether_addr_equal(o->addr, addr))
			return o;
	return NULL;
}

static bool fdo_bridge_sa_in_use(int br_ifindex, int in_ifindex, const u8 *sa,
				 u16 vid)
{
	struct fdo_bridge_rec *r;

	list_for_each_entry(r, &fdo_bridge_recs, node)
		if (!r->dead && r->br_ifindex == br_ifindex &&
		    r->in_ifindex == in_ifindex && r->vid == vid &&
		    ether_addr_equal(r->key + FDO_BRIDGE_K_SA, sa))
			return true;
	return false;
}

/* Send one FDB notification for (@addr, @vid) on @port_ifindex to the
 * bridge (rtnl held). */
static int fdo_bridge_fdb_call(unsigned long event, int port_ifindex,
			       const u8 *addr, u16 vid, bool offloaded)
{
	struct net_device *dev = __dev_get_by_index(&init_net, port_ifindex);
	struct switchdev_notifier_fdb_info info = {
		.addr = addr,
		.vid = vid,
		.offloaded = offloaded,
	};

	if (!dev)
		return -ENODEV;
	return notifier_to_errno(call_switchdev_notifiers(event, dev,
							  &info.info, NULL));
}

/* The port (@addr, @vid) is behind in @br_ifindex's FDB, or 0. rtnl held. */
static int fdo_bridge_fdb_port(int br_ifindex, const u8 *addr, u16 vid)
{
	struct net_device *br = __dev_get_by_index(&init_net, br_ifindex);
	struct net_device *port;

	if (!br || !netif_is_bridge_master(br))
		return 0;
	port = br_fdb_find_port(br, addr, vid);
	return port ? port->ifindex : 0;
}

/*
 * @sa on @in_ifindex lost its last record: a taken-over entry is handed
 * back by deleting it (the bridge relearns the host from its next frame);
 * any other entry just loses its "offload" mark.
 */
static void fdo_bridge_sa_release(int br_ifindex, int in_ifindex, const u8 *sa,
				  u16 vid)
{
	struct fdo_bridge_own *o = fdo_bridge_own_find(br_ifindex, in_ifindex,
						       sa, vid);
	int now_on = fdo_bridge_fdb_port(br_ifindex, sa, vid);

	/* br_fdb_external_learn_del() finds the entry by (MAC, VID) alone:
	 * only touch it while it is still ours, on this port, and never
	 * user-added. A moved entry keeps our "offload" bit (the bridge never
	 * clears it): clear it unless records use the MAC on its new port. */
	if (now_on == in_ifindex && o && !fdo_bridge_user_mac(sa))
		fdo_bridge_fdb_call(SWITCHDEV_FDB_DEL_TO_BRIDGE, in_ifindex, sa,
				    vid, false);
	else if (now_on && !fdo_bridge_sa_in_use(br_ifindex, now_on, sa, vid))
		fdo_bridge_fdb_call(SWITCHDEV_FDB_OFFLOADED, now_on, sa, vid,
				    false);
	if (o) {
		list_del(&o->node);
		kfree(o);
	}
}

/* Remove @r from the hardware (unless its table is already gone) and the
 * list, then release its SA if nothing else uses it. */
static void fdo_bridge_account_rec_delta(struct fdo_bridge_rec *r,
					 u64 pkts, u64 bytes)
{
	u64 d_pkts, d_bytes, out_bytes;

	if (pkts <= r->pkts)
		return;
	d_pkts = pkts - r->pkts;
	d_bytes = bytes > r->bytes ? bytes - r->bytes : 0;
	r->pkts = pkts;
	r->bytes = bytes;

	out_bytes = d_bytes;
	if (r->act == FDO_BRIDGE_ACT_POP && out_bytes > d_pkts * VLAN_HLEN)
		out_bytes -= d_pkts * VLAN_HLEN;
	else if (r->act == FDO_BRIDGE_ACT_PUSH)
		out_bytes += d_pkts * VLAN_HLEN;

	fdo_port_stats_add(r->in_ifindex, d_pkts, d_bytes, 0, 0);
	fdo_port_stats_add(r->out_ifindex, 0, 0, d_pkts, out_bytes);
}

static int fdo_bridge_rec_del(struct fdo_bridge_rec *r)
{
	const u8 *sa = r->key + FDO_BRIDGE_K_SA;
	int rc;

	/* Identity alone cannot prove reclamation or egress-FQ quiescence. */
	if (r->unsettled && !r->dead)
		return -EBUSY;
	if (!r->dead) {
		u64 pkts = 0, bytes = 0;

		if (!fdo_hw_l2_record_hits(r->port, r->key, r->fe_token,
					   &pkts, &bytes))
			fdo_bridge_account_rec_delta(r, pkts, bytes);
		rc = fdo_hw_l2_record(r->port, r->key, r->fqid, r->act, r->vid,
				      r->fe_token, r->out_ifindex, false);
		if (rc == -EAGAIN)
			return rc;
		if (rc) {
			r->unsettled = true;
			pr_warn_ratelimited("fdo: bridge: delete %pM>%pM tci 0x%04x on port 0x%02x: %d; retaining unsettled record\n",
					    sa, r->key + FDO_BRIDGE_K_DA,
					    get_unaligned_be16(r->key + FDO_BRIDGE_K_TCI),
					    r->port, rc);
			return rc;
		}
	} else if (!r->unsettled && r->fqid) {
		fdo_hw_l2_fq_put(r->fqid, r->out_ifindex);
	}
	list_del(&r->node);
	fdo_bridge_n_recs--;
	if (!fdo_bridge_sa_in_use(r->br_ifindex, r->in_ifindex, sa, r->vid))
		fdo_bridge_sa_release(r->br_ifindex, r->in_ifindex, sa, r->vid);
	kfree(r);
	module_put(THIS_MODULE);
	return 0;
}

void fdo_bridge_vlan_pause(void)
{
	mutex_lock(&fdo_bridge_lock);
	fdo_bridge_vlan_paused = true;
	mutex_unlock(&fdo_bridge_lock);
	fdo_bridge_kick();
}

void fdo_bridge_vlan_resume(void)
{
	mutex_lock(&fdo_bridge_lock);
	fdo_bridge_vlan_paused = false;
	mutex_unlock(&fdo_bridge_lock);
	fdo_bridge_kick();
}

static int fdo_bridge_flush(bool vlan_only)
{
	struct fdo_bridge_rec *r, *tmp;
	int rc = 0;

	rtnl_lock();
	mutex_lock(&fdo_bridge_lock);
	if (!READ_ONCE(fdo_bridge_ready) && !list_empty(&fdo_bridge_recs)) {
		rc = -ESHUTDOWN;
		goto out;
	}
	list_for_each_entry(r, &fdo_bridge_recs, node) {
		if (r->unsettled) {
			rc = -EBUSY;
			goto out;
		}
	}
	list_for_each_entry_safe(r, tmp, &fdo_bridge_recs, node) {
		if (vlan_only &&
		    r->act != FDO_BRIDGE_ACT_POP && r->act != FDO_BRIDGE_ACT_PUSH)
			continue;
		rc = fdo_bridge_rec_del(r);
		if (rc)
			break;
	}
out:
	mutex_unlock(&fdo_bridge_lock);
	rtnl_unlock();
	return rc;
}

int fdo_bridge_vlan_flush(void)
{
	return fdo_bridge_flush(true);
}

int fdo_bridge_flush_all(void)
{
	return fdo_bridge_flush(false);
}

/* Revalidate every record against the live FDB, VLAN and port state. */
static void fdo_bridge_resync(void)
{
	struct fdo_bridge_rec *r, *tmp;
	u32 fqid;
	u8 iport, act;

	ASSERT_RTNL();
	lockdep_assert_held(&fdo_bridge_lock);

	list_for_each_entry_safe(r, tmp, &fdo_bridge_recs, node) {
		if (r->unsettled && !r->dead)
			continue;
		if (r->dead ||
		    !fdo_bridge_flow_ok(r->br_ifindex, r->in_ifindex,
					r->out_ifindex, r->key, r->vid,
					r->filtering, &iport, &fqid, &act) ||
		    iport != r->port || fqid != r->fqid || act != r->act)
			fdo_bridge_rec_del(r);
	}
}

static struct fdo_bridge_rec *fdo_bridge_rec_find(u8 port, const u8 *key)
{
	struct fdo_bridge_rec *r;

	list_for_each_entry(r, &fdo_bridge_recs, node)
		if (!r->dead && r->port == port &&
		    !memcmp(r->key, key, FMAN_PCD_FE_L2_DA_KEY_SIZE))
			return r;
	return NULL;
}

/* Install a record with ingress-form @key (in -> out via @br), if it
 * qualifies now. */
static void fdo_bridge_admit_key(struct net_device *br, struct net_device *in,
				 int out_ifindex, const u8 *key)
{
	const u8 *sa = key + FDO_BRIDGE_K_SA;
	struct fdo_bridge_rec *r;
	struct fdo_bridge_own *o;
	bool filtering;
	u32 fqid;
	u16 vid;
	u8 iport, act;
	int rc;

	if (!fdo_bridge_vid(br, in, get_unaligned_be16(key + FDO_BRIDGE_K_TCI),
			    &vid))
		return;
	filtering = br_vlan_enabled(br);
	if (!fdo_bridge_flow_ok(br->ifindex, in->ifindex, out_ifindex, key,
				vid, filtering, &iport, &fqid, &act) ||
	    fdo_bridge_rec_find(iport, key))
		return;
	if (fdo_bridge_n_recs >= FDO_BRIDGE_REC_MAX) {
		pr_warn_ratelimited("fdo: bridge: %u records, %pM>%pM stays in software\n",
				    fdo_bridge_n_recs, sa, key + FDO_BRIDGE_K_DA);
		return;
	}
	r = kzalloc(sizeof(*r), GFP_KERNEL);
	if (!r)
		return;
	r->fe_token = fman_pcd_fe_alloc_token();
	if (!r->fe_token) {
		kfree(r);
		pr_err_ratelimited("fdo: bridge: FE identity exhausted; record stays in software\n");
		return;
	}
	/* A retained record must outlive the port's independent module pin. */
	if (!try_module_get(THIS_MODULE)) {
		kfree(r);
		pr_warn_ratelimited("fdo: bridge: module unavailable; record stays in software\n");
		return;
	}
	rc = fdo_hw_l2_record(iport, key, fqid, act, vid, r->fe_token,
			      out_ifindex, true);
	if (rc) {
		pr_warn_ratelimited("fdo: bridge: add %pM>%pM tci 0x%04x act %u on port 0x%02x failed: %d\n",
				    sa, key + FDO_BRIDGE_K_DA,
				    get_unaligned_be16(key + FDO_BRIDGE_K_TCI),
				    act, iport, rc);
		kfree(r);
		module_put(THIS_MODULE);
		return;
	}
	r->br_ifindex = br->ifindex;
	r->in_ifindex = in->ifindex;
	r->out_ifindex = out_ifindex;
	r->port = iport;
	memcpy(r->key, key, sizeof(r->key));
	r->vid = vid;
	r->filtering = filtering;
	r->act = act;
	r->fqid = fqid;
	r->last_hit = jiffies;
	list_add_tail(&r->node, &fdo_bridge_recs);
	fdo_bridge_n_recs++;

	/* The SA's frames no longer reach the bridge: take a learned entry
	 * over so it does not age out, or just mark a user-added one. */
	if (fdo_bridge_own_find(br->ifindex, in->ifindex, sa, vid))
		return;
	if (fdo_bridge_user_mac(sa)) {
		fdo_bridge_fdb_call(SWITCHDEV_FDB_OFFLOADED, in->ifindex, sa,
				    vid, true);
		return;
	}
	o = kzalloc(sizeof(*o), GFP_KERNEL);
	if (!o)
		return;		/* the bridge ages it; the record goes with it */
	rc = fdo_bridge_fdb_call(SWITCHDEV_FDB_ADD_TO_BRIDGE, in->ifindex, sa,
				 vid, true);
	if (rc) {
		kfree(o);
		return;
	}
	o->br_ifindex = br->ifindex;
	o->port_ifindex = in->ifindex;
	ether_addr_copy(o->addr, sa);
	o->vid = vid;
	list_add_tail(&o->node, &fdo_bridge_owns);
}

/*
 * A candidate carries the egress tag; install the ingress form(s) it can
 * come from (header comment). The FDB check in each VLAN rejects a wrong
 * guess, and a record that is still wrong just never hits.
 */
static void fdo_bridge_admit(const struct fdo_bridge_cand *c)
{
	struct net_device *in = __dev_get_by_index(&init_net, c->in_ifindex);
	struct net_device *br = in && netif_is_bridge_port(in) ?
				netdev_master_upper_dev_get(in) : NULL;
	struct net_device *out;
	u16 etci = get_unaligned_be16(c->key + FDO_BRIDGE_K_TCI);
	u16 pin = 0, pout = 0;
	u8 key[FMAN_PCD_FE_L2_DA_KEY_SIZE];

	if (!br || !netif_is_bridge_master(br))
		return;
	if (br_vlan_enabled(br)) {
		out = __dev_get_by_index(&init_net, c->out_ifindex);
		br_vlan_get_pvid(in, &pin);
		if (out)
			br_vlan_get_pvid(out, &pout);
	}
	memcpy(key, c->key, sizeof(key));
	if (etci && etci == pin) {
		/* untagged on in, tagged by the bridge with PVID, PCP 0 */
		put_unaligned_be16(0, key + FDO_BRIDGE_K_TCI);
		fdo_bridge_admit_key(br, in, c->out_ifindex, key);
		return;
	}
	fdo_bridge_admit_key(br, in, c->out_ifindex, key);
	if (!etci && pout && pout != pin) {
		/* tagged with out's PVID on in, untagged by the bridge */
		put_unaligned_be16(pout, key + FDO_BRIDGE_K_TCI);
		fdo_bridge_admit_key(br, in, c->out_ifindex, key);
	}
}

static void fdo_bridge_work_fn(struct work_struct *w)
{
	unsigned int i, n = 0;

	rtnl_lock();
	/* Before fdo_bridge_lock: a role prepare re-enters it via quiesce. */
	fdo_bridge_reconcile_roles();
	(void)fdo_bridge_sync_classes_rtnl();
	mutex_lock(&fdo_bridge_lock);
	if (!fdo_bridge_vlan_paused) {
		spin_lock_bh(&fdo_bridge_cand_lock);
		n = fdo_bridge_n_cand;
		memcpy(fdo_bridge_cand_work, fdo_bridge_cand,
		       n * sizeof(*fdo_bridge_cand));
		fdo_bridge_n_cand = 0;
		spin_unlock_bh(&fdo_bridge_cand_lock);
	}

	fdo_bridge_resync();
	for (i = 0; i < n; i++)
		fdo_bridge_admit(&fdo_bridge_cand_work[i]);
	if (fdo_bridge_n_recs)	/* no-op while a pass is pending */
		queue_delayed_work(fdo_ctrl_wq, &fdo_bridge_age_work,
				   FDO_BRIDGE_AGE_PERIOD);
	mutex_unlock(&fdo_bridge_lock);
	/* Run class sync again after resync so any port whose stale L2 records
	 * were just removed (failed leave quiesce or bridge_offload=0) detaches
	 * its ETH-HXS L2_DA class immediately in the same work pass. */
	(void)fdo_bridge_sync_classes_rtnl();
	rtnl_unlock();
}

/* Delete records idle for their bridge's ageing time (0 = never).
 * ponytail: reads every record's count under rtnl, O(R x records per port)
 * memcmp (~tens of ms at the 2048 cap) every 5 s; read counts outside rtnl
 * or cache the record pointer if rtnl latency matters. */
static void fdo_bridge_age_fn(struct work_struct *w)
{
	struct fdo_bridge_rec *r, *tmp;
	unsigned long now = jiffies;
	u64 pkts, bytes;

	rtnl_lock();
	mutex_lock(&fdo_bridge_lock);
	list_for_each_entry_safe(r, tmp, &fdo_bridge_recs, node) {
		struct net_device *br = __dev_get_by_index(&init_net,
							   r->br_ifindex);
		unsigned long age = br ?
			clock_t_to_jiffies(br_get_ageing_time(br)) : 0;
		int rc = -ENOENT;

		if (r->unsettled)
			continue;
		if (!r->dead)
			rc = fdo_hw_l2_record_hits(r->port, r->key, r->fe_token,
						   &pkts, &bytes);
		if (rc == -ESTALE) {
			r->unsettled = true;
			pr_warn_ratelimited("fdo: bridge: stats identity changed on port 0x%02x; retaining unsettled record\n",
					    r->port);
			continue;
		}
		if (!rc && pkts != r->pkts) {
			fdo_bridge_account_rec_delta(r, pkts, bytes);
			r->last_hit = now;
		} else if (age && time_after_eq(now, r->last_hit + age)) {
			fdo_bridge_rec_del(r);
		}
	}
	fdo_bridge_resync();
	if (fdo_bridge_n_recs)	/* no-op while a pass is pending */
		queue_delayed_work(fdo_ctrl_wq, &fdo_bridge_age_work,
				   FDO_BRIDGE_AGE_PERIOD);
	mutex_unlock(&fdo_bridge_lock);
	rtnl_unlock();
}

/* A void disengage result cannot settle an earlier failed deletion. Keep
 * those records tracked even when the port changes role. */
void fdo_bridge_forget_port(u8 hw_port_id)
{
	struct fdo_bridge_rec *r;

	mutex_lock(&fdo_bridge_lock);
	list_for_each_entry(r, &fdo_bridge_recs, node)
		if (r->port == hw_port_id && !r->unsettled)
			r->dead = true;
	mutex_unlock(&fdo_bridge_lock);
	fdo_bridge_kick();
}

/*
 * NF_BR_FORWARD, after the bridge filter: note IPv4/IPv6 unicast between
 * two L2 ports, with its egress 802.1Q tag (hwaccel; in-band tagged frames
 * carry 0x8100 as EtherType and are skipped). Softirq; never blocks, drops
 * candidates when full.
 */
static unsigned int fdo_bridge_hook(void *priv, struct sk_buff *skb,
				    const struct nf_hook_state *state)
{
	const struct ethhdr *eth = eth_hdr(skb);
	struct fdo_bridge_cand *c;
	unsigned long now = jiffies;
	unsigned int slot;
	u16 tci = 0;
	u32 h;
	u8 port;

	if (skb_vlan_tag_present(skb)) {
		if (skb->vlan_proto != htons(ETH_P_8021Q))
			return NF_ACCEPT;
		tci = skb_vlan_tag_get(skb);
	}
	/* Hook-table policy (fdo_bridge_nf_filtered) is checked once per
	 * candidate in fdo_bridge_flow_ok(), not per frame. */
	if (!fdo_hw_bridge_offload_armed() ||
	    fdo_skb_has_nf_bridge(skb) ||
	    !fdo_bridge_ethertype_ok(ntohs(eth->h_proto)) ||
	    !is_valid_ether_addr(eth->h_dest) ||
	    !is_valid_ether_addr(eth->h_source) ||
	    fdo_hw_dev_port(state->in, &port) || !fdo_hw_port_is_l2(port) ||
	    fdo_hw_dev_port(state->out, &port) || !fdo_hw_port_is_l2(port))
		return NF_ACCEPT;

	/* h_dest and h_source are adjacent: hash both MACs at once. */
	h = jhash(eth->h_dest, 2 * ETH_ALEN,
		  (u32)state->in->ifindex << 16 ^ state->out->ifindex ^
		  (u32)tci << 8 ^ (__force u32)eth->h_proto);
	slot = h & (FDO_BRIDGE_SEEN - 1);
	if (READ_ONCE(fdo_bridge_seen[slot].hash) == h &&
	    time_before(now, READ_ONCE(fdo_bridge_seen[slot].at) + HZ))
		return NF_ACCEPT;
	WRITE_ONCE(fdo_bridge_seen[slot].hash, h);
	WRITE_ONCE(fdo_bridge_seen[slot].at, now);

	spin_lock(&fdo_bridge_cand_lock);
	if (fdo_bridge_n_cand < FDO_BRIDGE_CAND_MAX) {
		c = &fdo_bridge_cand[fdo_bridge_n_cand++];
		c->in_ifindex = state->in->ifindex;
		c->out_ifindex = state->out->ifindex;
		fdo_bridge_key(c->key, eth->h_dest, eth->h_source, tci,
			       eth->h_proto);
	}
	spin_unlock(&fdo_bridge_cand_lock);
	fdo_bridge_kick();
	return NF_ACCEPT;
}

static const struct nf_hook_ops fdo_bridge_nf_ops = {
	.hook     = fdo_bridge_hook,
	.pf       = NFPROTO_BRIDGE,
	.hooknum  = NF_BR_FORWARD,
	.priority = NF_BR_PRI_LAST,
};

/* FDB changes: remember user-added and local MACs (never taken over), then
 * let the worker revalidate. Atomic context. */
static int fdo_bridge_fdb_notifier(struct notifier_block *nb,
				   unsigned long event, void *ptr)
{
	struct switchdev_notifier_fdb_info *fdb_info;

	if (event != SWITCHDEV_FDB_ADD_TO_DEVICE &&
	    event != SWITCHDEV_FDB_DEL_TO_DEVICE)
		return NOTIFY_DONE;
	fdb_info = container_of(ptr, struct switchdev_notifier_fdb_info, info);
	if (fdb_info->added_by_user || fdb_info->is_local)
		set_bit(jhash(fdb_info->addr, ETH_ALEN, 0) & 4095,
			fdo_bridge_user_macs);
	/* G5a: retire routed flows that egress to this MAC on another port. */
	fdo_flow_fdb_change(fdb_info->addr,
			    event == SWITCHDEV_FDB_ADD_TO_DEVICE ?
			    switchdev_notifier_info_to_dev(ptr)->ifindex : 0);
	fdo_bridge_kick();
	return NOTIFY_DONE;
}

static struct notifier_block fdo_bridge_fdb_nb = {
	.notifier_call = fdo_bridge_fdb_notifier,
};

/*
 * Blocking chain: STP state, port flags, VLAN filtering/protocol and port
 * VLAN membership/PVID change which records are valid. Port flags only
 * reach us as PRE_BRIDGE_FLAGS (no driver claims the attribute, so the
 * bridge never sends BRIDGE_FLAGS); the flags are applied before the worker
 * gets rtnl.
 */
static int fdo_bridge_blocking_notifier(struct notifier_block *nb,
					unsigned long event, void *ptr)
{
	struct switchdev_notifier_port_attr_info *attr = ptr;
	struct switchdev_notifier_port_obj_info *obj = ptr;

	switch (event) {
	case SWITCHDEV_PORT_ATTR_SET:
		switch (attr->attr->id) {
		case SWITCHDEV_ATTR_ID_PORT_STP_STATE:
		case SWITCHDEV_ATTR_ID_PORT_PRE_BRIDGE_FLAGS:
		case SWITCHDEV_ATTR_ID_PORT_BRIDGE_FLAGS:
		case SWITCHDEV_ATTR_ID_BRIDGE_VLAN_FILTERING:
		case SWITCHDEV_ATTR_ID_BRIDGE_VLAN_PROTOCOL:
			fdo_bridge_kick();
			break;
		default:
			break;
		}
		break;
	case SWITCHDEV_PORT_OBJ_ADD:
	case SWITCHDEV_PORT_OBJ_DEL:
		if (obj->obj->id == SWITCHDEV_OBJ_ID_PORT_VLAN)
			fdo_bridge_kick();
		break;
	default:
		break;
	}
	return NOTIFY_DONE;
}

static struct notifier_block fdo_bridge_blocking_nb = {
	.notifier_call = fdo_bridge_blocking_notifier,
};

/*
 * Withdraw records for one ingress before its FE profile is detached.  A
 * failed delete stays listed and vetoes the upper-device change: asking FMan
 * to switch profiles with an uncertain bridge owner is never safe.
 */
int fdo_bridge_dev_quiesce(u8 hw_port_id, int ifindex)
{
	struct fdo_bridge_rec *r, *tmp;
	int rc = 0;

	ASSERT_RTNL();
	mutex_lock(&fdo_bridge_lock);
	list_for_each_entry(r, &fdo_bridge_recs, node) {
		bool match = (hw_port_id != 0xff && r->port == hw_port_id) ||
			     (ifindex > 0 &&
			      (r->in_ifindex == ifindex ||
			       r->out_ifindex == ifindex));

		if (match && r->unsettled && !r->dead) {
			rc = -EBUSY;
			goto out;
		}
	}
	list_for_each_entry_safe(r, tmp, &fdo_bridge_recs, node) {
		bool match = (hw_port_id != 0xff && r->port == hw_port_id) ||
			     (ifindex > 0 &&
			      (r->in_ifindex == ifindex ||
			       r->out_ifindex == ifindex));

		if (!match)
			continue;
		rc = fdo_bridge_rec_del(r);
		if (rc)
			break;
	}
out:
	mutex_unlock(&fdo_bridge_lock);
	return rc;
}

int fdo_bridge_port_quiesce(u8 hw_port_id)
{
	return fdo_bridge_dev_quiesce(hw_port_id, 0);
}

/*
 * Settle a pending role generation to the profile of the port's live
 * membership: finish a detach that did not complete, then engage.  Errors
 * that a newer policy made final (operator engage/disengage, retained FE,
 * vanished device) drop the generation; transient ones keep it pending with
 * admission closed.  Called under rtnl, never under fdo_bridge_lock (the
 * prepare re-enters it through owner quiesce).
 */
static void fdo_bridge_reconcile_port(unsigned int port_id)
{
	struct fdo_bridge_role_state *state = &fdo_bridge_role[port_id];
	enum fman_pcd_fe_profile profile;
	struct net_device *dev;
	bool detached;
	u8 family, port;
	u64 seq;
	int rc = 0;

	ASSERT_RTNL();
	if (!state->pending)
		return;
	dev = __dev_get_by_index(&init_net, state->dev_ifindex);
	if (!dev || fdo_hw_dev_port(dev, &port) || port != port_id) {
		fdo_pr_info("bridge: role generation %llu port 0x%02x device gone; dropped\n",
			    state->generation, port_id);
		state->pending = false;
		return;
	}
	profile = fdo_bridge_port_profile(dev);
	family = state->family_mask;
	seq = state->policy_seq;
	if (state->needs_prepare) {
		rc = fdo_hw_offload_role_prepare(port_id, profile, true,
						 &family, &detached, &seq,
						 state->policy_seq);
		/* Keep the saved family across a failure that closed it. */
		if (seq) {
			state->family_mask = family;
			state->policy_seq = seq;
		}
		if (!rc)
			state->needs_prepare = false;
	}
	if (!rc)
		rc = fdo_hw_offload_role_commit(port_id, profile, family, seq);
	if (!rc) {
		if (family)
			fdo_pr_info("bridge: role generation %llu port 0x%02x reconciled to profile %d\n",
				    state->generation, port_id, profile);
		else
			fdo_pr_info("bridge: role generation %llu port 0x%02x idle; cleared\n",
				    state->generation, port_id);
		state->pending = false;
	} else if (rc == -ESTALE || rc == -EACCES || rc == -ESHUTDOWN) {
		fdo_pr_err("bridge: role generation %llu port 0x%02x abandoned: %d\n",
			   state->generation, port_id, rc);
		state->pending = false;
	} else {
		pr_err_ratelimited("fdo: bridge: role generation %llu port 0x%02x reconcile failed: %d; admission remains closed\n",
				   state->generation, port_id, rc);
	}
}

static void fdo_bridge_reconcile_roles(void)
{
	unsigned int port_id;

	for (port_id = 0; port_id < ARRAY_SIZE(fdo_bridge_role); port_id++)
		fdo_bridge_reconcile_port(port_id);
}

/*
 * netdevice chain (rtnl held): a bridge join or leave switches an engaged
 * port's role (D1); any upper change (VLAN vifs included) can change which
 * records are valid.
 */
static int fdo_bridge_role_prechange(struct net_device *dev,
				     struct netdev_notifier_changeupper_info *info)
{
	struct fdo_bridge_role_state *state;
	enum fman_pcd_fe_profile profile;
	u8 port, family = 0;
	u64 policy_seq = 0;
	bool detached = false;
	int rc;

	if (!info->upper_dev || !netif_is_bridge_master(info->upper_dev) ||
	    fdo_hw_dev_port(dev, &port))
		return NOTIFY_OK;

	/* G5b mixed-profile IRB: primary row 0 stays ROUTED across join/leave.
	 * On leave: withdraw routed flows first (so G4 reattach on detach sees
	 * an empty row 0), quiesce BOTH ingress and peer egress bridge records
	 * referencing @dev, then detach the secondary L2_DA class.
	 * On join: pause G4 UDP admission, withdraw stale routed flows, and
	 * detach G4 UDP/ESP before CHANGEUPPER attaches the L2_DA class. */
	if (fdo_hw_irb_mixed_enabled()) {
		if (!info->linking) {
			rc = fdo_flow_port_withdraw(port, dev->ifindex);
			if (rc)
				fdo_pr_err("bridge: G5b leave %s %s: routed withdraw failed: %d (leave proceeds)\n",
					   netdev_name(dev),
					   netdev_name(info->upper_dev), rc);
			rc = fdo_bridge_dev_quiesce(port, dev->ifindex);
			if (!rc)
				rc = fdo_hw_l2_class_detach(port);
			if (rc)
				fdo_pr_err("bridge: G5b leave %s %s: L2 class quiesce/detach failed: %d (leave proceeds)\n",
					   netdev_name(dev),
					   netdev_name(info->upper_dev), rc);
			fdo_bridge_kick();
			return NOTIFY_OK;
		}
		if (fdo_hw_port_family_mask(port)) {
			bool drop_g4 = fdo_hw_bridge_offload_armed() &&
				       fdo_hw_port_has_g4(port);

			if (drop_g4)
				fdo_hw_g4_pause_port(port);
			rc = fdo_flow_port_withdraw(port, dev->ifindex);
			if (rc) {
				if (drop_g4)
					fdo_hw_g4_resume_port(port);
			} else if (drop_g4) {
				rc = fdo_hw_g4_detach_port(port);
			}
			if (rc) {
				fdo_pr_err("bridge: G5b veto join %s %s: routed/G4 quiesce failed: %d\n",
					   netdev_name(dev),
					   netdev_name(info->upper_dev), rc);
				return notifier_from_errno(rc);
			}
			/* If a later notifier vetoes the join (no CHANGEUPPER),
			 * wake bridge work promptly to restore suspended G4. */
			if (drop_g4)
				fdo_bridge_kick();
		}
		return NOTIFY_OK;
	}

	profile = fdo_bridge_profile_for(info->linking ?
					 info->upper_dev : NULL);
	state = &fdo_bridge_role[port];

	/* One role generation at a time: settle the previous one first. */
	fdo_bridge_reconcile_port(port);
	if (state->pending) {
		rc = -EBUSY;
		goto fail;
	}

	/*
	 * Leaving while L2-owned records exist requires identified withdrawal
	 * before FMan can prove the FE detached.  Join has no bridge records yet.
	 */
	if (!info->linking) {
		rc = fdo_bridge_port_quiesce(port);
		if (rc)
			goto record;
	}
	rc = fdo_hw_offload_role_prepare(port, profile, true, &family,
					 &detached, &policy_seq, 0);
	if (rc) {
		if (rc == -ESTALE || rc == -EACCES || rc == -ESHUTDOWN)
			goto fail;
		goto record;
	}
	if (!detached)
		return NOTIFY_OK;

	state->needs_prepare = false;
	goto pending;

record:
	/* The prepare may have closed the family; reconcile must reopen it. */
	state->needs_prepare = true;
pending:
	state->pending = true;
	state->dev_ifindex = dev->ifindex;
	state->family_mask = policy_seq ? family : 0;
	state->policy_seq = policy_seq;
	state->generation = ++fdo_bridge_role_generation;
	fdo_bridge_kick();
	if (!rc)
		return NOTIFY_OK;
fail:
	fdo_pr_err("bridge: %s %s %s: FE role prechange failed: %d%s\n",
		   info->linking ? "veto" : "reconcile after",
		   netdev_name(dev), netdev_name(info->upper_dev), rc,
		   info->linking ? "" : " (leave proceeds)");
	/* The kernel ignores an unlink veto; an errno would only cut the chain. */
	return info->linking ? notifier_from_errno(rc) : NOTIFY_OK;
}

static int fdo_bridge_netdev_notifier(struct notifier_block *nb,
				      unsigned long event, void *ptr)
{
	struct net_device *dev = netdev_notifier_info_to_dev(ptr);
	struct netdev_notifier_changeupper_info *info = ptr;
	u8 port;

	if (event == NETDEV_PRECHANGEUPPER)
		return fdo_bridge_role_prechange(dev, info);
	if (event == NETDEV_CHANGEADDR && fdo_hw_irb_mixed_enabled()) {
		if (netif_is_bridge_master(dev)) {
			struct net_device *lower;
			struct list_head *iter;

			netdev_for_each_lower_dev(dev, lower, iter)
				fdo_bridge_sync_port_class(lower);
		} else if (netif_is_bridge_port(dev)) {
			fdo_bridge_sync_port_class(dev);
		}
		return NOTIFY_DONE;
	}
	if (event != NETDEV_CHANGEUPPER)
		return NOTIFY_DONE;
	/* Membership is final now: settle this port's generation and G5b class. */
	if (info->upper_dev && netif_is_bridge_master(info->upper_dev) &&
	    !fdo_hw_dev_port(dev, &port)) {
		fdo_bridge_reconcile_port(port);
		fdo_bridge_sync_port_class(dev);
	}
	fdo_bridge_kick();
	return NOTIFY_DONE;
}

static struct notifier_block fdo_bridge_netdev_nb = {
	.notifier_call = fdo_bridge_netdev_notifier,
};

int fdo_bridge_init(void)
{
	int rc;

	INIT_WORK(&fdo_bridge_work, fdo_bridge_work_fn);
	INIT_DELAYED_WORK(&fdo_bridge_age_work, fdo_bridge_age_fn);
	WRITE_ONCE(fdo_bridge_ready, true);

	rc = register_switchdev_notifier(&fdo_bridge_fdb_nb);
	if (rc) {
		fdo_pr_err("bridge: register_switchdev_notifier failed: %d\n", rc);
		goto err;
	}
	fdo_bridge_notifiers_registered = true;

	rc = register_switchdev_blocking_notifier(&fdo_bridge_blocking_nb);
	if (rc) {
		fdo_pr_err("bridge: register_switchdev_blocking_notifier failed: %d\n", rc);
		goto err_blocking;
	}
	fdo_bridge_blocking_registered = true;

	rc = register_netdevice_notifier(&fdo_bridge_netdev_nb);
	if (rc) {
		fdo_pr_err("bridge: register_netdevice_notifier failed: %d\n", rc);
		goto err_netdev;
	}
	fdo_bridge_netdev_registered = true;

	rc = nf_register_net_hook(&init_net, &fdo_bridge_nf_ops);
	if (rc) {
		fdo_pr_err("bridge: nf_register_net_hook failed: %d\n", rc);
		goto err_hook;
	}
	fdo_bridge_hook_registered = true;

	fdo_pr_info("bridge: flow offload ready (T-M6-2 B7b, bridge_offload=%d)\n",
		    fdo_hw_bridge_offload_armed());
	return 0;

err_hook:
	unregister_netdevice_notifier(&fdo_bridge_netdev_nb);
	fdo_bridge_netdev_registered = false;
err_netdev:
	unregister_switchdev_blocking_notifier(&fdo_bridge_blocking_nb);
	fdo_bridge_blocking_registered = false;
err_blocking:
	unregister_switchdev_notifier(&fdo_bridge_fdb_nb);
	fdo_bridge_notifiers_registered = false;
err:
	WRITE_ONCE(fdo_bridge_ready, false);
	cancel_work_sync(&fdo_bridge_work);
	cancel_delayed_work_sync(&fdo_bridge_age_work);
	return rc;
}

void fdo_bridge_exit(void)
{
	struct fdo_bridge_rec *r, *tmp;

	if (fdo_bridge_hook_registered) {
		nf_unregister_net_hook(&init_net, &fdo_bridge_nf_ops);
		fdo_bridge_hook_registered = false;
	}
	if (fdo_bridge_netdev_registered) {
		unregister_netdevice_notifier(&fdo_bridge_netdev_nb);
		fdo_bridge_netdev_registered = false;
	}
	if (fdo_bridge_blocking_registered) {
		unregister_switchdev_blocking_notifier(&fdo_bridge_blocking_nb);
		fdo_bridge_blocking_registered = false;
	}
	if (fdo_bridge_notifiers_registered) {
		unregister_switchdev_notifier(&fdo_bridge_fdb_nb);
		fdo_bridge_notifiers_registered = false;
	}

	/* Nothing can queue new work now; flush what's in flight. */
	WRITE_ONCE(fdo_bridge_ready, false);
	cancel_work_sync(&fdo_bridge_work);
	cancel_delayed_work_sync(&fdo_bridge_age_work);

	/* Hand every taken-over entry back; records go with the port tables
	 * when fdo_hw tears the ports down. */
	rtnl_lock();
	mutex_lock(&fdo_bridge_lock);
	list_for_each_entry_safe(r, tmp, &fdo_bridge_recs, node) {
		r->dead = true;
		fdo_bridge_rec_del(r);
	}
	fdo_bridge_n_cand = 0;
	mutex_unlock(&fdo_bridge_lock);
	rtnl_unlock();

	fdo_pr_dbg("bridge: exit\n");
}
