// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - kunit suite for fdo_tunnel.c (W3-3, 6in4 / 4in6)
 *
 * Pins the pure parts of the default-off tunnel classifier: the outer
 * header templates INSERT_L3_HDR (0x44) would carry, the fail-closed
 * refusal of every per-packet outer field, and the W2-6 XFRM hold.
 * The golden arrays below are shared with tests/test_w3_3_tunnels.py,
 * which parses them and compares them with the host model.
 */

#include <kunit/test.h>
#include <linux/etherdevice.h>
#include <linux/in6.h>
#include <linux/string.h>
#include <linux/xfrm.h>
#include <net/ip_tunnels.h>
#include "../include/fdo_internal.h"

/* 198.51.100.1 -> 198.51.100.2, TOS 0xb8 (ECN cleared), no DF, TTL 64. */
static const u8 fdo_tnl_golden_6in4[FDO_TNL_V4_HDR_LEN] = {
	0x45, 0xb8, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
	0x40, 0x29, 0x00, 0x00, 0xc6, 0x33, 0x64, 0x01,
	0xc6, 0x33, 0x64, 0x02,
};

/* 2001:db8::1 -> 2001:db8::2, TC 0xb8, flow label 0x12345, hop limit 64. */
static const u8 fdo_tnl_golden_4in6[FDO_TNL_V6_HDR_LEN] = {
	0x6b, 0x81, 0x23, 0x45, 0x00, 0x00, 0x04, 0x40,
	0x20, 0x01, 0x0d, 0xb8, 0x00, 0x00, 0x00, 0x00,
	0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01,
	0x20, 0x01, 0x0d, 0xb8, 0x00, 0x00, 0x00, 0x00,
	0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02,
};

static void fdo_tnl_p_6in4(struct fdo_tnl_params *p)
{
	memset(p, 0, sizeof(*p));
	p->mode = FDO_TNL_6IN4;
	p->ttl = 64;
	p->tos = 0xbb;
	p->df = true;	/* ignored: the template never sets DF (D5) */
	p->src.v4 = htonl(0xc6336401);
	p->dst.v4 = htonl(0xc6336402);
}

static void fdo_tnl_p_4in6(struct fdo_tnl_params *p)
{
	memset(p, 0, sizeof(*p));
	p->mode = FDO_TNL_4IN6;
	p->ttl = 64;
	p->tos = 0xb8;
	p->flowlabel = 0x12345;
	p->src.v6.s6_addr32[0] = htonl(0x20010db8);
	p->src.v6.s6_addr32[3] = htonl(1);
	p->dst.v6.s6_addr32[0] = htonl(0x20010db8);
	p->dst.v6.s6_addr32[3] = htonl(2);
}

static void fdo_tnl_test_6in4_template(struct kunit *test)
{
	struct fdo_tnl_params p;
	u8 buf[FDO_TNL_V6_HDR_LEN];

	fdo_tnl_p_6in4(&p);
	memset(buf, 0xa5, sizeof(buf));
	KUNIT_EXPECT_EQ(test, fdo_tnl_check(&p), FDO_TNL_OK);
	KUNIT_ASSERT_EQ(test, fdo_tnl_build_outer(&p, buf, sizeof(buf)),
			FDO_TNL_V4_HDR_LEN);
	KUNIT_EXPECT_MEMEQ(test, buf, fdo_tnl_golden_6in4, FDO_TNL_V4_HDR_LEN);
	KUNIT_EXPECT_EQ(test, buf[FDO_TNL_V4_HDR_LEN], (u8)0xa5);
}

static void fdo_tnl_test_4in6_template(struct kunit *test)
{
	struct fdo_tnl_params p;
	u8 buf[FDO_TNL_V6_HDR_LEN];

	fdo_tnl_p_4in6(&p);
	KUNIT_EXPECT_EQ(test, fdo_tnl_check(&p), FDO_TNL_OK);
	KUNIT_ASSERT_EQ(test, fdo_tnl_build_outer(&p, buf, sizeof(buf)),
			FDO_TNL_V6_HDR_LEN);
	KUNIT_EXPECT_MEMEQ(test, buf, fdo_tnl_golden_4in6, FDO_TNL_V6_HDR_LEN);
}

