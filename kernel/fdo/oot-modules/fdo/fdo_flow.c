// SPDX-License-Identifier: GPL-2.0
/*
 * ASK2 - software flow table (PR7 / M1.3)
 *
 * Lock-free RCU lookup, single-writer-style insert/remove backed by
 * the linux/rhashtable internal locks. Per-flow stats live in a
 * u64_stats_sync seqcount so 32-bit readers cannot tear a 64-bit
 * counter mid-update.
 *
 * No hardware in this PR: hw_flow_id is faked from an atomic counter
 * incremented on every successful insert. PR14 (M2.5) replaces the
 * fake with the value the 210 microcode hands back from the FMan PCD
 * keygen/CC tree (CC bucket index post-add). v1.3 Path A bypasses
 * the §12 host-command wire format entirely: fdo_hw_flow_insert_v4_tcp
 * calls fman_pcd_cc_node_add_key() directly. This PR only owns the
 * software bookkeeping that sits between flow_block_cb (PR8) and the
 * fdo_hw_flow_insert() hardware entry point.
 *
 * Concurrency model:
 *
 *   - Lookup is RCU-only. Caller MUST be in an rcu_read_lock()
 *     section. No allocation, no sleeping.
 *
 *   - Insert/remove use the rhashtable's per-bucket locks. Safe to
 *     call concurrently. Removal frees the entry via call_rcu() so
 *     a concurrent reader holding the pointer through a grace period
 *     stays valid.
 *
 *   - Walks (DUMP_FLOWS) hold the rht walker. The callback runs
 *     under spinlock; it must be allocation-light. The genl dumpit
 *     handler (PR8 onward) builds its reply skb in the doit path
 *     based on a snapshot the callback fills.
 *
 *   - Stats reads use u64_stats_fetch_begin / retry. Stats writes
 *     wrap the field updates in u64_stats_update_begin / end.
 *     ksoftirqd-context updates from the 1Hz poller (PR15h) and
 *     userspace reads via genl coexist safely.
 *
 * The cookie used as the rhashtable key is a u64 chosen by the
 * caller. For nf_flow_table integration (PR8) the cookie is the
 * `unsigned long` priv pointer the netfilter core hands us. For the
 * PR7 kunit harness it's an arbitrary u64 the test picks. There is
 * no semantic meaning beyond uniqueness.
 */

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/slab.h>
#include <linux/atomic.h>
#include <linux/rhashtable.h>
#include <linux/rcupdate.h>
#include <linux/u64_stats_sync.h>
#include <linux/ktime.h>
#include <linux/errno.h>
#include <linux/in.h>
#include <linux/jhash.h>
#include <linux/random.h>
#include <linux/fsl/fman_pcd.h>

#include "include/fdo_internal.h"

/* -------------------------------------------------------------------------
 * rhashtable parameters
 *
 * Key: 8-byte cookie at offset offsetof(struct fdo_flow, cookie).
 * Hash function: jhash2 over the cookie.
 *
 * automatic_shrinking lets the table shrink under sustained removal
 * pressure (matters when nft flushes a large flow set).
 *
 * head_offset positions rhash_head where the hashtable expects it
 * inside struct fdo_flow.
 * ------------------------------------------------------------------------- */

static const struct rhashtable_params fdo_flow_rht_params = {
.head_offset    = offsetof(struct fdo_flow, node),
.key_offset     = offsetof(struct fdo_flow, cookie),
.key_len        = sizeof(u64),
.automatic_shrinking = true,
.min_size       = 16,
};

/* -------------------------------------------------------------------------
 * Module-global default table.
 *
 * PR7 has no per-fman concept yet. M2 will replace this with a per-fman
 * struct allocated when the dpaa platform driver probes. The accessor
 * fdo_flow_default_table() lets PR8's flow_block_cb find the table
 * without depending on the eventual layering.
 * ------------------------------------------------------------------------- */

static struct fdo_flow_table fdo_flow_global;
static bool fdo_flow_global_initialised;

struct fdo_flow_table *fdo_flow_default_table(void)
{
return fdo_flow_global_initialised ? &fdo_flow_global : NULL;
}
EXPORT_SYMBOL_GPL(fdo_flow_default_table);

/* -------------------------------------------------------------------------
 * Table lifecycle
 * ------------------------------------------------------------------------- */

int fdo_flow_table_create(struct fdo_flow_table *t, const char *tag)
{
int rc;

if (!t)
return -EINVAL;

memset(t, 0, sizeof(*t));
atomic_set(&t->fake_hw_id_seq, 0);
atomic_set(&t->num_flows, 0);
atomic_set(&t->num_hw_backed, 0);
t->tag = tag ? tag : "default";
xa_init(&t->gen_by_cookie);
xa_init(&t->by_token);

rc = rhashtable_init(&t->rht, &fdo_flow_rht_params);
if (rc) {
fdo_pr_err("flow: rhashtable_init('%s') failed: %d\n",
   t->tag, rc);
xa_destroy(&t->gen_by_cookie);
xa_destroy(&t->by_token);
return rc;
}

fdo_pr_dbg("flow: table '%s' created\n", t->tag);
return 0;
}
EXPORT_SYMBOL_GPL(fdo_flow_table_create);

/* -------------------------------------------------------------------------
 * T-M6-A3: per-cookie ownership generation registry.
 *
 * Value-encoded xarray: entry = xa_mk_value((gen << 1) | state).
 * Generations use the built-in FMan's boot-lifetime sequence so erasing a
 * tombstone cannot recycle an identity while an older worker is still live.
 * ------------------------------------------------------------------------- */

#define FDO_GEN_STATE_BITS 1
#define FDO_GEN_STATE_MASK ((1UL << FDO_GEN_STATE_BITS) - 1)

static unsigned long fdo_gen_encode(u64 gen, u8 state)
{
	return ((unsigned long)gen << FDO_GEN_STATE_BITS) |
	       (state & FDO_GEN_STATE_MASK);
}

static u64 fdo_gen_decode_gen(unsigned long v)
{
	return (u64)(v >> FDO_GEN_STATE_BITS);
}

static u8 fdo_gen_decode_state(unsigned long v)
{
	return (u8)(v & FDO_GEN_STATE_MASK);
}

