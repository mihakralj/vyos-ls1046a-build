// SPDX-License-Identifier: GPL-2.0
/*
 * ASK2 - op subsystem (lifecycle hook only)
 *
 * The operator-facing netlink receiver is NOT here: it is the generic
 * netlink family in fdo_genl.c, which serves the query surface defined by
 * kernel/fdo/uapi/ask.yaml (get-info, dump-flows, get-flow,
 * flush-flows, engage, disengage). Op-mode `show interfaces ethernet
 * eth<n> offload ask flows` drives ASK_CMD_DUMP_FLOWS there;
 * fdo_genl_fill_one_flow() emits the full 5-tuple + iif/oif + stats
 * (T-M7-2). This TU keeps only the module init/exit lifecycle hooks.
 */

#include <linux/kernel.h>
#include "include/fdo_internal.h"

int fdo_op_init(void)
{
	fdo_pr_dbg("op: init (stub)\n");
	return 0;
}

void fdo_op_exit(void)
{
	fdo_pr_dbg("op: exit (stub)\n");
}
