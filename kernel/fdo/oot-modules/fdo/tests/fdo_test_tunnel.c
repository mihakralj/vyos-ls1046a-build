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
#include <linux/in6.h>
#include <linux/string.h>
#include <linux/xfrm.h>
#include "../include/fdo_internal.h"

/* 198.51.100.1 -> 198.51.100.2, TOS 0xb8 (ECN cleared), DF, TTL 64. */
static const u8 fdo_tnl_golden_6in4[FDO_TNL_V4_HDR_LEN] = {
	0x45, 0xb8, 0x00, 0x00, 0x00, 0x00, 0x40, 0x00,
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
	p->df = true;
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

	p.df = false;
	KUNIT_ASSERT_EQ(test, fdo_tnl_build_outer(&p, buf, sizeof(buf)),
			FDO_TNL_V4_HDR_LEN);
	KUNIT_EXPECT_EQ(test, buf[6], (u8)0x00);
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

static struct kunit_case fdo_tunnel_cases[] = {
	KUNIT_CASE(fdo_tnl_test_6in4_template),
	KUNIT_CASE(fdo_tnl_test_4in6_template),
	KUNIT_CASE(fdo_tnl_test_short_buffer),
	KUNIT_CASE(fdo_tnl_test_refuses_dynamic_fields),
	KUNIT_CASE(fdo_tnl_test_refuses_shape),
	KUNIT_CASE(fdo_tnl_test_xfrm_hold),
	{}
};

struct kunit_suite fdo_tunnel_suite = {
	.name = "fdo_tunnel",
	.test_cases = fdo_tunnel_cases,
};
