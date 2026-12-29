"""Exercise the VLAN lookup and PCP admission code without a dataplane."""

import re
from pathlib import Path

import pytest
from _c_coverage import run_harness, source_fragment

pytestmark = pytest.mark.host
FDO = Path(__file__).resolve().parents[1] / "kernel/fdo/oot-modules/fdo"

HARNESS = r"""
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <linux/if_ether.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
#define BIT(n) (1U << (n))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define VLAN_VID_MASK 0x0fff
#define VLAN_PRIO_SHIFT 13
#define rcu_dereference(p) (p)
#define READ_ONCE(x) (x)
#define pr_info_ratelimited(...) ((void)0)
@DEFS@

struct vlan_priority_tci_mapping {
	unsigned int priority;
	u16 vlan_qos;
	struct vlan_priority_tci_mapping *next;
};
struct vlan_dev_priv {
	unsigned int nr_egress_mappings;
	struct vlan_priority_tci_mapping *egress_priority_map[16];
};
struct net_device {
	struct net_device *lower;
	struct net_device *upper[4];
	struct vlan_dev_priv *vlan;
	u16 vid, tpid;
	int ifindex;
};
struct fdo_flow_key {
	u8 l3_proto, nat_flags, nat_src_ip[16], nat_dst_ip[16];
	u16 nat_sport, nat_dport, pppoe_push_sid;
	unsigned int vlan_edit_flags;
	u16 vlan_push_tci, vlan_push_tpid, vlan_push_tci2, vlan_push_tpid2;
};
struct netdev_nested_priv {
	void *data;
};

static bool is_vlan_dev(const struct net_device *dev) { return dev->vlan != NULL; }
static const struct vlan_dev_priv *vlan_dev_priv(const struct net_device *dev)
{
	return dev->vlan;
}
static struct net_device *vlan_dev_real_dev(const struct net_device *dev)
{
	return dev->lower;
}
static struct net_device *__vlan_find_dev_deep_rcu(struct net_device *dev, u16 tpid, u16 vid)
{
	for (size_t i = 0; i < ARRAY_SIZE(dev->upper); i++) {
		struct net_device *upper = dev->upper[i];
		if (upper && is_vlan_dev(upper) && upper->tpid == tpid && upper->vid == vid)
			return upper;
	}
	return NULL;
}
static u16 vlan_dev_get_egress_qos_mask(struct net_device *dev, unsigned int priority)
{
	const struct vlan_priority_tci_mapping *map = dev->vlan->egress_priority_map[priority & 15];
	for (; map; map = map->next)
		if (map->priority == priority)
			return map->vlan_qos;
	return 0;
}
static int netdev_walk_all_upper_dev_rcu(struct net_device *dev,
				       int (*visit)(struct net_device *, struct netdev_nested_priv *),
				       struct netdev_nested_priv *priv)
{
	for (size_t i = 0; i < ARRAY_SIZE(dev->upper); i++) {
		struct net_device *upper = dev->upper[i];
		if (upper && (visit(upper, priv) || netdev_walk_all_upper_dev_rcu(upper, visit, priv)))
			return 1;
	}
	return 0;
}

enum {
	FLOW_ACTION_REDIRECT, FLOW_ACTION_MIRRED, FLOW_ACTION_CSUM, FLOW_ACTION_PTYPE,
	FLOW_ACTION_ACCEPT, FLOW_ACTION_MANGLE, FLOW_ACTION_ADD, FLOW_ACTION_VLAN_POP,
	FLOW_ACTION_VLAN_PUSH, FLOW_ACTION_PPPOE_PUSH, FLOW_ACTION_VLAN_MANGLE,
	FLOW_ACTION_VLAN_PUSH_ETH, FLOW_ACTION_VLAN_POP_ETH, FLOW_ACTION_TUNNEL_ENCAP,
};
enum {
	FLOW_ACT_MANGLE_HDR_TYPE_ETH, FLOW_ACT_MANGLE_HDR_TYPE_IP4,
	FLOW_ACT_MANGLE_HDR_TYPE_IP6, FLOW_ACT_MANGLE_HDR_TYPE_TCP,
	FLOW_ACT_MANGLE_HDR_TYPE_UDP,
};
struct flow_action_entry {
	int id;
	union {
		struct net_device *dev;
		struct { u16 vid, proto; u8 prio; } vlan;
		struct { u16 sid; } pppoe;
		struct { int htype; u32 offset, val, mask; } mangle;
		const struct ip_tunnel_info *tunnel;
	};
};
struct flow_action {
	int num_entries;
	struct flow_action_entry entries[4];
};
struct flow_rule { struct flow_action action; };
struct flow_cls_offload { unsigned long cookie; struct flow_rule rule; };
#define flow_cls_offload_flow_rule(f) (&(f)->rule)
#define flow_action_for_each(i, act, a) \
	for ((i) = 0; (i) < (a)->num_entries && ((act) = &(a)->entries[i]); (i)++)

static bool fdo_qinq_offload;
static bool vlan_armed = true;
static bool fdo_hw_vlan_offload_armed(void) { return vlan_armed; }
static bool fdo_hw_nat44_offload_armed(void) { return false; }
static bool fdo_hw_nat66_offload_armed(void) { return false; }
struct fdo_tnl_params { u8 mode; };
struct fdo_tnl_eth { u8 hdr[12]; u16 cov; bool bad; };
struct fdo_tnl_path { struct fdo_tnl_params p; struct fdo_tnl_eth eth; };
static bool fdo_tnl_enabled(void) { return false; }
static void fdo_tnl_eth_mangle(struct fdo_tnl_eth *e, u32 offset, u32 mask, u32 val)
{
	(void)offset; (void)mask; (void)val;
	e->bad = true;
}
static int fdo_tnl_info_params(const struct ip_tunnel_info *info, struct fdo_tnl_params *p)
{
	(void)info; (void)p;
	return -EOPNOTSUPP;
}

@INTENT@
@CODE@
#line 1 "vlan_egress_harness.c"
static void check_vlan_actions(void)
{
	struct net_device dev = {.ifindex = 42};
	struct flow_cls_offload flow = {.rule.action = {.num_entries = 2, .entries = {
		{.id = FLOW_ACTION_REDIRECT, .dev = &dev},
		{.id = FLOW_ACTION_VLAN_PUSH, .vlan = {.vid = 100, .proto = htons(ETH_P_8021Q), .prio = 5}},
		{.id = FLOW_ACTION_VLAN_PUSH, .vlan = {.vid = 200, .proto = htons(ETH_P_8021Q), .prio = 3}},
		{.id = FLOW_ACTION_VLAN_PUSH, .vlan = {.vid = 300, .proto = htons(ETH_P_8021Q)}},
	}}};
	struct flow_action *action = &flow.rule.action;
	struct fdo_flow_key key = {0};
	u32 flags = 0, oif = 0;
	struct net_device *out = NULL;
	struct fdo_tnl_path tnl = {0};

	assert(!fdo_parse_action(&flow, &key, &flags, &oif, &out, &tnl));
	assert(flags == FDO_ACT_VLAN_PUSH && oif == 42 && out == &dev);
	assert(key.vlan_edit_flags == FDO_VLANF_PUSH);
	assert(ntohs(key.vlan_push_tci) == (5 << VLAN_PRIO_SHIFT | 100));

	key = (struct fdo_flow_key){0};
	action->num_entries = 3;
	assert(fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl) == -EOPNOTSUPP);
	action->num_entries = 2;
	action->entries[1].vlan.proto = htons(ETH_P_8021AD);
	assert(fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl) == -EOPNOTSUPP);
	fdo_qinq_offload = true;
	assert(fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl) == -EOPNOTSUPP);

	key = (struct fdo_flow_key){0};
	action->num_entries = 3;
	assert(!fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl));
	assert(key.vlan_edit_flags == (FDO_VLANF_PUSH | FDO_VLANF_PUSH2));
	assert(key.vlan_push_tpid2 == htons(ETH_P_8021AD) && key.vlan_push_tpid == htons(ETH_P_8021Q));
	assert(ntohs(key.vlan_push_tci2) == (5 << VLAN_PRIO_SHIFT | 100));
	assert(ntohs(key.vlan_push_tci) == (3 << VLAN_PRIO_SHIFT | 200));

	key = (struct fdo_flow_key){0};
	action->num_entries = 4;
	assert(fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl) == -EOPNOTSUPP);
	action->num_entries = 3;
	action->entries[2].vlan.proto = htons(ETH_P_8021AD);
	assert(fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl) == -EOPNOTSUPP);
	action->entries[2].vlan.proto = htons(ETH_P_8021Q);
	action->entries[2].vlan.prio = 8;
	assert(fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl) == -EOPNOTSUPP);
	action->entries[2].vlan.prio = 3;
	action->entries[1].vlan.vid = VLAN_VID_MASK + 1;
	assert(fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl) == -EOPNOTSUPP);
	action->entries[1].vlan.vid = 100;
	vlan_armed = false;
	assert(fdo_parse_action(&flow, &key, &flags, &oif, NULL, &tnl) == -EOPNOTSUPP);
}

int main(void)
{
	const u16 dot1q = htons(0x8100), dot1ad = htons(0x88a8);
	struct vlan_priority_tci_mapping a_tail = {.priority = 17, .vlan_qos = 0x8000};
	struct vlan_priority_tci_mapping a_head = {.priority = 1, .vlan_qos = 0x2000, .next = &a_tail};
	struct vlan_priority_tci_mapping b_tail = {.priority = 1, .vlan_qos = 0x2000};
	struct vlan_priority_tci_mapping b_head = {.priority = 17, .vlan_qos = 0x8000, .next = &b_tail};
	struct vlan_dev_priv map_a = {.nr_egress_mappings = 2, .egress_priority_map = {[1] = &a_head}};
	struct vlan_dev_priv map_b = {.nr_egress_mappings = 2, .egress_priority_map = {[1] = &b_head}};
	struct vlan_dev_priv empty = {0};
	struct net_device phys = {0}, non_vlan = {0};
	struct net_device outer = {.lower = &phys, .vlan = &map_a, .tpid = dot1ad, .vid = 100};
	struct net_device inner = {.lower = &outer, .vlan = &map_b, .tpid = dot1q, .vid = 200};
	struct net_device direct = {.lower = &phys, .vlan = &map_a, .tpid = dot1q, .vid = 200};
	phys.upper[0] = &non_vlan;
	phys.upper[1] = &outer;
	phys.upper[2] = &direct;
	outer.upper[0] = &inner;

	struct fdo_flow_key key = {.vlan_push_tci = htons(200 | 0xa000), .vlan_push_tpid = dot1q};
	assert(fdo_find_push_vlan_dev_rcu(&phys, &key) == &direct);
	key.vlan_edit_flags = FDO_VLANF_PUSH2;
	key.vlan_push_tci2 = htons(100 | 0x6000);
	key.vlan_push_tpid2 = dot1ad;
	assert(fdo_find_push_vlan_dev_rcu(&phys, &key) == &inner);
	key.vlan_push_tpid2 = dot1q;
	assert(fdo_find_push_vlan_dev_rcu(&phys, &key) == NULL);
	key.vlan_push_tpid2 = dot1ad;
	key.vlan_push_tci = htons(201);
	assert(fdo_find_push_vlan_dev_rcu(&phys, &key) == NULL);

	assert(fdo_vlan_port_dscp_pcp_homogeneous(NULL, &inner));
	assert(fdo_vlan_port_dscp_pcp_homogeneous(&phys, NULL));
	assert(fdo_vlan_port_dscp_pcp_homogeneous(&phys, &non_vlan));
	assert(fdo_vlan_port_dscp_pcp_homogeneous(&inner, &inner));
	b_head.vlan_qos = 0xa000;
	assert(!fdo_vlan_port_dscp_pcp_homogeneous(&direct, &direct));
	b_head.vlan_qos = 0x8000;
	inner.vlan = &empty;
	assert(!fdo_vlan_port_dscp_pcp_homogeneous(&phys, &direct));
	/* A VLAN without a map conflicts with a mapped sibling, both ways round. */
	assert(!fdo_vlan_port_dscp_pcp_homogeneous(&phys, &inner));
	outer.vlan = &empty;
	direct.vlan = &empty;
	assert(fdo_vlan_port_dscp_pcp_homogeneous(&phys, &inner));
	check_vlan_actions();
	return 0;
}
"""


