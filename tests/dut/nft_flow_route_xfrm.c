// SPDX-License-Identifier: GPL-2.0
/*
 * Host harness for nft_flow_route() (net/netfilter/nf_flow_table_path.c),
 * extracted verbatim by bin/test-nf-flow-revocation.py into nft_flow_route.h.
 *
 * A flow must not be offloaded with a route that bypasses IPsec policy: the
 * other direction's route is looked up with the flow's protocol and ports and
 * goes through xfrm_lookup(); a policy without an SA (or a block policy)
 * refuses the offload, an IPsec bundle replaces the plain route, and a
 * packet whose own route waits for an SA is not offloaded. References: each
 * path leaves exactly the dsts the caller owns.
 */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef u16 __be16;
typedef u32 __be32;
typedef u8 dscp_t;

#define MAX_ERRNO 4095
#define IS_ERR(p) ((unsigned long)(p) >= (unsigned long)-MAX_ERRNO)
#define ERR_PTR(e) ((void *)(long)(e))
#define EXPORT_SYMBOL_GPL(x)
#define ENOENT 2
#define EREMOTE 66
#define EPERM 1

#define NFPROTO_IPV4 2
#define NFPROTO_IPV6 10
#define FLOWI_FLAG_ANYSRC 0x01
#define DST_XFRM_QUEUE 0x0040

struct net { int id; };
struct net_device { int ifindex; };
struct dst_entry {
	struct net_device *dev;
	unsigned short flags;
	int refs;
	bool bundle;
};

static void dst_release(struct dst_entry *dst)
{
	if (!dst)
		return;
	assert(dst->refs > 0);
	dst->refs--;
}
static bool dst_hold_safe(struct dst_entry *dst)
{
	dst->refs++;
	return true;
}
static void dst_hold(struct dst_entry *dst) { dst->refs++; }
static void *dst_xfrm(const struct dst_entry *dst) { return dst->bundle ? (void *)dst : NULL; }

struct in6_addr { u32 s6_addr32[4]; };
struct flowi4 {
	int flowi4_oif, flowi4_iif;
	u32 flowi4_mark;
	dscp_t flowi4_dscp;
	u8 flowi4_flags, flowi4_proto;
	__be32 daddr, saddr;
	__be16 fl4_sport, fl4_dport;
};
struct flowi6 {
	int flowi6_oif, flowi6_iif;
	u32 flowi6_mark;
	u8 flowi6_flags, flowi6_proto;
	struct in6_addr daddr, saddr;
	u32 flowlabel;
	__be16 fl6_sport, fl6_dport;
};
struct flowi { union { struct flowi4 ip4; struct flowi6 ip6; } u; };

union nf_inet_addr { __be32 ip; struct in6_addr in6; };
static int nf_inet_addr_cmp(const union nf_inet_addr *a, const union nf_inet_addr *b)
{
	return !memcmp(a, b, sizeof(*a));
}
struct nf_conntrack_tuple {
	struct { union nf_inet_addr u3; union { __be16 all; } u; } src;
	struct { union nf_inet_addr u3; union { __be16 all; } u; u8 protonum; } dst;
};
struct nf_conntrack_tuple_hash { struct nf_conntrack_tuple tuple; };
struct nf_conn { struct nf_conntrack_tuple_hash tuplehash[2]; };
enum ip_conntrack_dir { IP_CT_DIR_ORIGINAL, IP_CT_DIR_REPLY };

struct iphdr { u8 tos; };
struct ipv6hdr { u32 flow; };
struct sk_buff {
	struct dst_entry *dst;
	u32 mark;
	struct iphdr ip4;
	struct ipv6hdr ip6;
};
static struct dst_entry *skb_dst(const struct sk_buff *skb) { return skb->dst; }
static struct iphdr *ip_hdr(struct sk_buff *skb) { return &skb->ip4; }
static struct ipv6hdr *ipv6_hdr(struct sk_buff *skb) { return &skb->ip6; }
static dscp_t ip4h_dscp(const struct iphdr *h) { return h->tos >> 2; }
static u32 ip6_flowinfo(const struct ipv6hdr *h) { return h->flow; }

