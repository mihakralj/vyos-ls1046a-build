"""F-344 (W1-6f SEC packet-mode policer & 0x05 PREEMPT_POLICE_PKT):

1. include/linux/fsl/fman_pcd.h:
   - Define FMAN_PCD_PLCR_SEC_PROFILE_ID (254) and FMAN_PCD_PLCR_POST_FE_NIA
     (0x26U = e_FM_PCD_POST_POLICER_PROCES_FRAME under NIA_ENG_FM_CTL).
   - Extend struct fman_pcd_plcr_hw_profile with bool pkt_mode and bool no_pmr.
   - Extend struct fman_pcd_fe_flow_action and struct fman_pcd_vlan_params with
     u8 sec_plcr_pp_no and bool sec_police.

2. drivers/net/ethernet/freescale/fman/fman_pcd_plcr.c:
   - Add FMAN_PLCR_PKT_DIV (10000000000ULL), FMAN_PLCR_MAX_PKT_RATE (14880952ULL),
     and FMAN_PLCR_MAX_PKT_BURST (2048U).
   - Update plcr_get_inforate(), plcr_calc_rates(), and plcr_build_profile() so
     pkt_mode uses FMAN_PLCR_PKT_DIV, unscaled cbs/pbs bursts, sets
     FMAN_PLCR_PEMODE_PKT, and clears FMAN_PLCR_PEMODE_FLS_L2.
   - Honor hw->no_pmr in fman_pcd_plcr_install(), fman_pcd_plcr_destroy(), and
     fman_pcd_plcr_destroy_all() so absolute SEC profiles never touch
     FMPL_PMR[port_id - 1] and coexist safely with F-329 tc matchall policers.

3. drivers/net/ethernet/freescale/fman/fman_pcd.c:
   - Thread sec_police / sec_plcr_pp_no through fman_pcd_fe_flow_add() ->
     fman_pcd_ehash_add_key(), and in the 0x05 PREEMPTIVE_CHECKS seal block
     OR 0x04 (PREEMPT_POLICE_PKT) into r[pre_off + 1] and write
     r[pre_off + 3] = vlan->sec_plcr_pp_no.

Applies after F-343. Idempotent; count-gated anchors.
"""

import sys

FMAN = "drivers/net/ethernet/freescale/fman/"
MARK = "F-344"

HDR_ACTION_OLD = """\t/* F-328 (G10 Phase 3): enable 210.10.1 MURAM DSCP->FQID lookup
\t * (word2[31:24] |= DSCP_FQ_MAP_ENABLE 0x01, word2[23:0] = fe_frag_off)
\t * on unmarked flows egressing the port owning the DSCP map. */
\tbool dscp_fq_map;
};"""

HDR_ACTION_NEW = """\t/* F-328 (G10 Phase 3): enable 210.10.1 MURAM DSCP->FQID lookup
\t * (word2[31:24] |= DSCP_FQ_MAP_ENABLE 0x01, word2[23:0] = fe_frag_off)
\t * on unmarked flows egressing the port owning the DSCP map. */
\tbool dscp_fq_map;
\tu8   sec_plcr_pp_no;\t/* F-344 (W1-6f): 0x05 pp_no when sec_police */
\tbool sec_police;\t/* F-344 (W1-6f): 0x05 PREEMPT_POLICE_PKT */
};"""

HDR_VLAN_OLD = """\tbool dscp_fq_map;\t/* F-328: ENQ word2 |= DSCP_FQ_MAP_ENABLE */
\t__be32 natt_spi;\t/* F-343: initial SPI for slot 0 */
};"""

HDR_VLAN_NEW = """\tbool dscp_fq_map;\t/* F-328: ENQ word2 |= DSCP_FQ_MAP_ENABLE */
\t__be32 natt_spi;\t/* F-343: initial SPI for slot 0 */
\tu8  sec_plcr_pp_no;\t/* F-344: 0x05 PREEMPT_POLICE_PKT profile */
\tbool sec_police;\t/* F-344: set OpMask |= 0x04 */
};"""

HDR_PLCR_OLD = """struct fman_pcd_plcr_hw_profile {
\tbool trtcm;
\tbool color_aware;
\tbool drop_yellow;\t/* F-329: discard yellow frames too */
\tu32 next_nia;\t\t/* F-329: 24-bit pass NIA; 0 = BMI enqueue */
\tu64 cir_bps;
\tu32 cbs_bytes;
\tu64 pir_bps;
\tu32 pbs_bytes;
};"""