def test_vlan_lookup_actions_and_qos_map_homogeneity(tmp_path):
    header_path = FDO / "include/fdo_internal.h"
    header = header_path.read_text()
    uapi = (FDO / "include/uapi/linux/fdo/fdo.h").read_text()
    defines = re.findall(
        r"^#define[ \t]+FDO_(?:(?:ACT|NATF|FLOW_L3|VLANF)_\w+)[ \t]+[^\n]+",
        header + "\n" + uapi, re.MULTILINE,
    )
    intent_start = header.index("enum fdo_action_type {")
    intent_end = header.index("\n}\n", header.index("static inline int fdo_intent_add_vlan(")) + 3
    path = FDO / "fdo_flow_offload.c"
    text = path.read_text()
    start = text.index("static struct net_device *\nfdo_find_push_vlan_dev_rcu(")
    last = text.index("return !ctx.conflict;", start)
    end = text.index("\n}\n", last) + 3
    lower = text.index("int fdo_intent_lower(")
    parse = text.index("static int fdo_parse_action(")
    code = source_fragment(path, text, start, end)
    for pos in (lower, parse):
        code += source_fragment(path, text, pos, text.index("\n}\n", pos) + 3)
    c = tmp_path / "vlan_egress.c"
    c.write_text(HARNESS.replace("@DEFS@", "\n".join(defines)).replace(
        "@INTENT@", source_fragment(header_path, header, intent_start, intent_end)
    ).replace("@CODE@", code))
    run_harness(c, tmp_path / "vlan_egress", path)
