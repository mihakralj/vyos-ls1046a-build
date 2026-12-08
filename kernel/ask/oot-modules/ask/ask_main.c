// SPDX-License-Identifier: GPL-2.0
/*
 * ask_main.c — module init/exit for ASK2
 *
 * PR1 (M0.1) skeleton: registers the generic-netlink family and the
 * subordinate subsystems (which are all stubs at this point). Any
 * subsystem that fails on init causes a clean teardown of the previous
 * ones — strict reverse-order unwind via goto labels.
 *
 * See specs/ask2-rewrite-spec.md §4.2 for the full module layout
 * and plans/ASK2-IMPLEMENTATION.md for the PR breakdown.
 */
#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/workqueue.h>
#include <net/genetlink.h>

#include "include/ask_internal.h"

/* Dedicated high-priority unbound workqueue for ASK2 control/teardown work so
 * 4-core NAPI/softirq saturation cannot starve the bridge, stats, pending-poll,
 * qdisc or align workers. Intentionally omits WQ_MEM_RECLAIM (workers take
 * RTNL); so does ask_walk_wq. */
struct workqueue_struct *ask_ctrl_wq;
/* Nice-0 unbound workqueue for the work items that walk the whole flow table
 * (neighbour repair and the dev/FDB/FIB/PPPoE flushes). On ask_ctrl_wq a
 * nice -20 worker in the root cgroup takes ~99 % of a CPU against nice-0
 * sessions under FAIR_GROUP_SCHED, so a long walk there starves latency-
 * sensitive tasks even with yield points (A448). */
struct workqueue_struct *ask_walk_wq;

static int __init ask_init(void)
{
	int rc;

	ask_pr_info("loading ASK %s — FMan PCD AC_CC + FE/eHash + dedicated-TX-FQ\n",
		    ASK_DRV_VERSION_STR);

	ask_ctrl_wq = alloc_workqueue("ask_ctrl_wq",
				      WQ_UNBOUND | WQ_HIGHPRI, 0);
	if (!ask_ctrl_wq) {
		rc = -ENOMEM;
		goto err_wq;
	}
	ask_walk_wq = alloc_workqueue("ask_walk_wq", WQ_UNBOUND, 0);
	if (!ask_walk_wq) {
		rc = -ENOMEM;
		goto err_walk_wq;
	}

	rc = ask_hw_init();
	if (rc)
		goto err_hw;

rc = ask_stats_init();
if (rc)
goto err_stats;

rc = ask_flow_init();
if (rc)
goto err_flow;

	rc = ask_neigh_init();
	if (rc)
		goto err_neigh;

	rc = ask_bridge_init();
	if (rc)
		goto err_bridge;

	rc = ask_op_init();
	if (rc)
		goto err_op;

	rc = ask_caam_init();
	if (rc)
		goto err_caam;

	rc = ask_xfrm_init();
	if (rc)
		goto err_xfrm;

	rc = ask_flow_offload_init();
	if (rc)
		goto err_offload;

	rc = ask_debugfs_init();
	if (rc)
		goto err_debugfs;

	rc = ask_genl_register();
	if (rc)
		goto err_genl;

	/* Native block callbacks pin the module until their blocks unbind. */
	rc = ask_flow_offload_register();
	if (rc)
		goto err_register;

	ask_align_start();
	ask_hw_set_ready(true);
	ask_pr_info("ready (genl family registered, flow_offload + hw + genl active)\n");
	return 0;

err_register:
	ask_genl_unregister();
err_genl:
	ask_debugfs_exit();
err_debugfs:
	ask_flow_offload_exit();
err_offload:
	ask_xfrm_exit();
err_xfrm:
	ask_caam_exit();
err_caam:
	ask_op_exit();
err_op:
	ask_bridge_exit();
err_bridge:
	ask_neigh_exit();
err_neigh:
	ask_flow_exit();
err_flow:
ask_stats_exit();
err_stats:
	ask_hw_exit();
err_hw:
	destroy_workqueue(ask_walk_wq);
	ask_walk_wq = NULL;
err_walk_wq:
	destroy_workqueue(ask_ctrl_wq);
	ask_ctrl_wq = NULL;
err_wq:
	ask_pr_err("init failed: %d\n", rc);
	return rc;
}

static void __exit ask_exit(void)
{
	ask_hw_set_ready(false);
	ask_align_stop();
	ask_genl_unregister();
	ask_debugfs_exit();
	ask_flow_offload_exit();
	ask_xfrm_exit();
	ask_caam_exit();
	ask_op_exit();
	ask_bridge_exit();
	ask_neigh_exit();
	ask_flow_exit();
	ask_stats_exit();
	ask_hw_exit();
	destroy_workqueue(ask_walk_wq);
	ask_walk_wq = NULL;
	destroy_workqueue(ask_ctrl_wq);
	ask_ctrl_wq = NULL;
	ask_pr_info("unloaded\n");
}

module_init(ask_init);
module_exit(ask_exit);

MODULE_AUTHOR("VyOS LS1046A maintainers");
MODULE_DESCRIPTION("ASK2 — NXP LS1046A FMan/210 hardware offload engine");
MODULE_LICENSE("GPL");
MODULE_VERSION(ASK_DRV_VERSION_STR);
MODULE_ALIAS_GENL_FAMILY("ask");
