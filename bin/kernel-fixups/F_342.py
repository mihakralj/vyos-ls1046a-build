"""F-342 (W1-6a outbound IPsec post-SEC fragmentation):

1. include/linux/fsl/fman_pcd.h:
   - FMAN_PCD_VLANF_FRAG_DISABLE (1u << 5): on L2/TX records with egress_mtu,
     keeps 05 PREEMPTIVE_CHECKS (TX_VALIDATE | DFBIT_HONOR) for DF=1 PMTUD
     while setting NXP FRAG_DISABLE (0x08 << 24) in ENQUEUE_PKT.word2 so FMan
     does not fragment DF=0 packets before CAAM SEC.
   - FMAN_PCD_VLANF_OH_FRAG (1u << 6): on bare ENQUEUE_PKT records (no L2
     rewrite, used by O/H 0x05 outbound ESP class), sets ENQUEUE_PKT.mtu =
     egress_mtu, bpid = frag_pool, word2 = fe_frag_off (FRAG_DISABLE = 0) so
     FMan fragments oversize DF=0 encrypted ESP frames after SEC.
   - Declare fman_pcd_fe_oh_start_with_class().

2. drivers/net/ethernet/freescale/fman/fman_port.c:
   - Allow FMAN_PORT_TYPE_OH in fman_port_sp_attach() and fman_port_sp_disarm()
     and propagate stop_port_hwp() timeout errors instead of writing PMDA while
     the parser failed to stop.
   - Initialize O/H HWP PMDA registers via init_hwp(port) inside
     fman_port_oh_adv_offload() while the O/H port is disabled.

3. drivers/net/ethernet/freescale/fman/fman_pcd_kg.c:
   - Widen fman_pcd_kg_port_add_class_scheme() port check from 0x08..0x27 to
     0x02..0x27 so O/H 0x05 can attach a secondary G4 class scheme (HXS 12).

4. drivers/net/ethernet/freescale/fman/fman_pcd.c:
   - Support FMAN_PCD_VLANF_FRAG_DISABLE and FMAN_PCD_VLANF_OH_FRAG in
     fman_pcd_ehash_add_key(), rejecting egress_mtu == 0xffff and MTU < 576
     for IPsec frag modes (RM 5.12 16-fragment hardware bound).
   - Allow O/H ports (0x02..0x07) in fman_pcd_fe_class_attach(),
     fman_pcd_fe_class_detach_locked(), and fman_pcd_resolve_miss_fqid().
   - Detach G4 classes in fman_pcd_fe_oh_detach() before KG disarm / port_del.
   - Add fman_pcd_fe_oh_start_with_class() to attach the O/H G4 ESP class
     while O/H 0x05 is still disabled (zero live-O/H stop_port_hwp()).

Applies after F-339. Idempotent; count-gated anchors.
"""

import sys

FMAN = "drivers/net/ethernet/freescale/fman/"
MARK = "F-342"

HDR_FLAGS_OLD = """#define FMAN_PCD_VLANF_BRIDGE\t(1u << 4)
"""
HDR_FLAGS_NEW = """#define FMAN_PCD_VLANF_BRIDGE\t(1u << 4)
/* F-342 (W1-6a): IPsec outbound LAN->SEC skips pre-SEC fragmentation
 * (word2[31:24] |= 0x08 FRAG_DISABLE) while keeping 05 DF=1 PMTUD punt. */
#define FMAN_PCD_VLANF_FRAG_DISABLE\t(1u << 5)
/* F-342 (W1-6a): O/H port outbound ESP record (bare ENQUEUE_PKT, no L2
 * rewrite) enables post-SEC hardware fragmentation to egress_mtu. */
#define FMAN_PCD_VLANF_OH_FRAG\t\t(1u << 6)
"""

HDR_DECL_OLD = """int fman_pcd_fe_oh_start(struct fman *fm, u8 hw_port_id, u32 miss_fqid, u32 *channel);
"""
HDR_DECL_NEW = """int fman_pcd_fe_oh_start(struct fman *fm, u8 hw_port_id, u32 miss_fqid, u32 *channel);
struct fman_pcd_fe_class_cfg;
int fman_pcd_fe_oh_start_with_class(struct fman *fm, u8 hw_port_id, u32 miss_fqid,
\t\t\t\t    const struct fman_pcd_fe_class_cfg *cls_cfg,
\t\t\t\t    u8 *cls_idx_out, u32 *channel);
"""

