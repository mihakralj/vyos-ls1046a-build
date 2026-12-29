// SPDX-License-Identifier: GPL-2.0
/* Host fault injection for the extracted VLAN and bridge parameter setters. */
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

typedef uint8_t u8;
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define THIS_MODULE NULL
#define fdo_pr_err(...) ((void)0)
#define pr_err(...) ((void)0)
#define pr_warn(...) ((void)0)

struct kernel_param { void *arg; };
static bool fdo_vlan_offload = true;
static bool fdo_bridge_offload = true;
static bool fdo_hw_ready = true;
static bool fdo_vlan_disable_incomplete;
static bool fdo_bridge_disable_incomplete;
static bool allow_module_get = true;
static bool bridge_paused;
static int module_refs, routed_calls, bridge_calls, bridge_kicks;
static int legacy_teardowns, legacy_reengages;
static int routed_result, bridge_result;
static int bridge_all_calls, bridge_all_result;
static u8 fdo_hw_port_family[256];
static pthread_mutex_t param_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t test_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t test_cond = PTHREAD_COND_INITIALIZER;
static bool block_parse, parse_entered, release_parse, ready_started, ready_done;

static void kernel_param_lock(void *module)
{
	assert(!pthread_mutex_lock(&param_lock));
}

static void kernel_param_unlock(void *module)
{
	assert(!pthread_mutex_unlock(&param_lock));
}

static int kstrtobool(const char *val, bool *result)
{
	assert(!pthread_mutex_lock(&test_lock));
	if (block_parse) {
		parse_entered = true;
		pthread_cond_broadcast(&test_cond);
		while (!release_parse)
			assert(!pthread_cond_wait(&test_cond, &test_lock));
	}
	assert(!pthread_mutex_unlock(&test_lock));
	if (!strcmp(val, "Y") || !strcmp(val, "1"))
		*result = true;
	else if (!strcmp(val, "N") || !strcmp(val, "0"))
		*result = false;
	else
		return -EINVAL;
	return 0;
}

static int param_set_bool(const char *val, const struct kernel_param *kp)
{
	bool value;
	int rc = kstrtobool(val ? val : "1", &value);

	if (!rc)
		*(bool *)kp->arg = value;
	return rc;
}

static bool try_module_get(void *module)
{
	if (!allow_module_get)
		return false;
	module_refs++;
	return true;
}

static void module_put(void *module)
{
	assert(module_refs == 1);
	module_refs--;
}

static u8 fdo_hw_port_family_get(u8 port) { return fdo_hw_port_family[port]; }
static int fdo_vlan_cc_teardown_port(u8 port) { legacy_teardowns++; return 0; }
static int fdo_hw_fe_reengage(u8 port) { legacy_reengages++; return 0; }
static void fdo_bridge_kick(void) { bridge_kicks++; }
static int fdo_bridge_sync_classes(void) { return 0; }
static void fdo_bridge_vlan_pause(void) { bridge_paused = true; }
static void fdo_bridge_vlan_resume(void) { bridge_paused = false; bridge_kicks++; }

static int fdo_flow_vlan_flush(void)
{
	assert(!fdo_vlan_offload && bridge_paused);
	routed_calls++;
	return routed_result;
}

static int fdo_bridge_vlan_flush(void)
{
	assert(!fdo_vlan_offload && bridge_paused);
	bridge_calls++;
	return bridge_result;
}

static int fdo_bridge_flush_all(void)
{
	assert(!fdo_bridge_offload);
	bridge_all_calls++;
	return bridge_all_result;
}

/* WGFP per-port family policy (97d5388f): fdo_hw_set_ready() installs it once ready and clears
 * it before the ready flag drops. */
struct net_device;
typedef u8 (*dpaa_wgfp_family_fn)(struct net_device *dev);
static u8 fdo_hw_wgfp_family(struct net_device *dev) { (void)dev; return 0; }
static dpaa_wgfp_family_fn family_policy;
static void dpaa_wgfp_set_family_policy(dpaa_wgfp_family_fn fn) { family_policy = fn; }
static bool (*egress_policy)(int ifindex);
static bool fdo_hw_wgfp_egress_soft(int ifindex) { (void)ifindex; return false; }
static void dpaa_wgfp_set_egress_policy(bool (*fn)(int ifindex)) { egress_policy = fn; }

#include "vlan_switch_body.h"

static void *disable_before_ready(void *arg)
{
	struct kernel_param *kp = arg;

	kernel_param_lock(THIS_MODULE);
	assert(!fdo_vlan_offload_set("N", kp));
	kernel_param_unlock(THIS_MODULE);
	return NULL;
}

static void *publish_ready(void *arg)
{
	assert(!pthread_mutex_lock(&test_lock));
	ready_started = true;
	pthread_cond_broadcast(&test_cond);
	assert(!pthread_mutex_unlock(&test_lock));
	fdo_hw_set_ready(true);
	assert(family_policy == fdo_hw_wgfp_family);
	assert(egress_policy == fdo_hw_wgfp_egress_soft);
	assert(!pthread_mutex_lock(&test_lock));
	ready_done = true;
	pthread_cond_broadcast(&test_cond);
	assert(!pthread_mutex_unlock(&test_lock));
	return NULL;
}

