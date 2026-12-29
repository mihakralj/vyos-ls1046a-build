"""F-356: W4-2 opt-in FE workspace recovery from the owned allocation.

Patch 0163 derived the pool as (index - tnums * 512) & ~0xff, which is
256 bytes late on the board layout (index 0x56500, pool 0x54400). F-291
replaced it with a cold-boot refusal. This fixup keeps that refusal as the
default and, only with fsl_dpaa_fman.fe_port_recover=1, implements
specs/w4-port-recovery-spec.md: ownership from the gen_pool record and the
live +0x54/index, a read-only applicability check (FMFP_EXTC INV0, the
INV0 fault latch, FMFP_PSn and FMFP_TSn STL, +0x58 non-zero), RX stop with
the F-274 BSY drain, the F-310 INV0+HC barrier, a stall rescan, then the
W1-W5 writes with full readback. A readback mismatch leaves RX stopped and
the port faulted. "deplete <port>" on the fe_recover debugfs node is the
lab-only D3 injection (+0x58 = 1 on an owned, healthy port).

fman.c/h gain read-only FMFP_PSn/FMFP_TSn accessors; fman_port.c/h gain
fman_port_rx_enabled().
"""

import sys
from pathlib import Path

MARK = "F-356"
FMAN_DIR = Path("drivers/net/ethernet/freescale/fman")
PCD = FMAN_DIR / "fman_pcd.c"
FMAN_C = FMAN_DIR / "fman.c"
FMAN_H = FMAN_DIR / "fman.h"
PORT_C = FMAN_DIR / "fman_port.c"
PORT_H = FMAN_DIR / "fman_port.h"

INCLUDE_OLD = "#include <linux/module.h>\n"
INCLUDE_NEW = INCLUDE_OLD + "#include <linux/rtnetlink.h>\t/* F-356 */\n"

RECOVERY_DISABLED = """\
/* F-291: recovery disabled until workspace ownership and quiescence are proven. */
int fman_pcd_port_recover(struct fman_pcd *pcd, u8 port_id)
{
\tif (!pcd || port_id < 0x08 || port_id >= 0x28)
\t\treturn -EINVAL;
\tpr_warn_ratelimited("fman_pcd: FE recovery disabled for port 0x%02x; cold boot required\\n",
\t\t\t    port_id);
\treturn -EOPNOTSUPP;
}
"""