PORT_DISARM_OLD = """int fman_port_sp_disarm(struct fman_port *port, u32 hxs_slot, u32 saved_ssa)
{
\tstruct fman_port_hwp_regs __iomem *regs;

\tif (!port || port->port_type != FMAN_PORT_TYPE_RX || !port->hwp_regs ||
\t    hxs_slot >= HWP_HXS_COUNT)
\t\treturn -EINVAL;
\tregs = port->hwp_regs;

\tstop_port_hwp(port);"""

PORT_DISARM_NEW = """int fman_port_sp_disarm(struct fman_port *port, u32 hxs_slot, u32 saved_ssa)
{
\tstruct fman_port_hwp_regs __iomem *regs;
\tint err;

\tif (!port || (port->port_type != FMAN_PORT_TYPE_RX &&
\t\t      port->port_type != FMAN_PORT_TYPE_OH) ||	/* F-342 */
\t    !port->hwp_regs || hxs_slot >= HWP_HXS_COUNT)
\t\treturn -EINVAL;
\tregs = port->hwp_regs;

\terr = stop_port_hwp(port);
\tif (err) {
\t\tstart_port_hwp(port);
\t\treturn err;
\t}"""

PORT_ATTACH_OLD = """int fman_port_sp_attach(struct fman_port *port, u32 hxs_slot, u32 label,
\t\t\tu32 *saved_ssa)
{
\tstruct fman_port_hwp_regs __iomem *regs;
\tu32 old, val;

\tif (!port || port->port_type != FMAN_PORT_TYPE_RX || !port->hwp_regs ||
\t    !saved_ssa || hxs_slot >= HWP_HXS_COUNT ||
\t    (label & ~FMAN_PORT_SSA_SW_LABEL))
\t\treturn -EINVAL;
\tregs = port->hwp_regs;

\tstop_port_hwp(port);"""

PORT_ATTACH_NEW = """int fman_port_sp_attach(struct fman_port *port, u32 hxs_slot, u32 label,
\t\t\tu32 *saved_ssa)
{
\tstruct fman_port_hwp_regs __iomem *regs;
\tu32 old, val;
\tint err;

\tif (!port || (port->port_type != FMAN_PORT_TYPE_RX &&
\t\t      port->port_type != FMAN_PORT_TYPE_OH) ||	/* F-342 */
\t    !port->hwp_regs || !saved_ssa || hxs_slot >= HWP_HXS_COUNT ||
\t    (label & ~FMAN_PORT_SSA_SW_LABEL))
\t\treturn -EINVAL;
\tregs = port->hwp_regs;

\terr = stop_port_hwp(port);
\tif (err) {
\t\tstart_port_hwp(port);
\t\treturn err;
\t}"""

PORT_OH_ADV_OLD = """\t\t\tdev_err(port->dev, "F-339: O/H setting %d reads 0x%08x, not 0x%08x\\n",
\t\t\t\ti, ioread32be(set[i].reg), set[i].val);
\t\t\treturn -EIO;
\t\t}
\t}
\treturn 0;
}"""

PORT_OH_ADV_NEW = """\t\t\tdev_err(port->dev, "F-339: O/H setting %d reads 0x%08x, not 0x%08x\\n",
\t\t\t\ti, ioread32be(set[i].reg), set[i].val);
\t\t\treturn -EIO;
\t\t}
\t}
\t/* F-342: O/H init skips init_hwp(); reset PMDA SSA/LCV while disabled
\t * so subsequent HXS 12 soft-parser attach starts from clean hardware state. */
\tif (port->hwp_regs)
\t\tinit_hwp(port);
\treturn 0;
}"""

KG_ADD_OLD = """\tif (!pcd || !scheme_id_out || cc_row == 0 || cc_row > 15)
\t\treturn -EINVAL;
\tif (hw_port_id < 0x08 || hw_port_id >= 0x28)
\t\treturn -EINVAL;"""

