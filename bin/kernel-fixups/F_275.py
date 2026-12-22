"""F-275: retry transient XSK detach failures without releasing pool state.

The DPAA flavor returns -EAGAIN when its RX port cannot yet be disabled. XSK
core must retain the pool/netdev association and retry later; otherwise the
UMEM and its DMA mapping can be released while FMan may still access them.

Linux 6.18.67 tracks assigned pools on netdev->xsk_pools, clears them all at
NETDEV_UNREGISTER (xp_clear_dev_all) and releases them on system_freezable_wq.
The retry lives in __xp_clear_dev(), which both paths share: a pool whose
detach returns -EAGAIN stays on the list with its netdev reference, so an
unregistering device waits for the retry instead of freeing UMEM under FMan.

Two work items keep the free safe:
- pool->retry re-runs the detach while sockets still hold the pool; it never
  frees anything.
- pool->work is the release, queued only by the final xp_put_pool(). It
  cancels the retry synchronously before detaching and again before freeing,
  and requeues itself while the detach keeps returning -EAGAIN.

A failed bind whose detach is retrying (-EAGAIN with pool->netdev still set)
hands the pool to the release worker together with the FQ/CQ and a UMEM
reference, so the socket no longer frees rings or drops a reference that the
still-attached pool uses.
"""

import sys

HEADER = "include/net/xsk_buff_pool.h"
SOURCE = "net/xdp/xsk_buff_pool.c"
XSK_SOURCE = "net/xdp/xsk.c"

HEADER_MARKER = "F-275: retry XSK detach while driver quiesces"
SOURCE_MARKER = "F-275: retain the XSK pool while detach is retryable"
XSK_MARKER = "F-275: defer failed-bind cleanup to pool worker"
RETRY = "queue_delayed_work(system_freezable_wq, &pool->retry, HZ);"


def fail(message):
    print(f"### F-275: FATAL: {message}")
    sys.exit(1)


def replace_once(contents, old, new, path):
    count = contents.count(old)
    if count != 1:
        fail(f"anchor in {path} found {count} times (expected 1): {old[:80]!r}")
    return contents.replace(old, new, 1)


def read(path):
    try:
        with open(path) as stream:
            return stream.read()
    except FileNotFoundError:
        fail(f"{path} not found")


header = read(HEADER)
source = read(SOURCE)
xsk_source = read(XSK_SOURCE)

applied = [HEADER_MARKER in header, SOURCE_MARKER in source, XSK_MARKER in xsk_source]
if all(applied):
    print("### F-275: already applied")
    sys.exit(0)
if any(applied):
    fail("partial application detected")

header = replace_once(
    header,
    "#include <linux/bpf.h>\n",
    "#include <linux/bpf.h>\n#include <linux/workqueue.h>\n",
    HEADER,
)
header = replace_once(
    header,
    "\tstruct work_struct work;\n",
    "\t/* F-275: release (final put only) and detach retry (never frees). */\n"
    "\tstruct delayed_work work;\n"
    "\tstruct delayed_work retry;\n",
    HEADER,
)
header = replace_once(
    header,
    "void xp_clear_dev(struct xsk_buff_pool *pool);\n",
    f"/* {HEADER_MARKER}: -EAGAIN keeps the pool attached and requests a retry. */\n"
    "int xp_clear_dev(struct xsk_buff_pool *pool);\n",
    HEADER,
)

source = replace_once(
    source,
    "#include <linux/netdevice.h>\n",
    "#include <linux/jiffies.h>\n#include <linux/netdevice.h>\n",
    SOURCE,
)
source = replace_once(
    source,
    "struct xsk_buff_pool *xp_create_and_assign_umem(struct xdp_sock *xs,\n",
    "static void xp_release_deferred(struct work_struct *work);\n"
    "static void xp_retry_deferred(struct work_struct *work);\n\n"
    "struct xsk_buff_pool *xp_create_and_assign_umem(struct xdp_sock *xs,\n",
    SOURCE,
)
source = replace_once(
    source,
    "\trefcount_set(&pool->users, 1);\n",
    "\trefcount_set(&pool->users, 1);\n"
    "\tINIT_DELAYED_WORK(&pool->work, xp_release_deferred);\n"
    "\tINIT_DELAYED_WORK(&pool->retry, xp_retry_deferred);\n",
    SOURCE,
)
disable_prefix = "static void xp_disable_drv_zc(struct xsk_buff_pool *pool)\n{\n"
bpf_declarations = ("\tstruct netdev_bpf bpf;\n", "\tstruct netdev_bpf bpf = {};\n")
declaration_counts = [source.count(disable_prefix + decl) for decl in bpf_declarations]
if sum(declaration_counts) != 1:
    fail(f"expected exactly one xp_disable_drv_zc declaration, found {sum(declaration_counts)}")
