// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - debugfs subsystem.
 *
 * Exposes /sys/kernel/debug/fdo/ with the M1 coarse dataplane mode-switch
 * trigger.  This is the manual operator seam for engaging/disengaging
 * hardware offload on a single FMan RX port before the M7 VyOS op-mode
 * (`set interfaces ethernet eth<n> offload fdo`) is wired - both drive the same
 * fdo_hw_offload_engage()/_disengage() path.
 *
 * /sys/kernel/debug/fdo/offload  (write-only, single-writer)
 *     echo "engage <port>"     > offload   # S0 (RSS) -> S1 (AC_CC)
 *     echo "disengage <port>"  > offload   # S1 (AC_CC) -> S0 (RSS)
 *   <port> is the FMan-side hardware RX port id (decimal or 0x-hex;
 *   eth3 = 0x10).  M1 ships dormant: the engage carries no classification
 *   semantics and is not on a traffic path (control-plane plumbing only).
 */

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/fs.h>
#include <linux/debugfs.h>
#include <linux/hex.h>
#include <linux/rtnetlink.h>
#include <linux/uaccess.h>
#include <linux/string.h>

#include "include/fdo_internal.h"

/*
 * PRODUCTION NOTE (2026-08-11, plans/FDO-PRODUCTION-ARCHITECTURE.md Phase 1):
 * The debugfs surface is gated behind CONFIG_NET_FDO_DEBUG_FS and is compiled
 * OUT of production images. fdo.ko's production control surface is the
 * generic-netlink family (fdo_genl.c) alone. When this symbol is off,
 * no debugfs code is present in the module at all — fdo_debugfs_init()/exit()
 * compile to no-ops below.
 */
#ifdef CONFIG_NET_FDO_DEBUG_FS

static struct dentry *fdo_debugfs_root;

static ssize_t fdo_offload_write(struct file *file, const char __user *ubuf,
				 size_t len, loff_t *ppos)
{
	char buf[96];
	char verb[16];
	char port_str[16];
	unsigned int port;
	int rc;

	if (len == 0 || len >= sizeof(buf))
		return -EINVAL;
	if (copy_from_user(buf, ubuf, len))
		return -EFAULT;
	buf[len] = '\0';

	/* B2 "l2engage <iif>" remains available. Manual "l2add" and
	 * "l2del" are refused until their FE ownership can be tracked. */
	if (!strncmp(buf, "l2", 2)) {
		char iif[IFNAMSIZ], oif[IFNAMSIZ], dmac[18], smac[18];
		u8 da[ETH_ALEN], sa[ETH_ALEN], key[FMAN_PCD_FE_L2_DA_KEY_SIZE];
		unsigned int tci, ethertype;
		int n;

		if (sscanf(buf, "l2engage %15s", iif) == 1) {
			rtnl_lock();
			rc = fdo_hw_b2_l2_engage(iif);
			rtnl_unlock();
			return rc ? rc : len;
		}
		n = sscanf(buf, "l2add %15s %17s %17s %x %x %15s",
			   iif, dmac, smac, &tci, &ethertype, oif);
		if (n != 6)
			n = sscanf(buf, "l2del %15s %17s %17s %x %x",
				   iif, dmac, smac, &tci, &ethertype) == 5 ? 5 : 0;
		if (!n || !mac_pton(dmac, da) || !mac_pton(smac, sa) ||
		    tci > 0xffff || ethertype > 0xffff)
			return -EINVAL;
		fdo_bridge_key(key, da, sa, tci, htons((u16)ethertype));
		rc = fdo_hw_b2_l2_record(iif, key, n == 6 ? oif : NULL, n == 6);
		return rc ? rc : len;
	}

	/* "engage <port>" | "disengage <port>"; base 0 accepts 0x-hex or decimal. */
	if (sscanf(buf, "%15s %15s", verb, port_str) != 2)
		return -EINVAL;
	if (kstrtouint(port_str, 0, &port) || port > 0xff)
		return -EINVAL;

	if (!strcmp(verb, "engage")) {
		rtnl_lock();
		rc = fdo_hw_offload_engage_role((u8)port,
						FMAN_PCD_FE_PROFILE_ROUTED,
						false, 0);
		rtnl_unlock();
		if (rc)
			return rc;
		/* CR-012: safe here -- plain debugfs write process context,
		 * never called with flow_block_lock held. Must NOT be called
		 * from inside fdo_hw_offload_engage() itself (see
		 * fdo_hw_prewarm_egress_fq()). */
		fdo_hw_prewarm_egress_fq((u8)port);
	} else if (!strcmp(verb, "disengage")) {
		rtnl_lock();
		rc = fdo_hw_offload_disengage_admin((u8)port);
		rtnl_unlock();
		if (rc)
			return rc;
	} else {
		return -EINVAL;
	}

	return len;
}

static const struct file_operations fdo_offload_fops = {
	.owner	= THIS_MODULE,
	.open	= simple_open,
	.write	= fdo_offload_write,
	.llseek	= noop_llseek,
};

int fdo_debugfs_init(void)
{
	fdo_debugfs_root = debugfs_create_dir(FDO_DRV_NAME, NULL);
	if (IS_ERR(fdo_debugfs_root)) {
		/* debugfs disabled or unavailable - non-fatal, ship without it. */
		fdo_pr_dbg("debugfs: unavailable (%ld); offload trigger absent\n",
			   PTR_ERR(fdo_debugfs_root));
		fdo_debugfs_root = NULL;
		return 0;
	}

	debugfs_create_file("offload", 0200, fdo_debugfs_root, NULL,
			    &fdo_offload_fops);
	fdo_natpt_debugfs_init(fdo_debugfs_root);

	fdo_pr_dbg("debugfs: /sys/kernel/debug/%s/offload ready\n",
		   FDO_DRV_NAME);
	return 0;
}

void fdo_debugfs_exit(void)
{
	debugfs_remove_recursive(fdo_debugfs_root);
	fdo_debugfs_root = NULL;
	fdo_pr_dbg("debugfs: exit\n");
}

#else /* !CONFIG_NET_FDO_DEBUG_FS */

int fdo_debugfs_init(void)
{
	return 0;
}

void fdo_debugfs_exit(void)
{
}

#endif /* CONFIG_NET_FDO_DEBUG_FS */
