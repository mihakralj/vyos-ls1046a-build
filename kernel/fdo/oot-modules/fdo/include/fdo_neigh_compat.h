/* SPDX-License-Identifier: GPL-2.0 */
#ifndef FDO_NEIGH_COMPAT_H
#define FDO_NEIGH_COMPAT_H

#include <linux/version.h>
#include <net/arp.h>
#include <net/ndisc.h>

static inline struct neigh_table *fdo_arp_table(const struct net_device *dev)
{
#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 4, 0)
	return arp_table(dev_net(dev));
#else
	return &arp_tbl;
#endif
}

static inline struct neigh_table *fdo_nd_table(const struct net_device *dev)
{
#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 4, 0)
	return nd_table(dev_net(dev));
#else
	return &nd_tbl;
#endif
}

#endif
