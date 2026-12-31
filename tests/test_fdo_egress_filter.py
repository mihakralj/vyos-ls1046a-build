"""Host test: fdo_tc_qdisc_is_soft() must see software filters on a clsact egress hook."""

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c"

STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
typedef unsigned int u32;
#define CONFIG_NET_XGRESS 1
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define rcu_dereference_rtnl(p) (p)
#define rcu_dereference(p) (p)
#define rtnl_dereference(p) (p)
#define rcu_access_pointer(p) (p)
#define rcu_read_lock() do { } while (0)
#define rcu_read_unlock() do { } while (0)
#define ASSERT_RTNL() do { } while (0)
#define TC_H_MIN_EGRESS 0xFFF3U
#define TCQ_F_BUILTIN 1
#define TCQ_F_MQROOT 2
#define TCQ_F_OFFLOADED 4
struct tcf_proto; struct tcf_walker;
struct tcf_walker { int stop; int (*fn)(struct tcf_proto *, void *, struct tcf_walker *); };
struct tcf_proto_ops { const char *kind; void (*walk)(struct tcf_proto *, struct tcf_walker *, bool); };
struct tcf_proto { struct tcf_proto_ops *ops; struct tcf_proto *next; void *fh; };
struct tcf_chain { struct tcf_proto *protos; struct tcf_chain *next; };
struct tcf_block { struct tcf_chain *chains; };
struct mini_Qdisc { struct tcf_block *block; };
struct bpf_mprog_entry { int total; };
struct tcx_entry { struct bpf_mprog_entry e; struct mini_Qdisc *miniq; };
struct Qdisc;
struct netlink_ext_ack;
struct Qdisc_class_ops {
	unsigned long (*find)(struct Qdisc *, u32);
	struct tcf_block *(*tcf_block)(struct Qdisc *, unsigned long, struct netlink_ext_ack *);
};
struct Qdisc_ops { const char *id; const struct Qdisc_class_ops *cl_ops; };
struct Qdisc { void *enqueue; unsigned int flags; u32 handle; const struct Qdisc_ops *ops; struct tcf_block *egress; };
struct netdev_queue { struct Qdisc *qdisc_sleeping; };
struct net_device {
	struct bpf_mprog_entry *tcx_egress; struct Qdisc *qdisc;
	struct netdev_queue *ingress_queue, tx[1]; unsigned int num_tx_queues;
};
static struct netdev_queue *dev_ingress_queue(struct net_device *d) { return d->ingress_queue; }
static struct netdev_queue *netdev_get_tx_queue(struct net_device *d, unsigned int i) { return &d->tx[i]; }
static int bpf_mprog_total(struct bpf_mprog_entry *e) { return e->total; }
static struct tcx_entry *tcx_entry(struct bpf_mprog_entry *e) { return container_of(e, struct tcx_entry, e); }
static struct tcf_chain *tcf_get_next_chain(struct tcf_block *b, struct tcf_chain *c) { return c ? c->next : b->chains; }
static struct tcf_proto *tcf_get_next_proto(struct tcf_chain *c, struct tcf_proto *p) { return p ? p->next : c->protos; }
static void *hw_filter;
static bool dpaa_ceetm_dscp_cookie_offloaded(struct net_device *d, unsigned long c) { (void)d; return (void *)c == hw_filter; }
static bool dpaa_ceetm_is_active(struct net_device *d) { (void)d; return false; }
static bool dpaa_ceetm_red_soft_pending(struct net_device *d) { (void)d; return false; }
static bool dpaa_ceetm_red_qdisc_offloaded(struct net_device *d, u32 h) { (void)d; (void)h; return false; }
"""

MAIN = r"""
static unsigned long find(struct Qdisc *q, u32 id) { (void)q; return id == TC_H_MIN_EGRESS ? id : 0; }
static struct tcf_block *block(struct Qdisc *q, unsigned long cl, struct netlink_ext_ack *x)
{ (void)x; return cl == TC_H_MIN_EGRESS ? q->egress : NULL; }
static void walk(struct tcf_proto *tp, struct tcf_walker *w, bool held) { (void)held; w->fn(tp, tp->fh, w); }

int main(void)
{
	static const struct Qdisc_class_ops cops = { find, block };
	static const struct Qdisc_ops clsact = { "clsact", &cops }, mq = { "mq", NULL };
	struct tcf_proto_ops flower = { "flower", walk }, matchall = { "matchall", walk };
	int a, b;
	struct tcf_proto sw = { &flower, NULL, &a }, hw = { &flower, NULL, &b };
	struct tcf_chain chain = { NULL, NULL };
	struct tcf_block blk = { &chain };
	struct mini_Qdisc mini = { NULL };	/* what sch_ingress.c leaves on egress */
	struct Qdisc cls = { .ops = &clsact, .egress = &blk };
	struct Qdisc root = { .enqueue = &a, .flags = TCQ_F_MQROOT, .ops = &mq };
	struct Qdisc leaf = { .enqueue = &a, .ops = &mq };
	struct netdev_queue iq = { &cls };
	struct tcx_entry tcx = { { 0 }, NULL };
	struct net_device dev = { NULL, &root, NULL, { { &leaf } }, 1 };

	hw_filter = &b;
	assert(!fdo_tc_qdisc_is_soft(&dev));		/* no clsact */
	dev.tcx_egress = &tcx.e;
	dev.ingress_queue = &iq;
	assert(!fdo_tc_qdisc_is_soft(&dev));		/* clsact without egress filters */
	tcx.miniq = &mini;
	chain.protos = &sw;
	assert(fdo_tc_qdisc_is_soft(&dev));		/* software flower */
	sw.ops = &matchall;
	assert(fdo_tc_qdisc_is_soft(&dev));		/* any other classifier */
	sw.ops = &flower;
	chain.protos = &hw;
	assert(!fdo_tc_qdisc_is_soft(&dev));		/* offloaded DSCP filter */
	hw.next = &sw;
	assert(fdo_tc_qdisc_is_soft(&dev));		/* one of two in software */
	cls.egress = NULL;
	assert(fdo_tc_qdisc_is_soft(&dev));		/* a filter nobody can judge */
	tcx.miniq = NULL;
	tcx.e.total = 1;
	assert(fdo_tc_qdisc_is_soft(&dev));		/* tcx BPF program */
	return 0;
}
"""


def _function(src, name):
    m = re.search(rf"(?m)^static [^\n;]*\b{name}\([^;]*?\)\n\{{\n[\s\S]*?\n\}}\n", src)
    return m.group(0) if m else ""


def test_software_egress_filters_are_detected(tmp_path):
    src = SOURCE.read_text()
    ctx = re.search(r"struct fdo_tc_egress_walk_ctx \{[\s\S]*?\n\};\n", src).group(0)
    body = ctx + "".join(_function(src, n) for n in (
        "fdo_tc_egress_walk_fn", "fdo_tc_clsact_egress_block", "fdo_tc_qdisc_is_soft"))
    (tmp_path / "t.c").write_text(STUBS + body + MAIN)
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                    "-Wno-unused-function", "-fsanitize=address,undefined",
                    str(tmp_path / "t.c"), "-o", str(tmp_path / "t")], check=True)
    subprocess.run([str(tmp_path / "t")], check=True, timeout=15)