u64 fdo_flow_gen_next(struct fdo_flow_table *t, u64 cookie)
{
	unsigned long flags;
	u64 gen;
	int rc;

	if (!t)
		return 0;

	xa_lock_irqsave(&t->gen_by_cookie, flags);
	gen = fman_pcd_fe_alloc_token();
	/* XArray reserves one tag bit, and the encoded state needs another. */
	if (!gen || gen > (ULONG_MAX >> 2)) {
		xa_unlock_irqrestore(&t->gen_by_cookie, flags);
		fdo_pr_warn("flow: generation sequence exhausted\n");
		return 0;
	}
	/* GFP_ATOMIC: we hold xa_lock. On failure return 0 so the caller
	 * fails the REPLACE to software rather than publishing unguarded. */
	rc = xa_err(__xa_store(&t->gen_by_cookie, (unsigned long)cookie,
			       xa_mk_value(fdo_gen_encode(gen, FDO_GEN_LIVE)),
			       GFP_ATOMIC));
	xa_unlock_irqrestore(&t->gen_by_cookie, flags);
	if (rc) {
		fdo_pr_warn("flow: gen registry store failed for cookie=0x%llx rc=%d\n",
			    cookie, rc);
		return 0;
	}
	return gen;
}
EXPORT_SYMBOL_GPL(fdo_flow_gen_next);

/* The read helpers take no lock: xa_load() is RCU-safe and a value entry has
 * no lifetime, and the answer is stale the moment any lock would drop anyway. */
u64 fdo_flow_gen_current(struct fdo_flow_table *t, u64 cookie)
{
	void *entry;

	if (!t)
		return 0;
	entry = xa_load(&t->gen_by_cookie, (unsigned long)cookie);
	return xa_is_value(entry) ? fdo_gen_decode_gen(xa_to_value(entry)) : 0;
}
EXPORT_SYMBOL_GPL(fdo_flow_gen_current);

bool fdo_flow_gen_is_current(struct fdo_flow_table *t, u64 cookie, u64 gen)
{
	unsigned long v;
	void *entry;

	if (!t || gen == 0)
		return false;
	entry = xa_load(&t->gen_by_cookie, (unsigned long)cookie);
	if (!xa_is_value(entry))
		return false;
	v = xa_to_value(entry);
	return fdo_gen_decode_gen(v) == gen &&
	       fdo_gen_decode_state(v) == FDO_GEN_LIVE;
}
EXPORT_SYMBOL_GPL(fdo_flow_gen_is_current);

static u64 fdo_flow_gen_tombstone_expected(struct fdo_flow_table *t, u64 cookie,
					   u64 expected, bool live_only)
{
	unsigned long flags;
	void *entry;
	u64 gen;
	int rc;

	if (!t)
		return 0;
	xa_lock_irqsave(&t->gen_by_cookie, flags);
	entry = xa_load(&t->gen_by_cookie, (unsigned long)cookie);
	if (!xa_is_value(entry)) {
		xa_unlock_irqrestore(&t->gen_by_cookie, flags);
		return 0;
	}
	gen = fdo_gen_decode_gen(xa_to_value(entry));
	if (expected &&
	    (gen != expected ||
	     (live_only && fdo_gen_decode_state(xa_to_value(entry)) !=
			   FDO_GEN_LIVE))) {
		xa_unlock_irqrestore(&t->gen_by_cookie, flags);
		return 0;
	}
	rc = xa_err(__xa_store(&t->gen_by_cookie, (unsigned long)cookie,
			       xa_mk_value(fdo_gen_encode(gen,
							  FDO_GEN_TOMBSTONED)),
			       GFP_ATOMIC));
	xa_unlock_irqrestore(&t->gen_by_cookie, flags);
	if (rc) {
		fdo_pr_warn("flow: tombstone store failed for cookie=0x%llx rc=%d\n",
			    cookie, rc);
		return 0;
	}
	return gen;
}

u64 fdo_flow_gen_tombstone(struct fdo_flow_table *t, u64 cookie)
{
	return fdo_flow_gen_tombstone_expected(t, cookie, 0, false);
}
EXPORT_SYMBOL_GPL(fdo_flow_gen_tombstone);

bool fdo_flow_gen_tombstone_if_current(struct fdo_flow_table *t, u64 cookie,
				      u64 gen)
{
	return gen &&
	       fdo_flow_gen_tombstone_expected(t, cookie, gen, true) == gen;
}
EXPORT_SYMBOL_GPL(fdo_flow_gen_tombstone_if_current);

void fdo_flow_gen_release(struct fdo_flow_table *t, u64 cookie, u64 gen)
{
	unsigned long flags;
	void *entry;

	if (!t || !gen)
		return;
	xa_lock_irqsave(&t->gen_by_cookie, flags);
	entry = xa_load(&t->gen_by_cookie, (unsigned long)cookie);
	if (xa_is_value(entry) &&
	    fdo_gen_decode_gen(xa_to_value(entry)) == gen &&
	    fdo_gen_decode_state(xa_to_value(entry)) == FDO_GEN_TOMBSTONED)
		__xa_erase(&t->gen_by_cookie, (unsigned long)cookie);
	xa_unlock_irqrestore(&t->gen_by_cookie, flags);
}
EXPORT_SYMBOL_GPL(fdo_flow_gen_release);

static void fdo_flow_free_rcu(struct rcu_head *head)
{
struct fdo_flow *f = container_of(head, struct fdo_flow, rcu);

kfree(f);
}

static void fdo_v6frag_put(u16 slot);

static void fdo_flow_free_walker(void *ptr, void *arg)
{
struct fdo_flow *f = ptr;
struct fdo_flow_table *t = arg;

atomic_dec(&t->num_flows);
if (f->hw_backed)
atomic_dec(&t->num_hw_backed);
fdo_v6frag_put(f->v6frag_slot);
/*
 * rhashtable_free_and_destroy() iterates with no readers, so an
 * immediate kfree is also safe. Stay consistent with the runtime
 * remove path and use call_rcu so PR9's coverage tests (which
 * exercise this from a kunit context with concurrent readers)
 * see uniform lifecycle handling.
 *
 * F-120: this path deliberately does NOT call fdo_hw_flow_remove().
 * It runs from fdo_flow_table_destroy(), i.e. module teardown, where
 * fdo_hw_pcd_teardown() releases the whole PCD chain wholesale — a
 * per-flow release would be redundant, and rhashtable_free_and_destroy()
 * gives no context in which it would be safe to sleep. The counters are
 * still balanced so a destroy/create cycle starts clean. If this
 * function ever gains a caller outside module teardown, it must be
 * reworked the way fdo_flow_flush() was.
 */
call_rcu(&f->rcu, fdo_flow_free_rcu);
}

