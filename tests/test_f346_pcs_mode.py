"""F-346: writing pcs_1g_autoneg at run time takes effect, in both directions."""

import ast
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FIXUP = ROOT / "bin/kernel-fixups/F_346.py"
STEP = "static void memac_1g_pcs_auto_step(struct work_struct *work)\n{"
CONFIG = "\tif (state->interface == PHY_INTERFACE_MODE_1000BASEX &&\n\t    !IS_ERR_OR_NULL("

HARNESS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define HZ 100
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define IS_ERR_OR_NULL(p) (!(p))
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
struct work_struct { int unused; };
struct delayed_work { struct work_struct work; };
#define to_delayed_work(w) container_of(w, struct delayed_work, work)
struct phylink_pcs { int unused; };
struct fman_mac {
	struct delayed_work pcs_1g_work;
	struct phylink_pcs *sgmii_pcs;
	void *regs;
	bool pcs_1g_active, pcs_1g_forced, pcs_1g_inband_an, pcs_1g_fixed, pcs_1g_link, pcs_1g_heard;
	unsigned int pcs_1g_down_ticks, pcs_1g_quiet_ticks;
	u64 pcs_1g_rx_snap;
};
static int pcs_1g_autoneg = 2, programmed, scheduled;
static bool hw_fixed, link, pending;
static bool lynx_pcs_read_c22_link(struct phylink_pcs *p) { (void)p; return link; }
static u64 memac_read_rfrm(void *r) { (void)r; return 0; }
static void lynx_pcs_set_1000basex_fixed(struct phylink_pcs *p, bool fixed)
{ (void)p; hw_fixed = fixed; programmed++; }
static void schedule_delayed_work(struct delayed_work *w, int d) { (void)w; (void)d; scheduled++; pending = true; }
static void cancel_delayed_work_sync(struct delayed_work *w) { (void)w; pending = false; }
#define PHY_INTERFACE_MODE_SGMII 1
#define PHY_INTERFACE_MODE_1000BASEX 2
#define MLO_AN_INBAND 1
#define MLO_AN_FIXED 2
#define ETHTOOL_LINK_MODE_Autoneg_BIT 0
static bool phylink_autoneg_inband(unsigned int m) { return m == MLO_AN_INBAND; }
static bool linkmode_test_bit(int bit, const unsigned long *adv) { return (*adv >> bit) & 1UL; }
struct phylink_link_state { int interface; unsigned long advertising[1]; };
static struct phylink_pcs pcs;
static struct fman_mac mac = { .sgmii_pcs = &pcs, .pcs_1g_active = true, .pcs_1g_inband_an = true };

@STEP@

/* The PCS part of memac_mac_config(). */
static void config_an(int interface, unsigned int mode, bool adv_an)
{
	struct phylink_link_state st = { interface, { adv_an ? 1UL : 0UL } }, *state = &st;
	struct fman_mac *memac = &mac;
	void *regs = memac->regs;

	(void)regs;
@CONFIG@}

static void config(int interface)
{
	config_an(interface, MLO_AN_INBAND, true);
}

static void step(void)
{
	int was = scheduled;

	memac_1g_pcs_auto_step(&mac.pcs_1g_work.work);
	assert(scheduled == was + 1);	/* always polls on */
}

int main(void)
{
	/* 2 -> 0: fixed, programmed once. */
	pcs_1g_autoneg = 0;
	step(); step(); step(); step();
	assert(hw_fixed && programmed == 1);
	/* 0 -> 1: autonegotiation, and no fallback while the link is down. */
	pcs_1g_autoneg = 1;
	for (int i = 0; i < 10; i++)
		step();
	assert(!hw_fixed && programmed == 2);
	/* 1 -> 2: the fallback runs again. */
	pcs_1g_autoneg = 2;
	for (int i = 0; i < 3; i++)
		step();
	assert(hw_fixed);
	/* Forcing the mode the fallback already chose still pins it. */
	pcs_1g_autoneg = 0;
	for (int i = 0; i < 10; i++)
		step();
	assert(hw_fixed);
	/* Another interface mode stopped the work. */
	mac.pcs_1g_active = false;
	programmed = scheduled = 0;
	memac_1g_pcs_auto_step(&mac.pcs_1g_work.work);
	assert(!programmed && !scheduled);

	/* A link configured in any mode follows later writes. */
	for (int from = 0; from < 3; from++) {
		for (int to = 0; to < 3; to++) {
			memset(&mac, 0, sizeof(mac));
			mac.sgmii_pcs = &pcs;
			pending = false;
			pcs_1g_autoneg = from;
			config(PHY_INTERFACE_MODE_1000BASEX);
			assert(hw_fixed == (from == 0) && pending);
			config(PHY_INTERFACE_MODE_1000BASEX);
			assert(hw_fixed == (from == 0) && pending);
			pcs_1g_autoneg = to;
			step();
			assert(hw_fixed == (to == 0));
			for (int i = 0; i < 2; i++)
				step();
			/* only mode 2 falls back while the link is down */
			assert(hw_fixed == (to == 0) || to == 2);
			config(PHY_INTERFACE_MODE_SGMII);
			assert(!hw_fixed && !pending && !mac.pcs_1g_active);
		}
	}

	/* Explicit ethtool autoneg off / MLO_AN_FIXED stays fixed in auto mode. */
	memset(&mac, 0, sizeof(mac));
	mac.sgmii_pcs = &pcs;
	pcs_1g_autoneg = 2;
	config(PHY_INTERFACE_MODE_1000BASEX);
	assert(!hw_fixed && pending);
	config_an(PHY_INTERFACE_MODE_1000BASEX, MLO_AN_INBAND, false);
	assert(hw_fixed && pending);
	link = true;
	for (int i = 0; i < 15; i++)
		step();
	assert(hw_fixed);	/* 10+ quiet ticks must NOT re-enable Clause-37 AN */
	link = false;
	for (int i = 0; i < 10; i++)
		step();
	assert(hw_fixed);	/* link drop must NOT re-enable Clause-37 AN */
	config_an(PHY_INTERFACE_MODE_1000BASEX, MLO_AN_INBAND, true);
	assert(!hw_fixed && pending);
	return 0;
}
"""


def block(signature, end):
    for node in ast.walk(ast.parse(FIXUP.read_text())):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and signature in node.value:
            start = node.value.index(signature)
            return node.value[start:node.value.index(end, start) + 3]
    raise AssertionError(f"{signature!r} not found in F_346.py")


def test_runtime_mode_changes(tmp_path):
    source = tmp_path / "step.c"
    source.write_text(HARNESS.replace("@STEP@", block(STEP, "\n}\n"))
                      .replace("@CONFIG@", block(CONFIG, "\n}\n")[:-2]))
    binary = tmp_path / "step"
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(source),
                    "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True, timeout=30)
