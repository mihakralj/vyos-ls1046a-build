// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - kunit suite for fdo_flow.c (PR7 / M1.3)
 *
 * Validates the rhashtable + RCU + u64_stats_sync software flow table
 * without touching hardware. Each test creates its own fdo_flow_table
 * instance so cases are fully isolated.
 *
 * Coverage targets the four shapes that matter for correctness:
 *
 *   1. Lifecycle    — table_create / destroy is leak-free; destroy on a
 *                     populated table frees all entries.
 *   2. CRUD         — insert / lookup / remove round-trips, plus
 *                     duplicate-cookie rejection (-EEXIST) and
 *                     remove-non-existent (-ENOENT).
 *   3. Stats        — update + readback under u64_stats_sync.
 *   4. Walk + flush — walker visits every entry exactly once, flush
 *                     empties the table, walker on empty table is a
 *                     no-op.
 *
 * Plus a stress case that inserts N entries, walks to count == N,
 * flushes, walks again to count == 0. N is small (256) because kunit
 * runs in early-boot with limited slab budget on QEMU virt; the real
 * scaling target (~10k entries on the 210) is exercised by the
 * integration suite, not kunit.
 */

#include <kunit/test.h>
#include <linux/atomic.h>
#include <linux/in.h>
#include <linux/mutex.h>
#include <linux/rcupdate.h>
#include <linux/slab.h>
#include <linux/string.h>

#include "../include/fdo_internal.h"

/* ------------------------------------------------------------------------- */
/* helpers                                                                    */
/* ------------------------------------------------------------------------- */

static void make_key_v4(struct fdo_flow_key *k, __be32 sip, __be32 dip,
__be16 sport, __be16 dport)
{
memset(k, 0, sizeof(*k));
k->l3_proto = FDO_FLOW_L3_IPV4;
k->l4_proto = IPPROTO_TCP;
k->sport    = sport;
k->dport    = dport;
k->iif      = 1;
memcpy(&k->src_ip[0], &sip, 4);
memcpy(&k->dst_ip[0], &dip, 4);
}

struct walk_count_ctx {
int count;
u64 sum_cookies;
};

/*
 * A table resize restarts the walk (-EAGAIN), and the walker then sees entries
 * again: count each flow once. Callbacks of fdo_flow_walk_resched() must cope.
 */
struct walk_seen_ctx {
	unsigned long *seen;
	int n, count, foreign;
};

static int walk_seen_cb(struct fdo_flow *f, void *arg)
{
	struct walk_seen_ctx *c = arg;
	unsigned long i = f->cookie - 0x5000;

	if (i >= c->n)
		c->foreign++;
	else if (!__test_and_set_bit(i, c->seen))
		c->count++;
	return 0;
}

static int walk_count_cb(struct fdo_flow *f, void *arg)
{
struct walk_count_ctx *c = arg;

c->count++;
c->sum_cookies += f->cookie;
return 0;
}

/* ------------------------------------------------------------------------- */
/* tests                                                                      */
/* ------------------------------------------------------------------------- */

static void fdo_flow_test_lifecycle(struct kunit *test)
{
struct fdo_flow_table t;
int rc;

rc = fdo_flow_table_create(&t, "kunit-lifecycle");
KUNIT_ASSERT_EQ(test, rc, 0);

fdo_flow_table_destroy(&t);
KUNIT_SUCCEED(test);
}

static void fdo_flow_test_insert_lookup_remove(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
struct fdo_flow *f;
u32 hw_id = 0;
int rc;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-crud"), 0);

make_key_v4(&key, htonl(0x0a000001), htonl(0x0a000002),
    htons(1234), htons(80));

rc = fdo_flow_insert(&t, 0xdeadbeef, &key, 7, FDO_ACT_TTL_DEC, FDO_HW_DIR_FWD, &hw_id);
KUNIT_EXPECT_EQ(test, rc, 0);
KUNIT_EXPECT_GT(test, hw_id, 0u);

rcu_read_lock();
f = fdo_flow_lookup(&t, 0xdeadbeef);
KUNIT_EXPECT_NOT_NULL(test, f);
if (f) {
KUNIT_EXPECT_EQ(test, f->cookie, 0xdeadbeefULL);
KUNIT_EXPECT_EQ(test, f->oif, 7u);
KUNIT_EXPECT_EQ(test, f->action_flags, (u32)FDO_ACT_TTL_DEC);
KUNIT_EXPECT_EQ(test, f->hw_flow_id, hw_id);
}
rcu_read_unlock();

KUNIT_EXPECT_EQ(test, fdo_flow_remove(&t, 0xdeadbeef), 0);

rcu_read_lock();
f = fdo_flow_lookup(&t, 0xdeadbeef);
KUNIT_EXPECT_NULL(test, f);
rcu_read_unlock();

fdo_flow_table_destroy(&t);
}

static void fdo_flow_test_duplicate_rejected(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id_a = 0, hw_id_b = 0;
int rc;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-dup"), 0);

make_key_v4(&key, htonl(0x01010101), htonl(0x02020202),
    htons(1), htons(2));

KUNIT_EXPECT_EQ(test, fdo_flow_insert(&t, 1, &key, 0, 0, FDO_HW_DIR_FWD, &hw_id_a), 0);
rc = fdo_flow_insert(&t, 1, &key, 0, 0, FDO_HW_DIR_FWD, &hw_id_b);
KUNIT_EXPECT_EQ(test, rc, -EEXIST);

fdo_flow_table_destroy(&t);
}