void fdo_flow_table_destroy(struct fdo_flow_table *t)
{
if (!t)
return;

rhashtable_free_and_destroy(&t->rht, fdo_flow_free_walker, t);
/*
 * Synchronise so the call_rcu() callbacks queued above complete
 * before the caller proceeds (it is about to free the surrounding
 * fman context).
 */
rcu_barrier();
/*
 * A3: drop the generation registry LAST — after the rht is gone and all
 * call_rcu callbacks have drained, so no late worker can still consult a
 * tombstone. Value entries need no per-entry free; xa_destroy suffices.
 */
xa_destroy(&t->gen_by_cookie);
/* F-315: the stats scan is stopped (fdo_flow_offload_exit) and every flow
 * freed by now; the index holds no references of its own. */
xa_destroy(&t->by_token);
fdo_pr_dbg("flow: table '%s' destroyed (%d entries freed)\n",
   t->tag ? t->tag : "?",
   atomic_read(&t->num_flows));
}
EXPORT_SYMBOL_GPL(fdo_flow_table_destroy);

/* -------------------------------------------------------------------------
 * Lookup / insert / remove
 * ------------------------------------------------------------------------- */

struct fdo_flow *fdo_flow_lookup(struct fdo_flow_table *t, u64 cookie)
{
if (!t)
return NULL;
return rhashtable_lookup_fast(&t->rht, &cookie, fdo_flow_rht_params);
}
EXPORT_SYMBOL_GPL(fdo_flow_lookup);

/* F-315: flow owning @fe_token, or NULL. Caller holds rcu_read_lock(). */
struct fdo_flow *fdo_flow_by_token(struct fdo_flow_table *t, u64 fe_token)
{
struct fdo_flow *f;

if (!t || !fe_token)
return NULL;
f = xa_load(&t->by_token, (unsigned long)fe_token);
return f && f->fe_token == fe_token ? f : NULL;
}
EXPORT_SYMBOL_GPL(fdo_flow_by_token);

/*
 * R9 admission budget; 0 disables the cap. The vendor documents 32768
 * directions but holds 131,072 bidirectional flows in hardware (measured
 * 2026-10-31, OpenWrt .70: hw share 0.92 to 262k flows). With 32768 here, hw
 * share was exactly 32768 / (2 x flows) (0.19 at 64k flows, 66 % loss). With
 * the cap off, 65,536 and 131,072 flows ran at 0 % loss, 100 % hardware, MURAM
 * unchanged (chained buckets, F-269). 262,144 flows collapse on both DUTs, so
 * the default is the proven 262144 directions (131,072 flows). It
 * counts flow directions (one per fdo_flow), so a bidirectional TCP
 * connection uses two. An over-budget insert returns -ENOSPC and the flow
 * stays on the kernel software path; fdo_flow_overflow counts the refusals.
 */
static unsigned int fdo_max_flows = 262144;
module_param_named(max_flows, fdo_max_flows, uint, 0644);
MODULE_PARM_DESC(max_flows, "Admission ceiling on offloaded flow directions (0 = unlimited, default 262144)");
static atomic_t fdo_flow_overflow = ATOMIC_INIT(0);

u32 fdo_flow_max_flows(void)
{
	return fdo_max_flows;
}

u32 fdo_flow_overflow_count(void)
{
	return (u32)atomic_read(&fdo_flow_overflow);
}

/*
 * IPv6 fragment-ID containment. The 210 microcode takes every IPv6 fragment
 * Identification from one shared counter without an atomic increment, so
 * concurrent fragmenting flows emit duplicate IDs (measured: two UDP flows to
 * one address pair, 1.7% of datagrams reassembled). Receivers reassemble on
 * (src, dst, ID), so at most one non-TCP IPv6 flow direction carrying the MTU
 * check may be in hardware per egress address pair; the next one stays in
 * software, where the kernel sends Packet Too Big. TCP is exempt by operator
 * decision: MSS clamping keeps it below the MTU, and parallel connections to
 * one server keep their offload. Slots are a seeded hash of the pair, so a
 * collision only keeps a flow in software.
 */
#define FDO_V6FRAG_SLOTS 4096
static atomic_t fdo_v6frag_pair[FDO_V6FRAG_SLOTS];
static u32 fdo_v6frag_seed __read_mostly;

/* Slot + 1 for a flow subject to the limit, 0 otherwise. Process context. */
static u16 fdo_v6frag_slot(const struct fdo_flow_key *key)
{
	u32 w[8];

	if (key->l3_proto != FDO_FLOW_L3_IPV6 || !key->egress_mtu ||
	    key->l4_proto == IPPROTO_TCP)
		return 0;
	get_random_once(&fdo_v6frag_seed, sizeof(fdo_v6frag_seed));
	memcpy(w, (key->nat_flags & FDO_NATF_SNAT) ? key->nat_src_ip : key->src_ip, 16);
	memcpy(w + 4, (key->nat_flags & FDO_NATF_DNAT) ? key->nat_dst_ip : key->dst_ip, 16);
	return 1 + jhash2(w, 8, fdo_v6frag_seed) % FDO_V6FRAG_SLOTS;
}

static bool fdo_v6frag_get(u16 slot)
{
	return !slot || atomic_cmpxchg(&fdo_v6frag_pair[slot - 1], 0, 1) == 0;
}

static void fdo_v6frag_put(u16 slot)
{
	if (slot)
		atomic_set(&fdo_v6frag_pair[slot - 1], 0);
}
/* end fdo_v6frag */

