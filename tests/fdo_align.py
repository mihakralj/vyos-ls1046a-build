"""fdo.ko adaptive RX alignment policy (fdo_align.c): edit classes and the margin decision.

Extracts fdo_align_class() and fdo_align_decide() with the constants they use and runs
them under ASan/UBSan: +-4 B edits (POP xor PUSH, also with PPPoE) are class B and
length-neutral ones class A; a port switches only on a strict 2x majority in two windows above the
load floor (idle windows in between neither count nor reset), and switches back the same way.
"""
import re
from pathlib import Path

import pytest

from _c_coverage import run_harness, source_fragment

pytestmark = pytest.mark.host
FDO = Path(__file__).resolve().parents[1] / "kernel/fdo/oot-modules/fdo"

HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint64_t u64;
#define BIT(n) (1u << (n))
@DEFS@
@FUNCS@
static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)
#define G 1000000000ULL
int main(void)
{
	u8 s = 0;
	u16 m;

	CHECK(fdo_align_class(0) == 0);
	CHECK(fdo_align_class(FDO_VLANF_POP) == 1);
	CHECK(fdo_align_class(FDO_VLANF_PUSH) == 1);
	CHECK(fdo_align_class(FDO_VLANF_PUSH | FDO_VLANF_PUSH2) == 0);
	CHECK(fdo_align_class(FDO_VLANF_POP | FDO_VLANF_PUSH | FDO_VLANF_PUSH2) == 1);
	CHECK(fdo_align_class(FDO_VLANF_POP | FDO_VLANF_PUSH) == 0);
	CHECK(fdo_align_class(FDO_VLANF_PPPOE_STRIP) == 0);
	CHECK(fdo_align_class(FDO_VLANF_PPPOE_INSERT) == 0);
	CHECK(fdo_align_class(FDO_VLANF_POP | FDO_VLANF_PPPOE_STRIP) == 1);
	CHECK(fdo_align_class(FDO_VLANF_PUSH | FDO_VLANF_PPPOE_INSERT) == 1);
	CHECK(fdo_align_class(FDO_VLANF_POP | FDO_VLANF_PUSH | FDO_VLANF_PPPOE_STRIP) == 0);

	/* below the load floor nothing moves and the streak is kept */
	CHECK(fdo_align_decide(0, FDO_ALIGN_MIN_BYTES - 1, 256, &s) == 256 && s == 0);
	s = 1;
	CHECK(fdo_align_decide(0, FDO_ALIGN_MIN_BYTES - 1, 256, &s) == 256 && s == 1);
	/* so an idle window between two POP/PUSH windows still switches */
	s = 0;
	CHECK(fdo_align_decide(0, 3 * G, 256, &s) == 256 && s == 1);
	CHECK(fdo_align_decide(0, 0, 256, &s) == 256 && s == 1);
	CHECK(fdo_align_decide(0, 3 * G, 256, &s) == 260 && s == 0);
	/* POP/PUSH-dominated: switch to 260 on the second consecutive window */
	CHECK(fdo_align_decide(G / 10, 3 * G, 256, &s) == 256 && s == 1);
	CHECK(fdo_align_decide(G / 10, 3 * G, 256, &s) == 260 && s == 0);
	/* an interrupted streak starts over */
	s = 0;
	CHECK(fdo_align_decide(0, 3 * G, 256, &s) == 256 && s == 1);
	CHECK(fdo_align_decide(2 * G, 2 * G, 256, &s) == 256 && s == 0);
	CHECK(fdo_align_decide(0, 3 * G, 256, &s) == 256 && s == 1);
	/* a strict 2x majority is needed */
	s = 0;
	CHECK(fdo_align_decide(G, 2 * G, 256, &s) == 256 && s == 0);
	/* and back to 256 when length-neutral traffic dominates */
	s = 0;
	m = fdo_align_decide(3 * G, G, 260, &s);
	CHECK(m == 260 && s == 1);
	CHECK(fdo_align_decide(3 * G, G, 260, &s) == 256);
	/* idle port keeps its margin */
	s = 0;
	CHECK(fdo_align_decide(0, 0, 260, &s) == 260 && s == 0);
	/* a window above the floor that agrees with the margin resets a streak */
	s = 1;
	CHECK(fdo_align_decide(3 * G, 0, 256, &s) == 256 && s == 0);

	/* the MTU gate: 260 only while every frame fits one RX buffer */
	CHECK(fdo_align_gate(260, 1500) == 260);
	CHECK(fdo_align_gate(260, FDO_ALIGN_B_MAX_MTU) == 260);
	CHECK(fdo_align_gate(260, FDO_ALIGN_B_MAX_MTU + 1) == 256);
	CHECK(fdo_align_gate(260, 9000) == 256);
	CHECK(fdo_align_gate(256, 9000) == 256);
	CHECK(fdo_align_gate(256, 1500) == 256);
	return fails != 0;
}
"""


def extract(path, src, head):
    i = src.find(head)
    assert i >= 0, head
    return source_fragment(path, src, i, src.index("\n}\n", i) + 3)


def test_align_policy(tmp_path):
    hdr = (FDO / "include/fdo_internal.h").read_text()
    path = FDO / "fdo_align.c"
    src = path.read_text()
    defs = []
    for name in ("FDO_VLANF_POP", "FDO_VLANF_PUSH", "FDO_VLANF_PUSH2",
                 "FDO_VLANF_PPPOE_STRIP", "FDO_VLANF_PPPOE_INSERT",
                 "FDO_ALIGN_MARGIN_A", "FDO_ALIGN_MARGIN_B"):
        defs.append(re.search(rf"^#define\s+{name}\s+\S+", hdr, re.M).group(0))
    for name in ("FDO_ALIGN_MIN_BYTES", "FDO_ALIGN_RATIO", "FDO_ALIGN_STREAK", "FDO_ALIGN_B_MAX_MTU"):
        defs.append(re.search(rf"^#define\s+{name}\s+[^\n/]+", src, re.M).group(0))
    funcs = extract(path, src, "static unsigned int fdo_align_class(u8 vlan_edit_flags)\n{\n") + \
        extract(path, src, "static u16 fdo_align_decide(u64 a, u64 b, u16 cur, u8 *streak)\n{\n") + \
        extract(path, src, "static u16 fdo_align_gate(u16 want, unsigned int mtu)\n{\n")
    c = tmp_path / "align.c"
    c.write_text(HARNESS.replace("@DEFS@", "\n".join(defs)).replace(
        "@FUNCS@", funcs + '#line 1 "align_harness.c"\n'))
    run_harness(c, tmp_path / "align", path)