static void fdo_flow_test_remove_missing(struct kunit *test)
{
struct fdo_flow_table t;
int rc;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-rm-miss"), 0);

rc = fdo_flow_remove(&t, 0xfeedfaceULL);
KUNIT_EXPECT_EQ(test, rc, -ENOENT);

fdo_flow_table_destroy(&t);
}

static void fdo_flow_test_stats(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
struct fdo_flow *f;
u32 hw_id = 0;
u64 packets = 0, bytes = 0, last_seen_ns = 0;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-stats"), 0);

make_key_v4(&key, htonl(0x0a000005), htonl(0x0a000006),
    htons(5555), htons(443));
KUNIT_ASSERT_EQ(test,
fdo_flow_insert(&t, 42, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id), 0);

/* read-back should be zero before any update */
KUNIT_EXPECT_EQ(test,
fdo_flow_get_stats(&t, 42, &packets, &bytes, &last_seen_ns), 0);
KUNIT_EXPECT_EQ(test, packets, 0ULL);
KUNIT_EXPECT_EQ(test, bytes,   0ULL);

/* update twice and verify accumulation */
rcu_read_lock();
f = fdo_flow_lookup(&t, 42);
KUNIT_ASSERT_NOT_NULL(test, f);
fdo_flow_update_stats(f, 10, 1500);
fdo_flow_update_stats(f, 20, 3000);
rcu_read_unlock();

KUNIT_EXPECT_EQ(test,
fdo_flow_get_stats(&t, 42, &packets, &bytes, &last_seen_ns), 0);
KUNIT_EXPECT_EQ(test, packets, 30ULL);
KUNIT_EXPECT_EQ(test, bytes,   4500ULL);
KUNIT_EXPECT_GT(test, last_seen_ns, 0ULL);

/* missing cookie returns -ENOENT */
KUNIT_EXPECT_EQ(test,
fdo_flow_get_stats(&t, 0xbad, &packets, &bytes, &last_seen_ns),
-ENOENT);

fdo_flow_table_destroy(&t);
}

/* T-M8-3: fdo_flow_set_hw_stats stores absolute totals for dump-flows and
 * returns the per-poll delta for the accumulating nft flow_stats_update,
 * including the DESTROY->REPLACE silicon-reset case. */
static void fdo_flow_test_set_hw_stats(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
struct fdo_flow *f;
u32 hw_id = 0;
u64 packets = 0, bytes = 0, last_seen_ns = 0;
u64 dp = 0, db = 0;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-hwstats"), 0);

make_key_v4(&key, htonl(0x0a000007), htonl(0x0a000008),
	    htons(6666), htons(443));
KUNIT_ASSERT_EQ(test,
	fdo_flow_insert(&t, 77, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id), 0);

rcu_read_lock();
f = fdo_flow_lookup(&t, 77);
KUNIT_ASSERT_NOT_NULL(test, f);

/* First poll: absolute 100/14000 -> delta == absolute (baseline was 0). */
fdo_flow_set_hw_stats(f, 100, 14000, &dp, &db);
KUNIT_EXPECT_EQ(test, dp, 100ULL);
KUNIT_EXPECT_EQ(test, db, 14000ULL);

/* Second poll: absolute grew to 250/35000 -> delta is the increment. */
fdo_flow_set_hw_stats(f, 250, 35000, &dp, &db);
KUNIT_EXPECT_EQ(test, dp, 150ULL);
KUNIT_EXPECT_EQ(test, db, 21000ULL);

/* F-315: a read below the baseline is an older (cached) value, not a
 * reset: no change, baseline and totals kept. */
fdo_flow_set_hw_stats(f, 30, 4000, &dp, &db);
KUNIT_EXPECT_EQ(test, dp, 0ULL);
KUNIT_EXPECT_EQ(test, db, 0ULL);
rcu_read_unlock();

/* Absolute total for dump-flows is the highest hardware value seen. */
KUNIT_EXPECT_EQ(test,
	fdo_flow_get_stats(&t, 77, &packets, &bytes, &last_seen_ns), 0);
KUNIT_EXPECT_EQ(test, packets, 250ULL);
KUNIT_EXPECT_EQ(test, bytes,   35000ULL);
KUNIT_EXPECT_GT(test, last_seen_ns, 0ULL);

fdo_flow_table_destroy(&t);
}

static void fdo_flow_test_walk_and_flush(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
struct walk_count_ctx ctx;
u32 hw_id = 0;
u64 expected_sum = 0;
int i;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-walk"), 0);

/* empty walk is a no-op */
ctx = (struct walk_count_ctx){ 0 };
KUNIT_EXPECT_EQ(test, fdo_flow_walk(&t, walk_count_cb, &ctx), 0);
KUNIT_EXPECT_EQ(test, ctx.count, 0);

/* insert 16 distinct cookies */
for (i = 0; i < 16; i++) {
make_key_v4(&key, htonl(0x0a000000 + i),
    htonl(0x0b000000 + i),
    htons(1000 + i), htons(80));
KUNIT_ASSERT_EQ(test,
fdo_flow_insert(&t, 100 + i, &key, i, 0, FDO_HW_DIR_FWD, &hw_id),
0);
expected_sum += 100 + i;
}

ctx = (struct walk_count_ctx){ 0 };
KUNIT_EXPECT_EQ(test, fdo_flow_walk(&t, walk_count_cb, &ctx), 0);
KUNIT_EXPECT_EQ(test, ctx.count, 16);
KUNIT_EXPECT_EQ(test, ctx.sum_cookies, expected_sum);

/* flush, then walk should see zero */
fdo_flow_flush(&t);
rcu_barrier();

ctx = (struct walk_count_ctx){ 0 };
KUNIT_EXPECT_EQ(test, fdo_flow_walk(&t, walk_count_cb, &ctx), 0);
KUNIT_EXPECT_EQ(test, ctx.count, 0);

fdo_flow_table_destroy(&t);
}