static int fdo_flow_insert_core(struct fdo_flow_table *t,
    u64 cookie,
    const struct fdo_flow_key *key,
    u32 oif, u32 action_flags,
    enum fdo_hw_dir dir,
    u64 generation,
    u32 *out_hw_id,
    u64 *out_fe_token)
{
struct fdo_flow *f;
int rc;
u32 hw_id = 0;
u64 fe_token = 0;
bool hw_inserted = false;
u16 v6frag;

if (!t || !key || !out_hw_id)
return -EINVAL;

if (dir >= FDO_HW_DIR_NR)
return -EINVAL;

if (fdo_max_flows && (u32)atomic_read(&t->num_flows) >= fdo_max_flows) {
atomic_inc(&fdo_flow_overflow);
fdo_fallback_inc(FDO_FALLBACK_MAX_FLOWS);
pr_info_ratelimited("fdo: flow: admission budget %u reached, cookie=0x%llx stays in software\n",
    fdo_max_flows, cookie);
return -ENOSPC;
}

/*
 * F-112: Fast-path duplicate check BEFORE kzalloc().
 * rhashtable_lookup_insert_fast() rejects -EEXIST, but by that
 * point we've already allocated memory and potentially inserted
 * into hardware (requiring a rollback).  Checking first avoids
 * unnecessary slab alloc/free churn and HW slot waste during
 * duplicate-flow storms (e.g. nft flowtable re-insertion races).
 */
{
/*
 * CR-010: rhashtable_lookup_fast() must run inside an RCU read-side
 * critical section — every other fdo_flow_lookup() caller wraps it.
 * The result is only a hint that lets us skip the kzalloc on an
 * obvious duplicate; rhashtable_lookup_insert_fast() below remains
 * the authoritative arbiter, so an insert racing between the unlock
 * and the real insert is still rejected correctly.
 */
bool dup;

rcu_read_lock();
dup = fdo_flow_lookup(t, cookie) != NULL;
rcu_read_unlock();
if (dup)
return -EEXIST;
}

f = kzalloc(sizeof(*f), GFP_KERNEL);
if (!f)
return -ENOMEM;

if (out_fe_token) {
fe_token = fman_pcd_fe_alloc_token();
if (!fe_token) {
kfree(f);
return -EOVERFLOW;
}
}
f->cookie       = cookie;
f->fe_token     = fe_token;
f->key          = *key;
f->oif          = oif;
f->action_flags = action_flags;
f->dir          = (u8)dir;
f->first_seen_ns = ktime_get_ns();
u64_stats_init(&f->stats.syncp);

/*
 * PR14g-body-3: try the silicon fast path first.
 *
 *   rc == 0          -> hw_id is a packed (token, key_idx) referring
 *                       to a real CC-node slot. Caller's tear-down
 *                       path (fdo_flow_remove) will pass it back to
 *                       fdo_hw_flow_remove() to free the slot.
 *   rc == -ENODEV    -> no HW backing (no DPAA on this host, PCD
 *                       bring-up failed, or @oif is not a dpaa-backed
 *                       netdev). Fall back to the software-only fake
 *                       counter so the flow still appears in the SW
 *                       table for stats / dump purposes.
 *   rc == -EOPNOTSUPP-> protocol path not implemented in HW yet
 *                       (body-2 ships v4-TCP only; v4-UDP / v6-* land
 *                       in M3.x). Same fallback as -ENODEV.
 *   other -E         -> hard failure (MURAM exhaustion, key table
 *                       full, mask/size mismatch). Propagate so
 *                       userspace sees the real error rather than
 *                       silently believing a flow is offloaded when
 *                       it is not. Free the freshly-allocated entry
 *                       and bail out.
 *
 * The dispatcher contract is documented in include/fdo_internal.h
 * (PR14g-body-2 section).
 *
 * ID-SPACE INVARIANT (corrected 2026-07-26): @hw_flow_id is NOT
 * self-describing. Real HW ids are xarray cookies from
 * xa_alloc(..., XA_LIMIT(1, U32_MAX), ...); SW-only fallback ids come
 * from atomic_inc_return(&t->fake_hw_id_seq). Both start at 1 and
 * increment densely, so they collide from the first flow of each
 * class onward.
 *
 * An earlier version of this comment claimed the two could not
 * collide because ids were packed (bit 31..16 = node token,
 * bit 15..0 = slot) and that a stray SW id would be absorbed by a
 * TOKEN_NONE arm in fdo_hw_flow_remove(). Neither is true of the
 * current code: packing survives only as the debug helper
 * fdo_priv_pack_hw_flow_id(), and fdo_hw_flow_remove() resolves its
 * argument as an xarray cookie. Never infer HW backing from the
 * numeric value — use struct fdo_flow::hw_backed, set just below.
 */
/*
 * T-M6-A4: preflight every resource class BEFORE the first allocation or
 * silicon write. The preflight is advisory against races — the real insert
 * re-validates and its rollback remains authoritative — but a known
 * unsupported/exhausted flow fails cleanly to software without any partial
 * programming. Feed the preflight rc through the existing dispatcher
 * contract: -ENODEV/-EOPNOTSUPP become SW-only mirrors, -EAGAIN parks on the
 * pending queue, and -ENOSPC/-ENOMEM are hard "stay in kernel SW" failures.
 */
v6frag = fdo_v6frag_slot(key);
if (!fdo_v6frag_get(v6frag)) {
v6frag = 0;
rc = -EOPNOTSUPP;
fdo_fallback_inc(FDO_FALLBACK_ADMISSION_GATE);
pr_info_ratelimited("fdo: flow: cookie=0x%llx stays in software: another IPv6 flow to this address pair is hardware-fragmented (shared fragment ID)\n",
    cookie);
} else {
rc = fdo_hw_flow_preflight(key, oif, action_flags, dir);
if (!rc)
rc = fdo_hw_flow_insert(key, oif, action_flags, dir, &hw_id);
else
pr_info_ratelimited("fdo: flow: resource preflight cookie=0x%llx rc=%d — no HW mutation\n",
    cookie, rc);
if (rc) {
fdo_v6frag_put(v6frag);
v6frag = 0;
}
}
if (rc == 0) {
hw_inserted = true;
pr_info_ratelimited("fdo: flow: hw_insert OK cookie=0x%llx oif=%u hw_id=0x%08x\n",
    cookie, oif, hw_id);
} else if (rc == -ENODEV || rc == -EOPNOTSUPP) {
f->hw_fallback_rc = rc;
hw_id = (u32)atomic_inc_return(&t->fake_hw_id_seq);
pr_info_ratelimited("fdo: flow: hw_insert=%d (SW-fallback) cookie=0x%llx oif=%u l3=%u l4=%u sport=%u dport=%u\n",
    rc, cookie, oif, key->l3_proto, key->l4_proto,
    ntohs(key->sport), ntohs(key->dport));
	} else if (rc == -EAGAIN) {
		/*
		 * PR14z2 (2026-05-18): NEVER fabricate a fake hw_id and
		 * shove the flow into the SW rhashtable on -EAGAIN.
		 *
		 * Older PR14y code installed the cookie into the SW table
		 * with a fake hw_flow_id (atomic_inc_return on the
		 * SW-fallback counter), reasoning that the kernel SW
		 * flowtable would carry the flow until the neighbour
		 * resolves and a later REPLACE retried the HW insert.
		 * In practice that broke M2 in two ways:
		 *
		 *  (a) Once the cookie is in the rht, fdo_flow_offload_replace
		 *      dedupes future REPLACE callbacks for the same cookie
		 *      (PR14r "REPLACE dedup" path) — so even after ARP
		 *      resolves we never re-try the HW insert. The flow is
		 *      pinned in SW for its entire lifetime → 43 % CPU at
		 *      6.9 Gbps (M2 gate is ≤ 5 % at ≥ 2 Gbps).
		 *
		 *  (b) On DESTROY, fdo_hw_flow_remove(fake_id) walks the
		 *      fdo_hw xarray, finds no matching entry, and warns
		 *      "fdo: hw: remove: unknown cookie 0x… (already
		 *      freed?)" once per orphan fake-id. Cosmetic only,
		 *      but it floods dmesg under flow churn.
		 *
		 * Correct behaviour: propagate -EAGAIN to the caller. The
		 * caller (fdo_flow_offload_replace) is expected to handle
		 * -EAGAIN by parking the cookie on the PR14y deferred-
		 * insert pending queue and replaying through the
		 * NETEVENT_NEIGH_UPDATE notifier the moment the ARP entry
		 * lands in NUD_VALID. The cookie is NOT in the rht while
		 * pending, so the dedupe race in (a) cannot trigger and
		 * the eventual deferred replay reaches fdo_hw_flow_insert
		 * with a real next-hop MAC.
		 *
		 * Defence in depth: the caller (fdo_flow_offload_replace)
		 * actually intercepts is_zero_ether_addr(next_hop_mac)
		 * BEFORE invoking fdo_flow_insert, so reaching this arm
		 * means a TOCTOU race (neigh resolved during the resolve
		 * call, then evicted before hw_insert ran) — rare but
		 * possible. Returning -EAGAIN lets the caller fall back
		 * to the pending queue.
		 */
		pr_info_ratelimited("fdo: flow: hw_insert=-EAGAIN (neigh unresolved) cookie=0x%llx oif=%u nh=%pM em=%pM — caller defers via PR14y pending queue\n",
				    cookie, oif, key->next_hop_mac, key->egress_mac);
		kfree(f);
		return -EAGAIN;
	} else {
		if (rc == -ENOSPC)
			fdo_fallback_inc(FDO_FALLBACK_HW_ERROR);
		fdo_pr_warn("flow: hw_insert(cookie=0x%llx) hard fail %d\n",
			    cookie, rc);
		kfree(f);
		return rc;
	}
f->hw_flow_id = hw_id;
f->hw_backed  = hw_inserted;
f->v6frag_slot = v6frag;
f->generation = generation;

/*
 * T-M6-A3: generation gate, checked immediately before publication.
 *
 * @generation == 0 means the caller opted out of generation guarding
 * (fdo_flow_insert() legacy/administrative/test path) — publish as before.
 *
 * Otherwise verify this REPLACE is STILL the current, non-tombstoned owner
 * of @cookie. If a newer REPLACE bumped the generation, or a DESTROY
 * tombstoned the cookie, while we were resolving neighbours / installing
 * the FE record, we must NOT publish — doing so would either shadow the
 * newer flow or leave a record the just-run DESTROY already tried to
 * remove. Roll back our own HW slot and return -ESTALE. This is the
 * "checked immediately before publication" requirement (CR-004 / R4).
 */
if (generation != 0 &&
    !fdo_flow_gen_is_current(t, cookie, generation)) {
if (hw_inserted) {
int rm_rc = fdo_hw_flow_remove(hw_id);

if (rm_rc && rm_rc != -ENODEV)
fdo_pr_warn("flow: stale-publish HW rollback (cookie=0x%llx gen=%llu) rc=%d\n",
    cookie, generation, rm_rc);
}
fdo_v6frag_put(v6frag);
kfree(f);
pr_info_ratelimited("fdo: flow: REPLACE cookie=0x%llx gen=%llu superseded before publish — not offloaded\n",
    cookie, generation);
return -ESTALE;
}

rc = rhashtable_lookup_insert_fast(&t->rht, &f->node,
   fdo_flow_rht_params);
if (rc) {
/*
 * Rollback: the silicon already has the key installed (slot
 * reserved by fdo_hw_flow_insert above) but the SW table
 * rejected the cookie (most commonly -EEXIST from a duplicate
 * nft flow add). Drop the silicon slot before freeing the
 * software entry so we do not leak a forever-routed CC slot
 * to a now-orphan flow.
 *
 * The @hw_inserted guard is load-bearing, not defensive: on the
 * SW-fallback path @hw_id is a fake counter value that would
 * alias a live xarray cookie, so calling fdo_hw_flow_remove()
 * here would tear down an unrelated flow's silicon state.
 */
if (hw_inserted) {
int rm_rc = fdo_hw_flow_remove(hw_id);

if (rm_rc)
fdo_pr_warn("flow: hw_remove rollback (cookie=0x%llx hw_id=0x%08x) failed %d\n",
    cookie, hw_id, rm_rc);
}
fdo_v6frag_put(v6frag);
kfree(f);
if (rc == -EEXIST)
return -EEXIST;
fdo_pr_warn("flow: insert(cookie=0x%llx) rht err %d\n",
    cookie, rc);
return rc;
}

atomic_inc(&t->num_flows);
if (hw_inserted)
atomic_inc(&t->num_hw_backed);
/*
 * F-315: token index for the stats scan. No lock of its own: every
 * token-carrying insert and remove runs under fdo_flow_lifecycle_lock
 * (fdo_flow_offload.c), so a remove cannot land between the rhashtable
 * insert above and this store. A failed store only costs the flow its
 * cache; its stats polls use the per-flow read.
 */
if (fe_token)
xa_store(&t->by_token, fe_token, f, GFP_KERNEL);
*out_hw_id = hw_id;
if (out_fe_token)
*out_fe_token = fe_token;
return 0;
}

