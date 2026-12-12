/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * LS1046A Lynx 10G SerDes SGMII & XFI CDR/link recovery state machine.
 *
 * Register layout (LS1046A Reference Manual, Rev 3, Ch. 31, verified on
 * live LS1046A board silicon):
 *   SerDes1 CCSR: 0x01EA0000 (size 0x2000, big-endian 32-bit)
 *   SerDes2 CCSR: 0x01EB0000 (size 0x2000, big-endian 32-bit)
 *   Per-lane block (lanes A..D = 0..3): offset 0x800 + lane * 0x40
 *     +0x00 LNaGCR0: bit 22 = RRST (active-low RX reset; 1=run, 0=reset)
 *                    bit 21 = TRST (active-low TX reset; 1=run, 0=reset)
 *                    bit 20 = RX_PD (1=powered down)
 *                    bits 11:7 = PROTS (0x01 = SGMII/1000BASE-X/KX/QSGMII,
 *                                       0x0a = XFI 10GBASE-R)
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
#define LYNX_10G_LNaGCR0_TRST		BIT(21)
#define LYNX_10G_LNaGCR0_LANE_RST	(LYNX_10G_LNaGCR0_RRST | LYNX_10G_LNaGCR0_TRST)
#define LYNX_10G_LNaGCR0_RX_PD		BIT(20)
#define LYNX_10G_LNaGCR0_PROTS_MASK	GENMASK(11, 7)
#define LYNX_10G_LNaGCR0_PROTS_SGMII	0x01U
#define LYNX_10G_LNaGCR0_PROTS_XFI	0x0aU

#define LYNX_10G_LNaTCSR3_CDR_LCK	BIT(27)

/* Timing constants matching LS1046ARM (>=50 ns RRST pulse) and NXP SDK */
#define LYNX_10G_CDR_CONFIRM_US		100U
#define LYNX_10G_CDR_RRST_PULSE_US	1U
#define LYNX_10G_CDR_POLL_SLEEP_US	50U
#define LYNX_10G_CDR_POLL_RETRIES	10U
#define LYNX_10G_CDR_MAX_BACKOFF_TICKS	30U

/*
 * Link-stuck trigger (#53, #54): a lane can keep CDR lock while SGMII AN /
 * PCS sync (#53) or 10GBASE-R PCS 64b/66b BLOCK_LOCK (#54) is wedged. Reset
 * the lane once the port has been up with live signal (copper PHY link on
 * SGMII, LNaTCSR3.CDR_LCK on XFI) but no MAC carrier for this many polls,
 * then back off (doubling, capped) while it stays stuck.
 */
#define LYNX_10G_LINK_STUCK_TICKS		5U
#define LYNX_10G_LINK_MAX_BACKOFF_TICKS		300U

/*
 * Carrier-flap storm trigger (#53, #54): as the Lynx 10G adaptive RX equalizer
 * (LNaRECR1) walks toward its rail before losing lock completely, transient
 * 8b/10b or 64b/66b errors latch PCS LSTATUS low; phylink drops carrier and
 * immediately re-resolves ~60-100 us later, thrashing RTNL/offload for hours
 * without staying down for LYNX_10G_LINK_STUCK_TICKS consecutive 1 Hz polls.
 * Pulse RRST|TRST if carrier_down_count rises by >= THRESHOLD within WINDOW
 * ticks while signal stays continuously present, with exponential backoff if
 * flapping persists (e.g. marginal physical media).
 */
#define LYNX_10G_LINK_FLAP_THRESHOLD		3U
#define LYNX_10G_LINK_FLAP_WINDOW_TICKS		120U
#define LYNX_10G_LINK_FLAP_SETTLE_TICKS		5U
#define LYNX_10G_LINK_FLAP_INIT_BACKOFF_TICKS	30U

enum lynx_10g_link_state {
	LYNX_10G_LINK_UNKNOWN = 0,	/* no MAC mapped, VPP-owned, or not sampled */
	LYNX_10G_LINK_NO_SIGNAL,	/* port down, copper PHY down, or XFI CDR unlocked */
	LYNX_10G_LINK_OK,		/* port up, signal present, MAC carrier up */
	LYNX_10G_LINK_STUCK,		/* port up, signal present, no MAC carrier */
};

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
	u64 link_resets;
	unsigned int link_stuck_ticks;
	unsigned int link_backoff_ticks;
	unsigned int link_backoff_remaining;
	u64 link_flaps;
	bool flap_seeded;
	u32 flap_base_downs;
	unsigned int flap_window_ticks;
	unsigned int flap_settle_ticks;
	unsigned int flap_backoff_ticks;
	unsigned int flap_backoff_remaining;
	u32 flap_last_downs;
	unsigned int flap_last_window;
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
	LYNX_10G_LINK_RESET,
	LYNX_10G_LINK_RECOVERED,
	LYNX_10G_LINK_FLAP_RESET,
	LYNX_10G_LINK_FLAP_RECOVERED,
};

