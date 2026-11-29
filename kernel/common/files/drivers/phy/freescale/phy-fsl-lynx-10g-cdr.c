// SPDX-License-Identifier: GPL-2.0-only
/*
 * Freescale LS1046A Lynx 10G SerDes SGMII CDR-lock recovery watchdog.
 *
 * Mainline Linux lacks a Lynx 10G SerDes driver for LS1046A. Under extended
 * uptime (especially after warm reboots), an SGMII lane's RX CDR can lose
 * lock (LNaTCSR3.CDR_LCK clears, LNaRECR1 rails to 0x1F) and silently drop
 * RX frames indefinitely even while copper link remains up. Neither PHY
 * SGMII re-AN nor FMan PCS reset clears the SerDes RX CDR; pulsing active-low
 * LNaGCR0.RRST (BIT(22)) for >=50 ns restores CDR lock immediately (matching
 * NXP SDK phy-fsl-lynx-10g.c lynx_10g_cdr_lock_check()).
 *
 * This driver binds directly to the SerDes CCSR nodes (0x01EA0000 / 0x01EB0000)
 * without registering a generic PHY provider, so FMan mEMAC never calls
 * phy_power_off() or alters RCW lane configuration. Only active SGMII lanes
 * (PROTS==0x01, RRST==1, RX_PD==0) are monitored; PCIe, XFI, and powered-down
 * lanes are never touched.
 */

#include <linux/bitfield.h>
#include <linux/bits.h>
#include <linux/delay.h>
#include <linux/device.h>
#include <linux/io.h>
#include <linux/jiffies.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/sysfs.h>
#include <linux/workqueue.h>

#include "phy-fsl-lynx-10g-cdr.h"

#define LYNX_10G_CDR_DEFAULT_POLL_MS	1000U
#define LYNX_10G_CDR_MIN_POLL_MS	100U
#define LYNX_10G_CDR_MAX_POLL_MS	60000U

static bool enabled = true;
module_param(enabled, bool, 0644);
MODULE_PARM_DESC(enabled, "Enable periodic LS1046A SGMII CDR-lock watchdog (default: true)");

static unsigned int poll_ms = LYNX_10G_CDR_DEFAULT_POLL_MS;
module_param(poll_ms, uint, 0644);
MODULE_PARM_DESC(poll_ms, "CDR-lock poll interval in milliseconds (100..60000, default: 1000)");

struct lynx_10g_cdr_priv {
	struct device *dev;
	void __iomem *base;
	bool little_endian;
	u8 lane_mask;
	struct mutex lock;
	struct delayed_work cdr_work;
	struct lynx_10g_lane_state lanes[LYNX_10G_NUM_LANES];
};

static u32 lynx_10g_mmio_read32(void *ctx, u32 off)
{
	struct lynx_10g_cdr_priv *priv = ctx;

	if (priv->little_endian)
		return ioread32(priv->base + off);
	return ioread32be(priv->base + off);
}

static void lynx_10g_mmio_write32(void *ctx, u32 off, u32 val)
{
	struct lynx_10g_cdr_priv *priv = ctx;

	if (priv->little_endian)
		iowrite32(val, priv->base + off);
	else
		iowrite32be(val, priv->base + off);
}

static void lynx_10g_mmio_sleep_us(void *ctx, unsigned int min_us,
				   unsigned int max_us)
{
	usleep_range(min_us, max_us);
}

static const struct lynx_10g_cdr_ops lynx_10g_mmio_ops = {
	.read32   = lynx_10g_mmio_read32,
	.write32  = lynx_10g_mmio_write32,
	.sleep_us = lynx_10g_mmio_sleep_us,
};

static unsigned int lynx_10g_poll_interval_ms(void)
{
	unsigned int ms = READ_ONCE(poll_ms);

	if (ms < LYNX_10G_CDR_MIN_POLL_MS)
		return LYNX_10G_CDR_MIN_POLL_MS;
	if (ms > LYNX_10G_CDR_MAX_POLL_MS)
		return LYNX_10G_CDR_MAX_POLL_MS;
	return ms;
}

