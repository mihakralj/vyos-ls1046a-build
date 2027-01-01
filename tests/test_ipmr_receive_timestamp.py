"""Forwarded multicast must not carry its receive timestamp to the qdisc (fixes/188).

Runs the finish functions the patch leaves behind. KERNEL_TREE names a patched
tree; without it only the patch and its staging are checked.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "kernel/common/patches/fixes/188-ipmr-clear-receive-timestamp.patch"

HARNESS = r"""
#include <assert.h>
#define unlikely(x) (x)
#define IP_INC_STATS(net, f) ((void)(net))
#define IP6_INC_STATS(net, idev, f) ((void)(net))
#define IPCB(skb) (&(skb)->cb)
struct net; struct sock;
struct ip_options { int optlen; };
struct sk_buff { struct { struct ip_options opt; } cb; long long tstamp; int tstamp_type; };
static void ip_forward_options(struct sk_buff *skb) { (void)skb; }
/* include/linux/skbuff.h: a departure time (type != 0) is kept. */
static void skb_clear_tstamp(struct sk_buff *skb) { if (!skb->tstamp_type) skb->tstamp = 0; }
static long long sent;
static int dst_output(struct net *n, struct sock *s, struct sk_buff *skb)
{ (void)n; (void)s; sent = skb->tstamp; return 0; }
#include "body.h"
int main(void)
{
	struct sk_buff a = { .tstamp = 1798761600000000000LL }, b = a;
	ipmr_forward_finish(0, 0, &a); assert(!sent);
	sent = 1; ip6mr_forward2_finish(0, 0, &b); assert(!sent);
	return 0;
}
"""


def test_patch_is_staged():
    assert PATCH.read_text().count("\n+\tskb_clear_tstamp(skb);\n") == 2
    assert f'/{PATCH.name}"' in (ROOT / "bin/ci-setup-kernel.sh").read_text()


@pytest.mark.skipif(not os.environ.get("KERNEL_TREE"), reason="KERNEL_TREE not set")
def test_forwarded_multicast_leaves_without_receive_time(tmp_path):
    body = ""
    for path, name in (("net/ipv4/ipmr.c", "ipmr_forward_finish"), ("net/ipv6/ip6mr.c", "ip6mr_forward2_finish")):
        m = re.search(rf"^static inline int {name}\([^{{]*\)\n\{{.*?^\}}\n",
                      (Path(os.environ["KERNEL_TREE"]) / path).read_text(), re.MULTILINE | re.DOTALL)
        assert m, name
        body += m.group()
    (tmp_path / "body.h").write_text(body)
    (tmp_path / "t.c").write_text(HARNESS)
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", str(tmp_path / "t.c"), "-o", str(tmp_path / "t")], check=True)
    subprocess.run([str(tmp_path / "t")], check=True, timeout=30)
