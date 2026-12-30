// SPDX-License-Identifier: GPL-2.0
/*
 * fdo_hw.c — FDO hardware backend (board-substrate consumer).
 *
 * HISTORY.  Through v1.3 this file drove the FMan PCD directly via the
 * legacy ASK 1.x-flavor <linux/fsl/fman_pcd.h> / <linux/fsl/dpaa_flow_offload.h>
 * pointer API: a per-port private CC tree + KG scheme grafted onto the
 * kernel scheme by a pre-netdev hook, plus per-flow MANIP chains
 * (RMV_ETHERNET + INSRT_GENERIC + IPV4_FORWARD) allocated one-per-flow.
 * That API died with the single-image collapse, and the per-flow MANIP
 * model was the source of the `fman_pcd_manip_chain_create() failed -12`
 * MURAM-exhaustion blocker.
 *
 * BOARD SUBSTRATE (2026-06-15, updated 2026-07-27).  fdo.ko now consumes ONLY
 * the exported COMMON-board FMan capability API (see include/fdo_fman_caps.h):
 *
 *   - FE-VM offload via kernel API (Fork-B path):
 *       fman_pcd_fe_engage / fman_pcd_fe_disengage / fman_pcd_fe_flow_add / _del
 *     The FE-VM pipeline (pool/singletons/ehash/hashfe/enq/enter/arm) is built
 *     via the kernel API. Flow insert uses fdo_fe_flow_insert() in
 *     fdo_flow_offload.c. This is the Fork-B FE-VM ehash path.
 *
 * Fix C1 (2026-07-14): Removed Fork-A path (CC static tree via fman_cc_tree_install).
 * CR-007 (2026-07-27): Removed Fork-A shadow/HM bookkeeping (shadow[], nkeys,
 * next_key_id, cc_installed, cc_handle, hm_handle). The FE-VM ehash path
 * manages its own flow keys; the cookie now snapshots only port identity
 * and sink metadata for teardown.
 *
 * This file (Stage B of fdo-cc-repoint) reshapes bring-up/teardown and
 * the per-flow cookie onto that substrate; the per-flow insert path uses
 * the Fork-B FE-VM ehash path (fdo_debugfs_fe_flow_write in fdo_flow_offload.c).
 * Since the 2026-06-14 oot-ungate, fdo.ko builds, signs, and packages
 * (dormant) into every single-image ISO; it engages only at runtime.
 */
#include <linux/fs.h>
#include <linux/file.h>

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/jhash.h>
#include <linux/atomic.h>
#include <linux/of.h>
#include <linux/of_address.h>
#include <linux/of_platform.h>
#include <linux/platform_device.h>
#include <linux/err.h>
#include <linux/mutex.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/sysfs.h>
#include <linux/types.h>
#include <linux/in.h>
#include <linux/if_ether.h>
#include <linux/if_vlan.h>
#include <linux/fsl/fman_pcd.h>
#include <linux/fsl/dpaa_flow_offload.h>
#include <linux/fsl/dpaa_wgfp.h>      /* WireGuard fast path family policy */
#include <linux/netdevice.h>
#include <linux/rcupdate.h>
#include <linux/rtnetlink.h>       /* rtnl_lock/rtnl_unlock, CR-012 */
#include <linux/xarray.h>
#include <net/net_namespace.h>
#include <linux/etherdevice.h>          /* is_zero_ether_addr */
#include <linux/if_ether.h>             /* ETH_P_IP, ETH_ALEN */
#include <linux/in.h>                   /* IPPROTO_TCP */
#include <linux/unaligned.h>            /* get_unaligned_be32 */
#include <net/addrconf.h>               /* F-219: ipv6_addr_type, in6_dev_get */
#include <net/devlink.h>                /* F-344: devlink trap policer SEC rate */
#include <net/if_inet6.h>               /* F-219: struct inet6_dev / inet6_ifaddr */
#include <soc/fsl/qman.h>

#include <uapi/linux/fdo/fdo.h>	/* FDO_FAM_V4 / FDO_FAM_V6 family-mask bits */
#include "include/fdo_internal.h"
#include "include/fdo_fman_caps.h"      /* fman_cc_*, fman_hm_*, struct fman */

/*
 * OOT re-declarations of the mainline / board-substrate EXPORT_SYMBOLs the
 * vendored caps header does not surface (a bindeb-pkg linux-headers package
 * carries no driver headers, so re-declaring locally is the only mechanism).
 * fman_bind() resolves the FMan platform device's struct fman *.  The per-flow
 * CC-target resolvers dpaa_get_rx_fman_port() + dpaa_get_tx_fqid() (board patch
 * 0121) and fman_port_get_id() (board patch 0104) map an FDO flow's ingress /
 * egress netdevs to the (port_id, tx_fqid) the rebuild-via-install fast path
 * needs.  Mirrors the identical shim already linking in fdo_flow_offload.c.
 */
struct device;
struct fman_port;
struct fman *fman_bind(struct device *dev);
struct device *fman_get_dev(struct fman *fman);
struct fman_pcd *fman_get_pcd(struct fman *fman);
struct fman_port *dpaa_get_rx_fman_port(struct net_device *dev);
u8 fman_port_get_id(struct fman_port *port);
int dpaa_get_tx_fqid(struct net_device *dev, u32 queue, u32 *fqid);
/* F-199 (T-M7-2 S4): allocate a dedicated no-confirm TX FQ for the FE
 * hardware offload terminal (context_a B0V=0). Board patch exports it. */
int dpaa_alloc_offload_tx_fq(struct net_device *dev, u32 *fqid);
/* F-316: the same FQ on priv->offload_cgr with optional DRR credit (0..0x7fff). */
int dpaa_alloc_offload_tx_fq_ics(struct net_device *dev, u16 ics_cred,
				 u32 *fqid);

/*
 * PER-PORT OFFLOAD FAMILY MASK (2026-08-21). IPv4 and IPv6 are selected
 * INDEPENDENTLY PER INTERFACE via the CLI `offload ipv4` / `offload ipv6`
 * knobs (the older global offload knob is removed). Userspace sends the mask
 * with FDO_CMD_ENGAGE (FDO_ATTR_FAMILY_MASK); a successful engage records it
 * here keyed by hardware port id. Flow admission
 * (fdo_hw_flow_family_ok) consults the TRUE INGRESS port's mask — never the
 * interface's addresses and never engage timing — so late DHCP/SLAAC works
 * per-flow with no re-engage, exactly like IPv4 always has.
 *
 * The unified 46-byte dual-lane scheme/table (F-224/F-225) is family-neutral
 * and always programmed at engage regardless of the mask; the mask only gates
 * which families fdo.ko publishes flow records for. Index is hw_port_id
 * (sparse 0x08..0x27, < 64). Default 0 = no family (a port not engaged, or
 * engaged with an explicit family, is set before its first flow).
 */
bool fman_pcd_v6_enabled(void);	/* F-210 export; still consulted by kernel */
static u8 fdo_hw_port_family[64];
/* h->lock protects the sequence and each port/family's last transition. */
static u64 fdo_hw_family_seq = 1;
static u64 fdo_hw_family_changed[ARRAY_SIZE(fdo_hw_port_family)][2];
static bool fdo_hw_family_seq_exhausted;
static u64 fdo_hw_role_policy_seq[ARRAY_SIZE(fdo_hw_port_family)];
static bool fdo_hw_role_admin_disabled[ARRAY_SIZE(fdo_hw_port_family)];
static bool fdo_hw_ready;

/* Ports with an active L2_DA bridge table (pure L2_DA on row 0 OR G5b
 * mixed-profile secondary L2_DA class on row 1..3). */
static DECLARE_BITMAP(fdo_hw_port_l2, 256);
/* Ports engaged with pure FMAN_PCD_FE_PROFILE_L2_DA (no routed row 0).
 * Lockless for routed, VLAN, PPPoE and WGFP gates, which refuse pure L2_DA
 * ports while admitting G5b mixed-profile bridge members. */
static DECLARE_BITMAP(fdo_hw_port_l2_only, 256);

/* G5b (F-324): full mixed-profile Bridge IRB. When enabled (default 1), bridge
 * member ports stay ROUTED on row 0 (50B) and attach a secondary 16B L2_DA
 * class on ETH HXS slot 0 (DA == router MAC -> row 0 ROUTED; DA != router MAC
 * -> row 1 L2_DA). Set irb_mixed_profile=0 at module load to fall back to the
 * legacy pure-L2_DA row-0 bridge role. */
static bool fdo_irb_mixed_profile = true;
module_param_named(irb_mixed_profile, fdo_irb_mixed_profile, bool, 0444);
MODULE_PARM_DESC(irb_mixed_profile,
		 "G5b mixed-profile Bridge IRB: keep bridge members ROUTED on row 0 and attach secondary 16B L2_DA class on ETH HXS slot 0 (default 1)");

bool fdo_hw_irb_mixed_enabled(void)
{
	return READ_ONCE(fdo_irb_mixed_profile);
}

static u8 fdo_hw_port_family_get(u8 hw_port_id)
{
	if (hw_port_id < ARRAY_SIZE(fdo_hw_port_family))
		return READ_ONCE(fdo_hw_port_family[hw_port_id]);
	return 0;
}

/*
 * OFFLOAD GRANULARITY. The only per-port state is (engaged, family mask):
 * `offload ipv4|ipv6` on an interface. Everything else -- VLAN pop/push, NAT,
 * PPPoE encap/decap, L2 bridge, IPv6 hardware fragmentation -- is an automatic
 * capability of an engaged port, switched only by the global kill-switch module
 * parameters below (vlan_offload, nat44_offload, nat66_offload, pppoe_offload,
 * and ask.ipv6_hw_frag in fdo_flow_offload.c). "Engaged" == non-zero family
 * mask: a successful engage sets it, disengage clears it, and flow admission
 * already keys off it.
 */

/*
 * T-M6-7.1 NAT offload arming gate. Default OFF: NAT/PAT flows fail closed to
 * software (the shipping contract). When set (modprobe fdo nat44_offload=1) the
 * preflight stops rejecting the NAT action classes and fdo.ko populates the
 * F-230 FE-VM rewrite opcodes. This is a silicon-experiment switch for the
 * S0..S3 gates; the fused-opcode encoding is UNPROVEN on 210.10.1, so this MUST
 * stay 0 in any shipping image until S1..S3 pass. A per-interface CLI knob
 * (T-M6-7.7) replaces it once the datapath is proven.
 */
#define FDO_HW_PORT_ETH0_MGMT 0x0c
/* Shared mutex serializing nat44, nat66, and ipv6_hw_frag sysfs kill switches. */
DEFINE_MUTEX(fdo_killswitch_mutex);
/*
 * T-M6-7.7 productization: IPv4 NAT/PAT passed S0-S3 on 210.10.1
 * (SNAT+DNAT+masquerade, TCP 7.3 Gbit/s zero retr, UDP 500 Mbit/s zero loss).
 * Default ON for IPv4; remains runtime-disableable for diagnosis. IPv6 NAT is
 * NOT silicon-validated and is rejected in preflight even while this is true.
 */
static bool fdo_nat44_offload = true;
static bool fdo_nat44_disable_incomplete;

static int fdo_nat44_offload_set(const char *val, const struct kernel_param *kp)
{
	bool enabled;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	rc = kstrtobool(val ? val : "1", &enabled);
	if (rc)
		goto out;
	mutex_lock(&fdo_killswitch_mutex);
	if (enabled && fdo_nat44_disable_incomplete) {
		rc = -EBUSY;
		goto unlock;
	}
	WRITE_ONCE(fdo_nat44_offload, enabled);
	if (READ_ONCE(fdo_hw_ready) && !enabled) {
		rc = fdo_flow_nat44_flush();
		fdo_nat44_disable_incomplete = rc != 0;
		if (rc)
			fdo_pr_err("hw: NAT44 offload disable incomplete (%d); hardware records may remain, resolve retained owners or cold boot before enabling\n",
				   rc);
	}
unlock:
	mutex_unlock(&fdo_killswitch_mutex);
out:
	module_put(THIS_MODULE);
	return rc;
}

static const struct kernel_param_ops fdo_nat44_offload_ops = {
	.set = fdo_nat44_offload_set,
	.get = param_get_bool,
};
module_param_cb(nat44_offload, &fdo_nat44_offload_ops, &fdo_nat44_offload, 0644);
MODULE_PARM_DESC(nat44_offload,
		 "IPv4-to-IPv4 NAT/PAT FMan hardware offload (default 1; 0 closes admission and withdraws identified records; nat66 separate, nat46/nat64 not offloadable)");

bool fdo_hw_nat44_offload_armed(void)
{
	bool armed = READ_ONCE(fdo_nat44_offload);

	if (armed)
		pr_info_once("fdo: IPv4 NAT/PAT hardware offload enabled (silicon-validated); IPv6 NAT and eth0 remain excluded\n");
	return armed;
}
EXPORT_SYMBOL_GPL(fdo_hw_nat44_offload_armed);

/*
 * T-M6-7.8 NAT66 (IPv6<->IPv6 NAT). The F-230 emitter produces the fused v6 L3
 * opcode (0x2f = HOPLIMIT|SIP_V6|DIP_V6) with 16-byte address params. Passed
 * S0-S3 on 210.10.1 2026-08-23 (SNAT66/DNAT66/masquerade66, TCP -P4 7.13 Gbit/s
 * 0-retr + UDP 500 Mbit/s 0-loss, fused opcode 0x2d/0x2f + 16-byte v6 param
 * readback-confirmed, no wedge). Default ON; runtime-disableable for diagnosis.
 * NAT46/NAT64 (cross-family) are NOT offloadable — no FE family-conversion
 * opcode — and always fall back to software.
 */
static bool fdo_nat66_offload = true;
static bool fdo_nat66_disable_incomplete;

static int fdo_nat66_offload_set(const char *val, const struct kernel_param *kp)
{
	bool enabled;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	rc = kstrtobool(val ? val : "1", &enabled);
	if (rc)
		goto out;
	mutex_lock(&fdo_killswitch_mutex);
	if (enabled && fdo_nat66_disable_incomplete) {
		rc = -EBUSY;
		goto unlock;
	}
	WRITE_ONCE(fdo_nat66_offload, enabled);
	if (READ_ONCE(fdo_hw_ready) && !enabled) {
		rc = fdo_flow_nat66_flush();
		fdo_nat66_disable_incomplete = rc != 0;
		if (rc)
			fdo_pr_err("hw: NAT66 offload disable incomplete (%d); hardware records may remain, resolve retained owners or cold boot before enabling\n",
				   rc);
	}
unlock:
	mutex_unlock(&fdo_killswitch_mutex);
out:
	module_put(THIS_MODULE);
	return rc;
}

static const struct kernel_param_ops fdo_nat66_offload_ops = {
	.set = fdo_nat66_offload_set,
	.get = param_get_bool,
};
module_param_cb(nat66_offload, &fdo_nat66_offload_ops, &fdo_nat66_offload, 0644);
MODULE_PARM_DESC(nat66_offload,
		 "IPv6-to-IPv6 NAT FMan hardware offload (default 1; 0 closes admission and withdraws identified records; nat44 separate, nat46/nat64 not offloadable)");

bool fdo_hw_nat66_offload_armed(void)
{
	bool armed = READ_ONCE(fdo_nat66_offload);

	if (armed)
		pr_info_once("fdo: IPv6 NAT66 hardware offload enabled (silicon-validated); eth0 excluded\n");
	return armed;
}
EXPORT_SYMBOL_GPL(fdo_hw_nat66_offload_armed);

/*
 * VLAN pop/push is an automatic capability of FDO-engaged ports. Routed and
 * bridge records carry inline FE actions; disabling this gate withdraws those
 * records without re-engaging ports or disturbing unrelated ehash owners.
 */
static bool fdo_vlan_offload = true;
static bool fdo_vlan_disable_incomplete;

static int fdo_vlan_offload_set(const char *val, const struct kernel_param *kp)
{
	bool enabled, old, ready;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	rc = kstrtobool(val ? val : "1", &enabled);
	if (rc)
		goto out;
	if (enabled && fdo_vlan_disable_incomplete) {
		rc = -EBUSY;
		goto out;
	}
	old = READ_ONCE(fdo_vlan_offload);
	ready = READ_ONCE(fdo_hw_ready);
	if (ready && !enabled)
		fdo_bridge_vlan_pause();
	WRITE_ONCE(fdo_vlan_offload, enabled);
	if (!ready)
		goto changed;
	if (!enabled) {
		rc = fdo_flow_vlan_flush();
		if (!rc)
			rc = fdo_bridge_vlan_flush();
		fdo_vlan_disable_incomplete = rc != 0;
		if (rc)
			fdo_pr_err("hw: VLAN offload disable incomplete (%d); hardware records may remain, resolve retained owners or cold boot before enabling\n",
				   rc);
		else
			fdo_bridge_vlan_resume();
	}
changed:
	if (old != enabled && enabled)
		fdo_bridge_kick();
out:
	module_put(THIS_MODULE);
	return rc;
}

static const struct kernel_param_ops fdo_vlan_offload_ops = {
	.set = fdo_vlan_offload_set,
	.get = param_get_bool,
};
module_param_cb(vlan_offload, &fdo_vlan_offload_ops, &fdo_vlan_offload, 0644);
MODULE_PARM_DESC(vlan_offload,
		 "Single-tag 802.1Q VLAN pop/push FMan hardware offload (default 1; 0 withdraws live routed and bridge VLAN records; eth0/802.1ad/QinQ excluded)");

/*
 * Authoritative routed VLAN admission gate: switch on and ingress engaged.
 */
bool fdo_hw_vlan_offload_armed_port(u8 hw_port_id)
{
	bool armed = READ_ONCE(fdo_vlan_offload) &&
		     fdo_hw_port_family_get(hw_port_id) &&
		     !test_bit(hw_port_id, fdo_hw_port_l2_only);

	if (armed)
		pr_info_once("fdo: single-tag 802.1Q VLAN hardware offload enabled (inline FE); eth0/802.1ad/QinQ excluded\n");
	return armed;
}
EXPORT_SYMBOL_GPL(fdo_hw_vlan_offload_armed_port);

/*
 * Bridge (L2_DA) counterpart of fdo_hw_vlan_offload_armed_port(): a bridge
 * pop/push record is admitted when the same vlan_offload kill switch is on
 * AND its ingress port is an engaged L2_DA port. The routed gate above
 * deliberately refuses L2 ports (their CC+HMTD path is not used), so the
 * bridge path must not reuse it (B7b run 2026-10-19: zero pop/push records).
 */
bool fdo_hw_bridge_vlan_armed_port(u8 hw_port_id)
{
	return READ_ONCE(fdo_vlan_offload) &&
	       fdo_hw_port_family_get(hw_port_id) &&
	       test_bit(hw_port_id, fdo_hw_port_l2);
}
EXPORT_SYMBOL_GPL(fdo_hw_bridge_vlan_armed_port);

/*
 * Port-agnostic gate for the capability-advertise (fdo_genl.c) and the
 * fdo_intent_lower() fail-closed pre-check, neither of which has an ingress
 * port in hand: just the kill switch. The authoritative per-port decision is
 * still made downstream by fdo_hw_vlan_offload_armed_port() at preflight and
 * CC insert.
 */
bool fdo_hw_vlan_offload_armed(void)
{
	return READ_ONCE(fdo_vlan_offload);
}
EXPORT_SYMBOL_GPL(fdo_hw_vlan_offload_armed);

/*
 * L2 bridge FDB offload (T-M6-2) is an automatic capability of an engaged
 * bridge-member port (bridge plan D1), behind this global kill switch.
 * Clearing it closes admission and withdraws tracked bridge records; a
 * failed withdrawal may leave hardware forwarding.
 */
static bool fdo_bridge_offload = true;
static bool fdo_bridge_disable_incomplete;

static int fdo_bridge_offload_set(const char *val,
				  const struct kernel_param *kp)
{
	bool enabled;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	rc = kstrtobool(val ? val : "1", &enabled);
	if (rc)
		goto out;
	if (enabled && fdo_bridge_disable_incomplete) {
		rc = -EBUSY;
		goto out;
	}
	WRITE_ONCE(fdo_bridge_offload, enabled);
	if (READ_ONCE(fdo_hw_ready)) {
		if (!enabled) {
			rc = fdo_bridge_flush_all();
			fdo_bridge_disable_incomplete = rc != 0;
			if (rc)
				fdo_pr_err("hw: bridge offload disable incomplete (%d); hardware records may remain, resolve retained owners or cold boot before enabling\n",
					   rc);
		}
		if (!rc) {
			rc = fdo_bridge_sync_classes();
			if (!enabled && rc) {
				fdo_bridge_disable_incomplete = true;
				fdo_pr_err("hw: bridge offload L2 class detach incomplete (%d); resolve retained owners or cold boot before enabling\n",
					   rc);
			}
		}
	}
	fdo_bridge_kick();
out:
	module_put(THIS_MODULE);
	return rc;
}

static const struct kernel_param_ops fdo_bridge_offload_ops = {
	.set = fdo_bridge_offload_set,
	.get = param_get_bool,
};
module_param_cb(bridge_offload, &fdo_bridge_offload_ops, &fdo_bridge_offload, 0644);
MODULE_PARM_DESC(bridge_offload,
		 "L2 bridge FDB hardware offload on engaged bridge-member ports (default 1; 0 closes admission and withdraws tracked bridge records)");

bool fdo_hw_bridge_offload_armed(void)
{
	return READ_ONCE(fdo_bridge_offload);
}
EXPORT_SYMBOL_GPL(fdo_hw_bridge_offload_armed);


/*
 * PPPoE session offload (decap PPPoE->LAN and encap LAN->PPPoE, T-M6-SP4) is
 * an automatic capability of an engaged port, default ON. The session's
 * source-interface physical port must be engaged (it carries the PPPoE
 * frames); `offload pppoe` no longer exists. Turning the global switch off
 * closes admission and withdraws identified PPPoE flows. A failed
 * withdrawal leaves admission closed and may leave hardware flows active.
 */
static bool fdo_pppoe_offload = true;
static bool fdo_pppoe_disable_incomplete;

static int fdo_pppoe_offload_set(const char *val, const struct kernel_param *kp)
{
	bool enabled;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ENODEV;
	rc = kstrtobool(val ? val : "1", &enabled);
	if (rc)
		goto out;
	if (enabled && fdo_pppoe_disable_incomplete) {
		rc = -EBUSY;
		goto out;
	}
	WRITE_ONCE(fdo_pppoe_offload, enabled);
	if (READ_ONCE(fdo_hw_ready) && !enabled) {
		rc = fdo_flow_pppoe_flush_sync();
		fdo_pppoe_disable_incomplete = rc != 0;
		if (rc)
			fdo_pr_err("hw: PPPoE offload disable incomplete (%d); hardware records may remain, resolve retained owners or cold boot before enabling\n",
				   rc);
	}
out:
	module_put(THIS_MODULE);
	return rc;
}

static const struct kernel_param_ops fdo_pppoe_offload_ops = {
	.set = fdo_pppoe_offload_set,
	.get = param_get_bool,
};
module_param_cb(pppoe_offload, &fdo_pppoe_offload_ops, &fdo_pppoe_offload, 0644);
MODULE_PARM_DESC(pppoe_offload,
		 "PPPoE session decap/encap FMan hardware offload on FDO-engaged ports (default 1; 0 closes admission and withdraws identified records)");

bool fdo_hw_pppoe_offload_armed(void)
{
	return READ_ONCE(fdo_pppoe_offload);
}

bool fdo_hw_pppoe_offload_armed_port(u8 hw_port_id)
{
	return fdo_hw_pppoe_offload_armed() &&
	       fdo_hw_port_family_get(hw_port_id) &&
	       !test_bit(hw_port_id, fdo_hw_port_l2_only);
}
EXPORT_SYMBOL_GPL(fdo_hw_pppoe_offload_armed_port);

static void fdo_hw_set_family_locked(u8 hw_port_id, u8 family_mask)
{
	u8 old, changed;

	if (hw_port_id >= ARRAY_SIZE(fdo_hw_port_family))
		return;
	family_mask &= FDO_FAM_V4 | FDO_FAM_V6;
	old = READ_ONCE(fdo_hw_port_family[hw_port_id]);
	changed = old ^ family_mask;
	if (changed && !fdo_hw_family_seq_exhausted) {
		if (fdo_hw_family_seq == U64_MAX) {
			fdo_hw_family_seq_exhausted = true;
			fdo_pr_err("hw: family policy sequence exhausted; routed admission disabled\n");
		} else {
			++fdo_hw_family_seq;
			if (changed & FDO_FAM_V4)
				fdo_hw_family_changed[hw_port_id][0] = fdo_hw_family_seq;
			if (changed & FDO_FAM_V6)
				fdo_hw_family_changed[hw_port_id][1] = fdo_hw_family_seq;
		}
	}
	WRITE_ONCE(fdo_hw_port_family[hw_port_id], family_mask);
	/* One port decides for its whole bridge. */
	if (old != family_mask)
		fdo_bridge_kick();
	/* A session's physical port may differ from its flow's ingress port. */
	if (old & ~family_mask)
		fdo_flow_pppoe_flush();
}

/* Flow admission for the preflight + insert gates, gated by the INGRESS
 * port's selected family mask. TCP/UDP only (both families). Returns 0 if the
 * flow may be hardware-offloaded on @hw_port_id, -EOPNOTSUPP otherwise (SW
 * fallback). */
int fdo_hw_flow_family_ok(u8 hw_port_id, const struct fdo_flow_key *key)
{
	u8 fmask = fdo_hw_port_family_get(hw_port_id);

	if (test_bit(hw_port_id, fdo_hw_port_l2_only))	/* pure L2_DA only */
		return -EOPNOTSUPP;
	if (key->l4_proto != IPPROTO_TCP && key->l4_proto != IPPROTO_UDP)
		return -EOPNOTSUPP;
	if (key->l3_proto == FDO_FLOW_L3_IPV4)
		return (fmask & FDO_FAM_V4) ? 0 : -EOPNOTSUPP;
	if (key->l3_proto == FDO_FLOW_L3_IPV6)
		return (fmask & FDO_FAM_V6) ? 0 : -EOPNOTSUPP;
	return -EOPNOTSUPP;
}