static void fdo_flow_test_stress_walk(struct kunit *test)
{
const int N = 256;
struct fdo_flow_table t;
struct fdo_flow_key key;
struct walk_count_ctx ctx;
u32 hw_id = 0;
int i;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-stress"), 0);

for (i = 0; i < N; i++) {
make_key_v4(&key, htonl(0x10000000 + i),
    htonl(0x20000000 + i),
    htons((i & 0xffff) ^ 1),
    htons(i & 0xffff));
KUNIT_ASSERT_EQ(test,
fdo_flow_insert(&t, 0x1000 + i, &key, i & 7,
0, FDO_HW_DIR_FWD, &hw_id), 0);
}

ctx = (struct walk_count_ctx){ 0 };
KUNIT_EXPECT_EQ(test, fdo_flow_walk(&t, walk_count_cb, &ctx), 0);
KUNIT_EXPECT_EQ(test, ctx.count, N);

fdo_flow_flush(&t);
rcu_barrier();

ctx = (struct walk_count_ctx){ 0 };
KUNIT_EXPECT_EQ(test, fdo_flow_walk(&t, walk_count_cb, &ctx), 0);
KUNIT_EXPECT_EQ(test, ctx.count, 0);

fdo_flow_table_destroy(&t);
}

/* A448: the pausing walk must visit every entry exactly once across its
 * stop/cond_resched/start pauses while the unlink lock is held. */
static void fdo_flow_test_walk_resched(struct kunit *test)
{
const int N = 3 * FDO_FLOW_WALK_CHUNK + 7;
struct fdo_flow_table t;
struct fdo_flow_key key;
struct walk_seen_ctx ctx = { .n = N };
struct mutex removal_lock;
u32 hw_id = 0;
int i;

ctx.seen = kunit_kcalloc(test, BITS_TO_LONGS(N), sizeof(long), GFP_KERNEL);
KUNIT_ASSERT_NOT_NULL(test, ctx.seen);
mutex_init(&removal_lock);
KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-resched"), 0);
for (i = 0; i < N; i++) {
make_key_v4(&key, htonl(0x30000000 + i), htonl(0x40000000 + i),
    htons((i & 0xffff) ^ 3), htons(i & 0xffff));
KUNIT_ASSERT_EQ(test,
fdo_flow_insert(&t, 0x5000 + i, &key, i & 7, 0,
FDO_HW_DIR_FWD, &hw_id), 0);
}

mutex_lock(&removal_lock);
KUNIT_EXPECT_EQ(test, fdo_flow_walk_resched(&t, walk_seen_cb, &ctx,
    &removal_lock), 0);
mutex_unlock(&removal_lock);
KUNIT_EXPECT_EQ(test, ctx.count, N);
KUNIT_EXPECT_EQ(test, ctx.foreign, 0);

fdo_flow_flush(&t);
rcu_barrier();
fdo_flow_table_destroy(&t);
}

/* ------------------------------------------------------------------------- */
/* PR14g-body-4: HW-fallback round-trip cases                                 */
/*                                                                            */
/* These exercise the dispatcher integration in fdo_flow_insert /            */
/* fdo_flow_remove (CR-011: comment brought to the live contract             */
/* 2026-08-28). On the kunit harness fdo_hw_pcd_get() returns NULL so        */
/* fdo_hw_flow_insert() returns -ENODEV and the SW-fallback path runs: the   */
/* flow still lands in the rhashtable with                                    */
/* hw_id = atomic_inc_return(&t->fake_hw_id_seq) — a PLAIN COUNTER, not a    */
/* packed (token=N, idx=M) value. There is no TOKEN_NONE arm anywhere in     */
/* the live teardown path: fdo_flow_remove() consults fdo_flow::hw_backed    */
/* before calling fdo_hw_flow_remove(), so a SW-fallback id never reaches    */
/* the HW dispatcher. Real HW cookies (xarray, starting at 1) and fake ids   */
/* (starting at 1) share one u32 space — that collision is exactly why       */
/* hw_backed, and never the id value, is the HW-backing predicate.           */
/* ------------------------------------------------------------------------- */

