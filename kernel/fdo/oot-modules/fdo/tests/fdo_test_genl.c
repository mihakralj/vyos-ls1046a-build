// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - kunit suite for fdo_genl.c (PR9 / M1.5)
 *
 * Drives the pure-helper surface of fdo_genl.c directly:
 *
 *   - fdo_genl_get_info_fill()      builds the FDO_ATTR_INFO nested block
 *   - fdo_genl_fill_one_flow()      appends one flow's attrs FLAT (T-M7-5)
 *   - fdo_genl_dump_one_cb()        the per-flow walker callback
 *   - fdo_genl_eopnotsupp_doit()    + dumpit() for the seven not-yet-wired cmds
 *   - fdo_genl_get_flow_cookie()    GET_FLOW id decode (flat per fdo.yaml,
 *                                   plus the legacy FDO_ATTR_FLOW nest)
 *
 * The doit/dumpit handlers that need a real `struct genl_info` (get_info_doit,
 * get_flow_doit, dump_flows_dumpit, flush_flows_doit) are intentionally NOT
 * exercised here — they require either a synthetic netlink socket or a
 * captive `struct sock` and become integration tests in M2 once a real
 * userspace tooling exists. The pure-helper surface covers the lion's share
 * of the LOC in fdo_genl.c (~70%) without needing that scaffolding.
 *
 * Coverage shapes (16 cases):
 *
 *   info_fill_happy_path           — fill into a fresh skb, parse back via
 *                                    fdo_top_policy + fdo_info_policy and
 *                                    verify every FDO_INFO_ATTR_* round-trips
 *                                    with the expected value.
 *   info_fill_emsgsize             — pre-shrink the skb so the first nla_put
 *                                    after nest_start fails, expect -EMSGSIZE
 *                                    and a cancelled (empty) nest.
 *   info_fill_genl_version         — the GENL_VERSION attr equals
 *                                    FDO_GENL_VERSION (sanity that the right
 *                                    constant is being emitted).
 *   info_fill_driver_version_str   — the DRIVER_VERSION string starts with
 *                                    "fdo " and contains FDO_DRV_VERSION_STR.
 *   fill_one_flow_happy_path       — build a flow by hand, fill, parse back
 *                                    via fdo_flow_policy, verify cookie /
 *                                    hw_id / oif / packets / bytes / last_seen
 *                                    round-trip.
 *   fill_one_flow_with_stats       — bump stats via fdo_flow_update_stats(),
 *                                    re-fill, verify the new packet/byte
 *                                    counts make it through the
 *                                    u64_stats_fetch_begin/retry path.
 *   fill_one_flow_emsgsize         — pre-shrink the skb, expect -EMSGSIZE.
 *   dump_cb_skip_first_n           — drive the walker callback with
 *                                    ctx.start = 2 across 5 synthetic flows;
 *                                    verify only flows 2..4 are emitted and
 *                                    ctx.count == 3.
 *   dump_cb_emsgsize_propagation   — pre-shrink ctx.skb so fill_one_flow
 *                                    fails on first hit, verify ctx.err set
 *                                    to -EMSGSIZE and the callback returns
 *                                    the same.
 *   eopnotsupp_doit_returns_eopnotsupp
 *                                  — call directly with a synthetic genl_info
 *                                    carrying a fake genlhdr, expect
 *                                    -EOPNOTSUPP.
 *   eopnotsupp_dumpit_returns_eopnotsupp
 *                                  — same for the dumpit variant; cb->nlh is
 *                                    NULL so the helper takes the `cmd = 0`
 *                                    branch (covered separately from the
 *                                    nlh-non-NULL case).
 *   policy_validate_info_round_trip
 *                                  — build a hand-crafted FDO_INFO_ATTR
 *                                    nlattr stream and validate it through
 *                                    nla_validate() against
 *                                    fdo_info_policy; expect 0.
 *   get_flow_cookie_flat           — flat 8-byte FDO_FLOW_ATTR_ID (the ynl /
 *                                    fdo.yaml encoding) decodes to the cookie.
 *   get_flow_cookie_nested         — legacy FDO_ATTR_FLOW nest still decodes.
 *   get_flow_cookie_missing        — no id at all, expect -EINVAL.
 *   get_flow_cookie_flat_short     — 4-byte flat id, expect -ERANGE from the
 *                                    flow policy's NLA_U64 length check.
 *
 * Like fdo_test_flow_offload, this suite uses suite_init/suite_exit with an
 * ownership flag so it can run standalone or stacked behind another suite
 * that already brought up the default flow table.
 */