/*
 * Legacy / administrative / test entry point: claim a fresh generation for
 * the cookie so even direct callers get an ownership stamp, then insert.
 * Callers that must thread a previously-claimed generation (production
 * REPLACE, pending replay, neigh rebuild) use fdo_flow_insert_owned().
 */
int fdo_flow_insert(struct fdo_flow_table *t,
    u64 cookie,
    const struct fdo_flow_key *key,
    u32 oif, u32 action_flags,
    enum fdo_hw_dir dir,
    u32 *out_hw_id)
{
u64 gen = t ? fdo_flow_gen_next(t, cookie) : 0;

if (t && !gen)
return -EAGAIN;
return fdo_flow_insert_core(t, cookie, key, oif, action_flags, dir,
    gen, out_hw_id, NULL);
}
EXPORT_SYMBOL_GPL(fdo_flow_insert);

int fdo_flow_insert_owned(struct fdo_flow_table *t, u64 cookie,
  const struct fdo_flow_key *key,
  u32 oif, u32 action_flags, enum fdo_hw_dir dir,
  u64 generation, u32 *out_hw_id)
{
return fdo_flow_insert_core(t, cookie, key, oif, action_flags, dir,
    generation, out_hw_id, NULL);
}
EXPORT_SYMBOL_GPL(fdo_flow_insert_owned);