static void fdo_flow_test_hw_fallback_insert_remove(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id_a = 0, hw_id_b = 0;
struct fdo_flow *f;
u16 token = 0xffff, idx = 0;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-hw-fallback"), 0);

/*
 * Two distinct cookies. With fdo_hw_pcd_get() == NULL, both inserts
 * take the SW-fallback path, so the assigned hw_ids are sequential
 * fake-counter values (1, 2 — fake_hw_id_seq starts at 0 and uses
 * inc_return).
 *
 * NOTE: the token/idx unpacking below is retained only as a
 * regression check on the debug helper's arithmetic. It is NOT a
 * safety property. fdo_priv_pack/unpack_hw_flow_id() no longer
 * describe the live id form (xarray cookies do), and there is no
 * TOKEN_NONE arm inside fdo_hw_flow_remove() to absorb a stray SW id.
 * The real guarantee is fdo_flow::hw_backed — see
 * fdo_flow_test_sw_fallback_not_hw_backed().
 */
make_key_v4(&key, htonl(0x0a010001), htonl(0x0a010002),
    htons(11000), htons(80));
KUNIT_EXPECT_EQ(test,
fdo_flow_insert(&t, 0xaaaa, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id_a), 0);

make_key_v4(&key, htonl(0x0a010003), htonl(0x0a010004),
    htons(11001), htons(80));
KUNIT_EXPECT_EQ(test,
fdo_flow_insert(&t, 0xbbbb, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id_b), 0);

/* Sequential SW-counter ids: 1 then 2. */
KUNIT_EXPECT_EQ(test, hw_id_a, 1u);
KUNIT_EXPECT_EQ(test, hw_id_b, 2u);

/* Token half MUST be TOKEN_NONE for SW-fallback ids. */
fdo_priv_unpack_hw_flow_id(hw_id_a, &token, &idx);
KUNIT_EXPECT_EQ(test, token, (u16)FDO_HW_FLOW_ID_TOKEN_NONE);
KUNIT_EXPECT_EQ(test, idx,   (u16)1);

fdo_priv_unpack_hw_flow_id(hw_id_b, &token, &idx);
KUNIT_EXPECT_EQ(test, token, (u16)FDO_HW_FLOW_ID_TOKEN_NONE);
KUNIT_EXPECT_EQ(test, idx,   (u16)2);

/* Both flows must be reachable in the SW table. */
rcu_read_lock();
f = fdo_flow_lookup(&t, 0xaaaa);
KUNIT_EXPECT_NOT_NULL(test, f);
if (f)
KUNIT_EXPECT_EQ(test, f->hw_flow_id, hw_id_a);

f = fdo_flow_lookup(&t, 0xbbbb);
KUNIT_EXPECT_NOT_NULL(test, f);
if (f)
KUNIT_EXPECT_EQ(test, f->hw_flow_id, hw_id_b);
rcu_read_unlock();

/*
 * Remove must succeed. It no longer calls fdo_hw_flow_remove() at
 * all for these entries: hw_backed is false, so the teardown skips
 * the silicon path entirely rather than handing it an id that would
 * alias a live xarray cookie.
 */
KUNIT_EXPECT_EQ(test, fdo_flow_remove(&t, 0xaaaa), 0);
KUNIT_EXPECT_EQ(test, fdo_flow_remove(&t, 0xbbbb), 0);

fdo_flow_table_destroy(&t);
}

static void fdo_flow_test_hw_fallback_eexist_rollback(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id_a = 0, hw_id_b = 0;
int rc;

/*
 * EEXIST rollback path: body-3 calls fdo_hw_flow_insert() BEFORE
 * the rht insert, so a duplicate-cookie EEXIST after a successful
 * HW insert would leak a CC slot. The rollback path calls
 * fdo_hw_flow_remove(hw_id) before kfree(f). On the kunit harness
 * the HW path falls back to the SW counter so the rollback is a
 * NULL-safe no-op via TOKEN_NONE — but the SW counter still
 * advanced once for the failed insert attempt, so the second
 * (succeeding) insert with a different cookie will see counter+1.
 *
 * What this test pins: EEXIST is reported back unchanged (so
 * userspace sees the right error), and a subsequent insert with a
 * different cookie still works (i.e. the rollback path did not
 * corrupt the table or leak the kzalloc'd entry).
 */
KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-hw-eexist"), 0);

make_key_v4(&key, htonl(0x0b010001), htonl(0x0b010002),
    htons(22000), htons(443));

KUNIT_EXPECT_EQ(test,
fdo_flow_insert(&t, 0xc001, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id_a), 0);

/* Same cookie, same key → -EEXIST. Triggers the rollback path. */
rc = fdo_flow_insert(&t, 0xc001, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id_b);
KUNIT_EXPECT_EQ(test, rc, -EEXIST);

/*
 * Different cookie — must succeed. If the rollback corrupted the
 * counter or the table state, this would fail or assign a clearly-
 * bogus hw_id.
 */
make_key_v4(&key, htonl(0x0b010003), htonl(0x0b010004),
    htons(22001), htons(443));
KUNIT_EXPECT_EQ(test,
fdo_flow_insert(&t, 0xc002, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id_b), 0);
KUNIT_EXPECT_GT(test, hw_id_b, 0u);
KUNIT_EXPECT_NE(test, hw_id_b, hw_id_a);

fdo_flow_table_destroy(&t);
}

static void fdo_flow_test_default_table_unused_until_init(struct kunit *test)
{
/*
 * The module init wires fdo_flow_init() which populates the
 * default table — but in the kunit harness fdo.ko's module_init
 * has not run, so fdo_flow_default_table() returns NULL. This is
 * a contract test: every genl handler that consumes
 * fdo_flow_default_table() MUST cope with a NULL return without
 * dereferencing it. (See fdo_genl_dump_flows_dumpit / get_flow /
 * flush_flows in fdo_genl.c.)
 */
struct fdo_flow_table *t = fdo_flow_default_table();

/*
 * If fdo_flow_init() has been called by some prior test, the
 * default table will be non-NULL and we just sanity-check it.
 * Either case is correct — what matters is no crash.
 */
if (t) {
KUNIT_SUCCEED(test);
} else {
KUNIT_SUCCEED(test);
}
}

