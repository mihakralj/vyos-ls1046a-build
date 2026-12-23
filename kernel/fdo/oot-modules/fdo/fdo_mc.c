// SPDX-License-Identifier: GPL-2.0
/*
 * FDO multicast intake (W3-5 / G6, specs/w3-5-multicast-replicate-spec.md).
 *
 * Default off: with fdo.mc_offload=0 (the default) nothing here registers
 * and fdo.ko behaves exactly as before. With mc_offload=1 at load time the
 * module follows, in init_net:
 *   - routed IPv4/IPv6 multicast: ipmr/ip6mr vifs and MFC entries of the
 *     default mroute table through the FIB notifier chain;
 *   - bridged multicast: switchdev PORT_MDB (member port) and HOST_MDB
 *     (copy to CPU) objects;
 *   - link state: NETDEV_UP/DOWN/CHANGE park and restore listeners,
 *     NETDEV_UNREGISTER forgets the port;
 * into the bounded group table of fdo_mc_core.c, and reports admissions,
 * fallback reasons and the INV0 SYNCs a hardware chain would need through
 * the read-only fdo.mc_stats parameter.
 *
 * Nothing is programmed into FMan. The (S|*, G, iif) table and the
 * REPLICATE_PKT (0x02) chain encoding have no proven MURAM/ehash layout or
 * owner yet, so this is a shadow intake: switchdev objects are never
 * claimed, so the bridge keeps the entries in software, and MFC entries
 * are never flagged as offloaded.
 */
#include <linux/if_bridge.h>
#include <linux/in6.h>
#include <linux/module.h>
#include <linux/mroute.h>
#include <linux/mroute6.h>
#include <linux/mroute_base.h>
#include <linux/netdevice.h>
#include <linux/rtnetlink.h>
#include <linux/spinlock.h>
#include <linux/vmalloc.h>
#include <net/fib_notifier.h>
#include <net/ipv6.h>
#include <net/switchdev.h>

#include "fdo_internal.h"
#include "fdo_mc.h"

static bool fdo_mc_offload;
module_param_named(mc_offload, fdo_mc_offload, bool, 0444);
MODULE_PARM_DESC(mc_offload,
		 "W3-5 multicast MFC/MDB intake into the bounded group table (no FMan programming); default off");

struct fdo_mc_vifs {
	s32 ifindex[FDO_MC_MAX_VIFS];
	u8 ok[FDO_MC_MAX_VIFS];
};

/* Notifier callbacks run in process context (the FIB chain under RCU). */
static DEFINE_SPINLOCK(fdo_mc_lock);
static struct fdo_mc_table *fdo_mc_tbl;
static struct fdo_mc_vifs fdo_mc_vif[2];	/* [0] ipmr, [1] ip6mr */
static u32 fdo_mc_events;
static bool fdo_mc_nd_on, fdo_mc_sd_on, fdo_mc_fib_on;

static struct fdo_mc_vifs *fdo_mc_vifs_of(u8 kind)
{
	return &fdo_mc_vif[kind == FDO_MC_IP6];
}

static bool fdo_mc_dev_ok(struct net_device *dev)
{
	u8 port;

	return dev && !fdo_hw_dev_port(dev, &port);
}

/* Caller holds rcu_read_lock(). */
static bool fdo_mc_ifindex_down(s32 ifindex)
{
	struct net_device *dev = dev_get_by_index_rcu(&init_net, ifindex);

	return !dev || !netif_oper_up(dev);
}

static void fdo_mc_vif_event(u8 kind, unsigned long event,
			     const struct vif_entry_notifier_info *vi)
{
	struct fdo_mc_vifs *v = fdo_mc_vifs_of(kind);
	unsigned short bad = kind == FDO_MC_IP4 ? VIFF_TUNNEL | VIFF_REGISTER :
						  MIFF_REGISTER;
	unsigned int i = vi->vif_index;

	if (vi->tb_id != RT_TABLE_DEFAULT || i >= FDO_MC_MAX_VIFS)
		return;
	if (v->ifindex[i])
		fdo_mc_port_remove(fdo_mc_tbl, v->ifindex[i], FDO_MC_KIND_BIT(kind));
	v->ifindex[i] = 0;
	v->ok[i] = 0;
	if (event != FIB_EVENT_VIF_ADD || !vi->dev)
		return;
	v->ifindex[i] = vi->dev->ifindex;
	v->ok[i] = !(vi->vif_flags & bad) && fdo_mc_dev_ok(vi->dev);
}