struct nft_pktinfo { struct sk_buff *skb; struct net *net; struct net_device *in; u8 pf; };
static struct net *nft_net(const struct nft_pktinfo *p) { return p->net; }
static struct net_device *nft_in(const struct nft_pktinfo *p) { return p->in; }
static u8 nft_pf(const struct nft_pktinfo *p) { return p->pf; }
struct nft_flowtable { int unused; };

enum { FLOW_OFFLOAD_XMIT_NEIGH = 1, FLOW_OFFLOAD_XMIT_XFRM = 2 };
struct nf_flow_route {
	struct { struct dst_entry *dst; int xmit_type; } tuple[2];
};
static void nft_default_forward_path(struct nf_flow_route *route,
				     struct dst_entry *dst, enum ip_conntrack_dir dir)
{
	route->tuple[dir].dst = dst;
	route->tuple[dir].xmit_type = dst->bundle ? FLOW_OFFLOAD_XMIT_XFRM :
						    FLOW_OFFLOAD_XMIT_NEIGH;
}
static int nft_dev_forward_path(const struct nft_pktinfo *pkt, struct nf_flow_route *route,
				const struct nf_conn *ct, enum ip_conntrack_dir dir,
				struct nft_flowtable *ft) { return 0; }

/* Routing and policy model. */
static struct net_device dev_wan = { .ifindex = 4 };
static struct dst_entry route_dst = { .dev = &dev_wan };
static struct dst_entry bundle_dst = { .dev = &dev_wan, .bundle = true };
static bool no_route;
enum { POL_NONE, POL_BUNDLE, POL_NO_SA } policy;
static u8 sel_proto;
static __be32 sel_saddr;
static __be16 sel_dport;
static struct flowi last_xfrm_fl;
static unsigned int xfrm_lookups;

static void nf_route(struct net *net, struct dst_entry **dst, struct flowi *fl,
		     bool strict, unsigned short family)
{
	*dst = NULL;
	if (no_route)
		return;
	route_dst.refs++;
	*dst = &route_dst;
}

/* Same contract as xfrm_lookup(flags = 0): no matching policy returns @dst;
 * a bundle replaces it (and drops @dst); an error drops @dst.
 */
static struct dst_entry *xfrm_lookup(struct net *net, struct dst_entry *dst,
				     const struct flowi *fl, const void *sk, int flags)
{
	xfrm_lookups++;
	last_xfrm_fl = *fl;
	if (policy == POL_NONE ||
	    (sel_proto && fl->u.ip4.flowi4_proto != sel_proto) ||
	    (sel_dport && fl->u.ip4.fl4_dport != sel_dport) ||
	    (sel_saddr && fl->u.ip4.saddr != sel_saddr))
		return dst;
	dst_release(dst);
	if (policy == POL_NO_SA)
		return ERR_PTR(-EREMOTE);
	bundle_dst.refs++;
	return &bundle_dst;
}

#include "nft_flow_route.h"

static struct net net;
static struct net_device dev_lan = { .ifindex = 3 };
static struct dst_entry this_dst = { .dev = &dev_wan };
static struct sk_buff skb = { .dst = &this_dst };
static struct nft_flowtable ft;

/* LAN 10.0.0.2:40000 -> server 192.0.2.9:443 TCP; this packet is a reply. */
static struct nf_conn ct = {
	.tuplehash = {
		[IP_CT_DIR_ORIGINAL] = { .tuple = {
			.src = { .u3.ip = 0x0a000002, .u.all = 40000 },
			.dst = { .u3.ip = 0xc0000209, .u.all = 443, .protonum = 6 } } },
		[IP_CT_DIR_REPLY] = { .tuple = {
			.src = { .u3.ip = 0xc0000209, .u.all = 443 },
			.dst = { .u3.ip = 0x0a000002, .u.all = 40000, .protonum = 6 } } },
	},
};