bpf_decl = bpf_declarations[declaration_counts.index(1)]

source = replace_once(
    source,
    f"{disable_prefix}{bpf_decl}"
    "\tint err;\n\n"
    "\tASSERT_RTNL();\n\n"
    "\tif (pool->umem->zc) {\n"
    "\t\tbpf.command = XDP_SETUP_XSK_POOL;\n"
    "\t\tbpf.xsk.pool = NULL;\n"
    "\t\tbpf.xsk.queue_id = pool->queue_id;\n\n"
    "\t\terr = pool->netdev->netdev_ops->ndo_bpf(pool->netdev, &bpf);\n\n"
    "\t\tif (err)\n"
    "\t\t\tWARN(1, \"Failed to disable zero-copy!\\n\");\n"
    "\t}\n"
    "}\n",
    f"/* {SOURCE_MARKER}: only -EAGAIN is retried; other driver errors keep "
    "the legacy cleanup behavior. */\n"
    "static int xp_disable_drv_zc(struct xsk_buff_pool *pool)\n"
    "{\n"
    f"{bpf_decl}"
    "\tint err;\n\n"
    "\tASSERT_RTNL();\n\n"
    "\tif (!pool->umem->zc)\n"
    "\t\treturn 0;\n\n"
    "\tbpf.command = XDP_SETUP_XSK_POOL;\n"
    "\tbpf.xsk.pool = NULL;\n"
    "\tbpf.xsk.queue_id = pool->queue_id;\n\n"
    "\terr = pool->netdev->netdev_ops->ndo_bpf(pool->netdev, &bpf);\n"
    "\tif (err)\n"
    "\t\tpr_warn_ratelimited(\"Failed to disable zero-copy: %d\\n\", err);\n\n"
    "\treturn err;\n"
    "}\n",
    SOURCE,
)
# Failed bind: keep the pool on the netdev list with its reference. xsk_bind()
# sees -EAGAIN with pool->netdev set and hands the pool to the release worker.
source = replace_once(
    source,
    "err_unreg_xsk:\n"
    "\txp_disable_drv_zc(pool);\n"
    "err_unreg_pool:\n",
    "err_unreg_xsk:\n"
    "\tif (xp_disable_drv_zc(pool) == -EAGAIN)\n"
    "\t\treturn -EAGAIN;\n"
    "err_unreg_pool:\n",
    SOURCE,
)
source = replace_once(
    source,
    "static void __xp_clear_dev(struct xsk_buff_pool *pool)\n"
    "{\n"
    "\tstruct net_device *netdev = pool->netdev;\n\n"
    "\tnetdev_ops_assert_locked(netdev);\n"
    "\txp_disable_drv_zc(pool);\n"
    "\txsk_clear_pool_at_qid(netdev, pool->queue_id);\n",
    "static int __xp_clear_dev(struct xsk_buff_pool *pool)\n"
    "{\n"
    "\tstruct net_device *netdev = pool->netdev;\n"
    "\tint err;\n\n"
    "\tnetdev_ops_assert_locked(netdev);\n"
    "\terr = xp_disable_drv_zc(pool);\n"
    "\tif (err == -EAGAIN) {\n"
    "\t\t/* Stay on netdev->xsk_pools holding the netdev reference. */\n"
    f"\t\t{RETRY}\n"
    "\t\treturn err;\n"
    "\t}\n"
    "\txsk_clear_pool_at_qid(netdev, pool->queue_id);\n",
    SOURCE,
)
source = replace_once(
    source,
    "\thlist_del(&pool->dev_node);\n"
    "\tpool->netdev = NULL;\n"
    "\tdev_put(netdev);\n"
    "}\n\n"
    "void xp_clear_dev(struct xsk_buff_pool *pool)\n"
    "{\n"
    "\tstruct net_device *netdev = pool->netdev;\n\n"
    "\tif (!netdev)\n"
    "\t\treturn;\n\n"
    "\tnetdev_lock_ops(netdev);\n"
    "\t__xp_clear_dev(pool);\n"
    "\tnetdev_unlock_ops(netdev);\n"
    "}\n",
    "\thlist_del(&pool->dev_node);\n"
    "\tpool->netdev = NULL;\n"
    "\tdev_put(netdev);\n"
    "\treturn 0;\n"
    "}\n\n"
    "int xp_clear_dev(struct xsk_buff_pool *pool)\n"
    "{\n"
    "\tstruct net_device *netdev = pool->netdev;\n"
    "\tint err;\n\n"
    "\tif (!netdev)\n"
    "\t\treturn 0;\n\n"
    "\tnetdev_lock_ops(netdev);\n"
    "\terr = __xp_clear_dev(pool);\n"
    "\tnetdev_unlock_ops(netdev);\n"
    "\treturn err;\n"
    "}\n",
    SOURCE,
)
source = replace_once(
    source,
    "static void xp_release_deferred(struct work_struct *work)\n"
    "{\n"
    "\tstruct xsk_buff_pool *pool = container_of(work, struct xsk_buff_pool,\n"
    "\t\t\t\t\t\t  work);\n\n"
    "\trtnl_lock();\n"
    "\txp_clear_dev(pool);\n"
    "\trtnl_unlock();\n\n"
    "\tif (pool->fq) {\n",
    "/* Detach retry while sockets still hold the pool. Never frees: the release\n"
    " * worker cancels it synchronously before touching or freeing the pool. */\n"
    "static void xp_retry_deferred(struct work_struct *work)\n"
    "{\n"
    "\tstruct xsk_buff_pool *pool = container_of(to_delayed_work(work),\n"
    "\t\t\t\t\t\t\t  struct xsk_buff_pool, retry);\n\n"
    "\trtnl_lock();\n"
    "\txp_clear_dev(pool);\n"
    "\trtnl_unlock();\n"
    "}\n\n"
    "/* Queued only by the final xp_put_pool(), so nothing else frees the pool. */\n"
    "static void xp_release_deferred(struct work_struct *work)\n"
    "{\n"
    "\tstruct xsk_buff_pool *pool = container_of(to_delayed_work(work),\n"
    "\t\t\t\t\t\t\t  struct xsk_buff_pool, work);\n"
    "\tint err;\n\n"
    "\tcancel_delayed_work_sync(&pool->retry);\n"
    "\trtnl_lock();\n"
    "\terr = xp_clear_dev(pool);\n"
    "\trtnl_unlock();\n"
    "\tif (err == -EAGAIN) {\n"
    "\t\tqueue_delayed_work(system_freezable_wq, &pool->work, HZ);\n"
    "\t\treturn;\n"
    "\t}\n"
    "\t/* Detached: no path can queue the retry again. */\n"
    "\tcancel_delayed_work_sync(&pool->retry);\n\n"
    "\tif (pool->fq) {\n",
    SOURCE,
)
source = replace_once(
    source,
    "\t\tINIT_WORK(&pool->work, xp_release_deferred);\n",
    "",
    SOURCE,
)
source = replace_once(
    source,
    "\t\tqueue_work(system_freezable_wq, &pool->work);\n",
    "\t\tqueue_delayed_work(system_freezable_wq, &pool->work, 0);\n",
    SOURCE,
)