static void fdo_mc_mfc_event(u8 kind, unsigned long event,
			     const struct mfc_entry_notifier_info *mi)
{
	struct fdo_mc_listener l[FDO_MC_MAX_LISTENERS];
	struct fdo_mc_vifs *v = fdo_mc_vifs_of(kind);
	const struct mr_mfc *c = mi->mfc;
	struct fdo_mc_key k = { .kind = kind };
	unsigned int gflags = 0, n, i;
	enum fdo_mc_reason r;

	if (mi->tb_id != RT_TABLE_DEFAULT) {
		if (event != FIB_EVENT_ENTRY_DEL)
			fdo_mc_tbl->refused[FDO_MC_R_MRT_TABLE]++;
		return;
	}
	if (kind == FDO_MC_IP4) {
		const struct mfc_cache *mc = container_of(c, struct mfc_cache, _c);

		memcpy(k.src, &mc->mfc_origin, sizeof(mc->mfc_origin));
		memcpy(k.grp, &mc->mfc_mcastgrp, sizeof(mc->mfc_mcastgrp));
		k.any_src = mc->mfc_origin == htonl(INADDR_ANY);
	} else {
		const struct mfc6_cache *mc = container_of(c, struct mfc6_cache, _c);

		memcpy(k.src, &mc->mf6c_origin, sizeof(mc->mf6c_origin));
		memcpy(k.grp, &mc->mf6c_mcastgrp, sizeof(mc->mf6c_mcastgrp));
		k.any_src = ipv6_addr_any(&mc->mf6c_origin);
	}
	r = fdo_mc_mfc_lower(v->ifindex, v->ok, c->mfc_parent,
			     c->mfc_un.res.ttls, c->mfc_un.res.minvif,
			     c->mfc_un.res.maxvif, l, &n, &k.iif);
	if (event == FIB_EVENT_ENTRY_DEL) {
		if (k.iif)
			fdo_mc_del(fdo_mc_tbl, &k, NULL);
		return;
	}
	if (r) {
		if (k.iif)
			fdo_mc_refuse(fdo_mc_tbl, &k, r, NULL);
		else
			fdo_mc_tbl->refused[r]++;
		return;
	}
	rcu_read_lock();
	if (fdo_mc_ifindex_down(k.iif))
		gflags |= FDO_MC_GF_IIF_DOWN;
	for (i = 0; i < n; i++)
		if (fdo_mc_ifindex_down(l[i].oif))
			l[i].flags |= FDO_MC_LF_DOWN;
	rcu_read_unlock();
	/*
	 * Local membership on the ingress (ip_check_mc_rcu()) is not exported
	 * to modules, so routed groups carry no copy-to-CPU listener yet; that
	 * gate belongs to the hardware stage.
	 */
	fdo_mc_set(fdo_mc_tbl, &k, l, n, gflags, NULL);
}

static int fdo_mc_fib_event(struct notifier_block *nb, unsigned long event,
			    void *ptr)
{
	struct fib_notifier_info *info = ptr;
	u8 kind;

	if (info->family == RTNL_FAMILY_IPMR)
		kind = FDO_MC_IP4;
	else if (info->family == RTNL_FAMILY_IP6MR)
		kind = FDO_MC_IP6;
	else
		return NOTIFY_DONE;

	spin_lock_bh(&fdo_mc_lock);
	fdo_mc_events++;
	switch (event) {
	case FIB_EVENT_VIF_ADD:
	case FIB_EVENT_VIF_DEL:
		fdo_mc_vif_event(kind, event,
				 container_of(info, struct vif_entry_notifier_info, info));
		break;
	case FIB_EVENT_ENTRY_ADD:
	case FIB_EVENT_ENTRY_REPLACE:
	case FIB_EVENT_ENTRY_DEL:
		fdo_mc_mfc_event(kind, event,
				 container_of(info, struct mfc_entry_notifier_info, info));
		break;
	}
	spin_unlock_bh(&fdo_mc_lock);
	return NOTIFY_DONE;
}