int main(void)
{
	struct kernel_param kp = { .arg = &fdo_vlan_offload };
	struct kernel_param bridge_kp = { .arg = &fdo_bridge_offload };
	pthread_t writer, initializer;
	struct timespec deadline;
	int rc;

	/* A bridge kill-switch failure must be returned and block re-enable. */
	bridge_all_result = -ETIMEDOUT;
	assert(fdo_bridge_offload_set("N", &bridge_kp) == -ETIMEDOUT);
	assert(!fdo_bridge_offload && fdo_bridge_disable_incomplete);
	assert(bridge_all_calls == 1 && !module_refs);
	assert(fdo_bridge_offload_set("Y", &bridge_kp) == -EBUSY);
	assert(!fdo_bridge_offload && bridge_all_calls == 1);
	bridge_all_result = 0;
	assert(fdo_bridge_offload_set("N", &bridge_kp) == 0);
	assert(!fdo_bridge_disable_incomplete && bridge_all_calls == 2);
	assert(fdo_bridge_offload_set("Y", &bridge_kp) == 0 && fdo_bridge_offload);
	assert(bridge_all_calls == 2 && !module_refs);
	assert(fdo_bridge_offload_set("invalid", &bridge_kp) == -EINVAL);
	assert(fdo_bridge_offload && bridge_all_calls == 2 && !module_refs);
	allow_module_get = false;
	assert(fdo_bridge_offload_set("N", &bridge_kp) == -ENODEV);
	assert(fdo_bridge_offload && bridge_all_calls == 2);
	allow_module_get = true;
	fdo_hw_ready = false;
	assert(fdo_bridge_offload_set("N", &bridge_kp) == 0);
	assert(!fdo_bridge_offload && bridge_all_calls == 2);
	assert(fdo_bridge_offload_set(NULL, &bridge_kp) == 0 && fdo_bridge_offload);
	fdo_hw_ready = true;

	fdo_hw_port_family[0x10] = 1;
	rc = fdo_vlan_offload_set("N", &kp);
	assert(rc == 0 && !fdo_vlan_offload && !bridge_paused);
	assert(routed_calls == 1 && bridge_calls == 1);
	assert(!legacy_teardowns && !legacy_reengages && !module_refs);

	assert(fdo_vlan_offload_set("Y", &kp) == 0 && fdo_vlan_offload);
	routed_result = -ENOMEM;
	assert(fdo_vlan_offload_set("N", &kp) == -ENOMEM);
	assert(!fdo_vlan_offload && bridge_calls == 1 && !module_refs && bridge_paused);
	assert(fdo_vlan_offload_set("Y", &kp) == -EBUSY && !fdo_vlan_offload);
	routed_result = 0;
	assert(fdo_vlan_offload_set("N", &kp) == 0);
	assert(!bridge_paused);
	assert(fdo_vlan_offload_set("Y", &kp) == 0 && fdo_vlan_offload);

	bridge_result = -ETIMEDOUT;
	assert(fdo_vlan_offload_set("N", &kp) == -ETIMEDOUT);
	assert(!fdo_vlan_offload && bridge_paused);
	assert(fdo_vlan_offload_set("Y", &kp) == -EBUSY && !fdo_vlan_offload);
	bridge_result = 0;
	assert(fdo_vlan_offload_set("N", &kp) == 0);
	assert(fdo_vlan_offload_set("Y", &kp) == 0 && fdo_vlan_offload);

	assert(fdo_vlan_offload_set("invalid", &kp) == -EINVAL);
	assert(fdo_vlan_offload && !module_refs);
	fdo_hw_ready = false;
	rc = routed_calls;
	assert(fdo_vlan_offload_set("N", &kp) == 0 && !fdo_vlan_offload);
	assert(routed_calls == rc);
	assert(fdo_vlan_offload_set(NULL, &kp) == 0 && fdo_vlan_offload);
	fdo_hw_ready = true;
	allow_module_get = false;
	assert(fdo_vlan_offload_set("N", &kp) == -ENODEV);
	assert(fdo_vlan_offload && !module_refs);

	/* Readiness cannot overtake a parameter write that began during init. */
	allow_module_get = true;
	fdo_hw_ready = false;
	block_parse = true;
	assert(!pthread_create(&writer, NULL, disable_before_ready, &kp));
	assert(!pthread_mutex_lock(&test_lock));
	while (!parse_entered)
		assert(!pthread_cond_wait(&test_cond, &test_lock));
	assert(!pthread_mutex_unlock(&test_lock));
	assert(!pthread_create(&initializer, NULL, publish_ready, NULL));
	assert(!pthread_mutex_lock(&test_lock));
	while (!ready_started)
		assert(!pthread_cond_wait(&test_cond, &test_lock));
	assert(!clock_gettime(CLOCK_REALTIME, &deadline));
	deadline.tv_sec++;
	while (!ready_done) {
		rc = pthread_cond_timedwait(&test_cond, &test_lock, &deadline);
		if (rc == ETIMEDOUT)
			break;
		assert(!rc);
	}
	assert(!ready_done);
	release_parse = true;
	pthread_cond_broadcast(&test_cond);
	assert(!pthread_mutex_unlock(&test_lock));
	assert(!pthread_join(writer, NULL));
	assert(!pthread_join(initializer, NULL));
	assert(fdo_hw_ready && !fdo_vlan_offload && !bridge_paused && !module_refs);
	puts("VLAN switch: synchronous withdrawal failures are visible and retryable");
	return 0;
}