HDR_PLCR_NEW = """#define FMAN_PCD_PLCR_SEC_PROFILE_ID\t254
#define FMAN_PCD_PLCR_POST_FE_NIA\t0x26U

struct fman_pcd_plcr_hw_profile {
\tbool trtcm;
\tbool color_aware;
\tbool drop_yellow;\t/* F-329: discard yellow frames too */
\tbool pkt_mode;\t\t/* F-344: packet-rate mode (pps / packets) */
\tbool no_pmr;\t\t/* F-344: absolute profile, skip FMPL_PMR */
\tu32 next_nia;\t\t/* F-329: 24-bit pass NIA; 0 = BMI enqueue */
\tu64 cir_bps;
\tu32 cbs_bytes;
\tu64 pir_bps;
\tu32 pbs_bytes;
};"""

PLCR_CONST_OLD = """#define FMAN_PLCR_BYTE_DIV\t\t80000000000ULL"""

PLCR_CONST_NEW = """#define FMAN_PLCR_BYTE_DIV\t\t80000000000ULL
/* F-344: packet-mode divisor (1e9 * 10 tenth-ns = 1e10) & 10G 64B bounds. */
#define FMAN_PLCR_PKT_DIV\t\t10000000000ULL
#define FMAN_PLCR_MAX_PKT_RATE\t\t14880952ULL
#define FMAN_PLCR_MAX_PKT_BURST\t\t2048U"""

PLCR_STRUCT_OLD = """struct fman_pcd_plcr_profile {
\tstruct list_head\tnode;
\tstruct fman_pcd\t*pcd;
\tu8\t\tport_id;
\tu8\t\tprofile_id;
\tbool\t\tdrop_yellow;
};"""

PLCR_STRUCT_NEW = """struct fman_pcd_plcr_profile {
\tstruct list_head\tnode;
\tstruct fman_pcd\t*pcd;
\tu8\t\tport_id;
\tu8\t\tprofile_id;
\tbool\t\tdrop_yellow;
\tbool\t\tno_pmr;
};"""

PLCR_RATE_HDR_OLD = """static void plcr_get_inforate(u64 bps, u32 fpp_shift,
\t\t\t      u64 *p_integer, u64 *p_fraction)
{
\tu64 tmp = bps * FMAN_PLCR_TSU_TENTH_NANO;
\tu64 div = FMAN_PLCR_BYTE_DIV;
\tu64 shifted = tmp << fpp_shift;

\t*p_integer = div64_u64(shifted, div);
\t*p_fraction = div64_u64((shifted << 16) - ((*p_integer << 16) * div),
\t\t\t\tdiv);
}

/*
 * Port of SDK fm_plcr.c CalcRates(): pick a single MODE[FPP] that suits
 * both rates (calibrated on the faster of the two), then encode CIR and
 * PIR as 16.16 fixed-point fields.  Burst sizes pass through unscaled
 * (the FMPL CBS/PBS registers are in bytes).
 */
static void plcr_calc_rates(u64 cir_bps, u64 pir_bps, u32 cbs_bytes,
\t\t\t    u32 pbs_bytes, u32 *cir, u32 *cbs,
\t\t\t    u32 *pir_eir, u32 *pbs_ebs, u32 *fpp)
{
\tu64 integer, fraction;
\tu64 faster = (cir_bps > pir_bps) ? cir_bps : pir_bps;
\tu32 temp;
\tu32 fpp_shift = 0;

\t/* Calibrate fpp on the faster rate at shift 0. */
\tplcr_get_inforate(faster, 0, &integer, &fraction);"""

