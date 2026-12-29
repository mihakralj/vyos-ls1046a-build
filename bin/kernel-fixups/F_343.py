"""F-343 (W1-6c NAT-T UDP encapsulation inbound 0x06 FE records):

1. include/linux/fsl/fman_pcd.h:
   - Reserve FMAN_PCD_VLANF_NATT_INBOUND (1u << 7) and natt_spi in struct
     fman_pcd_vlan_params for FMan PCD internal NAT-T record emission.
   - Declare FMAN_PCD_FE_NATT_MAX_SPI (16), fman_pcd_fe_natt_add(), and
     fman_pcd_fe_natt_del().

2. drivers/net/ethernet/freescale/fman/fman_pcd.c:
   - Define vendor-matched 0x06 PREEMPTIVE_CHECKS_ON_IPSEC_PKT (136B
     fman_ehash_ipsec_preempt_op with VALIDATE_SPI 0x01, __be16 natt_arr_mask,
     16x {__be32 spi, __be32 fqid}), 0x17 STRIP_L2_HDR (8B zeroed for untagged
     WAN), and 0x03 ENQUEUE_ONLY (0B) with compile-time size assertions.
   - Emit 0x06 + 0x17 + 0x03 records in fman_pcd_ehash_add_key() when
     FMAN_PCD_VLANF_NATT_INBOUND is set (with stats=false so the non-stats
     record stays <= 256B), while refusing FMAN_PCD_VLANF_NATT_INBOUND from
     generic fman_pcd_fe_flow_add().
   - Implement fman_pcd_fe_natt_add() (creates the 0x06 record on slot 0 or
     populates a free slot in 0..15 with dma_wmb() -> natt_arr_mask bit ->
     wmb() -> fman_fpm_extc_sync(), returning -ENOSPC when all 16 slots are
     occupied) and fman_pcd_fe_natt_del() (clears natt_arr_mask bit -> wmb() ->
     fman_fpm_extc_sync() before zeroing spi_param[slot], and deletes the FE
     record when natt_arr_mask becomes 0).

Applies after F-342. Idempotent; count-gated anchors.
"""

import sys

FMAN = "drivers/net/ethernet/freescale/fman/"
MARK = "F-343"

HDR_VLAN_OLD = """/* F-342 (W1-6a): O/H port outbound ESP record (bare ENQUEUE_PKT, no L2
 * rewrite) enables post-SEC hardware fragmentation to egress_mtu. */
#define FMAN_PCD_VLANF_OH_FRAG\t\t(1u << 6)

/* VLAN rewrite parameters threaded into the ehash record emitter, the
 * vlan-equivalent of struct fman_pcd_nat_params below. */
struct fman_pcd_vlan_params {
\tu8  flags;\t\t/* FMAN_PCD_VLANF_* */
\tu16 ingress_vid;
\tu16 push_tci;
\tu16 push_tpid;
\tu16 pppoe_sid;\t\t/* F-261: INSERT_PPPoE_HDR session, host order */
\tu16 egress_mtu;\t\t/* F-262: 05 + ENQ mtu/bpid/word2; 0 = none */
\tbool dscp_fq_map;\t/* F-328: ENQ word2 |= DSCP_FQ_MAP_ENABLE */
};"""

HDR_VLAN_NEW = """/* F-342 (W1-6a): O/H port outbound ESP record (bare ENQUEUE_PKT, no L2
 * rewrite) enables post-SEC hardware fragmentation to egress_mtu. */
#define FMAN_PCD_VLANF_OH_FRAG\t\t(1u << 6)
/* F-343 (W1-6c): internal NAT-T inbound 0x06+0x17+0x03 record marker. */
#define FMAN_PCD_VLANF_NATT_INBOUND\t(1u << 7)

/* VLAN rewrite parameters threaded into the ehash record emitter, the
 * vlan-equivalent of struct fman_pcd_nat_params below. */
struct fman_pcd_vlan_params {
\tu8  flags;\t\t/* FMAN_PCD_VLANF_* */
\tu16 ingress_vid;
\tu16 push_tci;
\tu16 push_tpid;
\tu16 pppoe_sid;\t\t/* F-261: INSERT_PPPoE_HDR session, host order */
\tu16 egress_mtu;\t\t/* F-262: 05 + ENQ mtu/bpid/word2; 0 = none */
\tbool dscp_fq_map;\t/* F-328: ENQ word2 |= DSCP_FQ_MAP_ENABLE */
\t__be32 natt_spi;\t/* F-343: initial SPI for slot 0 */
};"""