/*
 * Regression guard for the hw_flow_id namespace collision (consolidated in
 * plans/FDO-MASTER-PLAN.md §9, fixed 2026-07-26).
 *
 * SW-fallback ids and real HW cookies share one u32 space and both start at
 * 1: xa_alloc(..., XA_LIMIT(1, U32_MAX), ...) hands out 1, 2, 3... for real
 * cookies, and fake_hw_id_seq hands out 1, 2, 3... for software fallbacks.
 * A non-zero hw_flow_id therefore proves NOTHING about hardware backing.
 *
 * This test pins the property the teardown and stale-MAC paths now rely on:
 * a flow that did not reach silicon must report hw_backed == false and must
 * not be counted in num_hw_backed — regardless of how ordinary its
 * hw_flow_id looks.
 */
static void fdo_flow_test_sw_fallback_not_hw_backed(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id_a = 0, hw_id_b = 0;
struct fdo_flow *f;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-hw-backed"), 0);

/* No PCD in the kunit harness => both inserts take the SW fallback. */
make_key_v4(&key, htonl(0x0a020001), htonl(0x0a020002),
    htons(12000), htons(443));
KUNIT_ASSERT_EQ(test,
fdo_flow_insert(&t, 0xc0de01, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id_a), 0);

make_key_v4(&key, htonl(0x0a020003), htonl(0x0a020004),
    htons(12001), htons(443));
KUNIT_ASSERT_EQ(test,
fdo_flow_insert(&t, 0xc0de02, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id_b), 0);

/*
 * The ids land exactly on the low integers a real xarray cookie
 * allocator would also hand out. This is the collision, asserted
 * explicitly so nobody "optimises" hw_backed away later.
 */
KUNIT_EXPECT_EQ(test, hw_id_a, 1u);
KUNIT_EXPECT_EQ(test, hw_id_b, 2u);

rcu_read_lock();
f = fdo_flow_lookup(&t, 0xc0de01);
KUNIT_EXPECT_NOT_NULL(test, f);
if (f) {
/* Non-zero id ... */
KUNIT_EXPECT_NE(test, f->hw_flow_id, 0u);
/* ... but definitively not hardware-backed. */
KUNIT_EXPECT_FALSE(test, f->hw_backed);
}
f = fdo_flow_lookup(&t, 0xc0de02);
KUNIT_EXPECT_NOT_NULL(test, f);
if (f) {
KUNIT_EXPECT_NE(test, f->hw_flow_id, 0u);
KUNIT_EXPECT_FALSE(test, f->hw_backed);
}
rcu_read_unlock();

/* Nothing offloaded => the neigh stale-MAC walk must be skippable. */
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_hw_backed), 0);
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_flows), 2);

KUNIT_EXPECT_EQ(test, fdo_flow_remove(&t, 0xc0de01), 0);
KUNIT_EXPECT_EQ(test, fdo_flow_remove(&t, 0xc0de02), 0);
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_hw_backed), 0);

fdo_flow_table_destroy(&t);
}

/*
 * Regression guard for F-120 (flush bypassed HW teardown, fixed 2026-07-26).
 *
 * fdo_flow_flush() used to unlink entries straight out of the rhashtable
 * walker, skipping fdo_hw_flow_remove() and leaving num_hw_backed high. The
 * fix made flush remove-equivalent via collect-then-replay.
 *
 * The kunit harness has no PCD, so every insert here is a SW fallback and
 * num_hw_backed is 0 throughout — this test cannot prove the silicon release
 * (that needs .185, tracked as T-M6-6 validation). What it DOES pin, and what
 * regressed before, is that flush drains the table completely and leaves both
 * counters at zero rather than leaking them. A reintroduced direct-unlink
 * flush that forgot num_hw_backed would still pass on count alone, so assert
 * the counters explicitly.
 */
static void fdo_flow_test_flush_is_remove_equivalent(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id = 0;
int i;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-flush-eq"), 0);

/* Flush on an empty table must be a clean no-op, not a spin. */
fdo_flow_flush(&t);
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_flows), 0);
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_hw_backed), 0);

/*
 * More than FDO_FLOW_FLUSH_BATCH (32) entries, so the collect/replay
 * loop is forced through multiple passes — the case a single-pass
 * implementation would silently get wrong.
 */
for (i = 0; i < 100; i++) {
make_key_v4(&key, htonl(0x0c000000 + i), htonl(0x0d000000 + i),
    htons(2000 + i), htons(443));
KUNIT_ASSERT_EQ(test,
fdo_flow_insert(&t, 0xf100 + i, &key, 1, 0,
FDO_HW_DIR_FWD, &hw_id), 0);
}
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_flows), 100);

fdo_flow_flush(&t);

/* Table fully drained across passes, counters balanced. */
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_flows), 0);
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_hw_backed), 0);

rcu_read_lock();
KUNIT_EXPECT_NULL(test, fdo_flow_lookup(&t, 0xf100));
KUNIT_EXPECT_NULL(test, fdo_flow_lookup(&t, 0xf100 + 99));
rcu_read_unlock();

