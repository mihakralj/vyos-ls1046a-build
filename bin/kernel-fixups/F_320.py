#!/usr/bin/env python3
"""F-320: contain DPAA FQ teardown failures and retain parent resources safely.

Fixes the DPAA half of T4 in drivers/net/ethernet/freescale/dpaa/dpaa_eth.{c,h}:
  * Hardens dpaa_fq_free_entry():
    - Skips retire/OOS/destroy for uncreated probe FQs (!fq->fqid).
    - Treats pending retirement (qman_retire_fq() > 0) as -EBUSY unconditionally
      (never gated on netif_msg_drv), returning without calling qman_oos_fq(),
      xdp_rxq_info_unreg(), qman_destroy_fq(), or list_del().
    - Retains the FQ on any retire or OOS error (nonempty, ORL, timeout) without
      unlinking or destroying it.
  * Converts FQ-backing parent allocations (dpaa_fq_alloc, dpaa_bp_alloc +
    percpu_count, priv->egress_fqs, priv->conf_fqs, priv->percpu_priv) off
    devm_* so driver core cannot auto-free them after a retained failure.
    (dpaa_alloc_offload_tx_fq_ics() retains devm_kzalloc on dev->dev.parent,
    which is the built-in non-removable mac_driver with suppress_bind_attrs.)
    Fixes dpaa_bp_free() NULL / FSL_DPAA_BPID_INV / shared-refcount handling.
  * In dpaa_eth_probe():
    - Passes &retain_failed_fq to dpaa_fq_init() so failed/timed-out FQ init
      retains the FQ instead of calling qman_destroy_fq().
    - Checks dpaa_fq_free() and retain_failed_fq on probe unwind; if unsettled,
      deactivates egress CGR callbacks, retains parent resources for this boot,
      and coerces -EPROBE_DEFER to a hard error so driver core cannot re-probe
      on top of retained hardware state.
    - On clean probe unwind, tears down flavor ops / NAPI only if registered,
      detaches flavor trackers before free_netdev(), and frees all non-devm
      parent allocations cleanly.
  * In dpaa_remove():
    - Returns early if dpaa_fq_free() fails, retaining CGRs, NAPI, flavor ops,
      BMan pool, non-devm parent allocations, and net_dev for this boot.
    - Frees non-devm parent allocations cleanly before free_netdev() on success.
  * Verifies dpaa_driver retains .suppress_bind_attrs = true.

Needs F-279, F-294, F-295, F-300, and F-316. Idempotent (marker); every anchor
must match exactly once.
"""

from pathlib import Path
import sys

ETH_H = Path("drivers/net/ethernet/freescale/dpaa/dpaa_eth.h")
ETH_C = Path("drivers/net/ethernet/freescale/dpaa/dpaa_eth.c")
MARKER = "F-320: non-devm FQ chunk pointers"

