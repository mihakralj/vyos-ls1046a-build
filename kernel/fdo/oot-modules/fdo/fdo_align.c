// SPDX-License-Identifier: GPL-2.0
/*
 * FDO adaptive RX alignment (2026-11-08).
 *
 * FMan falls behind -- mEMAC RX FIFO overflow on every port at once -- when
 * offloaded frames leave at a start address that is not 8-byte aligned. RX
 * data lands at 256, so a length-neutral edit (routed, NAT, VLAN translate,
 * PPPoE +-8 B) stays aligned while a single VLAN POP or PUSH (+-4 B) does not:
 * vlan-port bidir ran 13.1 Gbit/s with ~355k rdrp per port against ~17 for
 * the others (.185, image 2026.11.07-2039). With the RX start margin at 260,
 * POP lands at 264 and PUSH at 256 and the drops go to zero -- and the
 * length-neutral classes collapse instead. One margin per RX port cannot
 * serve both, so each port follows its offloaded byte mix:
 *
 *   class A (edit length change == 0 mod 8) -> margin 256
 *   class B (edit length change == 4 mod 8) -> margin 260
 *
 * Bytes are the per-poll hardware deltas fdo_fe_flow_refresh_hw_stats()
 * already computes, attributed to the flow's ingress BMI port. Every
 * FDO_ALIGN_PERIOD (2 s) the worker switches a port when it carried at least
 * FDO_ALIGN_MIN_BYTES (misalignment only costs near line rate, and 1G ports
 * such as eth0 never reach it) and the other class outweighed the current
 * one FDO_ALIGN_RATIO times, for FDO_ALIGN_STREAK windows in a row; windows
 * below the floor (idle, or no stats poll landed yet) neither count nor reset.
 * A switch takes ~4-8 s including the 1-4 s flowtable stats lag. A switch
 * quiesces the RX port for microseconds (F-308 fman_port_set_rx_start_margin).
 * align_adaptive=N restores 256 everywhere; module exit does the same.
 *
 * Margin 260 only on ports whose frames fit one RX buffer (2026-11-08, .185,
 * image 2054): at 260 every frame that needs a second buffer (> ~3.5 KB,
 * scatter-gather) was lost on the port -- routed, VLAN and vlan-port, v4 and
 * v6 -- while 3000 B frames passed and margin 256 carries MTU 9000. So a port
 * whose netdev MTU exceeds FDO_ALIGN_B_MAX_MTU stays at 256 (it pays the
 * misaligned +-4 B DMA cost instead of dropping frames), and a port at 260
 * whose MTU is raised past it goes back to 256 within one period.
 */
#include <linux/atomic.h>
#include <linux/moduleparam.h>
#include <linux/netdevice.h>
#include <linux/rtnetlink.h>
#include <linux/workqueue.h>

#include "include/fdo_internal.h"

struct fman_port;
struct fman_port *dpaa_get_rx_fman_port(struct net_device *dev);
u8 fman_port_get_id(struct fman_port *port);
int fman_port_set_rx_start_margin(struct fman_port *port, u16 margin);	/* F-308 */

#define FDO_ALIGN_PORTS		64	/* BMI hard port ids */
#define FDO_ALIGN_PERIOD	(2 * HZ)
#define FDO_ALIGN_MIN_BYTES	(400ULL * 1000 * 1000)	/* per period: ~1.6 Gbit/s */
#define FDO_ALIGN_RATIO		2
#define FDO_ALIGN_STREAK	2
/* largest MTU proven single-buffer at margin 260 (3000 B DF pings passed, 4000 B
 * were lost). ponytail: measured bound; derive it from the RX pool size and
 * FMBM_REBM end margin if MTUs between 3000 and ~3500 matter. */
#define FDO_ALIGN_B_MAX_MTU	3000

static atomic64_t fdo_align_bytes[FDO_ALIGN_PORTS][2];
static u16 fdo_align_margin[FDO_ALIGN_PORTS];	/* 0 = never changed (256) */
static u8 fdo_align_streak[FDO_ALIGN_PORTS];
static bool fdo_align_on = true;
static bool fdo_align_running;
static void fdo_align_work_fn(struct work_struct *w);
static DECLARE_DELAYED_WORK(fdo_align_work, fdo_align_work_fn);