int fdo_flow_insert_owned_identified(struct fdo_flow_table *t, u64 cookie,
				    const struct fdo_flow_key *key,
				    u32 oif, u32 action_flags,
				    enum fdo_hw_dir dir, u64 generation,
				    u32 *out_hw_id, u64 *out_fe_token)
{
if (!out_fe_token || !generation)
return -EINVAL;
return fdo_flow_insert_core(t, cookie, key, oif, action_flags, dir,
    generation, out_hw_id, out_fe_token);
}
EXPORT_SYMBOL_GPL(fdo_flow_insert_owned_identified);

static int fdo_flow_remove_core(struct fdo_flow_table *t, u64 cookie,
u64 generation, bool honor_generation, u64 fe_token)
{
struct fdo_flow *f;
u32 hw_id;
bool hw_backed;
u16 v6frag;
int rc;

if (!t)
return -EINVAL;

rcu_read_lock();
f = rhashtable_lookup_fast(&t->rht, &cookie, fdo_flow_rht_params);
if (!f) {
rcu_read_unlock();
return -ENOENT;
}
if (f->fe_token && !fe_token) {
rcu_read_unlock();
return -EBUSY;
}
if (fe_token && f->fe_token != fe_token) {
rcu_read_unlock();
return -ESTALE;
}
/*
 * T-M6-A3: generation-bounded remove. A DESTROY (or worker) that
 * carries an OLDER generation than the flow currently occupying this
 * cookie must be a no-op — the cookie was recycled and now owns a newer
 * flow that this stale caller must not tear down (CR-004 / R1, R5).
 * honor_generation==false (fdo_flow_remove) keeps the unconditional
 * behaviour for administrative flush / teardown / tests.
 */
if (honor_generation && generation != 0 &&
    f->generation > generation) {
rcu_read_unlock();
pr_info_ratelimited("fdo: flow: stale DESTROY cookie=0x%llx gen=%llu < live gen=%llu — ignored\n",
    cookie, generation, f->generation);
return -ESTALE;
}
/*
 * Snapshot hw_flow_id + hw_backed BEFORE the rht unlink so we can
 * hand them to fdo_hw_flow_remove() after the SW table no longer
 * references the entry. Both fields are set once at insert time and
 * never mutated, so reading them under rcu_read_lock is safe.
 *
 * Pin the entry across the rhashtable_remove_fast() call. The
 * remove path itself does not free; it just unlinks. Once unlink
 * succeeds we hand the entry to call_rcu() so any concurrent
 * lookup that already obtained the pointer drains through a
 * grace period before the kfree fires.
 */
hw_id     = f->hw_flow_id;
hw_backed = f->hw_backed;
v6frag    = f->v6frag_slot;
rc = rhashtable_remove_fast(&t->rht, &f->node, fdo_flow_rht_params);
rcu_read_unlock();

if (rc)
return rc;

/*
 * Drop the silicon slot — ONLY for flows that actually have one.
 *
 * This call used to be unconditional, on the theory that a SW-only
 * id would be harmlessly ignored by a TOKEN_NONE arm inside
 * fdo_hw_flow_remove(). That arm does not exist: the live id form is
 * an xarray cookie (fdo_hw.c, fdo_priv_pack_hw_flow_id() is a debug
 * helper kept only for ABI), and fdo_hw_flow_remove() resolves its
 * argument with fdo_hw_cookie_lookup(). Because SW fallback ids and
 * real cookies both start at 1 and increment densely, the very first
 * SW-fallback teardown aliased the very first HW flow's cookie and
 * silently freed that flow's CC shadow slot and HM next-hop
 * reference — leaving a live, still-advertised flow with no silicon
 * backing. Gate on @hw_backed instead of trying to tell the two id
 * spaces apart numerically; see struct fdo_flow::hw_backed.
 *
 * A non-zero return is logged but not propagated — the SW table has
 * already released ownership of the cookie and the caller (nft flow
 * destroy) cannot re-attempt; surfacing the error here would just
 * leak the SW entry.
 */
if (hw_backed) {
int rm_rc = fdo_hw_flow_remove(hw_id);

if (rm_rc && rm_rc != -ENODEV)
fdo_pr_warn("flow: hw_remove(cookie=0x%llx hw_id=0x%08x) %d\n",
    cookie, hw_id, rm_rc);
atomic_dec(&t->num_hw_backed);
}
fdo_v6frag_put(v6frag);

atomic_dec(&t->num_flows);
if (f->fe_token)	/* F-315: before the grace period starts */
xa_cmpxchg(&t->by_token, f->fe_token, f, NULL, 0);
call_rcu(&f->rcu, fdo_flow_free_rcu);
return 0;
}