/*
 * WireGuard fast path family policy (dpaa_wgfp.h): WireGuard has no offload
 * setting; dpaa_wgfp admits a flow by the same per-port mask and pure-L2
 * exclusion as fdo_hw_flow_family_ok(), for the ingress port (inner family)
 * and the port under the tunnel (outer family). Runs under RCU, no sleeping.
 */
static u8 fdo_hw_wgfp_family(struct net_device *dev)
{
	struct fman_port *port;
	u8 id, m, out = 0;

	if (fdo_flow_policy_admission_fenced())
		return 0;
	if (is_vlan_dev(dev))
		dev = vlan_dev_real_dev(dev);
	port = dpaa_get_rx_fman_port(dev);
	if (!port)
		return 0;
	id = fman_port_get_id(port);
	if (test_bit(id, fdo_hw_port_l2_only))
		return 0;
	m = fdo_hw_port_family_get(id);
	if (m & FDO_FAM_V4)
		out |= DPAA_WGFP_FAM_V4;
	if (m & FDO_FAM_V6)
		out |= DPAA_WGFP_FAM_V6;
	return out;
}

/*
 * QEF blob structural constants (PR13). The microcode version
 * reported by FDO_CMD_GET_INFO is extracted from the FMan firmware
 * blob the bootloader publishes via the device tree at
 * /soc/fman@1a00000/fman-firmware/fsl,firmware. See PR13 commit
 * comment in include/fdo_internal.h for rationale.
 */
#define FDO_QEF_MAGIC          0x51454601u   /* 'Q' 'E' 'F' 0x01 */
#define FDO_QEF_MAGIC_OFFSET   4
#define FDO_QEF_DESC_OFFSET    8
#define FDO_QEF_DESC_LEN       64
#define FDO_QEF_MIN_LEN        (FDO_QEF_DESC_OFFSET + FDO_QEF_DESC_LEN)

/* Cached ucode version, populated on first probe. */
static struct fdo_hw_ucode_version fdo_hw_cached;
static bool fdo_hw_cached_valid;

/*
 * Standard FMan parse-result byte offsets (RM 8.7.3 Table 8-107).
 * Used by the KG scheme extract recipe so the silicon emits a
 * deterministic byte stream into the downstream CC tree key buffer.
 *
 * Fix M2: The recipe now uses EKFC=0x001C0006 (IPSRC1 | IPDST1 | PTYPE1 |
 * L4PSRC | L4PDST) instead of the kernel's default 0x00180206 which included
 * IPSEC_SPI. The SPI field is removed because non-IPSec frames have undefined
 * SPI bytes, and PTYPE1 is added to distinguish TCP/UDP flows with the same
 * IP:port 4-tuple. This matches the spec requirement in
 * specs/fman-keygen-flow-key-spec.md §3.4.
 *
 * F-163 (2026-08-05): recipe extended to EKFC=0x801C0006, adding
 * KG_SCH_KN_PORT_ID (bit 31) so the extracted key carries a leading
 * ingress-port byte matching the real vendor cdx.ko external-hash key
 * format (union dpa_key, nxp-sdk branch cdx_common.h). Being the highest
 * set bit, PORT_ID lands first under the silicon's confirmed MSB-first
 * descending assembly order (spec §3.4).
 *
 * Total emitted key width = 14 bytes:
 * [PORT_ID:1][SIP:4][DIP:4][PROTO:1][SP:2][DP:2]. This is the Fork-B
 * FE-VM ehash path key format used by fdo_fe_build_key() in
 * fdo_flow_offload.c (FDO_FE_KEY_SIZE).
 */
#define FDO_HW_PR_OFF_IPV4_SIP  12
#define FDO_HW_PR_OFF_IPV4_DIP  16
#define FDO_HW_PR_OFF_L4_SPORT  20
#define FDO_HW_PR_OFF_L4_DPORT  22

#define FDO_HW_V4_KEY_WIDTH     14      /* F-163: was 13, +1 for PORT_ID prefix */

#define FDO_HW_MAX_PORTS        8       /* LS1046A has 8 BMI RX ports total */

#define FDO_HW_NOCONF_SLOTS     16      /* T-M7-2 S4: no-confirm TX FQ cache */
#define FDO_HW_FLOW_FQS         16      /* per-flow no-confirm TX FQs per port */

/*
 * Per-flow egress FQ set. All no-confirm offload TX FQs on a port share its
 * frame-mode QMan CGR (priv->offload_cgr, F-316) instead of per-FQ byte
 * tail-drop, so individual flows can burst beyond 256 KiB without premature
 * tail-drop while aggregate occupancy stays bounded below half the RX buffer
 * pool. At standard MTU (<= egress_fq_min_mtu, default 1500), TCP flows use
 * the single legacy FQ (ics_cred=0) to avoid WQ6 16-FQ DRR interleaving
 * (which halves receiver GRO aggregation and costs ~0.8-1.2 Gbit/s on 1500 B
 * bidir), while non-TCP flows (UDP/PTP/DNS/VoIP) use the per-flow FQ set so
 * they are never head-of-line blocked behind a saturated bulk TCP queue and
 * multi-flow UDP spreads across all 16 FQs. Above egress_fq_min_mtu (jumbo),
 * TCP flows also take the least-used FQ of the per-port set at insert
 * (preventing jumbo data from head-of-line blocking reverse ACKs) and release
 * it at remove. egress_fqs=0 forces the legacy FQ for all flows and MTUs;
 * egress_fq_min_mtu=0 forces the per-flow set for TCP at all MTUs.
 */
static unsigned int fdo_egress_fqs = FDO_HW_FLOW_FQS;
module_param_named(egress_fqs, fdo_egress_fqs, uint, 0644);
MODULE_PARM_DESC(egress_fqs,
		 "Per-flow no-confirm TX FQs used per egress port for new flows (0 = legacy single FQ, max 16)");
static unsigned int fdo_egress_fq_min_mtu = ETH_DATA_LEN;
module_param_named(egress_fq_min_mtu, fdo_egress_fq_min_mtu, uint, 0644);
MODULE_PARM_DESC(egress_fq_min_mtu,
		 "Minimum egress port MTU above which TCP uses per-flow TX FQs (0 = always, default 1500; non-TCP always uses per-flow FQs when egress_fqs > 0)");
static unsigned int fdo_egress_fq_ics = 0x4000;
module_param_named(egress_fq_ics, fdo_egress_fq_ics, uint, 0444);
MODULE_PARM_DESC(egress_fq_ics,
		 "Intra-WQ DRR credit for each per-flow TX FQ (0 = QMan default, max 0x7fff)");

/*
 * Per-offloaded-port record.  Under the board substrate fdo.ko owns no
 * private CC tree / KG scheme / pre-netdev hook — the CC tree lives in
 * CR-007 (2026-07-27): Fork-A shadow/HM bookkeeping removed. The FE-VM
 * ehash path (Fork-B) manages its own flow keys via fdo_fe_flow_insert/remove().
 */
struct fdo_hw_port {
	bool            in_use;
	u8              port_id;        /* BMI hwport id (sparse 0x01..0x31) */
	bool            offload_engaged;/* M1 coarse S1 mode-switch active (0129) */
	enum fman_pcd_fe_profile engaged_profile; /* valid while offload_engaged */
	u32             punt_mask;      /* F-266 FMAN_PCD_PUNT_* armed */
	u8              g4_udp_class;   /* F-323 G4 UDP class row (1..3), 0=none */
	u8              g4_esp_class;   /* F-323 G4 ESP class row (1..3), 0=none */
	u8              l2_class;       /* F-324 G5b ETH-HXS L2_DA class row (1..3) */
	u32             punt_plcr_last_red;
	u64             punt_plcr_drops;
	bool            g4_suspended_for_l2; /* opt-in G4 detached/skipped for bridge L2 */
	bool            g4_esp_suspended_for_l2; /* previously armed ESP needs restoring */
	bool            fe_retained;    /* F-289 FE disengage failed; FMan kept state */
	bool            teardown_in_progress;
	bool            l2_tearing_down;
	bool            module_pinned;
};

struct fdo_hw_pcd {
	struct mutex    lock;
	struct fman     *fman;          /* shared FMan handle (fman_bind) */
	struct fdo_hw_port port[FDO_HW_MAX_PORTS];

	/*
	 * Per-flow cookie indirection table.  u32 cookie -> struct
	 * fdo_hw_flow_cookie{fm, port_id, sink_ifindex, sink_fqid}.
	 * XA_FLAGS_ALLOC1 keeps cookie 0 as the "no HW backing" sentinel.
	 */
	struct xarray   flow_cookies;

	/*
	 * T-M7-2 S4 (2026-08-15): per-egress-interface no-confirm TX FQ cache.
	 * The FE hardware terminal (F-198) must enqueue to a TX FQ whose FQD
	 * has B0V=0 so FMan emits no per-frame TX-confirm FD (the ~2.2 Gbps
	 * ceiling on the shared queue-0 TX FQ). dpaa_alloc_offload_tx_fq()
	 * (board patch F-199) allocates one such FQ per netdev on that
	 * netdev's own QMan channel; the FQ lives in the netdev's
	 * dpaa_fq_list and is freed by fsl_dpa on teardown, so fdo.ko only
	 * caches the resolved FQID (never destroys it). Direct-mapped by
	 * ifindex % FDO_HW_NOCONF_SLOTS; a collision falls back to a fresh
	 * alloc without caching (correctness over reuse; impossible with the
	 * board's <=5 dpaa netdevs).
	 *
	 * fqid is the legacy per-port FQ (on priv->offload_cgr, ics_cred=0):
	 * bridge records and egress_fqs=0. flow_fqid[0..nflow) is the per-flow set, written only
	 * by prewarm under fdo_hw_prewarm_lock and published by a release
	 * store of nflow; users[] counts live cookies per set FQ (h->lock).
	 */
	struct {
		struct net_device *dev;
		netdevice_tracker dev_tracker;
		u32     ifindex;
		u32     fqid;
		u32     legacy_users;
		u32     l2_users;
		u32     nflow;
		u32     flow_fqid[FDO_HW_FLOW_FQS];
		u32     users[FDO_HW_FLOW_FQS];
		/* G10: CEETM shared egress LFQID (0xF00xxx) and refcounts. */
		u32     ceetm_fqid;
		u32     ceetm_users;
		u32     ceetm_l2_users;
		bool    ceetm_transitioning;
		bool    unregistered;
		bool    retained;
		bool    module_pinned;
	}               noconf_tx[FDO_HW_NOCONF_SLOTS];

	/* G10: per-ifindex CEETM transition fence tracked independently of
	 * whether noconf_tx[slot] has been populated yet (guards cold ports). */
	u32             ceetm_trans_ifindex[FDO_HW_NOCONF_SLOTS * 2];
	u8              ceetm_trans_depth[FDO_HW_NOCONF_SLOTS * 2];
};

static struct fdo_hw_pcd *fdo_hw_pcd_inst;

#define FDO_CEETM_LFQID_MASK	0xF00000U
static inline bool fdo_is_ceetm_fqid(u32 fqid)
{
	return (fqid & FDO_CEETM_LFQID_MASK) == FDO_CEETM_LFQID_MASK;
}

static bool fdo_hw_ifindex_ceetm_transitioning_locked(const struct fdo_hw_pcd *h,
						      u32 ifindex)
{
	unsigned int i;

	if (!h || !ifindex)
		return false;
	lockdep_assert_held(&h->lock);
	for (i = 0; i < ARRAY_SIZE(h->ceetm_trans_ifindex); i++) {
		if (h->ceetm_trans_ifindex[i] == ifindex &&
		    h->ceetm_trans_depth[i] > 0)
			return true;
	}
	return false;
}

static void fdo_hw_ceetm_trans_set_locked(struct fdo_hw_pcd *h, u32 ifindex,
					  bool entering)
{
	unsigned int i;
	int free_idx = -1;

	if (!h || !ifindex)
		return;
	lockdep_assert_held(&h->lock);
	for (i = 0; i < ARRAY_SIZE(h->ceetm_trans_ifindex); i++) {
		if (h->ceetm_trans_ifindex[i] == ifindex) {
			if (entering) {
				if (h->ceetm_trans_depth[i] < U8_MAX)
					h->ceetm_trans_depth[i]++;
			} else if (h->ceetm_trans_depth[i] > 0) {
				h->ceetm_trans_depth[i]--;
				if (h->ceetm_trans_depth[i] == 0)
					h->ceetm_trans_ifindex[i] = 0;
			}
			return;
		}
		if (free_idx < 0 && h->ceetm_trans_ifindex[i] == 0)
			free_idx = (int)i;
	}
	if (entering && free_idx >= 0) {
		h->ceetm_trans_ifindex[free_idx] = ifindex;
		h->ceetm_trans_depth[free_idx] = 1;
	}
}

/* G10 software-qdisc bypass guard: tracks ifindexes currently running a
 * non-offload software egress qdisc (cake, fq_codel root, non-offload htb,
 * tbf, netem) or egress tcx/clsact filter so FDO fails closed to SW. */
#define FDO_SOFT_QDISC_MAX	32
static DEFINE_SPINLOCK(fdo_soft_qdisc_lock);
static u32 fdo_soft_qdisc_ifindexes[FDO_SOFT_QDISC_MAX];
static unsigned int fdo_soft_qdisc_cnt;
static bool fdo_soft_qdisc_overflow;
static bool fdo_soft_qdisc_missed;	/* a device found no slot in this scan */

bool fdo_hw_dev_has_soft_qdisc(u32 ifindex)
{
	unsigned long flags;
	unsigned int i;
	bool found = false;

	if (!ifindex)
		return false;
	spin_lock_irqsave(&fdo_soft_qdisc_lock, flags);
	if (unlikely(fdo_soft_qdisc_overflow)) {
		spin_unlock_irqrestore(&fdo_soft_qdisc_lock, flags);
		return true;
	}
	for (i = 0; i < fdo_soft_qdisc_cnt; i++) {
		if (fdo_soft_qdisc_ifindexes[i] == ifindex) {
			found = true;
			break;
		}
	}
	spin_unlock_irqrestore(&fdo_soft_qdisc_lock, flags);
	return found;
}

bool fdo_hw_set_dev_soft_qdisc(u32 ifindex, bool soft)
{
	unsigned long flags;
	unsigned int i;
	bool changed = false;

	if (!ifindex)
		return false;
	spin_lock_irqsave(&fdo_soft_qdisc_lock, flags);
	for (i = 0; i < fdo_soft_qdisc_cnt; i++) {
		if (fdo_soft_qdisc_ifindexes[i] == ifindex) {
			if (!soft) {
				fdo_soft_qdisc_ifindexes[i] =
					fdo_soft_qdisc_ifindexes[--fdo_soft_qdisc_cnt];
				changed = true;
			}
			spin_unlock_irqrestore(&fdo_soft_qdisc_lock, flags);
			return changed;
		}
	}
	if (soft) {
		if (fdo_soft_qdisc_cnt < FDO_SOFT_QDISC_MAX) {
			fdo_soft_qdisc_ifindexes[fdo_soft_qdisc_cnt++] = ifindex;
			changed = true;
		} else {
			fdo_soft_qdisc_missed = true;
			if (!fdo_soft_qdisc_overflow) {
				fdo_soft_qdisc_overflow = true;
				changed = true;
				fdo_pr_warn("hw: G10 soft-qdisc guard table full (%u); failing closed to SW\n",
					    FDO_SOFT_QDISC_MAX);
			}
		}
	}
	spin_unlock_irqrestore(&fdo_soft_qdisc_lock, flags);
	return changed;
}

/*
 * Bracket one scan of every netdev (rtnl held). Only a scan in which every
 * software-qdisc device got a slot may reopen admission after an overflow:
 * a freed slot alone says nothing about the devices never recorded.
 */
void fdo_hw_soft_qdisc_scan(bool begin)
{
	unsigned long flags;

	spin_lock_irqsave(&fdo_soft_qdisc_lock, flags);
	if (begin)
		fdo_soft_qdisc_missed = false;
	else if (!fdo_soft_qdisc_missed)
		fdo_soft_qdisc_overflow = false;
	spin_unlock_irqrestore(&fdo_soft_qdisc_lock, flags);
}

/* @ifindex, or any device below it through VLANs, runs a software qdisc. */
static bool fdo_hw_ifindex_soft_qdisc_rcu(u32 ifindex)
{
	struct net_device *dev;

	if (!ifindex)
		return false;
	if (fdo_hw_dev_has_soft_qdisc(ifindex))
		return true;
	dev = dev_get_by_index_rcu(&init_net, ifindex);
	while (dev && is_vlan_dev(dev)) {
		dev = vlan_dev_priv(dev)->real_dev;
		if (fdo_hw_dev_has_soft_qdisc(dev->ifindex))
			return true;
	}
	return false;
}

/*
 * Every netdev the kernel would queue this flow through on egress: @oif,
 * the SVI or VLAN that owns the next hop, the bridge and the tunnel.
 */
static bool fdo_hw_flow_soft_qdisc(const struct fdo_flow_key *key, u32 oif)
{
	bool soft;

	rcu_read_lock();
	soft = fdo_hw_ifindex_soft_qdisc_rcu(oif) ||
	       fdo_hw_ifindex_soft_qdisc_rcu(key->nh_ifindex) ||
	       fdo_hw_ifindex_soft_qdisc_rcu(key->br_oif) ||
	       fdo_hw_ifindex_soft_qdisc_rcu(key->tnl_ifindex);
	rcu_read_unlock();
	return soft;
}

static u32 fdo_hw_noconf_slot_users_locked(const struct fdo_hw_pcd *h,
					   unsigned int slot)
{
	u32 total = h->noconf_tx[slot].legacy_users +
		    h->noconf_tx[slot].l2_users +
		    h->noconf_tx[slot].ceetm_users +
		    h->noconf_tx[slot].ceetm_l2_users;
	unsigned int j, n = smp_load_acquire(&h->noconf_tx[slot].nflow);

	for (j = 0; j < n; j++)
		total += h->noconf_tx[slot].users[j];
	return total;
}

void fdo_hw_offload_set_family(u8 hw_port_id, u8 family_mask)
{
	struct fdo_hw_pcd *h = READ_ONCE(fdo_hw_pcd_inst);
	struct fdo_hw_port *p = NULL;
	unsigned int i;

	if (!h) {
#ifdef FDO_KUNIT_EXPORTS
		fdo_hw_set_family_locked(hw_port_id, family_mask);
#else
		if (family_mask)
			fdo_pr_warn("hw: cannot set family on port 0x%02x without PCD\n",
				    hw_port_id);
#endif
		return;
	}

	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			p = &h->port[i];
			break;
		}
	}
	if (family_mask &&
	    (!p || !p->offload_engaged || p->fe_retained ||
	     p->teardown_in_progress)) {
		fdo_pr_warn("hw: cannot set family on inactive or retained port 0x%02x\n",
			    hw_port_id);
	} else {
		fdo_hw_set_family_locked(hw_port_id, family_mask);
	}
	mutex_unlock(&h->lock);
}
EXPORT_SYMBOL_GPL(fdo_hw_offload_set_family);

int fdo_hw_flow_policy_snapshot(u64 *seq)
{
	struct fdo_hw_pcd *h;
	int rc = 0;

	if (!seq)
		return -EINVAL;
	*seq = 0;
	if (!try_module_get(THIS_MODULE))
		return -ESHUTDOWN;
	h = READ_ONCE(fdo_hw_pcd_inst);
	if (!h) {
		rc = -ENODEV;
		goto put_module;
	}
	mutex_lock(&h->lock);
	if (!READ_ONCE(fdo_hw_ready) || !h->fman)
		rc = -ENODEV;
	else if (fdo_hw_family_seq_exhausted)
		rc = -EOVERFLOW;
	else
		*seq = fdo_hw_family_seq;
	mutex_unlock(&h->lock);
put_module:
	module_put(THIS_MODULE);
	return rc;
}

int fdo_hw_flow_publish_begin(const struct fdo_flow_key *key, unsigned long enq_off,
			      struct fdo_hw_pcd **guard, struct fman **fm)
{
	struct fdo_hw_pcd *h;
	struct fdo_hw_port *p = NULL;
	unsigned int i;
	int rc;

	if (!try_module_get(THIS_MODULE))
		return -ESHUTDOWN;
	h = READ_ONCE(fdo_hw_pcd_inst);
	if (!h) {
		rc = -ENODEV;
		goto put_module;
	}

	mutex_lock(&h->lock);
	if (!READ_ONCE(fdo_hw_ready) || !h->fman) {
		rc = -ENODEV;
		goto unlock;
	}
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == key->port_id) {
			p = &h->port[i];
			break;
		}
	}
	if (!p || !p->offload_engaged || !p->module_pinned ||
	    p->fe_retained || p->teardown_in_progress ||
	    p->engaged_profile != FMAN_PCD_FE_PROFILE_ROUTED) {
		rc = -ENODEV;
		goto unlock;
	}
	rc = fdo_hw_flow_family_ok(key->port_id, key);
	if (rc)
		goto unlock;
	if (fdo_hw_family_seq_exhausted) {
		rc = -EOVERFLOW;
		goto unlock;
	}
	if (!key->family_policy_seq || key->family_policy_seq > fdo_hw_family_seq ||
	    fdo_hw_family_changed[key->port_id]
		[key->l3_proto == FDO_FLOW_L3_IPV6] > key->family_policy_seq) {
		rc = -ESTALE;
		goto unlock;
	}
	if (fdo_hw_get_enq_fe_off() != enq_off) {
		rc = -ESTALE;
		goto unlock;
	}

	*guard = h;
	*fm = h->fman;
	return 0;

unlock:
	mutex_unlock(&h->lock);
put_module:
	module_put(THIS_MODULE);
	return rc;
}

void fdo_hw_flow_publish_end(struct fdo_hw_pcd *guard)
{
	mutex_unlock(&guard->lock);
	module_put(THIS_MODULE);
}

bool fdo_hw_flow_policy_current(const struct fdo_flow_key *key)
{
	struct fdo_hw_pcd *guard;
	struct fman *fm;
	int rc;

	rc = fdo_hw_flow_publish_begin(key, fdo_hw_get_enq_fe_off(), &guard, &fm);
	if (!rc)
		fdo_hw_flow_publish_end(guard);
	return !rc;
}

/*
 * Control punt (F-266). On every port engaged with the ROUTED profile a
 * soft-parser routine sends selected frames to the port's default RX FQ (the
 * kernel), skipping KeyGen and the FE, as the vendor's cdx_sp.xml does:
 *
 * tcp_ctl_punt  TCP SYN/FIN/RST. With offload_delay_ms=0 the FE forwards the
 *               FIN/RST of an offloaded flow, the kernel never sees the
 *               close and conntrack keeps the entry ESTABLISHED for ~7300 s.
 * ttl_punt      IPv4 TTL <= 1 and IPv6 hop limit <= 1 (A14). The FE drops
 *               TTL 1 with no ICMP and rewrites hop limit 1 -> 0 and
 *               0 -> 255; the kernel sends ICMP time exceeded instead.
 *               The same IPv4/IPv6 HXS routines (F-334) also punt IPv4
 *               with options and IPv6 Hop-by-Hop, so ttl_punt=0 lets the
 *               FE forward those too.
 *
 * Both default on. Punted frames skip KeyGen RSS, so they land on one CPU.
 * Writing a parameter re-applies it to ports that are already engaged. If
 * arming fails, the port stays engaged without that punt and logs a warning.
 */
static bool fdo_tcp_ctl_punt = true;
static bool fdo_ttl_punt = true;

/* p->punt_mask after a failed change: matches no wanted mask */
#define FDO_HW_PUNT_UNKNOWN	U32_MAX

/* Caller holds h->lock, or has exclusive access to h (teardown). */
static int fdo_hw_punt_apply(struct fdo_hw_pcd *h, struct fdo_hw_port *p,
			     u32 want)
{
	int rc;

	if (want == p->punt_mask)
		return 0;
	rc = fman_pcd_ctl_punt_set(h->fman, p->port_id, want);
	if (rc) {
		/*
		 * A failed call may still have changed some HXS (fman_pcd tracks
		 * each one), so the hardware state is now unknown: mark it so
		 * the next apply, including 0 from disengage/teardown, always
		 * calls fman_pcd_ctl_punt_set() again and converges.
		 */
		fdo_pr_warn("hw: control punt 0x%x -> 0x%x on port 0x%02x failed: %d\n",
			    p->punt_mask, want, p->port_id, rc);
		p->punt_mask = FDO_HW_PUNT_UNKNOWN;
		return rc;
	}
	fdo_pr_info("hw: control punt 0x%x -> 0x%x on port 0x%02x\n",
		    p->punt_mask, want, p->port_id);
	p->punt_mask = want;
	return 0;
}

static u32 fdo_hw_punt_wanted(const struct fdo_hw_port *p)
{
	u32 mask = 0;

	if (!p->in_use || !p->offload_engaged ||
	    p->engaged_profile != FMAN_PCD_FE_PROFILE_ROUTED)
		return 0;
	if (READ_ONCE(fdo_tcp_ctl_punt))
		mask |= FMAN_PCD_PUNT_TCP_CTL;
	if (READ_ONCE(fdo_ttl_punt))
		mask |= FMAN_PCD_PUNT_TTL;
	return mask;
}

/*
 * Runs under kernel_param_lock(THIS_MODULE); fdo_hw_pcd_teardown() clears
 * fdo_hw_pcd_inst under the same lock, so h cannot be freed here.
 */
static int fdo_punt_param_set(const char *val, const struct kernel_param *kp)
{
	struct fdo_hw_pcd *h;
	unsigned int i;
	int rc = param_set_bool(val, kp);

	h = fdo_hw_pcd_inst;
	if (rc || !h)
		return rc;
	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++)
		if (h->port[i].in_use)
			fdo_hw_punt_apply(h, &h->port[i],
					  fdo_hw_punt_wanted(&h->port[i]));
	mutex_unlock(&h->lock);
	return 0;
}

static const struct kernel_param_ops fdo_punt_param_ops = {
	.set = fdo_punt_param_set,
	.get = param_get_bool,
};
module_param_cb(tcp_ctl_punt, &fdo_punt_param_ops, &fdo_tcp_ctl_punt, 0644);
MODULE_PARM_DESC(tcp_ctl_punt,
		 "Send TCP SYN/FIN/RST on ROUTED-engaged ports to the kernel so conntrack sees offloaded flows close (default 1; applies to engaged ports on write)");