KG_ADD_NEW = """\tif (!pcd || !scheme_id_out || cc_row == 0 || cc_row > 15)
\t\treturn -EINVAL;
\tif (hw_port_id < 0x02 || hw_port_id >= 0x28)	/* F-342: allow O/H ports */
\t\treturn -EINVAL;"""

PCD_VALIDATE_OLD = """\t/* F-262: an MTU check needs the L2/TX terminal, the frag-info block
\t * and the frag pool; refuse rather than emit 05 without them. */
\tif (vlan && vlan->egress_mtu) {
\t\tif (!(l2_dst && l2_src && eth_type) || !t->pcd->fe_frag_off)
\t\t\treturn -EOPNOTSUPP;
\t\tfrag_bpid = fman_pcd_frag_pool_bpid(t->pcd);
\t\tif (frag_bpid < 0)
\t\t\treturn frag_bpid;
\t}"""

PCD_VALIDATE_NEW = """\t/* F-342 (W1-6a): validate IPsec FRAG_DISABLE and O/H OH_FRAG flags. */
\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_FRAG_DISABLE)) {
\t\tif (!(l2_dst && l2_src && eth_type) || !vlan->egress_mtu ||
\t\t    vlan->egress_mtu < 576 || vlan->egress_mtu == 0xffff ||
\t\t    vlan->dscp_fq_map ||
\t\t    (vlan->flags & (FMAN_PCD_VLANF_BRIDGE | FMAN_PCD_VLANF_OH_FRAG)))
\t\t\treturn -EINVAL;
\t}
\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_OH_FRAG)) {
\t\tif ((l2_dst || l2_src || eth_type) || !vlan->egress_mtu ||
\t\t    vlan->egress_mtu < 576 || vlan->egress_mtu == 0xffff ||
\t\t    (nat && nat->flags) || vlan->dscp_fq_map ||
\t\t    (vlan->flags & ~FMAN_PCD_VLANF_OH_FRAG))
\t\t\treturn -EINVAL;
\t}
\t/* F-262 / F-342: an MTU check or O/H frag needs fe_frag_off and the
\t * frag pool; refuse 0xffff (EN_EHASH_DISABLE_FRAG sentinel). */
\tif (vlan && vlan->egress_mtu) {
\t\tbool oh_frag = !!(vlan->flags & FMAN_PCD_VLANF_OH_FRAG);

\t\tif (vlan->egress_mtu == 0xffff)
\t\t\treturn -EINVAL;
\t\tif ((!oh_frag && !(l2_dst && l2_src && eth_type)) ||
\t\t    !t->pcd->fe_frag_off)
\t\t\treturn -EOPNOTSUPP;
\t\tfrag_bpid = fman_pcd_frag_pool_bpid(t->pcd);
\t\tif (frag_bpid < 0)
\t\t\treturn frag_bpid;
\t}"""

PCD_SEAL_OLD = """\t\tif (pre_off) {
\t\t\tr[pre_off + 0] = (u8)(enqueue_off - pre_off);
\t\t\tr[pre_off + 1] = 0x01 | (eth_type == 0x0800 ? 0x02 : 0);
\t\t\t*(__be16 *)(r + enqueue_off + 0) =
\t\t\t\tcpu_to_be16(vlan->egress_mtu);
\t\t\t*(r + enqueue_off + 3) = (u8)frag_bpid;
\t\t\t*(__be32 *)(r + enqueue_off + 12) =
\t\t\t\tcpu_to_be32(t->pcd->fe_frag_off & 0x00ffffff);
\t\t}"""

PCD_SEAL_NEW = """\t\tif (pre_off) {
\t\t\tu32 w2 = t->pcd->fe_frag_off & 0x00ffffffU;

\t\t\tif (vlan->flags & FMAN_PCD_VLANF_FRAG_DISABLE)
\t\t\t\tw2 |= (0x08U << 24);	/* F-342: NXP FRAG_DISABLE (1<<3) */
\t\t\tr[pre_off + 0] = (u8)(enqueue_off - pre_off);
\t\t\tr[pre_off + 1] = 0x01 | (eth_type == 0x0800 ? 0x02 : 0);
\t\t\t*(__be16 *)(r + enqueue_off + 0) =
\t\t\t\tcpu_to_be16(vlan->egress_mtu);
\t\t\t*(r + enqueue_off + 3) = (u8)frag_bpid;
\t\t\t*(__be32 *)(r + enqueue_off + 12) = cpu_to_be32(w2);
\t\t} else if (vlan && (vlan->flags & FMAN_PCD_VLANF_OH_FRAG)) {
\t\t\t/* F-342: bare ENQUEUE_PKT post-SEC fragmentation on O/H 0x05. */
\t\t\t*(__be16 *)(r + enqueue_off + 0) =
\t\t\t\tcpu_to_be16(vlan->egress_mtu);
\t\t\t*(r + enqueue_off + 3) = (u8)frag_bpid;
\t\t\t*(__be32 *)(r + enqueue_off + 12) =
\t\t\t\tcpu_to_be32(t->pcd->fe_frag_off & 0x00ffffffU);
\t\t}"""