PLCR_RATE_HDR_NEW = """static void plcr_get_inforate(u64 bps, u32 fpp_shift, bool pkt_mode,
\t\t\t      u64 *p_integer, u64 *p_fraction)
{
\tu64 tmp = bps * FMAN_PLCR_TSU_TENTH_NANO;
\tu64 div = pkt_mode ? FMAN_PLCR_PKT_DIV : FMAN_PLCR_BYTE_DIV;
\tu64 shifted = tmp << fpp_shift;

\t*p_integer = div64_u64(shifted, div);
\t*p_fraction = div64_u64((shifted << 16) - ((*p_integer << 16) * div),
\t\t\t\tdiv);
}

/*
 * Port of SDK fm_plcr.c CalcRates(): pick a single MODE[FPP] that suits
 * both rates (calibrated on the faster of the two), then encode CIR and
 * PIR as 16.16 fixed-point fields.  Burst sizes pass through unscaled
 * (bytes in byte mode, packets in pkt_mode).
 */
static void plcr_calc_rates(u64 cir_bps, u64 pir_bps, u32 cbs_bytes,
\t\t\t    u32 pbs_bytes, bool pkt_mode, u32 *cir, u32 *cbs,
\t\t\t    u32 *pir_eir, u32 *pbs_ebs, u32 *fpp)
{
\tu64 integer, fraction;
\tu64 faster = (cir_bps > pir_bps) ? cir_bps : pir_bps;
\tu32 temp;
\tu32 fpp_shift = 0;

\t/* Calibrate fpp on the faster rate at shift 0. */
\tplcr_get_inforate(faster, 0, pkt_mode, &integer, &fraction);"""

PLCR_RATE_ENCODE_OLD = """\t/* Re-encode both rates at the chosen shift. */
\tplcr_get_inforate(cir_bps, fpp_shift, &integer, &fraction);
\t*cir = (u32)((integer << 16) | (fraction & 0xFFFF));
\tplcr_get_inforate(pir_bps, fpp_shift, &integer, &fraction);"""

PLCR_RATE_ENCODE_NEW = """\t/* Re-encode both rates at the chosen shift. */
\tplcr_get_inforate(cir_bps, fpp_shift, pkt_mode, &integer, &fraction);
\t*cir = (u32)((integer << 16) | (fraction & 0xFFFF));
\tplcr_get_inforate(pir_bps, fpp_shift, pkt_mode, &integer, &fraction);"""

PLCR_BUILD_OLD = """\tplcr_calc_rates(hw->cir_bps, hw->pir_bps, hw->cbs_bytes,
\t\t\thw->pbs_bytes, &cir, &cbs, &pir_eir, &pbs_ebs, &fpp);

\tpemode = FMAN_PLCR_PEMODE_PI | FMAN_PLCR_PEMODE_ALG_RFC2698;
\tif (!hw->color_aware)
\t\tpemode |= FMAN_PLCR_PEMODE_CBLND;\t/* colour-blind */
\t/* byte mode (PKT clear), L2 frame length, rollback L2 (RBFLS clear) */
\tpemode |= FMAN_PLCR_PEMODE_FLS_L2;
\tpemode |= (fpp << FMAN_PLCR_PEMODE_FPP_SHIFT);"""

PLCR_BUILD_NEW = """\tplcr_calc_rates(hw->cir_bps, hw->pir_bps, hw->cbs_bytes,
\t\t\thw->pbs_bytes, hw->pkt_mode,
\t\t\t&cir, &cbs, &pir_eir, &pbs_ebs, &fpp);

\tpemode = FMAN_PLCR_PEMODE_PI | FMAN_PLCR_PEMODE_ALG_RFC2698;
\tif (!hw->color_aware)
\t\tpemode |= FMAN_PLCR_PEMODE_CBLND;\t/* colour-blind */
\t/* Packet mode sets PEMODE_PKT with FLS_L2 clear; byte mode sets FLS_L2. */
\tif (hw->pkt_mode)
\t\tpemode |= FMAN_PLCR_PEMODE_PKT;
\telse
\t\tpemode |= FMAN_PLCR_PEMODE_FLS_L2;
\tpemode |= (fpp << FMAN_PLCR_PEMODE_FPP_SHIFT);"""