RECOVERY_OPT_IN = """\
/*
 * F-356 (W4-2, specs/w4-port-recovery-spec.md): FE workspace recovery is
 * off by default and then keeps the F-291 cold-boot refusal with no
 * hardware access. Port stop plus INV0 quiescence is not board-proven yet.
 */
static bool fman_pcd_fe_port_recover_enable;
module_param_named(fe_port_recover, fman_pcd_fe_port_recover_enable, bool, 0600);
MODULE_PARM_DESC(fe_port_recover,
\t\t "Lab only: allow debugfs FE workspace recovery (W4-2); 0=refuse, cold boot required.");

#define FMAN_FPM_EXTC_INV0\t0x80000000U\t/* RM 5.7.3.14 bit 0 */
#define FMAN_FPM_PS_STL\t\t0x00800000U\t/* RM 5.7.3.25 FMFP_PSn bit 8 */
#define FMAN_FPM_TS_STL\t\t0x02000000U\t/* RM 5.7.3.38 FMFP_TSn bit 6 */
#define FMAN_FPM_TNUMS\t\t128

struct fman_pcd_fe_recover_ws {
\tstruct fman_port *port;
\tvoid __iomem *page_v;
\tvoid __iomem *mgmt_v;
\tvoid __iomem *pool_v;
\tunsigned long pool_off;
\tunsigned long mgmt_off;
\tu8 tnums;
};

/*
 * Spec 3.2: bind the bytes to be written to this port's own allocation and
 * to the pointer the microcode reads. Offsets come from the arm-time record,
 * never from silicon. -EINVAL: the record does not prove ownership;
 * -ESTALE: the live +0x54 or index no longer names the owned allocation.
 * Caller holds fe_lock; nothing is written.
 */
static int fman_pcd_fe_recover_own(struct fman_pcd *pcd, u8 port_id,
\t\t\t\t   struct fman_pcd_fe_recover_ws *ws)
{
\tstruct fman_pcd_fe_port *fp;
\tstruct muram_info *muram;
\tsize_t pool_size;
\tunsigned long pool;
\tu32 params_off;

\tif (test_bit(port_id, pcd->fe_port_faulted) ||
\t    !test_bit(port_id, pcd->fe_port_armed))
\t\treturn -EINVAL;
\tfp = fman_pcd_fe_port_find(pcd, port_id);
\tif (!fp)
\t\treturn -EINVAL;
\tmuram = fman_get_muram(fman_pcd_get_fman(pcd));
\tws->port = fman_port_lookup_rx(fman_pcd_get_fman(pcd), port_id);
\tif (!muram || !ws->port)
\t\treturn -ENODEV;
\tparams_off = fman_port_get_params_page(ws->port);
\tws->tnums = fman_port_get_total_tnums(ws->port);
\tpool_size = (size_t)ws->tnums * FMAN_PCD_BMI_FIFO_UNITS * 2;
\tif (!params_off || !pcd->muram_pool || !ws->tnums ||
\t    !gen_pool_has_addr(pcd->muram_pool, params_off,
\t\t\t       FMAN_PCD_FE_PARAMS_PAGE_SIZE) ||
\t    !gen_pool_has_addr(pcd->muram_pool, fp->mgmt_off, fp->mgmt_size) ||
\t    !gen_pool_has_addr(pcd->muram_pool, fp->pool_raw_off,
\t\t\t       fp->pool_raw_size) ||
\t    fp->mgmt_size != 5 + (size_t)ws->tnums ||
\t    fp->pool_raw_size != pool_size + FMAN_PCD_BMI_FIFO_UNITS)
\t\treturn -EINVAL;
\tws->page_v = (void __iomem *)(void *)fman_muram_offset_to_vbase(muram, params_off);
\tws->mgmt_v = (void __iomem *)(void *)fman_muram_offset_to_vbase(muram, fp->mgmt_off);
\tif (!ws->page_v || !ws->mgmt_v)
\t\treturn -ENODEV;
\tif (!fp->mgmt_off ||
\t    ioread32be((u8 __iomem *)ws->page_v + FMAN_PP_FE_MGMT_IDX_OFF) != fp->mgmt_off)
\t\treturn -ESTALE;
\tpool = ioread32be(ws->mgmt_v) & 0xFFFFFFUL;
\tif (!pool || pool != ALIGN(fp->pool_raw_off, FMAN_PCD_BMI_FIFO_UNITS))
\t\treturn -ESTALE;
\tif (pool + pool_size > fp->pool_raw_off + fp->pool_raw_size)
\t\treturn -EINVAL;
\tws->pool_v = (void __iomem *)(void *)fman_muram_offset_to_vbase(muram, pool);
\tif (!ws->pool_v)
\t\treturn -ENODEV;
\tws->pool_off = pool;
\tws->mgmt_off = fp->mgmt_off;
\treturn 0;
}

/*
 * Spec 4.1 A1-A4, read-only: exclude the FMan-wide wedge class, which no
 * per-port rewrite can clear. FMFP_DRA is a write, so a stalled task cannot
 * be attributed to a port; any stalled task refuses (decision D2).
 */
static int fman_pcd_fe_recover_wedged(struct fman *fman, u8 port_id,
\t\t\t\t      bool check_extc)
{
\tunsigned int n;

\tif (fman_fpm_inv0_faulted(fman))
\t\treturn -EHOSTDOWN;
\tif (check_extc && (fman_get_fpm_extc(fman) & FMAN_FPM_EXTC_INV0))
\t\treturn -EHOSTDOWN;
\tif (fman_get_fpm_port_status(fman, port_id) & FMAN_FPM_PS_STL)
\t\treturn -EHOSTDOWN;
\tfor (n = 0; n < FMAN_FPM_TNUMS; n++)
\t\tif (fman_get_fpm_task_status(fman, n) & FMAN_FPM_TS_STL)
\t\t\treturn -EHOSTDOWN;
\treturn 0;
}

static bool fman_pcd_fe_port_recover_verify(const struct fman_pcd_fe_recover_ws *ws)
{
\tsize_t pool_size = (size_t)ws->tnums * FMAN_PCD_BMI_FIFO_UNITS * 2;
\tsize_t off;
\tu8 i;

\tfor (off = 0; off < pool_size; off++)
\t\tif (ioread8((u8 __iomem *)ws->pool_v + off))
\t\t\treturn false;
\tif (ioread32be(ws->mgmt_v) != (0x04000000U | (u32)ws->pool_off))
\t\treturn false;
\tfor (i = 0; i < ws->tnums; i++)
\t\tif (ioread8((u8 __iomem *)ws->mgmt_v + 4 + i) != i)
\t\t\treturn false;
\tif (ioread8((u8 __iomem *)ws->mgmt_v + 4 + ws->tnums) != 0xFF)
\t\treturn false;
\treturn !ioread32be((u8 __iomem *)ws->page_v + FMAN_PP_FE_DEPL_CNT_OFF) &&
\t       ioread32be((u8 __iomem *)ws->page_v + FMAN_PP_FE_MGMT_IDX_OFF) == ws->mgmt_off;
}

/*
 * Spec 4.2 / 6: ownership, applicability, RX stop with FMBM_RST.BSY drain
 * (F-274), INV0+HC barrier (F-310), stall rescan, then W1-W5 and a full
 * readback. Before W1 every failure leaves the port as found; after W1 a
 * mismatch latches the port faulted with RX stopped until a cold boot.
 */
int fman_pcd_port_recover(struct fman_pcd *pcd, u8 port_id)
{
\tstruct fman_pcd_fe_recover_ws ws = {};
\tstruct fman *fman;
\tu32 depl, cursor;
\tu8 i;
\tint err;

\tif (!pcd || port_id < 0x08 || port_id >= 0x28)
\t\treturn -EINVAL;
\tif (!READ_ONCE(fman_pcd_fe_port_recover_enable)) {
\t\tpr_warn_ratelimited("fman_pcd: FE recovery disabled for port 0x%02x; cold boot required\\n",
\t\t\t\t    port_id);
\t\treturn -EOPNOTSUPP;
\t}
\tfman = fman_pcd_get_fman(pcd);

\t/* Everyone else who stops or starts a port (open, stop, margin reprogram,
\t * AF_XDP) holds RTNL; nothing takes it under fe_lock. */
\trtnl_lock();
\tmutex_lock(&pcd->fe_lock);
\terr = fman_pcd_fe_recover_own(pcd, port_id, &ws);
\tif (err) {
\t\tpr_warn("fman_pcd: FE port 0x%02x recovery refused: workspace not proven owned (%d)\\n",
\t\t\tport_id, err);
\t\tgoto out;
\t}
\tdepl = ioread32be((u8 __iomem *)ws.page_v + FMAN_PP_FE_DEPL_CNT_OFF);
\tcursor = ioread8(ws.mgmt_v);
\terr = fman_pcd_fe_recover_wedged(fman, port_id, true);
\tif (!err && !depl)
\t\terr = -ENODATA;
\tpr_info("fman_pcd: FE port 0x%02x recovery check: extc 0x%08x ps 0x%08x depl %u cursor 0x%02x (%d)\\n",
\t\tport_id, fman_get_fpm_extc(fman),
\t\tfman_get_fpm_port_status(fman, port_id), depl, cursor, err);
\tif (err)
\t\tgoto out;
\tif (!fman_port_rx_enabled(ws.port)) {
\t\terr = -ENETDOWN;
\t\tgoto out;
\t}

\t/* F-274: -EBUSY means a task may still be in flight; write nothing. */
\terr = fman_port_disable(ws.port);
\tif (!err)
\t\terr = fman_pcd_fe_teardown_sync(pcd);
\tif (!err)
\t\terr = fman_pcd_fe_recover_wedged(fman, port_id, false);
\tif (err) {
\t\tfman_port_enable(ws.port);
\t\tpr_err("fman_pcd: FE port 0x%02x recovery not quiescent (%d); workspace untouched\\n",
\t\t       port_id, err);
\t\tgoto out;
\t}

\tmemset_io(ws.pool_v, 0, (size_t)ws.tnums * FMAN_PCD_BMI_FIFO_UNITS * 2);
\tiowrite32be((u32)ws.pool_off, ws.mgmt_v);
\tiowrite8(4, ws.mgmt_v);
\tfor (i = 0; i < ws.tnums; i++)
\t\tiowrite8(i, (u8 __iomem *)ws.mgmt_v + 4 + i);
\tiowrite8(0xFF, (u8 __iomem *)ws.mgmt_v + 4 + ws.tnums);
\tiowrite32be(0, (u8 __iomem *)ws.page_v + FMAN_PP_FE_DEPL_CNT_OFF);
\tif (!fman_pcd_fe_port_recover_verify(&ws)) {
\t\tset_bit(port_id, pcd->fe_port_faulted);
\t\tpr_err("fman_pcd: FE port 0x%02x recovery readback failed; RX left stopped\\n",
\t\t       port_id);
\t\terr = -EIO;
\t\tgoto out;
\t}
\terr = fman_port_enable(ws.port);
\tif (err)
\t\tset_bit(port_id, pcd->fe_port_faulted);
\telse
\t\tpr_info("fman_pcd: FE port 0x%02x workspace recovered (pool 0x%lx, %u slots)\\n",
\t\t\tport_id, ws.pool_off, ws.tnums);
out:
\tmutex_unlock(&pcd->fe_lock);
\trtnl_unlock();
\treturn err;
}

/*
 * Spec D3, lab only: mark one owned, healthy port as depleted (+0x58 = 1)
 * so the recovery path can be exercised without a flood. Proves only the
 * recovery path, not recovery from real exhaustion.
 */
static int fman_pcd_port_recover_inject(struct fman_pcd *pcd, u8 port_id)
{
\tstruct fman_pcd_fe_recover_ws ws = {};
\tvoid __iomem *depl_v;
\tint err;

\tif (!pcd || port_id < 0x08 || port_id >= 0x28)
\t\treturn -EINVAL;
\tif (!READ_ONCE(fman_pcd_fe_port_recover_enable))
\t\treturn -EOPNOTSUPP;
\tmutex_lock(&pcd->fe_lock);
\terr = fman_pcd_fe_recover_own(pcd, port_id, &ws);
\tif (err)
\t\tgoto out;
\tdepl_v = (u8 __iomem *)ws.page_v + FMAN_PP_FE_DEPL_CNT_OFF;
\tif (ioread32be(depl_v)) {
\t\terr = -EEXIST;
\t\tgoto out;
\t}
\tiowrite32be(1, depl_v);
\terr = ioread32be(depl_v) ? 0 : -EIO;
\tpr_warn("fman_pcd: FE port 0x%02x lab depletion injected (%d)\\n", port_id, err);
out:
\tmutex_unlock(&pcd->fe_lock);
\treturn err;
}
"""