HDR_DECL_OLD = """int fman_pcd_fe_class_flow_get_stats_identified(struct fman *fm, u8 hw_port_id,
\t\t\t\t\t\tu8 class_idx, const u8 *key,
\t\t\t\t\t\tu8 key_size, u32 owner,
\t\t\t\t\t\tu64 owner_token,
\t\t\t\t\t\tu64 *packets, u64 *bytes,
\t\t\t\t\t\tu32 *timestamp);"""

HDR_DECL_NEW = """int fman_pcd_fe_class_flow_get_stats_identified(struct fman *fm, u8 hw_port_id,
\t\t\t\t\t\tu8 class_idx, const u8 *key,
\t\t\t\t\t\tu8 key_size, u32 owner,
\t\t\t\t\t\tu64 owner_token,
\t\t\t\t\t\tu64 *packets, u64 *bytes,
\t\t\t\t\t\tu32 *timestamp);

#define FMAN_PCD_FE_NATT_MAX_SPI\t16

int fman_pcd_fe_natt_add(struct fman *fm, u8 hw_port_id, u8 table_idx,
\t\t\t const u8 *key, u8 key_size, u32 owner,
\t\t\t u64 owner_token, __be32 spi, u32 sec_fqid,
\t\t\t u8 *slot_out);
int fman_pcd_fe_natt_del(struct fman *fm, u8 hw_port_id, u8 table_idx,
\t\t\t const u8 *key, u8 key_size, u32 owner,
\t\t\t u64 owner_token, u8 slot);"""

PCD_STRUCT_OLD = """#define FMAN_EHASH_CRC64_POLY\t\t0xC96C5795D7870F42ULL\t/* ECMA-182, reflected */"""

PCD_STRUCT_NEW = """#define FMAN_EHASH_CRC64_POLY\t\t0xC96C5795D7870F42ULL\t/* ECMA-182, reflected */

/* F-343 (W1-6c): NAT-T inbound 0x06 + 0x17 + 0x03 FE record layouts. */
#define FMAN_EHASH_OPC_ENQUEUE_ONLY\t0x03
#define FMAN_EHASH_OPC_PREEMPT_IPSEC\t0x06
#define FMAN_EHASH_OPC_STRIP_L2_HDR\t0x17
#define FMAN_EHASH_IPSEC_VALIDATE_SPI\t0x01
#define FMAN_EHASH_NATT_MAX_SPI\t\t16

struct fman_ehash_ipsec_spi {
\t__be32 spi;
\t__be32 fqid;
} __packed;

struct fman_ehash_ipsec_preempt_op {
\tu8 op_flags;
\tu8 unused;
\t__be16 natt_arr_mask;
\t__be16 pppoe_session_id;
\tu16 pad;
\tstruct fman_ehash_ipsec_spi spi_param[FMAN_EHASH_NATT_MAX_SPI];
} __packed;

struct fman_ehash_strip_l2_hdrs {
\t__be16 vlan_id[2];
\t__be32 word;
} __packed;"""

PCD_VALIDATE_OLD = """\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_OH_FRAG)) {
\t\tif ((l2_dst || l2_src || eth_type) || !vlan->egress_mtu ||
\t\t    vlan->egress_mtu < 576 || vlan->egress_mtu == 0xffff ||
\t\t    (nat && nat->flags) || vlan->dscp_fq_map ||
\t\t    (vlan->flags & ~FMAN_PCD_VLANF_OH_FRAG))
\t\t\treturn -EINVAL;
\t}"""