module_param_cb(ttl_punt, &fdo_punt_param_ops, &fdo_ttl_punt, 0644);
MODULE_PARM_DESC(ttl_punt,
		 "Send IPv4 TTL <= 1, IPv4 with options, IPv6 hop limit <= 1 and IPv6 Hop-by-Hop on ROUTED-engaged ports to the kernel (default 1; applies to engaged ports on write)");

/*
 * F-323 (G4 multi-table dispatch): opt-in validation hook (default 0 so
 * default boot and dataplane are 100% unchanged). When enabled before routed
 * port engage, attaches row 1 (HXS 11 UDP, 49-byte dual-lane GEC key with full
 * VLAN1 TCI + PPPoE SID isolation, proto byte omitted since HXS 11 guarantees
 * UDP) and row 2 (HXS 12 IPsec ESP/AH, 45-byte fixed dual-lane GEC + SPI key)
 * alongside primary row 0 (50-byte routed table).
 */
static bool fdo_g4_udp_class;
module_param_named(g4_udp_class, fdo_g4_udp_class, bool, 0644);
MODULE_PARM_DESC(g4_udp_class,
		 "G4 multi-table dispatch: attach secondary UDP (HXS 11, 49B) and IPsec ESP (HXS 12, 45B) class tables on routed port engage (default 0)");

/*
 * CPU punt policer. Every routed ehash MISS passes it, including the first
 * packets of each connection and all traffic that stays in software, so PIR
 * is a per-port ceiling on software forwarding. The PIR default is the vendor
 * exception rate; PBS is the largest burst the PLCR driver accepts.
 */
static bool fdo_punt_rate_enable;
static bool fdo_punt_rate_validate;
static unsigned int fdo_punt_rate_cir = 97656;
static unsigned int fdo_punt_rate_pir = 195312;
static unsigned int fdo_punt_rate_cbs = 1024;
static unsigned int fdo_punt_rate_pbs = 2048;

module_param_named(punt_rate_validate, fdo_punt_rate_validate, bool, 0444);
MODULE_PARM_DESC(punt_rate_validate,
		 "Lab only, load time: arm the unproven CPU punt policer on routed ports (default 0)");

module_param_named(punt_rate_cir, fdo_punt_rate_cir, uint, 0444);
MODULE_PARM_DESC(punt_rate_cir, "FDO CPU punt policer CIR in packets/sec (default 97656)");
module_param_named(punt_rate_pir, fdo_punt_rate_pir, uint, 0444);
MODULE_PARM_DESC(punt_rate_pir, "FDO CPU punt policer PIR in packets/sec (default 195312)");
module_param_named(punt_rate_cbs, fdo_punt_rate_cbs, uint, 0444);
MODULE_PARM_DESC(punt_rate_cbs, "FDO CPU punt policer committed burst in packets (default 1024)");
module_param_named(punt_rate_pbs, fdo_punt_rate_pbs, uint, 0444);
MODULE_PARM_DESC(punt_rate_pbs, "FDO CPU punt policer peak burst in packets (default 2048)");

static int fdo_punt_rate_enable_set(const char *val,
				    const struct kernel_param *kp)
{
	bool requested;
	int rc;

	rc = kstrtobool(val, &requested);
	if (rc)
		return rc;
	if (requested)
		return -EOPNOTSUPP;
	WRITE_ONCE(*(bool *)kp->arg, requested);
	return 0;
}

static const struct kernel_param_ops fdo_punt_rate_enable_ops = {
	.set = fdo_punt_rate_enable_set,
	.get = param_get_bool,
};
module_param_cb(punt_rate_enable, &fdo_punt_rate_enable_ops,
		&fdo_punt_rate_enable, 0644);
MODULE_PARM_DESC(punt_rate_enable,
		 "Enable per-port FMan PLCR on routed ehash MISS; unavailable until hardware validation");

/* A profile the PLCR refuses would fail the port arm, so check it at load. */
static void fdo_punt_rate_params_init(void)
{
	if (!fdo_punt_rate_validate)
		return;
	if (fdo_punt_rate_cir < FDO_SEC_PLCR_RATE_MIN ||
	    fdo_punt_rate_pir < fdo_punt_rate_cir ||
	    fdo_punt_rate_pir > FDO_SEC_PLCR_RATE_MAX ||
	    fdo_punt_rate_cbs < FDO_SEC_PLCR_BURST_MIN ||
	    fdo_punt_rate_cbs > FDO_SEC_PLCR_BURST_MAX ||
	    fdo_punt_rate_pbs < FDO_SEC_PLCR_BURST_MIN ||
	    fdo_punt_rate_pbs > FDO_SEC_PLCR_BURST_MAX) {
		fdo_punt_rate_validate = false;
		fdo_pr_warn("hw: invalid punt_rate params (%u/%u, %u/%u); punt policer stays off\n",
			    fdo_punt_rate_cir, fdo_punt_rate_pir,
			    fdo_punt_rate_cbs, fdo_punt_rate_pbs);
		return;
	}
	fdo_pr_warn("hw: LAB ONLY: punt_rate_validate=1 arms the unproven CPU punt policer (cir=%u pir=%u pps, cbs=%u pbs=%u pkts)\n",
		    fdo_punt_rate_cir, fdo_punt_rate_pir,
		    fdo_punt_rate_cbs, fdo_punt_rate_pbs);
}

static u8 fdo_hw_port_udp_class[0x28];

u8 fdo_hw_get_udp_class(u8 hw_port_id)
{
	if (hw_port_id >= ARRAY_SIZE(fdo_hw_port_udp_class))
		return 0;
	return READ_ONCE(fdo_hw_port_udp_class[hw_port_id]);
}

/* Caller holds h->lock. ESP does not depend on the UDP class opt-in. */
static int fdo_hw_g4_esp_attach_locked(struct fdo_hw_pcd *h,
				       struct fdo_hw_port *p)
{
	/* 49B all-GEC dual-lane ESP key (ekfc = 0):
	 *   [0..3]   ESP SPI (4B, validated ESP HT=0x6e @ +0; 0 on AH)
	 *   [4]      L3 byte 0 unmasked (0x45 = IPv4 ihl==5, rejects options)
	 *   [5..12]  IPv4 src+dst @ +12 (8B validated)
	 *   [13..28] IPv6 src @ +8 (16B validated, 0 on v4)
	 *   [29..44] IPv6 dst @ +24 (16B validated, 0 on v4)
	 *   [45]     IP protocol (IP_PID_NO_V = 50 ESP, rejects AH)
	 *   [46..47] ETH bytes 12..13 (HT=0x03 @ +12: 0x0800 untagged IPv4;
	 *            rejects 802.1Q, 802.1p TCI=0, QinQ, PPPoE)
	 *   [48]     IPv4 byte +6 & 0xBF (clears DF, keeps MF|frag_off_hi == 0;
	 *            rejects outer fragmented ESP first fragments)
	 */
	static const u32 g4_esp_gec[8] = {
		0x83FF6E00U,
		0x80FF0B00U,
		0x87FF0B0CU,
		0x8FFF1B08U,
		0x8FFF1B18U,
		0x80FF7200U,
		0x81FF030CU,
		0x80BF0B06U,
	};
	struct fman_pcd_fe_class_cfg cfg = {
		.hxs_slot = 12,	/* IPsec ESP/AH HXS */
		.key_size = FDO_FE_KEY_SIZE_G4_ESP,
		.hash_mask = 0x3ffU,
		.custom_gec = true,
	};
	u8 idx = 0;
	int rc;

	if (p->g4_esp_class)
		return 0;
	memcpy(cfg.gec, g4_esp_gec, sizeof(cfg.gec));
	rc = fman_pcd_fe_class_attach(h->fman, p->port_id, &cfg, &idx);
	if (rc)
		return rc;
	p->g4_esp_class = idx;
	p->g4_esp_suspended_for_l2 = false;
	fdo_pr_info("hw: G4 ESP class row %u armed on port 0x%02x (HXS 12, %uB)\n",
		    idx, p->port_id, FDO_FE_KEY_SIZE_G4_ESP);
	return 0;
}

/* Caller holds h->lock. Optional; failures leave the port engaged on row 0. */
static void fdo_hw_g4_attach_port(struct fdo_hw_pcd *h, struct fdo_hw_port *p)
{
	/* 49B G4 UDP key: family(1)+v4(8)+v6(32)+ports(4)+vlan1(2)+pppoe(2).
	 * Proto byte is omitted (HXS 11 guarantees UDP) so both key size (49 vs
	 * 50) and offsets differ from row 0 while preserving full VLAN/PPPoE
	 * tenant isolation. */
	static const u32 g4_udp_gec[8] = {
		0x80F07B00U,	/* [0]     family (L3 byte 0 & 0xF0) */
		0x87FF0B0CU,	/* [1..8]  IPv4 src+dst @ +12 */
		0x8FFF1B08U,	/* [9..24] IPv6 src @ +8 */
		0x8FFF1B18U,	/* [25..40] IPv6 dst @ +24 */
		0x83FF7E00U,	/* [41..44] UDP sport+dport */
		0x81FF0500U,	/* [45..46] outer VLAN1 TCI (0 if untagged) */
		0x81FF0802U,	/* [47..48] PPPoE session ID (0 if none) */
		0,
	};
	struct fman_pcd_fe_class_cfg cfg;
	u8 idx = 0;
	int rc;

	if (!READ_ONCE(fdo_g4_udp_class) || !h->fman ||
	    p->engaged_profile != FMAN_PCD_FE_PROFILE_ROUTED ||
	    p->l2_class)
		return;

	if (!p->g4_udp_class) {
		memset(&cfg, 0, sizeof(cfg));
		cfg.hxs_slot = 11;	/* UDP HXS */
		cfg.key_size = 49;
		cfg.hash_mask = 0x3ffU;
		cfg.hash_shift = 0;
		cfg.custom_gec = true;
		cfg.ekfc = 0;
		memcpy(cfg.gec, g4_udp_gec, sizeof(cfg.gec));
		cfg.code_words = 0;	/* built-in 4-word direct-dispatch */
		rc = fman_pcd_fe_class_attach(h->fman, p->port_id, &cfg, &idx);
		if (rc) {
			fdo_pr_warn("hw: G4 UDP class attach port 0x%02x failed: %d\n",
				    p->port_id, rc);
		} else {
			p->g4_udp_class = idx;
			if (p->port_id < ARRAY_SIZE(fdo_hw_port_udp_class))
				WRITE_ONCE(fdo_hw_port_udp_class[p->port_id], idx);
			fdo_pr_info("hw: G4 UDP class row %u armed on port 0x%02x (HXS 11, 49B)\n",
				    idx, p->port_id);
		}
	}

	rc = fdo_hw_g4_esp_attach_locked(h, p);
	if (rc)
		fdo_pr_warn("hw: G4 ESP class attach port 0x%02x failed: %d\n",
			    p->port_id, rc);
}

/*
 * W1-5: attach the 49B G4 ESP class table (HXS 12) on demand for an engaged
 * routed WAN port, independent of ask.g4_udp_class. Fails -EBUSY when G5b
 * bridge L2_DA (p->l2_class) owns ETH HXS so bridged ESP is never hijacked.
 */
int fdo_hw_g4_esp_ensure(u8 hw_port_id, u8 *class_idx_out)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_port *p = NULL;
	unsigned int i;
	int rc;

	if (!h || !h->fman || !class_idx_out)
		return -ENODEV;

	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			p = &h->port[i];
			break;
		}
	}
	if (!p || !p->offload_engaged ||
	    p->engaged_profile != FMAN_PCD_FE_PROFILE_ROUTED ||
	    p->fe_retained || p->teardown_in_progress ||
	    !(fdo_hw_port_family_get(hw_port_id) & (FDO_FAM_V4 | FDO_FAM_V6))) {
		rc = -ENODEV;
		goto out;
	}
	if (p->l2_class) {
		rc = -EBUSY;
		goto out;
	}
	rc = fdo_hw_g4_esp_attach_locked(h, p);
	if (!rc)
		*class_idx_out = p->g4_esp_class;
out:
	mutex_unlock(&h->lock);
	return rc;
}

/*
 * W1-6c: resolve the active UDP FE table on @hw_port_id for inbound NAT-T
 * (0 = primary 50B routed table, else G4 UDP class row 1..MAX). Refuses
 * when bridge L2_DA owns ETH HXS or the port is not routed-engaged for IPv4.
 */
int fdo_hw_natt_table_get(u8 hw_port_id, u8 *table_idx_out)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_port *p = NULL;
	unsigned int i;
	int rc = 0;

	if (!h || !h->fman || !table_idx_out)
		return -ENODEV;

	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			p = &h->port[i];
			break;
		}
	}
	if (!p || !p->offload_engaged ||
	    p->engaged_profile != FMAN_PCD_FE_PROFILE_ROUTED ||
	    p->fe_retained || p->teardown_in_progress ||
	    !(fdo_hw_port_family_get(hw_port_id) & (FDO_FAM_V4 | FDO_FAM_V6))) {
		rc = -ENODEV;
		goto out;
	}
	if (p->l2_class) {
		rc = -EBUSY;
		goto out;
	}
	*table_idx_out = p->g4_udp_class;
out:
	mutex_unlock(&h->lock);
	return rc;
}

/* Read-only /sys/module/fdo/parameters/g4_stats exposing per-class kgse_spc. */
static int fdo_g4_stats_get(char *buf, const struct kernel_param *kp)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_inst;
	unsigned int i;
	int len = 0;

	if (!h || !h->fman)
		return scnprintf(buf, PAGE_SIZE, "none\n");

	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		struct fdo_hw_port *p = &h->port[i];
		u8 usid = 0, esid = 0, l2sid = 0;
		u32 uspc = 0, espc = 0, l2spc = 0;

		if (!p->in_use ||
		    (!p->g4_udp_class && !p->g4_esp_class && !p->l2_class))
			continue;
		if (p->g4_udp_class)
			(void)fman_pcd_fe_class_stats(h->fman, p->port_id,
						      p->g4_udp_class,
						      &usid, &uspc);
		if (p->g4_esp_class)
			(void)fman_pcd_fe_class_stats(h->fman, p->port_id,
						      p->g4_esp_class,
						      &esid, &espc);
		if (p->l2_class)
			(void)fman_pcd_fe_class_stats(h->fman, p->port_id,
						      p->l2_class,
						      &l2sid, &l2spc);
		len += scnprintf(buf + len, PAGE_SIZE - len,
				 "port=0x%02x udp_cls=%u udp_sid=%u udp_spc=%u esp_cls=%u esp_sid=%u esp_spc=%u l2_cls=%u l2_sid=%u l2_spc=%u\n",
				 p->port_id, p->g4_udp_class, usid, uspc,
				 p->g4_esp_class, esid, espc,
				 p->l2_class, l2sid, l2spc);
	}
	mutex_unlock(&h->lock);
	if (!len)
		return scnprintf(buf, PAGE_SIZE, "none\n");
	return len;
}

static const struct kernel_param_ops fdo_g4_stats_ops = {
	.get = fdo_g4_stats_get,
};
module_param_cb(g4_stats, &fdo_g4_stats_ops, NULL, 0444);
MODULE_PARM_DESC(g4_stats,
		 "Read-only per-port G4 secondary class KeyGen scheme IDs and kgse_spc packet counters");

/* F-113: kmem_cache for struct fdo_hw_flow_cookie — O(1) alloc/free
 * under heavy flow churn (50k+ active flows).  Replaces per-entry
 * kzalloc/kfree to reduce slab fragmentation and allocation pressure. */
static struct kmem_cache *fdo_hw_cookie_cache;

/* ENQ FE MURAM offset, captured during engage for use in flow insert.
 * F-110: Write-once-read-many — WRITE_ONCE() on engage (under h->lock),
 * READ_ONCE() in flow_offload REPLACE path (lockless, hot path). */
static unsigned long fdo_hw_enq_fe_off;

/* ------------------------------------------------------------------------- */
/* QEF blob parsing                                                           */
/* ------------------------------------------------------------------------- */

static int fdo_hw_qef_get_description(const u8 *blob, size_t len, char *desc)
{
	u32 magic;

	if (!blob || len < FDO_QEF_MIN_LEN) {
		fdo_pr_warn("hw: firmware blob too short (%zu < %d)\n",
			    len, FDO_QEF_MIN_LEN);
		return -EINVAL;
	}

	magic = get_unaligned_be32(&blob[FDO_QEF_MAGIC_OFFSET]);

	if (magic != FDO_QEF_MAGIC) {
		fdo_pr_warn("hw: firmware magic mismatch (got 0x%08x, want 0x%08x)\n",
			    magic, FDO_QEF_MAGIC);
		return -EINVAL;
	}

	memcpy(desc, blob + FDO_QEF_DESC_OFFSET, FDO_QEF_DESC_LEN);
	desc[FDO_QEF_DESC_LEN - 1] = '\0';
	return 0;
}

static int fdo_hw_parse_desc(const char *desc,
			     struct fdo_hw_ucode_version *out)
{
	unsigned int family, major, minor;
	int matched;

	matched = sscanf(desc, "Microcode version %u.%u.%u",
			 &family, &major, &minor);
	if (matched != 3) {
		fdo_pr_warn("hw: unrecognised QEF description '%s'\n", desc);
		return -EINVAL;
	}

	if (family > U16_MAX || major > U8_MAX || minor > U8_MAX) {
		fdo_pr_warn("hw: QEF version fields out of range: %u.%u.%u\n",
			    family, major, minor);
		return -EINVAL;
	}

	out->family = (u16)family;
	out->major  = (u8)major;
	out->minor  = (u8)minor;
	out->patch  = 0;
	strscpy(out->description, desc, sizeof(out->description));
	return 0;
}

static int fdo_hw_probe_ucode_locked(struct fdo_hw_ucode_version *out)
{
	struct device_node *np;
	const u8 *blob;
	int blob_len;
	char desc[FDO_QEF_DESC_LEN];
	int rc;

	np = of_find_compatible_node(NULL, NULL, "fsl,fman-firmware");
	if (!np) {
		fdo_pr_warn("hw: no fsl,fman-firmware node in device tree\n");
		return -ENODEV;
	}

	blob = of_get_property(np, "fsl,firmware", &blob_len);
	if (!blob || blob_len <= 0) {
		fdo_pr_warn("hw: fsl,firmware property missing or empty\n");
		of_node_put(np);
		return -ENOENT;
	}

	rc = fdo_hw_qef_get_description(blob, (size_t)blob_len, desc);
	if (rc) {
		of_node_put(np);
		return rc;
	}

	rc = fdo_hw_parse_desc(desc, out);
	of_node_put(np);
	if (rc)
		return rc;

	fdo_pr_info("hw: FMan microcode %u.%u.%u (\"%s\")\n",
		    out->family, out->major, out->minor, out->description);
	return 0;
}

int fdo_hw_ucode_get_version(struct fdo_hw_ucode_version *out)
{
	int rc;

	if (!out)
		return -EINVAL;

	/* Acquire pairs with the smp_store_release() below so a reader that
	 * observes the valid flag is guaranteed to see the fully-published
	 * fdo_hw_cached struct (never a torn copy) on weakly-ordered arm64. */
	if (smp_load_acquire(&fdo_hw_cached_valid)) {
		*out = fdo_hw_cached;
		return 0;
	}

	rc = fdo_hw_probe_ucode_locked(out);
	if (rc)
		return rc;

	fdo_hw_cached = *out;
	/* Publish the struct before the valid flag (release barrier). */
	smp_store_release(&fdo_hw_cached_valid, true);
	return 0;
}
EXPORT_SYMBOL_GPL(fdo_hw_ucode_get_version);

/* ------------------------------------------------------------------------- */
/* Cookie indirection table (Phase 4.10 will populate from flow_offload)      */
/* ------------------------------------------------------------------------- */

/*
 * T-M6-A4 fault injection: fail every Nth cookie allocation (0 = off, the
 * default) on debug images so a failed insert can be tested for cleanup.
 */
#ifdef CONFIG_NET_FDO_DEBUG_FS
static unsigned int fdo_fault_cookie_nth;
module_param_named(fault_cookie_nth, fdo_fault_cookie_nth, uint, 0644);
MODULE_PARM_DESC(fault_cookie_nth,
		 "Fault injection: fail every Nth flow cookie allocation (0=off)");
static atomic_t fdo_fault_cookie_cnt = ATOMIC_INIT(0);
#endif

u32 fdo_hw_cookie_alloc(struct fdo_hw_pcd *h,
			const struct fdo_hw_flow_cookie *src)
{
#ifdef CONFIG_NET_FDO_DEBUG_FS
	unsigned int nth = READ_ONCE(fdo_fault_cookie_nth);
#endif
	struct fdo_hw_flow_cookie *entry;
	u32 cookie = 0;
	int rc;

	if (!h || !src)
		return 0;

#ifdef CONFIG_NET_FDO_DEBUG_FS
	if (nth && !(atomic_inc_return(&fdo_fault_cookie_cnt) % nth))
		return 0;
#endif

	/* F-113: Use kmem_cache for O(1) alloc under flow churn.
	 * Falls back to kzalloc if cache creation failed at bringup. */
	if (fdo_hw_cookie_cache)
		entry = kmem_cache_zalloc(fdo_hw_cookie_cache, GFP_KERNEL);
	else
		entry = kzalloc(sizeof(*entry), GFP_KERNEL);
	if (!entry)
		return 0;
	*entry = *src;

	rc = xa_alloc(&h->flow_cookies, &cookie, entry,
		      XA_LIMIT(1, U32_MAX), GFP_KERNEL);
	if (rc) {
		if (fdo_hw_cookie_cache)
			kmem_cache_free(fdo_hw_cookie_cache, entry);
		else
			kfree(entry);
		return 0;
	}
	return cookie;
}
EXPORT_SYMBOL_GPL(fdo_hw_cookie_alloc);

struct fdo_hw_flow_cookie *
fdo_hw_cookie_lookup(struct fdo_hw_pcd *h, u32 cookie)
{
	if (!h || cookie == 0)
		return NULL;
	return xa_load(&h->flow_cookies, cookie);
}
EXPORT_SYMBOL_GPL(fdo_hw_cookie_lookup);

void fdo_hw_cookie_free(struct fdo_hw_pcd *h, u32 cookie)
{
	struct fdo_hw_flow_cookie *entry;

	if (!h || cookie == 0)
		return;
	entry = xa_erase(&h->flow_cookies, cookie);
	/* F-113: Use kmem_cache_free for O(1) dealloc. */
	if (fdo_hw_cookie_cache)
		kmem_cache_free(fdo_hw_cookie_cache, entry);
	else
		kfree(entry);
}
EXPORT_SYMBOL_GPL(fdo_hw_cookie_free);

/* ------------------------------------------------------------------------- */
/* Board-substrate bring-up / teardown                                        */
/* ------------------------------------------------------------------------- */

int fdo_hw_pcd_bringup(void)
{
	struct fdo_hw_pcd *h;
	struct device_node *np;
	struct platform_device *pdev;
	struct fman *fman;

	if (fdo_hw_pcd_inst) {
		fdo_pr_dbg("hw: pcd bringup already done\n");
		return 0;
	}

	np = of_find_compatible_node(NULL, NULL, "fsl,fman");
	if (!np) {
		fdo_pr_info("hw: no fsl,fman in DT — HW offload not available\n");
		return 0;
	}

	pdev = of_find_device_by_node(np);
	of_node_put(np);
	if (!pdev) {
		fdo_pr_info("hw: no platform_device for fsl,fman — HW offload not available\n");
		return 0;
	}

	fman = fman_bind(&pdev->dev);
	if (!fman) {
		fdo_pr_info("hw: fman_bind() failed — HW offload not available\n");
		put_device(&pdev->dev);
		return 0;
	}

	h = kzalloc(sizeof(*h), GFP_KERNEL);
	if (!h) {
		put_device(&pdev->dev);
		return -ENOMEM;
	}

	mutex_init(&h->lock);
	h->fman = fman;
	xa_init_flags(&h->flow_cookies, XA_FLAGS_ALLOC1);

	/* F-113: Create kmem_cache for flow cookie entries.
	 * Falls back to kzalloc/kfree if cache creation fails (non-fatal). */
	fdo_hw_cookie_cache = kmem_cache_create("fdo_hw_flow_cookie",
		sizeof(struct fdo_hw_flow_cookie),
		__alignof__(struct fdo_hw_flow_cookie),
		0, NULL);
	if (!fdo_hw_cookie_cache)
		fdo_pr_warn("hw: kmem_cache_create failed — falling back to kzalloc\n");

	fdo_hw_pcd_inst = h;

	/*
	 * Balance the of_find_device_by_node() reference.  fman_bind()
	 * took its own get_device(), which we deliberately hold for the
	 * module lifetime (the FMan platform device is static on LS1046A)
	 * to keep the cached struct fman * valid.
	 */
	put_device(&pdev->dev);

	fdo_pr_info("hw: board-substrate FMan handle bound; per-flow CC/HM offload available\n");
	return 0;
}

/* F-109: debugfs_fe_write forward declaration removed — all callers
 * now use kernel API (fman_pcd_fe_disengage, fman_pcd_fe_flow_add). */
