// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - W3-3 6in4 (sit) and 4in6 (ip6tnl ipip6) tunnel classification.
 *
 * specs/w3-3-tunnels-6in4-4in6-spec.md. Encap uses INSERT_L3_HDR (0x44)
 * with a fixed outer header template, built in the FE record by F-358.
 * Decap (REMOVE_FIRST_IP_HDR 0x19) needs a soft-parser hook for the RFC
 * 6040 ECN and inner TTL punt and stays in software.
 *
 * With tunnel_offload=1, the replace path (fdo_flow_offload.c) recognises
 * sit/ip6tnl flows, applies the W2-6 holds and the fail-closed rules below
 * and counts the verdict. Only an encap flow whose rule carries
 * FLOW_ACTION_TUNNEL_ENCAP plus the underlay REDIRECT and ETH mangles (D1)
 * can pass; the kernel patch fixes/186 builds it. A rule that still names the
 * tunnel netdev counts no_path. With tunnel_offload=0 (default) the replace
 * path does not call into this file and refuses TUNNEL_ENCAP.
 */

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/atomic.h>
#include <linux/etherdevice.h>
#include <linux/if_arp.h>
#include <linux/ipv6.h>
#include <linux/netdevice.h>
#include <linux/string.h>
#include <linux/unaligned.h>
#include <linux/xfrm.h>
#include <net/ip.h>
#include <net/ip_tunnels.h>
#include <net/ip6_tunnel.h>
#include <net/ipv6.h>
#include <net/net_namespace.h>
#include "include/fdo_internal.h"

static bool fdo_tunnel_offload;

static int fdo_tunnel_offload_set(const char *val, const struct kernel_param *kp)
{
	bool enabled;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	rc = kstrtobool(val ? val : "1", &enabled);
	if (rc)
		goto out;
	mutex_lock(&fdo_killswitch_mutex);
	WRITE_ONCE(fdo_tunnel_offload, enabled);
	if (!enabled)
		rc = fdo_flow_tunnel_flush();
	mutex_unlock(&fdo_killswitch_mutex);
out:
	module_put(THIS_MODULE);
	return rc;
}

static const struct kernel_param_ops fdo_tunnel_offload_ops = {
	.set = fdo_tunnel_offload_set,
	.get = param_get_bool,
};
module_param_cb(tunnel_offload, &fdo_tunnel_offload_ops, &fdo_tunnel_offload, 0644);
MODULE_PARM_DESC(tunnel_offload,
		 "W3-3: classify 6in4 (sit) and 4in6 (ip6tnl ipip6) flows, "
		 "count verdicts in tunnel_stats and offload approved encap "
		 "flows with INSERT_L3_HDR (0x44); decap stays in software "
		 "(default off)");

static atomic64_t fdo_tnl_cnt[FDO_TNL_VERDICT_NR];

static const char *const fdo_tnl_names[FDO_TNL_VERDICT_NR] = {
	[FDO_TNL_OK]			= "ok",
	[FDO_TNL_BAD_MODE]		= "bad_mode",
	[FDO_TNL_WILDCARD]		= "wildcard",
	[FDO_TNL_FOREIGN_ENCAP]		= "foreign_encap",
	[FDO_TNL_INHERIT_TTL]		= "inherit_ttl",
	[FDO_TNL_INHERIT_TOS]		= "inherit_tos",
	[FDO_TNL_DYNAMIC_DF]		= "dynamic_df",
	[FDO_TNL_INHERIT_FLOWLABEL]	= "inherit_flowlabel",
	[FDO_TNL_EXT_HDR]		= "ext_hdr",
	[FDO_TNL_DSCP_COPY]		= "dscp_copy",
	[FDO_TNL_NESTED]		= "nested",
	[FDO_TNL_HOLD_PATH]		= "hold_path",
	[FDO_TNL_HOLD_XFRM]		= "hold_xfrm",
	[FDO_TNL_NO_EMITTER]		= "no_emitter",
	[FDO_TNL_NO_PATH]		= "no_path",
	[FDO_TNL_DECAP_SOFTWARE]	= "decap_software",
	[FDO_TNL_TRANSIT]		= "transit",
	[FDO_TNL_COMBO]			= "combo",
	[FDO_TNL_PATH_MISMATCH]		= "path_mismatch",
	[FDO_TNL_MTU]			= "mtu",
};

bool fdo_tnl_enabled(void)
{
	return READ_ONCE(fdo_tunnel_offload);
}

const char *fdo_tnl_verdict_name(enum fdo_tnl_verdict v)
{
	if ((unsigned int)v >= FDO_TNL_VERDICT_NR)
		return "?";
	return fdo_tnl_names[v];
}

void fdo_tnl_count(enum fdo_tnl_verdict v)
{
	if ((unsigned int)v < FDO_TNL_VERDICT_NR)
		atomic64_inc(&fdo_tnl_cnt[v]);
}

