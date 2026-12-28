// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - X2 NATPT lab probe parser and template (specs/x2-nat64-probe-abi.md)
 *
 * Pins the debugfs grammar fdo_natpt_parse() accepts and the parameter word
 * and L3 template fdo_natpt_build() hands the F-357 record emitter. The
 * microcode loses the frame on a wrong template length and adds protocol,
 * length and checksum to the template's sum, so those bytes must be exact.
 */

#include <kunit/test.h>
#include <linux/string.h>

#include "../include/fdo_internal.h"

#define ADD_4TO6 "add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 " \
		 "fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15\n"
#define ADD_6TO4 "add eth3 6to4 udp fd00:99:1::15 40000 fd00:99:1::185 5001 " \
		 "10.99.1.185 10.99.1.15 eth4 02:00:00:00:00:15"

static const u8 v6_185[16] = { 0xfd, 0x00, 0x00, 0x99, 0x00, 0x01, 0, 0,
			       0, 0, 0, 0, 0, 0, 0x01, 0x85 };
static const u8 v6_15[16] = { 0xfd, 0x00, 0x00, 0x99, 0x00, 0x01, 0, 0,
			      0, 0, 0, 0, 0, 0, 0x00, 0x15 };
static const u8 v4_15[4] = { 10, 99, 1, 15 };
static const u8 v4_185[4] = { 10, 99, 1, 185 };
static const u8 mac_15[ETH_ALEN] = { 0x02, 0, 0, 0, 0, 0x15 };

static void fdo_natpt_test_parse_4to6(struct kunit *test)
{
	struct fdo_natpt_req r;

	memset(&r, 0xa5, sizeof(r));
	KUNIT_ASSERT_EQ(test, fdo_natpt_parse(ADD_4TO6, &r), 0);
	KUNIT_EXPECT_FALSE(test, r.del);
	KUNIT_EXPECT_EQ(test, r.dir, FDO_NATPT_4TO6);
	KUNIT_EXPECT_STREQ(test, r.iif, "eth3");
	KUNIT_EXPECT_STREQ(test, r.oif, "eth3");
	KUNIT_EXPECT_MEMEQ(test, r.src, v4_15, 4);
	KUNIT_EXPECT_MEMEQ(test, r.dst, v4_185, 4);
	KUNIT_EXPECT_MEMEQ(test, r.tsrc, v6_185, 16);
	KUNIT_EXPECT_MEMEQ(test, r.tdst, v6_15, 16);
	KUNIT_EXPECT_EQ(test, ntohs(r.sport), 40000);
	KUNIT_EXPECT_EQ(test, ntohs(r.dport), 5001);
	KUNIT_EXPECT_MEMEQ(test, r.dmac, mac_15, ETH_ALEN);
	/* A v4 address leaves the rest of the 16-byte lane zero. */
	KUNIT_EXPECT_TRUE(test, !memchr_inv(r.src + 4, 0, 12));
	KUNIT_EXPECT_TRUE(test, !memchr_inv(r.dst + 4, 0, 12));
}

static void fdo_natpt_test_parse_6to4_and_del(struct kunit *test)
{
	struct fdo_natpt_req r;

	KUNIT_ASSERT_EQ(test, fdo_natpt_parse(ADD_6TO4, &r), 0);
	KUNIT_EXPECT_EQ(test, r.dir, FDO_NATPT_6TO4);
	KUNIT_EXPECT_STREQ(test, r.oif, "eth4");
	KUNIT_EXPECT_MEMEQ(test, r.src, v6_15, 16);
	KUNIT_EXPECT_MEMEQ(test, r.tsrc, v4_185, 4);
	KUNIT_EXPECT_TRUE(test, !memchr_inv(r.tsrc + 4, 0, 12));

	KUNIT_ASSERT_EQ(test, fdo_natpt_parse("del\n", &r), 0);
	KUNIT_EXPECT_TRUE(test, r.del);
	KUNIT_EXPECT_EQ(test, fdo_natpt_parse("del now", &r), -EINVAL);
}

