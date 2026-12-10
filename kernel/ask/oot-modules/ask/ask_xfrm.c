// SPDX-License-Identifier: GPL-2.0
/*
 * ASK2 - XFRM packet offload. XFRM is the only source of SAs. The SEC does the
 * crypto, the sequence numbers and the replay window; XFRM does the rest for
 * every packet (XFRM_DEV_OFFLOAD_FLAG_CPU). FMan does not feed the SEC yet.
 */

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/rtnetlink.h>
#include <net/xfrm.h>
#include <soc/fsl/caam_esp.h>
#include "include/ask_internal.h"

/*
 * Fill in the SEC's parameters for @x, or refuse it. XFRM does not process the
 * packets of an offloaded SA, so anything the SEC would ignore is refused here.
 * The caller adds the output queue and buffer pool, and must send only IPv4
 * packets to an outbound SA: the key manager leaves the inner family open
 * (XFRM_STATE_AF_UNSPEC), while the SEC always writes "IPv4 inside".
 */
int ask_xfrm_params(const struct xfrm_state *x, struct caam_esp_params *p)
{
	const struct xfrm_replay_state_esn *esn = x->replay_esn;
	bool encap = x->xso.dir == XFRM_DEV_OFFLOAD_OUT;

	if (x->xso.type != XFRM_DEV_OFFLOAD_PACKET ||
	    (!encap && x->xso.dir != XFRM_DEV_OFFLOAD_IN) ||
	    x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_ACQ)
		return -EOPNOTSUPP;
	if (x->id.proto != IPPROTO_ESP || x->props.mode != XFRM_MODE_TUNNEL ||
	    x->props.family != AF_INET || x->inner_mode.family != AF_INET)
		return -EOPNOTSUPP;
	if (!x->aead && (!x->ealg || !x->aalg))
		return -EOPNOTSUPP;
	if (x->props.flags & ~(XFRM_STATE_NOPMTUDISC | XFRM_STATE_AF_UNSPEC) ||
	    x->props.extra_flags || x->encap || x->calg || x->coaddr || x->tfcpad || x->security)
		return -EOPNOTSUPP;
	/* A mark or an inbound interface ID would have to be checked per packet. */
	if (x->mark.m || x->props.smark.m || (!encap && x->if_id))
		return -EOPNOTSUPP;

	*p = (struct caam_esp_params) {
		.encap = encap,
		.spi = x->id.spi,
		.saddr = x->props.saddr.a4,
		.daddr = x->id.daddr.a4,
		.copy_df = !(x->props.flags & XFRM_STATE_NOPMTUDISC),
	};
	/* caam_esp_sa_create() knows which algorithms the SEC has. */
	if (x->aead) {
		p->cipher = x->aead->alg_name;
		p->key = (const u8 *)x->aead->alg_key;
		p->key_len = x->aead->alg_key_len / 8;
		p->icv_len = x->aead->alg_icv_len / 8;
	} else {
		p->cipher = x->ealg->alg_name;
		p->key = (const u8 *)x->ealg->alg_key;
		p->key_len = x->ealg->alg_key_len / 8;
		p->auth = x->aalg->alg_name;
		p->auth_key = (const u8 *)x->aalg->alg_key;
		p->auth_key_len = x->aalg->alg_key_len / 8;
		p->icv_len = x->aalg->alg_trunc_len / 8;
	}
	/* Windows above 32 use replay_esn without extended sequence numbers too. */
	if (encap) {
		p->last_seq = esn ? esn->oseq : x->replay.oseq;
	} else {
		p->last_seq = esn ? esn->seq : x->replay.seq;
		p->replay_window = esn ? esn->replay_window : x->props.replay_window;
	}
	return 0;
}

/* Off until the path has passed its board tests (plans/ASK2-IPSEC-OFFLOAD-PLAN.md). */
static bool ask_ipsec;
module_param_named(ipsec, ask_ipsec, bool, 0444);
MODULE_PARM_DESC(ipsec, "Offer IPsec packet offload on the FMan ports (test only)");

struct ask_xfrm_sa {
	struct list_head list;
	struct work_struct work;
	struct caam_esp_sa *sec;
	const struct xfrm_state *x;	/* valid while on the list */
};

static LIST_HEAD(ask_xfrm_sas);
static DEFINE_SPINLOCK(ask_xfrm_lock);

static void ask_xfrm_sa_release(struct work_struct *work)
{
	struct ask_xfrm_sa *sa = container_of(work, struct ask_xfrm_sa, work);

	synchronize_net();	/* ask_xfrm_output() and _input() */
	caam_esp_sa_destroy(sa->sec);	/* reports and keeps what it cannot stop */
	kfree(sa);
}

static int ask_xfrm_state_add(struct net_device *dev, struct xfrm_state *x,
			      struct netlink_ext_ack *extack)
{
	struct caam_esp_params p;
	struct ask_xfrm_sa *sa;
	int ret;
	u8 port;