static void fdo_tnl_test_short_buffer(struct kunit *test)
{
	struct fdo_tnl_params p;
	u8 buf[FDO_TNL_V6_HDR_LEN];

	fdo_tnl_p_6in4(&p);
	KUNIT_EXPECT_EQ(test, fdo_tnl_build_outer(&p, buf, FDO_TNL_V4_HDR_LEN - 1),
			-ENOSPC);
	fdo_tnl_p_4in6(&p);
	KUNIT_EXPECT_EQ(test, fdo_tnl_build_outer(&p, buf, FDO_TNL_V6_HDR_LEN - 1),
			-ENOSPC);
	KUNIT_EXPECT_EQ(test, fdo_tnl_build_outer(NULL, buf, sizeof(buf)), -EINVAL);
	KUNIT_EXPECT_EQ(test, fdo_tnl_build_outer(&p, NULL, sizeof(buf)), -EINVAL);
}

static void fdo_tnl_expect_refused(struct kunit *test,
				   const struct fdo_tnl_params *p,
				   enum fdo_tnl_verdict v)
{
	u8 buf[FDO_TNL_V6_HDR_LEN];

	KUNIT_EXPECT_EQ(test, fdo_tnl_check(p), v);
	KUNIT_EXPECT_EQ(test, fdo_tnl_build_outer(p, buf, sizeof(buf)),
			-EOPNOTSUPP);
}

static void fdo_tnl_test_refuses_dynamic_fields(struct kunit *test)
{
	struct fdo_tnl_params p;

	fdo_tnl_p_6in4(&p);
	p.ttl = 0;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_INHERIT_TTL);

	fdo_tnl_p_6in4(&p);
	p.inherit_tos = true;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_INHERIT_TOS);

	fdo_tnl_p_6in4(&p);
	p.dynamic_df = true;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_DYNAMIC_DF);

	fdo_tnl_p_4in6(&p);
	p.inherit_flowlabel = true;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_INHERIT_FLOWLABEL);

	fdo_tnl_p_4in6(&p);
	p.ext_hdr = true;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_EXT_HDR);

	fdo_tnl_p_4in6(&p);
	p.dscp_copy = true;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_DSCP_COPY);
}

static void fdo_tnl_test_refuses_shape(struct kunit *test)
{
	struct fdo_tnl_params p;

	fdo_tnl_p_6in4(&p);
	p.mode = FDO_TNL_NONE;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_BAD_MODE);

	fdo_tnl_p_6in4(&p);
	p.dst.v4 = 0;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_WILDCARD);

	fdo_tnl_p_4in6(&p);
	memset(&p.src.v6, 0, sizeof(p.src.v6));
	fdo_tnl_expect_refused(test, &p, FDO_TNL_WILDCARD);

	fdo_tnl_p_6in4(&p);
	p.foreign_encap = true;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_FOREIGN_ENCAP);

	fdo_tnl_p_4in6(&p);
	p.nested = true;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_NESTED);

	fdo_tnl_p_4in6(&p);
	p.flowlabel = 0x100000;
	fdo_tnl_expect_refused(test, &p, FDO_TNL_BAD_MODE);
}

static void fdo_tnl_test_xfrm_hold(struct kunit *test)
{
	KUNIT_EXPECT_TRUE(test, fdo_tnl_xfrm_allows(0, XFRM_USERPOLICY_ACCEPT));
	KUNIT_EXPECT_TRUE(test, fdo_tnl_xfrm_allows(0, XFRM_USERPOLICY_UNSPEC));
	KUNIT_EXPECT_FALSE(test, fdo_tnl_xfrm_allows(1, XFRM_USERPOLICY_ACCEPT));
	KUNIT_EXPECT_FALSE(test, fdo_tnl_xfrm_allows(0, XFRM_USERPOLICY_BLOCK));
}