PCD_MISS_OLD = """\tport = fman_port_lookup_rx(fman, hw_port_id);
\tif (!port)
\t\treturn 0x200;"""

PCD_MISS_NEW = """\tport = hw_port_id < 0x08 ? fman_port_lookup_oh(fman, hw_port_id) :	/* F-342 */
\t\t\t\t   fman_port_lookup_rx(fman, hw_port_id);
\tif (!port)
\t\treturn 0x200;"""

PCD_DETACH_LOOKUP_OLD = """\trxport = fman_port_lookup_rx(pcd->fman, port_id);
\tmuram = fman_get_muram(pcd->fman);"""

PCD_DETACH_LOOKUP_NEW = """\trxport = port_id < 0x08 ? fman_port_lookup_oh(pcd->fman, port_id) :	/* F-342 */
\t\t\t\t  fman_port_lookup_rx(pcd->fman, port_id);
\tmuram = fman_get_muram(pcd->fman);"""

PCD_ATTACH_LOOKUP_OLD = """\tpcd = fman_get_pcd(fm);
\tmuram = fman_get_muram(fm);
\trxport = fman_port_lookup_rx(fm, hw_port_id);"""

PCD_ATTACH_LOOKUP_NEW = """\tpcd = fman_get_pcd(fm);
\tmuram = fman_get_muram(fm);
\trxport = hw_port_id < 0x08 ? fman_port_lookup_oh(fm, hw_port_id) :	/* F-342 */
\t\t\t\t     fman_port_lookup_rx(fm, hw_port_id);"""

PCD_OH_DETACH_OLD = """\tclear_bit(hw_port_id, pcd->fe_port_armed);
\terr = fman_port_set_oh_cc_base(port, 0);
\tif (!err)
\t\terr = fman_pcd_kg_oh_disarm(pcd, hw_port_id);"""

PCD_OH_DETACH_NEW = """\tclear_bit(hw_port_id, pcd->fe_port_armed);
\terr = fman_pcd_fe_class_detach_port_locked(pcd, hw_port_id);	/* F-342 */
\tif (!err)
\t\terr = fman_port_set_oh_cc_base(port, 0);
\tif (!err)
\t\terr = fman_pcd_kg_oh_disarm(pcd, hw_port_id);"""

PCD_OH_START_OLD = """int fman_pcd_fe_oh_start(struct fman *fm, u8 hw_port_id, u32 miss_fqid, u32 *channel)
{
\tstruct fman_port *port;
\tint err;

\tport = fman_port_oh_prepare(fm, hw_port_id, miss_fqid);
\tif (IS_ERR(port))
\t\treturn PTR_ERR(port);
\terr = fman_pcd_fe_oh_attach(fm, hw_port_id, miss_fqid);
\tif (err)
\t\treturn err;
\t*channel = fman_port_get_qman_channel_id(port);
\terr = fman_port_oh_adv_offload(port, (void __iomem *)
\t\t\tfman_muram_offset_to_vbase(fman_get_muram(fm),
\t\t\t\t\t\t   fman_port_get_params_page(port)));
\tif (!err)
\t\terr = fman_port_oh_enable(port, true);
\tif (err) {
\t\tfman_port_oh_enable(port, false);
\t\tfman_pcd_fe_oh_detach(fm, hw_port_id);
\t}
\treturn err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_oh_start);"""

