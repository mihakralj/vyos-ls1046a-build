// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - W3-5 multicast group table (fdo_mc_core.c)
 *
 * Pins the control-plane contract the hardware stage will consume: link-local
 * and non-multicast groups are refused, a group holds at most
 * FDO_MC_MAX_LISTENERS (8, the vendor ceiling) listeners and a ninth retires
 * it to software, reordering the same members publishes nothing (no INV0
 * SYNC), a port flap parks and restores listeners, and MFC lowering skips
 * the parent vif and refuses a non-FDO egress vif. Phase 1 refusals (host
 * member, duplicate egress, TTL threshold, MTU) keep a group in software,
 * and the F-355 encoders place REPLICATE_PKT's 8-aligned pointer at +96.
 */

#include <kunit/test.h>
#include <linux/string.h>

#include <linux/fsl/fman_pcd_mc.h>

#include "../include/fdo_mc.h"

static struct fdo_mc_key mc_k4(u8 g0, u8 g1, u8 g2, u8 g3, s32 iif)
{
	struct fdo_mc_key k = { .kind = FDO_MC_IP4, .any_src = 1, .iif = iif };

	k.grp[0] = g0;
	k.grp[1] = g1;
	k.grp[2] = g2;
	k.grp[3] = g3;
	return k;
}

static int mc_chain(const struct fdo_mc_table *t, const struct fdo_mc_key *k,
		    struct fdo_mc_node *c)
{
	int idx = fdo_mc_find(t, k);

	return idx < 0 ? 0 : fdo_mc_chain_build(&t->g[idx], c);
}

static void fdo_mc_test_admit(struct kunit *test)
{
	static const u8 ff02[16] = { 0xff, 0x02, [15] = 0xfb };
	static const u8 ff0e[16] = { 0xff, 0x0e, [15] = 0x01 };
	struct fdo_mc_key k = mc_k4(224, 0, 0, 251, 3);
	u8 mac[6];

	KUNIT_EXPECT_EQ(test, fdo_mc_key_admit(&k), FDO_MC_R_LINK_LOCAL);
	k = mc_k4(10, 0, 0, 1, 3);
	KUNIT_EXPECT_EQ(test, fdo_mc_key_admit(&k), FDO_MC_R_NOT_MCAST);
	k = mc_k4(239, 129, 2, 3, 3);
	KUNIT_EXPECT_EQ(test, fdo_mc_key_admit(&k), FDO_MC_R_OK);
	KUNIT_ASSERT_TRUE(test, fdo_mc_dmac(&k, mac));
	KUNIT_EXPECT_EQ(test, mac[3], 0x01);	/* 239.129 -> 01:00:5e:01 */

	k.kind = FDO_MC_IP6;
	memcpy(k.grp, ff02, sizeof(ff02));
	KUNIT_EXPECT_EQ(test, fdo_mc_key_admit(&k), FDO_MC_R_LINK_LOCAL);
	memcpy(k.grp, ff0e, sizeof(ff0e));
	KUNIT_EXPECT_EQ(test, fdo_mc_key_admit(&k), FDO_MC_R_OK);
}

static void fdo_mc_test_bound(struct kunit *test)
{
	struct fdo_mc_table *t = kunit_kzalloc(test, sizeof(*t), GFP_KERNEL);
	struct fdo_mc_listener l[FDO_MC_MAX_LISTENERS + 1] = {};
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	struct fdo_mc_key k = mc_k4(239, 1, 2, 3, 5);
	struct fdo_mc_delta d;
	unsigned int i;

	KUNIT_ASSERT_NOT_NULL(test, t);
	for (i = 0; i <= FDO_MC_MAX_LISTENERS; i++)
		l[i].oif = 20 + i;
	KUNIT_EXPECT_EQ(test, fdo_mc_set(t, &k, l, FDO_MC_MAX_LISTENERS, 0, &d),
			FDO_MC_R_OK);
	KUNIT_EXPECT_EQ(test, mc_chain(t, &k, c), FDO_MC_MAX_LISTENERS);
	KUNIT_EXPECT_TRUE(test, c[FDO_MC_MAX_LISTENERS - 1].last);

	/* Same members in reverse order: nothing to publish. */
	for (i = 0; i < FDO_MC_MAX_LISTENERS; i++)
		l[i].oif = 20 + FDO_MC_MAX_LISTENERS - 1 - i;
	fdo_mc_set(t, &k, l, FDO_MC_MAX_LISTENERS, 0, &d);
	KUNIT_EXPECT_FALSE(test, d.changed);
	KUNIT_EXPECT_EQ(test, t->syncs, 0u);

	/* A ninth listener retires the installed group: one SYNC. */
	l[FDO_MC_MAX_LISTENERS].oif = 99;
	KUNIT_EXPECT_EQ(test, fdo_mc_set(t, &k, l, FDO_MC_MAX_LISTENERS + 1, 0, &d),
			FDO_MC_R_LISTENERS);
	KUNIT_EXPECT_TRUE(test, d.sync);
	KUNIT_EXPECT_LT(test, fdo_mc_find(t, &k), 0);
	KUNIT_EXPECT_EQ(test, t->refused[FDO_MC_R_LISTENERS], 1u);
}