PCD_VALIDATE_NEW = """\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_OH_FRAG)) {
\t\tif ((l2_dst || l2_src || eth_type) || !vlan->egress_mtu ||
\t\t    vlan->egress_mtu < 576 || vlan->egress_mtu == 0xffff ||
\t\t    (nat && nat->flags) || vlan->dscp_fq_map ||
\t\t    (vlan->flags & ~FMAN_PCD_VLANF_OH_FRAG))
\t\t\treturn -EINVAL;
\t}
\t/* F-343 (W1-6c): validate NAT-T inbound 0x06+0x17+0x03 record bounds. */
\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_NATT_INBOUND)) {
\t\tif (stats || (l2_dst || l2_src || eth_type) ||
\t\t    (nat && nat->flags) || vlan->egress_mtu ||
\t\t    vlan->dscp_fq_map || !fqid ||
\t\t    (vlan->flags & ~FMAN_PCD_VLANF_NATT_INBOUND))
\t\t\treturn -EINVAL;
\t}
\tBUILD_BUG_ON(sizeof(struct fman_ehash_ipsec_preempt_op) != 136);
\tBUILD_BUG_ON(sizeof(struct fman_ehash_strip_l2_hdrs) != 8);
\tBUILD_BUG_ON(FMAN_EHASH_FLOW_KEY_OFF +
\t\t     ALIGN(FMAN_PCD_FE_ROUTED_KEY_SIZE, sizeof(u32)) + 16 +
\t\t     sizeof(struct fman_ehash_ipsec_preempt_op) +
\t\t     sizeof(struct fman_ehash_strip_l2_hdrs) +
\t\t     sizeof(u64) > 256);"""

PCD_EMIT_OLD = """\t\t} else {
\t\t\t/* Byte-identical F-197 RX-reinjection terminal. */
\t\t\tr[opc_off] = FMAN_EHASH_OPC_ENQUEUE_PKT;
\t\t\tenqueue_off = param_off;
\t\t}

\t\t/* Vendor en_ehash_enqueue_param (16B), immediately following
\t\t * the preceding opcode's parameters. */
\t\t/* F-261: a PPPoE insert grows the frame by 8; with no frag pool
\t\t * (bpid 0) disable fragmentation (EN_EHASH_DISABLE_FRAG). */
\t\t/* F-270: EN_EHASH_DISABLE_FRAG. No frag pool/info exists unless
\t\t * F-262 seals a real MTU check below; 1500 here wedged the port
\t\t * on the first IP packet above it. */
\t\t*(__be16 *)(r + enqueue_off + 0) = cpu_to_be16(0xffff);
\t\t*(r + enqueue_off + 2) = 0;\t/* hdr_xpnd_sz */
\t\t*(r + enqueue_off + 3) = 0;\t/* bpid; fragmentation is S2 */
\t\t*(__be32 *)(r + enqueue_off + 4) = cpu_to_be32(fqid & 0x00ffffff);
\t\t*(__be32 *)(r + enqueue_off + 8) = cpu_to_be32(0);
\t\t*(__be32 *)(r + enqueue_off + 12) = cpu_to_be32(0);
\t\t/* F-262: vendor seal_preemptive_checks_hm() + create_enque_hm():
\t\t * mtu_offset, TX_VALIDATE (| DFBIT_HONOR for IPv4); ENQ mtu =
\t\t * egress MTU, bpid = frag pool, word2 = frag-info block. */
\t\tif (pre_off) {
\t\t\tu32 w2 = t->pcd->fe_frag_off & 0x00ffffffU;

\t\t\tif (vlan->flags & FMAN_PCD_VLANF_FRAG_DISABLE)
\t\t\t\tw2 |= (0x08U << 24);\t/* F-342: NXP FRAG_DISABLE (1<<3) */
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
\t\t}
\t\t/* F-328: vendor create_enque_hm() word2 = (DSCP_FQ_MAP_ENABLE<<24) | cmn_db. */
\t\tif (vlan && vlan->dscp_fq_map)
\t\t\t*(__be32 *)(r + enqueue_off + 12) =
\t\t\t\tcpu_to_be32((0x01U << 24) |
\t\t\t\t\t    (t->pcd->fe_frag_off & 0x00ffffffU));
\t\tparam_end = enqueue_off + 16;"""