DEBUGFS_OLD = """\
\tchar buf[8];
\tu8   port_id;
\tint  ret;

\tif (!len || len >= sizeof(buf))
\t\treturn -EINVAL;
\tif (copy_from_user(buf, ubuf, len))
\t\treturn -EFAULT;
\tbuf[len] = '\\0';
\tif (kstrtou8(buf, 0, &port_id))
\t\treturn -EINVAL;
\tret = fman_pcd_port_recover(pcd, port_id);
\treturn ret ? ret : (ssize_t)len;
"""

DEBUGFS_NEW = """\
\tchar buf[24];
\tconst char *arg = buf;
\tbool deplete = false;
\tu8   port_id;
\tint  ret;

\tif (!len || len >= sizeof(buf))
\t\treturn -EINVAL;
\tif (copy_from_user(buf, ubuf, len))
\t\treturn -EFAULT;
\tbuf[len] = '\\0';
\t/* F-356: "deplete <port>" is the lab-only D3 depletion injection. */
\tif (!strncmp(buf, "deplete ", 8)) {
\t\tdeplete = true;
\t\targ = buf + 8;
\t}
\tif (kstrtou8(arg, 0, &port_id))
\t\treturn -EINVAL;
\tret = deplete ? fman_pcd_port_recover_inject(pcd, port_id) :
\t\t\t fman_pcd_port_recover(pcd, port_id);
\treturn ret ? ret : (ssize_t)len;
"""

