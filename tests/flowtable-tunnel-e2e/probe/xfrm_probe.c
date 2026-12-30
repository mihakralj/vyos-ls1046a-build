// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Stand-in for a crypto device with XFRM_DEV_OFFLOAD_FLAG_CPU (board patch
 * 4034). The type's own software functions do the work, so an "offloaded" SA
 * still carries traffic. iproute2 before 6.2 can only ask for crypto offload of
 * a state, so state_add turns that into packet offload.
 */
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/rtnetlink.h>
#include <net/xfrm.h>

static char *dev = "vs";
module_param(dev, charp, 0444);
static bool vti = true;	/* what fdo.ko does with ipsec_vti=1 */
module_param(vti, bool, 0644);

static int xp_state_add(struct net_device *ndev, struct xfrm_state *x,
			struct netlink_ext_ack *extack)
{
	x->xso.type = XFRM_DEV_OFFLOAD_PACKET;
	x->xso.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
#ifdef XFRM_DEV_OFFLOAD_FLAG_IF_FLOW
	if (x->if_id && READ_ONCE(vti))
		x->xso.flags |= XFRM_DEV_OFFLOAD_FLAG_IF_FLOW;
#endif
	return 0;
}

static void xp_state_delete(struct net_device *ndev, struct xfrm_state *x)
{
}

static int xp_policy_add(struct xfrm_policy *xp, struct netlink_ext_ack *extack)
{
	xp->xdo.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
	return 0;
}

static int xp_output(struct xfrm_state *x, struct sk_buff *skb)
{
	return x->type->output(x, skb);
}

static int xp_input(struct xfrm_state *x, struct sk_buff *skb)
{
	return x->type->input(x, skb);
}

static const struct xfrmdev_ops xp_ops = {
	.xdo_dev_state_add	= xp_state_add,
	.xdo_dev_state_delete	= xp_state_delete,
	.xdo_dev_policy_add	= xp_policy_add,
	.xdo_dev_packet_output	= xp_output,
	.xdo_dev_packet_input	= xp_input,
};

static int __init xp_init(void)
{
	struct net_device *ndev = dev_get_by_name(&init_net, dev);

	if (!ndev)
		return -ENODEV;
	rtnl_lock();
	ndev->xfrmdev_ops = &xp_ops;
	rtnl_unlock();
	dev_put(ndev);
	return 0;
}
module_init(xp_init);

MODULE_DESCRIPTION("Crypto-only packet offload device for tests");
MODULE_LICENSE("GPL");
