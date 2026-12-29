// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - kunit suite registration (PR4 / M0.4)
 *
 * The harness module fdo_kunit.ko is built only when
 * CONFIG_NET_FDO_KUNIT_TEST is enabled. Loading it registers every
 * FDO kunit suite via kunit_test_suites(). Results are printed to
 * dmesg in KTAP format and surfaced through /sys/kernel/debug/kunit/
 * when the kernel is booted with kunit=enable.
 *
 * PR4 wires exactly one suite (fdo_dummy_suite, defined in
 * fdo_test_dummy.c). M1 PRs will append further suites here as new
 * subsystems land:
 *   - fdo_genl_suite        (PR5)
 *   - fdo_flow_suite        (PR7, rhashtable RCU lookup/insert/remove)
 *   - fdo_flow_offload_suite (PR8, flow_block_cb dispatch)
 *
 * The fdo_hostcmd_suite originally planned for PR6 was dropped: the
 * v1.3 thin-userspace decision deleted the fdo_hostcmd.c opcode/encoder
 * layer it covered (see fdo_internal.h), so no fdo_hostcmd_suite is
 * defined and it must NOT be registered below.
 *
 * Keep the suite array in declaration order so a missing/duplicated
 * registration fails to compile rather than silently dropping
 * coverage.
 */

#include <kunit/test.h>
#include <linux/module.h>

extern struct kunit_suite fdo_dummy_suite;
extern struct kunit_suite fdo_flow_suite;
extern struct kunit_suite fdo_flow_offload_suite;
extern struct kunit_suite fdo_genl_suite;
extern struct kunit_suite fdo_hw_pcd_suite;
extern struct kunit_suite fdo_bridge_suite;
extern struct kunit_suite fdo_xfrm_suite;
extern struct kunit_suite fdo_natpt_suite;
extern struct kunit_suite fdo_mc_suite;
extern struct kunit_suite fdo_tunnel_suite;

/*
 * kunit_test_suites() is variadic: append further suites here as the
 * M1/M2 PRs land them. Order does not matter for execution but stays
 * canonical for readability. fdo_genl_suite landed in PR9 (M1.5);
 * fdo_hw_pcd_suite landed in PR14g-body-4 (M2.5g) and covers the
 * FMan PCD dispatcher contract (pack/unpack helpers, no-HW fallback
 * arms, TOKEN_NONE no-op tear-down) that fdo_flow.c body-3 depends
 * on.
 */
kunit_test_suites(&fdo_dummy_suite, &fdo_flow_suite,
  &fdo_flow_offload_suite, &fdo_genl_suite,
  &fdo_hw_pcd_suite, &fdo_bridge_suite, &fdo_xfrm_suite,
  &fdo_natpt_suite, &fdo_mc_suite, &fdo_tunnel_suite);

MODULE_AUTHOR("FDO contributors");
MODULE_DESCRIPTION("FDO kunit test harness");
MODULE_LICENSE("GPL v2");
