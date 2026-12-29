"""F-346: writing pcs_1g_autoneg at run time takes effect, in both directions."""

import ast
from pathlib import Path
import subprocess

import pytest


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FIXUP = ROOT / "bin/kernel-fixups/F_346.py"
SIGNATURE = "static void memac_1g_pcs_auto_step(struct work_struct *work)\n{"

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
	bool pcs_1g_active, pcs_1g_forced, pcs_1g_fixed, pcs_1g_link, pcs_1g_heard;
	unsigned int pcs_1g_down_ticks, pcs_1g_quiet_ticks;
	u64 pcs_1g_rx_snap;
};
static int pcs_1g_autoneg = 2, programmed, scheduled;
static bool hw_fixed, link;
static bool lynx_pcs_read_c22_link(struct phylink_pcs *p) { (void)p; return link; }
static u64 memac_read_rfrm(void *r) { (void)r; return 0; }
static void lynx_pcs_set_1000basex_fixed(struct phylink_pcs *p, bool fixed)
{ (void)p; hw_fixed = fixed; programmed++; }
static void schedule_delayed_work(struct delayed_work *w, int d) { (void)w; (void)d; scheduled++; }
static struct phylink_pcs pcs;
static struct fman_mac mac = { .sgmii_pcs = &pcs, .pcs_1g_active = true };

%s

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
	return 0;
}
"""


def step_source():
    for node in ast.walk(ast.parse(FIXUP.read_text())):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and SIGNATURE in node.value:
            start = node.value.index(SIGNATURE)
            return node.value[start:node.value.index("\n}\n", start) + 3]
    raise AssertionError("memac_1g_pcs_auto_step() not found in F_346.py")


def test_runtime_mode_changes(tmp_path):
    source = tmp_path / "step.c"
    source.write_text(HARNESS.replace("%s", step_source()))
    binary = tmp_path / "step"
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(source),
                    "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True, timeout=30)