void fdo_hw_pcd_teardown(void)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_inst;
	struct fdo_hw_flow_cookie *ck;
	unsigned long idx;
	unsigned int i;

	if (!h)
		return;

	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		struct fdo_hw_port *p = &h->port[i];

		if (p->in_use && (p->offload_engaged || p->fe_retained ||
				  p->teardown_in_progress || p->module_pinned)) {
			fdo_pr_err("hw: teardown refused: port 0x%02x still owns FE state\n",
				   p->port_id);
			mutex_unlock(&h->lock);
			return;
		}
	}
	for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
		if (h->noconf_tx[i].retained ||
		    fdo_hw_noconf_slot_users_locked(h, i) > 0) {
			fdo_pr_err("hw: teardown refused: egress slot %u (ifindex=%u) still owns TX FQ users\n",
				   i, h->noconf_tx[i].ifindex);
			mutex_unlock(&h->lock);
			return;
		}
	}
	mutex_unlock(&h->lock);

	/* F-266: fence fdo_punt_param_set(), which dereferences the instance. */
	kernel_param_lock(THIS_MODULE);
	fdo_hw_pcd_inst = NULL;
	kernel_param_unlock(THIS_MODULE);

	for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
		if (h->noconf_tx[i].dev) {
			netdev_put(h->noconf_tx[i].dev,
				   &h->noconf_tx[i].dev_tracker);
			h->noconf_tx[i].dev = NULL;
		}
	}

	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		struct fdo_hw_port *p = &h->port[i];

		if (p->in_use)
			fdo_hw_punt_apply(h, p, 0);	/* F-266 */
	}
	/*
	 * Drain any flow cookies that survived to teardown.
	 * CR-007: Fork-A HM refcount balancing removed — the FE-VM ehash
	 * path (Fork-B) manages its own teardown via fman_pcd_fe_flow_del().
	 */
	xa_for_each(&h->flow_cookies, idx, ck) {
		if (!ck)
			continue;
		xa_erase(&h->flow_cookies, idx);
		/* F-113: Use kmem_cache_free for O(1) dealloc. */
		if (fdo_hw_cookie_cache)
			kmem_cache_free(fdo_hw_cookie_cache, ck);
		else
			kfree(ck);
	}

	/* 2026-08-21 LEAK FIX: global TX-confirm bypass removed (see engage);
	 * no per-port TX register state to restore on teardown. */

	/* CR-007: Fork-A CC static tree teardown removed — cc_installed was
	 * never set after C1 removed the Fork-A path. */

	xa_destroy(&h->flow_cookies);
	mutex_destroy(&h->lock);
	if (h->fman)
		put_device(fman_get_dev(h->fman));
	/* F-113: Destroy the flow-cookie kmem_cache. */
	if (fdo_hw_cookie_cache) {
		kmem_cache_destroy(fdo_hw_cookie_cache);
		fdo_hw_cookie_cache = NULL;
	}
	kfree(h);
	fdo_pr_dbg("hw: pcd teardown complete\n");
}

struct fdo_hw_pcd *fdo_hw_pcd_get(void)
{
	return fdo_hw_pcd_inst;
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_hw_pcd_get);
#endif

/*
 * Fix B: expose the cached FMan handle (resolved via fman_bind() at bringup)
 * so fdo_flow_offload.c can drive fman_pcd_fe_flow_add/_del against the real
 * FMan instead of passing NULL. Returns NULL before bringup / after teardown.
 */
struct fman *fdo_hw_get_fman(void)
{
	return fdo_hw_pcd_inst ? fdo_hw_pcd_inst->fman : NULL;
}
EXPORT_SYMBOL_GPL(fdo_hw_get_fman);

/* T-M7-2 S1: recover the per-egress-interface TX FQID saved in the
 * fdo_hw_flow_insert() cookie. Cookie entries are freed immediately after
 * xa_erase(), so hold the xarray lock until the value has been copied. */
int fdo_hw_flow_get_sink_fqid(u32 hw_flow_id, u32 *fqid)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_flow_cookie *ck;
	unsigned long flags;

	if (!h || !fqid || !hw_flow_id)
		return -EINVAL;

	*fqid = 0;
	xa_lock_irqsave(&h->flow_cookies, flags);
	ck = fdo_hw_cookie_lookup(h, hw_flow_id);
	if (ck)
		*fqid = READ_ONCE(ck->sink_fqid);
	xa_unlock_irqrestore(&h->flow_cookies, flags);

	return *fqid ? 0 : -ENOENT;
}
EXPORT_SYMBOL_GPL(fdo_hw_flow_get_sink_fqid);

/*
 * T-M6-8 DIAGNOSTIC: no-confirm TX FQ backlog probe.
 *
 * ORIGIN (2026-08-25, HISTORICAL): the retired inline FE-VM VLAN path
 * (F-233/F-234) froze after ~20 packets with no ErrFD / no FMFP stall / no FE
 * workspace depletion, and F-234 (bpid + MURAM frag word2) did not help. The
 * FQ-probe verdict was frm_cnt=0 -- the VLAN-rebuilt (STRIP_ETH+INSERT_L2)
 * frames never reached the TX FQ; the FE-VM stopped enqueuing after ~20 (a
 * 5+tnums per-task management-index the strip/rebuild handlers consume and
 * never release). That freeze is RESOLVED: the 2026-08-26 R1-R5
 * re-architecture retired the inline FE-VM VLAN emitter and moved VLAN
 * pop/push to a CC-leaf AD -> combined VLAN HMTD (a separate HM engine, not
 * the FE-VM), so the freeze cannot recur (silicon-validated R4c-2/R4c-3; see
 * fdo_vlan_cc.c and plans/FDO-VLAN-REARCH.md). fdo_fe_flow_insert() now
 * rejects any VLAN flow with -EOPNOTSUPP; the FE-VM never touches a VLAN frame.
 *
 * The probe itself is kept as a general-purpose read-only backlog inspector
 * for ANY per-port no-confirm TX FQ (routed/NAT/VLAN). qman_query_fq_np()
 * reads the FQD's non-programmable fields including frm_cnt (frames
 * enqueued-not-dequeued = backlog) and state. Writing 1 to
 * /sys/module/fdo/parameters/fq_probe walks the cached per-port no-confirm FQs
 * and logs each FQ's live state + backlog.
 *
 * Interpretation while inspecting a suspect flow:
 *   frm_cnt stuck high / rising -> frames enqueued but NOT draining (QMan/TX/
 *       EBD buffer-recycle side): the FQ is backlogged.
 *   frm_cnt ~0 + byte_cnt ~0    -> frames never reach the FQ (producer side).
 *   state != ACTIVE/SCHED       -> the FQ retired/parked/held-active (OAC /
 *       congestion / order-restoration wedge).
 * Read-only: issues QM MC QUERYFQ_NP commands only; touches no datapath state.
 */
static void fdo_fq_probe_one(unsigned int slot, u32 ifindex, int set,
			     u32 users, u32 fqid)
{
	struct qm_mcr_queryfq_np np;
	struct qman_fq fq;
	char tag[32] = "";
	int rc;

	if (set >= 0)
		snprintf(tag, sizeof(tag), " set=%d users=%u", set, users);
	memset(&fq, 0, sizeof(fq));
	fq.fqid = fqid;
	memset(&np, 0, sizeof(np));
	rc = qman_query_fq_np(&fq, &np);
	if (rc)
		pr_info("fdo: FQ-PROBE slot=%u ifindex=%u%s fqid=0x%x query rc=%d\n",
			slot, ifindex, tag, fqid, rc);
	else
		pr_info("fdo: FQ-PROBE slot=%u ifindex=%u%s fqid=0x%x state=0x%02x frm_cnt=%u byte_cnt=%u fqd_link=0x%x\n",
			slot, ifindex, tag, fqid,
			np.state & QM_MCR_NP_STATE_MASK,
			qm_mcr_np_get(&np, frm_cnt), np.byte_cnt,
			qm_mcr_np_get(&np, fqd_link));
}

static int fdo_fq_probe_set(const char *val, const struct kernel_param *kp)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_inst;
	unsigned int i, shown = 0;
	bool trig;
	int rc;

	rc = kstrtobool(val, &trig);
	if (rc)
		return rc;
	if (!trig)
		return 0;
	if (!h) {
		pr_info("fdo: FQ-PROBE: no HW instance (offload not engaged)\n");
		return 0;
	}

	mutex_lock(&h->lock);

	for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
		unsigned int j;

		if (!h->noconf_tx[i].fqid)
			continue;
		fdo_fq_probe_one(i, h->noconf_tx[i].ifindex, -1, 0,
				 h->noconf_tx[i].fqid);
		for (j = 0; j < smp_load_acquire(&h->noconf_tx[i].nflow); j++)
			fdo_fq_probe_one(i, h->noconf_tx[i].ifindex, j,
					 h->noconf_tx[i].users[j],
					 h->noconf_tx[i].flow_fqid[j]);
		shown++;
	}

	mutex_unlock(&h->lock);

	if (!shown)
		pr_info("fdo: FQ-PROBE: no no-confirm TX FQs cached yet (no HW flow inserted)\n");
	return 0;
}

static const struct kernel_param_ops fdo_fq_probe_ops = {
	.set = fdo_fq_probe_set,
	/* write-only trigger; no .get */
};
module_param_cb(fq_probe, &fdo_fq_probe_ops, NULL, 0200);
MODULE_PARM_DESC(fq_probe,
		 "T-M6-8 diagnostic: write 1 to log no-confirm TX FQ state + backlog (frm_cnt) via QMan QUERYFQ_NP");

/*
 * A6-LOSS step6 DIAGNOSTIC: live CGR congestion-state probe.
 *
 * dpaa_eth.c's dpaa_fq_init() already places every FQ_TYPE_TX_NO_CONFIRM FQ
 * (the no-confirm TX FQs this module caches in h->noconf_tx[]) into the
 * owning netdev's own egress CGR (QM_FQCTRL_CGE set, fqd.cgid =
 * priv->cgr_data.cgr.cgrid, CS tail-drop + CSCN enabled at CGR init time
 * with a 256 MiB threshold on 10G ports). That CGR's cgrid is private to
 * dpaa_eth and not exported, so this probe cannot name which cgrid belongs
 * to eth3/eth4 -- it instead calls the exported qman_query_cgr_congested()
 * across the full 0..255 cgrid space and logs only the IDs currently
 * reporting congested=1. QUERYCGR is a read-only QMan management command
 * (same class as QUERYFQ_NP); this touches no datapath state.
 *
 * Decisive question this answers: when h->noconf_tx[]'s frm_cnt/byte_cnt
 * (per fq_probe) show a deep, sustained backlog on a no-confirm TX FQ, does
 * ANY CGR ever actually report congested=1? If none do despite a backlog
 * far above the configured 256 MiB CS threshold, the CGR's congestion
 * integrator is not being updated by the FE hardware's direct ENQUEUE_PKT
 * dispatch into that FQ -- i.e. CGR/CSTD is cosmetically configured on the
 * FQD but functionally inert for this producer path, and a per-FQ FQTD
 * threshold (evaluated locally against the FQD's own counters, not routed
 * through a separate CG integrator) becomes the next candidate instead.
 */
static int fdo_cgr_probe_set(const char *val, const struct kernel_param *kp)
{
	unsigned int i, hits = 0;
	bool trig;
	int rc;

	rc = kstrtobool(val, &trig);
	if (rc)
		return rc;
	if (!trig)
		return 0;

	for (i = 0; i < 256; i++) {
		struct qman_cgr cgr = { .cgrid = i };
		bool congested = false;

		rc = qman_query_cgr_congested(&cgr, &congested);
		if (rc)
			continue; /* unallocated/invalid cgrid: expected for most IDs */
		if (congested) {
			pr_info("fdo: CGR-PROBE cgrid=%u congested=1\n", i);
			hits++;
		}
	}

	pr_info("fdo: CGR-PROBE scan done: %u/%u cgrid(s) congested\n", hits, 256);
	return 0;
}

static const struct kernel_param_ops fdo_cgr_probe_ops = {
	.set = fdo_cgr_probe_set,
	/* write-only trigger; no .get */
};
module_param_cb(cgr_probe, &fdo_cgr_probe_ops, NULL, 0200);
MODULE_PARM_DESC(cgr_probe,
		 "A6-LOSS diagnostic: write 1 to scan cgrid 0-255 via qman_query_cgr_congested() and log congested IDs");

/* ------------------------------------------------------------------------- */
/* M1 coarse dataplane mode-switch (control-plane plumbing; ships dormant)    */
/* ------------------------------------------------------------------------- */

/* F-109: debugfs_fe_write(), debugfs_fe_read(), and parse_enq_offset()
 * DELETED.  All callers now use kernel API:
 *   - fman_pcd_fe_disengage() replaces debugfs_fe_write("fe_arm", ...)
 *   - fman_pcd_fe_enq_get_offset() replaces debugfs_fe_read("fe_enq", ...)
 *   - fman_pcd_fe_flow_add() replaces fdo_debugfs_fe_flow_write()
 * Debugfs is for diagnostics only (Decision 10, 2026-07-19).
 */

/* Accessor for ENQ FE offset (used by flow_offload REPLACE handler).
 * F-110: READ_ONCE() — this is called lockless from the flow offload
 * hot path.  The writer (engage) holds h->lock and uses WRITE_ONCE(). */
unsigned long fdo_hw_get_enq_fe_off(void)
{
	return READ_ONCE(fdo_hw_enq_fe_off);
}
EXPORT_SYMBOL_GPL(fdo_hw_get_enq_fe_off);

/* Defined further down with the per-flow fast path; forward-declared here. */
static struct fdo_hw_port *fdo_hw_port_slot_get(struct fdo_hw_pcd *h,
						u8 port_id);
static int fdo_hw_fe_engage_locked(struct fdo_hw_pcd *h, struct fdo_hw_port *p,
				   enum fman_pcd_fe_profile profile);

/*
 * Engage/disengage the coarse S0<->S1 PCD mode-switch on one FMan RX port.
 * These forward to the board-exported fman_pcd_offload_engage()/_disengage()
 * (board patch 0129) - the EXACT reversible KGSE_CCBS graft sequence proven by
 * the cc_test harness + 100x soak.  A per-port "engaged" flag makes both
 * idempotent so a double-engage / stray-disengage is a safe no-op, and
 * teardown reverts any port left engaged.  M1 carries no classification
 * semantics and is NOT wired to a traffic path - this is control-plane
 * plumbing only (the traffic-carrying engage is blocked on M2 AC_CC
 * disposition).  Triggered manually via /sys/kernel/debug/fdo/offload; M7
 * routes `set interfaces ethernet eth<n> offload fdo` here.
 *
 * @from_flow: the caller is the lazy flowtable REPLACE path
 * (fdo_hw_port_bind()). It may only (re)arm a port the operator has enabled,
 * i.e. one with a non-zero family mask, and never applies the both-families
 * compatibility default below. Checked under h->lock, which
 * fdo_hw_offload_disengage() also holds while clearing the mask, so a
 * flowtable callback can never re-engage a port after `delete ... offload`.
 */
static int fdo_hw_offload_engage_profile(u8 hw_port_id,
					 enum fman_pcd_fe_profile profile,
					 bool from_flow, u8 family_mask,
					 u64 expected_role_policy_seq,
					 bool skip_g4)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_port *p;
	u8 family;
	int rc;

	if (!h)
		return -ENODEV;
	if (!READ_ONCE(fdo_hw_ready))
		return -EAGAIN;

	mutex_lock(&h->lock);

	if (hw_port_id >= ARRAY_SIZE(fdo_hw_role_policy_seq)) {
		rc = -EINVAL;
		goto out_unlock;
	}
	if (expected_role_policy_seq &&
	    fdo_hw_role_admin_disabled[hw_port_id]) {
		rc = -EACCES;
		goto out_unlock;
	}
	if (expected_role_policy_seq &&
	    expected_role_policy_seq != fdo_hw_role_policy_seq[hw_port_id]) {
		rc = -ESTALE;
		goto out_unlock;
	}

	if (from_flow && !fdo_hw_port_family_get(hw_port_id)) {
		rc = -ENODEV;	/* administratively disabled: stay in software */
		goto out_unlock;
	}

	p = fdo_hw_port_slot_get(h, hw_port_id);
	if (!p) {
		rc = -ENOSPC;
		goto out_unlock;
	}

	if (p->fe_retained) {
		rc = -ESHUTDOWN;
		goto out_unlock;
	}
	if (p->teardown_in_progress) {
		rc = -EAGAIN;
		goto out_unlock;
	}

	family = family_mask ? family_mask : fdo_hw_port_family_get(hw_port_id);
	if (!family)
		family = FDO_FAM_V4 | FDO_FAM_V6;
	if (fdo_hw_family_seq_exhausted ||
	    (fdo_hw_family_seq == U64_MAX &&
	     family != fdo_hw_port_family_get(hw_port_id))) {
		rc = -EOVERFLOW;
		goto out_unlock;
	}

	if (p->offload_engaged) {
		/* Same profile is idempotent; another one needs a disengage. */
		rc = p->engaged_profile == profile ? 0 : -EBUSY;
		if (rc)
			fdo_pr_err("hw: port 0x%02x already engaged with profile %d\n",
				   hw_port_id, p->engaged_profile);
		else
			fdo_hw_set_family_locked(hw_port_id, family);
		goto out_unlock;
	}

	/*
	 * The unified 46-byte scheme is family-neutral. Publish the selected
	 * mask only after a successful arm so failed or transitioning ports
	 * cannot admit flows.
	 */

	/* F-092: Build + arm FE-VM via kernel API (not debugfs).
	 * fman_pcd_fe_engage() now builds the full VM chain via
	 * __fman_pcd_fe_build_vm_chain(), creates the CONT_LOOKUP scaffold
	 * with numKeys=1 (F-091), and arms the port for FE-VM dispatch.
	 * This replaces the debugfs bridge — debugfs is for diagnostics only.
	 *
	 * F-157 (2026-08-01) historically passed a module-global QMan FQ
	 * pinned to channel 0x801 = eth4/MAC10 TX as
	 * the shared FE-VM ENQ-singleton target. That is WRONG for any ingress
	 * port other than eth4: the shared ENQ singleton feeds the record's
	 * next-FE for flows inserted WITHOUT a per-egress action.tx_fqid, so a
	 * non-eth4 ingress flow would enqueue onto eth4's channel and the dpaa
	 * driver drops the cross-port frame (E25/E26). Five-port readiness:
	 * pass 0 so the shared ENQ singleton falls back to the generic 0x200
	 * builder default (F-175), decoupling it from eth4. The production
	 * routed HIT terminal is per-egress via action.tx_fqid (F-198/F-199)
	 * and is unaffected; the CC MISS disposition is already per-ingress-port
	 * via fman_pcd_resolve_miss_fqid() inside fman_pcd_fe_engage().
	 */
	/* Keep FDO's callbacks and owners resident until the port is cleanly
	 * disengaged. An engage error may have left hardware state behind. */
	if (!try_module_get(THIS_MODULE)) {
		rc = -ENODEV;
		goto out_unlock;
	}
	p->module_pinned = true;
	rc = fdo_hw_fe_engage_locked(h, p, profile);
	if (rc) {
		p->fe_retained = true;
		fdo_hw_set_family_locked(hw_port_id, 0);
		fdo_pr_err("hw: fman_pcd_fe_engage port 0x%02x failed: %d; FE ownership retained\n",
			   hw_port_id, rc);
		goto out_unlock;
	}

	/* F-109: Capture ENQ FE offset via kernel API instead of
	 * debugfs loopback (filp_open + kernel_read + sscanf).
	 * F-110: WRITE_ONCE() — paired with READ_ONCE() in the
	 * lockless flow_offload REPLACE hot path. */
	WRITE_ONCE(fdo_hw_enq_fe_off, fman_pcd_fe_enq_get_offset(h->fman));
	fdo_pr_info("hw: ENQ FE offset 0x%lx (kernel API)\n",
		    fdo_hw_enq_fe_off);

	/*
	 * Enable silicon HIT-release on all FMan TX ports so that
	 * HIT frames bypass QMan and go directly to the wire.
	 * F-108: Refcount-guarded — only enable hardware bypass on the
	 * first engage (0→1 transition).  Subsequent engages on other
	 * ports increment the refcount without touching hardware.
	 * Reversed symmetrically in fdo_hw_offload_disengage() so the
	 * S1→S0 cycle restores the TX-confirm bit to its S0 default and
	 * `pcd-snapshot diff` stays byte-clean (DUAL-DATAPLANE.md M1
	 * reversibility contract).  Also reversed in fdo_hw_pcd_teardown()
	 * for module-unload cleanup as a belt-and-suspenders.
	 */
	/*
	 * 2026-08-21 LEAK FIX: the global TX-confirm bypass
	 * (fman_port_set_silicon_hit_release_all) is REMOVED. It set
	 * NIA_BMI_AC_TX_RELEASE on EVERY TX port, which suppressed the
	 * TX-confirm FD for the kernel's confirmed egress_fqs[] too, so any
	 * kernel-forwarded skb (software flowtable / plain forward) on those
	 * ports was never freed -> ~1.7 GB/s skbuff_head leak -> OOM. No-
	 * confirm behaviour is now provided PER-FRAME by the per-egress-port
	 * no-confirm FQ (F-198/F-199, B0V=0/EBD=1) that the HIT record's
	 * ENQUEUE_PKT targets via fdo_hw_resolve_oif_fqid(); the resolver now
	 * fails closed (SW forward) rather than using a confirmed FQ, so a
	 * HIT frame never lands on a confirmed FQ. Nothing to arm here.
	 */

	p->offload_engaged = true;
	p->engaged_profile = profile;
	if (profile == FMAN_PCD_FE_PROFILE_ROUTED) {
		clear_bit(hw_port_id, fdo_hw_port_l2);
		clear_bit(hw_port_id, fdo_hw_port_l2_only);
	} else {
		set_bit(hw_port_id, fdo_hw_port_l2);
		set_bit(hw_port_id, fdo_hw_port_l2_only);
	}
	/* F-323 (G4): attach optional opt-in secondary classes BEFORE opening
	 * family admission so concurrent REPLACE never routes UDP to row 0.
	 * Skip when engaging a mixed-profile bridge member (G5b will attach
	 * ETH HXS L2_DA immediately under rtnl). */
	p->g4_esp_suspended_for_l2 = false;
	p->g4_suspended_for_l2 = skip_g4 && READ_ONCE(fdo_g4_udp_class);
	if (!skip_g4)
		fdo_hw_g4_attach_port(h, p);
	fdo_hw_set_family_locked(hw_port_id, family);
	/* F-266: optional; a failure leaves the port engaged without it. */
	fdo_hw_punt_apply(h, p, fdo_hw_punt_wanted(p));
	fdo_pr_info("hw: offload ENGAGED on port 0x%02x (S0->S1)\n", hw_port_id);

out_unlock:
	mutex_unlock(&h->lock);
	return rc;
}

int fdo_hw_offload_engage(u8 hw_port_id)
{
	return fdo_hw_offload_engage_profile(hw_port_id,
					     FMAN_PCD_FE_PROFILE_ROUTED, false, 0,
					     0, false);
}
EXPORT_SYMBOL_GPL(fdo_hw_offload_engage);

static int fdo_hw_resolve_iif_port(u32 ifindex, u8 *port_id);
static int fdo_hw_resolve_oif_fqid(u32 ifindex, u32 classid, u32 flow_hash,
				   u32 *fqid, bool allow_alloc, int *slotp);

static int fdo_hw_b2_port_of(const char *ifname, u8 *port_id)
{
	struct net_device *dev = dev_get_by_name(&init_net, ifname);
	int rc;

	if (!dev)
		return -ENODEV;
	rc = fdo_hw_resolve_iif_port(dev->ifindex, port_id);
	dev_put(dev);
	return rc;
}

/*
 * T1(f): synchronously withdraw every software owner (bridge, routed/PPPoE,
 * WGFP) anchored on @hw_port_id under rtnl before asking FMan to disarm the
 * port's FE table. Callers close admission first so no new owner can slip in.
 */
static int fdo_hw_offload_quiesce_port_owners(u8 hw_port_id)
{
	struct net_device *dev;
	int ifindex = 0;
	int brc, frc, wrc, mrc;

	ASSERT_RTNL();
	dev = fdo_hw_port_netdev(hw_port_id);
	if (dev)
		ifindex = dev->ifindex;
	brc = fdo_bridge_port_quiesce(hw_port_id);
	frc = fdo_flow_port_withdraw(hw_port_id, ifindex);
	mrc = fdo_mc_dev_quiesce(hw_port_id, ifindex);
	wrc = dev ? dpaa_wgfp_port_quiesce(dev) : 0;
	if (!brc && !frc && !wrc && !mrc)
		wrc = fdo_xfrm_port_quiesce(hw_port_id);
	if (brc)
		return brc;
	if (frc)
		return frc;
	if (mrc)
		return mrc;
	return wrc;
}

/*
 * Restore @fam after a clean preflight -EBUSY on role_prepare, ONLY if the
 * port is still engaged, unretained, admin-enabled, policy_seq unchanged, and
 * its netdev is not unregistering.
 */
static void fdo_hw_role_restore_family(struct fdo_hw_pcd *h, u8 hw_port_id,
				       u8 fam, u64 policy_seq)
{
	struct net_device *dev = fdo_hw_port_netdev(hw_port_id);
	unsigned int i;
	bool unreg = false;

	if (!h || !fam)
		return;
	mutex_lock(&h->lock);
	if (dev) {
		for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
			if (h->noconf_tx[i].dev == dev &&
			    (h->noconf_tx[i].unregistered ||
			     h->noconf_tx[i].retained)) {
				unreg = true;
				break;
			}
		}
	}
	if (!unreg && !fdo_hw_role_admin_disabled[hw_port_id] &&
	    fdo_hw_role_policy_seq[hw_port_id] == policy_seq) {
		for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
			struct fdo_hw_port *p = &h->port[i];

			if (p->in_use && p->port_id == hw_port_id &&
			    p->offload_engaged && !p->fe_retained &&
			    !p->teardown_in_progress) {
				fdo_hw_set_family_locked(hw_port_id, fam);
				break;
			}
		}
	}
	mutex_unlock(&h->lock);
}

/*
 * Bridge plan D1 port role: engage @hw_port_id with @profile, disengaging it
 * first if it is armed with another one. NETDEV_PRECHANGEUPPER uses the
 * prepare/commit split: a successful prepare means FMan's readback-confirmed
 * detach completed, while the saved family mask lets bridge reconciliation
 * finish or roll back the generated role transition.
 */