EDITS = (
    (ETH_H, "priv fq_chunks fields",
     "\tu16 channel;\n\tstruct list_head dpaa_fq_list;\n",
     "\tu16 channel;\n"
     "\tstruct list_head dpaa_fq_list;\n"
     "\t/* F-320: non-devm FQ chunk pointers retained if teardown fails. */\n"
     "\tstruct dpaa_fq *fq_chunks[8];\n"
     "\tunsigned int fq_chunk_cnt;\n"),

    (ETH_C, "dpaa_bp_free and dpaa_bps_free",
     "static void dpaa_bp_free(struct dpaa_bp *dpaa_bp)\n"
     "{\n"
     "\tstruct dpaa_bp *bp = dpaa_bpid2pool(dpaa_bp->bpid);\n"
     "\n"
     "\t/* the mapping between bpid and dpaa_bp is done very late in the\n"
     "\t * allocation procedure; if something failed before the mapping, the bp\n"
     "\t * was not configured, therefore we don't need the below instructions\n"
     "\t */\n"
     "\tif (!bp)\n"
     "\t\treturn;\n"
     "\n"
     "\tif (!refcount_dec_and_test(&bp->refs))\n"
     "\t\treturn;\n"
     "\n"
     "\tif (bp->free_buf_cb)\n"
     "\t\tdpaa_bp_drain(bp);\n"
     "\n"
     "\tdpaa_bp_array[bp->bpid] = NULL;\n"
     "\tbman_free_pool(bp->pool);\n"
     "}\n"
     "\n"
     "static void dpaa_bps_free(struct dpaa_priv *priv)\n"
     "{\n"
     "\tdpaa_bp_free(priv->dpaa_bp);\n"
     "}\n",
     "static void dpaa_bp_free(struct dpaa_bp *dpaa_bp)\n"
     "{\n"
     "\tstruct dpaa_bp *bp = NULL;\n"
     "\n"
     "\tif (!dpaa_bp)\n"
     "\t\treturn;\n"
     "\n"
     "\tif (dpaa_bp->bpid != FSL_DPAA_BPID_INV)\n"
     "\t\tbp = dpaa_bpid2pool(dpaa_bp->bpid);\n"
     "\n"
     "\t/* the mapping between bpid and dpaa_bp is done very late in the\n"
     "\t * allocation procedure; if something failed before the mapping, the bp\n"
     "\t * was not configured, therefore only free its host wrapper\n"
     "\t */\n"
     "\tif (!bp) {\n"
     "\t\tfree_percpu(dpaa_bp->percpu_count);\n"
     "\t\tkfree(dpaa_bp);\n"
     "\t\treturn;\n"
     "\t}\n"
     "\n"
     "\tif (!refcount_dec_and_test(&bp->refs)) {\n"
     "\t\tif (bp != dpaa_bp) {\n"
     "\t\t\tfree_percpu(dpaa_bp->percpu_count);\n"
     "\t\t\tkfree(dpaa_bp);\n"
     "\t\t}\n"
     "\t\treturn;\n"
     "\t}\n"
     "\n"
     "\tif (bp->free_buf_cb)\n"
     "\t\tdpaa_bp_drain(bp);\n"
     "\n"
     "\tdpaa_bp_array[bp->bpid] = NULL;\n"
     "\tbman_free_pool(bp->pool);\n"
     "\tif (bp != dpaa_bp) {\n"
     "\t\tfree_percpu(dpaa_bp->percpu_count);\n"
     "\t\tkfree(dpaa_bp);\n"
     "\t}\n"
     "\tfree_percpu(bp->percpu_count);\n"
     "\tkfree(bp);\n"
     "}\n"
     "\n"
     "static void dpaa_bps_free(struct dpaa_priv *priv)\n"
     "{\n"
     "\tdpaa_bp_free(priv->dpaa_bp);\n"
     "\tpriv->dpaa_bp = NULL;\n"
     "}\n"
     "\n"
     "/* F-320: release non-devm parent allocations only when all FQs are settled. */\n"
     "static void dpaa_free_parent_resources(struct dpaa_priv *priv)\n"
     "{\n"
     "\tunsigned int i;\n"
     "\n"
     "\tfor (i = 0; i < priv->fq_chunk_cnt; i++) {\n"
     "\t\tkfree(priv->fq_chunks[i]);\n"
     "\t\tpriv->fq_chunks[i] = NULL;\n"
     "\t}\n"
     "\tpriv->fq_chunk_cnt = 0;\n"
     "\tfree_percpu(priv->percpu_priv);\n"
     "\tpriv->percpu_priv = NULL;\n"
     "\tkfree(priv->conf_fqs);\n"
     "\tpriv->conf_fqs = NULL;\n"
     "\tkfree(priv->egress_fqs);\n"
     "\tpriv->egress_fqs = NULL;\n"
     "}\n"),

    (ETH_C, "dpaa_fq_alloc and dpaa_alloc_all_fqs",
     "static struct dpaa_fq *dpaa_fq_alloc(struct device *dev,\n"
     "\t\t\t\t     u32 start, u32 count,\n"
     "\t\t\t\t     struct list_head *list,\n"
     "\t\t\t\t     enum dpaa_fq_type fq_type)\n"
     "{\n"
     "\tstruct dpaa_fq *dpaa_fq;\n"
     "\tint i;\n"
     "\n"
     "\tdpaa_fq = devm_kcalloc(dev, count, sizeof(*dpaa_fq),\n"
     "\t\t\t       GFP_KERNEL);\n"
     "\tif (!dpaa_fq)\n"
     "\t\treturn NULL;\n"
     "\n"
     "\tfor (i = 0; i < count; i++) {\n"
     "\t\tdpaa_fq[i].fq_type = fq_type;\n"
     "\t\tdpaa_fq[i].fqid = start ? start + i : 0;\n"
     "\t\tlist_add_tail(&dpaa_fq[i].list, list);\n"
     "\t}\n"
     "\n"
     "\tfor (i = 0; i < count; i++)\n"
     "\t\tdpaa_assign_wq(dpaa_fq + i, i);\n"
     "\n"
     "\treturn dpaa_fq;\n"
     "}\n"
     "\n"
     "static int dpaa_alloc_all_fqs(struct device *dev, struct list_head *list,\n"
     "\t\t\t      struct fm_port_fqs *port_fqs)\n"
     "{\n"
     "\tstruct dpaa_fq *dpaa_fq;\n"
     "\tu32 fq_base, fq_base_aligned, i;\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(dev, 0, 1, list, FQ_TYPE_RX_ERROR);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->rx_errq = &dpaa_fq[0];\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(dev, 0, 1, list, FQ_TYPE_RX_DEFAULT);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->rx_defq = &dpaa_fq[0];\n"
     "\n"
     "\t/* the PCD FQIDs range needs to be aligned for correct operation */\n"
     "\tif (qman_alloc_fqid_range(&fq_base, 2 * DPAA_ETH_PCD_RXQ_NUM))\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tfq_base_aligned = ALIGN(fq_base, DPAA_ETH_PCD_RXQ_NUM);\n"
     "\n"
     "\tfor (i = fq_base; i < fq_base_aligned; i++)\n"
     "\t\tqman_release_fqid(i);\n"
     "\n"
     "\tfor (i = fq_base_aligned + DPAA_ETH_PCD_RXQ_NUM;\n"
     "\t     i < (fq_base + 2 * DPAA_ETH_PCD_RXQ_NUM); i++)\n"
     "\t\tqman_release_fqid(i);\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(dev, fq_base_aligned, DPAA_ETH_PCD_RXQ_NUM,\n"
     "\t\t\t\tlist, FQ_TYPE_RX_PCD);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->rx_pcdq = &dpaa_fq[0];\n"
     "\n"
     "\tif (!dpaa_fq_alloc(dev, 0, dpaa_max_num_txqs(), list,\n"
     "\t\t\t   FQ_TYPE_TX_CONF_MQ))\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(dev, 0, 1, list, FQ_TYPE_TX_ERROR);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->tx_errq = &dpaa_fq[0];\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(dev, 0, 1, list, FQ_TYPE_TX_CONFIRM);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->tx_defq = &dpaa_fq[0];\n"
     "\n"
     "\tif (!dpaa_fq_alloc(dev, 0, dpaa_max_num_txqs(), list, FQ_TYPE_TX))\n"
     "\t\tgoto fq_alloc_failed;\n",
     "static struct dpaa_fq *dpaa_fq_alloc(struct dpaa_priv *priv,\n"
     "\t\t\t\t     u32 start, u32 count,\n"
     "\t\t\t\t     struct list_head *list,\n"
     "\t\t\t\t     enum dpaa_fq_type fq_type)\n"
     "{\n"
     "\tstruct dpaa_fq *dpaa_fq;\n"
     "\tint i;\n"
     "\n"
     "\tif (WARN_ON(priv->fq_chunk_cnt >= ARRAY_SIZE(priv->fq_chunks)))\n"
     "\t\treturn NULL;\n"
     "\n"
     "\tdpaa_fq = kcalloc(count, sizeof(*dpaa_fq), GFP_KERNEL);\n"
     "\tif (!dpaa_fq)\n"
     "\t\treturn NULL;\n"
     "\tpriv->fq_chunks[priv->fq_chunk_cnt++] = dpaa_fq;\n"
     "\n"
     "\tfor (i = 0; i < count; i++) {\n"
     "\t\tdpaa_fq[i].fq_type = fq_type;\n"
     "\t\tdpaa_fq[i].fqid = start ? start + i : 0;\n"
     "\t\tlist_add_tail(&dpaa_fq[i].list, list);\n"
     "\t}\n"
     "\n"
     "\tfor (i = 0; i < count; i++)\n"
     "\t\tdpaa_assign_wq(dpaa_fq + i, i);\n"
     "\n"
     "\treturn dpaa_fq;\n"
     "}\n"
     "\n"
     "static int dpaa_alloc_all_fqs(struct device *dev, struct dpaa_priv *priv,\n"
     "\t\t\t      struct list_head *list,\n"
     "\t\t\t      struct fm_port_fqs *port_fqs)\n"
     "{\n"
     "\tstruct dpaa_fq *dpaa_fq;\n"
     "\tu32 fq_base, fq_base_aligned, i;\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(priv, 0, 1, list, FQ_TYPE_RX_ERROR);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->rx_errq = &dpaa_fq[0];\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(priv, 0, 1, list, FQ_TYPE_RX_DEFAULT);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->rx_defq = &dpaa_fq[0];\n"
     "\n"
     "\t/* the PCD FQIDs range needs to be aligned for correct operation */\n"
     "\tif (qman_alloc_fqid_range(&fq_base, 2 * DPAA_ETH_PCD_RXQ_NUM))\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tfq_base_aligned = ALIGN(fq_base, DPAA_ETH_PCD_RXQ_NUM);\n"
     "\n"
     "\tfor (i = fq_base; i < fq_base_aligned; i++)\n"
     "\t\tqman_release_fqid(i);\n"
     "\n"
     "\tfor (i = fq_base_aligned + DPAA_ETH_PCD_RXQ_NUM;\n"
     "\t     i < (fq_base + 2 * DPAA_ETH_PCD_RXQ_NUM); i++)\n"
     "\t\tqman_release_fqid(i);\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(priv, fq_base_aligned, DPAA_ETH_PCD_RXQ_NUM,\n"
     "\t\t\t\tlist, FQ_TYPE_RX_PCD);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->rx_pcdq = &dpaa_fq[0];\n"
     "\n"
     "\tif (!dpaa_fq_alloc(priv, 0, dpaa_max_num_txqs(), list,\n"
     "\t\t\t   FQ_TYPE_TX_CONF_MQ))\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(priv, 0, 1, list, FQ_TYPE_TX_ERROR);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->tx_errq = &dpaa_fq[0];\n"
     "\n"
     "\tdpaa_fq = dpaa_fq_alloc(priv, 0, 1, list, FQ_TYPE_TX_CONFIRM);\n"
     "\tif (!dpaa_fq)\n"
     "\t\tgoto fq_alloc_failed;\n"
     "\n"
     "\tport_fqs->tx_defq = &dpaa_fq[0];\n"
     "\n"
     "\tif (!dpaa_fq_alloc(priv, 0, dpaa_max_num_txqs(), list, FQ_TYPE_TX))\n"
     "\t\tgoto fq_alloc_failed;\n"),

    (ETH_C, "dpaa_fq_free_entry",
     "static int dpaa_fq_free_entry(struct device *dev, struct qman_fq *fq)\n"
     "{\n"
     "\tconst struct dpaa_priv  *priv;\n"
     "\tstruct dpaa_fq *dpaa_fq;\n"
     "\tint err, error;\n"
     "\n"
     "\terr = 0;\n"
     "\n"
     "\tdpaa_fq = container_of(fq, struct dpaa_fq, fq_base);\n"
     "\tpriv = netdev_priv(dpaa_fq->net_dev);\n"
     "\n"
     "\tif (dpaa_fq->init) {\n"
     "\t\terr = qman_retire_fq(fq, NULL);\n"
     "\t\tif (err < 0 && netif_msg_drv(priv))\n"
     "\t\t\tdev_err(dev, \"qman_retire_fq(%u) = %d\\n\",\n"
     "\t\t\t\tqman_fq_fqid(fq), err);\n"
     "\n"
     "\t\terror = qman_oos_fq(fq);\n"
     "\t\tif (error < 0 && netif_msg_drv(priv)) {\n"
     "\t\t\tdev_err(dev, \"qman_oos_fq(%u) = %d\\n\",\n"
     "\t\t\t\tqman_fq_fqid(fq), error);\n"
     "\t\t\tif (err >= 0)\n"
     "\t\t\t\terr = error;\n"
     "\t\t}\n"
     "\t}\n"
     "\n"
     "\tif ((dpaa_fq->fq_type == FQ_TYPE_RX_DEFAULT ||\n"
     "\t     dpaa_fq->fq_type == FQ_TYPE_RX_PCD) &&\n"
     "\t    xdp_rxq_info_is_reg(&dpaa_fq->xdp_rxq))\n"
     "\t\txdp_rxq_info_unreg(&dpaa_fq->xdp_rxq);\n"
     "\n"
     "\tqman_destroy_fq(fq);\n"
     "\tlist_del(&dpaa_fq->list);\n"
     "\n"
     "\treturn err;\n"
     "}\n",
     "static int dpaa_fq_free_entry(struct device *dev, struct qman_fq *fq)\n"
     "{\n"
     "\tconst struct dpaa_priv *priv;\n"
     "\tstruct dpaa_fq *dpaa_fq;\n"
     "\tint err;\n"
     "\n"
     "\tdpaa_fq = container_of(fq, struct dpaa_fq, fq_base);\n"
     "\tif (!fq->fqid) {\n"
     "\t\tlist_del(&dpaa_fq->list);\n"
     "\t\treturn 0;\n"
     "\t}\n"
     "\tpriv = netdev_priv(dpaa_fq->net_dev);\n"
     "\n"
     "\tif (dpaa_fq->init) {\n"
     "\t\terr = qman_retire_fq(fq, NULL);\n"
     "\t\tif (err > 0) {\n"
     "\t\t\tif (netif_msg_drv(priv))\n"
     "\t\t\t\tdev_err(dev, \"qman_retire_fq(%u) pending; retaining FQ\\n\",\n"
     "\t\t\t\t\tqman_fq_fqid(fq));\n"
     "\t\t\treturn -EBUSY;\n"
     "\t\t}\n"
     "\t\tif (err < 0) {\n"
     "\t\t\tif (netif_msg_drv(priv))\n"
     "\t\t\t\tdev_err(dev, \"qman_retire_fq(%u) = %d\\n\",\n"
     "\t\t\t\t\tqman_fq_fqid(fq), err);\n"
     "\t\t\treturn err;\n"
     "\t\t}\n"
     "\n"
     "\t\terr = qman_oos_fq(fq);\n"
     "\t\tif (err < 0) {\n"
     "\t\t\tif (netif_msg_drv(priv))\n"
     "\t\t\t\tdev_err(dev, \"qman_oos_fq(%u) = %d\\n\",\n"
     "\t\t\t\t\tqman_fq_fqid(fq), err);\n"
     "\t\t\treturn err;\n"
     "\t\t}\n"
     "\t}\n"
     "\n"
     "\tif ((dpaa_fq->fq_type == FQ_TYPE_RX_DEFAULT ||\n"
     "\t     dpaa_fq->fq_type == FQ_TYPE_RX_PCD) &&\n"
     "\t    xdp_rxq_info_is_reg(&dpaa_fq->xdp_rxq))\n"
     "\t\txdp_rxq_info_unreg(&dpaa_fq->xdp_rxq);\n"
     "\n"
     "\tqman_destroy_fq(fq);\n"
     "\tlist_del(&dpaa_fq->list);\n"
     "\n"
     "\treturn 0;\n"
     "}\n"),

    (ETH_C, "dpaa_bp_alloc non-devm",
     "static struct dpaa_bp *dpaa_bp_alloc(struct device *dev)\n"
     "{\n"
     "\tstruct dpaa_bp *dpaa_bp;\n"
     "\n"
     "\tdpaa_bp = devm_kzalloc(dev, sizeof(*dpaa_bp), GFP_KERNEL);\n"
     "\tif (!dpaa_bp)\n"
     "\t\treturn ERR_PTR(-ENOMEM);\n"
     "\n"
     "\tdpaa_bp->bpid = FSL_DPAA_BPID_INV;\n"
     "\tdpaa_bp->percpu_count = devm_alloc_percpu(dev, *dpaa_bp->percpu_count);\n"
     "\tif (!dpaa_bp->percpu_count)\n"
     "\t\treturn ERR_PTR(-ENOMEM);\n",
     "static struct dpaa_bp *dpaa_bp_alloc(struct device *dev)\n"
     "{\n"
     "\tstruct dpaa_bp *dpaa_bp;\n"
     "\n"
     "\tdpaa_bp = kzalloc(sizeof(*dpaa_bp), GFP_KERNEL);\n"
     "\tif (!dpaa_bp)\n"
     "\t\treturn ERR_PTR(-ENOMEM);\n"
     "\n"
     "\tdpaa_bp->bpid = FSL_DPAA_BPID_INV;\n"
     "\tdpaa_bp->percpu_count = alloc_percpu(*dpaa_bp->percpu_count);\n"
     "\tif (!dpaa_bp->percpu_count) {\n"
     "\t\tkfree(dpaa_bp);\n"
     "\t\treturn ERR_PTR(-ENOMEM);\n"
     "\t}\n"),

    (ETH_C, "probe local flags",
     "\tint err = 0, channel;\n"
     "\tstruct device *dev;\n",
     "\tbool retain_failed_fq = false, napi_added = false;\n"
     "\tbool flavor_attached = false, flavor_installed = false;\n"
     "\tint err = 0, fq_err = 0, channel;\n"
     "\tstruct device *dev;\n"),

    (ETH_C, "probe egress/conf arrays non-devm",
     "priv->egress_fqs = devm_kcalloc(dev, dpaa_max_num_txqs(),\n"
     "\t\t\t\t\tsizeof(*priv->egress_fqs),\n"
     "\t\t\t\t\tGFP_KERNEL);\n"
     "\tif (!priv->egress_fqs) {\n"
     "\t\terr = -ENOMEM;\n"
     "\t\tgoto free_netdev;\n"
     "\t}\n"
     "\n"
     "\tpriv->conf_fqs = devm_kcalloc(dev, dpaa_max_num_txqs(),\n"
     "\t\t\t\t      sizeof(*priv->conf_fqs),\n"
     "\t\t\t\t      GFP_KERNEL);\n",
     "\tpriv->egress_fqs = kcalloc(dpaa_max_num_txqs(),\n"
     "\t\t\t\t   sizeof(*priv->egress_fqs),\n"
     "\t\t\t\t   GFP_KERNEL);\n"
     "\tif (!priv->egress_fqs) {\n"
     "\t\terr = -ENOMEM;\n"
     "\t\tgoto free_netdev;\n"
     "\t}\n"
     "\n"
     "\tpriv->conf_fqs = kcalloc(dpaa_max_num_txqs(),\n"
     "\t\t\t\t sizeof(*priv->conf_fqs),\n"
     "\t\t\t\t GFP_KERNEL);\n"),

    (ETH_C, "probe bp ownership before pool alloc",
     "\terr = dpaa_bp_alloc_pool(dpaa_bp);\n"
     "\tif (err < 0)\n"
     "\t\tgoto free_dpaa_bps;\n"
     "\tpriv->dpaa_bp = dpaa_bp;\n",
     "\tpriv->dpaa_bp = dpaa_bp;\n"
     "\terr = dpaa_bp_alloc_pool(dpaa_bp);\n"
     "\tif (err < 0)\n"
     "\t\tgoto free_dpaa_bps;\n"),

    (ETH_C, "probe alloc_all_fqs call",
     "\terr = dpaa_alloc_all_fqs(dev, &priv->dpaa_fq_list, &port_fqs);\n",
     "\terr = dpaa_alloc_all_fqs(dev, priv, &priv->dpaa_fq_list, &port_fqs);\n"),

    (ETH_C, "probe retain_failed_fq on init",
     "\tlist_for_each_entry_safe(dpaa_fq, tmp, &priv->dpaa_fq_list, list) {\n"
     "\t\terr = dpaa_fq_init(dpaa_fq, false, NULL);\n"
     "\t\tif (err < 0)\n"
     "\t\t\tgoto free_dpaa_fqs;\n"
     "\t}\n",
     "\tlist_for_each_entry_safe(dpaa_fq, tmp, &priv->dpaa_fq_list, list) {\n"
     "\t\terr = dpaa_fq_init(dpaa_fq, false, &retain_failed_fq);\n"
     "\t\tif (err < 0)\n"
     "\t\t\tgoto free_dpaa_fqs;\n"
     "\t}\n"),

    (ETH_C, "probe percpu_priv non-devm",
     "\tpriv->percpu_priv = devm_alloc_percpu(dev, *priv->percpu_priv);\n"
     "\tif (!priv->percpu_priv) {\n"
     "\t\tdev_err(dev, \"devm_alloc_percpu() failed\\n\");\n",
     "\tpriv->percpu_priv = alloc_percpu(*priv->percpu_priv);\n"
     "\tif (!priv->percpu_priv) {\n"
     "\t\tdev_err(dev, \"alloc_percpu() failed\\n\");\n"),

    (ETH_C, "probe flavor/napi tracking and unwind retention",
     "\tdpaa_priv_attach_flavor_ops(priv);\n"
     "\t{\n"
     "\t\tconst struct dpaa_pcd_ops *pops =\n"
     "\t\t\trcu_dereference_protected(priv->pcd_ops,\n"
     "\t\t\t\tlockdep_is_held(&dev->mutex));\n"
     "\t\tif (pops && pops->install) {\n"
     "\t\t\terr = pops->install(priv);\n"
     "\t\t\tif (err) {\n"
     "\t\t\t\tdev_err(dev, \"flavor pcd_ops->install() = %d\\n\",\n"
     "\t\t\t\t\terr);\n"
     "\t\t\t\tgoto delete_dpaa_napi;\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t}\n"
     "\n"
     "\t/* Initialize NAPI */\n"
     "\terr = dpaa_napi_add(net_dev);\n"
     "\tif (err < 0)\n"
     "\t\tgoto delete_dpaa_napi;\n"
     "\n"
     "\terr = dpaa_netdev_init(net_dev, &dpaa_ops, tx_timeout);\n"
     "\tif (err < 0)\n"
     "\t\tgoto delete_dpaa_napi;\n"
     "\n"
     "\tdpaa_eth_sysfs_init(&net_dev->dev);\n"
     "\n"
     "\tnetif_info(priv, probe, net_dev, \"Probed interface %s\\n\",\n"
     "\t\t   net_dev->name);\n"
     "\n"
     "\treturn 0;\n"
     "\n"
     "delete_dpaa_napi:\n"
     "\tdpaa_napi_del(net_dev);\n"
     "free_dpaa_fqs:\n"
     "\tdpaa_fq_free(dev, &priv->dpaa_fq_list);\n"
     "\tdpaa_cgr_release(dev, &priv->offload_cgr);\n"
     "\tdpaa_cgr_release(dev, &priv->ingress_cgr);\n"
     "delete_egress_cgr:\n"
     "\tdpaa_cgr_release(dev, &priv->cgr_data.ctx);\n"
     "free_dpaa_bps:\n"
     "\tdpaa_bps_free(priv);\n"
     "free_netdev:\n"
     "\tdev_set_drvdata(dev, NULL);\n"
     "\tfree_netdev(net_dev);\n",
     "\tdpaa_priv_attach_flavor_ops(priv);\n"
     "\tflavor_attached = true;\n"
     "\t{\n"
     "\t\tconst struct dpaa_pcd_ops *pops =\n"
     "\t\t\trcu_dereference_protected(priv->pcd_ops,\n"
     "\t\t\t\tlockdep_is_held(&dev->mutex));\n"
     "\t\tif (pops && pops->install) {\n"
     "\t\t\terr = pops->install(priv);\n"
     "\t\t\tif (err) {\n"
     "\t\t\t\tdev_err(dev, \"flavor pcd_ops->install() = %d\\n\",\n"
     "\t\t\t\t\terr);\n"
     "\t\t\t\tgoto delete_dpaa_napi;\n"
     "\t\t\t}\n"
     "\t\t\tflavor_installed = true;\n"
     "\t\t}\n"
     "\t}\n"
     "\n"
     "\t/* Initialize NAPI */\n"
     "\terr = dpaa_napi_add(net_dev);\n"
     "\tif (err < 0)\n"
     "\t\tgoto delete_dpaa_napi;\n"
     "\tnapi_added = true;\n"
     "\n"
     "\terr = dpaa_netdev_init(net_dev, &dpaa_ops, tx_timeout);\n"
     "\tif (err < 0)\n"
     "\t\tgoto delete_dpaa_napi;\n"
     "\n"
     "\tdpaa_eth_sysfs_init(&net_dev->dev);\n"
     "\n"
     "\tnetif_info(priv, probe, net_dev, \"Probed interface %s\\n\",\n"
     "\t\t   net_dev->name);\n"
     "\n"
     "\treturn 0;\n"
     "\n"
     "delete_dpaa_napi:\n"
     "\tif (flavor_installed) {\n"
     "\t\tconst struct dpaa_pcd_ops *pops =\n"
     "\t\t\trcu_dereference_protected(priv->pcd_ops,\n"
     "\t\t\t\tlockdep_is_held(&dev->mutex));\n"
     "\t\tif (pops && pops->teardown)\n"
     "\t\t\tpops->teardown(priv);\n"
     "\t}\n"
     "free_dpaa_fqs:\n"
     "\tfq_err = dpaa_fq_free(dev, &priv->dpaa_fq_list);\n"
     "\tif (fq_err || retain_failed_fq) {\n"
     "\t\t/* F-320: unsettled FQs remain owned by QMan; retain parent\n"
     "\t\t * resources and coerce -EPROBE_DEFER so driver core does not\n"
     "\t\t * re-probe on top of retained hardware state. */\n"
     "\t\tstruct dpaa_cgr_context *egress_ctx = priv->cgr_data.ctx;\n"
     "\n"
     "\t\tdpaa_cgr_deactivate(egress_ctx);\n"
     "\t\tdev_err(dev, \"Failed to free FQs on probe unwind (%d); retaining device resources until reboot\\n\",\n"
     "\t\t\tfq_err ? fq_err : err);\n"
     "\t\tdev_set_drvdata(dev, NULL);\n"
     "\t\treturn err == -EPROBE_DEFER ? (fq_err ? fq_err : -EIO) : err;\n"
     "\t}\n"
     "\tdpaa_cgr_release(dev, &priv->offload_cgr);\n"
     "\tdpaa_cgr_release(dev, &priv->ingress_cgr);\n"
     "delete_egress_cgr:\n"
     "\tdpaa_cgr_release(dev, &priv->cgr_data.ctx);\n"
     "\tif (napi_added)\n"
     "\t\tdpaa_napi_del(net_dev);\n"
     "\tif (flavor_attached)\n"
     "\t\tdpaa_priv_detach_flavor_ops(priv);\n"
     "free_dpaa_bps:\n"
     "\tdpaa_bps_free(priv);\n"
     "free_netdev:\n"
     "\tdpaa_free_parent_resources(priv);\n"
     "\tdev_set_drvdata(dev, NULL);\n"
     "\tfree_netdev(net_dev);\n"),

    (ETH_C, "remove retention on unsettled FQs",
     "\terr = dpaa_fq_free(dev, &priv->dpaa_fq_list);\n"
     "\tif (err)\n"
     "\t\tdev_err(dev, \"Failed to free FQs on remove (%pE)\\n\",\n"
     "\t\t\tERR_PTR(err));\n"
     "\n"
     "\tdpaa_cgr_release(dev, &priv->offload_cgr);\n"
     "\tdpaa_cgr_release(dev, &priv->ingress_cgr);\n"
     "\tdpaa_cgr_release(dev, &priv->cgr_data.ctx);\n"
     "\n"
     "\tdpaa_napi_del(net_dev);\n"
     "\n"
     "\tdpaa_priv_detach_flavor_ops(priv);\n"
     "\n"
     "\tdpaa_bps_free(priv);\n"
     "\n"
     "\tfree_netdev(net_dev);\n",
     "\terr = dpaa_fq_free(dev, &priv->dpaa_fq_list);\n"
     "\tif (err) {\n"
     "\t\tdev_err(dev, \"Failed to free FQs on remove (%pE); retaining device resources until reboot\\n\",\n"
     "\t\t\tERR_PTR(err));\n"
     "\t\treturn;\n"
     "\t}\n"
     "\n"
     "\tdpaa_cgr_release(dev, &priv->offload_cgr);\n"
     "\tdpaa_cgr_release(dev, &priv->ingress_cgr);\n"
     "\tdpaa_cgr_release(dev, &priv->cgr_data.ctx);\n"
     "\n"
     "\tdpaa_napi_del(net_dev);\n"
     "\n"
     "\tdpaa_priv_detach_flavor_ops(priv);\n"
     "\n"
     "\tdpaa_bps_free(priv);\n"
     "\tdpaa_free_parent_resources(priv);\n"
     "\n"
     "\tfree_netdev(net_dev);\n"),
)