/* Edit class of a flow: 1 when its length change is 4 mod 8. */
static unsigned int fdo_align_class(u8 vlan_edit_flags)
{
	int delta = 0;

	if (vlan_edit_flags & FDO_VLANF_POP)
		delta += 4;
	if (vlan_edit_flags & FDO_VLANF_PUSH)
		delta -= 4;
	if (vlan_edit_flags & FDO_VLANF_PUSH2)
		delta -= 4;
	if (vlan_edit_flags & FDO_VLANF_PPPOE_STRIP)
		delta += 8;
	if (vlan_edit_flags & FDO_VLANF_PPPOE_INSERT)
		delta -= 8;
	return (delta & 7) == 4;
}

/*
 * Pure decision for one port and one window; kept free of kernel state so the
 * host harness (bin/test-ask-align.py) can drive it. Returns the margin to
 * program (equal to @cur when nothing changes) and updates *@streak.
 */
static u16 fdo_align_decide(u64 a, u64 b, u16 cur, u8 *streak)
{
	u16 want = cur;

	/* Too little traffic to judge (idle, or this window's stats polls have
	 * not landed yet): keep both the margin and the streak. */
	if (a + b < FDO_ALIGN_MIN_BYTES)
		return cur;
	if (cur == FDO_ALIGN_MARGIN_A && b > FDO_ALIGN_RATIO * a)
		want = FDO_ALIGN_MARGIN_B;
	else if (cur == FDO_ALIGN_MARGIN_B && a > FDO_ALIGN_RATIO * b)
		want = FDO_ALIGN_MARGIN_A;
	if (want == cur) {
		*streak = 0;
		return cur;
	}
	if (++*streak < FDO_ALIGN_STREAK)
		return cur;
	*streak = 0;
	return want;
}

/*
 * The margin a port may actually use: margin B only while its MTU keeps every
 * frame in one RX buffer. Pure, for the host harness.
 */
static u16 fdo_align_gate(u16 want, unsigned int mtu)
{
	return (want == FDO_ALIGN_MARGIN_B && mtu > FDO_ALIGN_B_MAX_MTU) ?
		FDO_ALIGN_MARGIN_A : want;
}

void fdo_align_account(u8 port_id, u8 vlan_edit_flags, u64 bytes)
{
	if (!bytes || port_id >= FDO_ALIGN_PORTS || !READ_ONCE(fdo_align_on))
		return;
	atomic64_add(bytes, &fdo_align_bytes[port_id][fdo_align_class(vlan_edit_flags)]);
}

/* RTNL held. The netdev and RX fman_port with BMI id @port_id, or NULL. */
static struct net_device *fdo_align_dev(u8 port_id, struct fman_port **portp)
{
	struct net_device *dev;

	for_each_netdev(&init_net, dev) {
		struct fman_port *port = dpaa_get_rx_fman_port(dev);

		if (port && fman_port_get_id(port) == port_id) {
			*portp = port;
			return dev;
		}
	}
	return NULL;
}

/* RTNL held. Programs @margin on the RX port with BMI id @port_id. */
static int fdo_align_apply(u8 port_id, u16 margin)
{
	struct fman_port *port;

	if (!fdo_align_dev(port_id, &port))
		return -ENODEV;
	return fman_port_set_rx_start_margin(port, margin);
}

static void fdo_align_set(u8 port_id, u16 margin, u64 a, u64 b)
{
	u16 cur = fdo_align_margin[port_id] ?: FDO_ALIGN_MARGIN_A;
	int err;

	err = fdo_align_apply(port_id, margin);
	if (err) {
		fdo_pr_warn("align: port 0x%02x margin %u -> %u failed: %d\n",
			    port_id, cur, margin, err);
		return;
	}
	fdo_align_margin[port_id] = margin;
	fdo_pr_info("align: port 0x%02x RX margin %u -> %u (window bytes: neutral %llu, +-4 %llu)\n",
		    port_id, cur, margin, a, b);
}