PLCR_INSTALL_OLD = """\tif (!pcd || !hw)
\t\treturn -EINVAL;
\tif (port_id < 1 || port_id > 63)
\t\treturn -EINVAL;

\t/* Reject zero/out-of-range rates and zero bursts before touching HW. */
\tif (hw->cir_bps == 0 || hw->cbs_bytes == 0)
\t\treturn -EINVAL;
\tif (hw->cir_bps > FMAN_PLCR_MAX_BPS || hw->pir_bps > FMAN_PLCR_MAX_BPS)
\t\treturn -ERANGE;
\t/* RFC2698 requires PIR >= CIR and non-zero PBS when trTCM is active. */
\tif (hw->trtcm && (hw->pir_bps < hw->cir_bps || hw->pbs_bytes == 0))
\t\treturn -ERANGE;

\tp = kzalloc(sizeof(*p), GFP_KERNEL);
\tif (!p)
\t\treturn -ENOMEM;
\tINIT_LIST_HEAD(&p->node);
\tp->pcd = pcd;
\tp->port_id = port_id;
\tp->profile_id = profile_id;
\tp->drop_yellow = hw->drop_yellow;

\t/* Encode the 16-word silicon image before locking. */
\tplcr_build_profile(hw, &regs);

\t/* Serialize slot ownership + HW programming under pcd->lock so a
\t * concurrent destroy or cross-port install cannot race or collide. */
\tpcd_lock = fman_pcd_get_lock(pcd);
\tmutex_lock(pcd_lock);
\tclash = plcr_find_slot_locked(pcd, profile_id);
\tif (clash && clash->port_id != port_id) {
\t\tmutex_unlock(pcd_lock);
\t\tkfree(p);
\t\treturn -EBUSY;
\t}

\tplcr_commit_profile(pcd, profile_id, &regs);
\tplcr_enable_block(pcd);
\tplcr_set_port_window(pcd, port_id, profile_id, 1);"""

PLCR_INSTALL_NEW = """\tif (!pcd || !hw)
\t\treturn -EINVAL;
\tif (hw->no_pmr ? (port_id > 63) : (port_id < 1 || port_id > 63))
\t\treturn -EINVAL;

\t/* Reject zero/out-of-range rates and zero bursts before touching HW. */
\tif (hw->cir_bps == 0 || hw->cbs_bytes == 0)
\t\treturn -EINVAL;
\tif (hw->pkt_mode) {
\t\tif (hw->cir_bps > FMAN_PLCR_MAX_PKT_RATE ||
\t\t    hw->pir_bps > FMAN_PLCR_MAX_PKT_RATE ||
\t\t    hw->cbs_bytes > FMAN_PLCR_MAX_PKT_BURST ||
\t\t    hw->pbs_bytes > FMAN_PLCR_MAX_PKT_BURST)
\t\t\treturn -ERANGE;
\t} else {
\t\tif (hw->cir_bps > FMAN_PLCR_MAX_BPS || hw->pir_bps > FMAN_PLCR_MAX_BPS)
\t\t\treturn -ERANGE;
\t}
\t/* RFC2698 requires PIR >= CIR and non-zero PBS when trTCM is active. */
\tif (hw->trtcm && (hw->pir_bps < hw->cir_bps || hw->pbs_bytes == 0))
\t\treturn -ERANGE;

\tp = kzalloc(sizeof(*p), GFP_KERNEL);
\tif (!p)
\t\treturn -ENOMEM;
\tINIT_LIST_HEAD(&p->node);
\tp->pcd = pcd;
\tp->port_id = port_id;
\tp->profile_id = profile_id;
\tp->drop_yellow = hw->drop_yellow;
\tp->no_pmr = hw->no_pmr;

\t/* Encode the 16-word silicon image before locking. */
\tplcr_build_profile(hw, &regs);

\t/* Serialize slot ownership + HW programming under pcd->lock so a
\t * concurrent destroy or cross-port install cannot race or collide. */
\tpcd_lock = fman_pcd_get_lock(pcd);
\tmutex_lock(pcd_lock);
\tclash = plcr_find_slot_locked(pcd, profile_id);
\tif (clash && (clash->port_id != port_id || clash->no_pmr != hw->no_pmr)) {
\t\tmutex_unlock(pcd_lock);
\t\tkfree(p);
\t\treturn -EBUSY;
\t}

\tplcr_commit_profile(pcd, profile_id, &regs);
\tplcr_enable_block(pcd);
\tif (!hw->no_pmr)
\t\tplcr_set_port_window(pcd, port_id, profile_id, 1);"""

PLCR_DESTROY_OLD = """\tif (p) {
\t\tlist_del(&p->node);
\t\t/* Close the per-port profile window (VALID -> 0) and disarm
\t\t * the silicon profile while still holding pcd->lock. */
\t\tplcr_clear_port_window(pcd, port_id);
\t\tplcr_invalidate_profile(pcd, profile_id);
\t}"""