static void fdo_mc_test_flap(struct kunit *test)
{
	struct fdo_mc_table *t = kunit_kzalloc(test, sizeof(*t), GFP_KERNEL);
	struct fdo_mc_listener l[2] = { { .oif = 6 }, { .oif = 7 } };
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	struct fdo_mc_key k = mc_k4(239, 1, 1, 1, 5);

	KUNIT_ASSERT_NOT_NULL(test, t);
	KUNIT_ASSERT_EQ(test, fdo_mc_set(t, &k, l, 2, 0, NULL), FDO_MC_R_OK);
	fdo_mc_port_state(t, 7, true, FDO_MC_KINDS_ALL);
	KUNIT_EXPECT_EQ(test, mc_chain(t, &k, c), 1);
	fdo_mc_port_state(t, 7, false, FDO_MC_KINDS_ALL);
	KUNIT_EXPECT_EQ(test, mc_chain(t, &k, c), 2);
	fdo_mc_port_state(t, 5, true, FDO_MC_KINDS_ALL);
	KUNIT_EXPECT_EQ(test, mc_chain(t, &k, c), 0);
	fdo_mc_port_state(t, 5, false, FDO_MC_KINDS_ALL);
	KUNIT_EXPECT_EQ(test, mc_chain(t, &k, c), 2);
	KUNIT_EXPECT_EQ(test, t->syncs, 3u);
	fdo_mc_port_remove(t, 5, FDO_MC_KINDS_ALL);
	KUNIT_EXPECT_EQ(test, t->n_groups, 0u);
}

static void fdo_mc_test_mfc_lower(struct kunit *test)
{
	static const s32 ifx[4] = { 3, 4, 5, 6 };
	struct fdo_mc_listener out[FDO_MC_MAX_LISTENERS];
	u8 ok[4] = { 1, 1, 1, 1 };
	u8 ttls[4] = { 1, 1, 255, 1 };
	unsigned int n = 0;
	s32 iif = 0;

	KUNIT_EXPECT_EQ(test, fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, 4, out, &n, &iif),
			FDO_MC_R_OK);
	KUNIT_EXPECT_EQ(test, iif, 3);
	KUNIT_ASSERT_EQ(test, n, 2u);	/* parent vif 0 and ttl 255 skipped */
	KUNIT_EXPECT_EQ(test, out[0].oif, 4);
	KUNIT_EXPECT_EQ(test, out[1].oif, 6);

	ok[3] = 0;
	KUNIT_EXPECT_EQ(test, fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, 4, out, &n, &iif),
			FDO_MC_R_OIF);
	KUNIT_EXPECT_EQ(test, iif, 3);	/* known, so a refused replace can delete */
}

static void fdo_mc_test_refusals(struct kunit *test)
{
	struct fdo_mc_table *t = kunit_kzalloc(test, sizeof(*t), GFP_KERNEL);
	struct fdo_mc_listener l[3] = { { .oif = 6, .mtu = 1500 },
					{ .oif = 7, .mtu = 1400 },
					{ .oif = 6 } };
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	struct fdo_mc_key k = mc_k4(239, 3, 3, 3, 5);
	static const s32 ifx[3] = { 3, 4, 5 };
	u8 ok[3] = { 1, 1, 1 }, ttls[3] = { 1, 1, 2 };
	struct fdo_mc_listener out[FDO_MC_MAX_LISTENERS];
	unsigned int n;
	s32 iif;

	KUNIT_ASSERT_NOT_NULL(test, t);
	KUNIT_EXPECT_EQ(test, FDO_MC_CHAIN_MAX, FDO_MC_MAX_LISTENERS);
	KUNIT_EXPECT_EQ(test, fdo_mc_set(t, &k, l, 3, 0, NULL), FDO_MC_R_DUP);
	KUNIT_EXPECT_EQ(test, fdo_mc_set_mtu(t, &k, l, 2, 0, 1500, NULL),
			FDO_MC_R_MTU);
	l[1].mtu = 1500;
	KUNIT_EXPECT_EQ(test, fdo_mc_set_mtu(t, &k, l, 2, 0, 1500, NULL),
			FDO_MC_R_OK);
	KUNIT_EXPECT_EQ(test, mc_chain(t, &k, c), 2);
	KUNIT_EXPECT_EQ(test, fdo_mc_set(t, &k, l, 2, FDO_MC_GF_HOST, NULL),
			FDO_MC_R_HOST);
	KUNIT_EXPECT_LT(test, fdo_mc_find(t, &k), 0);
	KUNIT_EXPECT_EQ(test, fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, 3, out, &n,
					       &iif), FDO_MC_R_TTL);
	KUNIT_EXPECT_STREQ(test, fdo_mc_reason_name(FDO_MC_R_HOST), "host");
}