static inline bool lynx_10g_lane_is_active_sgmii(u32 gcr0)
{
	if ((gcr0 & LYNX_10G_LNaGCR0_LANE_RST) != LYNX_10G_LNaGCR0_LANE_RST)
		return false;
	if (gcr0 & LYNX_10G_LNaGCR0_RX_PD)
		return false;
	return FIELD_GET(LYNX_10G_LNaGCR0_PROTS_MASK, gcr0) ==
	       LYNX_10G_LNaGCR0_PROTS_SGMII;
}

static inline bool lynx_10g_lane_is_active_xfi(u32 gcr0)
{
	if ((gcr0 & LYNX_10G_LNaGCR0_LANE_RST) != LYNX_10G_LNaGCR0_LANE_RST)
		return false;
	if (gcr0 & LYNX_10G_LNaGCR0_RX_PD)
		return false;
	return FIELD_GET(LYNX_10G_LNaGCR0_PROTS_MASK, gcr0) ==
	       LYNX_10G_LNaGCR0_PROTS_XFI;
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

static inline u8 lynx_10g_discover_xfi_lanes(const struct lynx_10g_cdr_ops *ops,
					     void *ctx)
{
	u8 mask = 0;
	unsigned int lane;

	for (lane = 0; lane < LYNX_10G_NUM_LANES; lane++) {
		u32 gcr0 = ops->read32(ctx, LYNX_10G_LNaGCR0(lane));

		if (lynx_10g_lane_is_active_xfi(gcr0))
			mask |= (u8)BIT(lane);
	}
	return mask;
}

/*
 * Verify right before pulsing RRST|TRST for link-stuck / flap recovery that
 * the lane is still an active SGMII lane or an active XFI lane with live
 * LNaTCSR3.CDR_LCK == 1 (empty SFP+ cages and disabled peers drop CDR_LCK to 0
 * and must never be touched).
 */
static inline bool lynx_10g_lane_can_link_reset(const struct lynx_10g_cdr_ops *ops,
						void *ctx, unsigned int lane,
						u32 *gcr0_out)
{
	u32 gcr0 = ops->read32(ctx, LYNX_10G_LNaGCR0(lane));

	*gcr0_out = gcr0;
	if (lynx_10g_lane_is_active_sgmii(gcr0))
		return true;
	if (!lynx_10g_lane_is_active_xfi(gcr0))
		return false;
	return !!(ops->read32(ctx, LYNX_10G_LNaTCSR3(lane)) &
		  LYNX_10G_LNaTCSR3_CDR_LCK);
}

static inline void lynx_10g_flap_rearm_settle(struct lynx_10g_lane_state *st)
{
	st->flap_seeded = false;
	st->flap_window_ticks = 0;
	st->flap_settle_ticks = LYNX_10G_LINK_FLAP_SETTLE_TICKS;
}

static inline void lynx_10g_flap_clear_all(struct lynx_10g_lane_state *st)
{
	st->flap_seeded = false;
	st->flap_window_ticks = 0;
	st->flap_settle_ticks = 0;
	st->flap_backoff_ticks = 0;
	st->flap_backoff_remaining = 0;
}

/*
 * Pulse active-low LNaGCR0.RRST and TRST together (NXP lynx_10g_lane_halt/
 * reset). RRST alone relocks the CDR but can leave the PHY's SGMII receiver
 * and the PCS autonegotiation stuck (#53). Preserve all other bits. Read back
 * after each write to flush posted MT_DEVICE_nGnRE writes before the >=50 ns
 * pulse and the caller's lock-poll window.
 */
static inline void lynx_10g_lane_reset_pulse(const struct lynx_10g_cdr_ops *ops,
					     void *ctx, unsigned int lane, u32 gcr0)
{
	ops->write32(ctx, LYNX_10G_LNaGCR0(lane), gcr0 & ~LYNX_10G_LNaGCR0_LANE_RST);
	(void)ops->read32(ctx, LYNX_10G_LNaGCR0(lane));
	ops->sleep_us(ctx, LYNX_10G_CDR_RRST_PULSE_US,
		      LYNX_10G_CDR_RRST_PULSE_US * 2U);
	ops->write32(ctx, LYNX_10G_LNaGCR0(lane), gcr0 | LYNX_10G_LNaGCR0_LANE_RST);
	(void)ops->read32(ctx, LYNX_10G_LNaGCR0(lane));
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

	lynx_10g_lane_reset_pulse(ops, ctx, lane, gcr0);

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

/*
 * Link-stuck and carrier-flap storm poll for a mapped SGMII or XFI lane whose
 * SGMII CDR poll took no action this tick.
 */
static inline enum lynx_10g_cdr_action
lynx_10g_link_poll_lane_sample(const struct lynx_10g_cdr_ops *ops, void *ctx,
			       unsigned int lane, struct lynx_10g_lane_state *st,
			       enum lynx_10g_link_state link, u32 carrier_downs)
{
	u32 gcr0, delta_downs;

	if (lane >= LYNX_10G_NUM_LANES || link == LYNX_10G_LINK_UNKNOWN)
		return LYNX_10G_CDR_NONE;

	if (link == LYNX_10G_LINK_NO_SIGNAL) {
		st->link_stuck_ticks = 0;
		st->link_backoff_ticks = 0;
		st->link_backoff_remaining = 0;
		lynx_10g_flap_clear_all(st);
		return LYNX_10G_CDR_NONE;
	}

	if (link == LYNX_10G_LINK_OK) {
		st->link_stuck_ticks = 0;
		if (st->link_backoff_ticks != 0) {
			st->link_backoff_ticks = 0;
			st->link_backoff_remaining = 0;
			lynx_10g_flap_rearm_settle(st);
			return LYNX_10G_LINK_RECOVERED;
		}

		if (st->flap_backoff_remaining) {
			st->flap_backoff_remaining--;
			return LYNX_10G_CDR_BACKOFF;
		}

		if (st->flap_settle_ticks) {
			st->flap_settle_ticks--;
			return LYNX_10G_CDR_NONE;
		}

		if (!st->flap_seeded) {
			st->flap_seeded = true;
			st->flap_base_downs = carrier_downs;
			st->flap_window_ticks = 0;
			return LYNX_10G_CDR_NONE;
		}

		delta_downs = carrier_downs - st->flap_base_downs;
		st->flap_window_ticks++;

		if (delta_downs >= LYNX_10G_LINK_FLAP_THRESHOLD) {
			if (!lynx_10g_lane_can_link_reset(ops, ctx, lane, &gcr0))
				return LYNX_10G_CDR_NONE;

			lynx_10g_lane_reset_pulse(ops, ctx, lane, gcr0);
			st->link_resets++;
			st->link_flaps++;
			st->flap_last_downs = delta_downs;
			st->flap_last_window = st->flap_window_ticks;

			if (!st->flap_backoff_ticks)
				st->flap_backoff_ticks = LYNX_10G_LINK_FLAP_INIT_BACKOFF_TICKS;
			else if (st->flap_backoff_ticks * 2U < LYNX_10G_LINK_MAX_BACKOFF_TICKS)
				st->flap_backoff_ticks *= 2U;
			else
				st->flap_backoff_ticks = LYNX_10G_LINK_MAX_BACKOFF_TICKS;
			st->flap_backoff_remaining = st->flap_backoff_ticks;
			lynx_10g_flap_rearm_settle(st);
			return LYNX_10G_LINK_FLAP_RESET;
		}

		if (st->flap_window_ticks >= LYNX_10G_LINK_FLAP_WINDOW_TICKS) {
			bool was_flap_reset = st->flap_backoff_ticks != 0;

			st->flap_backoff_ticks = 0;
			st->flap_base_downs = carrier_downs;
			st->flap_window_ticks = 0;
			return was_flap_reset ? LYNX_10G_LINK_FLAP_RECOVERED : LYNX_10G_CDR_NONE;
		}

		return LYNX_10G_CDR_NONE;
	}

	/* link == LYNX_10G_LINK_STUCK */
	if (st->link_backoff_remaining) {
		st->link_backoff_remaining--;
		return LYNX_10G_CDR_BACKOFF;
	}

	if (st->link_stuck_ticks < LYNX_10G_LINK_STUCK_TICKS) {
		st->link_stuck_ticks++;
		if (st->link_stuck_ticks < LYNX_10G_LINK_STUCK_TICKS)
			return LYNX_10G_CDR_NONE;
	}

	if (!lynx_10g_lane_can_link_reset(ops, ctx, lane, &gcr0))
		return LYNX_10G_CDR_NONE;

	lynx_10g_lane_reset_pulse(ops, ctx, lane, gcr0);
	st->link_resets++;

	if (!st->link_backoff_ticks)
		st->link_backoff_ticks = LYNX_10G_LINK_STUCK_TICKS;
	else if (st->link_backoff_ticks * 2U < LYNX_10G_LINK_MAX_BACKOFF_TICKS)
		st->link_backoff_ticks *= 2U;
	else
		st->link_backoff_ticks = LYNX_10G_LINK_MAX_BACKOFF_TICKS;
	st->link_backoff_remaining = st->link_backoff_ticks;
	lynx_10g_flap_rearm_settle(st);

	return LYNX_10G_LINK_RESET;
}

static inline enum lynx_10g_cdr_action
lynx_10g_link_poll_lane(const struct lynx_10g_cdr_ops *ops, void *ctx,
			unsigned int lane, struct lynx_10g_lane_state *st,
			enum lynx_10g_link_state link)
{
	return lynx_10g_link_poll_lane_sample(ops, ctx, lane, st, link, 0);
}

#endif /* _PHY_FSL_LYNX_10G_CDR_H */