int fdo_hw_offload_role_prepare(u8 hw_port_id,
				enum fman_pcd_fe_profile profile,
				bool if_engaged, u8 *family_mask,
				bool *detached, u64 *policy_seq,
				u64 expected_policy_seq)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	u8 fam, old_fam;
	bool engaged = false, other = false, retained = false, transitioning = false;
	unsigned int i;

	if (!family_mask || !detached || !policy_seq ||
	    profile >= FMAN_PCD_FE_PROFILE_NR ||
	    hw_port_id >= ARRAY_SIZE(fdo_hw_role_policy_seq))
		return -EINVAL;
	*detached = false;
	*policy_seq = 0;
	if (!h) {
		if (!if_engaged)
			return -ENODEV;
		*family_mask = 0;	/* no PCD: nothing can be engaged */
		return 0;
	}
	mutex_lock(&h->lock);
	if (expected_policy_seq &&
	    expected_policy_seq != fdo_hw_role_policy_seq[hw_port_id]) {
		mutex_unlock(&h->lock);
		return -ESTALE;
	}
	if (!fdo_hw_role_policy_seq[hw_port_id])
		fdo_hw_role_policy_seq[hw_port_id] = 1;
	*policy_seq = fdo_hw_role_policy_seq[hw_port_id];
	old_fam = fdo_hw_port_family_get(hw_port_id);
	fam = *family_mask ? *family_mask : old_fam;
	*family_mask = fam;
	for (i = 0; i < FDO_HW_MAX_PORTS; i++)
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			retained = h->port[i].fe_retained;
			transitioning = h->port[i].teardown_in_progress;
			engaged = h->port[i].offload_engaged;
			other = engaged && h->port[i].engaged_profile != profile;
		}
	/*
	 * A bridge join/leave only re-roles a port the operator engaged. An
	 * idle, cleanly admin-disabled, retained or tearing-down port
	 * (offload_engaged == false) needs no FE change, so it must never
	 * veto the topology change. A port still armed in the wrong profile
	 * after a failed disengage_admin (engaged && other) must still fail
	 * closed below instead of entering a bridge with the wrong FE table.
	 */
	if (if_engaged && (!engaged || (!other && (!fam ||
					fdo_hw_role_admin_disabled[hw_port_id])))) {
		mutex_unlock(&h->lock);
		*family_mask = 0;
		return 0;
	}
	if (fdo_hw_role_admin_disabled[hw_port_id]) {
		mutex_unlock(&h->lock);
		return -EACCES;
	}
	if (!READ_ONCE(fdo_hw_ready)) {
		mutex_unlock(&h->lock);
		return -EAGAIN;
	}
	if (!retained && !transitioning && other)
		fdo_hw_set_family_locked(hw_port_id, 0);
	mutex_unlock(&h->lock);

	if (retained)
		return -ESHUTDOWN;
	if (transitioning)
		return -EAGAIN;
	if (other) {
		int rc;

		fdo_pr_info("hw: port 0x%02x role change to profile %d\n",
			    hw_port_id, profile);
		/* Keep admission intentionally closed if owner withdrawal fails
		 * (unsettled records remain and must not be superseded). */
		rc = fdo_hw_offload_quiesce_port_owners(hw_port_id);
		if (rc)
			return rc;
		rc = fdo_hw_offload_disengage(hw_port_id);
		if (rc == -EBUSY)
			fdo_hw_role_restore_family(h, hw_port_id, old_fam,
						   *policy_seq);
		if (rc)
			return rc;
		*detached = true;
	}
	return 0;
}

int fdo_hw_offload_role_commit(u8 hw_port_id,
			       enum fman_pcd_fe_profile profile,
			       u8 family_mask, u64 policy_seq)
{
	struct net_device *dev;
	bool skip_g4 = false;

	if (!family_mask)
		return 0;
	ASSERT_RTNL();
	dev = fdo_hw_port_netdev(hw_port_id);
	if (dev && fdo_bridge_port_wants_l2_class(dev))
		skip_g4 = true;
	return fdo_hw_offload_engage_profile(hw_port_id, profile, false,
					     family_mask, policy_seq, skip_g4);
}

int fdo_hw_offload_engage_role(u8 hw_port_id, enum fman_pcd_fe_profile profile,
			       bool if_engaged, u8 family_mask)
{
	u8 saved;
	u64 policy_seq, expected_policy_seq;
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	bool detached;
	int rc;

	if (!h)
		return -ENODEV;
	if (hw_port_id >= ARRAY_SIZE(fdo_hw_role_policy_seq))
		return -EINVAL;
	mutex_lock(&h->lock);
	++fdo_hw_role_policy_seq[hw_port_id];
	fdo_hw_role_admin_disabled[hw_port_id] = false;
	saved = family_mask ? family_mask : fdo_hw_port_family_get(hw_port_id);
	if (!saved)
		saved = FDO_FAM_V4 | FDO_FAM_V6;
	expected_policy_seq = fdo_hw_role_policy_seq[hw_port_id];
	mutex_unlock(&h->lock);
	rc = fdo_hw_offload_role_prepare(hw_port_id, profile, if_engaged,
					 &saved, &detached, &policy_seq,
					 expected_policy_seq);
	if (rc || (if_engaged && !saved))
		return rc;
	return fdo_hw_offload_role_commit(hw_port_id, profile, saved, policy_seq);
}

/* T-M6-2 B2 (debugfs only): engage @ifname's port with the L2_DA profile. */
int fdo_hw_b2_l2_engage(const char *ifname)
{
	u8 port;
	int rc = fdo_hw_b2_port_of(ifname, &port);

	return rc ? rc : fdo_hw_offload_engage_role(
		port, FMAN_PCD_FE_PROFILE_L2_DA, false, 0);
}

/* Manual records bypass bridge ownership and synchronous withdrawal. */
int fdo_hw_b2_l2_record(const char *iifname, const u8 *key,
			const char *oifname, bool add)
{
	pr_warn_ratelimited("fdo: bridge: manual FE add/delete disabled; ownership is not tracked\n");
	return -EOPNOTSUPP;
}

struct fdo_hw_fe_transition {
	struct fdo_hw_pcd *hw;
	struct fdo_hw_port *port;
	u8 port_id;
	bool remove_dependents;
	bool prepared;
};

static int fdo_hw_fe_prepare_disengage(void *data)
{
	struct fdo_hw_fe_transition *transition = data;
	int rc;

	transition->prepared = true;
	fdo_hw_set_family_locked(transition->port_id, 0);
	if (transition->port_id < ARRAY_SIZE(fdo_hw_port_udp_class))
		WRITE_ONCE(fdo_hw_port_udp_class[transition->port_id], 0);
	/* F-332: always disarm F-266 control punt before FE disarm tears down
	 * the port's secondary miss_rss KeyGen scheme (including re-engage). */
	rc = fdo_hw_punt_apply(transition->hw, transition->port, 0);
	if (rc)
		return rc;
	if (transition->remove_dependents) {
		rc = fdo_vlan_cc_teardown_port(transition->port_id);
		if (rc)
			return rc;
	}
	return 0;
}

int fdo_hw_offload_disengage(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_fe_transition transition;
	struct fdo_hw_port *p;
	bool drop_module_ref;
	unsigned int i;
	int rc;

	if (!h)
		return -ENODEV;

	mutex_lock(&h->lock);

	p = NULL;
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			p = &h->port[i];
			break;
		}
	}
	if (!p) {
		fdo_hw_set_family_locked(hw_port_id, 0);
		mutex_unlock(&h->lock);
		return 0;               /* idempotent no-op */
	}
	if (p->fe_retained) {
		fdo_hw_set_family_locked(hw_port_id, 0);
		mutex_unlock(&h->lock);
		return -ESHUTDOWN;
	}
	if (p->teardown_in_progress) {
		fdo_hw_set_family_locked(hw_port_id, 0);
		mutex_unlock(&h->lock);
		return -EAGAIN;
	}
	if (!p->offload_engaged) {
		fdo_hw_set_family_locked(hw_port_id, 0);
		mutex_unlock(&h->lock);
		return 0;
	}

	/*
	 * Hold FE ownership from the busy check through dependent teardown.
	 * The callback closes admission and removes punt/CC state before FE
	 * disarm; a preflight -EBUSY leaves the entire FDO state unchanged.
	 */
	transition = (struct fdo_hw_fe_transition) {
		.hw = h, .port = p, .port_id = hw_port_id,
		.remove_dependents = true,
	};
	rc = fman_pcd_fe_disengage_prepared(h->fman, hw_port_id,
					   fdo_hw_fe_prepare_disengage, &transition);
	if (rc == -EBUSY && !transition.prepared) {
		mutex_unlock(&h->lock);
		return rc;
	}
	if (rc && !transition.prepared)
		fdo_hw_set_family_locked(hw_port_id, 0);
	p->fe_retained = rc != 0;

	/*
	 * Reverse the FMan-global TX-confirm bypass set at engage so the
	 * S1→S0 cycle restores the silicon HIT-release bit to its S0
	 * default.  Mirrors the engage-side call at line ~598; keeps
	 * `pcd-snapshot diff` byte-clean per the DUAL-DATAPLANE.md M1
	 * reversibility contract.
	 * 2026-08-21 LEAK FIX: global TX-confirm bypass removed (see engage);
	 * nothing to clear here.
	 */

	p->offload_engaged = false;
	{
		bool had_l2 = p->engaged_profile == FMAN_PCD_FE_PROFILE_L2_DA ||
			      p->l2_class != 0;

		if (!rc) {
			p->g4_udp_class = 0;
			p->g4_esp_class = 0;
			p->l2_class = 0;
			p->g4_suspended_for_l2 = false;
			p->g4_esp_suspended_for_l2 = false;
		}
		p->teardown_in_progress = !rc;
		p->l2_tearing_down = !rc && had_l2;
	}
	/* Once the prepared detach began, L2 admission must stay closed even if
	 * its final readback or teardown failed. */
	clear_bit(hw_port_id, fdo_hw_port_l2);
	clear_bit(hw_port_id, fdo_hw_port_l2_only);
	mutex_unlock(&h->lock);

	if (rc) {
		fdo_pr_err("hw: offload disengage port 0x%02x incomplete: %d; FE/PLCR owners retained\n",
			   hw_port_id, rc);
		return rc;
	}

	fdo_bridge_forget_port(hw_port_id);

	/* Also retry withdrawal if this port's family was already cleared. */
	fdo_flow_pppoe_flush();

	mutex_lock(&h->lock);
	p->teardown_in_progress = false;
	p->l2_tearing_down = false;
	drop_module_ref = p->module_pinned;
	p->module_pinned = false;
	mutex_unlock(&h->lock);
	if (drop_module_ref)
		module_put(THIS_MODULE);
	fdo_pr_info("hw: offload DISENGAGED on port 0x%02x (S1->S0)\n", hw_port_id);
	return 0;
}
EXPORT_SYMBOL_GPL(fdo_hw_offload_disengage);

static int fdo_hw_offload_quiesce_port(u8 hw_port_id)
{
	int rc;

	rc = fdo_hw_offload_quiesce_port_owners(hw_port_id);
	if (rc)
		return rc;
	return fdo_hw_offload_disengage(hw_port_id);
}

int fdo_hw_offload_disengage_admin(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	bool owned = false;
	unsigned int i;

	if (!h)
		return -ENODEV;
	if (hw_port_id >= ARRAY_SIZE(fdo_hw_role_policy_seq))
		return -EINVAL;
	mutex_lock(&h->lock);
	fdo_hw_role_admin_disabled[hw_port_id] = true;
	++fdo_hw_role_policy_seq[hw_port_id];
	fdo_hw_set_family_locked(hw_port_id, 0);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		struct fdo_hw_port *p = &h->port[i];

		if (p->in_use && p->port_id == hw_port_id) {
			owned = p->offload_engaged || p->teardown_in_progress ||
				p->fe_retained;
			break;
		}
	}
	mutex_unlock(&h->lock);
	/*
	 * VyOS disengages every port without `offload ipv4|ipv6` on each
	 * commit. A port that is not engaged anchors no ingress owner (all
	 * admission needs a non-zero family), and egress through it stays
	 * valid, so quiescing it would only revoke unrelated SW flows and
	 * fail on any FE orphan elsewhere.
	 */
	if (!owned)
		return 0;
	return fdo_hw_offload_quiesce_port(hw_port_id);
}
EXPORT_SYMBOL_GPL(fdo_hw_offload_disengage_admin);

/* ------------------------------------------------------------------------- */
/* Legacy ABI stubs (consumers/tests still name these; Stage C removes them)  */
/* ------------------------------------------------------------------------- */

/*
 * Under the board substrate fdo.ko owns no fman_pcd_cc_node objects (the
 * CC tree lives inside fsl_dpa.ko, addressed by (struct fman *, port_id)),
 * so these per-port node accessors always return NULL.  Kept as ABI stubs
 * until the consumers/tests that still name them are cleaned up in Stage C.
 */
struct fman_pcd_cc_node *
fdo_hw_pcd_cc_v4_tcp_for_port(u8 hwport_id)
{
	(void)hwport_id;
	return NULL;
}
EXPORT_SYMBOL_GPL(fdo_hw_pcd_cc_v4_tcp_for_port);

struct fman_pcd_cc_node *
fdo_hw_pcd_cc_v4_udp_for_port(u8 hwport_id)
{
	(void)hwport_id;
	return NULL;
}
EXPORT_SYMBOL_GPL(fdo_hw_pcd_cc_v4_udp_for_port);

int fdo_hw_port_bind(u8 port_id, enum fdo_hw_dir dir,
		     struct net_device *ingress_dev)
{
	int rc;

	/* Bridge plan D1: a pure L2_DA port carries no routed flows. Mixed-profile
	 * IRB bridge ports keep ROUTED on row 0 and are admitted here. Quiet
	 * -ENODEV keeps pure-L2 flows in software without a per-flow log line. */
	if (test_bit(port_id, fdo_hw_port_l2_only))
		return -ENODEV;

	/*
	 * A successful FLOW_CLS_REPLACE must arm the ingress FE pipeline
	 * before it can add an ehash record.  fman_pcd_fe_engage() publishes
	 * the per-port FE workspace and the shared ENQ FE offset consumed by
	 * fdo_fe_flow_insert().  The wrapper is idempotent for subsequent
	 * flows on this port.  It refuses (-ENODEV, quiet SW fallback) a port
	 * whose family mask is 0: only the operator's `offload ipv4|ipv6`
	 * (genl FDO_CMD_ENGAGE) may enable a port, never traffic.
	 */
	rc = fdo_hw_offload_engage_profile(port_id,
					   FMAN_PCD_FE_PROFILE_ROUTED, true, 0,
					   0, false);
	if (rc && rc != -ENODEV)
		fdo_pr_warn("hw: port-bind engage port 0x%02x dir=%u dev=%s failed: %d\n",
			    port_id, dir,
			    ingress_dev ? netdev_name(ingress_dev) : "?", rc);
	return rc;
}
EXPORT_SYMBOL_GPL(fdo_hw_port_bind);

int fdo_hw_port_unbind(u8 port_id)
{
	(void)port_id;
	return 0;
}
EXPORT_SYMBOL_GPL(fdo_hw_port_unbind);

/*
 * T-M6-8 R4c-3: re-assert the FE-VM ehash graft on an FDO-engaged port after
 * the VLAN CC tree that was fronting it is torn down.
 *
 * Historically, while VLAN CC flows existed, fdo_vlan_cc grafted the port to a
 * CC tree (RCCB -> CC, CC miss -> FE_ENTER) so routed/NAT reached ehash via the
 * miss row. When the LAST VLAN flow was deleted, fman_cc_tree_destroy reverted the
 * port to bare RSS (RCCB=0) — which would silently drop routed/NAT off the
 * ehash HW path onto the software RSS path until the next port re-engage.
 * fman_pcd_fe_engage() alone will NOT fix this: the port's fe_port_armed bit is
 * still set, so it returns early without re-writing the RCCB. Do a full
 * disengage->engage cycle instead: disengage clears the armed bit and the FE
 * chain stays warm (F-136), so the re-engage cheaply re-writes RCCB -> FE_ENTER
 * and re-captures the ENQ FE offset. Only touches ports we actually engaged.
 * Legacy exported helper; no in-tree callers. Process context; takes h->lock.
 * Its retained-owner checks do not prove hardware quiescence.
 */
int fdo_hw_fe_reengage(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_fe_transition transition;
	struct fdo_hw_port *p;
	u8 family;
	unsigned int i;
	int rc = 0;

	if (!h)
		return -ENODEV;

	mutex_lock(&h->lock);
	p = NULL;
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			p = &h->port[i];
			break;
		}
	}
	/* Only re-assert on a port FDO actually has engaged. An L2_DA (bridge)
	 * port has no VLAN CC tree to restore from, and a routed re-engage
	 * would swap its L2 table for a routed one under live bridge records
	 * (B7b run 2026-10-19: every later 16-byte L2 add failed -EINVAL). */
	if (!p || !p->offload_engaged ||
	    p->engaged_profile != FMAN_PCD_FE_PROFILE_ROUTED) {
		mutex_unlock(&h->lock);
		return 0;
	}

	family = fdo_hw_port_family_get(hw_port_id);
	if (fdo_hw_family_seq_exhausted ||
	    (family && fdo_hw_family_seq >= U64_MAX - 1)) {
		mutex_unlock(&h->lock);
		return -EOVERFLOW;
	}
	transition = (struct fdo_hw_fe_transition) {
		.hw = h, .port = p, .port_id = hw_port_id,
	};
	rc = fman_pcd_fe_disengage_prepared(h->fman, hw_port_id,
					   fdo_hw_fe_prepare_disengage, &transition);
	if (rc == -EBUSY && !transition.prepared) {
		mutex_unlock(&h->lock);
		return rc;
	}
	if (!rc) {
		p->g4_udp_class = 0;
		p->g4_esp_class = 0;
		p->l2_class = 0;
		p->g4_suspended_for_l2 = false;
		p->g4_esp_suspended_for_l2 = false;
		clear_bit(hw_port_id, fdo_hw_port_l2);
		rc = fdo_hw_fe_engage_locked(h, p, FMAN_PCD_FE_PROFILE_ROUTED);
	}
	if (rc) {
		p->offload_engaged = false;
		p->fe_retained = true;
		fdo_hw_set_family_locked(hw_port_id, 0);
		fdo_pr_warn("hw: FE re-engage port 0x%02x after VLAN CC teardown failed: %d\n",
			    hw_port_id, rc);
	} else {
		WRITE_ONCE(fdo_hw_enq_fe_off,
			   fman_pcd_fe_enq_get_offset(h->fman));
		fdo_hw_g4_attach_port(h, p);
		fdo_hw_set_family_locked(hw_port_id, family);
		/* F-332: re-arm F-266 control punt against the new miss_rss scheme. */
		(void)fdo_hw_punt_apply(h, p, fdo_hw_punt_wanted(p));
		fdo_pr_info("hw: FE re-engaged port 0x%02x after VLAN CC teardown (RCCB restored)\n",
			    hw_port_id);
	}
	mutex_unlock(&h->lock);
	return rc;
}
EXPORT_SYMBOL_GPL(fdo_hw_fe_reengage);

u32 fdo_priv_pack_hw_flow_id(u16 node_token, u16 key_idx)
{
	/* Debug helper kept for ABI; xarray cookies are the live form. */
	return ((u32)node_token << 16) | (u32)key_idx;
}
EXPORT_SYMBOL_GPL(fdo_priv_pack_hw_flow_id);

void fdo_priv_unpack_hw_flow_id(u32 hw_flow_id,
				u16 *node_token, u16 *key_idx)
{
	if (node_token)
		*node_token = (u16)(hw_flow_id >> 16);
	if (key_idx)
		*key_idx    = (u16)(hw_flow_id & 0xffffu);
}
EXPORT_SYMBOL_GPL(fdo_priv_unpack_hw_flow_id);

/* ------------------------------------------------------------------------- */
/* Per-flow fast path                                                         */
/* ------------------------------------------------------------------------- */

/*
 * Resolve (or claim) the per-ingress-port shadow record for @port_id.
 * Returns NULL only when all FDO_HW_MAX_PORTS slots are already owned by
 * other ports.  Caller holds h->lock.
 */
static struct fdo_hw_port *fdo_hw_port_slot_get(struct fdo_hw_pcd *h, u8 port_id)
{
	unsigned int i, free_idx = FDO_HW_MAX_PORTS;

	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use) {
			if (h->port[i].port_id == port_id)
				return &h->port[i];
		} else if (free_idx == FDO_HW_MAX_PORTS) {
			free_idx = i;
		}
	}
	if (free_idx == FDO_HW_MAX_PORTS)
		return NULL;

	h->port[free_idx].in_use       = true;
	h->port[free_idx].port_id      = port_id;
	return &h->port[free_idx];
}

/*
 * T-M6-A4: non-allocating capacity probe. Returns true if @port_id already
 * has a slot OR a free slot exists, i.e. fdo_hw_port_slot_get() would succeed.
 * Caller holds h->lock. Pure read — no side effects, so a preflight that
 * ultimately fails elsewhere does not consume a port slot.
 */
static bool fdo_hw_port_slot_available(struct fdo_hw_pcd *h, u8 port_id)
{
	unsigned int i;
	bool have_free = false;

	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use) {
			if (h->port[i].port_id == port_id)
				return true;
		} else {
			have_free = true;
		}
	}
	return have_free;
}

/*
 * Map an FDO flow netdev ifindex to its ingress BMI hwport id via the board
 * resolver chain.  Returns -ENODEV for a non-DPAA / unknown ifindex (the
 * graceful SW-fallback signal).  FDO offload flows on this single-image board
 * live in the init namespace.
 */
static int fdo_hw_resolve_iif_port(u32 ifindex, u8 *port_id)
{
	struct net_device *dev;
	struct net_device *phys;
	struct fman_port *port;

	dev = dev_get_by_index(&init_net, ifindex);
	if (!dev)
		return -ENODEV;
	/*
	 * T-M6-8: if the flow's ingress/egress is an 802.1Q VLAN vif, the FMan
	 * BMI port lives on the physical lower device. Resolve through it. The
	 * VID + pop/push intent ride the flow VLAN match/actions, so this only
	 * corrects the port lookup. (Mirrors fdo_dpaa_get_fman_port_id.)
	 */
	phys = is_vlan_dev(dev) ? vlan_dev_real_dev(dev) : dev;
	port = dpaa_get_rx_fman_port(phys);
	if (!port) {
		dev_put(dev);
		return -ENODEV;
	}
	*port_id = fman_port_get_id(port);
	dev_put(dev);
	return 0;
}

/*
 * Map an FDO flow egress netdev ifindex to its TX QMan FQID (queue 0).
 * Returns -ENODEV for a non-DPAA / unknown ifindex.
 *
 * CR-013 (2026-09-15): @allow_alloc gates the COLD-CACHE path
 * (dpaa_alloc_offload_tx_fq(), which takes rtnl_lock()) separately from
 * the cache-hit fast path (no locking beyond what the caller already
 * holds). CR-012 fixed the *prewarm* call site's own rtnl_lock() but left
 * this function's cache-miss fallback still reachable from the flow-insert
 * hot path (fdo_hw_flow_preflight()/fdo_hw_flow_insert(), both called
 * under &flowtable->flow_block_lock) for any egress interface the prewarm
 * pass could never have warmed -- a non-DPAA netdev (e.g. a veth or
 * tunnel) that dpaa_get_rx_fman_port() can't map to a hw_port_id, or any
 * DPAA port whose own engage-time prewarm hasn't run yet. Found live via
 * PROVE_LOCKING during T-M6-2 B2 testing: a synthetic flow's egress
 * resolved to a veth ifindex, taking the exact same rtnl_lock()-under-
 * flow_block_lock path CR-012 already closed for the prewarm helper.
 *
 * Callers from the hot path MUST pass allow_alloc=false: a cache miss
 * fails closed (-ENODEV, keeping the flow in software) instead of ever
 * calling dpaa_alloc_offload_tx_fq(). This is the same FAIL-CLOSED
 * philosophy already used a few lines below for allocation failure --
 * extended to cover "cannot safely attempt allocation from here" too.
 * Only fdo_hw_prewarm_egress_fq() (genuinely safe process context, no
 * flow_block_lock held) passes allow_alloc=true.
 */
/* G10 Phase 5b: deterministic post-NAT 5-tuple hash shared verbatim with
 * dpaa_ceetm_select_queue() via dpaa_ceetm_flow_hash_5tuple() so unmarked
 * bulk flows stay on the exact same WBFS CQ across SW->HW offload handoff. */
static u32 fdo_hw_flow_key_hash(const struct fdo_flow_key *key)
{
	const void *saddr, *daddr;
	__be16 sport, dport;
	u8 ip_ver;

	if (!key)
		return 0;
	ip_ver = (key->l3_proto == FDO_FLOW_L3_IPV6) ? 6 : 4;
	saddr = (key->nat_flags & FDO_NATF_SNAT) ? key->nat_src_ip : key->src_ip;
	daddr = (key->nat_flags & FDO_NATF_DNAT) ? key->nat_dst_ip : key->dst_ip;
	sport = (key->nat_flags & FDO_NATF_SPAT) ? key->nat_sport : key->sport;
	dport = (key->nat_flags & FDO_NATF_DPAT) ? key->nat_dport : key->dport;
	return dpaa_ceetm_flow_hash_5tuple(ip_ver, key->l4_proto,
					   saddr, daddr, sport, dport);
}