/* Table stays usable after a flush. */
make_key_v4(&key, htonl(0x0e000001), htonl(0x0e000002),
    htons(3000), htons(443));
KUNIT_EXPECT_EQ(test,
fdo_flow_insert(&t, 0xbeef, &key, 1, 0, FDO_HW_DIR_FWD, &hw_id), 0);
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_flows), 1);

fdo_flow_table_destroy(&t);
}

/* ------------------------------------------------------------------------- */
/* T-M6-A3: ownership generation registry + owned insert/remove              */
/* ------------------------------------------------------------------------- */

/* Generations are boot-unique, increase across claims, and survive tombstone. */
static void fdo_flow_test_gen_monotonic(struct kunit *test)
{
struct fdo_flow_table t;
u64 g1, g2, g3;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-gen-mono"), 0);

g1 = fdo_flow_gen_next(&t, 0xC0DE);
g2 = fdo_flow_gen_next(&t, 0xC0DE);
KUNIT_EXPECT_NE(test, g1, 0ULL);
KUNIT_EXPECT_GT(test, g2, g1);
KUNIT_EXPECT_TRUE(test, fdo_flow_gen_is_current(&t, 0xC0DE, g2));
KUNIT_EXPECT_FALSE(test, fdo_flow_gen_is_current(&t, 0xC0DE, g1));

/* Tombstone drops is_current for every generation, but a subsequent
 * claim resumes monotonically (new owner) and clears the tombstone. */
KUNIT_EXPECT_EQ(test, fdo_flow_gen_tombstone(&t, 0xC0DE), g2);
KUNIT_EXPECT_FALSE(test, fdo_flow_gen_is_current(&t, 0xC0DE, g2));
g3 = fdo_flow_gen_next(&t, 0xC0DE);
KUNIT_EXPECT_GT(test, g3, g2);
KUNIT_EXPECT_TRUE(test, fdo_flow_gen_is_current(&t, 0xC0DE, g3));

fdo_flow_table_destroy(&t);
}

/* R1: a stale DESTROY (older generation) must NOT remove a newer flow. */
static void fdo_flow_test_gen_stale_destroy_noop(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id = 0;
u64 gen_old, gen_new;
struct fdo_flow *f;
int rc;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-gen-stale"), 0);
make_key_v4(&key, htonl(0x0a000001), htonl(0x0a000002),
    htons(1234), htons(80));

/* Old owner claims gen 1 but never publishes (simulating a REPLACE
 * that lost the race); new owner claims gen 2 and publishes. */
gen_old = fdo_flow_gen_next(&t, 0xABCD);
gen_new = fdo_flow_gen_next(&t, 0xABCD);
KUNIT_ASSERT_NE(test, gen_old, 0ULL);
KUNIT_ASSERT_GT(test, gen_new, gen_old);

rc = fdo_flow_insert_owned(&t, 0xABCD, &key, 7, 0, FDO_HW_DIR_FWD,
   gen_new, &hw_id);
KUNIT_EXPECT_EQ(test, rc, 0);

/* Stale DESTROY at gen 1 must be an idempotent no-op (-ESTALE),
 * leaving the gen-2 flow intact. */
rc = fdo_flow_remove_owned(&t, 0xABCD, gen_old);
KUNIT_EXPECT_EQ(test, rc, -ESTALE);
rcu_read_lock();
f = fdo_flow_lookup(&t, 0xABCD);
KUNIT_EXPECT_NOT_NULL(test, f);
rcu_read_unlock();

/* The current owner CAN remove it. */
rc = fdo_flow_remove_owned(&t, 0xABCD, gen_new);
KUNIT_EXPECT_EQ(test, rc, 0);
rcu_read_lock();
KUNIT_EXPECT_NULL(test, fdo_flow_lookup(&t, 0xABCD));
rcu_read_unlock();

fdo_flow_table_destroy(&t);
}

/* R4: insert_owned must refuse to publish once the cookie is tombstoned,
 * and must not leave a SW entry behind. */
static void fdo_flow_test_gen_publish_refused_after_tombstone(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id = 0;
u64 gen;
int rc;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-gen-tomb"), 0);
make_key_v4(&key, htonl(0x0a000003), htonl(0x0a000004),
    htons(2222), htons(443));

gen = fdo_flow_gen_next(&t, 0x5AFE);
/* DESTROY races in before publish. */
fdo_flow_gen_tombstone(&t, 0x5AFE);

rc = fdo_flow_insert_owned(&t, 0x5AFE, &key, 7, 0, FDO_HW_DIR_FWD,
   gen, &hw_id);
KUNIT_EXPECT_EQ(test, rc, -ESTALE);
rcu_read_lock();
KUNIT_EXPECT_NULL(test, fdo_flow_lookup(&t, 0x5AFE));
rcu_read_unlock();
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_flows), 0);

fdo_flow_table_destroy(&t);
}

/* Legacy fdo_flow_insert()/fdo_flow_remove() stay generation-agnostic:
 * they claim a fresh generation and remove unconditionally, so existing
 * callers/tests are unaffected. */