/* register_fib_notifier() retries its dump: start the routed state over. */
static void fdo_mc_fib_flush(struct notifier_block *nb)
{
	spin_lock_bh(&fdo_mc_lock);
	fdo_mc_flush(fdo_mc_tbl, FDO_MC_KIND_BIT(FDO_MC_IP4) |
				 FDO_MC_KIND_BIT(FDO_MC_IP6));
	memset(fdo_mc_vif, 0, sizeof(fdo_mc_vif));
	spin_unlock_bh(&fdo_mc_lock);
}

static struct notifier_block fdo_mc_fib_nb = {
	.notifier_call = fdo_mc_fib_event,
};

/* Deferred switchdev objects are delivered under rtnl. */
static int fdo_mc_sd_event(struct notifier_block *nb, unsigned long event,
			   void *ptr)
{
	struct switchdev_notifier_port_obj_info *oi = ptr;
	struct net_device *dev = switchdev_notifier_info_to_dev(ptr);
	const struct switchdev_obj_port_mdb *mdb;
	struct fdo_mc_key k = { .kind = FDO_MC_L2 };
	struct fdo_mc_listener l = {};
	struct net_device *br;
	bool add = event == SWITCHDEV_PORT_OBJ_ADD;

	if (event != SWITCHDEV_PORT_OBJ_ADD && event != SWITCHDEV_PORT_OBJ_DEL)
		return NOTIFY_DONE;
	if (oi->obj->id != SWITCHDEV_OBJ_ID_PORT_MDB &&
	    oi->obj->id != SWITCHDEV_OBJ_ID_HOST_MDB)
		return NOTIFY_DONE;
	if (!net_eq(dev_net(dev), &init_net))
		return NOTIFY_DONE;

	mdb = SWITCHDEV_OBJ_PORT_MDB(oi->obj);
	br = oi->obj->id == SWITCHDEV_OBJ_ID_HOST_MDB ? oi->obj->orig_dev :
		netdev_master_upper_dev_get(dev);
	if (!br || !netif_is_bridge_master(br))
		return NOTIFY_DONE;
	k.iif = br->ifindex;
	k.vid = mdb->vid;
	memcpy(k.grp, mdb->addr, ETH_ALEN);
	l.oif = dev->ifindex;
	l.vid = mdb->vid;
	if (!netif_oper_up(dev))
		l.flags = FDO_MC_LF_DOWN;

	spin_lock_bh(&fdo_mc_lock);
	fdo_mc_events++;
	if (oi->obj->id == SWITCHDEV_OBJ_ID_HOST_MDB)
		fdo_mc_host(fdo_mc_tbl, &k, add, NULL);
	else if (add)
		fdo_mc_join(fdo_mc_tbl, &k, &l, fdo_mc_dev_ok(dev), NULL);
	else
		fdo_mc_leave(fdo_mc_tbl, &k, l.oif, l.vid, NULL);
	spin_unlock_bh(&fdo_mc_lock);
	return NOTIFY_DONE;
}

static struct notifier_block fdo_mc_sd_nb = {
	.notifier_call = fdo_mc_sd_event,
};

static int fdo_mc_nd_event(struct notifier_block *nb, unsigned long event,
			   void *ptr)
{
	struct net_device *dev = netdev_notifier_info_to_dev(ptr);
	unsigned int i, f;

	if (!net_eq(dev_net(dev), &init_net))
		return NOTIFY_DONE;

	spin_lock_bh(&fdo_mc_lock);
	switch (event) {
	case NETDEV_UP:
	case NETDEV_DOWN:
	case NETDEV_CHANGE:
		fdo_mc_port_state(fdo_mc_tbl, dev->ifindex, !netif_oper_up(dev),
				  FDO_MC_KINDS_ALL);
		break;
	case NETDEV_UNREGISTER:
		fdo_mc_port_remove(fdo_mc_tbl, dev->ifindex, FDO_MC_KINDS_ALL);
		for (f = 0; f < ARRAY_SIZE(fdo_mc_vif); f++)
			for (i = 0; i < FDO_MC_MAX_VIFS; i++)
				if (fdo_mc_vif[f].ifindex[i] == dev->ifindex) {
					fdo_mc_vif[f].ifindex[i] = 0;
					fdo_mc_vif[f].ok[i] = 0;
				}
		break;
	}
	spin_unlock_bh(&fdo_mc_lock);
	return NOTIFY_DONE;
}

static struct notifier_block fdo_mc_nd_nb = {
	.notifier_call = fdo_mc_nd_event,
};