FMAN_C_ANCHOR = "EXPORT_SYMBOL_GPL(fman_fpm_inv0_faulted);\n"
FMAN_C_NEW = FMAN_C_ANCHOR + """
/* F-356: read-only FPM stall status for the W4-2 applicability check
 * (RM 5.7.3.25 FMFP_PSn, 5.7.3.38 FMFP_TSn). An index out of range reads
 * as all ones, which callers treat as stalled. */
u32 fman_get_fpm_port_status(struct fman *fman, u8 port_id)
{
\tif (!fman || port_id >= ARRAY_SIZE(fman->fpm_regs->fmfp_ps))
\t\treturn U32_MAX;
\treturn ioread32be(&fman->fpm_regs->fmfp_ps[port_id]);
}
EXPORT_SYMBOL_GPL(fman_get_fpm_port_status);

u32 fman_get_fpm_task_status(struct fman *fman, u8 tnum)
{
\tif (!fman || tnum >= ARRAY_SIZE(fman->fpm_regs->fmfp_ts))
\t\treturn U32_MAX;
\treturn ioread32be(&fman->fpm_regs->fmfp_ts[tnum]);
}
EXPORT_SYMBOL_GPL(fman_get_fpm_task_status);
"""

FMAN_H_ANCHOR = "bool fman_fpm_inv0_faulted(struct fman *fman);\n"
FMAN_H_NEW = FMAN_H_ANCHOR + """\
/* F-356 */
u32 fman_get_fpm_port_status(struct fman *fman, u8 port_id);
u32 fman_get_fpm_task_status(struct fman *fman, u8 tnum);
"""