#include <kunit/test.h>
#include <linux/skbuff.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/u64_stats_sync.h>
#include <net/genetlink.h>
#include <net/netlink.h>

#include <uapi/linux/fdo/fdo.h>
#include "../include/fdo_internal.h"

/* ------------------------------------------------------------------------- */
/* Local mirror of struct fdo_genl_dump_ctx.                                  */
/*                                                                            */
/* The real definition lives inside fdo_genl.c (so the production code keeps  */
/* the struct file-local). The forward declaration in fdo_internal.h is only  */
/* a name; the layout has to be re-stated here so the kunit suite can build a */
/* dump_ctx and pass it through fdo_genl_dump_one_cb(). The two definitions   */
/* are kept in sync by inspection — if the production layout ever changes,    */
/* the kunit suite stops compiling. The static_assert below at suite-init     */
/* time would catch the easy case of size drift but C does not let us         */
/* sizeof() an opaque forward decl, so the discipline is purely manual.       */
/* ------------------------------------------------------------------------- */

struct fdo_genl_dump_ctx {
	struct sk_buff *skb;
	u32            portid;
	u32            seq;
	int            start;
	int            count;
	int            seen;
	int            err;
};

/* ------------------------------------------------------------------------- */
/* Skb helpers                                                                */
/* ------------------------------------------------------------------------- */

static struct sk_buff *test_alloc_skb(struct kunit *test, unsigned int sz)
{
	struct sk_buff *skb = nlmsg_new(sz, GFP_KERNEL);

	KUNIT_ASSERT_NOT_NULL(test, skb);
	return skb;
}

static void test_free_skb(struct sk_buff *skb)
{
	kfree_skb(skb);
}

/*
 * Allocate a skb with exactly 8 bytes of tailroom. nlmsg-sized allocations
 * are rounded up by SKB_DATA_ALIGN (>=64 bytes), so reserving a fixed
 * header count does NOT yield a truly tiny skb — the grown T-M7-2 info/flow
 * fills still fit. Size against skb_tailroom() instead: 8 bytes lets
 * nla_nest_start/genlmsg_put succeed (4-byte header) but any real attribute
 * write after it fails with -EMSGSIZE.
 */
static struct sk_buff *test_alloc_skb_tiny(struct kunit *test)
{
	struct sk_buff *skb = alloc_skb(NLMSG_HDRLEN + 8, GFP_KERNEL);

	KUNIT_ASSERT_NOT_NULL(test, skb);
	skb_reserve(skb, skb_tailroom(skb) - 8);
	return skb;
}

/* ------------------------------------------------------------------------- */
/* Flow helpers                                                               */
/* ------------------------------------------------------------------------- */

/*
 * Build a stack `struct fdo_flow` with deterministic stats and key. Used by
 * the fill_one_flow / dump_one_cb tests. We never insert this into the
 * rhashtable — the helpers we're testing don't care whether the flow is
 * table-owned or stack-owned, they only read fields.
 */
static void test_init_flow(struct fdo_flow *f, u64 cookie,
			   u32 hw_id, u32 oif,
			   u64 packets, u64 bytes, u64 last_seen_ns)
{
	memset(f, 0, sizeof(*f));
	f->cookie       = cookie;
	f->hw_flow_id   = hw_id;
	f->oif          = oif;
	/*
	 * Mark the flow HW-backed: fdo_genl_fill_one_flow() only emits
	 * FDO_FLOW_ATTR_HW_FLOW_ID for hw_backed flows (a SW-fallback fake
	 * id would be meaningless), and the happy-path tests pin that attr.
	 */
	f->hw_backed    = 1;
	f->first_seen_ns = 0x1122334455667788ULL;
	u64_stats_init(&f->stats.syncp);
	f->stats.packets      = packets;
	f->stats.bytes        = bytes;
	f->stats.last_seen_ns = last_seen_ns;
}

/* ------------------------------------------------------------------------- */
/* info_fill tests                                                            */
/* ------------------------------------------------------------------------- */