for old in (
    "\t\t\tif (err) {\n\t\t\t\txp_destroy(xs->pool);\n",
    "\t\tif (err) {\n\t\t\txp_destroy(xs->pool);\n",
):
    t = old[: old.index("if")]
    xsk_source = replace_once(
        xsk_source,
        old,
        f"{t}if (err) {{\n"
        f"{t}\t/* {XSK_MARKER}. The detach is still\n"
        f"{t}\t * retrying, so the pool keeps the rings and a umem reference.\n"
        f"{t}\t */\n"
        f"{t}\tif (err == -EAGAIN && xs->pool->netdev) {{\n"
        f"{t}\t\txs->fq_tmp = NULL;\n"
        f"{t}\t\txs->cq_tmp = NULL;\n"
        f"{t}\t\txdp_get_umem(xs->pool->umem);\n"
        f"{t}\t\txp_put_pool(xs->pool);\n"
        f"{t}\t}} else {{\n"
        f"{t}\t\txp_destroy(xs->pool);\n"
        f"{t}\t}}\n",
        XSK_SOURCE,
    )

with open(HEADER, "w") as stream:
    stream.write(header)
with open(SOURCE, "w") as stream:
    stream.write(source)
with open(XSK_SOURCE, "w") as stream:
    stream.write(xsk_source)

print("### F-275: XSK core retains pool/netdev on retryable detach")