PCD_EMIT_NEW = """\t\t} else if (vlan && (vlan->flags & FMAN_PCD_VLANF_NATT_INBOUND)) {
\t\t\t/* F-343 (W1-6c): NAT-T inbound 0x06 + 0x17 + 0x03. */
\t\t\tstruct fman_ehash_ipsec_preempt_op *op =
\t\t\t\t(struct fman_ehash_ipsec_preempt_op *)(r + param_off);

\t\t\tr[opc_off + 0] = FMAN_EHASH_OPC_PREEMPT_IPSEC;
\t\t\tr[opc_off + 1] = FMAN_EHASH_OPC_STRIP_L2_HDR;
\t\t\tr[opc_off + 2] = FMAN_EHASH_OPC_ENQUEUE_ONLY;
\t\t\top->op_flags = FMAN_EHASH_IPSEC_VALIDATE_SPI;
\t\t\top->natt_arr_mask = cpu_to_be16(1u << 0);
\t\t\top->spi_param[0].spi = vlan->natt_spi;
\t\t\top->spi_param[0].fqid = cpu_to_be32(fqid & 0x00ffffffU);
\t\t\tenqueue_off = param_off;
\t\t\tparam_end = param_off + sizeof(*op) +
\t\t\t\t    sizeof(struct fman_ehash_strip_l2_hdrs);
\t\t} else {
\t\t\t/* Byte-identical F-197 RX-reinjection terminal. */
\t\t\tr[opc_off] = FMAN_EHASH_OPC_ENQUEUE_PKT;
\t\t\tenqueue_off = param_off;
\t\t}

\t\tif (!(vlan && (vlan->flags & FMAN_PCD_VLANF_NATT_INBOUND))) {
\t\t\t/* Vendor en_ehash_enqueue_param (16B), immediately following
\t\t\t * the preceding opcode's parameters. */
\t\t\t/* F-261: a PPPoE insert grows the frame by 8; with no frag pool
\t\t\t * (bpid 0) disable fragmentation (EN_EHASH_DISABLE_FRAG). */
\t\t\t/* F-270: EN_EHASH_DISABLE_FRAG. No frag pool/info exists unless
\t\t\t * F-262 seals a real MTU check below; 1500 here wedged the port
\t\t\t * on the first IP packet above it. */
\t\t\t*(__be16 *)(r + enqueue_off + 0) = cpu_to_be16(0xffff);
\t\t\t*(r + enqueue_off + 2) = 0;\t/* hdr_xpnd_sz */
\t\t\t*(r + enqueue_off + 3) = 0;\t/* bpid; fragmentation is S2 */
\t\t\t*(__be32 *)(r + enqueue_off + 4) = cpu_to_be32(fqid & 0x00ffffff);
\t\t\t*(__be32 *)(r + enqueue_off + 8) = cpu_to_be32(0);
\t\t\t*(__be32 *)(r + enqueue_off + 12) = cpu_to_be32(0);
\t\t\t/* F-262: vendor seal_preemptive_checks_hm() + create_enque_hm():
\t\t\t * mtu_offset, TX_VALIDATE (| DFBIT_HONOR for IPv4); ENQ mtu =
\t\t\t * egress MTU, bpid = frag pool, word2 = frag-info block. */
\t\t\tif (pre_off) {
\t\t\t\tu32 w2 = t->pcd->fe_frag_off & 0x00ffffffU;

\t\t\t\tif (vlan->flags & FMAN_PCD_VLANF_FRAG_DISABLE)
\t\t\t\t\tw2 |= (0x08U << 24);\t/* F-342: NXP FRAG_DISABLE (1<<3) */
\t\t\t\tr[pre_off + 0] = (u8)(enqueue_off - pre_off);
\t\t\t\tr[pre_off + 1] = 0x01 | (eth_type == 0x0800 ? 0x02 : 0);
\t\t\t\t*(__be16 *)(r + enqueue_off + 0) =
\t\t\t\t\tcpu_to_be16(vlan->egress_mtu);
\t\t\t\t*(r + enqueue_off + 3) = (u8)frag_bpid;
\t\t\t\t*(__be32 *)(r + enqueue_off + 12) = cpu_to_be32(w2);
\t\t\t} else if (vlan && (vlan->flags & FMAN_PCD_VLANF_OH_FRAG)) {
\t\t\t\t/* F-342: bare ENQUEUE_PKT post-SEC fragmentation on O/H 0x05. */
\t\t\t\t*(__be16 *)(r + enqueue_off + 0) =
\t\t\t\t\tcpu_to_be16(vlan->egress_mtu);
\t\t\t\t*(r + enqueue_off + 3) = (u8)frag_bpid;
\t\t\t\t*(__be32 *)(r + enqueue_off + 12) =
\t\t\t\t\tcpu_to_be32(t->pcd->fe_frag_off & 0x00ffffffU);
\t\t\t}
\t\t\t/* F-328: vendor create_enque_hm() word2 = (DSCP_FQ_MAP_ENABLE<<24) | cmn_db. */
\t\t\tif (vlan && vlan->dscp_fq_map)
\t\t\t\t*(__be32 *)(r + enqueue_off + 12) =
\t\t\t\t\tcpu_to_be32((0x01U << 24) |
\t\t\t\t\t\t    (t->pcd->fe_frag_off & 0x00ffffffU));
\t\t\tparam_end = enqueue_off + 16;
\t\t}"""