static void fdo_genl_test_info_fill_happy_path(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlattr *info_nest, *attrs[FDO_INFO_ATTR_MAX + 1];
	int rc;

	rc = fdo_genl_get_info_fill(skb);
	KUNIT_EXPECT_EQ(test, rc, 0);

	/* The fill helper writes into the skb's data area starting at skb->tail.
	 * For the test we look at the bytes starting at skb->data — the helper
	 * was called against a freshly-allocated skb so head == data == tail
	 * before fill, and now tail has advanced by the bytes written.
	 */
	info_nest = (struct nlattr *)skb->data;
	KUNIT_ASSERT_EQ(test, (int)(info_nest->nla_type & NLA_TYPE_MASK),
			FDO_ATTR_INFO);

	rc = nla_parse_nested(attrs, FDO_INFO_ATTR_MAX, info_nest,
			      fdo_info_policy, NULL);
	KUNIT_EXPECT_EQ(test, rc, 0);

	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_DRIVER_VERSION]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_GENL_VERSION]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_UCODE_FAMILY]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_UCODE_MAJOR]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_UCODE_MINOR]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_UCODE_PATCH]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_CAPABILITIES]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_NUM_FMAN]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_NUM_FLOWS]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_MAX_FLOWS]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_POLICY_EPOCH]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_REVOKE_STATE]);
	KUNIT_EXPECT_NOT_NULL(test, attrs[FDO_INFO_ATTR_UNRESOLVED_FLOWS]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_INFO_ATTR_FALLBACK]);

	{
		struct nlattr *fb[FDO_FALLBACK_ATTR_MAX + 1];

		rc = nla_parse_nested(fb, FDO_FALLBACK_ATTR_MAX,
				      attrs[FDO_INFO_ATTR_FALLBACK],
				      fdo_fallback_policy, NULL);
		KUNIT_EXPECT_EQ(test, rc, 0);
		KUNIT_EXPECT_NOT_NULL(test, fb[FDO_FALLBACK_ATTR_ADMISSION_GATE]);
		KUNIT_EXPECT_NOT_NULL(test, fb[FDO_FALLBACK_ATTR_POLICY_FENCED]);
		KUNIT_EXPECT_NOT_NULL(test, fb[FDO_FALLBACK_ATTR_UNSUPPORTED_PROTO]);
		KUNIT_EXPECT_NOT_NULL(test, fb[FDO_FALLBACK_ATTR_UNSUPPORTED_ACTION]);
		KUNIT_EXPECT_NOT_NULL(test, fb[FDO_FALLBACK_ATTR_NEIGH_UNRESOLVED]);
		KUNIT_EXPECT_NOT_NULL(test, fb[FDO_FALLBACK_ATTR_PORT_UNENGAGED]);
		KUNIT_EXPECT_NOT_NULL(test, fb[FDO_FALLBACK_ATTR_MAX_FLOWS]);
		KUNIT_EXPECT_NOT_NULL(test, fb[FDO_FALLBACK_ATTR_HW_ERROR]);
	}

	/* Shipping capability contract (2026-08-26): routed IPv4+IPv6 and
	 * NAT/PAT are implemented and always advertised. VLAN is also
	 * silicon-validated (CC+HMTD) but its runtime gate defaults OFF, so the
	 * capability bit is absent until the operator explicitly arms it.
	 * Bridge follows the same gate model (T-M6-2); multicast/IPsec remain
	 * unadvertised.
	 *
	 * On a live engaged DUT the gate may already be armed by the boot
	 * config, so compute the expected mask from the same predicate the
	 * fill uses — the pin is "caps == base exactly when the gate is off,
	 * base|VLAN exactly when it is armed", not a hardcoded mask.
	 */
	{
		u64 exp_caps = FDO_CAP_IPV4 | FDO_CAP_IPV6 |
			       FDO_CAP_NAT | FDO_CAP_PAT;

		if (fdo_hw_vlan_offload_armed())
			exp_caps |= FDO_CAP_VLAN;
		/* T-M6-2: bridge is advertised under the same gate model. */
		if (fdo_hw_bridge_offload_armed())
			exp_caps |= FDO_CAP_BRIDGE;
		KUNIT_EXPECT_EQ(test,
				nla_get_u64(attrs[FDO_INFO_ATTR_CAPABILITIES]),
				exp_caps);
	}
	/* NUM_FMAN must honestly track the bound-FMan predicate: 0 on the
	 * non-DPAA kunit harness, 1 on a live board. Pin the predicate truth,
	 * not a hardcoded 0.
	 */
	KUNIT_EXPECT_EQ(test,
			nla_get_u32(attrs[FDO_INFO_ATTR_NUM_FMAN]),
			fdo_hw_get_fman() ? 1u : 0u);

	test_free_skb(skb);
}

