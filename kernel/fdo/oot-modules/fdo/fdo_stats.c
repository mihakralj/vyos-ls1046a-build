// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - stats subsystem.
 *
 * Per-interface FDO hardware-offload bandwidth accounting (Design 2).
 *
 * The FMan FE engine forwards offloaded flows entirely in silicon, so the
 * DPAA netdev software per-CPU counters (dpaa_get_stats64) never see them and
 * /proc/net/dev — and tools such as btop that read it — under-report offloaded
 * throughput. fdo.ko already reads each offloaded flow's absolute silicon
 * counters on the nf_flowtable stats poll (FLOW_CLS_STATS, see
 * fdo_flow_offload.c) and computes per-poll deltas; those same deltas are
 * attributed here to the flow's ingress (RX) and egress (TX) interface.
 *
 * The DPAA driver folds these offload-only counters into its
 * ndo_get_stats64() through the struct dpaa_flow_offload_ops::offload_stats
 * hook (board patch 0171), so /proc/net/dev reports software + offloaded
 * totals WITHOUT double counting: the software path and the offload path are
 * disjoint by construction, and each field is a strict superset counter.
 *
 * Counter set (rx_packets/rx_bytes/tx_packets/tx_bytes) is keyed by netdev
 * ifindex in an xarray. Entries are created lazily on first attribute, reset
 * (not freed) at FLOW_BLOCK_UNBIND, and freed at module exit. Writers are the
 * nf_flow_offload_stats_wq (WQ_UNBOUND, concurrent across CPUs), so the
 * counters are per-CPU: the A72 has no LSE atomics, and shared atomic64
 * counters cost 3 % of CPU in LL/SC retries at 65536 flows.
 */

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/slab.h>
#include <linux/percpu.h>
#include <linux/xarray.h>
#include <linux/netdevice.h>
#include "include/fdo_internal.h"

/* Per-cause slow-path software-fallback counters (Phase 1.1 telemetry). */
static atomic64_t fdo_fallback_cnt[FDO_FALLBACK_REASON_NR];

void fdo_fallback_inc(enum fdo_fallback_reason reason)
{
	if ((unsigned int)reason < FDO_FALLBACK_REASON_NR)
		atomic64_inc(&fdo_fallback_cnt[reason]);
}
EXPORT_SYMBOL_GPL(fdo_fallback_inc);

void fdo_fallback_snapshot(struct fdo_fallback_stats *out)
{
	if (!out)
		return;
	out->admission_gate     = (u64)atomic64_read(&fdo_fallback_cnt[FDO_FALLBACK_ADMISSION_GATE]);
	out->policy_fenced      = (u64)atomic64_read(&fdo_fallback_cnt[FDO_FALLBACK_POLICY_FENCED]);
	out->unsupported_proto  = (u64)atomic64_read(&fdo_fallback_cnt[FDO_FALLBACK_UNSUPPORTED_PROTO]);
	out->unsupported_action = (u64)atomic64_read(&fdo_fallback_cnt[FDO_FALLBACK_UNSUPPORTED_ACTION]);
	out->neigh_unresolved   = (u64)atomic64_read(&fdo_fallback_cnt[FDO_FALLBACK_NEIGH_UNRESOLVED]);
	out->port_unengaged     = (u64)atomic64_read(&fdo_fallback_cnt[FDO_FALLBACK_PORT_UNENGAGED]);
	out->max_flows          = (u64)atomic64_read(&fdo_fallback_cnt[FDO_FALLBACK_MAX_FLOWS]);
	out->hw_error           = (u64)atomic64_read(&fdo_fallback_cnt[FDO_FALLBACK_HW_ERROR]);
}
EXPORT_SYMBOL_GPL(fdo_fallback_snapshot);

struct fdo_port_ctr {
	u64 rx_packets;
	u64 rx_bytes;
	u64 tx_packets;
	u64 tx_bytes;
};

/* Zeroing records the current sum as a baseline instead of writing the
 * per-CPU slots, which a remote CPU's in-flight add could overwrite. */
struct fdo_port_stats {
	struct fdo_port_ctr __percpu *pcpu;
	struct fdo_port_ctr base;
};

static struct xarray fdo_port_stats_xa;

static void fdo_port_stats_sum(struct fdo_port_stats *st, struct fdo_port_ctr *sum)
{
	int cpu;

	memset(sum, 0, sizeof(*sum));
	for_each_possible_cpu(cpu) {
		const struct fdo_port_ctr *c = per_cpu_ptr(st->pcpu, cpu);

		sum->rx_packets += READ_ONCE(c->rx_packets);
		sum->rx_bytes   += READ_ONCE(c->rx_bytes);
		sum->tx_packets += READ_ONCE(c->tx_packets);
		sum->tx_bytes   += READ_ONCE(c->tx_bytes);
	}
}

static void fdo_port_stats_free(struct fdo_port_stats *st)
{
	free_percpu(st->pcpu);
	kfree(st);
}

