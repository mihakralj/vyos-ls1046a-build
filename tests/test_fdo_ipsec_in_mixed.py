"""Host test: a CPU labels decrypted packets of a mixed IPv4/IPv6 SA with the right EtherType."""

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
XFRM = Path(__file__).resolve().parents[1] / "kernel/fdo/oot-modules/fdo/fdo_xfrm.c"


def test_mixed_inbound_sas_are_steered_by_default():
    src = XFRM.read_text()
    assert "static bool fdo_ipsec_in_mixed = true;" in src
    assert "module_param_named(ipsec_in_mixed, fdo_ipsec_in_mixed, bool, 0444);" in src
    assert "if (x->if_id || (mixed && !fdo_ipsec_in_mixed))" in src


def test_the_label_is_fixed_before_the_stack_reads_it():
    src = XFRM.read_text()
    body = re.search(r"(?m)^static enum qman_cb_dqrr_result fdo_xfrm_in_to_cp\([\s\S]*?\n\}\n", src).group()
    assert body.index("if (!sa->inner_family && fdo_xfrm_in_fix_proto(skb->data))") < body.index("eth_type_trans(")


def test_ethertype_follows_the_ip_version(tmp_path):
    helper = re.search(r"(?m)^static bool fdo_xfrm_in_fix_proto\([\s\S]*?\n\}\n", XFRM.read_text()).group()
    (tmp_path / "t.c").write_text("""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16;
#define ETH_ALEN 6
#define ETH_HLEN 14
#define ETH_P_IP 0x0800
#define ETH_P_IPV6 0x86DD
static u16 get_unaligned_be16(const void *p) { const u8 *b = p; return b[0] << 8 | b[1]; }
static void put_unaligned_be16(u16 v, void *p) { u8 *b = p; b[0] = v >> 8; b[1] = v; }
""" + helper + """
static void check(u16 label, u8 first, u16 want, bool changed)
{
	u8 f[40], ref[40];

	memset(f, 0xa5, sizeof(f));
	put_unaligned_be16(label, f + 12);
	f[14] = first;
	memcpy(ref, f, sizeof(f));
	put_unaligned_be16(want, ref + 12);
	assert(fdo_xfrm_in_fix_proto(f) == changed);
	assert(!memcmp(f, ref, sizeof(f)));	/* and nothing else */
}
int main(void)
{
	check(0x0800, 0x45, 0x0800, false);
	check(0x86dd, 0x60, 0x86dd, false);
	check(0x0800, 0x60, 0x86dd, true);
	check(0x86dd, 0x4f, 0x0800, true);
	check(0x0800, 0x00, 0x0800, false);	/* no IP packet */
	check(0x86dd, 0xf5, 0x86dd, false);
	return 0;
}
""")
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", str(tmp_path / "t.c"), "-o", str(tmp_path / "t")],
                   check=True)
    subprocess.run([str(tmp_path / "t")], check=True, timeout=15)