static int fdo_tnl_stats_get(char *buf, const struct kernel_param *kp)
{
	int len = 0;
	int i;

	for (i = 0; i < FDO_TNL_VERDICT_NR; i++)
		len += scnprintf(buf + len, PAGE_SIZE - len, "%s=%lld\n",
				 fdo_tnl_names[i],
				 (long long)atomic64_read(&fdo_tnl_cnt[i]));
	return len;
}

static const struct kernel_param_ops fdo_tnl_stats_ops = {
	.get = fdo_tnl_stats_get,
};
module_param_cb(tunnel_stats, &fdo_tnl_stats_ops, NULL, 0444);
MODULE_PARM_DESC(tunnel_stats,
		 "Read-only W3-3 tunnel classification verdict counters");

enum fdo_tnl_verdict fdo_tnl_check(const struct fdo_tnl_params *p)
{
	if (!p)
		return FDO_TNL_BAD_MODE;
	switch (p->mode) {
	case FDO_TNL_6IN4:
		if (!p->src.v4 || !p->dst.v4)
			return FDO_TNL_WILDCARD;
		break;
	case FDO_TNL_4IN6:
		if (p->flowlabel & ~0x000FFFFFU)
			return FDO_TNL_BAD_MODE;
		if (ipv6_addr_any(&p->src.v6) || ipv6_addr_any(&p->dst.v6))
			return FDO_TNL_WILDCARD;
		break;
	default:
		return FDO_TNL_BAD_MODE;
	}
	if (p->foreign_encap)
		return FDO_TNL_FOREIGN_ENCAP;
	if (p->nested)
		return FDO_TNL_NESTED;
	if (!p->ttl)
		return FDO_TNL_INHERIT_TTL;
	if (p->inherit_tos)
		return FDO_TNL_INHERIT_TOS;
	if (p->dynamic_df)
		return FDO_TNL_DYNAMIC_DF;
	if (p->inherit_flowlabel)
		return FDO_TNL_INHERIT_FLOWLABEL;
	if (p->ext_hdr)
		return FDO_TNL_EXT_HDR;
	if (p->dscp_copy)
		return FDO_TNL_DSCP_COPY;
	return FDO_TNL_OK;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_tnl_check);
#endif

/*
 * Outer header template, laid out as the vendor tnl_build_header() does:
 * IPv4 total length, identification and checksum, and IPv6 payload length,
 * are zero for the microcode to fill per packet. ECN is left Not-ECT: Linux
 * mirrors inner ECT into the outer header per packet, which a fixed template
 * cannot do, and Not-ECT only costs ECN marking, never correctness. DF is
 * never set (D5): 0x44 cannot honour it per packet, and the MTU rule keeps
 * every encapsulated frame within the underlay MTU instead.
 */
int fdo_tnl_build_outer(const struct fdo_tnl_params *p, u8 *buf, size_t len)
{
	if (!p || !buf)
		return -EINVAL;
	if (fdo_tnl_check(p) != FDO_TNL_OK)
		return -EOPNOTSUPP;

	if (p->mode == FDO_TNL_6IN4) {
		struct iphdr *iph = (struct iphdr *)buf;

		if (len < FDO_TNL_V4_HDR_LEN)
			return -ENOSPC;
		memset(buf, 0, FDO_TNL_V4_HDR_LEN);
		iph->version = 4;
		iph->ihl = FDO_TNL_V4_HDR_LEN / 4;
		iph->tos = p->tos & ~INET_ECN_MASK;
		iph->ttl = p->ttl;
		iph->protocol = IPPROTO_IPV6;
		iph->saddr = p->src.v4;
		iph->daddr = p->dst.v4;
		return FDO_TNL_V4_HDR_LEN;
	}

	if (len < FDO_TNL_V6_HDR_LEN)
		return -ENOSPC;
	memset(buf, 0, FDO_TNL_V6_HDR_LEN);
	put_unaligned_be32((6U << 28) |
			   ((u32)(p->tos & ~INET_ECN_MASK) << 20) |
			   p->flowlabel, buf);
	buf[6] = IPPROTO_IPIP;
	buf[7] = p->ttl;
	memcpy(buf + 8, &p->src.v6, sizeof(p->src.v6));
	memcpy(buf + 24, &p->dst.v6, sizeof(p->dst.v6));
	return FDO_TNL_V6_HDR_LEN;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_tnl_build_outer);
#endif

/* W2-6: the WGFP receive-path rule. Any policy in the direction, or a
 * default BLOCK, keeps the tunnel in the stack that evaluates it. */
bool fdo_tnl_xfrm_allows(u32 policy_count, u8 policy_default)
{
	return !policy_count && policy_default != XFRM_USERPOLICY_BLOCK;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_tnl_xfrm_allows);