	/* A placeholder while the key manager negotiates: no keys yet. */
	if (x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_ACQ)
		return 0;
	if (ask_hw_dev_port(dev, &port) || !(ask_hw_port_family_mask(port) & ASK_FAM_V4)) {
		NL_SET_ERR_MSG(extack, "ask: IPv4 offload is not enabled on this port");
		return -EOPNOTSUPP;
	}
	ret = ask_xfrm_params(x, &p);
	if (ret) {
		NL_SET_ERR_MSG(extack, "ask: the SEC cannot run this kind of SA");
		return ret;
	}
	sa = kzalloc(sizeof(*sa), GFP_KERNEL);
	if (!sa)
		return -ENOMEM;
	sa->sec = caam_esp_sa_create(&p);
	if (IS_ERR(sa->sec)) {
		ret = PTR_ERR(sa->sec);
		kfree(sa);
		NL_SET_ERR_MSG(extack, "ask: the SEC refused the SA");
		return ret;
	}
	INIT_WORK(&sa->work, ask_xfrm_sa_release);
	sa->x = x;
	x->xso.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
	WRITE_ONCE(x->xso.offload_handle, (unsigned long)sa);
	spin_lock_bh(&ask_xfrm_lock);
	list_add(&sa->list, &ask_xfrm_sas);
	spin_unlock_bh(&ask_xfrm_lock);
	return 0;
}

/* Must not sleep. */
static void ask_xfrm_state_delete(struct net_device *dev, struct xfrm_state *x)
{
	struct ask_xfrm_sa *sa = (void *)x->xso.offload_handle;

	if (!sa)
		return;
	WRITE_ONCE(x->xso.offload_handle, 0);
	spin_lock_bh(&ask_xfrm_lock);
	list_del(&sa->list);
	spin_unlock_bh(&ask_xfrm_lock);
	queue_work(system_unbound_wq, &sa->work);
}

/* Both run under rcu_read_lock(). */
static int ask_xfrm_output(struct xfrm_state *x, struct sk_buff *skb)
{
	struct ask_xfrm_sa *sa = (void *)READ_ONCE(x->xso.offload_handle);

	return sa ? caam_esp_output(sa->sec, skb) : -EINVAL;
}

static int ask_xfrm_input(struct xfrm_state *x, struct sk_buff *skb)
{
	struct ask_xfrm_sa *sa = (void *)READ_ONCE(x->xso.offload_handle);

	return sa ? caam_esp_input(sa->sec, skb) : -EINVAL;
}

/* Caller holds ask_xfrm_lock. The fields xfrm_state_find() compares. */
static bool ask_xfrm_tmpl_offloaded(const struct net_device *dev, const struct xfrm_tmpl *t)
{
	const struct ask_xfrm_sa *sa;

	list_for_each_entry(sa, &ask_xfrm_sas, list) {
		const struct xfrm_state *x = sa->x;

		if (x->xso.dir == XFRM_DEV_OFFLOAD_OUT && x->xso.dev == dev &&
		    x->id.spi == t->id.spi && x->id.proto == t->id.proto &&
		    x->props.reqid == t->reqid && x->props.mode == t->mode &&
		    x->props.family == t->encap_family &&
		    xfrm_addr_equal(&x->id.daddr, &t->id.daddr, t->encap_family))
			return true;
	}
	return false;
}

/*
 * XFRM pairs an offloaded policy only with offloaded SAs. strongSwan's "auto"
 * asks for each separately, so a policy whose SA was refused is refused as well:
 * both then run in software. A trap policy names no SPI yet.
 */
static int ask_xfrm_policy_add(struct xfrm_policy *xp, struct netlink_ext_ack *extack)
{
	bool ok = true;
	int i;

	spin_lock_bh(&ask_xfrm_lock);
	for (i = 0; i < xp->xfrm_nr && xp->xdo.dir == XFRM_DEV_OFFLOAD_OUT; i++)
		if (xp->xfrm_vec[i].id.spi &&
		    !ask_xfrm_tmpl_offloaded(xp->xdo.dev, &xp->xfrm_vec[i]))
			ok = false;
	spin_unlock_bh(&ask_xfrm_lock);
	if (!ok) {
		NL_SET_ERR_MSG(extack, "ask: the SA of this policy is not offloaded");
		return -EOPNOTSUPP;
	}
	/* The SEC checks no selectors: XFRM must. */
	xp->xdo.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
	return 0;
}

/*
 * Never called: ask_xfrm_params() refuses ESN. Without the op XFRM fails
 * strongSwan's second try (crypto offload) instead of using software.
 */
static void ask_xfrm_advance_esn(struct xfrm_state *x)
{
}

static const struct xfrmdev_ops ask_xfrmdev_ops = {
	.xdo_dev_state_add	= ask_xfrm_state_add,
	.xdo_dev_state_delete	= ask_xfrm_state_delete,
	.xdo_dev_state_advance_esn = ask_xfrm_advance_esn,
	.xdo_dev_policy_add	= ask_xfrm_policy_add,
	.xdo_dev_packet_output	= ask_xfrm_output,
	.xdo_dev_packet_input	= ask_xfrm_input,
};

void ask_xfrm_attach(void)
{
	struct net_device *dev;
	u8 port;

	if (!ask_ipsec)
		return;
	rtnl_lock();
	for_each_netdev(&init_net, dev) {
		if (dev->xfrmdev_ops || ask_hw_dev_port(dev, &port))
			continue;
		dev->xfrmdev_ops = &ask_xfrmdev_ops;
		/* All three, or the next feature update clears the bit. */
		dev->hw_features |= NETIF_F_HW_ESP;
		dev->wanted_features |= NETIF_F_HW_ESP;
		dev->features |= NETIF_F_HW_ESP;
		netdev_features_change(dev);
	}
	rtnl_unlock();
	/* XFRM calls the ops without a module reference: never unload again. */
	__module_get(THIS_MODULE);
	ask_pr_info("IPsec packet offload is offered (test only)\n");
}