static void lynx_10g_cdr_work_fn(struct work_struct *work)
{
	struct lynx_10g_cdr_priv *priv =
		container_of(work, struct lynx_10g_cdr_priv, cdr_work.work);
	unsigned int lane;

	if (READ_ONCE(enabled)) {
		mutex_lock(&priv->lock);
		for (lane = 0; lane < LYNX_10G_NUM_LANES; lane++) {
			struct lynx_10g_lane_state *st = &priv->lanes[lane];
			struct lynx_10g_cdr_event ev = {};
			enum lynx_10g_cdr_action act;

			if (!(priv->lane_mask & BIT(lane)))
				continue;

			act = lynx_10g_cdr_poll_lane(&lynx_10g_mmio_ops, priv,
						     lane, st, &ev);
			switch (act) {
			case LYNX_10G_CDR_RELOCKED:
				st->unlocked_logged = false;
				dev_warn_ratelimited(priv->dev,
					"lane %c: SGMII CDR lock lost (RECR1=0x%08x TCSR3=0x%08x), RRST pulse restored lock (TCSR3=0x%08x, total=%llu)\n",
					'A' + lane, ev.recr1_before,
					ev.tcsr3_before, ev.tcsr3_after,
					st->relock_ok);
				break;
			case LYNX_10G_CDR_RELOCK_FAILED:
				if (!st->unlocked_logged) {
					st->unlocked_logged = true;
					dev_warn_ratelimited(priv->dev,
						"lane %c: SGMII CDR lock lost (RECR1=0x%08x TCSR3=0x%08x), RRST pulse did not relock (TCSR3=0x%08x), backing off\n",
						'A' + lane, ev.recr1_before,
						ev.tcsr3_before,
						ev.tcsr3_after);
				}
				break;
			case LYNX_10G_CDR_PASSIVE_RECOVERY:
				if (st->unlocked_logged) {
					st->unlocked_logged = false;
					dev_info(priv->dev,
						"lane %c: SGMII CDR lock recovered passively (TCSR3=0x%08x)\n",
						'A' + lane, ev.tcsr3_after);
				}
				break;
			default:
				break;
			}
		}
		mutex_unlock(&priv->lock);
	}

	queue_delayed_work(system_power_efficient_wq, &priv->cdr_work,
			   msecs_to_jiffies(lynx_10g_poll_interval_ms()));
}

static ssize_t status_show(struct device *dev, struct device_attribute *attr,
			   char *buf)
{
	struct lynx_10g_cdr_priv *priv = dev_get_drvdata(dev);
	unsigned int lane;
	int len = 0;

	mutex_lock(&priv->lock);
	for (lane = 0; lane < LYNX_10G_NUM_LANES; lane++) {
		u32 gcr0 = lynx_10g_mmio_read32(priv, LYNX_10G_LNaGCR0(lane));
		u32 recr1 = lynx_10g_mmio_read32(priv, LYNX_10G_LNaRECR1(lane));
		u32 tcsr0 = lynx_10g_mmio_read32(priv, LYNX_10G_LNaTCSR0(lane));
		u32 tcsr1 = lynx_10g_mmio_read32(priv, LYNX_10G_LNaTCSR1(lane));
		u32 tcsr3 = lynx_10g_mmio_read32(priv, LYNX_10G_LNaTCSR3(lane));
		const struct lynx_10g_lane_state *st = &priv->lanes[lane];

		len += sysfs_emit_at(buf, len,
			"lane %c: mon=%u sgmii=%u gcr0=0x%08x recr1=0x%08x tcsr0=0x%08x tcsr1=0x%08x tcsr3=0x%08x cdr_lck=%u resets=%llu ok=%llu fail=%llu glitches=%llu backoff=%u\n",
			'A' + lane,
			!!(priv->lane_mask & BIT(lane)),
			lynx_10g_lane_is_active_sgmii(gcr0),
			gcr0, recr1, tcsr0, tcsr1, tcsr3,
			!!(tcsr3 & LYNX_10G_LNaTCSR3_CDR_LCK),
			st->resets, st->relock_ok, st->relock_fail,
			st->glitches, st->backoff_ticks);
	}
	mutex_unlock(&priv->lock);

	return len;
}
static DEVICE_ATTR_RO(status);