/* The same flow masqueraded: 10.0.0.2:40000 leaves as 198.51.100.1:50000. */
static struct nf_conn nat_ct = {
	.tuplehash = {
		[IP_CT_DIR_ORIGINAL] = { .tuple = {
			.src = { .u3.ip = 0x0a000002, .u.all = 40000 },
			.dst = { .u3.ip = 0xc0000209, .u.all = 443, .protonum = 6 } } },
		[IP_CT_DIR_REPLY] = { .tuple = {
			.src = { .u3.ip = 0xc0000209, .u.all = 443 },
			.dst = { .u3.ip = 0xc6336401, .u.all = 50000, .protonum = 6 } } },
	},
};

/* A port forward: 203.0.113.5:5555 -> router 198.51.100.1:80, DNAT to 10.0.0.5:8080. */
static struct nf_conn dnat_ct = {
	.tuplehash = {
		[IP_CT_DIR_ORIGINAL] = { .tuple = {
			.src = { .u3.ip = 0xcb007105, .u.all = 5555 },
			.dst = { .u3.ip = 0xc6336401, .u.all = 80, .protonum = 6 } } },
		[IP_CT_DIR_REPLY] = { .tuple = {
			.src = { .u3.ip = 0x0a000005, .u.all = 8080 },
			.dst = { .u3.ip = 0xcb007105, .u.all = 5555, .protonum = 6 } } },
	},
};

static int route_ct(u8 pf, struct nf_conn *c, enum ip_conntrack_dir dir, struct nf_flow_route *r)
{
	struct nft_pktinfo pkt = { .skb = &skb, .net = &net, .in = &dev_lan, .pf = pf };

	memset(r, 0, sizeof(*r));
	return nft_flow_route(&pkt, c, r, dir, &ft);
}

static int route(u8 pf, struct nf_flow_route *r)
{
	return route_ct(pf, &ct, IP_CT_DIR_REPLY, r);
}

static void reset(void)
{
	this_dst.refs = 1;	/* the skb's reference */
	this_dst.flags = 0;
	route_dst.refs = 0;
	bundle_dst.refs = 0;
	policy = POL_NONE;
	sel_proto = 0;
	sel_dport = 0;
	sel_saddr = 0;
	no_route = false;
	xfrm_lookups = 0;
}