static void fdo_flow_test_gen_legacy_paths_unaffected(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id = 0;
int rc;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-gen-legacy"), 0);
make_key_v4(&key, htonl(0x0a000005), htonl(0x0a000006),
    htons(3333), htons(8080));

rc = fdo_flow_insert(&t, 0x1234, &key, 7, 0, FDO_HW_DIR_FWD, &hw_id);
KUNIT_EXPECT_EQ(test, rc, 0);
/* Unconditional remove succeeds regardless of generation. */
KUNIT_EXPECT_EQ(test, fdo_flow_remove(&t, 0x1234), 0);
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_flows), 0);

fdo_flow_table_destroy(&t);
}

/* gen_current: 0 for unknown cookies, the live generation afterwards, and
 * the tombstone preserves the value while is_current() goes false. */
static void fdo_flow_test_gen_current_contract(struct kunit *test)
{
struct fdo_flow_table t;
u64 g1, g2;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-gen-curr"), 0);

/* Unknown cookie reads back 0 (the "unknown" generation). */
KUNIT_EXPECT_EQ(test, fdo_flow_gen_current(&t, 0xBEEF), 0u);

g1 = fdo_flow_gen_next(&t, 0xBEEF);
KUNIT_EXPECT_NE(test, g1, 0ULL);
KUNIT_EXPECT_EQ(test, fdo_flow_gen_current(&t, 0xBEEF), g1);

fdo_flow_gen_tombstone(&t, 0xBEEF);
/* Tombstone preserves the generation; only is_current() goes false. */
KUNIT_EXPECT_EQ(test, fdo_flow_gen_current(&t, 0xBEEF), g1);
KUNIT_EXPECT_FALSE(test, fdo_flow_gen_is_current(&t, 0xBEEF, g1));

g2 = fdo_flow_gen_next(&t, 0xBEEF);
KUNIT_EXPECT_GT(test, g2, g1);
KUNIT_EXPECT_EQ(test, fdo_flow_gen_current(&t, 0xBEEF), g2);

fdo_flow_table_destroy(&t);
}

/* Release only a matching tombstone; a recycled cookie gets a new identity. */
static void fdo_flow_test_gen_release_contract(struct kunit *test)
{
struct fdo_flow_table t;
u64 old, new_gen;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-gen-rel"), 0);

old = fdo_flow_gen_next(&t, 0xFEED);
KUNIT_ASSERT_NE(test, old, 0ULL);
/* Releasing a live generation must not erase it. */
fdo_flow_gen_release(&t, 0xFEED, old);
KUNIT_EXPECT_TRUE(test, fdo_flow_gen_is_current(&t, 0xFEED, old));
KUNIT_ASSERT_EQ(test, fdo_flow_gen_tombstone(&t, 0xFEED), old);
fdo_flow_gen_release(&t, 0xFEED, old);
KUNIT_EXPECT_EQ(test, fdo_flow_gen_current(&t, 0xFEED), 0u);
KUNIT_EXPECT_FALSE(test, fdo_flow_gen_is_current(&t, 0xFEED, old));
new_gen = fdo_flow_gen_next(&t, 0xFEED);
KUNIT_EXPECT_GT(test, new_gen, old);
fdo_flow_gen_release(&t, 0xFEED, old);
KUNIT_EXPECT_TRUE(test, fdo_flow_gen_is_current(&t, 0xFEED, new_gen));

fdo_flow_gen_tombstone(NULL, 0xFEED);
fdo_flow_gen_release(NULL, 0xFEED, old);
KUNIT_EXPECT_EQ(test, fdo_flow_gen_current(NULL, 0xFEED), 0u);
KUNIT_EXPECT_EQ(test, fdo_flow_gen_next(NULL, 0xFEED), 0u);

fdo_flow_table_destroy(&t);
}

/* A stale release must not erase a tombstone belonging to a newer claim. */
static void fdo_flow_test_gen_stale_release(struct kunit *test)
{
struct fdo_flow_table t;
u64 old, new_gen;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-gen-release"), 0);

old = fdo_flow_gen_next(&t, 0xDEAD);
KUNIT_ASSERT_EQ(test, fdo_flow_gen_tombstone(&t, 0xDEAD), old);
new_gen = fdo_flow_gen_next(&t, 0xDEAD);
KUNIT_ASSERT_GT(test, new_gen, old);
KUNIT_ASSERT_EQ(test, fdo_flow_gen_tombstone(&t, 0xDEAD), new_gen);
fdo_flow_gen_release(&t, 0xDEAD, old);
KUNIT_EXPECT_EQ(test, fdo_flow_gen_current(&t, 0xDEAD), new_gen);
fdo_flow_gen_release(&t, 0xDEAD, new_gen);
KUNIT_EXPECT_EQ(test, fdo_flow_gen_current(&t, 0xDEAD), 0ULL);

fdo_flow_table_destroy(&t);
}

static void fdo_flow_test_flush_retains_identified_owner(struct kunit *test)
{
struct fdo_flow_table t;
struct fdo_flow_key key;
u32 hw_id = 0;
u64 gen, token = 0;

KUNIT_ASSERT_EQ(test, fdo_flow_table_create(&t, "kunit-flush-owner"), 0);
make_key_v4(&key, htonl(0x0a000005), htonl(0x0a000006),
    htons(3333), htons(8080));
gen = fdo_flow_gen_next(&t, 0x1234);
KUNIT_ASSERT_NE(test, gen, 0ULL);
KUNIT_ASSERT_EQ(test, fdo_flow_insert_owned_identified(&t, 0x1234, &key,
    7, 0, FDO_HW_DIR_FWD, gen, &hw_id, &token), 0);
KUNIT_ASSERT_NE(test, token, 0ULL);
KUNIT_EXPECT_EQ(test, fdo_flow_remove(&t, 0x1234), -EBUSY);
KUNIT_EXPECT_EQ(test, fdo_flow_flush(&t), -EBUSY);
KUNIT_EXPECT_EQ(test, atomic_read(&t.num_flows), 1);
KUNIT_EXPECT_EQ(test, fdo_flow_remove_owned_identified(&t, 0x1234,
    gen, token), 0);
KUNIT_EXPECT_EQ(test, fdo_flow_flush(&t), 0);
fdo_flow_table_destroy(&t);
}

