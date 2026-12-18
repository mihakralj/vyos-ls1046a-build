"""F-345: 10G RX BMI tasks/open-DMAs module params with -EAGAIN unwind/fallback,
boot-time FMBM_RSTC/TSTC/OSTC enable, exported fman_port_get_bmi_stats(), and
dpaa_ethtool BMI statistics + phylink EEE (.get_eee/.set_eee).

1. drivers/net/ethernet/freescale/fman/fman.c:
   - In fman_set_port_params(), snapshot accumulated_* and extra_* pool state
     before mutating and restore them on return_err so a failed allocation
     (-EAGAIN) never leaks partial tasks/FIFO/DMA accounting on fallback retry.

2. drivers/net/ethernet/freescale/fman/fman_port.h:
   - Declare struct fman_port_bmi_stats and fman_port_get_bmi_stats().

3. drivers/net/ethernet/freescale/fman/fman_port.c:
   - Add fsl_fm_rx10g_tasks (16..64, default 16) and fsl_fm_rx10g_open_dmas
     (8..16, default 8) module parameters for FMan v3 10G RX ports.
   - In fman_port_init(), if fman_set_port_params() fails with -EAGAIN on a
     10G RX port above baseline 16/8/48KB, log a warning, update port->tasks,
     port->open_dmas, and port->fifo_bufs to 16/8/48KB, and retry once.
   - Enable FMBM_RSTC_EN (0x80000000) on fmbm_rstc, fmbm_tstc, and fmbm_ostc
     in init_bmi_rx(), init_bmi_tx(), and init_bmi_oh().
   - Implement and export fman_port_get_bmi_stats().

4. drivers/net/ethernet/freescale/dpaa/dpaa_ethtool.c:
   - Expose 9 per-port FMan BMI counters in ethtool -S (bmi_rx_frames,
     bmi_rx_bad, bmi_rx_large, bmi_rx_filtered, bmi_rx_discard,
     bmi_rx_dma_err, bmi_rx_out_of_buffers, bmi_tx_frames, bmi_tx_discard).
   - Wire phylink_ethtool_get_eee() / phylink_ethtool_set_eee() to .get_eee /
     .set_eee on dpaa_ethtool_ops.

Applies after F-344. Idempotent; count-gated anchors.
"""

import sys

MARK = "F-345"

FMAN_C = "drivers/net/ethernet/freescale/fman/fman.c"
FMAN_PORT_H = "drivers/net/ethernet/freescale/fman/fman_port.h"
FMAN_PORT_C = "drivers/net/ethernet/freescale/fman/fman_port.c"
DPAA_ETHTOOL_C = "drivers/net/ethernet/freescale/dpaa/dpaa_ethtool.c"

