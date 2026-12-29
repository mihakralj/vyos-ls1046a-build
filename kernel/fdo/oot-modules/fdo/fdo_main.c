// SPDX-License-Identifier: GPL-2.0
/*
 * fdo_main.c — module init/exit for FDO
 *
 * PR1 (M0.1) skeleton: registers the generic-netlink family and the
 * subordinate subsystems (which are all stubs at this point). Any
 * subsystem that fails on init causes a clean teardown of the previous
 * ones — strict reverse-order unwind via goto labels.
 *
 * See specs/fdo-rewrite-spec.md §4.2 for the full module layout
 * and plans/archive/ASK2-IMPLEMENTATION.md for the PR breakdown.
 */
#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/workqueue.h>
#include <net/genetlink.h>

#include "include/fdo_internal.h"

/* Dedicated high-priority unbound workqueue for FDO control/teardown work so
 * 4-core NAPI/softirq saturation cannot starve the bridge, stats, pending-poll,
 * qdisc or align workers. Intentionally omits WQ_MEM_RECLAIM (workers take
 * RTNL); so does fdo_walk_wq. */
struct workqueue_struct *fdo_ctrl_wq;
/* Nice-0 unbound workqueue for the work items that walk the whole flow table
 * (neighbour repair and the dev/FDB/FIB/PPPoE flushes). On fdo_ctrl_wq a
 * nice -20 worker in the root cgroup takes ~99 % of a CPU against nice-0
 * sessions under FAIR_GROUP_SCHED, so a long walk there starves latency-
 * sensitive tasks even with yield points (A448). */
struct workqueue_struct *fdo_walk_wq;

static int __init fdo_init(void)
{
	int rc;

	fdo_pr_info("loading FDO %s — FMan PCD AC_CC + FE/eHash + dedicated-TX-FQ\n",
		    FDO_DRV_VERSION_STR);

	fdo_ctrl_wq = alloc_workqueue("fdo_ctrl_wq",
				      WQ_UNBOUND | WQ_HIGHPRI, 0);
	if (!fdo_ctrl_wq) {
		rc = -ENOMEM;
		goto err_wq;
	}
	fdo_walk_wq = alloc_workqueue("fdo_walk_wq", WQ_UNBOUND, 0);
	if (!fdo_walk_wq) {
		rc = -ENOMEM;
		goto err_walk_wq;
	}

	rc = fdo_hw_init();
	if (rc)
		goto err_hw;

rc = fdo_stats_init();
if (rc)
goto err_stats;

rc = fdo_flow_init();
if (rc)
goto err_flow;

	/* Neighbour and bridge events feed the flow offload state: it is set
	 * up before their notifiers and torn down after them. */
	rc = fdo_flow_offload_init();
	if (rc)
		goto err_offload;

	rc = fdo_neigh_init();
	if (rc)
		goto err_neigh;

	rc = fdo_bridge_init();
	if (rc)
		goto err_bridge;

	rc = fdo_op_init();
	if (rc)
		goto err_op;

	rc = fdo_caam_init();
	if (rc)
		goto err_caam;

	rc = fdo_debugfs_init();
	if (rc)
		goto err_debugfs;

	rc = fdo_genl_register();
	if (rc)
		goto err_genl;

	/* Native block callbacks pin the module until their blocks unbind. */
	rc = fdo_flow_offload_register();
	if (rc)
		goto err_register;

	fdo_mc_init();		/* W3-5, default off; never fails the load */
	fdo_align_start();
	fdo_hw_set_ready(true);
	fdo_xfrm_attach();	/* last: the module then stays loaded */
	fdo_pr_info("ready (genl family registered, flow_offload + hw + genl active)\n");
	return 0;

err_register:
	fdo_genl_unregister();
err_genl:
	fdo_debugfs_exit();
err_debugfs:
	fdo_caam_exit();
err_caam:
	fdo_op_exit();
err_op:
	fdo_bridge_exit();
err_bridge:
	fdo_neigh_exit();
err_neigh:
	fdo_flow_offload_exit();
err_offload:
	fdo_flow_exit();
err_flow:
fdo_stats_exit();
err_stats:
	fdo_hw_exit();
err_hw:
	destroy_workqueue(fdo_walk_wq);
	fdo_walk_wq = NULL;
err_walk_wq:
	destroy_workqueue(fdo_ctrl_wq);
	fdo_ctrl_wq = NULL;
err_wq:
	fdo_pr_err("init failed: %d\n", rc);
	return rc;
}

static void __exit fdo_exit(void)
{
	fdo_natpt_exit();
	fdo_hw_set_ready(false);
	fdo_mc_exit();
	fdo_align_stop();
	fdo_genl_unregister();
	fdo_debugfs_exit();
	fdo_caam_exit();
	fdo_op_exit();
	fdo_bridge_exit();
	fdo_neigh_exit();
	fdo_flow_offload_exit();
	fdo_flow_exit();
	fdo_stats_exit();
	fdo_hw_exit();
	destroy_workqueue(fdo_walk_wq);
	fdo_walk_wq = NULL;
	destroy_workqueue(fdo_ctrl_wq);
	fdo_ctrl_wq = NULL;
	fdo_pr_info("unloaded\n");
}

module_init(fdo_init);
module_exit(fdo_exit);

MODULE_AUTHOR("VyOS LS1046A maintainers");
MODULE_DESCRIPTION("FDO — NXP LS1046A FMan/210 hardware offload engine");
MODULE_LICENSE("GPL");
MODULE_VERSION(FDO_DRV_VERSION_STR);
MODULE_ALIAS_GENL_FAMILY(FDO_GENL_NAME);