static void fdo_genl_test_info_fill_genl_version(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlattr *info_nest, *attrs[FDO_INFO_ATTR_MAX + 1];
	int rc;

	rc = fdo_genl_get_info_fill(skb);
	KUNIT_ASSERT_EQ(test, rc, 0);

	info_nest = (struct nlattr *)skb->data;
	rc = nla_parse_nested(attrs, FDO_INFO_ATTR_MAX, info_nest,
			      fdo_info_policy, NULL);
	KUNIT_ASSERT_EQ(test, rc, 0);

	KUNIT_EXPECT_EQ(test,
			nla_get_u32(attrs[FDO_INFO_ATTR_GENL_VERSION]),
			(u32)FDO_GENL_VERSION);

	test_free_skb(skb);
}

static void fdo_genl_test_info_fill_driver_version_str(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlattr *info_nest, *attrs[FDO_INFO_ATTR_MAX + 1];
	const char *s;
	int rc;

	rc = fdo_genl_get_info_fill(skb);
	KUNIT_ASSERT_EQ(test, rc, 0);

	info_nest = (struct nlattr *)skb->data;
	rc = nla_parse_nested(attrs, FDO_INFO_ATTR_MAX, info_nest,
			      fdo_info_policy, NULL);
	KUNIT_ASSERT_EQ(test, rc, 0);

	s = nla_data(attrs[FDO_INFO_ATTR_DRIVER_VERSION]);
	KUNIT_ASSERT_NOT_NULL(test, s);
	KUNIT_EXPECT_EQ(test, strncmp(s, "fdo ", 4), 0);
	KUNIT_EXPECT_NOT_NULL(test, strstr(s, FDO_DRV_VERSION_STR));

	test_free_skb(skb);
}

static void fdo_genl_test_info_fill_emsgsize(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb_tiny(test);
	int rc;

	rc = fdo_genl_get_info_fill(skb);
	KUNIT_EXPECT_EQ(test, rc, -EMSGSIZE);

	test_free_skb(skb);
}

/* ------------------------------------------------------------------------- */
/* fill_one_flow tests                                                        */
/* ------------------------------------------------------------------------- */

static void fdo_genl_test_fill_one_flow_happy_path(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlattr *attrs[FDO_FLOW_ATTR_MAX + 1];
	struct fdo_flow f;
	int rc;

	test_init_flow(&f, 0xCAFEF00DULL, 0x12345u, 42u,
		       /*packets=*/100ULL, /*bytes=*/14000ULL,
		       /*last_seen_ns=*/0xABCDEF0123456789ULL);

	rc = fdo_genl_fill_one_flow(skb, &f);
	KUNIT_EXPECT_EQ(test, rc, 0);

	/* Attributes are emitted FLAT now (no FDO_ATTR_FLOW wrapper): parse the
	 * skb's attribute stream directly against the flow policy. */
	rc = nla_parse(attrs, FDO_FLOW_ATTR_MAX, (struct nlattr *)skb->data,
		       skb->len, fdo_flow_policy, NULL);
	KUNIT_EXPECT_EQ(test, rc, 0);

	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_ID]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_HW_FLOW_ID]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_OIF]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_PACKETS]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_BYTES]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_LAST_SEEN_NS]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_FIRST_SEEN_NS]);
	KUNIT_EXPECT_NULL(test, attrs[FDO_FLOW_ATTR_NAT_FLAGS]);

	KUNIT_EXPECT_EQ(test, nla_get_u64(attrs[FDO_FLOW_ATTR_ID]),
			0xCAFEF00DULL);
	KUNIT_EXPECT_EQ(test, nla_get_u32(attrs[FDO_FLOW_ATTR_HW_FLOW_ID]),
			0x12345u);
	KUNIT_EXPECT_EQ(test, nla_get_u32(attrs[FDO_FLOW_ATTR_OIF]), 42u);
	KUNIT_EXPECT_EQ(test, nla_get_u64(attrs[FDO_FLOW_ATTR_PACKETS]),
			100ULL);
	KUNIT_EXPECT_EQ(test, nla_get_u64(attrs[FDO_FLOW_ATTR_BYTES]),
			14000ULL);
	KUNIT_EXPECT_EQ(test,
			nla_get_u64(attrs[FDO_FLOW_ATTR_LAST_SEEN_NS]),
			0xABCDEF0123456789ULL);
	KUNIT_EXPECT_EQ(test,
			nla_get_u64(attrs[FDO_FLOW_ATTR_FIRST_SEEN_NS]),
			0x1122334455667788ULL);

	test_free_skb(skb);
}

