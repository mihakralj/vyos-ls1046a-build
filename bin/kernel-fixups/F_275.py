"""F-275: retry transient XSK detach failures without releasing pool state.

The DPAA flavor returns -EAGAIN when its RX port cannot yet be disabled. XSK
core must retain the pool/netdev association and retry later; otherwise the
UMEM and its DMA mapping can be released while FMan may still access them.
Failed bind rollback also transfers the pool's final reference to deferred
cleanup instead of freeing it while a detach retry is pending.

Targets the Linux 7.x layout (__xp_clear_dev/xp_clear_dev_all, per-netdev
xsk_pools list, release work on system_freezable_wq).
"""

import sys

HEADER = "include/net/xsk_buff_pool.h"
SOURCE = "net/xdp/xsk_buff_pool.c"
XSK_SOURCE = "net/xdp/xsk.c"

HEADER_MARKER = "F-275: retry XSK detach while driver quiesces"
SOURCE_MARKER = "F-275: retain the XSK pool while detach is retryable"
XSK_MARKER = "F-275: defer failed-bind cleanup to pool worker"
RETRY = "queue_delayed_work(system_freezable_wq, &pool->work, HZ);"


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
    "\tstruct delayed_work work; /* F-275: retryable ZC detach */\n",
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
    "static void xp_release_deferred(struct work_struct *work);\n\n"
    "struct xsk_buff_pool *xp_create_and_assign_umem(struct xdp_sock *xs,\n",
    SOURCE,
)
source = replace_once(
    source,
    "\trefcount_set(&pool->users, 1);\n",
    "\trefcount_set(&pool->users, 1);\n"
    "\tINIT_DELAYED_WORK(&pool->work, xp_release_deferred);\n",
    SOURCE,
)
source = replace_once(
    source,
    "static void xp_disable_drv_zc(struct xsk_buff_pool *pool)\n"
    "{\n"
    "\tstruct netdev_bpf bpf;\n"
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
    "\tstruct netdev_bpf bpf;\n"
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
source = replace_once(
    source,
    "err_unreg_xsk:\n"
    "\txp_disable_drv_zc(pool);\n"
    "err_unreg_pool:\n",
    "err_unreg_xsk:\n"
    "\tif (xp_disable_drv_zc(pool) == -EAGAIN) {\n"
    f"\t\t{RETRY}\n"
    "\t\treturn -EAGAIN;\n"
    "\t}\n"
    "err_unreg_pool:\n",
    SOURCE,
)
source = replace_once(
    source,
    "static void __xp_clear_dev(struct xsk_buff_pool *pool)\n"
    "{\n"
    "\tstruct net_device *netdev = pool->netdev;\n\n"
    "\tnetdev_assert_locked_ops_compat(netdev);\n"
    "\txp_disable_drv_zc(pool);\n"
    "\txsk_clear_pool_at_qid(netdev, pool->queue_id);\n",
    "static int __xp_clear_dev(struct xsk_buff_pool *pool)\n"
    "{\n"
    "\tstruct net_device *netdev = pool->netdev;\n"
    "\tint err;\n\n"
    "\tnetdev_assert_locked_ops_compat(netdev);\n"
    "\terr = xp_disable_drv_zc(pool);\n"
    "\tif (err == -EAGAIN) {\n"
    f"\t\t{RETRY}\n"
    "\t\treturn err;\n"
    "\t}\n"
    "\txsk_clear_pool_at_qid(netdev, pool->queue_id);\n",
    SOURCE,
)
source = replace_once(
    source,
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
    "static void xp_release_deferred(struct work_struct *work)\n"
    "{\n"
    "\tstruct xsk_buff_pool *pool = container_of(to_delayed_work(work),\n"
    "\t\t\t\t\t\t\t  struct xsk_buff_pool, work);\n"
    "\tint err;\n\n"
    "\trtnl_lock();\n"
    "\terr = xp_clear_dev(pool);\n"
    "\trtnl_unlock();\n"
    "\tif (err == -EAGAIN || refcount_read(&pool->users))\n"
    "\t\treturn;\n\n"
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

for indent in ("\t\t\t", "\t\t"):
    xsk_source = replace_once(
        xsk_source,
        f"{indent}if (err) {{\n{indent}\txp_destroy(xs->pool);\n",
        f"{indent}if (err) {{\n"
        f"{indent}\t/* {XSK_MARKER}. */\n"
        f"{indent}\tif (err == -EAGAIN)\n"
        f"{indent}\t\txp_put_pool(xs->pool);\n"
        f"{indent}\telse\n"
        f"{indent}\t\txp_destroy(xs->pool);\n",
        XSK_SOURCE,
    )

for path, contents in ((HEADER, header), (SOURCE, source), (XSK_SOURCE, xsk_source)):
    with open(path, "w") as stream:
        stream.write(contents)

print("### F-275: XSK core retains pool/netdev on retryable detach")