#endif

bool fdo_tnl_net_xfrm_allows(const struct net *net, int dir)
{
#if IS_ENABLED(CONFIG_XFRM)
	if (dir != XFRM_POLICY_IN && dir != XFRM_POLICY_OUT &&
	    dir != XFRM_POLICY_FWD)
		return false;
	return fdo_tnl_xfrm_allows(READ_ONCE(net->xfrm.policy_count[dir]),
				   READ_ONCE(net->xfrm.policy_default[dir]));
#else
	return true;
#endif
}

static bool fdo_tnl_link_nested_rcu(struct net_device *dev, int link)
{
	struct net_device *lower;

	if (!link)
		return false;
	lower = dev_get_by_index_rcu(dev_net(dev), link);
	return !lower || lower->type != ARPHRD_ETHER;
}

static bool fdo_tnl_kind_is(const struct net_device *dev, const char *kind)
{
	return dev->rtnl_link_ops && dev->rtnl_link_ops->kind &&
	       !strcmp(dev->rtnl_link_ops->kind, kind);
}

/*
 * Snapshot the static outer header of a sit or ip6tnl netdev. Caller holds
 * rcu_read_lock(). The parameters change under RTNL, so the snapshot may be
 * stale or torn; it only feeds classification. An emitter must take it
 * under RTNL and retire records on NETDEV_CHANGE of the tunnel.
 */
bool fdo_tnl_dev_params(struct net_device *dev, struct fdo_tnl_params *p)
{
	memset(p, 0, sizeof(*p));
	if (!dev)
		return false;

	if (dev->type == ARPHRD_SIT && fdo_tnl_kind_is(dev, "sit")) {
		const struct ip_tunnel *t = netdev_priv(dev);

		p->mode = FDO_TNL_6IN4;
		p->src.v4 = t->parms.iph.saddr;
		p->dst.v4 = t->parms.iph.daddr;
		p->ttl = t->parms.iph.ttl;
		p->tos = t->parms.iph.tos;
		p->inherit_tos = t->parms.iph.tos == 1;
		p->df = !!(t->parms.iph.frag_off & htons(IP_DF));
		/* sit clears DF when the path MTU drops below IPV6_MIN_MTU. */
		p->dynamic_df = p->df && READ_ONCE(dev->mtu) < IPV6_MIN_MTU;
		p->foreign_encap = t->encap.type != TUNNEL_ENCAP_NONE ||
				   t->collect_md;
		/* ISATAP derives the IPv4 endpoint from each inner destination. */
		if (dev->priv_flags & IFF_ISATAP)
			p->dst.v4 = 0;
		p->link = t->parms.link;
		p->nested = fdo_tnl_link_nested_rcu(dev, p->link);
		return true;
	}

	if (dev->type == ARPHRD_TUNNEL6 && fdo_tnl_kind_is(dev, "ip6tnl")) {
		const struct ip6_tnl *t = netdev_priv(dev);
		u32 flags = t->parms.flags;

		/* proto 0 carries both ipip6 and ip6ip6; IPV6-only never v4. */
		if (t->parms.proto == IPPROTO_IPIP || !t->parms.proto)
			p->mode = FDO_TNL_4IN6;
		p->src.v6 = t->parms.laddr;
		p->dst.v6 = t->parms.raddr;
		p->ttl = t->parms.hop_limit;
		p->tos = ip6_tclass(t->parms.flowinfo);
		p->flowlabel = be32_to_cpu(t->parms.flowinfo & IPV6_FLOWLABEL_MASK);
		p->inherit_tos = flags & IP6_TNL_F_USE_ORIG_TCLASS;
		p->inherit_flowlabel = flags & IP6_TNL_F_USE_ORIG_FLOWLABEL;
		p->ext_hdr = !(flags & IP6_TNL_F_IGN_ENCAP_LIMIT);
		p->dscp_copy = flags & IP6_TNL_F_RCV_DSCP_COPY;
		p->foreign_encap = t->encap.type != TUNNEL_ENCAP_NONE ||
				   t->parms.collect_md;
		p->link = t->parms.link;
		p->nested = fdo_tnl_link_nested_rcu(dev, p->link);
		return true;
	}

	return false;
}

/*
 * Apply one FLOW_ACT_MANGLE_HDR_TYPE_ETH entry to the underlay header. The
 * kernel builds mask and val as raw 32-bit memory (flow_offload_mangle()
 * memcpy), so byte n of the word maps to frame byte offset + n:
 * new = (old & mask) | val. Only whole-byte masks are understood.
 */