# Linux 7.x spells the devm allocators with the typed helpers; the anchors
# above are the 6.x spelling. Each pair maps 6.x text to its 7.x equivalent.
ALLOC_7X = (
    ("\tdpaa_fq = devm_kcalloc(dev, count, sizeof(*dpaa_fq),\n"
     "\t\t\t       GFP_KERNEL);\n",
     "\tdpaa_fq = devm_kzalloc_objs(dev, *dpaa_fq, count);\n"),
    ("\tdpaa_bp = devm_kzalloc(dev, sizeof(*dpaa_bp), GFP_KERNEL);\n",
     "\tdpaa_bp = devm_kzalloc_obj(dev, *dpaa_bp);\n"),
    ("priv->egress_fqs = devm_kcalloc(dev, dpaa_max_num_txqs(),\n"
     "\t\t\t\t\tsizeof(*priv->egress_fqs),\n"
     "\t\t\t\t\tGFP_KERNEL);\n",
     "priv->egress_fqs = devm_kzalloc_objs(dev, *priv->egress_fqs,\n"
     "\t\t\t\t\t     dpaa_max_num_txqs());\n"),
    ("\tpriv->conf_fqs = devm_kcalloc(dev, dpaa_max_num_txqs(),\n"
     "\t\t\t\t      sizeof(*priv->conf_fqs),\n"
     "\t\t\t\t      GFP_KERNEL);\n",
     "\tpriv->conf_fqs = devm_kzalloc_objs(dev, *priv->conf_fqs,\n"
     "\t\t\t\t\t   dpaa_max_num_txqs());\n"),
)


