"""Host check: one HW-fragmenting non-TCP IPv6 flow per egress address pair.

The 210 microcode reuses IPv6 fragment IDs across concurrent flows, so ask_flow.c admits at most one such flow per
(egress src, egress dst). This compiles the reservation helpers out of ask_flow.c and checks the admission rules.
"""

from pathlib import Path
import subprocess

import pytest


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "kernel/ask/oot-modules/ask/ask_flow.c"

HARNESS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
typedef struct { int counter; } atomic_t;
#define ATOMIC_INIT(i) { (i) }
#define __read_mostly
static int atomic_cmpxchg(atomic_t *v, int o, int n) { int c = v->counter; if (c == o) v->counter = n; return c; }
static void atomic_set(atomic_t *v, int i) { v->counter = i; }
static u32 jhash2(const u32 *k, u32 n, u32 seed)
{ u32 h = seed; while (n--) { h ^= *k++; h *= 0x85ebca6bu; h ^= h >> 13; } return h; }
#define get_random_once(p, n) do { *(p) = 0x1234; } while (0)
#define IPPROTO_TCP 6
#define IPPROTO_UDP 17
#define ASK_FLOW_L3_IPV4 0
#define ASK_FLOW_L3_IPV6 1
#define ASK_NATF_SNAT 1u
#define ASK_NATF_DNAT 2u
struct ask_flow_key { u8 l3_proto, l4_proto; u8 src_ip[16], dst_ip[16]; u8 nat_flags; u8 nat_src_ip[16], nat_dst_ip[16];
                      u16 egress_mtu; };
#include "body.h"

static struct ask_flow_key k(u8 l3, u8 l4, u8 s, u8 d, u16 mtu)
{
	struct ask_flow_key x = { .l3_proto = l3, .l4_proto = l4, .egress_mtu = mtu };
	x.src_ip[15] = s; x.dst_ip[15] = d;
	return x;
}

int main(void)
{
	struct ask_flow_key a = k(1, IPPROTO_UDP, 1, 2, 1492), b = a, rev = k(1, IPPROTO_UDP, 2, 1, 1492);
	struct ask_flow_key other = k(1, IPPROTO_UDP, 1, 3, 1492);
	u16 sa, sb;

	/* Exempt: IPv4, TCP, no MTU check. */
	assert(ask_v6frag_slot(&(struct ask_flow_key){ .l3_proto = 0, .l4_proto = IPPROTO_UDP, .egress_mtu = 1492 }) == 0);
	assert(ask_v6frag_slot(&(struct ask_flow_key){ .l3_proto = 1, .l4_proto = IPPROTO_TCP, .egress_mtu = 1492 }) == 0);
	assert(ask_v6frag_slot(&(struct ask_flow_key){ .l3_proto = 1, .l4_proto = IPPROTO_UDP }) == 0);
	assert(ask_v6frag_get(0) && ask_v6frag_get(0));

	/* Same pair, different ports: second refused until the first is released. */
	b.l4_proto = 50;	/* ESP or any other non-TCP protocol */
	sa = ask_v6frag_slot(&a); sb = ask_v6frag_slot(&b);
	assert(sa && sa == sb);
	assert(ask_v6frag_get(sa));
	assert(!ask_v6frag_get(sb));
	/* The reverse direction and another destination are different receiver pairs. */
	assert(ask_v6frag_slot(&rev) != sa && ask_v6frag_get(ask_v6frag_slot(&rev)));
	assert(ask_v6frag_slot(&other) != sa && ask_v6frag_get(ask_v6frag_slot(&other)));
	ask_v6frag_put(sa);
	assert(ask_v6frag_get(sb));
	ask_v6frag_put(sb);

	/* NAT: the receiver sees the rewritten addresses. */
	struct ask_flow_key n = k(1, IPPROTO_UDP, 9, 2, 1492);
	n.nat_flags = ASK_NATF_SNAT; n.nat_src_ip[15] = 1;
	assert(ask_v6frag_slot(&n) == sa);
	n = k(1, IPPROTO_UDP, 1, 9, 1492);
	n.nat_flags = ASK_NATF_DNAT; n.nat_dst_ip[15] = 2;
	assert(ask_v6frag_slot(&n) == sa);
	return 0;
}
"""


def test_v6frag_pair_admission(tmp_path):
    source = SOURCE.read_text()
    first = source.index("#define ASK_V6FRAG_SLOTS")
    last = source.index("/* end ask_v6frag */", first)
    (tmp_path / "body.h").write_text(source[first:last])
    (tmp_path / "h.c").write_text(HARNESS)
    binary = tmp_path / "h"
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-I", str(tmp_path), str(tmp_path / "h.c"),
                    "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True, timeout=30)
