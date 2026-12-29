"""F-353: passive dpaa per-cause drop counters (/sys/class/net/<if>/dpaa_counters).

Adds the FMBM_RSTC/FMBM_TSTC[EN] state to the F-345 BMI statistics snapshot
and a 0444 sysfs attribute that prints the free-running FMan BMI port
counters plus the dpaa per-CPU RX-error and ERN sums. The read path only
does ioread32be() of BMI counter registers and plain loads of per-CPU u64s:
no register write, no QMan management command and no driver state reset,
unlike dpaa_get_ethtool_stats(). Spec: specs/frontier-drop-telemetry.md.
"""

import sys
from pathlib import Path

MARK = "F-353"
PORT = Path("drivers/net/ethernet/freescale/fman/fman_port.c")
PORT_H = Path("drivers/net/ethernet/freescale/fman/fman_port.h")
SYSFS = Path("drivers/net/ethernet/freescale/dpaa/dpaa_eth_sysfs.c")

SHOW = """
/* F-353: passive per-cause drop counters, one "name value" line each.
 * fmbm_* are the raw free-running FMan BMI port registers (RM 5.5.4.5/6:
 * R/W, never cleared on read, wrap at 0xFFFF_FFFF, count only while
 * FMBM_RSTC/FMBM_TSTC[EN] is set); rx_err_* and ern_* are u64 sums of the
 * dpaa per-CPU counters. Reading has no side effect.
 */
static ssize_t dpaa_counters_emit(char *buf, ssize_t len, const char *name,
\t\t\t\t  u64 val)
{
\treturn len + sysfs_emit_at(buf, len, "%s %llu\\n", name,
\t\t\t\t  (unsigned long long)val);
}

static ssize_t dpaa_eth_show_counters(struct device *dev,
\t\t\t\t      struct device_attribute *attr, char *buf)
{
\tstruct dpaa_priv *priv = netdev_priv(to_net_dev(dev));
\tstruct mac_device *mac_dev = priv->mac_dev;
\tstruct fman_port_bmi_stats rx = {}, tx = {};
\tstruct dpaa_rx_errors rxe = {};
\tstruct dpaa_ern_cnt ern = {};
\tbool have_rx = false, have_tx = false;
\tssize_t len = 0;
\tint cpu;

\tif (mac_dev) {
\t\thave_rx = !fman_port_get_bmi_stats(mac_dev->port[RX], &rx);
\t\thave_tx = !fman_port_get_bmi_stats(mac_dev->port[TX], &tx);
\t}

\tfor_each_possible_cpu(cpu) {
\t\tconst struct dpaa_percpu_priv *pc = per_cpu_ptr(priv->percpu_priv, cpu);

\t\trxe.dme += pc->rx_errors.dme;
\t\trxe.fpe += pc->rx_errors.fpe;
\t\trxe.fse += pc->rx_errors.fse;
\t\trxe.phe += pc->rx_errors.phe;
\t\tern.cg_tdrop += pc->ern_cnt.cg_tdrop;
\t\tern.wred += pc->ern_cnt.wred;
\t\tern.err_cond += pc->ern_cnt.err_cond;
\t\tern.early_window += pc->ern_cnt.early_window;
\t\tern.late_window += pc->ern_cnt.late_window;
\t\tern.fq_tdrop += pc->ern_cnt.fq_tdrop;
\t\tern.fq_retired += pc->ern_cnt.fq_retired;
\t\tern.orp_zero += pc->ern_cnt.orp_zero;
\t}

\tif (have_rx) {
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_rstc_en", rx.rx_stats_en);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_rfrc", rx.rx_frames);
\t\t/* Manual FMBM_RBFC; the kernel register struct calls it fmbm_rfbc. */
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_rbfc", rx.rx_bad);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_rlfc", rx.rx_large);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_rffc", rx.rx_filtered);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_rfdc", rx.rx_discard);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_rfldec", rx.rx_dma_err);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_rodc", rx.rx_out_of_buffers);
\t}
\tif (have_tx) {
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_tstc_en", tx.tx_stats_en);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_tfrc", tx.tx_frames);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_tfdc", tx.tx_discard);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_tfledc", tx.tx_len_err);
\t\tlen = dpaa_counters_emit(buf, len, "fmbm_tfufdc", tx.tx_unsupp_fmt);
\t}
\tlen = dpaa_counters_emit(buf, len, "rx_err_dme", rxe.dme);
\tlen = dpaa_counters_emit(buf, len, "rx_err_fpe", rxe.fpe);
\tlen = dpaa_counters_emit(buf, len, "rx_err_fse", rxe.fse);
\tlen = dpaa_counters_emit(buf, len, "rx_err_phe", rxe.phe);
\tlen = dpaa_counters_emit(buf, len, "ern_cg_tdrop", ern.cg_tdrop);
\tlen = dpaa_counters_emit(buf, len, "ern_wred", ern.wred);
\tlen = dpaa_counters_emit(buf, len, "ern_err_cond", ern.err_cond);
\tlen = dpaa_counters_emit(buf, len, "ern_early_window", ern.early_window);
\tlen = dpaa_counters_emit(buf, len, "ern_late_window", ern.late_window);
\tlen = dpaa_counters_emit(buf, len, "ern_fq_tdrop", ern.fq_tdrop);
\tlen = dpaa_counters_emit(buf, len, "ern_fq_retired", ern.fq_retired);
\tlen = dpaa_counters_emit(buf, len, "ern_orp_zero", ern.orp_zero);
\treturn len;
}
"""

