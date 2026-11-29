/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * LS1046A Lynx 10G SerDes SGMII CDR-lock recovery state machine.
 *
 * Register layout (LS1046A Reference Manual, Rev 3, Ch. 31, verified on
 * live Mono Gateway DK silicon):
 *   SerDes1 CCSR: 0x01EA0000 (size 0x2000, big-endian 32-bit)
 *   SerDes2 CCSR: 0x01EB0000 (size 0x2000, big-endian 32-bit)
 *   Per-lane block (lanes A..D = 0..3): offset 0x800 + lane * 0x40
 *     +0x00 LNaGCR0: bit 22 = RRST (active-low RX reset; 1=run, 0=reset)
 *                    bit 20 = RX_PD (1=powered down)
 *                    bits 11:7 = PROTS (0x01 = SGMII/1000BASE-X/KX/QSGMII)
 *     +0x14 LNaRECR1: RX equalizer control/status (diagnostic snapshot)
 *     +0x30 LNaTCSR0: test control/status 0 (diagnostic snapshot)
 *     +0x34 LNaTCSR1: test control/status 1 (diagnostic snapshot)
 *     +0x3C LNaTCSR3: bit 27 = CDR_LCK (1=CDR locked, 0=unlocked)
 *
 * Shared between the in-kernel platform driver and host C behavioral tests.
 */
#ifndef _PHY_FSL_LYNX_10G_CDR_H
#define _PHY_FSL_LYNX_10G_CDR_H

#define LYNX_10G_NUM_LANES		4U
#define LYNX_10G_MIN_REG_SIZE		0x900U

#define LYNX_10G_LANE_BASE(lane)	(0x800U + (u32)(lane) * 0x40U)
#define LYNX_10G_LN_GCR0		0x00U
#define LYNX_10G_LN_RECR1		0x14U
#define LYNX_10G_LN_TCSR0		0x30U
#define LYNX_10G_LN_TCSR1		0x34U
#define LYNX_10G_LN_TCSR3		0x3CU

#define LYNX_10G_LNaGCR0(lane)		(LYNX_10G_LANE_BASE(lane) + LYNX_10G_LN_GCR0)
#define LYNX_10G_LNaRECR1(lane)		(LYNX_10G_LANE_BASE(lane) + LYNX_10G_LN_RECR1)
#define LYNX_10G_LNaTCSR0(lane)		(LYNX_10G_LANE_BASE(lane) + LYNX_10G_LN_TCSR0)
#define LYNX_10G_LNaTCSR1(lane)		(LYNX_10G_LANE_BASE(lane) + LYNX_10G_LN_TCSR1)
#define LYNX_10G_LNaTCSR3(lane)		(LYNX_10G_LANE_BASE(lane) + LYNX_10G_LN_TCSR3)

#define LYNX_10G_LNaGCR0_RRST		BIT(22)
#define LYNX_10G_LNaGCR0_RX_PD		BIT(20)
#define LYNX_10G_LNaGCR0_PROTS_MASK	GENMASK(11, 7)
#define LYNX_10G_LNaGCR0_PROTS_SGMII	0x01U

#define LYNX_10G_LNaTCSR3_CDR_LCK	BIT(27)

/* Timing constants matching LS1046ARM (>=50 ns RRST pulse) and NXP SDK */
#define LYNX_10G_CDR_CONFIRM_US		100U
#define LYNX_10G_CDR_RRST_PULSE_US	1U
#define LYNX_10G_CDR_POLL_SLEEP_US	50U
#define LYNX_10G_CDR_POLL_RETRIES	10U
#define LYNX_10G_CDR_MAX_BACKOFF_TICKS	30U

struct lynx_10g_cdr_ops {
	u32 (*read32)(void *ctx, u32 off);
	void (*write32)(void *ctx, u32 off, u32 val);
	void (*sleep_us)(void *ctx, unsigned int min_us, unsigned int max_us);
};

struct lynx_10g_lane_state {
	u64 resets;
	u64 relock_ok;
	u64 relock_fail;
	u64 glitches;
	unsigned int backoff_ticks;
	unsigned int backoff_remaining;
	bool unlocked_logged;
};

struct lynx_10g_cdr_event {
	u32 gcr0;
	u32 recr1_before;
	u32 tcsr0_before;
	u32 tcsr1_before;
	u32 tcsr3_before;
	u32 tcsr3_after;
};

enum lynx_10g_cdr_action {
	LYNX_10G_CDR_NONE = 0,
	LYNX_10G_CDR_GLITCH,
	LYNX_10G_CDR_BACKOFF,
	LYNX_10G_CDR_RELOCKED,
	LYNX_10G_CDR_RELOCK_FAILED,
	LYNX_10G_CDR_PASSIVE_RECOVERY,
};

static inline bool lynx_10g_lane_is_active_sgmii(u32 gcr0)
{
	if (!(gcr0 & LYNX_10G_LNaGCR0_RRST))
		return false;
	if (gcr0 & LYNX_10G_LNaGCR0_RX_PD)
		return false;
	return FIELD_GET(LYNX_10G_LNaGCR0_PROTS_MASK, gcr0) ==
	       LYNX_10G_LNaGCR0_PROTS_SGMII;
}