static struct attribute *lynx_10g_cdr_attrs[] = {
	&dev_attr_status.attr,
	NULL,
};

static const struct attribute_group lynx_10g_cdr_attr_group = {
	.attrs = lynx_10g_cdr_attrs,
};

static void lynx_10g_cdr_stop_work(void *data)
{
	struct lynx_10g_cdr_priv *priv = data;

	disable_delayed_work_sync(&priv->cdr_work);
}

static int lynx_10g_cdr_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct lynx_10g_cdr_priv *priv;
	struct resource *res;
	char lanes_str[16];
	unsigned int lane;
	int pos = 0, ret;

	priv = devm_kzalloc(dev, sizeof(*priv), GFP_KERNEL);
	if (!priv)
		return -ENOMEM;

	priv->dev = dev;
	priv->little_endian = of_property_read_bool(dev->of_node, "little-endian");
	mutex_init(&priv->lock);
	INIT_DELAYED_WORK(&priv->cdr_work, lynx_10g_cdr_work_fn);

	priv->base = devm_platform_get_and_ioremap_resource(pdev, 0, &res);
	if (IS_ERR(priv->base))
		return PTR_ERR(priv->base);

	if (resource_size(res) < LYNX_10G_MIN_REG_SIZE) {
		resource_size_t size = resource_size(res);

		dev_err(dev, "SerDes register window too small (%pa < 0x%x)\n",
			&size, LYNX_10G_MIN_REG_SIZE);
		return -EINVAL;
	}

	priv->lane_mask = lynx_10g_discover_sgmii_lanes(&lynx_10g_mmio_ops, priv);
	platform_set_drvdata(pdev, priv);

	ret = devm_add_action_or_reset(dev, lynx_10g_cdr_stop_work, priv);
	if (ret)
		return ret;

	ret = devm_device_add_group(dev, &lynx_10g_cdr_attr_group);
	if (ret)
		return ret;

	if (!priv->lane_mask) {
		dev_info(dev, "no active SGMII lanes detected; CDR watchdog idle\n");
		return 0;
	}

	for (lane = 0; lane < LYNX_10G_NUM_LANES; lane++) {
		if (!(priv->lane_mask & BIT(lane)))
			continue;
		pos += scnprintf(lanes_str + pos, sizeof(lanes_str) - pos,
				 "%s%c", pos ? "," : "", 'A' + lane);
	}

	dev_info(dev, "monitoring SGMII lanes 0x%02x (%s) every %u ms\n",
		 priv->lane_mask, lanes_str, lynx_10g_poll_interval_ms());

	queue_delayed_work(system_power_efficient_wq, &priv->cdr_work,
			   msecs_to_jiffies(lynx_10g_poll_interval_ms()));

	return 0;
}

static const struct of_device_id lynx_10g_cdr_of_match[] = {
	{ .compatible = "fsl,ls1046a-serdes1" },
	{ .compatible = "fsl,ls1046a-serdes2" },
	{ /* sentinel */ }
};
MODULE_DEVICE_TABLE(of, lynx_10g_cdr_of_match);

static struct platform_driver lynx_10g_cdr_driver = {
	.probe = lynx_10g_cdr_probe,
	.driver = {
		.name = "fsl-lynx-10g-cdr",
		.of_match_table = lynx_10g_cdr_of_match,
	},
};
builtin_platform_driver(lynx_10g_cdr_driver);

MODULE_AUTHOR("VyOS LS1046A maintainers");
MODULE_DESCRIPTION("Freescale LS1046A Lynx 10G SerDes SGMII CDR-lock watchdog");
MODULE_LICENSE("GPL");