EDITS = {
    PORT_H: (
        ("\tu32 tx_unsupp_fmt;\n};\n",
         ("\tu32 tx_unsupp_fmt;\n"
         "\t/* F-353: FMBM_RSTC/FMBM_TSTC[EN]; counters are frozen while clear */\n"
         "\tbool rx_stats_en;\n\tbool tx_stats_en;\n};\n"),
         "stats-enable flags in the BMI snapshot"),
    ),
    PORT: (
        ("\t\tout->rx_out_of_buffers = ioread32be(&rx->fmbm_rodc);\n",
         ("\t\tout->rx_out_of_buffers = ioread32be(&rx->fmbm_rodc);\n"
         "\t\t/* F-353 */\n"
         "\t\tout->rx_stats_en = !!(ioread32be(&rx->fmbm_rstc) & FMBM_RSTC_EN);\n"),
         "read FMBM_RSTC[EN]"),
        ("\t\tout->tx_unsupp_fmt = ioread32be(&tx->fmbm_tfufdc);\n",
         ("\t\tout->tx_unsupp_fmt = ioread32be(&tx->fmbm_tfufdc);\n"
         "\t\t/* F-353: TSTC[EN] is the same bit 0 as RSTC[EN] */\n"
         "\t\tout->tx_stats_en = !!(ioread32be(&tx->fmbm_tstc) & FMBM_RSTC_EN);\n"),
         "read FMBM_TSTC[EN]"),
    ),
    SYSFS: (
        ("\nstatic struct device_attribute dpaa_eth_attrs[] = {\n",
         SHOW + "\nstatic struct device_attribute dpaa_eth_attrs[] = {\n",
         "dpaa_counters show()"),
        ("\t__ATTR(bpids, 0444, dpaa_eth_show_bpids, NULL),\n",
         ("\t__ATTR(bpids, 0444, dpaa_eth_show_bpids, NULL),\n"
         "\t__ATTR(dpaa_counters, 0444, dpaa_eth_show_counters, NULL),\t/* F-353 */\n"),
         "register dpaa_counters"),
    ),
}


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise ValueError(f"{label}: expected one anchor, found {count}")
    return source.replace(old, new, 1)


def apply(root: Path) -> None:
    sources = {rel: (root / rel).read_text() for rel in EDITS}
    if all(MARK in text for text in sources.values()):
        print(f"### {MARK}: already applied")
        return
    if any(MARK in text for text in sources.values()):
        raise ValueError(f"partial {MARK} application detected")
    for rel, changes in EDITS.items():
        for old, new, label in changes:
            sources[rel] = replace_once(sources[rel], old, new, f"{rel.name}: {label}")
    for rel, text in sources.items():
        (root / rel).write_text(text)
    print(f"### {MARK}: passive dpaa_counters sysfs export applied")


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
    except (FileNotFoundError, ValueError) as exc:
        print(f"### {MARK}: FATAL: {exc}", file=sys.stderr)
        sys.exit(1)