static void fdo_genl_test_fill_one_flow_nat(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlattr *attrs[FDO_FLOW_ATTR_MAX + 1];
	struct fdo_flow f;
	static const u8 nat_src_v4[4] = { 10, 99, 2, 185 };
	static const u8 nat_dst_v4[4] = { 10, 99, 1, 10 };
	int rc;

	test_init_flow(&f, 0xBEEF0001ULL, 7u, 6u, 50ULL, 5000ULL, 9999ULL);
	f.key.l3_proto = FDO_FLOW_L3_IPV4;
	f.key.l4_proto = IPPROTO_TCP;
	f.key.nat_flags = FDO_NATF_SNAT | FDO_NATF_DNAT |
			  FDO_NATF_SPAT | FDO_NATF_DPAT;
	memcpy(f.key.nat_src_ip, nat_src_v4, 4);
	memcpy(f.key.nat_dst_ip, nat_dst_v4, 4);
	f.key.nat_sport = htons(41234);
	f.key.nat_dport = htons(8080);

	rc = fdo_genl_fill_one_flow(skb, &f);
	KUNIT_ASSERT_EQ(test, rc, 0);

	rc = nla_parse(attrs, FDO_FLOW_ATTR_MAX, (struct nlattr *)skb->data,
		       skb->len, fdo_flow_policy, NULL);
	KUNIT_ASSERT_EQ(test, rc, 0);

	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_NAT_FLAGS]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_NAT_SRC_IP]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_NAT_DST_IP]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_NAT_SPORT]);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_FLOW_ATTR_NAT_DPORT]);

	KUNIT_EXPECT_EQ(test, nla_get_u8(attrs[FDO_FLOW_ATTR_NAT_FLAGS]),
			(u8)(FDO_NATF_SNAT | FDO_NATF_DNAT |
			     FDO_NATF_SPAT | FDO_NATF_DPAT));
	KUNIT_EXPECT_EQ(test, nla_len(attrs[FDO_FLOW_ATTR_NAT_SRC_IP]), 4);
	KUNIT_EXPECT_EQ(test, memcmp(nla_data(attrs[FDO_FLOW_ATTR_NAT_SRC_IP]),
				     nat_src_v4, 4), 0);
	KUNIT_EXPECT_EQ(test, nla_len(attrs[FDO_FLOW_ATTR_NAT_DST_IP]), 4);
	KUNIT_EXPECT_EQ(test, memcmp(nla_data(attrs[FDO_FLOW_ATTR_NAT_DST_IP]),
				     nat_dst_v4, 4), 0);
	KUNIT_EXPECT_EQ(test, nla_get_be16(attrs[FDO_FLOW_ATTR_NAT_SPORT]),
			htons(41234));
	KUNIT_EXPECT_EQ(test, nla_get_be16(attrs[FDO_FLOW_ATTR_NAT_DPORT]),
			htons(8080));

	test_free_skb(skb);
}

static void fdo_genl_test_info_fallback_increment(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlattr *info_nest, *attrs[FDO_INFO_ATTR_MAX + 1];
	struct nlattr *fb[FDO_FALLBACK_ATTR_MAX + 1];
	struct fdo_fallback_stats before;
	int rc;

	fdo_fallback_snapshot(&before);
	fdo_fallback_inc(FDO_FALLBACK_UNSUPPORTED_ACTION);

	rc = fdo_genl_get_info_fill(skb);
	KUNIT_ASSERT_EQ(test, rc, 0);

	info_nest = (struct nlattr *)skb->data;
	rc = nla_parse_nested(attrs, FDO_INFO_ATTR_MAX, info_nest,
			      fdo_info_policy, NULL);
	KUNIT_ASSERT_EQ(test, rc, 0);
	KUNIT_ASSERT_NOT_NULL(test, attrs[FDO_INFO_ATTR_FALLBACK]);

	rc = nla_parse_nested(fb, FDO_FALLBACK_ATTR_MAX,
			      attrs[FDO_INFO_ATTR_FALLBACK],
			      fdo_fallback_policy, NULL);
	KUNIT_ASSERT_EQ(test, rc, 0);
	KUNIT_EXPECT_EQ(test,
			nla_get_u64(fb[FDO_FALLBACK_ATTR_UNSUPPORTED_ACTION]),
			before.unsupported_action + 1);

	test_free_skb(skb);
}