PCD_OH_START_NEW = """int fman_pcd_fe_oh_start_with_class(struct fman *fm, u8 hw_port_id, u32 miss_fqid,
\t\t\t\t    const struct fman_pcd_fe_class_cfg *cls_cfg,
\t\t\t\t    u8 *cls_idx_out, u32 *channel)
{
\tstruct fman_port *port;
\tint err;

\tif (cls_cfg && !cls_idx_out)
\t\treturn -EINVAL;
\tif (cls_idx_out)
\t\t*cls_idx_out = 0;

\tport = fman_port_oh_prepare(fm, hw_port_id, miss_fqid);
\tif (IS_ERR(port))
\t\treturn PTR_ERR(port);
\terr = fman_pcd_fe_oh_attach(fm, hw_port_id, miss_fqid);
\tif (err)
\t\treturn err;
\t*channel = fman_port_get_qman_channel_id(port);
\terr = fman_port_oh_adv_offload(port, (void __iomem *)
\t\t\tfman_muram_offset_to_vbase(fman_get_muram(fm),
\t\t\t\t\t\t   fman_port_get_params_page(port)));
\t/* F-342: attach secondary class (e.g. G4 ESP HXS 12) while O/H is disabled. */
\tif (!err && cls_cfg && cls_idx_out)
\t\terr = fman_pcd_fe_class_attach(fm, hw_port_id, cls_cfg, cls_idx_out);
\tif (!err)
\t\terr = fman_port_oh_enable(port, true);
\tif (err) {
\t\tfman_port_oh_enable(port, false);
\t\tfman_pcd_fe_oh_detach(fm, hw_port_id);
\t\tif (cls_idx_out)
\t\t\t*cls_idx_out = 0;
\t}
\treturn err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_oh_start_with_class);

int fman_pcd_fe_oh_start(struct fman *fm, u8 hw_port_id, u32 miss_fqid, u32 *channel)
{
\treturn fman_pcd_fe_oh_start_with_class(fm, hw_port_id, miss_fqid,
\t\t\t\t\t       NULL, NULL, channel);
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_oh_start);"""

EDITS = {
    "include/linux/fsl/fman_pcd.h": [
        (HDR_FLAGS_OLD, HDR_FLAGS_NEW, 1),
        (HDR_DECL_OLD, HDR_DECL_NEW, 1),
    ],
    FMAN + "fman_port.c": [
        (PORT_DISARM_OLD, PORT_DISARM_NEW, 1),
        (PORT_ATTACH_OLD, PORT_ATTACH_NEW, 1),
        (PORT_OH_ADV_OLD, PORT_OH_ADV_NEW, 1),
    ],
    FMAN + "fman_pcd_kg.c": [
        (KG_ADD_OLD, KG_ADD_NEW, 1),
    ],
    FMAN + "fman_pcd.c": [
        (PCD_VALIDATE_OLD, PCD_VALIDATE_NEW, 1),
        (PCD_SEAL_OLD, PCD_SEAL_NEW, 1),
        (PCD_MISS_OLD, PCD_MISS_NEW, 1),
        (PCD_DETACH_LOOKUP_OLD, PCD_DETACH_LOOKUP_NEW, 1),
        (PCD_ATTACH_LOOKUP_OLD, PCD_ATTACH_LOOKUP_NEW, 1),
        (PCD_OH_DETACH_OLD, PCD_OH_DETACH_NEW, 1),
        (PCD_OH_START_OLD, PCD_OH_START_NEW, 1),
    ],
}


def main():
    out = {}
    for path, edits in EDITS.items():
        try:
            with open(path) as f:
                s = f.read()
        except FileNotFoundError:
            print(f"### {MARK}: FATAL: {path} not found")
            return 1
        if MARK in s:
            if any(s.count(new) != n for _old, new, n in edits):
                print(f"### {MARK}: FATAL: {path} is only partly changed")
                return 1
            print(f"### {MARK}: {path} already applied")
            continue
        for old, new, n in edits:
            if s.count(old) != n:
                print(f"### {MARK}: FATAL: {path}: {old.strip().splitlines()[0]!r} found {s.count(old)} times, expected {n}")
                return 1
            s = s.replace(old, new)
        out[path] = s
    for path, s in out.items():
        with open(path, "w") as f:
            f.write(s)
        print(f"### {MARK}: patched {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