FMAN_EDITS = [
    (
        "snapshot accumulated BMI/QMI state in fman_set_port_params",
        "\tint err;\n"
        "\tunsigned long flags;\n"
        "\tu8 port_id = port_params->port_id, mac_id;\n"
        "\n"
        "\tspin_lock_irqsave(&fman->spinlock, flags);\n",
        "\tint err;\n"
        "\tunsigned long flags;\n"
        "\tu8 port_id = port_params->port_id, mac_id;\n"
        "\t/* F-345: snapshot accumulated resource state for clean -EAGAIN unwind */\n"
        "\tu8 saved_tasks, saved_extra_tasks, saved_open_dmas, saved_extra_open_dmas;\n"
        "\tu8 saved_deq;\n"
        "\tu32 saved_fifo, saved_extra_fifo;\n"
        "\tu32 saved_fmbm_pp, saved_fmbm_pfs, saved_fmqm_gc;\n"
        "\n"
        "\tspin_lock_irqsave(&fman->spinlock, flags);\n"
        "\tsaved_tasks = fman->state->accumulated_num_of_tasks;\n"
        "\tsaved_extra_tasks = fman->state->extra_tasks_pool_size;\n"
        "\tsaved_deq = fman->state->accumulated_num_of_deq_tnums;\n"
        "\tsaved_fifo = fman->state->accumulated_fifo_size;\n"
        "\tsaved_extra_fifo = fman->state->extra_fifo_pool_size;\n"
        "\tsaved_open_dmas = fman->state->accumulated_num_of_open_dmas;\n"
        "\tsaved_extra_open_dmas = fman->state->extra_open_dmas_pool_size;\n"
        "\tsaved_fmbm_pp = ioread32be(&fman->bmi_regs->fmbm_pp[port_id - 1]);\n"
        "\tsaved_fmbm_pfs = ioread32be(&fman->bmi_regs->fmbm_pfs[port_id - 1]);\n"
        "\tsaved_fmqm_gc = ioread32be(&fman->qmi_regs->fmqm_gc);\n",
    ),
    (
        "restore accumulated BMI/QMI state on return_err",
        "return_err:\n"
        "\tspin_unlock_irqrestore(&fman->spinlock, flags);\n"
        "\treturn err;\n"
        "}\n"
        "EXPORT_SYMBOL(fman_set_port_params);",
        "return_err:\n"
        "\tfman->state->accumulated_num_of_tasks = saved_tasks;\n"
        "\tfman->state->extra_tasks_pool_size = saved_extra_tasks;\n"
        "\tfman->state->accumulated_num_of_deq_tnums = saved_deq;\n"
        "\tfman->state->accumulated_fifo_size = saved_fifo;\n"
        "\tfman->state->extra_fifo_pool_size = saved_extra_fifo;\n"
        "\tfman->state->accumulated_num_of_open_dmas = saved_open_dmas;\n"
        "\tfman->state->extra_open_dmas_pool_size = saved_extra_open_dmas;\n"
        "\tiowrite32be(saved_fmbm_pp, &fman->bmi_regs->fmbm_pp[port_id - 1]);\n"
        "\tiowrite32be(saved_fmbm_pfs, &fman->bmi_regs->fmbm_pfs[port_id - 1]);\n"
        "\tiowrite32be(saved_fmqm_gc, &fman->qmi_regs->fmqm_gc);\n"
        "\tspin_unlock_irqrestore(&fman->spinlock, flags);\n"
        "\treturn err;\n"
        "}\n"
        "EXPORT_SYMBOL(fman_set_port_params);",
    ),
]

FMAN_PORT_H_EDITS = [
    (
        "declare fman_port_bmi_stats and fman_port_get_bmi_stats",
        "struct fman_port *fman_port_lookup_rx(struct fman *fm, u8 port_id);\n",
        "struct fman_port *fman_port_lookup_rx(struct fman *fm, u8 port_id);\n"
        "\n"
        "/* F-345: hardware BMI RX/TX statistics snapshot */\n"
        "struct fman_port_bmi_stats {\n"
        "\tu32 rx_frames;\n"
        "\tu32 rx_bad;\n"
        "\tu32 rx_large;\n"
        "\tu32 rx_filtered;\n"
        "\tu32 rx_discard;\n"
        "\tu32 rx_dma_err;\n"
        "\tu32 rx_out_of_buffers;\n"
        "\tu32 tx_frames;\n"
        "\tu32 tx_discard;\n"
        "\tu32 tx_len_err;\n"
        "\tu32 tx_unsupp_fmt;\n"
        "};\n"
        "\n"
        "int fman_port_get_bmi_stats(struct fman_port *port,\n"
        "\t\t\t    struct fman_port_bmi_stats *out);\n",
    ),
]

