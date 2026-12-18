// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - caam subsystem (PR1 stub)
 *
 * Lifecycle hook only. Real implementation lands in a later PR per
 * plans/archive/ASK2-IMPLEMENTATION.md.
 */

#include <linux/kernel.h>
#include "include/fdo_internal.h"

int fdo_caam_init(void)
{
	fdo_pr_dbg("caam: init (stub)\n");
	return 0;
}

void fdo_caam_exit(void)
{
	fdo_pr_dbg("caam: exit (stub)\n");
}