int main(void)
{
	struct nf_flow_route r;

	/* No policy: plain routes, both held for the flow. */
	reset();
	assert(route(NFPROTO_IPV4, &r) == 0);
	assert(r.tuple[IP_CT_DIR_ORIGINAL].dst == &route_dst && route_dst.refs == 1);
	assert(r.tuple[IP_CT_DIR_REPLY].dst == &this_dst && this_dst.refs == 2);
	assert(xfrm_lookups == 1);
	/* The policy lookup carries the original direction's keys. */
	assert(last_xfrm_fl.u.ip4.flowi4_proto == 6);
	assert(last_xfrm_fl.u.ip4.fl4_sport == 40000 && last_xfrm_fl.u.ip4.fl4_dport == 443);
	assert(last_xfrm_fl.u.ip4.flowi4_oif == dev_wan.ifindex);

	/* Policy covering the original direction, no SA yet: no offload. */
	reset();
	policy = POL_NO_SA;
	assert(route(NFPROTO_IPV4, &r) == -ENOENT);
	assert(route_dst.refs == 0 && this_dst.refs == 1);

	/* A policy matching only tcp/443 still applies to this flow. */
	reset();
	policy = POL_NO_SA;
	sel_proto = 6;
	sel_dport = 443;
	assert(route(NFPROTO_IPV4, &r) == -ENOENT);
	assert(route_dst.refs == 0 && this_dst.refs == 1);

	/* ... and not to a flow on another port. */
	reset();
	policy = POL_NO_SA;
	sel_dport = 22;
	assert(route(NFPROTO_IPV4, &r) == 0);
	route_dst.refs = 0;

	/* SA present: the bundle replaces the plain route (IPsec offload, 170). */
	reset();
	policy = POL_BUNDLE;
	assert(route(NFPROTO_IPV4, &r) == 0);
	assert(r.tuple[IP_CT_DIR_ORIGINAL].dst == &bundle_dst &&
	       r.tuple[IP_CT_DIR_ORIGINAL].xmit_type == FLOW_OFFLOAD_XMIT_XFRM);
	assert(route_dst.refs == 0 && bundle_dst.refs == 1 && this_dst.refs == 2);

	/* This packet's own route waits for an SA: no offload, no reference. */
	reset();
	this_dst.flags = DST_XFRM_QUEUE;
	assert(route(NFPROTO_IPV4, &r) == -ENOENT);
	assert(this_dst.refs == 1 && route_dst.refs == 0 && xfrm_lookups == 0);

	/* No route back: unchanged behaviour. */
	reset();
	no_route = true;
	assert(route(NFPROTO_IPV4, &r) == -ENOENT && this_dst.refs == 1);

	/* IPv6 goes through the same policy lookup. */
	reset();
	policy = POL_NO_SA;
	assert(route(NFPROTO_IPV6, &r) == -ENOENT);
	assert(xfrm_lookups == 1 && route_dst.refs == 0 && this_dst.refs == 1);
	assert(last_xfrm_fl.u.ip6.flowi6_proto == 6 && last_xfrm_fl.u.ip6.fl6_dport == 443);

	/* Masquerade, no policy: offloaded as before. */
	reset();
	assert(route_ct(NFPROTO_IPV4, &nat_ct, IP_CT_DIR_REPLY, &r) == 0);
	assert(route_dst.refs == 1 && this_dst.refs == 2);

	/* A policy for the translated source (NAT before IPsec): the slow path
	 * matches it after SNAT, so the flow is not offloaded.
	 */
	reset();
	policy = POL_NO_SA;
	sel_saddr = 0xc6336401;
	assert(route_ct(NFPROTO_IPV4, &nat_ct, IP_CT_DIR_REPLY, &r) == -ENOENT);
	assert(route_dst.refs == 0 && this_dst.refs == 1);
	reset();
	policy = POL_BUNDLE;
	sel_saddr = 0xc6336401;
	assert(route_ct(NFPROTO_IPV4, &nat_ct, IP_CT_DIR_REPLY, &r) == -ENOENT);
	assert(route_dst.refs == 0 && bundle_dst.refs == 0 && this_dst.refs == 1);

	/* ... also when this packet's own direction is the translated one. */
	reset();
	policy = POL_NO_SA;
	sel_saddr = 0xc6336401;
	assert(route_ct(NFPROTO_IPV4, &nat_ct, IP_CT_DIR_ORIGINAL, &r) == -ENOENT);
	assert(route_dst.refs == 0 && this_dst.refs == 1);

	/* A bundle for the untranslated keys of a translated direction: NAT with
	 * IPsec stays in the slow path.
	 */
	reset();
	policy = POL_BUNDLE;
	sel_saddr = 0x0a000002;
	assert(route_ct(NFPROTO_IPV4, &nat_ct, IP_CT_DIR_REPLY, &r) == -ENOENT);
	assert(route_dst.refs == 0 && bundle_dst.refs == 0 && this_dst.refs == 1);

	/* Port forward: the original direction is not source-translated, so a
	 * policy on the client's address is not looked up again for it ...
	 */
	reset();
	policy = POL_NO_SA;
	sel_saddr = 0xcb007105;
	assert(route_ct(NFPROTO_IPV4, &dnat_ct, IP_CT_DIR_ORIGINAL, &r) == 0);
	assert(route_dst.refs == 1 && this_dst.refs == 2);

	/* ... while its reply leaves as the router (198.51.100.1:80), which a
	 * policy on the router's address covers.
	 */
	reset();
	policy = POL_NO_SA;
	sel_saddr = 0xc6336401;
	assert(route_ct(NFPROTO_IPV4, &dnat_ct, IP_CT_DIR_ORIGINAL, &r) == -ENOENT);
	assert(route_dst.refs == 0 && this_dst.refs == 1);

	printf("nft_flow_route_xfrm: OK\n");
	return 0;
}