static int fdo_hw_resolve_oif_fqid(u32 ifindex, u32 classid, u32 flow_hash,
				   u32 *fqid, bool allow_alloc, int *slotp)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_inst;
	struct net_device *dev;
	struct net_device *phys;
	u32 phys_ifindex;
	unsigned int slot;
	int rc;

	/* T-M7-2 S4 (2026-08-15): resolve a PER-EGRESS-INTERFACE NO-CONFIRM
	 * TX FQ for the FE hardware terminal. S1 used dpaa_get_tx_fqid(dev,0),
	 * the netdev's shared queue-0 TX FQ whose FQD has B0V=1 -> FMan emits
	 * a TX-confirm FD per frame -> per-CPU NAPI skb-free cost -> the
	 * ~2.2 Gbps TCP ceiling. dpaa_alloc_offload_tx_fq() (F-199) returns a
	 * dedicated FQ with B0V=0 (no confirmation) on the same channel; we
	 * cache it per ifindex so each egress port allocates exactly once.
	 * The FQ is owned by fsl_dpa (netdev dpaa_fq_list) — never destroyed
	 * here. Allocation failure keeps the flow in software. */
	dev = dev_get_by_index(&init_net, ifindex);
	if (!dev)
		return -ENODEV;

	/* T-M6-8: egress may be an 802.1Q VLAN vif; the DPAA TX FQ belongs to
	 * the physical lower device. Resolve + cache by the PHYSICAL ifindex so
	 * a vif and its parent share the one per-port no-confirm FQ. */
	phys = is_vlan_dev(dev) ? vlan_dev_real_dev(dev) : dev;
	phys_ifindex = phys->ifindex;

	/* G10 software-qdisc bypass guard: never offload past a non-offload
	 * software egress qdisc (cake, fq_codel root, non-offload htb, etc.)
	 * or egress tcx/clsact filter on either the VLAN vif or physical port. */
	if (!allow_alloc &&
	    (fdo_hw_dev_has_soft_qdisc(ifindex) ||
	     fdo_hw_dev_has_soft_qdisc(phys_ifindex))) {
		dev_put(dev);
		return -EOPNOTSUPP;
	}

	slot = phys_ifindex % FDO_HW_NOCONF_SLOTS;
	if (h) {
		mutex_lock(&h->lock);
		if (h->noconf_tx[slot].fqid &&
		    h->noconf_tx[slot].ifindex == phys_ifindex) {
			u32 ceetm_fq = 0;
			int ceetm_rc;

			if (h->noconf_tx[slot].unregistered ||
			    h->noconf_tx[slot].retained) {
				mutex_unlock(&h->lock);
				dev_put(dev);
				return -ENODEV;
			}
			if (h->noconf_tx[slot].ceetm_transitioning ||
			    fdo_hw_ifindex_ceetm_transitioning_locked(h, phys_ifindex)) {
				mutex_unlock(&h->lock);
				dev_put(dev);
				return -EAGAIN;
			}
			/* G10: when CEETM HTB offload owns this port's sub-portal,
			 * conventional WQ6 FQs stop dequeuing; target the active
			 * leaf's no-confirm CEETM hw_lfq (0xF00xxx) matching
			 * @classid (ct->mark) or defcls, or fail closed. */
			ceetm_rc = dpaa_ceetm_offload_egress_fqid_hashed(
					phys, classid, flow_hash, &ceetm_fq);
			if (ceetm_rc < 0) {
				mutex_unlock(&h->lock);
				dev_put(dev);
				return ceetm_rc;
			}
			if (ceetm_rc > 0 && ceetm_fq) {
				if (!classid)
					h->noconf_tx[slot].ceetm_fqid = ceetm_fq;
				*fqid = ceetm_fq;
			} else {
				h->noconf_tx[slot].ceetm_fqid = 0;
				*fqid = h->noconf_tx[slot].fqid;
			}
			if (slotp)
				*slotp = slot;
			mutex_unlock(&h->lock);
			dev_put(dev);
			return 0;
		}
		if (h->noconf_tx[slot].unregistered ||
		    h->noconf_tx[slot].retained) {
			mutex_unlock(&h->lock);
			dev_put(dev);
			return -ENODEV;
		}
		if (fdo_hw_ifindex_ceetm_transitioning_locked(h, phys_ifindex)) {
			mutex_unlock(&h->lock);
			dev_put(dev);
			return -EAGAIN;
		}
		mutex_unlock(&h->lock);
	}

	/* CR-013: cache miss from an unsafe (hot-path) caller -- do not risk
	 * dpaa_alloc_offload_tx_fq()'s rtnl_lock() here. Fail closed; the flow
	 * stays in software. A later engage's prewarm (or a retry once this
	 * port's own prewarm has run) covers it going forward. */
	if (!allow_alloc) {
		dev_put(dev);
		return -ENODEV;
	}

	if (phys->reg_state != NETREG_REGISTERED) {
		dev_put(dev);
		return -ENODEV;
	}

	rc = dpaa_alloc_offload_tx_fq(phys, fqid);
	if (rc) {
		/*
		 * FAIL CLOSED (2026-08-21 leak fix): if we cannot get a
		 * NO-CONFIRM (B0V=0) TX FQ, we MUST NOT fall back to the
		 * confirmed queue-0 FQ. Since the global TX-confirm bypass
		 * (F-108) is removed, an FMan-HIT frame on a confirmed FQ
		 * would generate a TX-confirm FD that the kernel would
		 * confirm-process as a bogus skb. Returning an error here
		 * makes the caller keep the flow in SOFTWARE forwarding
		 * (whose skbs ARE freed by the normal TX confirm), instead
		 * of hardware-offloading onto a confirmed FQ. Correctness
		 * over speed; on this board (<=5 dpaa netdevs) the per-port
		 * no-confirm FQ alloc does not realistically fail.
		 */
		fdo_pr_warn("hw: no-confirm TX FQ alloc failed on ifindex=%u (phys=%u, %d); NOT offloading (SW forward)\n",
			    ifindex, phys_ifindex, rc);
		dev_put(dev);
		return rc ? rc : -ENODEV;
	}

	if (h) {
		mutex_lock(&h->lock);
		if (h->noconf_tx[slot].fqid == 0 &&
		    !h->noconf_tx[slot].unregistered &&
		    !h->noconf_tx[slot].retained &&
		    phys->reg_state == NETREG_REGISTERED) {
			/* T1(b): hold netdev once on first slot bind so dpaa_remove
			 * cannot free these TX FQs while FMan records target them. */
			netdev_hold(phys, &h->noconf_tx[slot].dev_tracker,
				    GFP_KERNEL);
			h->noconf_tx[slot].dev = phys;
			h->noconf_tx[slot].ifindex = phys_ifindex;
			h->noconf_tx[slot].fqid = *fqid;
			/* Mirror any in-flight CEETM transition that started
			 * while this cold slot was still unpopulated. */
			h->noconf_tx[slot].ceetm_transitioning =
				fdo_hw_ifindex_ceetm_transitioning_locked(h, phys_ifindex);
			if (slotp)
				*slotp = slot;
		} else if (h->noconf_tx[slot].ifindex != phys_ifindex) {
			fdo_pr_warn("hw: no-confirm TX FQ cache collision slot=%u phys_ifindex=%u (cached %u); not caching\n",
				    slot, phys_ifindex, h->noconf_tx[slot].ifindex);
		}
		mutex_unlock(&h->lock);
	}

	fdo_pr_info("hw: no-confirm TX FQ 0x%x resolved for ifindex=%u (phys=%u)\n",
		    *fqid, ifindex, phys_ifindex);
	dev_put(dev);
	return 0;
}

/*
 * CR-012 (2026-09-15): dpaa_alloc_offload_tx_fq() takes rtnl_lock(), which
 * is unsafe to call from the flow-insert hot path (fdo_hw_resolve_oif_fqid()
 * via fdo_hw_flow_preflight()) because that path runs under
 * &flowtable->flow_block_lock (nf_flow_offload_tuple() called from
 * flow_offload_work_handler()), while stock nftables independently takes
 * rtnl_mutex -> commit_mutex -> flow_block_lock at module load (netdev
 * notifier registration under commit_mutex, then flow_block_lock via
 * nf_flow_table_offload_setup()). PROVE_LOCKING correctly flags the
 * resulting circular lock-order chain -- found 2026-09-14 on the very first
 * hardware flow install during normal board setup, not even under
 * deliberate stress (plans/FDO-MASTER-PLAN.md CR-012).
 *
 * The noconf_tx[] cache already exists to allocate each egress port's FQ
 * only once (T-M7-2 S4); this warms that cache from a genuinely safe
 * calling context instead of leaving the first allocation to whichever
 * flow happens to be first through preflight.
 *
 * NOT safe to call from fdo_hw_offload_engage() itself: that function is
 * also reached from fdo_hw_port_bind(), called by fdo_flow_offload_replace()
 * from INSIDE the flow-install callback while flow_block_lock is held (the
 * exact hazard above) -- confirmed by a 2026-09-15 board PROVE_LOCKING run
 * that fired the identical circular-dependency splat through THIS
 * function's own rtnl_lock() once it was wired in there. Callers MUST be
 * genuinely-safe process context: the genl FDO_CMD_ENGAGE handler and the
 * debugfs engage write, both called directly, never from inside
 * fdo_hw_offload_engage()/fdo_hw_port_bind(). Best-effort either way: if
 * the port's netdev can't be found or the resolve fails here, the port's
 * cache slot stays cold. Per CR-013, the hot path no longer has a lazy
 * fallback for that case -- fdo_hw_flow_preflight()/fdo_hw_flow_insert()
 * call fdo_hw_resolve_oif_fqid() with allow_alloc=false and fail closed
 * (stay in software) on a cache miss, rather than risking
 * dpaa_alloc_offload_tx_fq()'s rtnl_lock() from under flow_block_lock.
 * A cold slot self-heals on the port's next successful engage/prewarm.
 *
 * Iterates under rtnl_lock() (matching how dpaa_get_rx_fman_port() is
 * called everywhere else in this file -- via dev_get_by_index(), never
 * under RCU) to find hw_port_id's netdev, then drops it before calling
 * fdo_hw_resolve_oif_fqid(), which re-takes rtnl_lock() itself on a cache
 * miss -- rtnl_lock() is not recursive, so the two must not overlap.
 */
/* The physical DPAA netdev of @hw_port_id, or NULL. Caller holds rtnl; no
 * reference is taken. */
struct net_device *fdo_hw_port_netdev(u8 hw_port_id)
{
	struct net_device *dev;

	ASSERT_RTNL();
	for_each_netdev(&init_net, dev) {
		struct fman_port *port = dpaa_get_rx_fman_port(dev);

		if (port && fman_port_get_id(port) == hw_port_id)
			return dev;
	}
	return NULL;
}

/* @dev's own RX port id; VLAN vifs and non-DPAA netdevs are -ENODEV (a
 * bridge record keyed on the physical port would ignore the VID). */
int fdo_hw_dev_port(struct net_device *dev, u8 *hw_port_id)
{
	struct fman_port *port = dpaa_get_rx_fman_port(dev);

	if (!port)
		return -ENODEV;
	*hw_port_id = fman_port_get_id(port);
	return 0;
}

/* The port's `offload ipv4|ipv6` mask (FDO_FAM_V4/V6), 0 when disengaged. */
u8 fdo_hw_port_family_mask(u8 hw_port_id)
{
	return READ_ONCE(fdo_hw_ready) ? fdo_hw_port_family_get(hw_port_id) : 0;
}

bool fdo_hw_port_is_l2(u8 hw_port_id)
{
	return READ_ONCE(fdo_hw_ready) &&
	       test_bit(hw_port_id, fdo_hw_port_l2);
}

/* The parser of @hw_port_id sends TTL/hop limit <= 1 to the kernel. */
bool fdo_hw_port_ttl_punt(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	bool armed = false;
	unsigned int i;

	if (!h)
		return false;
	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		const struct fdo_hw_port *p = &h->port[i];

		if (p->in_use && p->port_id == hw_port_id)
			armed = p->punt_mask != FDO_HW_PUNT_UNKNOWN &&
				(p->punt_mask & FMAN_PCD_PUNT_TTL);
	}
	mutex_unlock(&h->lock);
	return armed;
}

/* Cache-only egress FQ lookup: safe under rtnl (never allocates). */
int fdo_hw_oif_fqid_cached(u32 ifindex, u32 *fqid)
{
	return fdo_hw_resolve_oif_fqid(ifindex, 0, 0, fqid, false, NULL);
}

static DEFINE_MUTEX(fdo_hw_prewarm_lock);

/*
 * Fill @slot's per-flow FQ set (see FDO_HW_FLOW_FQS). Safe process context
 * only: the allocator takes rtnl. FQs belong to the netdev (fsl_dpa frees
 * them); a partial set is kept and flows spread over what was obtained.
 */
static void fdo_hw_prewarm_flow_fqs(u8 hw_port_id, int slot)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_inst;
	u16 ics = min_t(unsigned int, fdo_egress_fq_ics, 0x7fff);
	struct net_device *dev;
	unsigned int n;
	u32 fqid;
	int rc = 0;

	if (!h || slot < 0)
		return;
	mutex_lock(&fdo_hw_prewarm_lock);
	n = smp_load_acquire(&h->noconf_tx[slot].nflow);
	while (n < FDO_HW_FLOW_FQS) {
		u32 want_ifindex = 0;

		mutex_lock(&h->lock);
		if (h->noconf_tx[slot].fqid &&
		    !h->noconf_tx[slot].unregistered &&
		    !h->noconf_tx[slot].retained)
			want_ifindex = h->noconf_tx[slot].ifindex;
		mutex_unlock(&h->lock);
		if (!want_ifindex) {
			rc = -ENODEV;
			break;
		}
		rtnl_lock();
		dev = fdo_hw_port_netdev(hw_port_id);
		if (dev && dev->ifindex == want_ifindex &&
		    dev->reg_state == NETREG_REGISTERED)
			dev_hold(dev);
		else
			dev = NULL;
		rtnl_unlock();
		if (!dev) {
			rc = -ENODEV;
			break;
		}
		rc = dpaa_alloc_offload_tx_fq_ics(dev, ics, &fqid);
		dev_put(dev);
		if (rc)
			break;
		mutex_lock(&h->lock);
		if (h->noconf_tx[slot].ifindex != want_ifindex ||
		    h->noconf_tx[slot].unregistered ||
		    h->noconf_tx[slot].retained) {
			mutex_unlock(&h->lock);
			rc = -ENODEV;
			break;
		}
		h->noconf_tx[slot].flow_fqid[n] = fqid;
		smp_store_release(&h->noconf_tx[slot].nflow, ++n);
		mutex_unlock(&h->lock);
	}
	mutex_unlock(&fdo_hw_prewarm_lock);
	if (rc)
		fdo_pr_warn("hw: per-flow TX FQ set for port 0x%02x stopped at %u/%u (%d)\n",
			    hw_port_id, n, FDO_HW_FLOW_FQS, rc);
	else
		fdo_pr_info("hw: per-flow TX FQ set for port 0x%02x: %u FQs, ics 0x%x\n",
			    hw_port_id, n, ics);
}

/*
 * Pick @slot's least-used per-flow FQ (lowest index on a tie) and count the
 * flow on it; @legacy when the set is empty, egress_fqs=0, or @l4_proto is
 * TCP and egress port MTU is at or below egress_fq_min_mtu. h->lock held.
 */
static u32 fdo_hw_flow_fq_get(struct fdo_hw_pcd *h, int slot, u32 legacy,
			      u8 l4_proto)
{
	unsigned int min_mtu = READ_ONCE(fdo_egress_fq_min_mtu);
	struct net_device *dev = h->noconf_tx[slot].dev;
	unsigned int n = min_t(unsigned int, READ_ONCE(fdo_egress_fqs),
			       smp_load_acquire(&h->noconf_tx[slot].nflow));
	u32 *users = h->noconf_tx[slot].users;
	unsigned int i, best = 0;

	lockdep_assert_held(&h->lock);
	/* G10: CEETM LFQIDs route directly to the shaped CEETM CQ; never
	 * substitute conventional WQ6 flow_fqid[] entries while CEETM is live. */
	if (fdo_is_ceetm_fqid(legacy)) {
		h->noconf_tx[slot].ceetm_users++;
		return legacy;
	}
	if (!n || (l4_proto == IPPROTO_TCP && min_mtu &&
		   (!dev || READ_ONCE(dev->mtu) <= min_mtu))) {
		h->noconf_tx[slot].legacy_users++;
		return legacy;
	}
	for (i = 1; i < n; i++)
		if (users[i] < users[best])
			best = i;
	users[best]++;
	return h->noconf_tx[slot].flow_fqid[best];
}

/* Drop the flow count fdo_hw_flow_fq_get() took for @fqid. h->lock held. */
static void fdo_hw_flow_fq_put(struct fdo_hw_pcd *h, int slot, u32 fqid)
{
	unsigned int i, j, n;

	lockdep_assert_held(&h->lock);
	if (fdo_is_ceetm_fqid(fqid)) {
		if (slot >= 0 && slot < FDO_HW_NOCONF_SLOTS) {
			if (!WARN_ON_ONCE(!h->noconf_tx[slot].ceetm_users))
				h->noconf_tx[slot].ceetm_users--;
			return;
		}
		for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
			if ((h->noconf_tx[i].ceetm_fqid == fqid ||
			     (h->noconf_tx[i].dev &&
			      dpaa_ceetm_fqid_is_live(h->noconf_tx[i].dev, fqid))) &&
			    h->noconf_tx[i].ceetm_users) {
				h->noconf_tx[i].ceetm_users--;
				return;
			}
		}
		WARN_ON_ONCE(1);
		return;
	}
	for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
		if (h->noconf_tx[i].fqid == fqid) {
			if (!WARN_ON_ONCE(!h->noconf_tx[i].legacy_users))
				h->noconf_tx[i].legacy_users--;
			return;
		}
		n = smp_load_acquire(&h->noconf_tx[i].nflow);
		for (j = 0; j < n; j++) {
			if (h->noconf_tx[i].flow_fqid[j] != fqid)
				continue;
			if (!WARN_ON_ONCE(!h->noconf_tx[i].users[j]))
				h->noconf_tx[i].users[j]--;
			return;
		}
	}
}

/* Account an L2 bridge record against a live noconf_tx slot. h->lock held. */
static int fdo_hw_l2_fq_get_locked(struct fdo_hw_pcd *h, u32 fqid,
				   int out_ifindex)
{
	unsigned int i;

	lockdep_assert_held(&h->lock);
	if (fdo_is_ceetm_fqid(fqid)) {
		for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
			if (out_ifindex > 0 &&
			    h->noconf_tx[i].ifindex != (u32)out_ifindex)
				continue;
			if (!h->noconf_tx[i].dev ||
			    !dpaa_ceetm_fqid_is_live(h->noconf_tx[i].dev, fqid))
				continue;
			if (h->noconf_tx[i].unregistered ||
			    h->noconf_tx[i].retained ||
			    h->noconf_tx[i].ceetm_transitioning ||
			    fdo_hw_ifindex_ceetm_transitioning_locked(h, h->noconf_tx[i].ifindex) ||
			    fdo_hw_dev_has_soft_qdisc(h->noconf_tx[i].ifindex))
				return -EAGAIN;
			h->noconf_tx[i].ceetm_l2_users++;
			return 0;
		}
		return -ENODEV;
	}
	for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
		if (out_ifindex > 0 &&
		    h->noconf_tx[i].ifindex != (u32)out_ifindex)
			continue;
		if (h->noconf_tx[i].fqid != fqid)
			continue;
		if (h->noconf_tx[i].unregistered || h->noconf_tx[i].retained)
			return -ENODEV;
		if (h->noconf_tx[i].ceetm_transitioning ||
		    fdo_hw_ifindex_ceetm_transitioning_locked(h, h->noconf_tx[i].ifindex) ||
		    h->noconf_tx[i].ceetm_fqid ||
		    (h->noconf_tx[i].dev &&
		     dpaa_ceetm_is_active(h->noconf_tx[i].dev)))
			return -EAGAIN;
		if (fdo_hw_dev_has_soft_qdisc(h->noconf_tx[i].ifindex))
			return -EOPNOTSUPP;
		h->noconf_tx[i].l2_users++;
		return 0;
	}
	return -ENODEV;
}

static void fdo_hw_l2_fq_put_locked(struct fdo_hw_pcd *h, u32 fqid,
				    int out_ifindex)
{
	unsigned int i;

	lockdep_assert_held(&h->lock);
	if (!fqid)
		return;
	if (fdo_is_ceetm_fqid(fqid)) {
		if (out_ifindex > 0) {
			for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
				if (h->noconf_tx[i].ifindex != (u32)out_ifindex)
					continue;
				if (!WARN_ON_ONCE(!h->noconf_tx[i].ceetm_l2_users))
					h->noconf_tx[i].ceetm_l2_users--;
				return;
			}
		}
		for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
			if ((h->noconf_tx[i].ceetm_fqid == fqid ||
			     (h->noconf_tx[i].dev &&
			      dpaa_ceetm_fqid_is_live(h->noconf_tx[i].dev, fqid))) &&
			    h->noconf_tx[i].ceetm_l2_users) {
				h->noconf_tx[i].ceetm_l2_users--;
				return;
			}
		}
		WARN_ON_ONCE(1);
		return;
	}
	for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
		if (out_ifindex > 0 &&
		    h->noconf_tx[i].ifindex != (u32)out_ifindex)
			continue;
		if (h->noconf_tx[i].fqid != fqid)
			continue;
		if (!WARN_ON_ONCE(!h->noconf_tx[i].l2_users))
			h->noconf_tx[i].l2_users--;
		return;
	}
}

void fdo_hw_l2_fq_put(u32 fqid, int out_ifindex)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();

	if (!h || !fqid)
		return;
	mutex_lock(&h->lock);
	fdo_hw_l2_fq_put_locked(h, fqid, out_ifindex);
	mutex_unlock(&h->lock);
}

/* Where an O/H port sends ESP packets for @dev. Not with CEETM or a software qdisc. */
int fdo_hw_ipsec_tx_fqid(struct net_device *dev, u32 *fqid)
{
	int rc = fdo_hw_resolve_oif_fqid(dev->ifindex, 0, 0, fqid, false, NULL);

	return !rc && fdo_is_ceetm_fqid(*fqid) ? -EOPNOTSUPP : rc;
}

bool fdo_hw_tx_fqid_live_locked(struct fdo_hw_pcd *guard, u32 tx_fqid)
{
	unsigned int i, j, n;

	if (!guard || !tx_fqid)
		return false;
	lockdep_assert_held(&guard->lock);
	if (fdo_is_ceetm_fqid(tx_fqid)) {
		for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
			if (!guard->noconf_tx[i].dev ||
			    !dpaa_ceetm_fqid_is_live(guard->noconf_tx[i].dev,
						     tx_fqid))
				continue;
			return !guard->noconf_tx[i].unregistered &&
			       !guard->noconf_tx[i].retained &&
			       !guard->noconf_tx[i].ceetm_transitioning &&
			       !fdo_hw_ifindex_ceetm_transitioning_locked(guard, guard->noconf_tx[i].ifindex) &&
			       !fdo_hw_dev_has_soft_qdisc(guard->noconf_tx[i].ifindex);
		}
		return false;
	}
	for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
		bool wq_ok;

		if (!guard->noconf_tx[i].fqid)
			continue;
		wq_ok = !guard->noconf_tx[i].unregistered &&
			!guard->noconf_tx[i].retained &&
			!guard->noconf_tx[i].ceetm_transitioning &&
			!fdo_hw_ifindex_ceetm_transitioning_locked(guard, guard->noconf_tx[i].ifindex) &&
			!guard->noconf_tx[i].ceetm_fqid &&
			!fdo_hw_dev_has_soft_qdisc(guard->noconf_tx[i].ifindex) &&
			(!guard->noconf_tx[i].dev ||
			 !dpaa_ceetm_is_active(guard->noconf_tx[i].dev));
		if (guard->noconf_tx[i].fqid == tx_fqid)
			return wq_ok;
		n = smp_load_acquire(&guard->noconf_tx[i].nflow);
		for (j = 0; j < n; j++) {
			if (guard->noconf_tx[i].flow_fqid[j] == tx_fqid)
				return wq_ok;
		}
	}
	return false;
}

/*
 * G10: synchronous CEETM egress mode/class transition callback invoked by
 * dpaa_ceetm.c under RTNL + sleepable dpaa_fo_srcu.
 *   PRE_CHANGE: fence new egress admission on @dev (including cold ports
 *     whose noconf_tx slot is not yet populated) and withdraw all routed and
 *     bridge HW records targeting @dev.
 *   POST_CHANGE: refresh cached CEETM hw_lfq FQID and lift the fence.
 */
int fdo_hw_egress_ceetm_event(struct net_device *dev, int ev, u32 fqid)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	unsigned int i;
	int slot = -1, brc = 0, frc = 0, mrc;

	if (!dev)
		return 0;

	if (h) {
		mutex_lock(&h->lock);
		for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
			if (h->noconf_tx[i].dev == dev ||
			    (h->noconf_tx[i].fqid &&
			     h->noconf_tx[i].ifindex == (u32)dev->ifindex)) {
				slot = (int)i;
				break;
			}
		}
		if (ev == DPAA_EGRESS_CEETM_PRE_CHANGE) {
			fdo_hw_ceetm_trans_set_locked(h, dev->ifindex, true);
			if (slot >= 0)
				h->noconf_tx[slot].ceetm_transitioning = true;
		}
		mutex_unlock(&h->lock);
	}

	if (ev == DPAA_EGRESS_CEETM_PRE_CHANGE) {
		brc = fdo_bridge_dev_quiesce(0xff, dev->ifindex);
		frc = fdo_flow_port_withdraw(0xff, dev->ifindex);
		mrc = fdo_mc_dev_quiesce(0xff, dev->ifindex);
		frc = frc ? frc : mrc;
		if (brc || frc)
			fdo_pr_warn("hw: G10 CEETM pre-change quiesce on %s incomplete (bridge=%d flow=%d)\n",
				    netdev_name(dev), brc, frc);
		return brc ? brc : frc;
	}

	if (ev == DPAA_EGRESS_CEETM_POST_CHANGE && h) {
		u32 cur_fq = fqid;

		if (!cur_fq) {
			u32 probed = 0;

			if (dpaa_ceetm_offload_egress_fqid(dev, 0, &probed) > 0)
				cur_fq = probed;
		}
		mutex_lock(&h->lock);
		fdo_hw_ceetm_trans_set_locked(h, dev->ifindex, false);
		/* Re-resolve slot in case prewarm populated it during transition. */
		slot = -1;
		for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
			if (h->noconf_tx[i].dev == dev ||
			    (h->noconf_tx[i].fqid &&
			     h->noconf_tx[i].ifindex == (u32)dev->ifindex)) {
				slot = (int)i;
				break;
			}
		}
		if (slot >= 0) {
			h->noconf_tx[slot].ceetm_fqid = cur_fq;
			h->noconf_tx[slot].ceetm_transitioning =
				fdo_hw_ifindex_ceetm_transitioning_locked(h, dev->ifindex);
		}
		mutex_unlock(&h->lock);
		fdo_pr_info("hw: G10 CEETM post-change on %s (hw_lfqid=0x%x)\n",
			    netdev_name(dev), cur_fq);
	}

	return 0;
}

/* Resolve @hw_port_id's L2_DA table row (0 for pure L2_DA, 1..3 for G5b
 * mixed-profile ETH-HXS class). h->lock held. */
static struct fdo_hw_port *fdo_hw_l2_port_tbl(struct fdo_hw_pcd *h,
					      u8 hw_port_id, u8 *table_idx)
{
	unsigned int i;

	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		struct fdo_hw_port *p = &h->port[i];

		if (!p->in_use || p->port_id != hw_port_id ||
		    !p->offload_engaged)
			continue;
		if (p->engaged_profile == FMAN_PCD_FE_PROFILE_L2_DA) {
			if (table_idx)
				*table_idx = 0;
			return p;
		}
		if (p->engaged_profile == FMAN_PCD_FE_PROFILE_ROUTED &&
		    p->l2_class) {
			if (table_idx)
				*table_idx = p->l2_class;
			return p;
		}
	}
	return NULL;
}

/* @hw_port_id just completed a clean L2 disengage and is about to run
 * fdo_bridge_forget_port(). h->lock held. */
