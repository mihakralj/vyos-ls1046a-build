// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Stand-in for a flowtable hardware driver. Logs each rule nf_flow_table offers
 * for a flow and refuses it, so the flow stays in software and is offered again
 * on the next refresh. MACs are decoded from the raw 32-bit mangle words the
 * way fdo.ko's fdo_tnl_eth_mangle() does.
 */
#include <linux/module.h>
#include <linux/netdevice.h>
#include <net/flow_offload.h>
#include <net/ip_tunnels.h>
#include <net/netfilter/nf_flow_table.h>
#include <net/pkt_cls.h>
#include <net/xfrm.h>

static LIST_HEAD(probe_block_list);

static int probe_replace(struct net_device *dev, struct flow_cls_offload *f)
{
	const struct flow_action_entry *act;
	const struct flow_offload_tuple *tuple = (void *)f->cookie;
	const struct ip_tunnel_info *tun = NULL;
	const struct xfrm_state *x;
	const char *out = "none";
	u8 hdr[16] = {};
	char enc[128] = "none";
	struct net_device *idev;
	char in[IFNAMSIZ] = "none";
	u16 proto = 0;
	int i, b, decap = 0;

	if (flow_rule_match_key(f->rule, FLOW_DISSECTOR_KEY_BASIC)) {
		struct flow_match_basic m;

		flow_rule_match_basic(f->rule, &m);
		proto = ntohs(m.key->n_proto);
	}
	if (flow_rule_match_key(f->rule, FLOW_DISSECTOR_KEY_META)) {
		struct flow_match_meta m;

		flow_rule_match_meta(f->rule, &m);
		idev = dev_get_by_index(&init_net, m.key->ingress_ifindex);
		if (idev)
			strscpy(in, idev->name, sizeof(in));
		dev_put(idev);
	}
	flow_action_for_each(i, act, &f->rule->action) {
		switch (act->id) {
		case FLOW_ACTION_REDIRECT:
			out = netdev_name(act->dev);
			break;
		case FLOW_ACTION_TUNNEL_ENCAP:
			tun = act->tunnel;
			break;
		case FLOW_ACTION_TUNNEL_DECAP:
			decap = 1;
			break;
		case FLOW_ACTION_MANGLE:
			if (act->mangle.htype != FLOW_ACT_MANGLE_HDR_TYPE_ETH ||
			    act->mangle.offset > 8)
				break;
			for (b = 0; b < 4; b++)
				if (!((const u8 *)&act->mangle.mask)[b])
					hdr[act->mangle.offset + b] =
						((const u8 *)&act->mangle.val)[b];
			break;
		default:
			break;
		}
	}
	if (tun && tun->mode & IP_TUNNEL_INFO_IPV6)
		snprintf(enc, sizeof(enc), "v6,%pI6c,%pI6c,ttl%u,tos%u,label%x",
			 &tun->key.u.ipv6.src, &tun->key.u.ipv6.dst,
			 tun->key.ttl, tun->key.tos, ntohl(tun->key.label));
	else if (tun)
		snprintf(enc, sizeof(enc), "v4,%pI4,%pI4,ttl%u,tos%u,label0",
			 &tun->key.u.ipv4.src, &tun->key.u.ipv4.dst,
			 tun->key.ttl, tun->key.tos);

	/* fdo.ko finds the SA of a flow the same way: the rule does not name it. */
	x = tuple->xmit_type == FLOW_OFFLOAD_XMIT_XFRM ?
		dst_xfrm(tuple->dst_cache) : NULL;
	pr_info("FTP proto=%04x out=%s dmac=%pM smac=%pM encap=%s decap=%d spi=%x if_id=%u mtu=%u in=%s\n",
		proto, out, hdr, hdr + 6, enc, decap,
		x ? ntohl(x->id.spi) : 0, x ? x->if_id : 0, tuple->mtu, in);
	return -EOPNOTSUPP;
}

static int probe_block_cb(enum tc_setup_type type, void *type_data, void *priv)
{
	struct flow_cls_offload *f = type_data;

	if (type != TC_SETUP_CLSFLOWER || f->command != FLOW_CLS_REPLACE)
		return -EOPNOTSUPP;
	return probe_replace(priv, f);
}

static int probe_indr_cb(struct net_device *dev, struct Qdisc *sch, void *priv,
			 enum tc_setup_type type, void *type_data, void *data,
			 void (*cleanup)(struct flow_block_cb *block_cb))
{
	struct flow_block_offload *bo = type_data;
	struct flow_block_cb *cb;

	if (type != TC_SETUP_FT || !dev)
		return -EOPNOTSUPP;

	bo->driver_block_list = &probe_block_list;
	switch (bo->command) {
	case FLOW_BLOCK_BIND:
		cb = flow_indr_block_cb_alloc(probe_block_cb, dev, dev, NULL, bo,
					      dev, sch, data, priv, cleanup);
		if (IS_ERR(cb))
			return PTR_ERR(cb);
		flow_block_cb_add(cb, bo);
		list_add_tail(&cb->driver_list, &probe_block_list);
		return 0;
	case FLOW_BLOCK_UNBIND:
		cb = flow_block_cb_lookup(bo->block, probe_block_cb, dev);
		if (!cb)
			return -ENOENT;
		flow_indr_block_cb_remove(cb, bo);
		list_del(&cb->driver_list);
		return 0;
	default:
		return -EOPNOTSUPP;
	}
}

static int __init probe_init(void)
{
	return flow_indr_dev_register(probe_indr_cb, NULL);
}
module_init(probe_init);

MODULE_DESCRIPTION("Flowtable offload rule logger for tests");
MODULE_LICENSE("GPL");