static inline u8 lynx_10g_discover_sgmii_lanes(const struct lynx_10g_cdr_ops *ops,
					       void *ctx)
{
	u8 mask = 0;
	unsigned int lane;

	for (lane = 0; lane < LYNX_10G_NUM_LANES; lane++) {
		u32 gcr0 = ops->read32(ctx, LYNX_10G_LNaGCR0(lane));

		if (lynx_10g_lane_is_active_sgmii(gcr0))
			mask |= (u8)BIT(lane);
	}
	return mask;
}

static inline enum lynx_10g_cdr_action
lynx_10g_cdr_poll_lane(const struct lynx_10g_cdr_ops *ops, void *ctx,
		       unsigned int lane, struct lynx_10g_lane_state *st,
		       struct lynx_10g_cdr_event *ev)
{
	u32 gcr0, tcsr3;
	unsigned int tries;

	if (lane >= LYNX_10G_NUM_LANES)
		return LYNX_10G_CDR_NONE;

	gcr0 = ops->read32(ctx, LYNX_10G_LNaGCR0(lane));
	if (!lynx_10g_lane_is_active_sgmii(gcr0))
		return LYNX_10G_CDR_NONE;

	tcsr3 = ops->read32(ctx, LYNX_10G_LNaTCSR3(lane));
	if (tcsr3 & LYNX_10G_LNaTCSR3_CDR_LCK) {
		if (st->backoff_ticks) {
			st->backoff_ticks = 0;
			st->backoff_remaining = 0;
			ev->tcsr3_after = tcsr3;
			return LYNX_10G_CDR_PASSIVE_RECOVERY;
		}
		return LYNX_10G_CDR_NONE;
	}

	if (st->backoff_remaining) {
		st->backoff_remaining--;
		return LYNX_10G_CDR_BACKOFF;
	}

	/* Filter sub-100 us transient glitches before resetting RX CDR */
	ops->sleep_us(ctx, LYNX_10G_CDR_CONFIRM_US, LYNX_10G_CDR_CONFIRM_US + 50U);

	tcsr3 = ops->read32(ctx, LYNX_10G_LNaTCSR3(lane));
	if (tcsr3 & LYNX_10G_LNaTCSR3_CDR_LCK) {
		if (st->backoff_ticks) {
			st->backoff_ticks = 0;
			st->backoff_remaining = 0;
			ev->tcsr3_after = tcsr3;
			return LYNX_10G_CDR_PASSIVE_RECOVERY;
		}
		st->glitches++;
		return LYNX_10G_CDR_GLITCH;
	}

	/* Re-verify lane is still an active SGMII lane right before writing */
	gcr0 = ops->read32(ctx, LYNX_10G_LNaGCR0(lane));
	if (!lynx_10g_lane_is_active_sgmii(gcr0))
		return LYNX_10G_CDR_NONE;

	ev->gcr0 = gcr0;
	ev->recr1_before = ops->read32(ctx, LYNX_10G_LNaRECR1(lane));
	ev->tcsr0_before = ops->read32(ctx, LYNX_10G_LNaTCSR0(lane));
	ev->tcsr1_before = ops->read32(ctx, LYNX_10G_LNaTCSR1(lane));
	ev->tcsr3_before = tcsr3;

	/*
	 * Pulse active-low LNaGCR0.RRST (BIT(22)) while preserving all other
	 * bits. Read back after each write to flush posted MT_DEVICE_nGnRE
	 * writes before the minimum >=50 ns pulse delay and lock-poll window.
	 */
	ops->write32(ctx, LYNX_10G_LNaGCR0(lane), gcr0 & ~LYNX_10G_LNaGCR0_RRST);
	(void)ops->read32(ctx, LYNX_10G_LNaGCR0(lane));
	ops->sleep_us(ctx, LYNX_10G_CDR_RRST_PULSE_US,
		      LYNX_10G_CDR_RRST_PULSE_US * 2U);
	ops->write32(ctx, LYNX_10G_LNaGCR0(lane), gcr0 | LYNX_10G_LNaGCR0_RRST);
	(void)ops->read32(ctx, LYNX_10G_LNaGCR0(lane));

	st->resets++;

	/* Poll LNaTCSR3.CDR_LCK up to 500 us */
	tcsr3 = 0;
	for (tries = 0; tries < LYNX_10G_CDR_POLL_RETRIES; tries++) {
		ops->sleep_us(ctx, LYNX_10G_CDR_POLL_SLEEP_US,
			      LYNX_10G_CDR_POLL_SLEEP_US * 2U);
		tcsr3 = ops->read32(ctx, LYNX_10G_LNaTCSR3(lane));
		if (tcsr3 & LYNX_10G_LNaTCSR3_CDR_LCK)
			break;
	}
	ev->tcsr3_after = tcsr3;

	if (tcsr3 & LYNX_10G_LNaTCSR3_CDR_LCK) {
		st->relock_ok++;
		st->backoff_ticks = 0;
		st->backoff_remaining = 0;
		return LYNX_10G_CDR_RELOCKED;
	}

	st->relock_fail++;
	if (!st->backoff_ticks)
		st->backoff_ticks = 1U;
	else if (st->backoff_ticks * 2U < LYNX_10G_CDR_MAX_BACKOFF_TICKS)
		st->backoff_ticks *= 2U;
	else
		st->backoff_ticks = LYNX_10G_CDR_MAX_BACKOFF_TICKS;
	st->backoff_remaining = st->backoff_ticks;

	return LYNX_10G_CDR_RELOCK_FAILED;
}

#endif /* _PHY_FSL_LYNX_10G_CDR_H */