void fdo_tnl_eth_mangle(struct fdo_tnl_eth *e, u32 offset, u32 mask, u32 val)
{
	u8 m[4], v[4];
	unsigned int i;

	memcpy(m, &mask, sizeof(m));
	memcpy(v, &val, sizeof(v));
	if (offset > sizeof(e->hdr) - sizeof(m) || offset % 4) {
		e->bad = true;
		return;
	}
	for (i = 0; i < sizeof(m); i++) {
		if (m[i] == 0x00) {
			e->hdr[offset + i] = v[i];
			e->cov |= BIT(offset + i);
		} else if (m[i] != 0xff || v[i]) {
			e->bad = true;
		}
	}
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_tnl_eth_mangle);
#endif

/* Both MACs fully written, unicast non-zero destination, non-zero source. */
bool fdo_tnl_eth_ok(const struct fdo_tnl_eth *e)
{
	return !e->bad && e->cov == 0xfff &&
	       is_valid_ether_addr(e->hdr) && !is_zero_ether_addr(e->hdr + ETH_ALEN);
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_tnl_eth_ok);
#endif

/*
 * Lower a FLOW_ACTION_TUNNEL_ENCAP ip_tunnel_info into template parameters.
 * Only a plain IP-in-IP TX key qualifies: no tunnel id, ports, options,
 * nexthop object or FOU/GUE encapsulation, and no flag beyond DF/NOCACHE.
 * DF is irrelevant to the template (D5). Returns 0 or -EOPNOTSUPP.
 */
int fdo_tnl_info_params(const struct ip_tunnel_info *info,
			struct fdo_tnl_params *p)
{
	IP_TUNNEL_DECLARE_FLAGS(flags);

	memset(p, 0, sizeof(*p));
	if (!info || !(info->mode & IP_TUNNEL_INFO_TX) || info->options_len)
		return -EOPNOTSUPP;
	ip_tunnel_flags_copy(flags, info->key.tun_flags);
	__clear_bit(IP_TUNNEL_DONT_FRAGMENT_BIT, flags);
	__clear_bit(IP_TUNNEL_NOCACHE_BIT, flags);
	if (!ip_tunnel_flags_empty(flags) || info->key.tun_id ||
	    info->key.tp_src || info->key.tp_dst || info->key.nhid ||
	    info->encap.type != TUNNEL_ENCAP_NONE)
		return -EOPNOTSUPP;

	if (info->mode & IP_TUNNEL_INFO_IPV6) {
		p->mode = FDO_TNL_4IN6;
		p->src.v6 = info->key.u.ipv6.src;
		p->dst.v6 = info->key.u.ipv6.dst;
		p->flowlabel = be32_to_cpu(info->key.label);
	} else {
		p->mode = FDO_TNL_6IN4;
		p->src.v4 = info->key.u.ipv4.src;
		p->dst.v4 = info->key.u.ipv4.dst;
	}
	p->ttl = info->key.ttl;
	p->tos = info->key.tos;
	return 0;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_tnl_info_params);
#endif

/* The rule's tunnel key must describe the tunnel netdev's fixed header. */
bool fdo_tnl_params_match(const struct fdo_tnl_params *dev,
			  const struct fdo_tnl_params *rule)
{
	if (dev->mode != rule->mode || dev->ttl != rule->ttl ||
	    (dev->tos & ~INET_ECN_MASK) != (rule->tos & ~INET_ECN_MASK))
		return false;
	if (dev->mode == FDO_TNL_6IN4)
		return dev->src.v4 == rule->src.v4 && dev->dst.v4 == rule->dst.v4;
	return ipv6_addr_equal(&dev->src.v6, &rule->src.v6) &&
	       ipv6_addr_equal(&dev->dst.v6, &rule->dst.v6) &&
	       dev->flowlabel == rule->flowlabel;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_tnl_params_match);
#endif

/*
 * Largest IP packet the MAC admits on a port: dpaa_apply_max_frame() keeps
 * room for a 1500 B packet at any smaller MTU, plus two VLAN tags, which an
 * untagged frame can fill with payload. 0 for an unknown port.
 */
unsigned int fdo_tnl_rx_max_ip(unsigned int mtu)
{
	return mtu ? max_t(unsigned int, mtu, ETH_DATA_LEN) + 2 * VLAN_HLEN : 0;
}

/*
 * Conservative MTU rule for both families: no inner frame that the ingress
 * port (MTU @ingress) admits exceeds the tunnel MTU (so Linux would never
 * have fragmented or sent ICMP for it), and the encapsulated frame always
 * fits the underlay. 0x44 neither fragments nor checks DF.
 */
bool fdo_tnl_mtu_ok(unsigned int ingress, unsigned int tunnel,
		    unsigned int lower, unsigned int hdr_len)
{
	unsigned int rx_max = fdo_tnl_rx_max_ip(ingress);

	return rx_max && tunnel && lower && rx_max <= tunnel &&
	       rx_max + hdr_len <= lower;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_tnl_mtu_ok);
#endif