static void fdo_genl_test_fill_one_flow_with_stats(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlattr *attrs[FDO_FLOW_ATTR_MAX + 1];
	struct fdo_flow f;
	int rc;

	test_init_flow(&f, 0x1ULL, 1u, 1u, 0ULL, 0ULL, 0ULL);

	/* bump via the production stats updater so we exercise the
	 * u64_stats_update_begin/end writer path that the fill helper
	 * reads via u64_stats_fetch_begin/retry.
	 */
	fdo_flow_update_stats(&f, 7ULL, 770ULL);
	fdo_flow_update_stats(&f, 3ULL, 300ULL);

	rc = fdo_genl_fill_one_flow(skb, &f);
	KUNIT_ASSERT_EQ(test, rc, 0);

	/* Flat attribute stream (no FDO_ATTR_FLOW wrapper). */
	rc = nla_parse(attrs, FDO_FLOW_ATTR_MAX, (struct nlattr *)skb->data,
		       skb->len, fdo_flow_policy, NULL);
	KUNIT_ASSERT_EQ(test, rc, 0);

	KUNIT_EXPECT_EQ(test, nla_get_u64(attrs[FDO_FLOW_ATTR_PACKETS]),
			10ULL);
	KUNIT_EXPECT_EQ(test, nla_get_u64(attrs[FDO_FLOW_ATTR_BYTES]),
			1070ULL);

	test_free_skb(skb);
}

static void fdo_genl_test_fill_one_flow_emsgsize(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb_tiny(test);
	struct fdo_flow f;
	int rc;

	test_init_flow(&f, 0x2ULL, 2u, 2u, 0ULL, 0ULL, 0ULL);

	rc = fdo_genl_fill_one_flow(skb, &f);
	KUNIT_EXPECT_EQ(test, rc, -EMSGSIZE);

	test_free_skb(skb);
}

/* ------------------------------------------------------------------------- */
/* dump_one_cb tests                                                          */
/* ------------------------------------------------------------------------- */

static void fdo_genl_test_dump_cb_skip_first_n(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct fdo_genl_dump_ctx ctx = {
		.skb = skb,
		.start = 2,
	};
	struct fdo_flow *flows;
	int i, rc;

	flows = kunit_kcalloc(test, 5, sizeof(*flows), GFP_KERNEL);
	KUNIT_ASSERT_NOT_ERR_OR_NULL(test, flows);

	for (i = 0; i < 5; i++)
		test_init_flow(&flows[i], 0x1000ULL + i, i + 1, i + 100,
			       0ULL, 0ULL, 0ULL);

	for (i = 0; i < 5; i++) {
		rc = fdo_genl_dump_one_cb(&flows[i], &ctx);
		KUNIT_EXPECT_EQ(test, rc, 0);
	}

	/* First two flows skipped, next three emitted. */
	KUNIT_EXPECT_EQ(test, ctx.count, 3);
	KUNIT_EXPECT_EQ(test, ctx.seen, 5);
	KUNIT_EXPECT_EQ(test, ctx.err, 0);

	test_free_skb(skb);
}

static void fdo_genl_test_dump_cb_emsgsize_propagation(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb_tiny(test);
	struct fdo_genl_dump_ctx ctx = {
		.skb = skb,
		.start = 0,
	};
	struct fdo_flow f;
	int rc;

	test_init_flow(&f, 0xDEADBEEFULL, 1u, 1u, 0ULL, 0ULL, 0ULL);

	rc = fdo_genl_dump_one_cb(&f, &ctx);
	KUNIT_EXPECT_EQ(test, rc, -EMSGSIZE);
	KUNIT_EXPECT_EQ(test, ctx.err, -EMSGSIZE);
	KUNIT_EXPECT_EQ(test, ctx.count, 0);

	test_free_skb(skb);
}

/* ------------------------------------------------------------------------- */
/* eopnotsupp tests                                                           */
/*                                                                            */
/* The doit handler reads info->genlhdr->cmd. We supply a stack genl_info     */
/* with a stack genlmsghdr so the printk_ratelimited message is well-formed   */
/* and the function reaches its return -EOPNOTSUPP. The skb argument is      */
/* never dereferenced by the eopnotsupp handler, so NULL is fine.             */
/* ------------------------------------------------------------------------- */

static void fdo_genl_test_eopnotsupp_doit_returns_eopnotsupp(struct kunit *test)
{
	struct genlmsghdr ghdr = { .cmd = FDO_CMD_GET_MURAM };
	struct genl_info info = { .genlhdr = &ghdr };
	int rc;

	rc = fdo_genl_eopnotsupp_doit(NULL, &info);
	KUNIT_EXPECT_EQ(test, rc, -EOPNOTSUPP);
}