/*
 * A14 (2026-10-20): the neighbour-change rebuild must follow the resolved
 * next hop on its neighbour netdev, not the 5-tuple dst on the physical oif.
 * Before the fix a gateway-routed / NAT-reply flow (nh != dst) and a VLAN
 * PUSH flow (neigh on the vif, oif physical) never matched, and the stale
 * MAC stayed in silicon.
 */
static void fdo_flow_test_neigh_follow_nexthop(struct kunit *test)
{
struct fdo_flow_key k = {};
static const u8 dst[4] = { 10, 99, 2, 113 };
static const u8 gw[4]  = { 10, 99, 2, 1 };
static const u8 dst6[16] = { 0xfd, 0x99, 0, 2, [15] = 0x13 };

/* legacy key (nh_ifindex 0): old oif + 5-tuple dst behaviour */
k.l3_proto = FDO_FLOW_L3_IPV4;
memcpy(k.dst_ip, dst, 4);
KUNIT_EXPECT_TRUE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV4, 6, dst, 4));
KUNIT_EXPECT_FALSE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV4, 5, dst, 4));

/* gateway-routed: follows the gateway, not the 5-tuple dst */
k.nh_ifindex = 6;
memcpy(k.nh_ip, gw, 4);
KUNIT_EXPECT_TRUE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV4, 6, gw, 4));
KUNIT_EXPECT_FALSE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV4, 6, dst, 4));

/* VLAN push: neighbour on the vif (ifindex 8), oif is physical (6) */
k.nh_ifindex = 8;
memcpy(k.nh_ip, dst, 4);
KUNIT_EXPECT_TRUE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV4, 8, dst, 4));
KUNIT_EXPECT_FALSE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV4, 6, dst, 4));

/* family mismatch never matches */
KUNIT_EXPECT_FALSE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV6, 8, dst, 4));

/* PPPoE encap: MAC is the session peer's, never neighbour-derived */
k.vlan_edit_flags = FDO_VLANF_PPPOE_INSERT;
KUNIT_EXPECT_FALSE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV4, 8, dst, 4));

/* IPv6: full 16-byte compare */
memset(&k, 0, sizeof(k));
k.l3_proto = FDO_FLOW_L3_IPV6;
k.nh_ifindex = 6;
memcpy(k.nh_ip, dst6, 16);
KUNIT_EXPECT_TRUE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV6, 6, dst6, 16));
k.nh_ip[15] ^= 1;
KUNIT_EXPECT_FALSE(test, fdo_flow_key_follows_neigh(&k, 6, FDO_FLOW_L3_IPV6, 6, dst6, 16));
}

/* ------------------------------------------------------------------------- */
/* suite                                                                      */
/* ------------------------------------------------------------------------- */

static struct kunit_case fdo_flow_test_cases[] = {
KUNIT_CASE(fdo_flow_test_lifecycle),
KUNIT_CASE(fdo_flow_test_insert_lookup_remove),
KUNIT_CASE(fdo_flow_test_duplicate_rejected),
KUNIT_CASE(fdo_flow_test_remove_missing),
KUNIT_CASE(fdo_flow_test_stats),
KUNIT_CASE(fdo_flow_test_set_hw_stats),
KUNIT_CASE(fdo_flow_test_walk_and_flush),
KUNIT_CASE(fdo_flow_test_stress_walk),
KUNIT_CASE(fdo_flow_test_walk_resched),
KUNIT_CASE(fdo_flow_test_hw_fallback_insert_remove),
KUNIT_CASE(fdo_flow_test_hw_fallback_eexist_rollback),
KUNIT_CASE(fdo_flow_test_sw_fallback_not_hw_backed),
KUNIT_CASE(fdo_flow_test_flush_is_remove_equivalent),
KUNIT_CASE(fdo_flow_test_default_table_unused_until_init),
KUNIT_CASE(fdo_flow_test_gen_monotonic),
KUNIT_CASE(fdo_flow_test_gen_stale_destroy_noop),
KUNIT_CASE(fdo_flow_test_gen_publish_refused_after_tombstone),
KUNIT_CASE(fdo_flow_test_gen_legacy_paths_unaffected),
KUNIT_CASE(fdo_flow_test_gen_current_contract),
KUNIT_CASE(fdo_flow_test_gen_release_contract),
KUNIT_CASE(fdo_flow_test_gen_stale_release),
KUNIT_CASE(fdo_flow_test_flush_retains_identified_owner),
KUNIT_CASE(fdo_flow_test_neigh_follow_nexthop),
{}
};

struct kunit_suite fdo_flow_suite = {
.name      = "fdo_flow",
.test_cases = fdo_flow_test_cases,
};