FMAN_PORT_C_EDITS = [
    (
        "define FMBM_RSTC_EN",
        "#define BMI_PORT_STATUS_BSY\t\t\t0x80000000\n",
        "#define BMI_PORT_STATUS_BSY\t\t\t0x80000000\n"
        "#define FMBM_RSTC_EN\t\t\t\t0x80000000U\t/* F-345 */\n",
    ),
    (
        "enable fmbm_rstc in init_bmi_rx",
        "\t/* Discard/error masks */\n"
        "\tiowrite32be(cfg->discard_mask, &regs->fmbm_rfsdm);\n"
        "\tiowrite32be(cfg->err_mask, &regs->fmbm_rfsem);\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
        "\t/* Discard/error masks */\n"
        "\tiowrite32be(cfg->discard_mask, &regs->fmbm_rfsdm);\n"
        "\tiowrite32be(cfg->err_mask, &regs->fmbm_rfsem);\n"
        "\n"
        "\t/* F-345: enable BMI RX hardware statistics counters */\n"
        "\tiowrite32be(FMBM_RSTC_EN, &regs->fmbm_rstc);\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
    ),
    (
        "enable fmbm_tstc in init_bmi_tx",
        "\t/* Confirmation/error queues */\n"
        "\tif (cfg->dflt_fqid || !cfg->dont_release_buf)\n"
        "\t\tiowrite32be(cfg->dflt_fqid & DFLT_FQ_ID, &regs->fmbm_tcfqid);\n"
        "\tiowrite32be((cfg->err_fqid & DFLT_FQ_ID), &regs->fmbm_tefqid);\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
        "\t/* Confirmation/error queues */\n"
        "\tif (cfg->dflt_fqid || !cfg->dont_release_buf)\n"
        "\t\tiowrite32be(cfg->dflt_fqid & DFLT_FQ_ID, &regs->fmbm_tcfqid);\n"
        "\tiowrite32be((cfg->err_fqid & DFLT_FQ_ID), &regs->fmbm_tefqid);\n"
        "\n"
        "\t/* F-345: enable BMI TX hardware statistics counters */\n"
        "\tiowrite32be(FMBM_RSTC_EN, &regs->fmbm_tstc);\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
    ),
    (
        "enable fmbm_ostc in init_bmi_oh",
        "\t/* Enqueue next engine (step 8) */\n"
        "\tiowrite32be(NIA_ENG_QMI_ENQ | NIA_ORDER_RESTOR, &regs->fmbm_ofene);\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
        "\t/* Enqueue next engine (step 8) */\n"
        "\tiowrite32be(NIA_ENG_QMI_ENQ | NIA_ORDER_RESTOR, &regs->fmbm_ofene);\n"
        "\n"
        "\t/* F-345: enable BMI O/H hardware statistics counters */\n"
        "\tiowrite32be(FMBM_RSTC_EN, &regs->fmbm_ostc);\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
    ),
    (
        "add fsl_fm_rx10g_tasks and fsl_fm_rx10g_open_dmas params",
        "static int get_dflt_num_of_tasks(u8 major, enum fman_port_type type,\n"
        "\t\t\t\t u16 speed)\n"
        "{\n"
        "\tswitch (type) {\n"
        "\tcase FMAN_PORT_TYPE_RX:\n"
        "\tcase FMAN_PORT_TYPE_TX:\n"
        "\t\tswitch (speed) {\n"
        "\t\tcase 10000:\n"
        "\t\t\treturn 16;\n",
        "/* F-345: tunable BMI task and open-DMA budgets per 10G RX port on FMan v3 */\n"
        "static uint fsl_fm_rx10g_tasks = 16;\n"
        "module_param(fsl_fm_rx10g_tasks, uint, 0444);\n"
        "MODULE_PARM_DESC(fsl_fm_rx10g_tasks,\n"
        "\t\t \"BMI tasks per 10G RX port (16-64, default 16)\");\n"
        "\n"
        "static uint fsl_fm_rx10g_open_dmas = 8;\n"
        "module_param(fsl_fm_rx10g_open_dmas, uint, 0444);\n"
        "MODULE_PARM_DESC(fsl_fm_rx10g_open_dmas,\n"
        "\t\t \"BMI open DMAs per 10G RX port (8-16, default 8)\");\n"
        "\n"
        "static int get_dflt_num_of_tasks(u8 major, enum fman_port_type type,\n"
        "\t\t\t\t u16 speed)\n"
        "{\n"
        "\tswitch (type) {\n"
        "\tcase FMAN_PORT_TYPE_RX:\n"
        "\tcase FMAN_PORT_TYPE_TX:\n"
        "\t\tswitch (speed) {\n"
        "\t\tcase 10000:\n"
        "\t\t\tif (major >= 6 && type == FMAN_PORT_TYPE_RX)\n"
        "\t\t\t\treturn clamp_t(uint, fsl_fm_rx10g_tasks, 16, 64);\n"
        "\t\t\treturn 16;\n",
    ),
    (
        "use fsl_fm_rx10g_open_dmas in get_dflt_num_of_open_dmas",
        "\t\tcase FMAN_PORT_TYPE_RX:\n"
        "\t\t\tif (speed == 10000)\n"
        "\t\t\t\tval = 8;\n"
        "\t\t\telse\n"
        "\t\t\t\tval = 2;\n"
        "\t\t\tbreak;\n",
        "\t\tcase FMAN_PORT_TYPE_RX:\n"
        "\t\t\tif (speed == 10000)\n"
        "\t\t\t\tval = clamp_t(uint, fsl_fm_rx10g_open_dmas, 8, 16);\n"
        "\t\t\telse\n"
        "\t\t\t\tval = 2;\n"
        "\t\t\tbreak;\n",
    ),
    (
        "graceful -EAGAIN fallback in fman_port_init and export fman_port_get_bmi_stats",
        "\terr = fman_set_port_params(port->fm, &params);\n"
        "\tif (err)\n"
        "\t\treturn err;\n",
        "\terr = fman_set_port_params(port->fm, &params);\n"
        "\tif (err == -EAGAIN && port->port_type == FMAN_PORT_TYPE_RX &&\n"
        "\t    port->port_speed == 10000 &&\n"
        "\t    (port->tasks.num > 16 || port->open_dmas.num > 8 ||\n"
        "\t     port->fifo_bufs.num > 48U * 4U * FMAN_BMI_FIFO_UNITS)) {\n"
        "\t\tdev_warn(port->dev,\n"
        "\t\t\t \"10G RX BMI budget exceeded (tasks=%u dmas=%u fifo=%u), falling back to 16/8/48KB\\n\",\n"
        "\t\t\t port->tasks.num, port->open_dmas.num,\n"
        "\t\t\t port->fifo_bufs.num);\n"
        "\t\tport->tasks.num = 16;\n"
        "\t\tport->open_dmas.num = 8;\n"
        "\t\tport->fifo_bufs.num = min_t(u32, port->fifo_bufs.num,\n"
        "\t\t\t\t\t    48U * 4U * FMAN_BMI_FIFO_UNITS);\n"
        "\t\tparams.num_of_tasks = 16;\n"
        "\t\tparams.num_of_open_dmas = 8;\n"
        "\t\tparams.size_of_fifo = port->fifo_bufs.num;\n"
        "\t\terr = fman_set_port_params(port->fm, &params);\n"
        "\t}\n"
        "\tif (err)\n"
        "\t\treturn err;\n",
    ),
    (
        "implement fman_port_get_bmi_stats",
        "u8 fman_port_get_total_tnums(struct fman_port *port)\n"
        "{\n"
        "\treturn port ? (u8)(port->tasks.num + port->tasks.extra) : 0;\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(fman_port_get_total_tnums);\n",
        "u8 fman_port_get_total_tnums(struct fman_port *port)\n"
        "{\n"
        "\treturn port ? (u8)(port->tasks.num + port->tasks.extra) : 0;\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(fman_port_get_total_tnums);\n"
        "\n"
        "int fman_port_get_bmi_stats(struct fman_port *port,\n"
        "\t\t\t    struct fman_port_bmi_stats *out)\n"
        "{\n"
        "\tif (!port || !out || !port->bmi_regs)\n"
        "\t\treturn -EINVAL;\n"
        "\n"
        "\tif (port->port_type == FMAN_PORT_TYPE_RX) {\n"
        "\t\tstruct fman_port_rx_bmi_regs __iomem *rx = &port->bmi_regs->rx;\n"
        "\n"
        "\t\tout->rx_frames = ioread32be(&rx->fmbm_rfrc);\n"
        "\t\tout->rx_bad = ioread32be(&rx->fmbm_rfbc);\n"
        "\t\tout->rx_large = ioread32be(&rx->fmbm_rlfc);\n"
        "\t\tout->rx_filtered = ioread32be(&rx->fmbm_rffc);\n"
        "\t\tout->rx_discard = ioread32be(&rx->fmbm_rfdc);\n"
        "\t\tout->rx_dma_err = ioread32be(&rx->fmbm_rfldec);\n"
        "\t\tout->rx_out_of_buffers = ioread32be(&rx->fmbm_rodc);\n"
        "\t\treturn 0;\n"
        "\t}\n"
        "\n"
        "\tif (port->port_type == FMAN_PORT_TYPE_TX) {\n"
        "\t\tstruct fman_port_tx_bmi_regs __iomem *tx = &port->bmi_regs->tx;\n"
        "\n"
        "\t\tout->tx_frames = ioread32be(&tx->fmbm_tfrc);\n"
        "\t\tout->tx_discard = ioread32be(&tx->fmbm_tfdc);\n"
        "\t\tout->tx_len_err = ioread32be(&tx->fmbm_tfledc);\n"
        "\t\tout->tx_unsupp_fmt = ioread32be(&tx->fmbm_tfufdc);\n"
        "\t\treturn 0;\n"
        "\t}\n"
        "\n"
        "\treturn -EOPNOTSUPP;\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(fman_port_get_bmi_stats);\n",
    ),
]