PCD_FLOW_ADD_OLD = """\tif (!fm || !action || action->key_size == 0)
\t\treturn -EINVAL;"""

PCD_FLOW_ADD_NEW = """\tif (!fm || !action || action->key_size == 0)
\t\treturn -EINVAL;
\tif (action->vlan_flags & FMAN_PCD_VLANF_NATT_INBOUND)
\t\treturn -EINVAL;"""

PCD_API_OLD = """\terr = fman_pcd_ehash_del_key(t, key, key_size);
\tmutex_unlock(&pcd->fe_lock);
\treturn err == -ENOENT ? 0 : err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_class_flow_del_identified);"""

PCD_API_NEW = """\terr = fman_pcd_ehash_del_key(t, key, key_size);
\tmutex_unlock(&pcd->fe_lock);
\treturn err == -ENOENT ? 0 : err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_class_flow_del_identified);

/* F-343 (W1-6c): add or update an inbound NAT-T 0x06+0x17+0x03 FE record. */
int fman_pcd_fe_natt_add(struct fman *fm, u8 hw_port_id, u8 table_idx,
\t\t\t const u8 *key, u8 key_size, u32 owner,
\t\t\t u64 owner_token, __be32 spi, u32 sec_fqid,
\t\t\t u8 *slot_out)
{
\tstruct fman_pcd *pcd;
\tstruct fman_pcd_ehash_table *t;
\tstruct fman_pcd_ehash_flow *f;
\tstruct fman_pcd_fe_obj *enq_obj;
\tstruct fman_pcd_vlan_params vlan = {
\t\t.flags = FMAN_PCD_VLANF_NATT_INBOUND,
\t\t.natt_spi = spi,
\t};
\tstruct fman *sync_fm;
\tint err;

\tBUILD_BUG_ON(FMAN_PCD_FE_NATT_MAX_SPI != FMAN_EHASH_NATT_MAX_SPI);
\tif (!fm || !key || !key_size || !spi || !sec_fqid || !slot_out ||
\t    !owner_token || hw_port_id < 0x08 ||
\t    table_idx > FMAN_PCD_FE_MAX_CLASSES ||
\t    (owner & FMAN_PCD_FE_OWNER_MASK) == FMAN_PCD_FE_OWNER_DEBUGFS)
\t\treturn -EINVAL;
\tpcd = fman_get_pcd(fm);
\tif (!pcd)
\t\treturn -ENXIO;

\tmutex_lock(&pcd->fe_lock);
\terr = fman_pcd_fe_flow_ready_locked(pcd, hw_port_id);
\tif (err) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn err;
\t}
\tif (table_idx == 0 && key_size == FMAN_PCD_FE_ROUTED_KEY_SIZE) {
\t\tu8 hxs = fman_pcd_fe_hxs_for_l4_proto(key[41]);

\t\tif (hxs) {
\t\t\tstruct fman_pcd_fe_port *fp_chk =
\t\t\t\tfman_pcd_fe_port_find(pcd, hw_port_id);
\t\t\tint c;

\t\t\tfor (c = 0; fp_chk && c < FMAN_PCD_FE_MAX_CLASSES; c++)
\t\t\t\tif (fp_chk->classes[c].active &&
\t\t\t\t    fp_chk->classes[c].hxs_slot == hxs) {
\t\t\t\t\tmutex_unlock(&pcd->fe_lock);
\t\t\t\t\treturn -EBUSY;
\t\t\t\t}
\t\t}
\t}
\tt = fman_pcd_ehash_table_for_port_class(pcd, hw_port_id, table_idx);
\tif (!t) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn -ENODEV;
\t}
\tif (t->draining) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn -ESHUTDOWN;
\t}
\terr = fman_pcd_ehash_recover(t);
\tif (err) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn err;
\t}
\t/* Without a working barrier the microcode may still read a slot that a
\t * timed-out delete gave up. */
\tsync_fm = fman_pcd_get_fman(pcd);
\tif (!sync_fm || fman_fpm_inv0_faulted(sync_fm)) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn sync_fm ? -EIO : -ENODEV;
\t}
\tif (key_size != t->key_size) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn -EINVAL;
\t}

\tf = fman_pcd_ehash_lookup(t, key, key_size);
\tif (f) {
\t\tsize_t opc_off = FMAN_EHASH_FLOW_KEY_OFF +
\t\t\t\t ALIGN(key_size, sizeof(u32));
\t\tsize_t param_off = opc_off + 16;
\t\tstruct fman_ehash_ipsec_preempt_op *op;
\t\tu8 *r = f->record;
\t\tu16 mask;
\t\tu8 slot;

\t\tif (f->owner != (owner & FMAN_PCD_FE_OWNER_MASK) ||
\t\t    f->owner_token != owner_token ||
\t\t    r[opc_off] != FMAN_EHASH_OPC_PREEMPT_IPSEC) {
\t\t\tmutex_unlock(&pcd->fe_lock);
\t\t\treturn -EEXIST;
\t\t}
\t\top = (struct fman_ehash_ipsec_preempt_op *)(r + param_off);
\t\tmask = be16_to_cpu(op->natt_arr_mask);
\t\tfor (slot = 0; slot < FMAN_PCD_FE_NATT_MAX_SPI; slot++)
\t\t\tif (op->spi_param[slot].spi == spi) {
\t\t\t\tmutex_unlock(&pcd->fe_lock);
\t\t\t\treturn -EEXIST;
\t\t\t}
\t\t/* Only a completed delete clears the SPI: a slot whose delete
\t\t * failed still belongs to the SA that will retry it. */
\t\tfor (slot = 0; slot < FMAN_PCD_FE_NATT_MAX_SPI; slot++)
\t\t\tif (!(mask & (1u << slot)) && !op->spi_param[slot].spi)
\t\t\t\tbreak;
\t\tif (slot >= FMAN_PCD_FE_NATT_MAX_SPI) {
\t\t\tmutex_unlock(&pcd->fe_lock);
\t\t\treturn -ENOSPC;
\t\t}
\t\top->spi_param[slot].spi = spi;
\t\top->spi_param[slot].fqid = cpu_to_be32(sec_fqid & 0x00ffffffU);
\t\tdma_wmb();
\t\top->natt_arr_mask |= cpu_to_be16((u16)(1u << slot));
\t\twmb();
\t\t*slot_out = slot;
\t\terr = 0;
\t} else {
\t\tenq_obj = list_first_entry_or_null(&pcd->fe_enq,
\t\t\t\t\t\t   struct fman_pcd_fe_obj,
\t\t\t\t\t\t   node);
\t\tif (!enq_obj) {
\t\t\tmutex_unlock(&pcd->fe_lock);
\t\t\treturn -ENOENT;
\t\t}
\t\terr = fman_pcd_ehash_add_key(t, key, key_size,
\t\t\t\t\t     (u32)enq_obj->muram_off,
\t\t\t\t\t     sec_fqid, false, NULL, NULL, 0,
\t\t\t\t\t     NULL, &vlan,
\t\t\t\t\t     owner & FMAN_PCD_FE_OWNER_MASK,
\t\t\t\t\t     owner_token);
\t\tif (!err)
\t\t\t*slot_out = 0;
\t}
\tif (!err) {
\t\tu32 extc;
\t\tunsigned int polls;
\t\tint serr = fman_fpm_extc_sync(sync_fm, &extc, &polls);

\t\tif (serr) {
\t\t\tehash_insert_sync_timeouts++;
\t\t\tdev_warn(fman_get_dev(pcd->fman),
\t\t\t\t "fe_natt: FMFP_EXTC SYNC failed (%d, polls=%u, fmfp_extc=0x%08x)\\n",
\t\t\t\t serr, polls, extc);
\t\t}
\t}
\tmutex_unlock(&pcd->fe_lock);
\treturn err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_natt_add);

int fman_pcd_fe_natt_del(struct fman *fm, u8 hw_port_id, u8 table_idx,
\t\t\t const u8 *key, u8 key_size, u32 owner,
\t\t\t u64 owner_token, u8 slot)
{
\tstruct fman_pcd *pcd;
\tstruct fman_pcd_ehash_table *t;
\tstruct fman_pcd_ehash_flow *f;
\tstruct fman_ehash_ipsec_preempt_op *op;
\tsize_t opc_off, param_off;
\tu8 *r;
\tu32 extc;
\tint err;

\tif (!fm || !key || !key_size || !owner_token || hw_port_id < 0x08 ||
\t    table_idx > FMAN_PCD_FE_MAX_CLASSES ||
\t    slot >= FMAN_PCD_FE_NATT_MAX_SPI)
\t\treturn -EINVAL;
\tpcd = fman_get_pcd(fm);
\tif (!pcd)
\t\treturn -ENODEV;

\tmutex_lock(&pcd->fe_lock);
\tt = fman_pcd_ehash_table_for_port_class(pcd, hw_port_id, table_idx);
\tif (!t) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn -ENODEV;
\t}
\tif (t->draining) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn -ESHUTDOWN;
\t}
\terr = fman_pcd_ehash_recover(t);
\tif (err) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn err;
\t}
\tf = fman_pcd_ehash_lookup(t, key, key_size);
\tif (!f) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn 0;
\t}
\tif (f->owner != (owner & FMAN_PCD_FE_OWNER_MASK) ||
\t    f->owner_token != owner_token) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn -ESTALE;
\t}
\topc_off = FMAN_EHASH_FLOW_KEY_OFF + ALIGN(key_size, sizeof(u32));
\tparam_off = opc_off + 16;
\tr = f->record;
\tif (r[opc_off] != FMAN_EHASH_OPC_PREEMPT_IPSEC) {
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn -EINVAL;
\t}
\top = (struct fman_ehash_ipsec_preempt_op *)(r + param_off);
\top->natt_arr_mask &= ~cpu_to_be16((u16)(1u << slot));
\twmb();
\tif (!op->natt_arr_mask) {
\t\terr = fman_pcd_ehash_del_key(t, key, key_size);
\t\tmutex_unlock(&pcd->fe_lock);
\t\treturn err == -ENOENT ? 0 : err;
\t}
\t/* The caller retires the SA's SEC FQ next: like a record delete, this
\t * needs the ehash barrier, and fails closed. */
\terr = fman_pcd_ehash_sync(t, &extc);
\tif (err) {
\t\tt->poisoned = true;
\t} else {
\t\top->spi_param[slot].spi = 0;
\t\top->spi_param[slot].fqid = 0;
\t\tdma_wmb();
\t}
\tmutex_unlock(&pcd->fe_lock);
\treturn err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_natt_del);"""

EDITS = {
    "include/linux/fsl/fman_pcd.h": [
        (HDR_VLAN_OLD, HDR_VLAN_NEW, 1),
        (HDR_DECL_OLD, HDR_DECL_NEW, 1),
    ],
    FMAN + "fman_pcd.c": [
        (PCD_STRUCT_OLD, PCD_STRUCT_NEW, 1),
        (PCD_VALIDATE_OLD, PCD_VALIDATE_NEW, 1),
        (PCD_EMIT_OLD, PCD_EMIT_NEW, 1),
        (PCD_FLOW_ADD_OLD, PCD_FLOW_ADD_NEW, 1),
        (PCD_API_OLD, PCD_API_NEW, 1),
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