static bool fdo_hw_l2_port_tearing_down(struct fdo_hw_pcd *h, u8 hw_port_id)
{
	unsigned int i;

	for (i = 0; i < FDO_HW_MAX_PORTS; i++)
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id &&
		    h->port[i].l2_tearing_down &&
		    h->port[i].teardown_in_progress && !h->port[i].fe_retained)
			return true;
	return false;
}

/* Stop routing new UDP flows into G4 class before withdrawing routed flows. */
void fdo_hw_g4_pause_port(u8 hw_port_id)
{
	if (hw_port_id < ARRAY_SIZE(fdo_hw_port_udp_class))
		WRITE_ONCE(fdo_hw_port_udp_class[hw_port_id], 0);
}

/* Restore G4 UDP admission if withdrawal failed before G4 detach ran. */
void fdo_hw_g4_resume_port(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	unsigned int i;

	if (!h || hw_port_id >= ARRAY_SIZE(fdo_hw_port_udp_class))
		return;
	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			if (h->port[i].offload_engaged &&
			    !h->port[i].fe_retained &&
			    h->port[i].g4_udp_class)
				WRITE_ONCE(fdo_hw_port_udp_class[hw_port_id],
					   h->port[i].g4_udp_class);
			break;
		}
	}
	mutex_unlock(&h->lock);
}

bool fdo_hw_port_has_g4(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	bool has = false;
	unsigned int i;

	if (!h)
		return false;
	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id &&
		    h->port[i].offload_engaged) {
			has = h->port[i].g4_udp_class || h->port[i].g4_esp_class;
			break;
		}
	}
	mutex_unlock(&h->lock);
	return has;
}

static bool fdo_hw_g4_restore_allowed_locked(const struct fdo_hw_port *p)
{
	return p->offload_engaged && !p->fe_retained && !p->teardown_in_progress &&
	       p->engaged_profile == FMAN_PCD_FE_PROFILE_ROUTED &&
	       p->port_id < ARRAY_SIZE(fdo_hw_role_admin_disabled) &&
	       !fdo_hw_role_admin_disabled[p->port_id] &&
	       fdo_hw_port_family_get(p->port_id) != 0;
}

bool fdo_hw_port_wants_g4_udp_restore(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	bool wants = false;
	unsigned int i;

	if (!h || hw_port_id >= ARRAY_SIZE(fdo_hw_role_admin_disabled))
		return false;
	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		struct fdo_hw_port *p = &h->port[i];

		if (p->in_use && p->port_id == hw_port_id) {
			wants = fdo_hw_g4_restore_allowed_locked(p) &&
				p->g4_suspended_for_l2 && !p->g4_udp_class &&
				READ_ONCE(fdo_g4_udp_class);
			break;
		}
	}
	mutex_unlock(&h->lock);
	return wants;
}

static void fdo_hw_g4_restore_locked(struct fdo_hw_pcd *h, struct fdo_hw_port *p)
{
	int rc;

	if (!fdo_hw_g4_restore_allowed_locked(p))
		return;

	if (p->g4_suspended_for_l2 && READ_ONCE(fdo_g4_udp_class)) {
		fdo_hw_g4_attach_port(h, p);
	} else if (p->g4_esp_suspended_for_l2) {
		/* Keep ESP pending on failure without reporting a failed L2 detach. */
		rc = fdo_hw_g4_esp_attach_locked(h, p);
		if (rc)
			pr_warn_ratelimited("fdo: hw: G4 ESP class restore port 0x%02x failed: %d\n",
					    p->port_id, rc);
	}
	p->g4_suspended_for_l2 = false;
}

static int fdo_hw_g4_detach_port_locked(struct fdo_hw_pcd *h,
					struct fdo_hw_port *p)
{
	bool had_udp = p->g4_udp_class != 0;
	int rc;

	if (p->g4_udp_class) {
		if (p->port_id < ARRAY_SIZE(fdo_hw_port_udp_class))
			WRITE_ONCE(fdo_hw_port_udp_class[p->port_id], 0);
		rc = fman_pcd_fe_class_detach(h->fman, p->port_id,
					      p->g4_udp_class);
		if (rc) {
			if (rc == -EBUSY) {
				if (p->port_id < ARRAY_SIZE(fdo_hw_port_udp_class))
					WRITE_ONCE(fdo_hw_port_udp_class[p->port_id],
						   p->g4_udp_class);
			} else {
				p->fe_retained = true;
			}
			return rc;
		}
		p->g4_udp_class = 0;
	}
	if (p->g4_esp_class) {
		rc = fman_pcd_fe_class_detach(h->fman, p->port_id,
					      p->g4_esp_class);
		if (rc) {
			if (rc != -EBUSY)
				p->fe_retained = true;
			return rc;
		}
		p->g4_esp_class = 0;
		p->g4_esp_suspended_for_l2 = true;
	}
	if (had_udp)
		p->g4_suspended_for_l2 = true;
	return 0;
}

int fdo_hw_g4_detach_port(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_port *p = NULL;
	unsigned int i;
	int rc = 0;

	if (!h || !h->fman)
		return 0;
	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			p = &h->port[i];
			break;
		}
	}
	if (p && p->offload_engaged)
		rc = fdo_hw_g4_detach_port_locked(h, p);
	mutex_unlock(&h->lock);
	return rc;
}

/*
 * G5b (F-324): attach or update the secondary 16B L2_DA class on ETH HXS
 * (slot 0) of a ROUTED-engaged bridge member port. Keeps DA == macs[0..cnt-1]
 * on primary row 0 (ROUTED) and dispatches all other frames to the L2_DA row.
 * If already attached, atomically updates the excluded MACs in-place.
 */
int fdo_hw_l2_class_attach(u8 hw_port_id, const u8 macs[][6], u8 mac_cnt)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fman_pcd_fe_class_cfg cfg;
	struct fdo_hw_port *p = NULL;
	unsigned int i;
	u8 idx = 0;
	int rc;

	if (!h || !h->fman)
		return -ENODEV;
	if (!macs || mac_cnt == 0 || mac_cnt > FMAN_PCD_FE_CLASS_MAC_MAX)
		return -EINVAL;

	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			p = &h->port[i];
			break;
		}
	}
	if (!p || !p->offload_engaged || p->fe_retained ||
	    p->teardown_in_progress ||
	    p->engaged_profile != FMAN_PCD_FE_PROFILE_ROUTED) {
		mutex_unlock(&h->lock);
		return -ENODEV;
	}
	if (p->l2_class) {
		rc = fman_pcd_fe_class_update_macs(h->fman, hw_port_id,
						   p->l2_class, macs, mac_cnt);
		if (rc && rc != -ETIMEDOUT && rc != -EINVAL)
			p->fe_retained = true;
		mutex_unlock(&h->lock);
		return rc;
	}

	/* ETH HXS (slot 0) RETURN_HXS dispatch must not coexist with G4 UDP/ESP
	 * unconditional overrides on slots 11/12; detach them while idle. */
	rc = fdo_hw_g4_detach_port_locked(h, p);
	if (rc) {
		mutex_unlock(&h->lock);
		return rc;
	}

	memset(&cfg, 0, sizeof(cfg));
	cfg.hxs_slot = 0;	/* ETH HXS */
	cfg.key_size = FMAN_PCD_FE_L2_DA_KEY_SIZE;
	cfg.hash_mask = 0x7fffU;
	cfg.hash_shift = 0;
	cfg.custom_gec = false;
	cfg.ekfc = FMAN_PCD_FE_L2_DA_EKFC;
	cfg.code_words = 0;
	cfg.mac_exclude_cnt = mac_cnt;
	memcpy(cfg.mac_exclude, macs, sizeof(cfg.mac_exclude[0]) * mac_cnt);

	rc = fman_pcd_fe_class_attach(h->fman, hw_port_id, &cfg, &idx);
	if (!rc) {
		p->l2_class = idx;
		set_bit(hw_port_id, fdo_hw_port_l2);
		fdo_pr_info("hw: G5b L2_DA class row %u armed on port 0x%02x (ETH HXS, %u router MAC(s))\n",
			    idx, hw_port_id, mac_cnt);
	} else {
		fdo_pr_warn("hw: G5b L2_DA class attach port 0x%02x failed: %d\n",
			    hw_port_id, rc);
	}
	mutex_unlock(&h->lock);
	return rc;
}

/*
 * G5b (F-324): detach the secondary L2_DA class on @hw_port_id (bridge leave
 * or bridge_offload=0). Caller must quiesce bridge records first.
 */
int fdo_hw_l2_class_detach(u8 hw_port_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_port *p = NULL;
	unsigned int i;
	int rc = 0;

	if (!h || !h->fman)
		return 0;

	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		if (h->port[i].in_use && h->port[i].port_id == hw_port_id) {
			p = &h->port[i];
			break;
		}
	}
	if (!p || !p->offload_engaged || p->fe_retained ||
	    p->teardown_in_progress) {
		mutex_unlock(&h->lock);
		return 0;
	}
	if (p->l2_class) {
		clear_bit(hw_port_id, fdo_hw_port_l2);
		rc = fman_pcd_fe_class_detach(h->fman, hw_port_id, p->l2_class);
		if (!rc) {
			fdo_pr_info("hw: G5b L2_DA class row %u detached on port 0x%02x\n",
				    p->l2_class, hw_port_id);
			p->l2_class = 0;
		} else if (rc == -EBUSY) {
			set_bit(hw_port_id, fdo_hw_port_l2);
		} else {
			p->fe_retained = true;
			fdo_pr_err("hw: G5b L2_DA class detach port 0x%02x incomplete (%d); state retained\n",
				   hw_port_id, rc);
		}
	}
	/* Also restore after an aborted join, where no L2 row was attached. */
	if (!rc)
		fdo_hw_g4_restore_locked(h, p);
	mutex_unlock(&h->lock);
	return rc;
}

/*
 * Add or remove one bridge record (@key -> @fqid) in @hw_port_id's L2_DA
 * table (row 0 for pure L2_DA, or row 1..3 for G5b mixed-profile IRB).
 * h->lock makes the profile/class check and the table operation atomic against
 * disengage and class detach.
 */
int fdo_hw_l2_record(u8 hw_port_id, const u8 *key, u32 fqid, u8 act,
		     u16 vid, u64 fe_token, int out_ifindex, bool add)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fman_pcd_fe_flow_action a;
	u8 table_idx = 0;
	int rc;

	if (!key || !fe_token)
		return -EINVAL;
	if (!h)
		return -ENODEV;
	if (add) {
		if (out_ifindex > 0) {
			bool dscp_active = false;

			rcu_read_lock();
			{
				struct net_device *odev =
					dev_get_by_index_rcu(&init_net, out_ifindex);
				struct net_device *phys =
					(odev && is_vlan_dev(odev)) ?
					vlan_dev_real_dev(odev) : odev;

				if (phys && dpaa_ceetm_dscp_map_active(phys))
					dscp_active = true;
			}
			rcu_read_unlock();
			if (dscp_active)
				return -EOPNOTSUPP;
		}
		rc = fdo_bridge_fe_action(key, fqid, fdo_hw_get_enq_fe_off(),
					  act, vid, &a);
		if (rc)
			return rc;
		a.owner_token = fe_token;
	} else {
		memcpy(a.key, key, FMAN_PCD_FE_L2_DA_KEY_SIZE);
	}

	mutex_lock(&h->lock);
	if (!fdo_hw_l2_port_tbl(h, hw_port_id, &table_idx)) {
		rc = (!add && fdo_hw_l2_port_tearing_down(h, hw_port_id)) ?
		     -EAGAIN : -ENODEV;
	} else if (add) {
		a.table_idx = table_idx;
		rc = fdo_hw_l2_fq_get_locked(h, fqid, out_ifindex);
		if (!rc) {
			rc = fman_pcd_fe_flow_add(h->fman, hw_port_id, &a);
			if (rc)
				fdo_hw_l2_fq_put_locked(h, fqid, out_ifindex);
		}
	} else {
		rc = fman_pcd_fe_class_flow_del_identified(h->fman, hw_port_id,
							   table_idx, a.key,
							   FMAN_PCD_FE_L2_DA_KEY_SIZE,
							   FMAN_PCD_FE_OWNER_FDO,
							   fe_token);
		if (!rc || rc == -ENOENT)
			fdo_hw_l2_fq_put_locked(h, fqid, out_ifindex);
	}
	mutex_unlock(&h->lock);
	return rc;
}

/* One record's hardware packet count (the FE writes it on every hit,
 * verified 2026-08-22). O(records in the port's table) under fe_stats_lock: for
 * the bridge ageing pass only, never a per-flow stats path. */
int fdo_hw_l2_record_hits(u8 hw_port_id, const u8 *key, u64 fe_token,
			  u64 *pkts, u64 *bytes_out)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	u8 table_idx = 0;
	u64 bytes = 0;
	u32 ts;
	int rc;

	if (!key || !fe_token || !pkts)
		return -EINVAL;
	if (!h)
		return -ENODEV;
	mutex_lock(&h->lock);
	rc = fdo_hw_l2_port_tbl(h, hw_port_id, &table_idx) ?
		fman_pcd_fe_class_flow_get_stats_identified(h->fman, hw_port_id,
							    table_idx, key,
							    FMAN_PCD_FE_L2_DA_KEY_SIZE,
							    FMAN_PCD_FE_OWNER_FDO,
							    fe_token, pkts,
							    &bytes, &ts) :
		-ENODEV;
	mutex_unlock(&h->lock);
	if (!rc && bytes_out)
		*bytes_out = bytes;
	return rc;
}

void fdo_hw_prewarm_egress_fq(u8 hw_port_id)
{
	struct net_device *dev;
	int ifindex = 0;
	int slot = -1;
	u32 fqid;

	rtnl_lock();
	dev = fdo_hw_port_netdev(hw_port_id);
	if (dev)
		ifindex = dev->ifindex;
	rtnl_unlock();

	if (ifindex && !fdo_hw_resolve_oif_fqid(ifindex, 0, 0, &fqid, true, &slot))
		fdo_hw_prewarm_flow_fqs(hw_port_id, slot);
}

int fdo_hw_flow_preflight(const struct fdo_flow_key *key,
			  u32 oif, u32 action_flags,
			  enum fdo_hw_dir dir)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	u32 tx_fqid = 0;
	u8  port_id = 0;
	int rc;

	(void)dir;

	if (!key)
		return -EINVAL;

	/* No HW backing -> caller keeps the flow in software. */
	if (!h)
		return -ENODEV;

	/*
	 * T-M6-A4: resource-class gate. The plain IPv4/IPv6 unicast HW path
	 * consumes exactly one DDR ehash record + one cookie + a pre-existing
	 * per-egress TX FQ; it needs NO per-flow MURAM, policer, or CAAM slot.
	 * Any action that WOULD require an unprovisioned resource class must
	 * fail to software here, before publication, rather than partially
	 * program silicon. CAAM/OP are still rejected unconditionally.
	 *
	 * T-M6-7.1: NAT/PAT (FDO_ACT_NAT_SRC/DST/PAT) is admitted to hardware
	 * ONLY when the fdo_nat44_offload gate is enabled (default on) AND the flow
	 * is not on the eth0 management port. Disarmed (default) it fails
	 * closed to software exactly as before -- byte-identical shipping
	 * behaviour. The F-230 FE-VM NAT emitter is likewise dormant unless
	 * fdo.ko populates action.nat_* (only done when armed).
	 *
	 * Routed VLAN edits use inline FE actions in ehash records. Admit them
	 * only when the VLAN gate is armed on the ingress port.
	 */
	if (action_flags & (FDO_ACT_TO_CAAM | FDO_ACT_TO_OP))
		return -EOPNOTSUPP;
	if (action_flags & (FDO_ACT_VLAN_PUSH | FDO_ACT_VLAN_POP)) {
		/* Per-port gate: VLAN is armed on the flow's INGRESS port
		 * (key->port_id, set by fdo_flow_offload_replace before
		 * preflight). Fails closed to software on unarmed ports. */
		if (!fdo_hw_vlan_offload_armed_port(key->port_id))
			return -EOPNOTSUPP;
	}
	if (action_flags & (FDO_ACT_NAT_SRC | FDO_ACT_NAT_DST | FDO_ACT_PAT)) {
		/* IPv4 NAT is silicon-validated (S0-S3), shipping default-on.
		 * IPv6 NAT66 uses the separate nat66_offload gate (default on; fused v6 opcode
		 * 0x2f unproven); default off -> software fallback. */
		if (key->l3_proto == FDO_FLOW_L3_IPV4) {
			if (!fdo_hw_nat44_offload_armed())
				return -EOPNOTSUPP;
		} else if (key->l3_proto == FDO_FLOW_L3_IPV6) {
			if (!fdo_hw_nat66_offload_armed())
				return -EOPNOTSUPP;
		} else {
			return -EOPNOTSUPP;
		}
	}

	/* Ingress hwport must resolve first (it owns the classifier AND its
	 * per-port family mask decides v4/v6 admission). Resolve BEFORE the
	 * family gate so admission is by TRUE INGRESS PORT, address-independent. */
	rc = fdo_hw_resolve_iif_port(key->iif, &port_id);
	if (rc)
		return rc;

	/* Never NAT- or VLAN-offload the eth0 management lifeline, even when the
	 * corresponding global gate is enabled. It remains available for SSH/recovery. */
	if ((action_flags & (FDO_ACT_NAT_SRC | FDO_ACT_NAT_DST | FDO_ACT_PAT |
			     FDO_ACT_VLAN_PUSH | FDO_ACT_VLAN_POP)) &&
	    port_id == FDO_HW_PORT_ETH0_MGMT)
		return -EOPNOTSUPP;

	/* Per-port family/proto gate: TCP/UDP, and the ingress port must have
	 * this L3 family selected (CLI offload ipv4 / offload ipv6). Otherwise
	 * fall back to software. */
	rc = fdo_hw_flow_family_ok(port_id, key);
	if (rc)
		return rc;

	/* Egress L2 header not yet resolved -> defer (SW carries it). */
	if (is_zero_ether_addr(key->next_hop_mac) ||
	    is_zero_ether_addr(key->egress_mac))
		return -EAGAIN;

	if (fdo_hw_flow_soft_qdisc(key, oif))
		return -EOPNOTSUPP;

	/* Egress forward FQ must exist before we publish. CR-013: this runs
	 * in the flow-insert hot path under flow_block_lock -- never allow
	 * the cold-cache allocation here. */
	rc = fdo_hw_resolve_oif_fqid(oif, key->ceetm_classid,
				     fdo_hw_flow_key_hash(key), &tx_fqid,
				     false, NULL);
	if (rc)
		return rc;

	/* Port slot must be available (the CC/FE port context). Non-allocating
	 * probe: this is the -ENOSPC condition the real insert would hit, but
	 * without consuming a slot if the flow later fails to publish. */
	mutex_lock(&h->lock);
	rc = fdo_hw_port_slot_available(h, port_id) ? 0 : -ENOSPC;
	mutex_unlock(&h->lock);

	return rc;
}
EXPORT_SYMBOL_GPL(fdo_hw_flow_preflight);

int fdo_hw_flow_insert(const struct fdo_flow_key *key,
		       u32 oif, u32 action_flags,
		       enum fdo_hw_dir dir,
		       u32 *out_hw_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_flow_cookie ck;
	struct fdo_hw_port *p;
	u32 tx_fqid = 0;
	u32 cookie;
	u8  port_id = 0;
	int oif_slot = -1;
	int rc;

	(void)action_flags; (void)dir;

	/* NULL-arg contract: fail without touching *out_hw_id. */
	if (!key || !out_hw_id)
		return -EINVAL;

	/* No HW backing -> SW-only fallback. */
	if (!h)
		return -ENODEV;

	/* Ingress hwport owns the CC tree AND its per-port family mask; resolve
	 * first, then apply the same per-port family/proto gate as preflight. */
	rc = fdo_hw_resolve_iif_port(key->iif, &port_id);
	if (rc)
		return rc;

	rc = fdo_hw_flow_family_ok(port_id, key);
	if (rc)
		return rc;

	/*
	 * Neighbour not yet resolved: keep the flow in SW until the egress L2
	 * header is known, then the upper layer re-inserts.
	 */
	if (is_zero_ether_addr(key->next_hop_mac) ||
	    is_zero_ether_addr(key->egress_mac))
		return -EAGAIN;

	/* CR-013: same hot-path constraint as fdo_hw_flow_preflight() above --
	 * this runs under flow_block_lock, never allow the cold-cache alloc. */
	rc = fdo_hw_resolve_oif_fqid(oif, key->ceetm_classid,
				     fdo_hw_flow_key_hash(key), &tx_fqid,
				     false, &oif_slot);
	if (rc)
		return rc;

	mutex_lock(&h->lock);

	if (oif_slot < 0 || !h->noconf_tx[oif_slot].fqid ||
	    h->noconf_tx[oif_slot].unregistered ||
	    h->noconf_tx[oif_slot].retained) {
		rc = -ENODEV;
		goto out_unlock;
	}
	if (h->noconf_tx[oif_slot].ceetm_transitioning ||
	    fdo_hw_ifindex_ceetm_transitioning_locked(h, h->noconf_tx[oif_slot].ifindex)) {
		rc = -EAGAIN;
		goto out_unlock;
	}
	if (fdo_hw_flow_soft_qdisc(key, oif) ||
	    fdo_hw_dev_has_soft_qdisc(h->noconf_tx[oif_slot].ifindex)) {
		rc = -EOPNOTSUPP;
		goto out_unlock;
	}
	if (fdo_is_ceetm_fqid(tx_fqid)) {
		if (!h->noconf_tx[oif_slot].dev ||
		    !dpaa_ceetm_fqid_is_live(h->noconf_tx[oif_slot].dev,
					     tx_fqid)) {
			rc = -EAGAIN;
			goto out_unlock;
		}
	} else if (h->noconf_tx[oif_slot].ceetm_fqid ||
		   (h->noconf_tx[oif_slot].dev &&
		    dpaa_ceetm_is_active(h->noconf_tx[oif_slot].dev))) {
		rc = -EAGAIN;
		goto out_unlock;
	}

	p = fdo_hw_port_slot_get(h, port_id);
	if (!p) {
		rc = -ENOSPC;
		goto out_unlock;
	}

	/* CR-007: Fork-A shadow/HM bookkeeping removed. The FE-VM ehash path
	 * (Fork-B) manages its own keys via fdo_fe_flow_insert() in
	 * fdo_flow_offload.c. This function now only snapshots the cookie
	 * metadata for teardown (port_id, sink_ifindex, sink_fqid). */

	tx_fqid = fdo_hw_flow_fq_get(h, oif_slot, tx_fqid, key->l4_proto);

	ck.fm           = h->fman;
	ck.port_id      = port_id;
	ck.sink_ifindex = (int)oif;
	ck.sink_slot    = oif_slot;
	ck.sink_fqid    = tx_fqid;

	cookie = fdo_hw_cookie_alloc(h, &ck);
	if (!cookie) {
		fdo_hw_flow_fq_put(h, oif_slot, tx_fqid);
		rc = -ENOMEM;
		goto out_unlock;
	}

	mutex_unlock(&h->lock);
	*out_hw_id = cookie;
	fdo_pr_dbg("hw: flow_insert: port=0x%02x fqid=%u cookie=0x%x\n",
		   port_id, tx_fqid, cookie);
	return 0;

out_unlock:
	mutex_unlock(&h->lock);
	return rc;
}
EXPORT_SYMBOL_GPL(fdo_hw_flow_insert);

int fdo_hw_flow_remove(u32 hw_flow_id)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fdo_hw_flow_cookie *ck;

	if (!h || hw_flow_id == 0)
		return 0;

	mutex_lock(&h->lock);

	ck = fdo_hw_cookie_lookup(h, hw_flow_id);
	if (!ck) {
		/* Already torn down; treat as success (idempotent). */
		mutex_unlock(&h->lock);
		return 0;
	}

	/* CR-007: Fork-A shadow/HM teardown removed. The FE-VM ehash path
	 * (Fork-B) manages its own flow deletion via fdo_fe_flow_remove()
	 * in fdo_flow_offload.c. */

	fdo_hw_flow_fq_put(h, ck->sink_slot, ck->sink_fqid);
	fdo_hw_cookie_free(h, hw_flow_id);

	mutex_unlock(&h->lock);
	fdo_pr_dbg("hw: flow_remove: cookie=0x%x released\n", hw_flow_id);
	return 0;
}
EXPORT_SYMBOL_GPL(fdo_hw_flow_remove);

int fdo_hw_flow_query_stats(u32 hw_flow_id, u64 *packets, u64 *bytes)
{
	(void)hw_flow_id;
	(void)packets;
	(void)bytes;
	return -EOPNOTSUPP;
}
EXPORT_SYMBOL_GPL(fdo_hw_flow_query_stats);

/* ------------------------------------------------------------------------- */
/* T1(b) NETDEV_UNREGISTER notifier for DPAA netdev / TX FQ lifetime          */
/* ------------------------------------------------------------------------- */

static bool fdo_hw_netdev_notifier_registered;

static bool fdo_hw_port_active_locked(const struct fdo_hw_pcd *h, u8 port_id)
{
	unsigned int i;

	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		const struct fdo_hw_port *p = &h->port[i];

		if (p->in_use && p->port_id == port_id &&
		    (p->offload_engaged || p->fe_retained ||
		     p->teardown_in_progress))
			return true;
	}
	return false;
}

static bool fdo_hw_port_retry_disengage_locked(const struct fdo_hw_pcd *h,
					       u8 port_id)
{
	unsigned int i;

	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		const struct fdo_hw_port *p = &h->port[i];

		if (p->in_use && p->port_id == port_id &&
		    p->offload_engaged && !p->fe_retained &&
		    !p->teardown_in_progress)
			return true;
	}
	return false;
}