DPAA_ETHTOOL_EDITS = [
    (
        "add dpaa_stats_bmi table",
        "static char dpaa_stats_hwoffload[][ETH_GSTRING_LEN] = {\n"
        "\"hw_offload_unavailable\",\n"
        "};\n"
        "\n"
        "#define DPAA_STATS_PERCPU_LEN    ARRAY_SIZE(dpaa_stats_percpu)\n"
        "#define DPAA_STATS_GLOBAL_LEN    ARRAY_SIZE(dpaa_stats_global)\n"
        "#define DPAA_STATS_XSK_LEN       ARRAY_SIZE(dpaa_stats_xsk)\n"
        "#define DPAA_STATS_HWOFFLOAD_LEN ARRAY_SIZE(dpaa_stats_hwoffload)\n",
        "static char dpaa_stats_hwoffload[][ETH_GSTRING_LEN] = {\n"
        "\"hw_offload_unavailable\",\n"
        "};\n"
        "\n"
        "/* F-345: FMan BMI per-port hardware RX/TX counters */\n"
        "static const char dpaa_stats_bmi[][ETH_GSTRING_LEN] = {\n"
        "\t\"bmi_rx_frames\",\n"
        "\t\"bmi_rx_bad\",\n"
        "\t\"bmi_rx_large\",\n"
        "\t\"bmi_rx_filtered\",\n"
        "\t\"bmi_rx_discard\",\n"
        "\t\"bmi_rx_dma_err\",\n"
        "\t\"bmi_rx_out_of_buffers\",\n"
        "\t\"bmi_tx_frames\",\n"
        "\t\"bmi_tx_discard\",\n"
        "};\n"
        "\n"
        "#define DPAA_STATS_PERCPU_LEN    ARRAY_SIZE(dpaa_stats_percpu)\n"
        "#define DPAA_STATS_GLOBAL_LEN    ARRAY_SIZE(dpaa_stats_global)\n"
        "#define DPAA_STATS_XSK_LEN       ARRAY_SIZE(dpaa_stats_xsk)\n"
        "#define DPAA_STATS_HWOFFLOAD_LEN ARRAY_SIZE(dpaa_stats_hwoffload)\n"
        "#define DPAA_STATS_BMI_LEN       ARRAY_SIZE(dpaa_stats_bmi)\n",
    ),
    (
        "add dpaa_get_eee and dpaa_set_eee",
        "static int dpaa_set_pauseparam(struct net_device *net_dev,\n"
        "\t\t\t       struct ethtool_pauseparam *epause)\n"
        "{\n"
        "\tstruct dpaa_priv *priv = netdev_priv(net_dev);\n"
        "\tstruct mac_device *mac_dev = priv->mac_dev;\n"
        "\n"
        "\treturn phylink_ethtool_set_pauseparam(mac_dev->phylink, epause);\n"
        "}\n",
        "static int dpaa_set_pauseparam(struct net_device *net_dev,\n"
        "\t\t\t       struct ethtool_pauseparam *epause)\n"
        "{\n"
        "\tstruct dpaa_priv *priv = netdev_priv(net_dev);\n"
        "\tstruct mac_device *mac_dev = priv->mac_dev;\n"
        "\n"
        "\treturn phylink_ethtool_set_pauseparam(mac_dev->phylink, epause);\n"
        "}\n"
        "\n"
        "static int dpaa_get_eee(struct net_device *net_dev, struct ethtool_keee *eee)\n"
        "{\n"
        "\tstruct dpaa_priv *priv = netdev_priv(net_dev);\n"
        "\tstruct mac_device *mac_dev = priv->mac_dev;\n"
        "\n"
        "\tif (!mac_dev || !mac_dev->phylink)\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\treturn phylink_ethtool_get_eee(mac_dev->phylink, eee);\n"
        "}\n"
        "\n"
        "static int dpaa_set_eee(struct net_device *net_dev, struct ethtool_keee *eee)\n"
        "{\n"
        "\tstruct dpaa_priv *priv = netdev_priv(net_dev);\n"
        "\tstruct mac_device *mac_dev = priv->mac_dev;\n"
        "\n"
        "\tif (!mac_dev || !mac_dev->phylink)\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\treturn phylink_ethtool_set_eee(mac_dev->phylink, eee);\n"
        "}\n",
    ),
    (
        "include DPAA_STATS_BMI_LEN in dpaa_get_sset_count",
        "total_stats = num_stats * (DPAA_STATS_PERCPU_LEN + 1) +\n"
        "DPAA_STATS_GLOBAL_LEN + DPAA_STATS_XSK_LEN +\n"
        "DPAA_STATS_HWOFFLOAD_LEN;\n",
        "total_stats = num_stats * (DPAA_STATS_PERCPU_LEN + 1) +\n"
        "DPAA_STATS_GLOBAL_LEN + DPAA_STATS_XSK_LEN +\n"
        "DPAA_STATS_HWOFFLOAD_LEN + DPAA_STATS_BMI_LEN;\n",
    ),
    (
        "populate BMI stats in dpaa_get_ethtool_stats",
        "{\n"
        "const u64 *hwoff_src = &priv->hw_offload_unavailable;\n"
        "\n"
        "for (i = 0; i < DPAA_STATS_HWOFFLOAD_LEN; i++)\n"
        "data[offset++] = hwoff_src[i];\n"
        "}\n"
        "}\n",
        "{\n"
        "const u64 *hwoff_src = &priv->hw_offload_unavailable;\n"
        "\n"
        "for (i = 0; i < DPAA_STATS_HWOFFLOAD_LEN; i++)\n"
        "data[offset++] = hwoff_src[i];\n"
        "}\n"
        "\t{\n"
        "\t\tstruct fman_port_bmi_stats bmi = {};\n"
        "\n"
        "\t\tif (priv->mac_dev) {\n"
        "\t\t\tfman_port_get_bmi_stats(priv->mac_dev->port[0], &bmi);\n"
        "\t\t\tfman_port_get_bmi_stats(priv->mac_dev->port[1], &bmi);\n"
        "\t\t}\n"
        "\t\tdata[offset++] = bmi.rx_frames;\n"
        "\t\tdata[offset++] = bmi.rx_bad;\n"
        "\t\tdata[offset++] = bmi.rx_large;\n"
        "\t\tdata[offset++] = bmi.rx_filtered;\n"
        "\t\tdata[offset++] = bmi.rx_discard;\n"
        "\t\tdata[offset++] = bmi.rx_dma_err;\n"
        "\t\tdata[offset++] = bmi.rx_out_of_buffers;\n"
        "\t\tdata[offset++] = bmi.tx_frames;\n"
        "\t\tdata[offset++] = bmi.tx_discard;\n"
        "\t}\n"
        "}\n",
    ),
    (
        "emit BMI stat names in dpaa_get_strings",
        "for (i = 0; i < DPAA_STATS_HWOFFLOAD_LEN; i++)\n"
        "ethtool_puts(&data, dpaa_stats_hwoffload[i]);\n"
        "}\n",
        "for (i = 0; i < DPAA_STATS_HWOFFLOAD_LEN; i++)\n"
        "ethtool_puts(&data, dpaa_stats_hwoffload[i]);\n"
        "\tfor (i = 0; i < DPAA_STATS_BMI_LEN; i++)\n"
        "\t\tethtool_puts(&data, dpaa_stats_bmi[i]);\n"
        "}\n",
    ),
    (
        "wire .get_eee and .set_eee in dpaa_ethtool_ops",
        "\t.get_pauseparam = dpaa_get_pauseparam,\n"
        "\t.set_pauseparam = dpaa_set_pauseparam,\n",
        "\t.get_pauseparam = dpaa_get_pauseparam,\n"
        "\t.set_pauseparam = dpaa_set_pauseparam,\n"
        "\t.get_eee = dpaa_get_eee,\n"
        "\t.set_eee = dpaa_set_eee,\n",
    ),
]


def apply_one(path: str, edits: list[tuple[str, str, str]]) -> None:
    try:
        with open(path) as f:
            s = f.read()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {path} not found")
        sys.exit(1)

    if MARK in s:
        for name, _old, new in edits:
            if new not in s:
                print(f"### {MARK}: FATAL: marker present in {path} but '{name}' missing")
                sys.exit(1)
        print(f"### {MARK}: {path} already applied")
        return

    for name, old, new in edits:
        n = s.count(old)
        if n != 1:
            print(f"### {MARK}: FATAL: '{name}' in {path} matched {n} times (expected 1)")
            sys.exit(1)
        s = s.replace(old, new, 1)

    with open(path, "w") as f:
        f.write(s)
    print(f"### {MARK}: applied {len(edits)} edit(s) to {path}")


def main() -> None:
    apply_one(FMAN_C, FMAN_EDITS)
    apply_one(FMAN_PORT_H, FMAN_PORT_H_EDITS)
    apply_one(FMAN_PORT_C, FMAN_PORT_C_EDITS)
    apply_one(DPAA_ETHTOOL_C, DPAA_ETHTOOL_EDITS)


if __name__ == "__main__":
    main()