static void fdo_mc_test_encode(struct kunit *test)
{
	struct fman_pcd_mc_member m[2] = {
		{ .tx_fqid = 0x1001, .eth_type = 0x0800 },
		{ .tx_fqid = 0x1001, .eth_type = 0x0800 },
	};
	struct fdo_mc_key k = mc_k4(239, 1, 1, 1, 5);
	static const u8 l4[4] = { 0x13, 0x88, 0x27, 0x10 };
	u8 *r = kunit_kzalloc(test, FMAN_PCD_MC_REC_USED, GFP_KERNEL);
	u8 key[FDO_MC_ROOT_KEY_SIZE];

	KUNIT_ASSERT_NOT_NULL(test, r);
	KUNIT_EXPECT_EQ(test, fman_pcd_mc_members_check(m, 2), -EEXIST);
	m[1].tx_fqid = 0x1002;
	KUNIT_EXPECT_EQ(test, fman_pcd_mc_members_check(m, 2), 0);

	k.any_src = 0;
	k.src[0] = 10;
	KUNIT_ASSERT_TRUE(test, fdo_mc_root_key(&k, l4, key));
	KUNIT_EXPECT_EQ(test, FDO_MC_ROOT_KEY_SIZE, FMAN_PCD_MC_ROOT_KEY_SIZE);
	KUNIT_ASSERT_EQ(test, fman_pcd_mc_encode_root(r, key, 0x0800, 0x100,
						      0x12345678200ULL, 0x140),
			0);
	KUNIT_EXPECT_EQ(test, r[FMAN_PCD_MC_ROOT_OPC_OFF], 0x04);
	KUNIT_EXPECT_EQ(test, r[FMAN_PCD_MC_ROOT_OPC_OFF + 4],
			FMAN_PCD_MC_OPC_REPLICATE_PKT);
	KUNIT_EXPECT_EQ(test, get_unaligned_be64(r + FMAN_PCD_MC_ROOT_REPL_OFF),
			0x12345678200ULL);
	KUNIT_EXPECT_EQ(test, FMAN_PCD_MC_ROOT_REPL_OFF % 8, 0);

	memset(r, 0, FMAN_PCD_MC_REC_USED);
	KUNIT_ASSERT_EQ(test, fman_pcd_mc_encode_member(r, &m[0], 0xabcd00000200ULL,
							0), 0);
	KUNIT_EXPECT_EQ(test, get_unaligned_be16(r + 2), 0xabcd);
	KUNIT_EXPECT_EQ(test, get_unaligned_be32(r + 4), 0x200u);
	KUNIT_EXPECT_EQ(test, r[FMAN_PCD_MC_MEMBER_OPC_OFF],
			FMAN_PCD_MC_OPC_INSERT_L2_HDR);
	KUNIT_EXPECT_EQ(test, get_unaligned_be32(r + FMAN_PCD_MC_MEMBER_ENQ_OFF + 4),
			0x1001u);
}

static struct kunit_case fdo_mc_cases[] = {
	KUNIT_CASE(fdo_mc_test_admit),
	KUNIT_CASE(fdo_mc_test_bound),
	KUNIT_CASE(fdo_mc_test_flap),
	KUNIT_CASE(fdo_mc_test_mfc_lower),
	KUNIT_CASE(fdo_mc_test_refusals),
	KUNIT_CASE(fdo_mc_test_encode),
	{}
};

struct kunit_suite fdo_mc_suite = {
	.name = "fdo_mc",
	.test_cases = fdo_mc_cases,
};