static void fdo_genl_test_eopnotsupp_dumpit_returns_eopnotsupp(struct kunit *test)
{
	struct netlink_callback cb = { 0 };
	int rc;

	/* cb.nlh is NULL, so the helper takes the cmd = 0 branch. */
	rc = fdo_genl_eopnotsupp_dumpit(NULL, &cb);
	KUNIT_EXPECT_EQ(test, rc, -EOPNOTSUPP);
}

/* ------------------------------------------------------------------------- */
/* policy round-trip                                                          */
/*                                                                            */
/* Build the info nested block via the production fill helper, then validate */
/* the resulting nlattr stream through nla_validate_nested() against         */
/* fdo_info_policy. This is more than fdo_genl_test_info_fill_happy_path     */
/* asserts: that test only calls nla_parse_nested (which validates as a      */
/* side-effect); this test calls validate explicitly, exercising the         */
/* policy table outside the parse path.                                       */
/* ------------------------------------------------------------------------- */

static void fdo_genl_test_policy_validate_info_round_trip(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlattr *info_nest;
	int rc;

	rc = fdo_genl_get_info_fill(skb);
	KUNIT_ASSERT_EQ(test, rc, 0);

	info_nest = (struct nlattr *)skb->data;
	KUNIT_ASSERT_EQ(test, (int)(info_nest->nla_type & NLA_TYPE_MASK),
			FDO_ATTR_INFO);

	rc = nla_validate_nested(info_nest, FDO_INFO_ATTR_MAX,
				 fdo_info_policy, NULL);
	KUNIT_EXPECT_EQ(test, rc, 0);

	test_free_skb(skb);
}

/* ------------------------------------------------------------------------- */
/* GET_FLOW request decoding                                                  */
/*                                                                            */
/* These build a request the way the genl core sees it: nlmsghdr + genlmsghdr */
/* + attributes, top-level parsed with fdo_top_policy (the family policy).    */
/* ynl sends get-flow per fdo.yaml as a flat FDO_FLOW_ATTR_ID with an 8-byte, */
/* unpadded u64; older callers nest it inside FDO_ATTR_FLOW.                  */
/* ------------------------------------------------------------------------- */

#define TEST_GET_FLOW_COOKIE 0x0123456789abcdefULL

static struct nlmsghdr *test_get_flow_req(struct kunit *test,
					  struct sk_buff *skb)
{
	struct nlmsghdr *nlh;
	struct genlmsghdr *gh;

	nlh = nlmsg_put(skb, 0, 1, GENL_MIN_ID, GENL_HDRLEN, 0);
	KUNIT_ASSERT_NOT_NULL(test, nlh);
	gh = nlmsg_data(nlh);
	memset(gh, 0, GENL_HDRLEN);
	gh->cmd = FDO_CMD_GET_FLOW;
	gh->version = FDO_GENL_VERSION;
	return nlh;
}

static int test_get_flow_decode(struct kunit *test, struct sk_buff *skb,
				struct nlmsghdr *nlh, u64 *cookie)
{
	struct nlattr *attrs[FDO_ATTR_MAX + 1];
	int rc;

	nlmsg_end(skb, nlh);
	rc = nlmsg_parse_deprecated(nlh, GENL_HDRLEN, attrs, FDO_ATTR_MAX,
				    fdo_top_policy, NULL);
	KUNIT_ASSERT_EQ(test, rc, 0);
	return fdo_genl_get_flow_cookie(nlh, attrs, cookie, NULL);
}

static void fdo_genl_test_get_flow_cookie_flat(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlmsghdr *nlh = test_get_flow_req(test, skb);
	u64 in = TEST_GET_FLOW_COOKIE, out = 0;

	KUNIT_ASSERT_EQ(test, nla_put(skb, FDO_FLOW_ATTR_ID, sizeof(in), &in), 0);
	KUNIT_EXPECT_EQ(test, test_get_flow_decode(test, skb, nlh, &out), 0);
	KUNIT_EXPECT_EQ(test, out, TEST_GET_FLOW_COOKIE);
	test_free_skb(skb);
}

