// SPDX-License-Identifier: GPL-2.0
/* Host harness for fdo_bridge_dev_offloaded(), extracted into offloaded.h. */
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

typedef uint8_t u8;
#define V4 1
#define V6 2
#define ASSERT_RTNL() ((void)0)

struct list_head { int unused; };
enum kind { PORT, VLAN, BRIDGE, BOND, OTHER };
struct net_device { enum kind kind; u8 port, mask; struct net_device *lower[4]; };

static struct net_device *ports[8];
static bool is_vlan_dev(const struct net_device *d) { return d->kind == VLAN; }
static struct net_device *vlan_dev_real_dev(const struct net_device *d)
{
	struct net_device *r = d->lower[0];

	return r->kind == VLAN ? vlan_dev_real_dev(r) : r;
}
static bool netif_is_bridge_master(const struct net_device *d) { return d->kind == BRIDGE; }
static bool netif_is_bond_master(const struct net_device *d) { return d->kind == BOND; }
static int fdo_hw_dev_port(struct net_device *d, u8 *port)
{
	if (d->kind != PORT)
		return -1;
	*port = d->port;
	ports[d->port] = d;
	return 0;
}
static u8 fdo_hw_port_family_mask(u8 port) { return ports[port]->mask; }
#define netdev_for_each_lower_dev(dev, l, iter) \
	(void)(iter); \
	for (int _i = 0; _i < 4 && ((l) = (dev)->lower[_i]); _i++)

#include "offloaded.h"

int main(void)
{
	struct net_device e1 = { PORT, 1, 0, { 0 } };
	struct net_device e3 = { PORT, 3, V4 | V6, { 0 } };
	struct net_device e4 = { PORT, 4, V4, { 0 } };
	struct net_device wlan = { OTHER, 0, 0, { 0 } };
	struct net_device v3 = { VLAN, 0, 0, { &e3 } };
	struct net_device q3 = { VLAN, 0, 0, { &v3 } };
	struct net_device v1 = { VLAN, 0, 0, { &e1 } };
	struct net_device br = { BRIDGE, 0, 0, { &e3, &e4 } };
	struct net_device bond = { BOND, 0, 0, { &e3, &e4 } };

	/* A VLAN follows its port. */
	assert(fdo_bridge_dev_offloaded(&v3, V4) && fdo_bridge_dev_offloaded(&q3, V6));
	assert(!fdo_bridge_dev_offloaded(&v1, V4));
	/* A bridge needs every port, for this family. */
	assert(fdo_bridge_dev_offloaded(&br, V4) && !fdo_bridge_dev_offloaded(&br, V6));
	br.lower[2] = &e1;
	assert(!fdo_bridge_dev_offloaded(&br, V4));
	e1.mask = V4;
	assert(fdo_bridge_dev_offloaded(&br, V4));
	br.lower[2] = &wlan;
	assert(!fdo_bridge_dev_offloaded(&br, V4));
	br.lower[2] = &v3;
	assert(fdo_bridge_dev_offloaded(&br, V4));
	br.lower[2] = &bond;
	assert(fdo_bridge_dev_offloaded(&br, V4));
	e4.mask = 0;
	assert(!fdo_bridge_dev_offloaded(&bond, V4));
	br.lower[0] = NULL;
	assert(!fdo_bridge_dev_offloaded(&br, V4));
	puts("fdo_bridge_all_ports: OK");
	return 0;
}