void fdo_port_stats_add(int ifindex,
			u64 rx_packets, u64 rx_bytes,
			u64 tx_packets, u64 tx_bytes)
{
	struct fdo_port_stats *st, *cur;
	struct fdo_port_ctr *c;

	/* most stats polls carry nothing for one of the two directions */
	if (ifindex <= 0 || !(rx_packets | rx_bytes | tx_packets | tx_bytes))
		return;

	st = xa_load(&fdo_port_stats_xa, ifindex);
	if (!st) {
		st = kzalloc(sizeof(*st), GFP_KERNEL);
		if (!st)
			return;
		st->pcpu = alloc_percpu(struct fdo_port_ctr);
		if (!st->pcpu) {
			kfree(st);
			return;
		}

		cur = xa_cmpxchg(&fdo_port_stats_xa, ifindex, NULL, st,
				 GFP_KERNEL);
		if (xa_is_err(cur)) {
			fdo_port_stats_free(st);
			return;
		}
		if (cur) {	/* lost a concurrent create: use theirs */
			fdo_port_stats_free(st);
			st = cur;
		}
	}

	/* One preempt-off section with plain stores: this CPU's slot has no other
	 * writer, and this_cpu_add() is an LL/SC loop per counter on the A72
	 * (11.7 % of busy CPU at 131,072 flows, image 0328). WRITE_ONCE keeps each
	 * 64-bit store whole for fdo_port_stats_sum() on other CPUs. */
	c = get_cpu_ptr(st->pcpu);
	WRITE_ONCE(c->rx_packets, c->rx_packets + rx_packets);
	WRITE_ONCE(c->rx_bytes, c->rx_bytes + rx_bytes);
	WRITE_ONCE(c->tx_packets, c->tx_packets + tx_packets);
	WRITE_ONCE(c->tx_bytes, c->tx_bytes + tx_bytes);
	put_cpu_ptr(st->pcpu);
}

void fdo_port_stats_zero(int ifindex)
{
	struct fdo_port_stats *st;
	struct fdo_port_ctr sum;

	if (ifindex <= 0)
		return;

	st = xa_load(&fdo_port_stats_xa, ifindex);
	if (!st)
		return;

	fdo_port_stats_sum(st, &sum);
	WRITE_ONCE(st->base.rx_packets, sum.rx_packets);
	WRITE_ONCE(st->base.rx_bytes, sum.rx_bytes);
	WRITE_ONCE(st->base.tx_packets, sum.tx_packets);
	WRITE_ONCE(st->base.tx_bytes, sum.tx_bytes);
}

/* A reader racing a zero can see the new baseline before the sum catches up. */
static u64 fdo_port_ctr_delta(u64 sum, u64 base)
{
	return sum > base ? sum - base : 0;
}

void fdo_port_stats_get(int ifindex, struct rtnl_link_stats64 *hw)
{
	struct fdo_port_stats *st;
	struct fdo_port_ctr sum;

	if (ifindex <= 0 || !hw)
		return;

	st = xa_load(&fdo_port_stats_xa, ifindex);
	if (!st)
		return;

	/* Add (never overwrite): the caller (dpaa_get_stats64) has already
	 * summed the software per-CPU counters into *hw. */
	fdo_port_stats_sum(st, &sum);
	hw->rx_packets += fdo_port_ctr_delta(sum.rx_packets, READ_ONCE(st->base.rx_packets));
	hw->rx_bytes   += fdo_port_ctr_delta(sum.rx_bytes, READ_ONCE(st->base.rx_bytes));
	hw->tx_packets += fdo_port_ctr_delta(sum.tx_packets, READ_ONCE(st->base.tx_packets));
	hw->tx_bytes   += fdo_port_ctr_delta(sum.tx_bytes, READ_ONCE(st->base.tx_bytes));
}

bool fdo_port_stats_present(int ifindex)
{
	return ifindex > 0 && xa_load(&fdo_port_stats_xa, ifindex) != NULL;
}

int fdo_stats_init(void)
{
	int i;

	for (i = 0; i < FDO_FALLBACK_REASON_NR; i++)
		atomic64_set(&fdo_fallback_cnt[i], 0);
	xa_init(&fdo_port_stats_xa);
	fdo_pr_dbg("stats: per-port offload counters initialised\n");
	return 0;
}

void fdo_stats_exit(void)
{
	struct fdo_port_stats *st = NULL;
	unsigned long idx;

	/* Safe: fdo_flow_offload_exit() unregisters the DPAA offload_stats
	 * hook (synchronize_rcu) before we are reached, so no reader can be
	 * inside fdo_port_stats_get(). */
	xa_for_each(&fdo_port_stats_xa, idx, st) {
		xa_erase(&fdo_port_stats_xa, idx);
		fdo_port_stats_free(st);
	}
	xa_destroy(&fdo_port_stats_xa);
	fdo_pr_dbg("stats: exit\n");
}