static void fdo_align_restore_all(void)
{
	unsigned int p;

	rtnl_lock();
	for (p = 0; p < FDO_ALIGN_PORTS; p++) {
		if (fdo_align_margin[p] && fdo_align_margin[p] != FDO_ALIGN_MARGIN_A)
			fdo_align_set(p, FDO_ALIGN_MARGIN_A, 0, 0);
		fdo_align_streak[p] = 0;
		atomic64_set(&fdo_align_bytes[p][0], 0);
		atomic64_set(&fdo_align_bytes[p][1], 0);
	}
	rtnl_unlock();
}

static void fdo_align_work_fn(struct work_struct *w)
{
	unsigned int p;

	if (!READ_ONCE(fdo_align_on)) {
		fdo_align_restore_all();
		return;		/* re-armed by the param setter */
	}
	rtnl_lock();
	for (p = 0; p < FDO_ALIGN_PORTS; p++) {
		u64 a = atomic64_xchg(&fdo_align_bytes[p][0], 0);
		u64 b = atomic64_xchg(&fdo_align_bytes[p][1], 0);
		u16 cur = fdo_align_margin[p] ?: FDO_ALIGN_MARGIN_A;
		u16 want = fdo_align_decide(a, b, cur, &fdo_align_streak[p]);
		struct fman_port *port;
		struct net_device *dev;

		/* the MTU gate also pulls a 260 port back after an MTU increase */
		if (want == FDO_ALIGN_MARGIN_B || cur == FDO_ALIGN_MARGIN_B) {
			dev = fdo_align_dev(p, &port);
			if (dev)
				want = fdo_align_gate(want, READ_ONCE(dev->mtu));
		}
		if (want != cur)
			fdo_align_set(p, want, a, b);
	}
	rtnl_unlock();
	if (READ_ONCE(fdo_align_running))
		queue_delayed_work(fdo_ctrl_wq, &fdo_align_work, FDO_ALIGN_PERIOD);
}

static int fdo_align_on_set(const char *val, const struct kernel_param *kp)
{
	int err = param_set_bool(val, kp);

	if (!err && try_module_get(THIS_MODULE)) {
		if (READ_ONCE(fdo_align_running))
			mod_delayed_work(fdo_ctrl_wq, &fdo_align_work, 0);
		module_put(THIS_MODULE);
	}
	return err;
}

static const struct kernel_param_ops fdo_align_on_ops = {
	.set = fdo_align_on_set,
	.get = param_get_bool,
};
module_param_cb(align_adaptive, &fdo_align_on_ops, &fdo_align_on, 0644);
MODULE_PARM_DESC(align_adaptive,
		 "Adapt each RX port's buffer start margin (256/260) to its offloaded edit mix so +-4 B VLAN POP/PUSH frames stay 8-byte aligned (default Y; N restores 256)");

static int fdo_align_ports_get(char *buf, const struct kernel_param *kp)
{
	int n = 0;
	unsigned int p;

	for (p = 0; p < FDO_ALIGN_PORTS; p++)
		if (fdo_align_margin[p])
			n += sysfs_emit_at(buf, n, "0x%02x=%u ", p, fdo_align_margin[p]);
	return n + sysfs_emit_at(buf, n, "\n");
}

/* Read-only, but parse_args() calls ->set for "fdo.align_ports=" on a command line. */
static int fdo_align_ports_set(const char *val, const struct kernel_param *kp)
{
	return -EPERM;
}

static const struct kernel_param_ops fdo_align_ports_ops = {
	.set = fdo_align_ports_set,
	.get = fdo_align_ports_get,
};
module_param_cb(align_ports, &fdo_align_ports_ops, NULL, 0444);
MODULE_PARM_DESC(align_ports, "RX ports whose margin the adaptive alignment has set (port=margin)");

void fdo_align_start(void)
{
	WRITE_ONCE(fdo_align_running, true);
	queue_delayed_work(fdo_ctrl_wq, &fdo_align_work, FDO_ALIGN_PERIOD);
}

void fdo_align_stop(void)
{
	WRITE_ONCE(fdo_align_running, false);
	cancel_delayed_work_sync(&fdo_align_work);
	fdo_align_restore_all();
}