int fdo_flow_remove(struct fdo_flow_table *t, u64 cookie)
{
return fdo_flow_remove_core(t, cookie, 0, false, 0);
}
EXPORT_SYMBOL_GPL(fdo_flow_remove);

int fdo_flow_remove_owned(struct fdo_flow_table *t, u64 cookie,
  u64 generation)
{
return fdo_flow_remove_core(t, cookie, generation, true, 0);
}
EXPORT_SYMBOL_GPL(fdo_flow_remove_owned);

int fdo_flow_remove_owned_identified(struct fdo_flow_table *t, u64 cookie,
				    u64 generation, u64 fe_token)
{
if (!fe_token)
return -EINVAL;
return fdo_flow_remove_core(t, cookie, generation, true, fe_token);
}
EXPORT_SYMBOL_GPL(fdo_flow_remove_owned_identified);

/* -------------------------------------------------------------------------
 * Stats
 * ------------------------------------------------------------------------- */

void fdo_flow_update_stats(struct fdo_flow *f, u64 add_packets, u64 add_bytes)
{
if (!f)
return;

u64_stats_update_begin(&f->stats.syncp);
f->stats.packets       += add_packets;
f->stats.bytes         += add_bytes;
f->stats.last_seen_ns   = ktime_get_ns();
u64_stats_update_end(&f->stats.syncp);
}
EXPORT_SYMBOL_GPL(fdo_flow_update_stats);

/*
 * T-M8-3: store the FMan FE ehash record's ABSOLUTE packet_count/packet_bytes
 * for dump-flows/get-flow, while also computing the DELTA that the nft
 * flowtable's flow_stats_update() (which accumulates) expects.
 *
 * Counters are per record and a record is per fe_token (a rebuilt or
 * re-offloaded flow is a new fdo_flow with a new token and a zero baseline),
 * so the counters never go backwards under one flow. A read below the
 * baseline is an older value (F-315: the stats cache can lag a previous
 * direct read by up to ~2 s): report no change and keep the baseline, each
 * counter on its own, or the next fresh read would count the gap twice.
 * last_seen_ns advances only when at least one new packet arrived.
 */
void fdo_flow_set_hw_stats(struct fdo_flow *f, u64 hw_packets, u64 hw_bytes,
			   u64 *d_packets, u64 *d_bytes)
{
	u64 dp, db;

	if (!f || !d_packets || !d_bytes)
		return;

	u64_stats_update_begin(&f->stats.syncp);
	dp = hw_packets > f->hw_reported_packets ?
		hw_packets - f->hw_reported_packets : 0;
	db = hw_bytes > f->hw_reported_bytes ?
		hw_bytes - f->hw_reported_bytes : 0;
	f->hw_reported_packets += dp;
	f->hw_reported_bytes   += db;
	if (dp)
		f->stats.last_seen_ns = ktime_get_ns();
	f->stats.packets = f->hw_reported_packets;
	f->stats.bytes   = f->hw_reported_bytes;
	u64_stats_update_end(&f->stats.syncp);

	*d_packets = dp;
	*d_bytes   = db;
}
EXPORT_SYMBOL_GPL(fdo_flow_set_hw_stats);

int fdo_flow_get_stats(struct fdo_flow_table *t, u64 cookie,
       u64 *packets, u64 *bytes, u64 *last_seen_ns)
{
struct fdo_flow *f;
unsigned int seq;
u64 p, b, l;

if (!t || !packets || !bytes || !last_seen_ns)
return -EINVAL;

rcu_read_lock();
f = rhashtable_lookup_fast(&t->rht, &cookie, fdo_flow_rht_params);
if (!f) {
rcu_read_unlock();
return -ENOENT;
}

do {
seq = u64_stats_fetch_begin(&f->stats.syncp);
p   = f->stats.packets;
b   = f->stats.bytes;
l   = f->stats.last_seen_ns;
} while (u64_stats_fetch_retry(&f->stats.syncp, seq));
rcu_read_unlock();

*packets      = p;
*bytes        = b;
*last_seen_ns = l;
return 0;
}
EXPORT_SYMBOL_GPL(fdo_flow_get_stats);

/* -------------------------------------------------------------------------
 * Walk + flush
 * ------------------------------------------------------------------------- */

int fdo_flow_walk(struct fdo_flow_table *t, fdo_flow_walk_fn fn, void *arg)
{
struct rhashtable_iter iter;
struct fdo_flow *f;
int rc = 0;

if (!t || !fn)
return -EINVAL;

rhashtable_walk_enter(&t->rht, &iter);
rhashtable_walk_start(&iter);

while ((f = rhashtable_walk_next(&iter)) != NULL) {
if (IS_ERR(f)) {
/* -EAGAIN: walker hit a resize. Restart safely. */
if (PTR_ERR(f) == -EAGAIN)
continue;
rc = PTR_ERR(f);
break;
}
rc = fn(f, arg);
if (rc)
break;
}

rhashtable_walk_stop(&iter);
rhashtable_walk_exit(&iter);
return rc;
}
EXPORT_SYMBOL_GPL(fdo_flow_walk);

/*
 * fdo_flow_walk_resched - fdo_flow_walk() that gives up the CPU every
 * FDO_FLOW_WALK_CHUNK entries (A448). The kernel runs preempt=none, so one
 * RCU walk of a large table (~0.9 us/flow, 114 ms at 131k flows) otherwise
 * holds its CPU for the whole walk whatever the worker's priority.
 *
 * Pausing is safe only while @removal_lock is held. rhashtable_walk_start()
 * re-finds the last returned entry by its position in the bucket; if that
 * entry was unlinked during the pause the walk resumes past its successor and
 * skips it, which for a neighbour or flush walk is a missed repair. Every
 * production unlink (fdo_flow_remove_core() callers) holds @removal_lock, so
 * no entry leaves the table while the walk is paused. Process context only.
 */