static int fdo_mc_stats_get(char *buf, const struct kernel_param *kp)
{
	unsigned int installed = 0, listeners = 0, i;
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	int len, n;

	if (!READ_ONCE(fdo_mc_tbl))
		return scnprintf(buf, PAGE_SIZE, "off\n");

	spin_lock_bh(&fdo_mc_lock);
	for (i = 0; i < FDO_MC_MAX_GROUPS; i++) {
		n = fdo_mc_chain_build(&fdo_mc_tbl->g[i], c);
		installed += n > 0;
		listeners += fdo_mc_tbl->g[i].n;
	}
	len = scnprintf(buf, PAGE_SIZE,
			"groups=%u installable=%u listeners=%u syncs=%u events=%u join_lossy=%u hw=none\n",
			fdo_mc_tbl->n_groups, installed, listeners,
			fdo_mc_tbl->syncs, fdo_mc_events,
			fdo_mc_tbl->join_lossy);
	for (i = 1; i < FDO_MC_R_NR; i++)
		len += scnprintf(buf + len, PAGE_SIZE - len, "refused_%s=%u\n",
				 fdo_mc_reason_name(i), fdo_mc_tbl->refused[i]);
	spin_unlock_bh(&fdo_mc_lock);
	return len;
}

static const struct kernel_param_ops fdo_mc_stats_ops = {
	.get = fdo_mc_stats_get,
};
module_param_cb(mc_stats, &fdo_mc_stats_ops, NULL, 0444);
MODULE_PARM_DESC(mc_stats,
		 "Read-only W3-5 multicast group table counters (fallback reasons, INV0 SYNCs a chain would need)");

/*
 * Bridge MDB members that joined before the switchdev notifier existed are
 * not replayed; with a bridge already present, incremental L2 groups could
 * miss a member, so they are not created at all (join_lossy).
 */
static bool fdo_mc_bridge_present(void)
{
	struct net_device *dev;
	bool found = false;

	rtnl_lock();
	for_each_netdev(&init_net, dev)
		if (netif_is_bridge_master(dev)) {
			found = true;
			break;
		}
	rtnl_unlock();
	return found;
}

void fdo_mc_exit(void)
{
	struct fdo_mc_table *t = fdo_mc_tbl;

	if (!t)
		return;
	if (fdo_mc_fib_on)
		unregister_fib_notifier(&init_net, &fdo_mc_fib_nb);
	if (fdo_mc_sd_on)
		unregister_switchdev_blocking_notifier(&fdo_mc_sd_nb);
	if (fdo_mc_nd_on)
		unregister_netdevice_notifier(&fdo_mc_nd_nb);
	fdo_mc_fib_on = fdo_mc_sd_on = fdo_mc_nd_on = false;
	/* FIB notifier callbacks run under RCU. */
	synchronize_rcu();
	spin_lock_bh(&fdo_mc_lock);
	WRITE_ONCE(fdo_mc_tbl, NULL);
	spin_unlock_bh(&fdo_mc_lock);
	vfree(t);
}

/* An experimental intake never blocks fdo.ko: failures leave it off. */
int fdo_mc_init(void)
{
	struct fdo_mc_table *t;
	int rc;

	if (!fdo_mc_offload)
		return 0;

	t = vzalloc(sizeof(*t));
	if (!t) {
		fdo_pr_warn("mc_offload: no memory for the group table, staying off\n");
		return 0;
	}
	t->join_lossy = fdo_mc_bridge_present();
	WRITE_ONCE(fdo_mc_tbl, t);

	rc = register_netdevice_notifier(&fdo_mc_nd_nb);
	if (rc)
		goto err;
	fdo_mc_nd_on = true;
	rc = register_switchdev_blocking_notifier(&fdo_mc_sd_nb);
	if (rc)
		goto err;
	fdo_mc_sd_on = true;
	rc = register_fib_notifier(&init_net, &fdo_mc_fib_nb, fdo_mc_fib_flush,
				   NULL);
	if (rc)
		goto err;
	fdo_mc_fib_on = true;
	fdo_pr_info("mc_offload: MFC/MDB intake on (max %u groups x %u listeners, shadow table, no FMan programming)\n",
		    FDO_MC_MAX_GROUPS, FDO_MC_MAX_LISTENERS);
	return 0;
err:
	fdo_pr_warn("mc_offload: notifier registration failed (%d), staying off\n",
		    rc);
	fdo_mc_exit();
	return 0;
}