PLCR_DESTROY_NEW = """\tif (p) {
\t\tlist_del(&p->node);
\t\t/* Close the per-port profile window (VALID -> 0) and disarm
\t\t * the silicon profile while still holding pcd->lock. */
\t\tif (!p->no_pmr)
\t\t\tplcr_clear_port_window(pcd, port_id);
\t\tplcr_invalidate_profile(pcd, profile_id);
\t}"""

PLCR_DESTROY_ALL_OLD = """\t\tlist_for_each_entry_safe(p, tmp, head, node) {
\t\t\tlist_del(&p->node);
\t\t\tplcr_clear_port_window(pcd, p->port_id);
\t\t\tplcr_invalidate_profile(pcd, p->profile_id);
\t\t\tkfree(p);
\t\t}"""

PLCR_DESTROY_ALL_NEW = """\t\tlist_for_each_entry_safe(p, tmp, head, node) {
\t\t\tlist_del(&p->node);
\t\t\tif (!p->no_pmr)
\t\t\t\tplcr_clear_port_window(pcd, p->port_id);
\t\t\tplcr_invalidate_profile(pcd, p->profile_id);
\t\t\tkfree(p);
\t\t}"""

PCD_VALIDATE_OLD = """\t/* F-343 (W1-6c): validate NAT-T inbound 0x06+0x17+0x03 record bounds. */
\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_NATT_INBOUND)) {
\t\tif (stats || (l2_dst || l2_src || eth_type) ||
\t\t    (nat && nat->flags) || vlan->egress_mtu ||
\t\t    vlan->dscp_fq_map || !fqid ||
\t\t    (vlan->flags & ~FMAN_PCD_VLANF_NATT_INBOUND))
\t\t\treturn -EINVAL;
\t}"""

PCD_VALIDATE_NEW = """\t/* F-343 (W1-6c): validate NAT-T inbound 0x06+0x17+0x03 record bounds. */
\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_NATT_INBOUND)) {
\t\tif (stats || (l2_dst || l2_src || eth_type) ||
\t\t    (nat && nat->flags) || vlan->egress_mtu ||
\t\t    vlan->dscp_fq_map || vlan->sec_police || !fqid ||
\t\t    (vlan->flags & ~FMAN_PCD_VLANF_NATT_INBOUND))
\t\t\treturn -EINVAL;
\t}
\t/* F-344 (W1-6f): SEC packet-mode policing piggybacks on 0x05 PREEMPTIVE_CHECKS. */
\tif (vlan && vlan->sec_police) {
\t\tif (!(l2_dst && l2_src && eth_type) || !vlan->egress_mtu ||
\t\t    vlan->egress_mtu < 576 || vlan->egress_mtu == 0xffff ||
\t\t    (vlan->flags & (FMAN_PCD_VLANF_BRIDGE |
\t\t\t\t    FMAN_PCD_VLANF_OH_FRAG)))
\t\t\treturn -EINVAL;
\t}"""

PCD_SEAL_OLD = """\t\t\tif (pre_off) {
\t\t\t\tu32 w2 = t->pcd->fe_frag_off & 0x00ffffffU;

\t\t\t\tif (vlan->flags & FMAN_PCD_VLANF_FRAG_DISABLE)
\t\t\t\t\tw2 |= (0x08U << 24);\t/* F-342: NXP FRAG_DISABLE (1<<3) */
\t\t\t\tr[pre_off + 0] = (u8)(enqueue_off - pre_off);
\t\t\t\tr[pre_off + 1] = 0x01 | (eth_type == 0x0800 ? 0x02 : 0);
\t\t\t\t*(__be16 *)(r + enqueue_off + 0) =
\t\t\t\t\tcpu_to_be16(vlan->egress_mtu);
\t\t\t\t*(r + enqueue_off + 3) = (u8)frag_bpid;
\t\t\t\t*(__be32 *)(r + enqueue_off + 12) = cpu_to_be32(w2);
\t\t\t}"""