int fdo_flow_walk_resched(struct fdo_flow_table *t, fdo_flow_walk_fn fn,
  void *arg, struct mutex *removal_lock)
{
struct rhashtable_iter iter;
struct fdo_flow *f;
unsigned int n = 0;
int rc = 0;

if (!t || !fn || !removal_lock)
return -EINVAL;
lockdep_assert_held(removal_lock);
might_sleep();

rhashtable_walk_enter(&t->rht, &iter);
rhashtable_walk_start(&iter);

while ((f = rhashtable_walk_next(&iter)) != NULL) {
if (IS_ERR(f)) {
/* -EAGAIN: walker hit a resize. Restart safely. */
if (PTR_ERR(f) == -EAGAIN)
continue;
rc = PTR_ERR(f);
break;
}
rc = fn(f, arg);
if (rc)
break;
if (++n % FDO_FLOW_WALK_CHUNK == 0) {
rhashtable_walk_stop(&iter);
cond_resched();
rhashtable_walk_start(&iter);
}
}

rhashtable_walk_stop(&iter);
rhashtable_walk_exit(&iter);
return rc;
}
EXPORT_SYMBOL_GPL(fdo_flow_walk_resched);

/*
 * Cookies collected per pass. On-stack, so keep it small; flush is a rare
 * admin/recovery command and extra passes cost nothing that matters.
 */
#define FDO_FLOW_FLUSH_BATCH 32

/*
 * Consecutive passes that collect cookies but remove none before flush gives
 * up. Only reachable when another thread destroys the same cookies as fast as
 * we collect them; a handful of retries settles any real race.
 */
#define FDO_FLOW_FLUSH_MAX_STALLS 8

/*
 * F-120 (2026-07-26): flush is now remove-EQUIVALENT.
 *
 * It used to unlink entries straight out of the walker and call_rcu them,
 * which skipped fdo_hw_flow_remove() entirely. Every HW-backed flow therefore
 * leaked its xarray cookie + kmem_cache object (fdo_hw_cookie_free never ran).
 *
 * CR-007 (2026-07-27): the Fork-A CC shadow slot and HM next-hop references
 * that the original F-120 comment described are now deleted — the FE-VM ehash
 * path (Fork-B) manages its own flow keys via fdo_fe_flow_insert/remove().
 *
 * It also left t->num_hw_backed permanently high, which disabled the
 * neigh stale-MAC fast-path skip in fdo_flow_neigh_mac_changed().
 *
 * Why two phases rather than simply calling fdo_hw_flow_remove() from inside
 * the loop: rhashtable_walk_start() opens an RCU read-side critical section,
 * and fdo_hw_flow_remove() takes h->lock (a mutex) and can sleep. Collect
 * cookies under the walker, then replay them through the ordinary
 * fdo_flow_remove() path outside it — which keeps exactly one implementation
 * of teardown ordering, HW release and counter maintenance.
 */
int fdo_flow_flush(struct fdo_flow_table *t)
{
int removed = 0;
unsigned int stalls = 0;

if (!t)
return -EINVAL;

for (;;) {
struct {
u64 cookie;
u64 generation;
} batch[FDO_FLOW_FLUSH_BATCH];
struct rhashtable_iter iter;
struct fdo_flow *f;
unsigned int n = 0, i, freed = 0;
int error = 0;

/* Phase 1 — collect only. No allocation, no sleeping. */
rhashtable_walk_enter(&t->rht, &iter);
rhashtable_walk_start(&iter);
while (n < FDO_FLOW_FLUSH_BATCH &&
       (f = rhashtable_walk_next(&iter)) != NULL) {
if (IS_ERR(f)) {
if (PTR_ERR(f) == -EAGAIN)
continue;
break;
}
batch[n].cookie = f->cookie;
batch[n].generation = f->generation;
n++;
}
rhashtable_walk_stop(&iter);
rhashtable_walk_exit(&iter);

if (!n)
break;

/*
 * Phase 2 — process context, safe to sleep. Generation-bounded removal
 * cannot remove a newer cookie; tokenized FE owners must be removed by
 * their identified lifecycle path instead.
 */
for (i = 0; i < n; i++) {
int rc;

if (!batch[i].generation)
rc = -ESTALE;
else
rc = fdo_flow_remove_owned(t, batch[i].cookie, batch[i].generation);
if (!rc)
freed++;
else if (rc != -ENOENT && !error)
error = rc;
}
removed += freed;

/*
 * CR-009: do NOT treat a fully-raced batch as completion.
 * If a concurrent destroy removed every cookie we collected,
 * each replayed remove returns -ENOENT and @freed is 0 — but
 * other flows may still be present, so breaking here left the
 * table non-empty while reporting success. Completion is proven
 * only by a collection that yields zero cookies (the `if (!n)
 * break` above). Bound the zero-progress case instead, so a
 * pathological race cannot spin a genl doit handler forever.
 */
if (!freed && ++stalls >= FDO_FLOW_FLUSH_MAX_STALLS) {
fdo_pr_warn("flow: flush gave up after %u zero-progress passes on '%s' (%d removed)\n",
    stalls, t->tag ? t->tag : "?", removed);
return error ? error : -EAGAIN;
}
if (freed)
stalls = 0;
}

fdo_pr_dbg("flow: flushed table '%s' (%d entries, hw_backed now %d)\n",
   t->tag ? t->tag : "?", removed,
   atomic_read(&t->num_hw_backed));
return 0;
}
EXPORT_SYMBOL_GPL(fdo_flow_flush);

/* -------------------------------------------------------------------------
 * Lifecycle
 * ------------------------------------------------------------------------- */

int fdo_flow_init(void)
{
int rc = fdo_flow_table_create(&fdo_flow_global, "default");

if (rc)
return rc;

fdo_flow_global_initialised = true;
fdo_pr_info("flow: subsystem ready (rhashtable + RCU)\n");
return 0;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_flow_init);
#endif

void fdo_flow_exit(void)
{
if (!fdo_flow_global_initialised)
return;

fdo_flow_table_destroy(&fdo_flow_global);
fdo_flow_global_initialised = false;
fdo_pr_dbg("flow: subsystem exit\n");
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_flow_exit);
#endif