static void fdo_natpt_test_parse_rejects(struct kunit *test)
{
	static const char * const bad[] = {
		"",
		"add",
		"flush",
		/* eth0 is the management lifeline, either side. */
		"add eth0 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth0 02:00:00:00:00:15",
		/* UDP only. */
		"add eth3 4to6 tcp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 4to4 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		/* Wrong family on either side. */
		"add eth3 4to6 udp fd00:99:1::15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 10.99.1.185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 6to4 udp fd00:99:1::15 40000 fd00:99:1::185 5001 fd00:99:1::185 10.99.1.15 eth3 02:00:00:00:00:15",
		/* Unspecified or multicast addresses. */
		"add eth3 4to6 udp 0.0.0.0 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 4to6 udp 10.99.1.15 40000 224.0.0.1 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 :: fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 ff02::1 eth3 02:00:00:00:00:15",
		/* Port 0, port overflow, trailing garbage in an address. */
		"add eth3 4to6 udp 10.99.1.15 0 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 65536 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		"add eth3 4to6 udp 10.99.1.15x 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
		/* Next-hop MAC must be a valid unicast address. */
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 01:00:5e:00:00:01",
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 00:00:00:00:00:00",
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00",
		/* Missing and extra tokens, over-long interface name. */
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3",
		"add eth3 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15 x",
		"add abcdefghijklmnopq 4to6 udp 10.99.1.15 40000 10.99.1.185 5001 fd00:99:1::185 fd00:99:1::15 eth3 02:00:00:00:00:15",
	};
	struct fdo_natpt_req r;
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(bad); i++)
		KUNIT_EXPECT_EQ_MSG(test, fdo_natpt_parse(bad[i], &r), -EINVAL,
				    "accepted: %s", bad[i]);
	KUNIT_EXPECT_EQ(test, fdo_natpt_parse(NULL, &r), -EINVAL);
	KUNIT_EXPECT_EQ(test, fdo_natpt_parse("del", NULL), -EINVAL);
}

static void fdo_natpt_test_build_4to6(struct kunit *test)
{
	struct fdo_natpt_req r;
	u8 tmpl[FDO_NATPT_TMPL_MAX];
	u8 want[FDO_NATPT_TMPL_MAX] = { 0x60, 0, 0, 0, 0, 0, 17, 0 };
	u32 word = 0;
	u8 len = 0;

	memcpy(want + 8, v6_185, 16);
	memcpy(want + 24, v6_15, 16);
	KUNIT_ASSERT_EQ(test, fdo_natpt_parse(ADD_4TO6, &r), 0);
	memset(tmpl, 0xa5, sizeof(tmpl));
	KUNIT_ASSERT_EQ(test, fdo_natpt_build(&r, &word, tmpl, &len), 0);
	/* Hop limit from the replaced TTL (bit 24), length 40 in [23:16]. */
	KUNIT_EXPECT_EQ(test, word, 0x01280000U);
	KUNIT_EXPECT_EQ(test, len, 40);
	KUNIT_EXPECT_MEMEQ(test, tmpl, want, sizeof(want));
}

static void fdo_natpt_test_build_6to4(struct kunit *test)
{
	struct fdo_natpt_req r;
	u8 tmpl[FDO_NATPT_TMPL_MAX];
	u8 want[20] = { 0x45, 0, 0, 0, 0, 0, 0x40, 0x00 };
	u32 word = 0;
	u8 len = 0;

	memcpy(want + 12, v4_185, 4);
	memcpy(want + 16, v4_15, 4);
	KUNIT_ASSERT_EQ(test, fdo_natpt_parse(ADD_6TO4, &r), 0);
	memset(tmpl, 0xa5, sizeof(tmpl));
	KUNIT_ASSERT_EQ(test, fdo_natpt_build(&r, &word, tmpl, &len), 0);
	/* TTL from the hop limit, length 20, IPv4 IDs counted from 1. */
	KUNIT_EXPECT_EQ(test, word, 0x01140001U);
	KUNIT_EXPECT_EQ(test, len, 20);
	/* Protocol, length, ID, TTL and checksum stay zero; DF set. */
	KUNIT_EXPECT_MEMEQ(test, tmpl, want, sizeof(want));
	KUNIT_EXPECT_TRUE(test, !memchr_inv(tmpl + 20, 0, 20));
}

static void fdo_natpt_test_build_rejects(struct kunit *test)
{
	struct fdo_natpt_req r;
	u8 tmpl[FDO_NATPT_TMPL_MAX];
	u32 word;
	u8 len;

	KUNIT_ASSERT_EQ(test, fdo_natpt_parse(ADD_4TO6, &r), 0);
	r.dir = 0;
	KUNIT_EXPECT_EQ(test, fdo_natpt_build(&r, &word, tmpl, &len), -EINVAL);
	KUNIT_ASSERT_EQ(test, fdo_natpt_parse("del", &r), 0);
	KUNIT_EXPECT_EQ(test, fdo_natpt_build(&r, &word, tmpl, &len), -EINVAL);
}

static struct kunit_case fdo_natpt_cases[] = {
	KUNIT_CASE(fdo_natpt_test_parse_4to6),
	KUNIT_CASE(fdo_natpt_test_parse_6to4_and_del),
	KUNIT_CASE(fdo_natpt_test_parse_rejects),
	KUNIT_CASE(fdo_natpt_test_build_4to6),
	KUNIT_CASE(fdo_natpt_test_build_6to4),
	KUNIT_CASE(fdo_natpt_test_build_rejects),
	{}
};

struct kunit_suite fdo_natpt_suite = {
	.name = "fdo_natpt",
	.test_cases = fdo_natpt_cases,
};