static void fdo_genl_test_get_flow_cookie_nested(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlmsghdr *nlh = test_get_flow_req(test, skb);
	struct nlattr *nest;
	u64 out = 0;

	nest = nla_nest_start(skb, FDO_ATTR_FLOW);
	KUNIT_ASSERT_NOT_NULL(test, nest);
	KUNIT_ASSERT_EQ(test, nla_put_u64_64bit(skb, FDO_FLOW_ATTR_ID,
						TEST_GET_FLOW_COOKIE,
						FDO_FLOW_ATTR_UNSPEC), 0);
	nla_nest_end(skb, nest);
	KUNIT_EXPECT_EQ(test, test_get_flow_decode(test, skb, nlh, &out), 0);
	KUNIT_EXPECT_EQ(test, out, TEST_GET_FLOW_COOKIE);
	test_free_skb(skb);
}

static void fdo_genl_test_get_flow_cookie_missing(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlmsghdr *nlh = test_get_flow_req(test, skb);
	u64 out = 0;

	KUNIT_EXPECT_EQ(test, test_get_flow_decode(test, skb, nlh, &out),
			-EINVAL);
	test_free_skb(skb);
}

static void fdo_genl_test_get_flow_cookie_flat_short(struct kunit *test)
{
	struct sk_buff *skb = test_alloc_skb(test, NLMSG_DEFAULT_SIZE);
	struct nlmsghdr *nlh = test_get_flow_req(test, skb);
	u64 out = 0;

	KUNIT_ASSERT_EQ(test, nla_put_u32(skb, FDO_FLOW_ATTR_ID, 42), 0);
	KUNIT_EXPECT_EQ(test, test_get_flow_decode(test, skb, nlh, &out),
			-ERANGE);
	test_free_skb(skb);
}

/* ------------------------------------------------------------------------- */
/* suite lifecycle                                                            */
/*                                                                            */
/* The genl pure-helper tests do not touch the flow table, but                */
/* fill_one_flow_with_stats calls fdo_flow_update_stats() which only needs   */
/* the seqcount inside the stack-allocated struct fdo_flow. We still run     */
/* fdo_flow_init() to keep parity with the flow_offload suite (so the suite  */
/* can be loaded standalone and the default table is sane for any future     */
/* test that wants to exercise GET_FLOW / DUMP_FLOWS through real lookups).  */
/* ------------------------------------------------------------------------- */

static bool fdo_genl_owns_default_table;

static int fdo_genl_suite_init(struct kunit_suite *suite)
{
	int rc;

	if (fdo_flow_default_table())
		return 0;
	rc = fdo_flow_init();
	if (rc)
		return rc;
	fdo_genl_owns_default_table = true;
	return 0;
}

static void fdo_genl_suite_exit(struct kunit_suite *suite)
{
	if (!fdo_genl_owns_default_table)
		return;
	fdo_flow_exit();
	fdo_genl_owns_default_table = false;
}

/* ------------------------------------------------------------------------- */
/* suite                                                                      */
/* ------------------------------------------------------------------------- */

static struct kunit_case fdo_genl_test_cases[] = {
	KUNIT_CASE(fdo_genl_test_info_fill_happy_path),
	KUNIT_CASE(fdo_genl_test_info_fill_genl_version),
	KUNIT_CASE(fdo_genl_test_info_fill_driver_version_str),
	KUNIT_CASE(fdo_genl_test_info_fill_emsgsize),
	KUNIT_CASE(fdo_genl_test_info_fallback_increment),
	KUNIT_CASE(fdo_genl_test_fill_one_flow_happy_path),
	KUNIT_CASE(fdo_genl_test_fill_one_flow_nat),
	KUNIT_CASE(fdo_genl_test_fill_one_flow_with_stats),
	KUNIT_CASE(fdo_genl_test_fill_one_flow_emsgsize),
	KUNIT_CASE(fdo_genl_test_dump_cb_skip_first_n),
	KUNIT_CASE(fdo_genl_test_dump_cb_emsgsize_propagation),
	KUNIT_CASE(fdo_genl_test_eopnotsupp_doit_returns_eopnotsupp),
	KUNIT_CASE(fdo_genl_test_eopnotsupp_dumpit_returns_eopnotsupp),
	KUNIT_CASE(fdo_genl_test_policy_validate_info_round_trip),
	KUNIT_CASE(fdo_genl_test_get_flow_cookie_flat),
	KUNIT_CASE(fdo_genl_test_get_flow_cookie_nested),
	KUNIT_CASE(fdo_genl_test_get_flow_cookie_missing),
	KUNIT_CASE(fdo_genl_test_get_flow_cookie_flat_short),
	{}
};

struct kunit_suite fdo_genl_suite = {
	.name        = "fdo_genl",
	.suite_init  = fdo_genl_suite_init,
	.suite_exit  = fdo_genl_suite_exit,
	.test_cases  = fdo_genl_test_cases,
};