/* Encode a MAC pair exactly as flow_offload_eth_{src,dst}() do. */
static void fdo_tnl_kernel_eth(struct fdo_tnl_eth *e, const u8 *dst,
			       const u8 *src)
{
	u32 mask, val;
	u16 val16;

	mask = ~0xffff0000;
	memcpy(&val16, src, 2);
	val = val16 << 16;
	fdo_tnl_eth_mangle(e, 4, mask, val);
	mask = ~0xffffffff;
	memcpy(&val, src + 2, 4);
	fdo_tnl_eth_mangle(e, 8, mask, val);

	mask = ~0xffffffff;
	memcpy(&val, dst, 4);
	fdo_tnl_eth_mangle(e, 0, mask, val);
	mask = ~0x0000ffff;
	memcpy(&val16, dst + 4, 2);
	val = val16;
	fdo_tnl_eth_mangle(e, 4, mask, val);
}

static void fdo_tnl_test_eth_mangle(struct kunit *test)
{
	static const u8 dst[ETH_ALEN] = { 0x02, 0x11, 0x22, 0x33, 0x44, 0x55 };
	static const u8 src[ETH_ALEN] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };
	struct fdo_tnl_eth e = {};

	KUNIT_EXPECT_FALSE(test, fdo_tnl_eth_ok(&e));
	fdo_tnl_kernel_eth(&e, dst, src);
	KUNIT_EXPECT_TRUE(test, fdo_tnl_eth_ok(&e));
	KUNIT_EXPECT_MEMEQ(test, e.hdr, dst, ETH_ALEN);
	KUNIT_EXPECT_MEMEQ(test, e.hdr + ETH_ALEN, src, ETH_ALEN);

	/* Source MAC only: the destination is not covered. */
	memset(&e, 0, sizeof(e));
	fdo_tnl_eth_mangle(&e, 8, 0, 0x01020304);
	KUNIT_EXPECT_FALSE(test, fdo_tnl_eth_ok(&e));

	/* Misaligned, out-of-range and partial-byte masks poison the header. */
	memset(&e, 0, sizeof(e));
	fdo_tnl_kernel_eth(&e, dst, src);
	fdo_tnl_eth_mangle(&e, 2, 0, 0);
	KUNIT_EXPECT_FALSE(test, fdo_tnl_eth_ok(&e));
	memset(&e, 0, sizeof(e));
	fdo_tnl_kernel_eth(&e, dst, src);
	fdo_tnl_eth_mangle(&e, 12, 0, 0);
	KUNIT_EXPECT_FALSE(test, fdo_tnl_eth_ok(&e));
	memset(&e, 0, sizeof(e));
	fdo_tnl_kernel_eth(&e, dst, src);
	fdo_tnl_eth_mangle(&e, 0, 0xf0ffffff, 0);
	KUNIT_EXPECT_FALSE(test, fdo_tnl_eth_ok(&e));

	/* Multicast destination is refused. */
	memset(&e, 0, sizeof(e));
	fdo_tnl_kernel_eth(&e, (const u8 []){ 0x01, 0, 0x5e, 0, 0, 1 }, src);
	KUNIT_EXPECT_FALSE(test, fdo_tnl_eth_ok(&e));
}