PORT_C_ANCHOR = "EXPORT_SYMBOL_GPL(fman_port_get_total_tnums);\n"
PORT_C_NEW = PORT_C_ANCHOR + """
/* F-356: FMBM_RCFG[EN] of an RX port; W4-2 never enables a stopped port. */
bool fman_port_rx_enabled(struct fman_port *port)
{
\tif (!port || port->port_type != FMAN_PORT_TYPE_RX || !port->bmi_regs)
\t\treturn false;
\treturn !!(ioread32be(&port->bmi_regs->rx.fmbm_rcfg) & BMI_PORT_CFG_EN);
}
EXPORT_SYMBOL_GPL(fman_port_rx_enabled);
"""

PORT_H_ANCHOR = "u8 fman_port_get_total_tnums(struct fman_port *port);\n"
PORT_H_NEW = PORT_H_ANCHOR + "bool fman_port_rx_enabled(struct fman_port *port);\t/* F-356 */\n"


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise ValueError(f"{label}: expected one anchor, found {count}")
    return source.replace(old, new, 1)


def transform_recover(source: str) -> str:
    """fman_pcd.c recovery body only; used by the synthetic host tests."""
    return replace_once(source, RECOVERY_DISABLED, RECOVERY_OPT_IN,
                        "fman_pcd.c: F-291 recovery refusal")


EDITS = {
    FMAN_C: ((FMAN_C_ANCHOR, FMAN_C_NEW, "FPM status accessors"),),
    FMAN_H: ((FMAN_H_ANCHOR, FMAN_H_NEW, "FPM status prototypes"),),
    PORT_C: ((PORT_C_ANCHOR, PORT_C_NEW, "fman_port_rx_enabled()"),),
    PORT_H: ((PORT_H_ANCHOR, PORT_H_NEW, "fman_port_rx_enabled prototype"),),
}


def apply(root: Path) -> None:
    rels = [PCD, *EDITS]
    sources = {rel: (root / rel).read_text() for rel in rels}
    if all(MARK in text for text in sources.values()):
        print(f"### {MARK}: already applied")
        return
    if any(MARK in text for text in sources.values()):
        raise ValueError(f"partial {MARK} application detected")
    sources[PCD] = transform_recover(sources[PCD])
    sources[PCD] = replace_once(sources[PCD], INCLUDE_OLD, INCLUDE_NEW,
                                "fman_pcd.c: rtnetlink.h include")
    sources[PCD] = replace_once(sources[PCD], DEBUGFS_OLD, DEBUGFS_NEW,
                                "fman_pcd.c: fe_recover debugfs write")
    for rel, changes in EDITS.items():
        for old, new, label in changes:
            sources[rel] = replace_once(sources[rel], old, new, f"{rel.name}: {label}")
    for rel, text in sources.items():
        (root / rel).write_text(text)
    print(f"### {MARK}: opt-in FE workspace recovery (default off) applied")


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
    except (FileNotFoundError, ValueError) as exc:
        print(f"### {MARK}: FATAL: {exc}", file=sys.stderr)
        sys.exit(1)