static int fdo_hw_netdev_event(struct notifier_block *nb, unsigned long event,
			       void *ptr)
{
	struct net_device *dev = netdev_notifier_info_to_dev(ptr);
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	int slot_idx = -1, brc = 0, frc = 0, mrc = 0, wrc = 0, xrc = 0, drc = 0;
	u8 port_id = 0xff;
	bool has_port = false;
	unsigned int i;

	if (event != NETDEV_UNREGISTER || !h || !dev)
		return NOTIFY_DONE;

	/* G10: always release any soft-qdisc slot held by an unregistering
	 * netdev (physical port, VLAN vif, bridge SVI, or PPPoE session). */
	fdo_hw_set_dev_soft_qdisc(dev->ifindex, false);

	/* Withdraw flows referencing an unregistering VLAN vif stacked on a
	 * DPAA port or on a bridge master (G5b VLAN-aware IRB SVI br0.<vid>). */
	if (is_vlan_dev(dev)) {
		struct net_device *real = vlan_dev_real_dev(dev);
		u8 parent_pid;

		if (!fdo_hw_dev_port(real, &parent_pid)) {
			(void)fdo_flow_port_withdraw(0xff, dev->ifindex);
		} else if (netif_is_bridge_master(real)) {
			struct net_device *lower;
			struct list_head *iter;

			(void)fdo_flow_port_withdraw(0xff, dev->ifindex);
			netdev_for_each_lower_dev(real, lower, iter) {
				if (!fdo_hw_dev_port(lower, &parent_pid))
					(void)fdo_flow_port_withdraw(parent_pid,
								     lower->ifindex);
			}
		}
		return NOTIFY_DONE;
	}

	has_port = !fdo_hw_dev_port(dev, &port_id);

	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_NOCONF_SLOTS; i++) {
		if (h->noconf_tx[i].dev == dev) {
			slot_idx = (int)i;
			break;
		}
	}
	if (slot_idx < 0 && (!has_port || !fdo_hw_port_active_locked(h, port_id))) {
		mutex_unlock(&h->lock);
		return NOTIFY_DONE;
	}

	/*
	 * Fast-path for netdev_wait_allrefs_any() 1-Hz rebroadcasts: when this
	 * slot is already retained, do not re-run sleeping withdrawal every
	 * second; simply re-check if all users, FE state, and orphans have
	 * drained, and release the netdev + module pin if clean.
	 */
	if (slot_idx >= 0 && h->noconf_tx[slot_idx].retained) {
		struct net_device *put_dev = NULL;
		netdevice_tracker tracker;
		bool drop_mod = false;
		bool retry_disengage = has_port &&
				       fdo_hw_port_retry_disengage_locked(h, port_id);
		bool clean;
		int mrc;

		mutex_unlock(&h->lock);
		/* Multicast members hold no slot user: ask their owner. */
		mrc = fdo_mc_dev_quiesce(has_port ? port_id : 0xff,
					 dev->ifindex);
		if (retry_disengage && !mrc && !fdo_xfrm_port_quiesce(port_id))
			(void)fdo_hw_offload_disengage(port_id);
		mutex_lock(&h->lock);
		clean = !mrc && h->noconf_tx[slot_idx].dev == dev &&
			h->noconf_tx[slot_idx].retained &&
			fdo_hw_noconf_slot_users_locked(h, slot_idx) == 0 &&
			(!has_port || !fdo_hw_port_active_locked(h, port_id)) &&
			!fdo_flow_has_port_orphan(port_id, dev->ifindex);

		if (clean) {
			put_dev = h->noconf_tx[slot_idx].dev;
			tracker = h->noconf_tx[slot_idx].dev_tracker;
			drop_mod = h->noconf_tx[slot_idx].module_pinned;
			memset(&h->noconf_tx[slot_idx], 0,
			       sizeof(h->noconf_tx[slot_idx]));
		}
		mutex_unlock(&h->lock);
		if (put_dev) {
			netdev_put(put_dev, &tracker);
			if (drop_mod)
				module_put(THIS_MODULE);
			fdo_pr_info("hw: NETDEV_UNREGISTER %s drained; released retained netdev pin\n",
				    netdev_name(dev));
		}
		return NOTIFY_DONE;
	}

	/* First unregister pass: close egress & ingress admission atomically. */
	if (slot_idx >= 0)
		h->noconf_tx[slot_idx].unregistered = true;
	if (has_port) {
		fdo_hw_role_admin_disabled[port_id] = true;
		++fdo_hw_role_policy_seq[port_id];
		fdo_hw_set_family_locked(port_id, 0);
	}
	mutex_unlock(&h->lock);

	/* Synchronously withdraw every owner referencing dev (ingress or egress). */
	brc = fdo_bridge_dev_quiesce(port_id, dev->ifindex);
	frc = fdo_flow_port_withdraw(port_id, dev->ifindex);
	mrc = fdo_mc_dev_quiesce(has_port ? port_id : 0xff, dev->ifindex);
	frc = frc ? frc : mrc;
	wrc = dpaa_wgfp_port_quiesce(dev);
	xrc = has_port ? fdo_xfrm_port_quiesce(port_id) : 0;
	if (has_port && !brc && !frc && !wrc && !xrc)
		drc = fdo_hw_offload_disengage(port_id);

	if (slot_idx >= 0) {
		struct net_device *put_dev = NULL;
		netdevice_tracker tracker;
		bool clean = true;

		mutex_lock(&h->lock);
		if (h->noconf_tx[slot_idx].dev == dev &&
		    !h->noconf_tx[slot_idx].retained) {
			clean = !brc && !frc && !wrc && !xrc && !drc &&
				fdo_hw_noconf_slot_users_locked(h, slot_idx) == 0 &&
				(!has_port || !fdo_hw_port_active_locked(h, port_id)) &&
				!fdo_flow_has_port_orphan(port_id, dev->ifindex);
			if (clean) {
				put_dev = h->noconf_tx[slot_idx].dev;
				tracker = h->noconf_tx[slot_idx].dev_tracker;
				memset(&h->noconf_tx[slot_idx], 0,
				       sizeof(h->noconf_tx[slot_idx]));
			} else {
				/* Keep netdev_hold + pin fdo.ko so dpaa_remove
				 * blocks in netdev_wait_allrefs_any() instead of
				 * freeing TX FQs still targeted by FMan records. */
				h->noconf_tx[slot_idx].retained = true;
				h->noconf_tx[slot_idx].module_pinned =
					try_module_get(THIS_MODULE);
				WARN_ON_ONCE(!h->noconf_tx[slot_idx].module_pinned);
			}
		}
		mutex_unlock(&h->lock);
		if (put_dev)
			netdev_put(put_dev, &tracker);
		else if (!clean)
			fdo_pr_err("hw: NETDEV_UNREGISTER %s incomplete (br=%d flow=%d wgfp=%d xfrm=%d dis=%d); retaining netdev reference to prevent TX FQ UAF\n",
				   netdev_name(dev), brc, frc, wrc, xrc, drc);
	}
	return NOTIFY_DONE;
}

static struct notifier_block fdo_hw_netdev_nb = {
	.notifier_call = fdo_hw_netdev_event,
};

static int fdo_hw_fe_engage_locked(struct fdo_hw_pcd *h, struct fdo_hw_port *p,
				   enum fman_pcd_fe_profile profile)
{
	const struct fman_pcd_plcr_hw_profile hw = {
		.trtcm = true,
		.pkt_mode = true,
		.no_pmr = true,
		.cir_bps = fdo_punt_rate_cir,
		.cbs_bytes = fdo_punt_rate_cbs,
		.pir_bps = fdo_punt_rate_pir,
		.pbs_bytes = fdo_punt_rate_pbs,
	};
	int rc;

	lockdep_assert_held(&h->lock);
	if (profile != FMAN_PCD_FE_PROFILE_ROUTED ||
	    !(READ_ONCE(fdo_punt_rate_enable) || fdo_punt_rate_validate))
		return fman_pcd_fe_engage_profile(h->fman, p->port_id, 0,
						  profile);
	rc = fman_pcd_fe_engage_routed_punt(h->fman, p->port_id, &hw);
	if (!rc) {
		p->punt_plcr_last_red = 0;
		p->punt_plcr_drops = 0;
	}
	return rc;
}

static int fdo_punt_rate_stats_get(char *buf, const struct kernel_param *kp)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	unsigned int i;
	int len = 0;

	if (!h || !h->fman)
		return sysfs_emit(buf, "unavailable\n");
	mutex_lock(&h->lock);
	for (i = 0; i < FDO_HW_MAX_PORTS; i++) {
		struct fdo_hw_port *p = &h->port[i];
		u32 green = 0, yellow = 0, red = 0;
		u32 delta;
		u8 profile_id = 0;
		int rc;

		if (!p->in_use)
			continue;
		rc = fman_pcd_fe_punt_read_counters(h->fman, p->port_id,
						    &profile_id, &green, &yellow, &red);
		if (rc == -ENOENT)
			continue;
		if (rc) {
			len += sysfs_emit_at(buf, len,
					     "port=0x%02x profile=%u error=%d\n",
					     p->port_id, profile_id, rc);
			continue;
		}
		delta = red - p->punt_plcr_last_red;
		p->punt_plcr_drops += delta;
		p->punt_plcr_last_red = red;
		len += sysfs_emit_at(buf, len,
				     "port=0x%02x profile=%u green=%u yellow=%u red=%u red_total=%llu\n",
				     p->port_id, profile_id,
				     green, yellow, red,
				     (unsigned long long)p->punt_plcr_drops);
	}
	mutex_unlock(&h->lock);
	if (!len)
		return sysfs_emit(buf, "inactive\n");
	return len;
}

static const struct kernel_param_ops fdo_punt_rate_stats_ops = {
	.get = fdo_punt_rate_stats_get,
};
module_param_cb(punt_rate_stats, &fdo_punt_rate_stats_ops, NULL, 0444);
MODULE_PARM_DESC(punt_rate_stats,
		 "Read per-port CPU punt PLCR green/yellow/red and cumulative red counters");

/* ------------------------------------------------------------------------- */
/* W1-6f (F-344): SEC packet-mode policer & devlink trap policer id 2        */
/* ------------------------------------------------------------------------- */

static bool fdo_sec_rate_enable = true;
static unsigned int fdo_sec_rate_cir = FDO_SEC_PLCR_DEFAULT_CIR;
static unsigned int fdo_sec_rate_pir = FDO_SEC_PLCR_DEFAULT_PIR;
static unsigned int fdo_sec_rate_cbs = FDO_SEC_PLCR_DEFAULT_CBS;
static unsigned int fdo_sec_rate_pbs = FDO_SEC_PLCR_DEFAULT_PBS;

static DEFINE_MUTEX(fdo_sec_plcr_lock);
static struct {
	bool active;
	bool enabled;
	u8 profile_id;
	u32 cir_pps;
	u32 pir_pps;
	u32 cbs_pkts;
	u32 pbs_pkts;
	u32 last_red;
	u64 total_drops;
#if IS_ENABLED(CONFIG_NET_DEVLINK)
	struct devlink *devlink;
	struct devlink_trap_policer dl_policer;
#endif
} fdo_sec_plcr = {
	.enabled = true,
	.profile_id = FMAN_PCD_PLCR_SEC_PROFILE_ID,
	.cir_pps = FDO_SEC_PLCR_DEFAULT_CIR,
	.pir_pps = FDO_SEC_PLCR_DEFAULT_PIR,
	.cbs_pkts = FDO_SEC_PLCR_DEFAULT_CBS,
	.pbs_pkts = FDO_SEC_PLCR_DEFAULT_PBS,
};

module_param_named(sec_rate_cir, fdo_sec_rate_cir, uint, 0444);
MODULE_PARM_DESC(sec_rate_cir, "Initial SEC policer CIR in packets/sec (default 740000)");
module_param_named(sec_rate_pir, fdo_sec_rate_pir, uint, 0444);
MODULE_PARM_DESC(sec_rate_pir, "Initial SEC policer PIR in packets/sec (default 1060000)");
module_param_named(sec_rate_cbs, fdo_sec_rate_cbs, uint, 0444);
MODULE_PARM_DESC(sec_rate_cbs, "Initial SEC policer CBS in packets (default 32)");
module_param_named(sec_rate_pbs, fdo_sec_rate_pbs, uint, 0444);
MODULE_PARM_DESC(sec_rate_pbs, "Initial SEC policer PBS in packets (default 64)");

static int fdo_sec_rate_enable_set(const char *val, const struct kernel_param *kp)
{
	bool old_val = READ_ONCE(fdo_sec_rate_enable);
	bool new_val;
	int rc;

	rc = param_set_bool(val, kp);
	if (rc)
		return rc;
	new_val = READ_ONCE(fdo_sec_rate_enable);
	WRITE_ONCE(fdo_sec_plcr.enabled, new_val);
	if (old_val == new_val || !fdo_hw_is_ready())
		return 0;
	rc = fdo_flow_xfrm_flush_outbound();
	if (rc) {
		/* Records that stayed carry the old setting: keep it. */
		WRITE_ONCE(fdo_sec_rate_enable, old_val);
		WRITE_ONCE(fdo_sec_plcr.enabled, old_val);
		fdo_pr_warn("hw: sec_rate stays %d: outbound IPsec flush failed: %d\n",
			    old_val, rc);
		return rc;
	}
	return 0;
}

static const struct kernel_param_ops fdo_sec_rate_ops = {
	.set = fdo_sec_rate_enable_set,
	.get = param_get_bool,
};
module_param_cb(sec_rate, &fdo_sec_rate_ops, &fdo_sec_rate_enable, 0644);
MODULE_PARM_DESC(sec_rate, "Meter outbound LAN->SEC packets via packet-mode FMan policer (default 1)");

static int fdo_hw_sec_plcr_counters_update_locked(struct fman_pcd *pcd,
						  u32 *green, u32 *yellow,
						  u32 *red_raw)
{
	u32 g = 0, y = 0, r = 0;
	int rc;

	lockdep_assert_held(&fdo_sec_plcr_lock);
	if (!pcd || !READ_ONCE(fdo_sec_plcr.active))
		return -ENOENT;
	rc = fman_pcd_plcr_read_counters(pcd, 0, fdo_sec_plcr.profile_id,
					 &g, &y, &r);
	if (rc)
		return rc;
	fdo_sec_plcr.total_drops += (u32)(r - fdo_sec_plcr.last_red);
	fdo_sec_plcr.last_red = r;
	if (green)
		*green = g;
	if (yellow)
		*yellow = y;
	if (red_raw)
		*red_raw = r;
	return 0;
}

static int fdo_hw_sec_plcr_install_locked(struct fdo_hw_pcd *h,
					  u32 cir, u32 pir, u32 cbs, u32 pbs)
{
	struct fman_pcd_plcr_hw_profile hw = {};
	struct fman_pcd *pcd;
	int rc;

	lockdep_assert_held(&fdo_sec_plcr_lock);
	if (!h || !h->fman)
		return -ENODEV;
	if (cir < FDO_SEC_PLCR_RATE_MIN || cir > FDO_SEC_PLCR_RATE_MAX ||
	    pir < cir || pir > FDO_SEC_PLCR_RATE_MAX ||
	    cbs < FDO_SEC_PLCR_BURST_MIN || cbs > FDO_SEC_PLCR_BURST_MAX ||
	    pbs < FDO_SEC_PLCR_BURST_MIN || pbs > FDO_SEC_PLCR_BURST_MAX)
		return -EINVAL;
	pcd = fman_get_pcd(h->fman);
	if (!pcd)
		return -ENODEV;

	if (READ_ONCE(fdo_sec_plcr.active))
		(void)fdo_hw_sec_plcr_counters_update_locked(pcd, NULL, NULL, NULL);

	hw.trtcm = true;
	hw.color_aware = false;
	hw.drop_yellow = false;
	hw.pkt_mode = true;
	hw.no_pmr = true;
	hw.next_nia = FMAN_PCD_PLCR_POST_FE_NIA;
	hw.cir_bps = cir;
	hw.cbs_bytes = cbs;
	hw.pir_bps = pir;
	hw.pbs_bytes = pbs;

	rc = fman_pcd_plcr_install(pcd, 0, fdo_sec_plcr.profile_id, &hw);
	if (rc)
		return rc;

	WRITE_ONCE(fdo_sec_plcr.active, true);
	fdo_sec_plcr.last_red = 0;
	fdo_sec_plcr.cir_pps = cir;
	fdo_sec_plcr.pir_pps = pir;
	fdo_sec_plcr.cbs_pkts = cbs;
	fdo_sec_plcr.pbs_pkts = pbs;
	fdo_sec_rate_cir = cir;
	fdo_sec_rate_pir = pir;
	fdo_sec_rate_cbs = cbs;
	fdo_sec_rate_pbs = pbs;
	return 0;
}

bool fdo_hw_sec_plcr_get(u8 *pp_no)
{
	if (!READ_ONCE(fdo_sec_plcr.active) || !READ_ONCE(fdo_sec_plcr.enabled))
		return false;
	if (pp_no)
		*pp_no = fdo_sec_plcr.profile_id;
	return true;
}

int fdo_hw_sec_plcr_set(u32 cir, u32 pir, u32 cbs, u32 pbs)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	int rc;

	if (!h)
		return -ENODEV;
	mutex_lock(&fdo_sec_plcr_lock);
	rc = fdo_hw_sec_plcr_install_locked(h, cir, pir, cbs, pbs);
	mutex_unlock(&fdo_sec_plcr_lock);
	return rc;
}

int fdo_hw_sec_plcr_get_stats(u32 *green, u32 *yellow, u32 *red, u64 *drops)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fman_pcd *pcd = (h && h->fman) ? fman_get_pcd(h->fman) : NULL;
	int rc;

	if (!pcd)
		return -ENODEV;
	mutex_lock(&fdo_sec_plcr_lock);
	rc = fdo_hw_sec_plcr_counters_update_locked(pcd, green, yellow, red);
	if (!rc && drops)
		*drops = fdo_sec_plcr.total_drops;
	mutex_unlock(&fdo_sec_plcr_lock);
	return rc;
}

#if IS_ENABLED(CONFIG_NET_DEVLINK)
static int fdo_devlink_policer_set(struct devlink *devlink,
				   const struct devlink_trap_policer *policer,
				   u64 rate, u64 burst,
				   struct netlink_ext_ack *extack)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	int rc;

	if (policer->id != FDO_SEC_PLCR_ID)
		return -EINVAL;
	if (rate < FDO_SEC_PLCR_RATE_MIN || rate > FDO_SEC_PLCR_RATE_MAX ||
	    burst < FDO_SEC_PLCR_BURST_MIN || burst > FDO_SEC_PLCR_BURST_MAX)
		return -EINVAL;
	if (!h) {
		NL_SET_ERR_MSG_MOD(extack, "FMan PCD handle unavailable");
		return -ENODEV;
	}
	mutex_lock(&fdo_sec_plcr_lock);
	rc = fdo_hw_sec_plcr_install_locked(h, (u32)rate, (u32)rate,
					    (u32)burst, (u32)burst);
	mutex_unlock(&fdo_sec_plcr_lock);
	if (rc)
		NL_SET_ERR_MSG_MOD(extack, "SEC policer hardware update failed");
	return rc;
}

static int fdo_devlink_policer_counter_get(struct devlink *devlink,
					   const struct devlink_trap_policer *policer,
					   u64 *p_drops)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fman_pcd *pcd = (h && h->fman) ? fman_get_pcd(h->fman) : NULL;
	int rc;

	if (policer->id != FDO_SEC_PLCR_ID)
		return -EINVAL;
	if (!pcd)
		return -ENODEV;
	mutex_lock(&fdo_sec_plcr_lock);
	rc = fdo_hw_sec_plcr_counters_update_locked(pcd, NULL, NULL, NULL);
	if (!rc)
		*p_drops = fdo_sec_plcr.total_drops;
	mutex_unlock(&fdo_sec_plcr_lock);
	return rc;
}

static const struct devlink_ops fdo_devlink_ops = {
	.trap_policer_set		= fdo_devlink_policer_set,
	.trap_policer_counter_get	= fdo_devlink_policer_counter_get,
};
#endif

static void fdo_hw_sec_plcr_init(void)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct device *fman_dev;
	struct fman_pcd *pcd;
	u32 cir, pir, cbs, pbs;
#if IS_ENABLED(CONFIG_NET_DEVLINK)
	struct devlink *dl;
#endif
	int rc;

	WRITE_ONCE(fdo_sec_plcr.enabled, READ_ONCE(fdo_sec_rate_enable));
	if (!h || !h->fman)
		return;
	pcd = fman_get_pcd(h->fman);
	fman_dev = fman_get_dev(h->fman);
	if (!pcd || !fman_dev)
		return;

	cir = fdo_sec_rate_cir;
	pir = fdo_sec_rate_pir;
	cbs = fdo_sec_rate_cbs;
	pbs = fdo_sec_rate_pbs;
	if (cir < FDO_SEC_PLCR_RATE_MIN || cir > FDO_SEC_PLCR_RATE_MAX ||
	    pir < cir || pir > FDO_SEC_PLCR_RATE_MAX ||
	    cbs < FDO_SEC_PLCR_BURST_MIN || cbs > FDO_SEC_PLCR_BURST_MAX ||
	    pbs < FDO_SEC_PLCR_BURST_MIN || pbs > FDO_SEC_PLCR_BURST_MAX) {
		fdo_pr_warn("hw: invalid sec_rate params (%u/%u, %u/%u); resetting to defaults\n",
			    cir, pir, cbs, pbs);
		cir = FDO_SEC_PLCR_DEFAULT_CIR;
		pir = FDO_SEC_PLCR_DEFAULT_PIR;
		cbs = FDO_SEC_PLCR_DEFAULT_CBS;
		pbs = FDO_SEC_PLCR_DEFAULT_PBS;
	}

	mutex_lock(&fdo_sec_plcr_lock);
	fdo_sec_plcr.total_drops = 0;
	fdo_sec_plcr.last_red = 0;
	rc = fdo_hw_sec_plcr_install_locked(h, cir, pir, cbs, pbs);
	mutex_unlock(&fdo_sec_plcr_lock);
	if (rc) {
		fdo_pr_warn("hw: SEC rate policer install failed (%d); policing disabled\n",
			    rc);
		return;
	}

#if IS_ENABLED(CONFIG_NET_DEVLINK)
	fdo_sec_plcr.dl_policer = (struct devlink_trap_policer)
		DEVLINK_TRAP_POLICER(FDO_SEC_PLCR_ID,
				     fdo_sec_plcr.pir_pps,
				     fdo_sec_plcr.pbs_pkts,
				     FDO_SEC_PLCR_RATE_MAX,
				     FDO_SEC_PLCR_RATE_MIN,
				     FDO_SEC_PLCR_BURST_MAX,
				     FDO_SEC_PLCR_BURST_MIN);
	dl = devlink_alloc(&fdo_devlink_ops, 0, fman_dev);
	if (!dl) {
		fdo_pr_warn("hw: devlink_alloc for SEC policer failed\n");
		return;
	}
	devl_lock(dl);
	rc = devl_trap_policers_register(dl, &fdo_sec_plcr.dl_policer, 1);
	devl_unlock(dl);
	if (rc) {
		fdo_pr_warn("hw: devl_trap_policers_register failed (%d)\n", rc);
		devlink_free(dl);
		return;
	}
	devlink_register(dl);
	fdo_sec_plcr.devlink = dl;
#endif
	fdo_pr_info("hw: SEC packet-mode policer ready (slot %u, cir=%u pir=%u pps, cbs=%u pbs=%u pkts)\n",
		    fdo_sec_plcr.profile_id, fdo_sec_plcr.cir_pps,
		    fdo_sec_plcr.pir_pps, fdo_sec_plcr.cbs_pkts,
		    fdo_sec_plcr.pbs_pkts);
}

static void fdo_hw_sec_plcr_exit(void)
{
	struct fdo_hw_pcd *h = fdo_hw_pcd_get();
	struct fman_pcd *pcd = (h && h->fman) ? fman_get_pcd(h->fman) : NULL;

#if IS_ENABLED(CONFIG_NET_DEVLINK)
	if (fdo_sec_plcr.devlink) {
		struct devlink *dl = fdo_sec_plcr.devlink;

		fdo_sec_plcr.devlink = NULL;
		devlink_unregister(dl);
		devl_lock(dl);
		devl_trap_policers_unregister(dl, &fdo_sec_plcr.dl_policer, 1);
		devl_unlock(dl);
		devlink_free(dl);
	}
#endif
	mutex_lock(&fdo_sec_plcr_lock);
	if (READ_ONCE(fdo_sec_plcr.active)) {
		WRITE_ONCE(fdo_sec_plcr.active, false);
		if (pcd)
			fman_pcd_plcr_destroy(pcd, 0, fdo_sec_plcr.profile_id);
	}
	mutex_unlock(&fdo_sec_plcr_lock);
}

/* ------------------------------------------------------------------------- */
/* Module hooks                                                               */
/* ------------------------------------------------------------------------- */

int fdo_hw_init(void)
{
	struct fdo_hw_ucode_version v;
	int rc;

	rc = fdo_hw_ucode_get_version(&v);
	if (rc)
		fdo_pr_warn("hw: ucode version probe failed (%d); FDO_CMD_GET_INFO will report zeros\n",
			    rc);

	fdo_punt_rate_params_init();
	(void)fdo_hw_pcd_bringup();
	fdo_hw_sec_plcr_init();
	rc = register_netdevice_notifier(&fdo_hw_netdev_nb);
	if (rc)
		fdo_pr_warn("hw: register_netdevice_notifier failed (%d)\n", rc);
	else
		fdo_hw_netdev_notifier_registered = true;
	return 0;
}

bool fdo_hw_is_ready(void)
{
	return READ_ONCE(fdo_hw_ready);
}
EXPORT_SYMBOL_GPL(fdo_hw_is_ready);

/* G10 for the WireGuard fast path (dpaa_wgfp.h). */
static bool fdo_hw_wgfp_egress_soft(int ifindex)
{
	return fdo_hw_dev_has_soft_qdisc(ifindex);
}

void fdo_hw_set_ready(bool ready)
{
	if (!ready) {	/* waits for running WGFP callers before teardown */
		dpaa_wgfp_set_family_policy(NULL);
		dpaa_wgfp_set_egress_policy(NULL);
	}
	kernel_param_lock(THIS_MODULE);
	WRITE_ONCE(fdo_hw_ready, ready);
	kernel_param_unlock(THIS_MODULE);
	if (ready) {
		dpaa_wgfp_set_egress_policy(fdo_hw_wgfp_egress_soft);
		dpaa_wgfp_set_family_policy(fdo_hw_wgfp_family);
	}
}

void fdo_hw_exit(void)
{
	fdo_hw_sec_plcr_exit();
	if (fdo_hw_netdev_notifier_registered) {
		unregister_netdevice_notifier(&fdo_hw_netdev_nb);
		fdo_hw_netdev_notifier_registered = false;
	}
	fdo_hw_pcd_teardown();
	WRITE_ONCE(fdo_hw_cached_valid, false);
}