static void fdo_tnl_test_info_params(struct kunit *test)
{
	struct ip_tunnel_info info = {};
	struct fdo_tnl_params p, dev;

	info.mode = IP_TUNNEL_INFO_TX;
	info.key.u.ipv4.src = htonl(0xc6336401);
	info.key.u.ipv4.dst = htonl(0xc6336402);
	info.key.ttl = 64;
	info.key.tos = 0xb9;
	__set_bit(IP_TUNNEL_DONT_FRAGMENT_BIT, info.key.tun_flags);
	KUNIT_ASSERT_EQ(test, fdo_tnl_info_params(&info, &p), 0);
	KUNIT_EXPECT_EQ(test, p.mode, (u8)FDO_TNL_6IN4);
	fdo_tnl_p_6in4(&dev);
	KUNIT_EXPECT_TRUE(test, fdo_tnl_params_match(&dev, &p));
	p.dst.v4 = htonl(0xc6336403);
	KUNIT_EXPECT_FALSE(test, fdo_tnl_params_match(&dev, &p));

	/* Keyed tunnels, ports, options and RX-only keys stay in software. */
	info.key.tun_id = cpu_to_be64(7);
	KUNIT_EXPECT_EQ(test, fdo_tnl_info_params(&info, &p), -EOPNOTSUPP);
	info.key.tun_id = 0;
	__set_bit(IP_TUNNEL_CSUM_BIT, info.key.tun_flags);
	KUNIT_EXPECT_EQ(test, fdo_tnl_info_params(&info, &p), -EOPNOTSUPP);
	__clear_bit(IP_TUNNEL_CSUM_BIT, info.key.tun_flags);
	info.key.tp_dst = htons(4789);
	KUNIT_EXPECT_EQ(test, fdo_tnl_info_params(&info, &p), -EOPNOTSUPP);
	info.key.tp_dst = 0;
	info.mode = 0;
	KUNIT_EXPECT_EQ(test, fdo_tnl_info_params(&info, &p), -EOPNOTSUPP);
	KUNIT_EXPECT_EQ(test, fdo_tnl_info_params(NULL, &p), -EOPNOTSUPP);

	memset(&info, 0, sizeof(info));
	info.mode = IP_TUNNEL_INFO_TX | IP_TUNNEL_INFO_IPV6;
	fdo_tnl_p_4in6(&dev);
	info.key.u.ipv6.src = dev.src.v6;
	info.key.u.ipv6.dst = dev.dst.v6;
	info.key.ttl = 64;
	info.key.tos = 0xb8;
	info.key.label = cpu_to_be32(0x12345);
	KUNIT_ASSERT_EQ(test, fdo_tnl_info_params(&info, &p), 0);
	KUNIT_EXPECT_EQ(test, p.mode, (u8)FDO_TNL_4IN6);
	KUNIT_EXPECT_TRUE(test, fdo_tnl_params_match(&dev, &p));
	p.flowlabel = 0;
	KUNIT_EXPECT_FALSE(test, fdo_tnl_params_match(&dev, &p));
	p.flowlabel = 0x12345;
	p.ttl = 63;
	KUNIT_EXPECT_FALSE(test, fdo_tnl_params_match(&dev, &p));
}

/*
 * {ingress, tunnel, lower, hdr, ok}: shared with test_w3_3_tunnels.py.
 * Ingress is the port MTU. The MAC admits 1508 B of IP at any MTU up to 1500.
 */
static const struct {
	unsigned int ingress, tunnel, lower, hdr;
	bool ok;
} fdo_tnl_mtu_cases[] = {
	{ 1400, 1476, 1500, 20, false },
	{ 1400, 1460, 1500, 40, false },
	{ 1500, 1480, 1500, 20, false },
	{ 1500, 1500, 1540, 40, false },
	{ 1500, 1507, 1600, 20, false },
	{ 1500, 1508, 1527, 20, false },
	{ 1500, 1508, 1528, 20, true },
	{ 1500, 1508, 1547, 40, false },
	{ 1500, 1508, 1548, 40, true },
	{ 1280, 1508, 1528, 20, true },
	{ 2000, 2007, 2100, 20, false },
	{ 2000, 2008, 2028, 20, true },
	{ 0, 1508, 1548, 40, false },
};

static void fdo_tnl_test_mtu_rule(struct kunit *test)
{
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(fdo_tnl_mtu_cases); i++)
		KUNIT_EXPECT_EQ_MSG(test,
				    fdo_tnl_mtu_ok(fdo_tnl_mtu_cases[i].ingress,
						   fdo_tnl_mtu_cases[i].tunnel,
						   fdo_tnl_mtu_cases[i].lower,
						   fdo_tnl_mtu_cases[i].hdr),
				    fdo_tnl_mtu_cases[i].ok, "row %u", i);
}

static struct kunit_case fdo_tunnel_cases[] = {
	KUNIT_CASE(fdo_tnl_test_6in4_template),
	KUNIT_CASE(fdo_tnl_test_4in6_template),
	KUNIT_CASE(fdo_tnl_test_short_buffer),
	KUNIT_CASE(fdo_tnl_test_refuses_dynamic_fields),
	KUNIT_CASE(fdo_tnl_test_refuses_shape),
	KUNIT_CASE(fdo_tnl_test_xfrm_hold),
	KUNIT_CASE(fdo_tnl_test_eth_mangle),
	KUNIT_CASE(fdo_tnl_test_info_params),
	KUNIT_CASE(fdo_tnl_test_mtu_rule),
	{}
};

struct kunit_suite fdo_tunnel_suite = {
	.name = "fdo_tunnel",
	.test_cases = fdo_tunnel_cases,
};