PCD_SEAL_NEW = """\t\t\tif (pre_off) {
\t\t\t\tu32 w2 = t->pcd->fe_frag_off & 0x00ffffffU;
\t\t\t\tu8 op_mask = 0x01 | (eth_type == 0x0800 ? 0x02 : 0);

\t\t\t\tif (vlan->flags & FMAN_PCD_VLANF_FRAG_DISABLE)
\t\t\t\t\tw2 |= (0x08U << 24);\t/* F-342: NXP FRAG_DISABLE (1<<3) */
\t\t\t\tif (vlan->sec_police) {
\t\t\t\t\top_mask |= 0x04;\t/* F-344: PREEMPT_POLICE_PKT */
\t\t\t\t\tr[pre_off + 3] = vlan->sec_plcr_pp_no;
\t\t\t\t}
\t\t\t\tr[pre_off + 0] = (u8)(enqueue_off - pre_off);
\t\t\t\tr[pre_off + 1] = op_mask;
\t\t\t\t*(__be16 *)(r + enqueue_off + 0) =
\t\t\t\t\tcpu_to_be16(vlan->egress_mtu);
\t\t\t\t*(r + enqueue_off + 3) = (u8)frag_bpid;
\t\t\t\t*(__be32 *)(r + enqueue_off + 12) = cpu_to_be32(w2);
\t\t\t}"""

PCD_FLOW_ADD_OLD = """\t\tstruct fman_pcd_vlan_params _vlan = {
\t\t\t.flags     = action->vlan_flags,
\t\t\t.ingress_vid = action->vlan_ingress_vid,
\t\t\t.push_tci  = action->vlan_push_tci,
\t\t\t.push_tpid = action->vlan_push_tpid,
\t\t\t.pppoe_sid = action->pppoe_sid,\t/* F-261 */
\t\t\t.egress_mtu = action->egress_mtu,\t/* F-262 */
\t\t\t.dscp_fq_map = action->dscp_fq_map,\t/* F-328 */
\t\t};"""

PCD_FLOW_ADD_NEW = """\t\tstruct fman_pcd_vlan_params _vlan = {
\t\t\t.flags     = action->vlan_flags,
\t\t\t.ingress_vid = action->vlan_ingress_vid,
\t\t\t.push_tci  = action->vlan_push_tci,
\t\t\t.push_tpid = action->vlan_push_tpid,
\t\t\t.pppoe_sid = action->pppoe_sid,\t/* F-261 */
\t\t\t.egress_mtu = action->egress_mtu,\t/* F-262 */
\t\t\t.dscp_fq_map = action->dscp_fq_map,\t/* F-328 */
\t\t\t.sec_plcr_pp_no = action->sec_plcr_pp_no,\t/* F-344 */
\t\t\t.sec_police = action->sec_police,\t/* F-344 */
\t\t};"""

PCD_CALL_OLD = """\t\t\t\t\t\t (action->vlan_flags ||
\t\t\t\t\t\t  action->egress_mtu ||
\t\t\t\t\t\t  action->dscp_fq_map) ? &_vlan : NULL,"""

PCD_CALL_NEW = """\t\t\t\t\t\t (action->vlan_flags ||
\t\t\t\t\t\t  action->egress_mtu ||
\t\t\t\t\t\t  action->dscp_fq_map ||
\t\t\t\t\t\t  action->sec_police) ? &_vlan : NULL,"""

EDITS = {
    "include/linux/fsl/fman_pcd.h": [
        (HDR_ACTION_OLD, HDR_ACTION_NEW, 1),
        (HDR_VLAN_OLD, HDR_VLAN_NEW, 1),
        (HDR_PLCR_OLD, HDR_PLCR_NEW, 1),
    ],
    FMAN + "fman_pcd_plcr.c": [
        (PLCR_CONST_OLD, PLCR_CONST_NEW, 1),
        (PLCR_STRUCT_OLD, PLCR_STRUCT_NEW, 1),
        (PLCR_RATE_HDR_OLD, PLCR_RATE_HDR_NEW, 1),
        (PLCR_RATE_ENCODE_OLD, PLCR_RATE_ENCODE_NEW, 1),
        (PLCR_BUILD_OLD, PLCR_BUILD_NEW, 1),
        (PLCR_INSTALL_OLD, PLCR_INSTALL_NEW, 1),
        (PLCR_DESTROY_OLD, PLCR_DESTROY_NEW, 1),
        (PLCR_DESTROY_ALL_OLD, PLCR_DESTROY_ALL_NEW, 1),
    ],
    FMAN + "fman_pcd.c": [
        (PCD_VALIDATE_OLD, PCD_VALIDATE_NEW, 1),
        (PCD_SEAL_OLD, PCD_SEAL_NEW, 1),
        (PCD_FLOW_ADD_OLD, PCD_FLOW_ADD_NEW, 1),
        (PCD_CALL_OLD, PCD_CALL_NEW, 1),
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
