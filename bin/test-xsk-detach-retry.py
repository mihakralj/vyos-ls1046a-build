#!/usr/bin/env python3
"""Check the AF_XDP detach retry ownership contract after F-275 is applied."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def fail(message):
    print(f"FAIL: {message}", file=sys.stderr)
    raise SystemExit(1)


if len(sys.argv) != 2:
    fail("usage: test-xsk-detach-retry.py <af_xdp_pool_main.c>")

header = Path("include/net/xsk_buff_pool.h").read_text()
core = Path("net/xdp/xsk_buff_pool.c").read_text()
xsk_source = Path("net/xdp/xsk.c").read_text()
dpaa = Path(sys.argv[1]).read_text()


def section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


if "struct delayed_work work;" not in header or "struct delayed_work retry;" not in header:
    fail("XSK pool lacks separate delayed release and retry work")
if "int xp_clear_dev(struct xsk_buff_pool *pool);" not in header:
    fail("xp_clear_dev does not expose retry status")
for init in ("INIT_DELAYED_WORK(&pool->work, xp_release_deferred);",
             "INIT_DELAYED_WORK(&pool->retry, xp_retry_deferred);"):
    if init not in core:
        fail(f"pool work is not initialized at allocation: {init}")
put = section(core, "bool xp_put_pool(", "\nstatic struct xsk_dma_map")
if "queue_delayed_work(system_freezable_wq, &pool->work, 0);" not in put or "retry" in put:
    fail("final pool release must queue the release work, never the retry")
rollback = section(core, "err_unreg_xsk:", "err_unreg_pool:")
if "if (xp_disable_drv_zc(pool) == -EAGAIN)" not in rollback or "return -EAGAIN;" not in rollback:
    fail("attach rollback does not keep the pool attached on a retryable detach")

# Failed bind: hand the still-attached pool over with the rings and a umem ref.
if xsk_source.count("F-275: defer failed-bind cleanup to pool worker") != 2:
    fail("failed-bind callers may destroy a pool while detach retry is pending")
pos = 0
for _ in range(2):
    pos = xsk_source.index("F-275: defer failed-bind cleanup to pool worker", pos) + 1
    branch = xsk_source[pos:xsk_source.index("} else {", pos)]
    order = [branch.find(x) for x in ("if (err == -EAGAIN && xs->pool->netdev)",
                                      "xs->fq_tmp = NULL;", "xs->cq_tmp = NULL;",
                                      "xdp_get_umem(xs->pool->umem);",
                                      "xp_put_pool(xs->pool);")]
    if min(order) < 0 or order != sorted(order):
        fail("failed-bind handoff does not transfer rings and a umem reference to the pool")

# Both xp_clear_dev() and xp_clear_dev_all() (NETDEV_UNREGISTER) detach
# through __xp_clear_dev(), so the retry must sit there.
clear = section(core, "static int __xp_clear_dev(struct xsk_buff_pool *pool)",
                "int xp_clear_dev(struct xsk_buff_pool *pool)")
order = [clear.find(x) for x in ("if (err == -EAGAIN)", "xsk_clear_pool_at_qid",
                                 "hlist_del(&pool->dev_node)", "dev_put(netdev)")]
if min(order) < 0 or order != sorted(order):
    fail("retryable detach can clear the XSK association, list entry or netdev reference")
if "queue_delayed_work(system_freezable_wq, &pool->retry, HZ);" not in clear:
    fail("retryable detach is not rescheduled on the retry work")
if "__xp_clear_dev(pool)" not in core[core.index("void xp_clear_dev_all("):]:
    fail("unregister path does not detach through __xp_clear_dev")
retry_fn = section(core, "static void xp_retry_deferred(struct work_struct *work)\n{", "\n}\n")
if any(x in retry_fn for x in ("xp_destroy", "xskq_destroy", "xdp_put_umem")):
    fail("retry work must never free pool state")
release = section(core, "static void xp_release_deferred(struct work_struct *work)\n{",
                  "\nvoid xp_get_pool")
order = [release.find("cancel_delayed_work_sync(&pool->retry);"),
         release.find("err = xp_clear_dev(pool);"),
         release.find("if (err == -EAGAIN)"),
         release.rfind("cancel_delayed_work_sync(&pool->retry);"),
         release.find("xskq_destroy(pool->fq)"),
         release.find("xp_destroy(pool)")]
if min(order) < 0 or order != sorted(order) or order[0] == order[3]:
    fail("release can free a pool with a retry pending or after a retryable detach")

detach_start = dpaa.index("static int af_xdp_pool_xsk_pool_detach")
detach_end = dpaa.index("\n}\n", detach_start)
detach = dpaa[detach_start:detach_end]
# The core pool worker retains the pool across -EAGAIN, so the driver keeps
# no pending-pool pointer; it must instead fail closed before freeing anything.
disable = detach.find("fman_port_disable(rxp)")
restore = detach.find("fman_port_set_rx_bpool(")
quiesce = detach.find("port->quiesced = true")
drain = detach.find("af_xdp_pool_drain_bman(port->bpool")
live_check = detach.find("if (live) {")
unpublish = detach.find("smp_store_release(&priv->xsk_port, NULL)")
dma_unmap = detach.find("xsk_pool_dma_unmap(port->pool")
free_bpool = detach.find("bman_free_pool(port->bpool)")
if min(disable, restore, quiesce, drain, live_check, unpublish, dma_unmap, free_bpool) < 0:
    fail("detach is missing a required quiesce or cleanup operation")
if not disable < restore < quiesce < drain < live_check < unpublish < dma_unmap < free_bpool:
    fail("detach releases or hides pool state before the port is quiet and drained")
if detach[:unpublish].count("return -EAGAIN;") < 4:
    fail("detach does not defer on port, BPID, drain or outstanding-buffer failure")
helper_start = dpaa.index("static int af_xdp_pool_drain_bman(")
helper = dpaa[helper_start:dpaa.index("\n}\n", helper_start)]
if "-ENOMEM" not in helper or "-ETIMEDOUT" in helper:
    fail("BMan drain must treat -ENOMEM as empty and other errors as retryable")

if not shutil.which("cc"):
    fail("host C compiler not found")


def extract(start, end):
    return section(core, start, end)


functions = "\n".join(
    (
        extract("static int xp_disable_drv_zc(", "\n#define NETDEV_XDP_ACT_ZC"),
        extract("static int __xp_clear_dev(", "\n/* Detach retry while"),
        extract("static void xp_retry_deferred(struct work_struct *work)\n{",
                "\nvoid xp_get_pool"),
        extract("bool xp_put_pool(", "\nstatic struct xsk_dma_map"),
    )
)

harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef uint16_t u16;
typedef int refcount_t;
struct xsk_buff_pool;
struct work_struct { int unused; };
struct delayed_work { struct work_struct work; bool pending; unsigned long delay; };
struct workqueue_struct { int unused; };
struct hlist_node { struct hlist_node *next, **pprev; };
struct hlist_head { struct hlist_node *first; };
struct xdp_umem { bool zc; };
struct netdev_bpf {
	int command;
	struct { struct xsk_buff_pool *pool; u16 queue_id; } xsk;
};
struct net_device;
struct net_device_ops {
	int (*ndo_bpf)(struct net_device *, struct netdev_bpf *);
};
struct net_device {
	struct net_device_ops *netdev_ops;
	unsigned int refs;
	struct hlist_head xsk_pools;
};
struct xsk_buff_pool {
	struct net_device *netdev;
	struct xdp_umem *umem;
	u16 queue_id;
	struct delayed_work work;
	struct delayed_work retry;
	struct hlist_node dev_node;
	refcount_t users;
	void *fq;
	void *cq;
};

#define XDP_SETUP_XSK_POOL 1
#define HZ 100
#define ASSERT_RTNL() do { } while (0)
#define container_of(ptr, type, member) \
	((type *)((char *)(ptr) - offsetof(type, member)))
#define to_delayed_work(w) container_of(w, struct delayed_work, work)
#define pr_warn_ratelimited(...) do { } while (0)
#define netdev_ops_assert_locked(dev) do { (void)(dev); } while (0)
#define hlist_entry_safe(ptr, type, member) \
	({ typeof(ptr) ____ptr = (ptr); \
	   ____ptr ? container_of(____ptr, type, member) : NULL; })
#define hlist_for_each_entry_safe(pos, n, head, member) \
	for (pos = hlist_entry_safe((head)->first, typeof(*pos), member); \
	     pos && ({ n = pos->member.next; 1; }); \
	     pos = hlist_entry_safe(n, typeof(*pos), member))

static struct workqueue_struct freezable_wq;
static struct workqueue_struct *system_freezable_wq = &freezable_wq;
static int driver_result;
static unsigned int association_clears, dev_puts, retry_cancels;
static unsigned int queue_destroys, umem_puts, pool_destroys;
static bool retry_pending_at_free;
static struct net_device_ops mock_ops;
static struct xsk_buff_pool *the_pool;

static int mock_ndo_bpf(struct net_device *dev, struct netdev_bpf *bpf)
{
	(void)dev;
	assert(bpf->command == XDP_SETUP_XSK_POOL && bpf->xsk.pool == NULL);
	return driver_result;
}
static void hlist_add_head(struct hlist_node *n, struct hlist_head *h)
{
	n->next = h->first;
	if (h->first)
		h->first->pprev = &n->next;
	h->first = n;
	n->pprev = &h->first;
}
static void hlist_del(struct hlist_node *n)
{
	*n->pprev = n->next;
	if (n->next)
		n->next->pprev = n->pprev;
	n->next = NULL;
	n->pprev = NULL;
}
static void netdev_lock_ops(struct net_device *dev) { (void)dev; }
static void netdev_unlock_ops(struct net_device *dev) { (void)dev; }
static void xsk_clear_pool_at_qid(struct net_device *dev, u16 qid)
{
	(void)dev; (void)qid; association_clears++;
}
static void dev_put(struct net_device *dev) { dev->refs--; dev_puts++; }
static bool queue_delayed_work(struct workqueue_struct *wq,
			       struct delayed_work *dw, unsigned long delay)
{
	assert(wq == system_freezable_wq);
	if (dw->pending)
		return false;
	dw->pending = true;
	dw->delay = delay;
	return true;
}
static bool cancel_delayed_work_sync(struct delayed_work *dw)
{
	bool was = dw->pending;
	dw->pending = false;
	retry_cancels++;
	return was;
}
static void rtnl_lock(void) { }
static void rtnl_unlock(void) { }
static void xskq_destroy(void *queue) { (void)queue; queue_destroys++; }
static void xdp_put_umem(struct xdp_umem *umem, bool defer)
{
	(void)umem; (void)defer; umem_puts++;
}
static void xp_destroy(struct xsk_buff_pool *pool)
{
	retry_pending_at_free = pool->retry.pending;
	pool_destroys++;
}
static bool refcount_dec_and_test(refcount_t *users) { return --*users == 0; }

__FUNCTIONS__

static void reset(struct xsk_buff_pool *pool, struct net_device *dev,
		  struct xdp_umem *umem)
{
	*dev = (struct net_device){ .netdev_ops = &mock_ops, .refs = 1 };
	*umem = (struct xdp_umem){ .zc = true };
	*pool = (struct xsk_buff_pool){
		.netdev = dev, .umem = umem, .queue_id = 2, .users = 1,
		.fq = (void *)1, .cq = (void *)2,
	};
	hlist_add_head(&pool->dev_node, &dev->xsk_pools);
	mock_ops.ndo_bpf = mock_ndo_bpf;
	the_pool = pool;
	driver_result = 0;
	association_clears = dev_puts = retry_cancels = 0;
	queue_destroys = umem_puts = pool_destroys = 0;
	retry_pending_at_free = false;
}

static void run_release(struct xsk_buff_pool *pool)
{
	assert(pool->work.pending);
	pool->work.pending = false;
	xp_release_deferred(&pool->work.work);
}

static void run_retry(struct xsk_buff_pool *pool)
{
	assert(pool->retry.pending);
	pool->retry.pending = false;
	xp_retry_deferred(&pool->retry.work);
}

int main(void)
{
	struct xsk_buff_pool pool;
	struct net_device dev;
	struct xdp_umem umem;

	/* Socket detach: -EAGAIN keeps everything and queues the retry. */
	reset(&pool, &dev, &umem);
	driver_result = -EAGAIN;
	assert(xp_clear_dev(&pool) == -EAGAIN);
	assert(pool.netdev == &dev && dev.refs == 1 && dev.xsk_pools.first);
	assert(!association_clears && !dev_puts);
	assert(pool.retry.pending && pool.retry.delay == HZ && !pool.work.pending);
	driver_result = 0;
	run_retry(&pool);
	assert(!pool.netdev && dev.refs == 0 && !dev.xsk_pools.first);
	assert(association_clears == 1 && dev_puts == 1 && !pool_destroys);

	/* NETDEV_UNREGISTER: a retrying pool stays listed and keeps its ref. */
	reset(&pool, &dev, &umem);
	driver_result = -EAGAIN;
	xp_clear_dev_all(&dev);
	assert(pool.netdev == &dev && dev.refs == 1);
	assert(dev.xsk_pools.first == &pool.dev_node && pool.retry.pending);
	driver_result = 0;
	xp_clear_dev_all(&dev);
	assert(!pool.netdev && dev.refs == 0 && !dev.xsk_pools.first);

	/* Final put queues the release, never the retry. */
	reset(&pool, &dev, &umem);
	assert(xp_put_pool(&pool));
	assert(pool.work.pending && pool.work.delay == 0 && !pool.retry.pending);

	/* Release with -EAGAIN requeues itself and frees nothing. */
	driver_result = -EAGAIN;
	run_release(&pool);
	assert(pool.netdev == &dev && dev.refs == 1);
	assert(!queue_destroys && !umem_puts && !pool_destroys);
	assert(pool.work.pending && pool.work.delay == HZ);
	driver_result = 0;
	run_release(&pool);
	assert(!pool.netdev && dev.refs == 0);
	assert(queue_destroys == 2 && umem_puts == 1 && pool_destroys == 1);
	assert(!retry_pending_at_free);

	/* A retry queued while sockets held the pool (unregister) is cancelled
	 * before the release frees the pool. */
	reset(&pool, &dev, &umem);
	driver_result = -EAGAIN;
	xp_clear_dev_all(&dev);
	assert(pool.retry.pending);
	driver_result = 0;
	assert(xp_put_pool(&pool));
	run_release(&pool);
	assert(pool_destroys == 1 && !retry_pending_at_free && retry_cancels >= 2);

	return 0;
}
"""

with tempfile.TemporaryDirectory(prefix="xsk-detach-test-") as tmp:
    c_file = Path(tmp) / "test.c"
    binary = Path(tmp) / "test"
    c_file.write_text(harness.replace("__FUNCTIONS__", functions))
    result = subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(c_file), "-o", str(binary)],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        fail(f"host harness compile failed:\n{result.stderr}")
    result = subprocess.run([str(binary)], capture_output=True, text=True)
    if result.returncode:
        fail(f"host retry/release case failed:\n{result.stderr}")

print("PASS: XSK association, UMEM/DMA lifetime, rings and netdev reference are retained on -EAGAIN")