def anchor_for(text, old):
    if text.count(old) == 1:
        return old
    alt = old
    for old6, new7 in ALLOC_7X:
        alt = alt.replace(old6, new7)
    return alt


def main():
    try:
        files = {p: p.read_text() for p in (ETH_H, ETH_C)}
        if ".suppress_bind_attrs = true," not in files[ETH_C]:
            raise ValueError("dpaa_driver missing .suppress_bind_attrs = true (F-279)")
        if all(MARKER in files[ETH_H] for _ in (0,)) and "F-320: release non-devm parent allocations" in files[ETH_C]:
            for path, label, _, new in EDITS:
                if files[path].count(new) != 1:
                    raise ValueError(f"partially applied: {label}")
            print("### F-320: already applied")
            return 0
        if MARKER in files[ETH_H] or "F-320:" in files[ETH_C]:
            raise ValueError("partially applied: marker in some files only")
        for path, label, old, new in EDITS:
            old = anchor_for(files[path], old)
            count = files[path].count(old)
            if count != 1:
                raise ValueError(f"{label}: found {count} anchors, expected 1")
            files[path] = files[path].replace(old, new, 1)
        for path, text in files.items():
            path.write_text(text)
    except (OSError, ValueError) as error:
        print(f"### F-320: FATAL: {error}", file=sys.stderr)
        return 1
    print(f"### F-320: DPAA FQ teardown and parent resource retention applied ({len(EDITS)} blocks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
