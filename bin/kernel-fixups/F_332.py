"""F-332: 4-core hardware RSS on FMan ehash MISS and F-266 TCP control punt.

Eliminates the CPU0 single-FQ bottleneck on ASK2 S1 engaged ports by:
  1. Allocating a per-port secondary direct-enqueue RSS KeyGen scheme
     (top-down 31 down to prim_id+1, bound in the port's SPB so NIA_KG_DIRECT
     never raises FM_FD_ERR_NO_SCHEME, with kgse_mode=0x80500002 BMI enqueue,
     kgse_ekfc=0x00180006, 128 hashed PCD FQs across all 4 CPU portals).
     Normal RX ascending SI-walk hits prim_id (0..4, mv=0) first; only ehash
     MISS and F-266 TCP control punt jump directly to rss_sid.
  2. Programming both primary row-0 en_exthash_node (fman_pcd_fe_node_set_miss_kg)
     and F-323/F-324 G4/G5b class nodes (rows 1..3) with
     EN_EHASH_MISS_ACTION_NIA (w0[31:30]=0b01) and w3 = 0x00480100 | rss_sid.
  3. Verifying next_engine==0 RSS scheme registers (kgse_ekfc, kgse_hc,
     kgse_bmch, kgse_dv0/dv1, kgse_gec[0..7]) in keygen_scheme_setup_verified().
  4. Upgrading F-266 TCP control punt (TCP HXS slot 10) on ports with a live
     miss_rss scheme to a per-port 10-word (3-slot) program in the [0x100..0x7fc]
     parser arena (authentic NXP fmc --sp_only output) that sets
     $nia = $hpnia = 0x00480100 | rss_sid and exits via CLM; JMP RETURN_HXS so
     the TCP hard parser populates L4Offset/L4R/ports (4-tuple RSS!) and
     preserves HW L4 checksum verification (FM_FD_STAT_L4CV).
  5. Preserving strict F-310/F-311/F-329 ordering, lock ordering
     (fman->cc_port_lock -> pcd->lock; fman_pcd_punt_lock -> pcd->lock),
     fail-closed retention on unbind/clear/restore faults, and byte-exact
     S1->S0 pcd-snapshot parity.

Must run after F-310, F-311, F-323, F-324, F-329. Idempotent; count-gated.
"""

import sys

KG_INT_H = "drivers/net/ethernet/freescale/fman/fman_keygen_internal.h"
KG_C = "drivers/net/ethernet/freescale/fman/fman_keygen.c"
PCD_INT_H = "drivers/net/ethernet/freescale/fman/fman_pcd_internal.h"
PCD_KG_C = "drivers/net/ethernet/freescale/fman/fman_pcd_kg.c"
PCD_C = "drivers/net/ethernet/freescale/fman/fman_pcd.c"

MARK = "F-332"

KG_INT_H_EDITS = [
    (
        "add miss_rss flag to struct keygen_scheme",
        "\tbool custom_gec;\t/* F-323: write explicit gec[0..7] + ekfc */\n"
        "\tu32 gec[8];\n"
        "};\n",
        "\tbool custom_gec;\t/* F-323: write explicit gec[0..7] + ekfc */\n"
        "\tu32 gec[8];\n"
        "\tbool miss_rss;\t\t/* F-332: per-port secondary 4-core RSS miss scheme */\n"
        "};\n",
    ),
]

KG_C_EDITS = [
    (
        "verify next_engine==0 RSS scheme registers in keygen_scheme_setup_verified",
        "\t} else if (scheme->ekfc_only) {\n"
        "\t\tif (rb.kgse_ekfc != scheme->ekfc) {\n"
        "\t\t\tkeygen->indirect_faulted = true;\n"
        "\t\t\tpr_err(\"F-323 scheme %u ekfc readback 0x%08x != 0x%08x (fenced)\\n\",\n"
        "\t\t\t       scheme_id, rb.kgse_ekfc, scheme->ekfc);\n"
        "\t\t\terr = -EIO;\n"
        "\t\t\tgoto out;\n"
        "\t\t}\n"
        "\t\tfor (i = 0; i < FM_KG_NUM_OF_GENERIC_REGS; i++) {\n"
        "\t\t\tif (rb.kgse_gec[i]) {\n"
        "\t\t\t\tkeygen->indirect_faulted = true;\n"
        "\t\t\t\tpr_err(\"F-323 scheme %u ekfc_only gec[%d]=0x%08x non-zero (fenced)\\n\",\n"
        "\t\t\t\t       scheme_id, i, rb.kgse_gec[i]);\n"
        "\t\t\t\terr = -EIO;\n"
        "\t\t\t\tgoto out;\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n",
        "\t} else if (scheme->ekfc_only) {\n"
        "\t\tif (rb.kgse_ekfc != scheme->ekfc) {\n"
        "\t\t\tkeygen->indirect_faulted = true;\n"
        "\t\t\tpr_err(\"F-323 scheme %u ekfc readback 0x%08x != 0x%08x (fenced)\\n\",\n"
        "\t\t\t       scheme_id, rb.kgse_ekfc, scheme->ekfc);\n"
        "\t\t\terr = -EIO;\n"
        "\t\t\tgoto out;\n"
        "\t\t}\n"
        "\t\tfor (i = 0; i < FM_KG_NUM_OF_GENERIC_REGS; i++) {\n"
        "\t\t\tif (rb.kgse_gec[i]) {\n"
        "\t\t\t\tkeygen->indirect_faulted = true;\n"
        "\t\t\t\tpr_err(\"F-323 scheme %u ekfc_only gec[%d]=0x%08x non-zero (fenced)\\n\",\n"
        "\t\t\t\t       scheme_id, i, rb.kgse_gec[i]);\n"
        "\t\t\t\terr = -EIO;\n"
        "\t\t\t\tgoto out;\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t} else if (scheme->next_engine == 0 && scheme->use_hashing &&\n"
        "\t\t   !scheme->ekfc) {\n"
        "\t\t/* F-332: verify 4-core RSS hash/ekfc/defaults readback. */\n"
        "\t\tu32 expected_hc = ((scheme->hash_fqid_count - 1) <<\n"
        "\t\t\t\t   DEFAULT_HASH_DIST_FQID_SHIFT) |\n"
        "\t\t\t\t  (scheme->hashShift <<\n"
        "\t\t\t\t   KG_SCH_HASH_CONFIG_SHIFT_SHIFT) |\n"
        "\t\t\t\t  (scheme->symmetric_hash ?\n"
        "\t\t\t\t   KG_SCH_HASH_CONFIG_SYM : 0);\n"
        "\n"
        "\t\tif (rb.kgse_ekfc != 0x00180006U ||\n"
        "\t\t    rb.kgse_hc != expected_hc ||\n"
        "\t\t    rb.kgse_bmch || rb.kgse_ekdv ||\n"
        "\t\t    rb.kgse_dv0 != DEFAULT_HASH_KEY_IPv4_ADDR ||\n"
        "\t\t    rb.kgse_dv1 != DEFAULT_HASH_KEY_L4_PORT ||\n"
        "\t\t    rb.kgse_ccbs || rb.kgse_ppc || rb.kgse_om) {\n"
        "\t\t\tkeygen->indirect_faulted = true;\n"
        "\t\t\tpr_err(\"F-332 scheme %u RSS readback mismatch (fenced): ekfc=0x%08x hc=0x%08x(exp 0x%08x) bmch=0x%08x dv0=0x%08x dv1=0x%08x\\n\",\n"
        "\t\t\t       scheme_id, rb.kgse_ekfc, rb.kgse_hc,\n"
        "\t\t\t       expected_hc, rb.kgse_bmch, rb.kgse_dv0,\n"
        "\t\t\t       rb.kgse_dv1);\n"
        "\t\t\terr = -EIO;\n"
        "\t\t\tgoto out;\n"
        "\t\t}\n"
        "\t\tfor (i = 0; i < FM_KG_NUM_OF_GENERIC_REGS; i++) {\n"
        "\t\t\tif (rb.kgse_gec[i]) {\n"
        "\t\t\t\tkeygen->indirect_faulted = true;\n"
        "\t\t\t\tpr_err(\"F-332 scheme %u RSS gec[%d]=0x%08x non-zero (fenced)\\n\",\n"
        "\t\t\t\t       scheme_id, i, rb.kgse_gec[i]);\n"
        "\t\t\t\terr = -EIO;\n"
        "\t\t\t\tgoto out;\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}\n",
    ),
]

PCD_INT_H_EDITS = [
    (
        "declare fman_pcd_fe_node_set_miss_kg",
        "void fman_pcd_fe_node_set_miss_nia(struct fman_pcd *pcd, u32 node_off,\n"
        "\t\t\t\t   u32 nia);\n",
        "void fman_pcd_fe_node_set_miss_nia(struct fman_pcd *pcd, u32 node_off,\n"
        "\t\t\t\t   u32 nia);\n"
        "/* F-332: program en_exthash_node miss NIA -> 4-core RSS scheme + readback. */\n"
        "int fman_pcd_fe_node_set_miss_kg(struct fman_pcd *pcd, u32 node_off,\n"
        "\t\t\t\t u8 rss_sid);\n",
    ),
    (
        "declare fman_pcd_kg_port_get_miss_rss_scheme",
        "int fman_pcd_kg_scheme_get_spc(struct fman_pcd *pcd, u8 scheme_id, u32 *spc);\n",
        "int fman_pcd_kg_scheme_get_spc(struct fman_pcd *pcd, u8 scheme_id, u32 *spc);\n"
        "/* F-332: look up port's secondary miss_rss scheme id (0 or -ENOENT). */\n"
        "int fman_pcd_kg_port_get_miss_rss_scheme(struct fman_pcd *pcd,\n"
        "\t\t\t\t\t u8 hw_port_id, u8 *scheme_id_out);\n",
    ),
]

PCD_KG_C_EDITS = [
    (
        "include linux/delay.h and linux/log2.h in fman_pcd_kg.c",
        "#include <linux/types.h>\n",
        "#include <linux/types.h>\n"
        "#include <linux/delay.h>\t/* F-332 */\n"
        "#include <linux/log2.h>\t/* F-332 */\n",
    ),
    (
        "skip miss_rss schemes in kg_find_port_scheme",
        "\tfor (i = 0; i < FM_KG_MAX_NUM_OF_SCHEMES; i++) {\n"
        "\t\tif (keygen->schemes[i].used &&\n"
        "\t\t    keygen->schemes[i].hw_port_id == hw_port_id) {\n",
        "\tfor (i = 0; i < FM_KG_MAX_NUM_OF_SCHEMES; i++) {\n"
        "\t\tif (keygen->schemes[i].used &&\n"
        "\t\t    !keygen->schemes[i].miss_rss &&\n"
        "\t\t    keygen->schemes[i].hw_port_id == hw_port_id) {\n",
    ),
    (
        "add fman_pcd_kg_port_get_miss_rss_scheme helper",
        "int fman_pcd_kg_port_detach_cc(struct fman_pcd *pcd, u8 hw_port_id)\n",
        "/* F-332: look up a port's secondary 4-core RSS miss scheme id. */\n"
        "int fman_pcd_kg_port_get_miss_rss_scheme(struct fman_pcd *pcd,\n"
        "\t\t\t\t\t u8 hw_port_id, u8 *scheme_id_out)\n"
        "{\n"
        "\tstruct fman_keygen *keygen;\n"
        "\tstruct fman *fman;\n"
        "\tstruct mutex *lock;\n"
        "\tint i, err = -ENOENT;\n"
        "\n"
        "\tif (!pcd || !scheme_id_out)\n"
        "\t\treturn -EINVAL;\n"
        "\tfman = fman_pcd_get_fman(pcd);\n"
        "\tif (!fman || !fman->keygen)\n"
        "\t\treturn -ENXIO;\n"
        "\tkeygen = fman->keygen;\n"
        "\tlock = fman_pcd_get_lock(pcd);\n"
        "\tmutex_lock(lock);\n"
        "\tfor (i = FM_KG_MAX_NUM_OF_SCHEMES - 1; i >= 0; i--) {\n"
        "\t\tif (keygen->schemes[i].used &&\n"
        "\t\t    keygen->schemes[i].miss_rss &&\n"
        "\t\t    keygen->schemes[i].hw_port_id == hw_port_id) {\n"
        "\t\t\t*scheme_id_out = (u8)i;\n"
        "\t\t\terr = 0;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\t}\n"
        "\tmutex_unlock(lock);\n"
        "\treturn err;\n"
        "}\n"
        "\n"
        "int fman_pcd_kg_port_detach_cc(struct fman_pcd *pcd, u8 hw_port_id)\n",
    ),
    (
        "wire miss_rss scheme allocation and rollback into fman_pcd_kg_port_arm_fe",
        "\tstruct keygen_scheme saved;\t/* F-311 */\n"
        "\tu32 miss_fqid;\n"
        "\tu8 id;\n"
        "\tint err;\n",
        "\tstruct keygen_scheme saved;\t/* F-311 */\n"
        "\tstruct keygen_scheme *rss_slot = NULL;\n"
        "\tu32 miss_fqid;\n"
        "\tbool want_rss = false;\n"
        "\tu8 id, rss_sid = 0;\n"
        "\tint i, err;\n",
    ),
    (
        "allocate/bind miss_rss scheme before node miss NIA and RCCB in arm_fe",
        "\t/* F-186(miss-fqid-capture): the node word3 miss action is a\n"
        "\t * direct ENQUE to the scheme's OWN base FQID (E25: cross-port\n"
        "\t * fqb enqueues drop in the dpaa driver -- the FD's buffer\n"
        "\t * belongs to the frame's own BM pool). Captured under the lock,\n"
        "\t * re-checked below before the scheme goes live.\n"
        "\t */\n"
        "\tmiss_fqid = slot->base_fqid;\n"
        "\tmutex_unlock(lock);\n"
        "\n"
        "\t/* F-186(miss-fqid-commit): complete the vendor node before it\n"
        "\t * goes live -- with miss_action_type = ENQUE (F-186(enque-miss)),\n"
        "\t * word3 is the miss FQID: a direct enqueue to the scheme's own\n"
        "\t * base FQID (slot->base_fqid, e.g. 0x300 for eth4). E25 proved\n"
        "\t * the F-185 KG-direct NIA form loops forever on 210.10.1 and\n"
        "\t * cross-port fqb enqueues drop in the dpaa driver. No-op unless\n"
        "\t * engage built the node form. The node is not reachable until\n"
        "\t * RCCB below; it lands before fman_port_set_cc_base() asserts\n"
        "\t * the first-port EXTC SYNC.\n"
        "\t */\n"
        "\tfman_pcd_fe_node_set_miss_nia(pcd, fe_enter_off, miss_fqid);\n"
        "\n"
        "\t/* F-311: first hardware write. RCCB + first-port SYNC + CC_EN while\n"
        "\t * the scheme is still RSS (KGSE_CCBS 0: no CC walk). On failure the\n"
        "\t * scheme was never touched, so RCCB is simply cleared again.\n"
        "\t */\n"
        "\t*programming_started = true;\n"
        "\terr = fman_port_set_cc_base(rxport, fe_enter_off);\n"
        "\tif (err) {\n"
        "\t\t(void)fman_port_set_cc_base(rxport, 0);\n"
        "\t\treturn err;\n"
        "\t}\n"
        "\n"
        "\tmutex_lock(lock);\n"
        "\tslot = kg_find_port_scheme(keygen, hw_port_id, &id);\n"
        "\tif (!slot || slot->base_fqid != miss_fqid) {\n"
        "\t\terr = slot ? -EBUSY : -ENODEV;\n"
        "\t\tmutex_unlock(lock);\n"
        "\t\tpr_err(\"fman_pcd: F-311 port 0x%02x scheme changed during arm (%d); RCCB cleared\\n\",\n"
        "\t\t       hw_port_id, err);\n"
        "\t\t(void)fman_port_set_cc_base(rxport, 0);\n"
        "\t\treturn err;\n"
        "\t}\n",
        "\tfor (i = 0; i < FM_KG_MAX_NUM_OF_SCHEMES; i++) {\n"
        "\t\tif (keygen->schemes[i].used && keygen->schemes[i].miss_rss &&\n"
        "\t\t    keygen->schemes[i].hw_port_id == hw_port_id) {\n"
        "\t\t\tmutex_unlock(lock);\n"
        "\t\t\treturn -EBUSY;\n"
        "\t\t}\n"
        "\t}\n"
        "\tmiss_fqid = slot->base_fqid;\n"
        "\twant_rss = slot->use_hashing && slot->hash_fqid_count > 1 &&\n"
        "\t\t   is_power_of_2(slot->hash_fqid_count);\n"
        "\tif (want_rss) {\n"
        "\t\t/* F-332: allocate secondary 4-core RSS miss scheme strictly\n"
        "\t\t * top-down (> primary id) so ascending SI-walk always hits\n"
        "\t\t * primary first, while binding in SPB permits NIA_KG_DIRECT.\n"
        "\t\t */\n"
        "\t\tfor (i = FM_KG_MAX_NUM_OF_SCHEMES - 1; i > (int)id; i--) {\n"
        "\t\t\tif (!keygen->schemes[i].used) {\n"
        "\t\t\t\trss_sid = (u8)i;\n"
        "\t\t\t\trss_slot = &keygen->schemes[i];\n"
        "\t\t\t\tbreak;\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t\tif (!rss_slot) {\n"
        "\t\t\t/* No free scheme above the primary: keep the F-186\n"
        "\t\t\t * single-FQ ENQUE miss rather than faulting the arm.\n"
        "\t\t\t */\n"
        "\t\t\tpr_warn_ratelimited(\"fman_pcd: F-332 port 0x%02x no free KG scheme above %u; MISS stays single-FQ\\n\",\n"
        "\t\t\t\t\t    hw_port_id, id);\n"
        "\t\t\twant_rss = false;\n"
        "\t\t}\n"
        "\t}\n"
        "\tif (want_rss) {\n"
        "\t\tmemset(rss_slot, 0, sizeof(*rss_slot));\n"
        "\t\trss_slot->hw_port_id = hw_port_id;\n"
        "\t\trss_slot->base_fqid = slot->base_fqid;\n"
        "\t\trss_slot->use_hashing = true;\n"
        "\t\trss_slot->hash_fqid_count = slot->hash_fqid_count;\n"
        "\t\trss_slot->hashShift = slot->hashShift;\n"
        "\t\trss_slot->symmetric_hash = slot->symmetric_hash;\n"
        "\t\trss_slot->next_engine = 0;\t/* 0x80500002 BMI enqueue */\n"
        "\t\trss_slot->miss_rss = true;\n"
        "\t\t*programming_started = true;\n"
        "\t\terr = keygen_scheme_setup_verified(keygen, rss_sid);\n"
        "\t\tif (err) {\n"
        "\t\t\tif (keygen_scheme_clear(keygen, rss_sid)) {\n"
        "\t\t\t\trss_slot->used = true;\n"
        "\t\t\t\trss_slot->miss_rss = true;\n"
        "\t\t\t}\n"
        "\t\t\tmutex_unlock(lock);\n"
        "\t\t\treturn err;\n"
        "\t\t}\n"
        "\t\terr = keygen_bind_port_to_schemes(keygen, rss_sid, true);\n"
        "\t\tif (err) {\n"
        "\t\t\tif (keygen_scheme_clear(keygen, rss_sid)) {\n"
        "\t\t\t\trss_slot->used = true;\n"
        "\t\t\t\trss_slot->miss_rss = true;\n"
        "\t\t\t}\n"
        "\t\t\tmutex_unlock(lock);\n"
        "\t\t\treturn err;\n"
        "\t\t}\n"
        "\t}\n"
        "\tmutex_unlock(lock);\n"
        "\n"
        "\tif (want_rss) {\n"
        "\t\terr = fman_pcd_fe_node_set_miss_kg(pcd, fe_enter_off, rss_sid);\n"
        "\t\tif (err) {\n"
        "\t\t\tmutex_lock(lock);\n"
        "\t\t\tif (!keygen_bind_port_to_schemes(keygen, rss_sid, false))\n"
        "\t\t\t\tif (keygen_scheme_clear(keygen, rss_sid)) {\n"
        "\t\t\t\t\tkeygen->schemes[rss_sid].used = true;\n"
        "\t\t\t\t\tkeygen->schemes[rss_sid].miss_rss = true;\n"
        "\t\t\t\t}\n"
        "\t\t\tmutex_unlock(lock);\n"
        "\t\t\treturn err;\n"
        "\t\t}\n"
        "\t} else {\n"
        "\t\t*programming_started = true;\n"
        "\t\tfman_pcd_fe_node_set_miss_nia(pcd, fe_enter_off, miss_fqid);\n"
        "\t}\n"
        "\n"
        "\t/* F-311 / F-329: pcd->lock MUST be unlocked before set_cc_base(). */\n"
        "\terr = fman_port_set_cc_base(rxport, fe_enter_off);\n"
        "\tif (err) {\n"
        "\t\t(void)fman_port_set_cc_base(rxport, 0);\n"
        "\t\tif (want_rss) {\n"
        "\t\t\tmutex_lock(lock);\n"
        "\t\t\tif (!keygen_bind_port_to_schemes(keygen, rss_sid, false))\n"
        "\t\t\t\tif (keygen_scheme_clear(keygen, rss_sid)) {\n"
        "\t\t\t\t\tkeygen->schemes[rss_sid].used = true;\n"
        "\t\t\t\t\tkeygen->schemes[rss_sid].miss_rss = true;\n"
        "\t\t\t\t}\n"
        "\t\t\tmutex_unlock(lock);\n"
        "\t\t}\n"
        "\t\treturn err;\n"
        "\t}\n"
        "\n"
        "\tmutex_lock(lock);\n"
        "\tslot = kg_find_port_scheme(keygen, hw_port_id, &id);\n"
        "\tif (!slot || slot->base_fqid != miss_fqid) {\n"
        "\t\terr = slot ? -EBUSY : -ENODEV;\n"
        "\t\tmutex_unlock(lock);\n"
        "\t\tpr_err(\"fman_pcd: F-311 port 0x%02x scheme changed during arm (%d); RCCB cleared\\n\",\n"
        "\t\t       hw_port_id, err);\n"
        "\t\t(void)fman_port_set_cc_base(rxport, 0);\n"
        "\t\tif (want_rss) {\n"
        "\t\t\tmutex_lock(lock);\n"
        "\t\t\tif (!keygen_bind_port_to_schemes(keygen, rss_sid, false))\n"
        "\t\t\t\tif (keygen_scheme_clear(keygen, rss_sid)) {\n"
        "\t\t\t\t\tkeygen->schemes[rss_sid].used = true;\n"
        "\t\t\t\t\tkeygen->schemes[rss_sid].miss_rss = true;\n"
        "\t\t\t\t}\n"
        "\t\t\tmutex_unlock(lock);\n"
        "\t\t}\n"
        "\t\treturn err;\n"
        "\t}\n",
    ),
    (
        "skip miss_rss in legacy v6 teardown loop in fman_pcd_kg_port_disarm_fe",
        "\t\tif (!s->used || s->hw_port_id != hw_port_id)\n"
        "\t\t\tcontinue;\n"
        "\t\tclone = (s->cc_base_offset == 1 && s->next_engine == 3) ||\n",
        "\t\tif (!s->used || s->hw_port_id != hw_port_id || s->miss_rss)\n"
        "\t\t\tcontinue;\n"
        "\t\tclone = (s->cc_base_offset == 1 && s->next_engine == 3) ||\n",
    ),
    (
        "teardown miss_rss scheme after detach/SYNC/RCCB-0/verify in fman_pcd_kg_port_disarm_fe",
        "\tfman_port_clear_kg_direct_scheme(rxport);\n"
        "\treturn fman_port_verify_fe_detached(rxport);\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(fman_pcd_kg_port_disarm_fe);\n",
        "\tfman_port_clear_kg_direct_scheme(rxport);\n"
        "\terr = fman_port_verify_fe_detached(rxport);\n"
        "\tif (err)\n"
        "\t\treturn err;\n"
        "\t/* F-332: allow any frame redispatched from FM_CTL -> KeyGen right\n"
        "\t * before INV0 cleared to exit KeyGen, then unbind + clear miss_rss.\n"
        "\t */\n"
        "\tudelay(50);\n"
        "\tmutex_lock(lock);\n"
        "\tfor (i = FM_KG_MAX_NUM_OF_SCHEMES - 1; i >= 0; i--) {\n"
        "\t\tstruct keygen_scheme *s = &keygen->schemes[i];\n"
        "\n"
        "\t\tif (!s->used || !s->miss_rss || s->hw_port_id != hw_port_id)\n"
        "\t\t\tcontinue;\n"
        "\t\terr = keygen_bind_port_to_schemes(keygen, (u8)i, false);\n"
        "\t\tif (err)\n"
        "\t\t\tbreak;\n"
        "\t\terr = keygen_scheme_clear(keygen, (u8)i);\n"
        "\t\tif (err) {\n"
        "\t\t\ts->used = true;\n"
        "\t\t\ts->miss_rss = true;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\t}\n"
        "\tmutex_unlock(lock);\n"
        "\treturn err;\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(fman_pcd_kg_port_disarm_fe);\n",
    ),
    (
        "refuse deleting miss_rss scheme via fman_pcd_kg_port_del_class_scheme",
        "\tslot = &keygen->schemes[scheme_id];\n"
        "\tif (!slot->used || slot->hw_port_id != hw_port_id) {\n"
        "\t\tmutex_unlock(lock);\n"
        "\t\treturn -ENOENT;\n"
        "\t}\n",
        "\tslot = &keygen->schemes[scheme_id];\n"
        "\tif (!slot->used || slot->hw_port_id != hw_port_id) {\n"
        "\t\tmutex_unlock(lock);\n"
        "\t\treturn -ENOENT;\n"
        "\t}\n"
        "\tif (slot->miss_rss) {\n"
        "\t\tmutex_unlock(lock);\n"
        "\t\treturn -EINVAL;\n"
        "\t}\n",
    ),
]

PCD_C_EDITS = [
    (
        "add fman_pcd_fe_node_set_miss_kg with w3-before-w0 and readback",
        "void fman_pcd_fe_node_set_miss_nia(struct fman_pcd *pcd, u32 node_off,\n"
        "\t\t\t\t   u32 nia)\n"
        "{\n"
        "\tstruct muram_info *muram = fman_get_muram(pcd->fman);\n"
        "\tvoid __iomem *nd;\n"
        "\n"
        "\tif (!muram || !node_off || list_empty(&pcd->fe_ehash_tables))\n"
        "\t\treturn;\n"
        "\tnd = (void __iomem *)(void *)\n"
        "\t\t(void *)fman_muram_offset_to_vbase(muram, node_off);\n"
        "\tiowrite32be(nia, nd + 12);\n"
        "}\n",
        "void fman_pcd_fe_node_set_miss_nia(struct fman_pcd *pcd, u32 node_off,\n"
        "\t\t\t\t   u32 nia)\n"
        "{\n"
        "\tstruct muram_info *muram = fman_get_muram(pcd->fman);\n"
        "\tvoid __iomem *nd;\n"
        "\n"
        "\tif (!muram || !node_off || list_empty(&pcd->fe_ehash_tables))\n"
        "\t\treturn;\n"
        "\tnd = (void __iomem *)(void *)\n"
        "\t\t(void *)fman_muram_offset_to_vbase(muram, node_off);\n"
        "\tiowrite32be(nia, nd + 12);\n"
        "}\n"
        "\n"
        "/* F-332: program row-0 en_exthash_node miss action to EN_EHASH_MISS_ACTION_NIA\n"
        " * (w0[31:30]=0b01) -> 0x00480100 | rss_sid (4-core direct-enqueue RSS).\n"
        " * Writes w3 before w0 and verifies both by readback.\n"
        " */\n"
        "int fman_pcd_fe_node_set_miss_kg(struct fman_pcd *pcd, u32 node_off,\n"
        "\t\t\t\t u8 rss_sid)\n"
        "{\n"
        "\tstruct muram_info *muram;\n"
        "\tvoid __iomem *nd;\n"
        "\tu32 w0, w0_new, w3;\n"
        "\n"
        "\tif (!pcd || !pcd->fman || !node_off || rss_sid >= FM_KG_MAX_NUM_OF_SCHEMES)\n"
        "\t\treturn -EINVAL;\n"
        "\tmuram = fman_get_muram(pcd->fman);\n"
        "\tif (!muram || list_empty(&pcd->fe_ehash_tables) || !pcd->fe_int_buf_off)\n"
        "\t\treturn 0;\n"
        "\tnd = (void __iomem *)(void *)fman_muram_offset_to_vbase(muram, node_off);\n"
        "\tw0 = ioread32be(nd + 0);\n"
        "\tif ((w0 & 0xC0000000U) != (2U << 30) &&\n"
        "\t    (w0 & 0xC0000000U) != (1U << 30))\n"
        "\t\treturn -EINVAL;\n"
        "\tw3 = 0x00480100U | (u32)(rss_sid & 0x1FU);\n"
        "\tw0_new = (w0 & ~0xC0000000U) | (1U << 30);\n"
        "\tiowrite32be(w3, nd + 12);\n"
        "\tiowrite32be(w0_new, nd + 0);\n"
        "\tif (ioread32be(nd + 12) != w3 || ioread32be(nd + 0) != w0_new) {\n"
        "\t\tpr_err(\"fman_pcd: F-332 node @0x%x miss NIA readback mismatch\\n\",\n"
        "\t\t       node_off);\n"
        "\t\treturn -EIO;\n"
        "\t}\n"
        "\treturn 0;\n"
        "}\n",
    ),
    (
        "refuse FE disarm if F-332 per-port TCP RSS punt is still active",
        "\tif (!test_bit(port_id, pcd->fe_port_armed))\n"
        "\t\treturn 0;\n"
        "\tclear_bit(port_id, pcd->fe_port_armed);\n",
        "\tif (!test_bit(port_id, pcd->fe_port_armed))\n"
        "\t\treturn 0;\n"
        "\t/* F-332: check TCP RSS punt and clear fe_port_armed atomically under\n"
        "\t * fman_pcd_punt_lock so ctl_punt_set() cannot race with miss_rss teardown.\n"
        "\t */\n"
        "\tif (fman_pcd_fe_begin_disarm_punt_fence(pcd, port_id)) {\n"
        "\t\tpr_warn_ratelimited(\"fman_pcd: F-332 port 0x%02x disarm refused while TCP RSS punt active\\n\",\n"
        "\t\t\t\t    port_id);\n"
        "\t\treturn -EBUSY;\n"
        "\t}\n",
    ),
    (
        "forward declare fman_pcd_fe_begin_disarm_punt_fence before __fman_pcd_fe_arm_disengage",
        "static int __fman_pcd_fe_arm_disengage(struct fman_pcd *pcd,\n",
        "/* F-332: atomically verify no TCP RSS punt active and clear fe_port_armed. */\n"
        "static int fman_pcd_fe_begin_disarm_punt_fence(struct fman_pcd *pcd,\n"
        "\t\t\t\t\t       unsigned int port_id);\n"
        "\n"
        "static int __fman_pcd_fe_arm_disengage(struct fman_pcd *pcd,\n",
    ),
    (
        "extend fman_pcd_punt_port for per-port TCP RSS punt slot state",
        "struct fman_pcd_punt_port {\n"
        "\tstruct fman_port *port;\t\t/* set while any HXS is attached */\n"
        "\tu8 hw_port_id;\n"
        "\tu8 attached;\n"
        "\tu32 saved_ssa[FMAN_PCD_PUNT_NHXS];\n"
        "};\n",
        "#define FMAN_PCD_PUNT_TCP_RSS_WORDS\t10U\n"
        "#define FMAN_PCD_PUNT_TCP_RSS_SLOTS\t3U\n"
        "struct fman_pcd_punt_port {\n"
        "\tstruct fman_port *port;\t\t/* set while any HXS is attached */\n"
        "\tu8 hw_port_id;\n"
        "\tu8 attached;\n"
        "\tu32 saved_ssa[FMAN_PCD_PUNT_NHXS];\n"
        "\t/* F-332: per-port TCP HXS 4-core RSS punt state in G4 parser arena. */\n"
        "\tbool tcp_rss_active;\n"
        "\tu8 tcp_rss_sid;\n"
        "\tu16 tcp_prs_off;\n"
        "\tu32 tcp_prev_code[FMAN_PCD_PUNT_TCP_RSS_WORDS];\n"
        "};\n",
    ),
    (
        "forward declare G4 parser arena alloc/free and add TCP RSS bytecode builder + punt_has_rss",
        "/* F-323: HXS mutual exclusion between F-266 punt and G4 class dispatch. */\n"
        "static bool fman_pcd_g4_hxs_busy_locked(u8 hw_port_id, u8 hxs_slot);\n",
        "/* F-323: HXS mutual exclusion between F-266 punt and G4 class dispatch. */\n"
        "static bool fman_pcd_g4_hxs_busy_locked(u8 hw_port_id, u8 hxs_slot);\n"
        "/* F-332: share F-323 parser arena [0x100..0x7fc] for per-port TCP RSS punt. */\n"
        "static int fman_pcd_g4_prs_alloc_locked(unsigned int nslots, u16 *off_out);\n"
        "static void fman_pcd_g4_prs_free_locked(u16 off, unsigned int nslots);\n"
        "\n"
        "/*\n"
        " * F-332: emit authentic fmc --sp_only relocated 10-word TCP SYN/FIN/RST punt\n"
        " * at @prs_off targeting @rss_sid ($nia=$hpnia=0x00480100|rss_sid) with\n"
        " * CLM; JMP RETURN_HXS so the TCP hard parser populates L4Offset/L4R/ports\n"
        " * (4-tuple RSS!) and keeps HW L4 checksum verification intact.\n"
        " */\n"
        "static int fman_pcd_punt_build_tcp_rss(u16 prs_off, u8 rss_sid,\n"
        "\t\t\t\t       u32 code[FMAN_PCD_PUNT_TCP_RSS_WORDS])\n"
        "{\n"
        "\tu32 base_pc, ret_pc, lo;\n"
        "\n"
        "\tif (!code || prs_off < 0x100U || (prs_off & 3U) ||\n"
        "\t    prs_off + FMAN_PCD_PUNT_TCP_RSS_WORDS * 4U > 0x800U ||\n"
        "\t    rss_sid >= 32U)\n"
        "\t\treturn -EINVAL;\n"
        "\tbase_pc = prs_off / 2U;\n"
        "\tret_pc = base_pc + 15U;\n"
        "\tlo = 0x0100U | (u32)(rss_sid & 0x1FU);\n"
        "\tcode[0] = 0x0000b78aU;\n"
        "\tcode[1] = 0x00da0007U;\n"
        "\tcode[2] = 0x00000000U;\n"
        "\tcode[3] = 0x00004000U | (ret_pc & 0x3FFU);\n"
        "\tcode[4] = 0x0000095fU;\n"
        "\tcode[5] = (lo << 16) | 0x0048U;\n"
        "\tcode[6] = 0x094f0000U | lo;\n"
        "\tcode[7] = 0x00480001U;\n"
        "\tcode[8] = 0x1bfe0001U;\n"
        "\tcode[9] = 0x1bfe0000U;\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "static int fman_pcd_fe_begin_disarm_punt_fence(struct fman_pcd *pcd,\n"
        "\t\t\t\t\t       unsigned int port_id)\n"
        "{\n"
        "\tunsigned int i;\n"
        "\tint ret = 0;\n"
        "\n"
        "\tmutex_lock(&fman_pcd_punt_lock);\n"
        "\tfor (i = 0; i < ARRAY_SIZE(fman_pcd_punt_ports); i++) {\n"
        "\t\tif (fman_pcd_punt_ports[i].port &&\n"
        "\t\t    fman_pcd_punt_ports[i].hw_port_id == (u8)port_id &&\n"
        "\t\t    fman_pcd_punt_ports[i].tcp_rss_active) {\n"
        "\t\t\tret = -EBUSY;\n"
        "\t\t\tbreak;\n"
        "\t\t}\n"
        "\t}\n"
        "\tif (!ret)\n"
        "\t\tclear_bit(port_id, pcd->fe_port_armed);\n"
        "\tmutex_unlock(&fman_pcd_punt_lock);\n"
        "\treturn ret;\n"
        "}\n",
    ),
    (
        "wire per-port TCP RSS punt attach/disarm into fman_pcd_ctl_punt_set",
        "\tfor (i = 0; i < FMAN_PCD_PUNT_NHXS; i++) {\n"
        "\t\tbool want = mask & fman_pcd_punt_hxs[i].feature;\n"
        "\t\tbool have = slot->attached & BIT(i);\n"
        "\t\tint rc;\n"
        "\n"
        "\t\tif (want == have)\n"
        "\t\t\tcontinue;\n"
        "\t\tif (want)\n"
        "\t\t\trc = fman_port_sp_attach(port, fman_pcd_punt_hxs[i].hxs,\n"
        "\t\t\t\t\t\t fman_pcd_punt_hxs[i].label,\n"
        "\t\t\t\t\t\t &slot->saved_ssa[i]);\n"
        "\t\telse\n"
        "\t\t\trc = fman_port_sp_disarm(port, fman_pcd_punt_hxs[i].hxs,\n"
        "\t\t\t\t\t\t slot->saved_ssa[i]);\n"
        "\t\tif (rc) {\n"
        "\t\t\tif (!ret)\n"
        "\t\t\t\tret = rc;\n"
        "\t\t\tcontinue;\n"
        "\t\t}\n"
        "\t\tslot->attached ^= BIT(i);\n"
        "\t}\n",
        "\tfor (i = 0; i < FMAN_PCD_PUNT_NHXS; i++) {\n"
        "\t\tbool want = mask & fman_pcd_punt_hxs[i].feature;\n"
        "\t\tbool have = slot->attached & BIT(i);\n"
        "\t\tu32 label = fman_pcd_punt_hxs[i].label;\n"
        "\t\tbool used_rss = false;\n"
        "\t\tu16 prs_off = 0;\n"
        "\t\tu8 rss_sid = 0;\n"
        "\t\tint rc;\n"
        "\n"
        "\t\tif (want == have)\n"
        "\t\t\tcontinue;\n"
        "\t\tif (want) {\n"
        "\t\t\tif (fman_pcd_punt_hxs[i].feature == FMAN_PCD_PUNT_TCP_CTL) {\n"
        "\t\t\t\tstruct fman_pcd *pcd = fman_get_pcd(fm);\n"
        "\n"
        "\t\t\t\tif (pcd &&\n"
        "\t\t\t\t    test_bit(hw_port_id, pcd->fe_port_armed) &&\n"
        "\t\t\t\t    !fman_pcd_kg_port_get_miss_rss_scheme(pcd,\n"
        "\t\t\t\t\t\t\t\t  hw_port_id,\n"
        "\t\t\t\t\t\t\t\t  &rss_sid)) {\n"
        "\t\t\t\t\tu32 code[FMAN_PCD_PUNT_TCP_RSS_WORDS];\n"
        "\n"
        "\t\t\t\t\trc = fman_pcd_g4_prs_alloc_locked(\n"
        "\t\t\t\t\t\tFMAN_PCD_PUNT_TCP_RSS_SLOTS,\n"
        "\t\t\t\t\t\t&prs_off);\n"
        "\t\t\t\t\tif (rc == -ENOSPC) {\n"
        "\t\t\t\t\t\tpr_warn_ratelimited(\"fman_pcd: F-332 port 0x%02x parser arena full; TCP punt falling back to single-FQ\\n\",\n"
        "\t\t\t\t\t\t\t\t    hw_port_id);\n"
        "\t\t\t\t\t} else if (rc) {\n"
        "\t\t\t\t\t\tif (!ret)\n"
        "\t\t\t\t\t\t\tret = rc;\n"
        "\t\t\t\t\t\tcontinue;\n"
        "\t\t\t\t\t} else {\n"
        "\t\t\t\t\t\trc = fman_pcd_punt_build_tcp_rss(\n"
        "\t\t\t\t\t\t\tprs_off, rss_sid, code);\n"
        "\t\t\t\t\t\tif (rc) {\n"
        "\t\t\t\t\t\t\tfman_pcd_g4_prs_free_locked(\n"
        "\t\t\t\t\t\t\t\tprs_off,\n"
        "\t\t\t\t\t\t\t\tFMAN_PCD_PUNT_TCP_RSS_SLOTS);\n"
        "\t\t\t\t\t\t\tif (!ret)\n"
        "\t\t\t\t\t\t\t\tret = rc;\n"
        "\t\t\t\t\t\t\tcontinue;\n"
        "\t\t\t\t\t\t}\n"
        "\t\t\t\t\t\trc = fman_pcd_prs_write(fm, prs_off,\n"
        "\t\t\t\t\t\t\tcode,\n"
        "\t\t\t\t\t\t\tslot->tcp_prev_code,\n"
        "\t\t\t\t\t\t\tFMAN_PCD_PUNT_TCP_RSS_WORDS);\n"
        "\t\t\t\t\t\tif (rc) {\n"
        "\t\t\t\t\t\t\tif (rc == -ETIMEDOUT)\n"
        "\t\t\t\t\t\t\t\tfman_pcd_g4_prs_free_locked(\n"
        "\t\t\t\t\t\t\t\t\tprs_off,\n"
        "\t\t\t\t\t\t\t\t\tFMAN_PCD_PUNT_TCP_RSS_SLOTS);\n"
        "\t\t\t\t\t\t\tif (!ret)\n"
        "\t\t\t\t\t\t\t\tret = rc;\n"
        "\t\t\t\t\t\t\tcontinue;\n"
        "\t\t\t\t\t\t}\n"
        "\t\t\t\t\t\tlabel = prs_off / 2U;\n"
        "\t\t\t\t\t\tused_rss = true;\n"
        "\t\t\t\t\t}\n"
        "\t\t\t\t}\n"
        "\t\t\t}\n"
        "\t\t\trc = fman_port_sp_attach(port, fman_pcd_punt_hxs[i].hxs,\n"
        "\t\t\t\t\t\t label, &slot->saved_ssa[i]);\n"
        "\t\t\tif (rc && used_rss) {\n"
        "\t\t\t\tif (!fman_pcd_prs_write(fm, prs_off,\n"
        "\t\t\t\t\t\tslot->tcp_prev_code, NULL,\n"
        "\t\t\t\t\t\tFMAN_PCD_PUNT_TCP_RSS_WORDS))\n"
        "\t\t\t\t\tfman_pcd_g4_prs_free_locked(\n"
        "\t\t\t\t\t\tprs_off,\n"
        "\t\t\t\t\t\tFMAN_PCD_PUNT_TCP_RSS_SLOTS);\n"
        "\t\t\t}\n"
        "\t\t\tif (!rc && used_rss) {\n"
        "\t\t\t\tslot->tcp_rss_active = true;\n"
        "\t\t\t\tslot->tcp_rss_sid = rss_sid;\n"
        "\t\t\t\tslot->tcp_prs_off = prs_off;\n"
        "\t\t\t}\n"
        "\t\t} else {\n"
        "\t\t\trc = fman_port_sp_disarm(port, fman_pcd_punt_hxs[i].hxs,\n"
        "\t\t\t\t\t\t slot->saved_ssa[i]);\n"
        "\t\t\tif (!rc &&\n"
        "\t\t\t    fman_pcd_punt_hxs[i].feature == FMAN_PCD_PUNT_TCP_CTL &&\n"
        "\t\t\t    slot->tcp_rss_active) {\n"
        "\t\t\t\tint rerr = fman_pcd_prs_write(fm,\n"
        "\t\t\t\t\t\tslot->tcp_prs_off,\n"
        "\t\t\t\t\t\tslot->tcp_prev_code, NULL,\n"
        "\t\t\t\t\t\tFMAN_PCD_PUNT_TCP_RSS_WORDS);\n"
        "\n"
        "\t\t\t\tslot->tcp_rss_active = false;\n"
        "\t\t\t\tslot->tcp_rss_sid = 0;\n"
        "\t\t\t\tif (!rerr) {\n"
        "\t\t\t\t\tfman_pcd_g4_prs_free_locked(\n"
        "\t\t\t\t\t\tslot->tcp_prs_off,\n"
        "\t\t\t\t\t\tFMAN_PCD_PUNT_TCP_RSS_SLOTS);\n"
        "\t\t\t\t\tslot->tcp_prs_off = 0;\n"
        "\t\t\t\t} else if (!ret) {\n"
        "\t\t\t\t\tret = rerr;\n"
        "\t\t\t\t}\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t\tif (rc) {\n"
        "\t\t\tif (!ret)\n"
        "\t\t\t\tret = rc;\n"
        "\t\t\tcontinue;\n"
        "\t\t}\n"
        "\t\tslot->attached ^= BIT(i);\n"
        "\t}\n",
    ),
    (
        "support EN_EHASH_MISS_ACTION_NIA in fman_pcd_fe_class_write_node",
        "static int fman_pcd_fe_class_write_node(struct muram_info *muram,\n"
        "\t\t\t\t\tunsigned long gro, u8 row,\n"
        "\t\t\t\t\tstruct fman_pcd_ehash_table *t,\n"
        "\t\t\t\t\tunsigned long int_buf_off,\n"
        "\t\t\t\t\tu32 miss_fqid)\n"
        "{\n"
        "\tvoid __iomem *nd;\n"
        "\tu64 tb = (u64)t->table_dma;\n"
        "\tu32 w0, w1, w2, w3;\n"
        "\n"
        "\tnd = (void __iomem *)((u8 __iomem *)fman_muram_offset_to_vbase(muram, gro) +\n"
        "\t\t\t      (unsigned long)row * 16U);\n"
        "\tw0 = (2U << 30) |\n"
        "\t     ((u32)(t->key_size & 0x3fU) << 24) |\n"
        "\t     (4U << 20) |\n"
        "\t     ((u32)(t->hash_shift & 0x7U) << 16) |\n"
        "\t     ((u32)(tb >> 32) & 0xffU);\n"
        "\tw1 = (u32)(tb & 0xffffffffU);\n"
        "\tw2 = ((u32)((int_buf_off >> 8) & 0xffffU) << 16) |\n"
        "\t     (0x80U << 4) |\n"
        "\t     (u32)(t->hash_mask_bits & 0xfU);\n"
        "\tw3 = miss_fqid;\n",
        "static int fman_pcd_fe_class_write_node(struct muram_info *muram,\n"
        "\t\t\t\t\tunsigned long gro, u8 row,\n"
        "\t\t\t\t\tstruct fman_pcd_ehash_table *t,\n"
        "\t\t\t\t\tunsigned long int_buf_off,\n"
        "\t\t\t\t\tbool miss_is_nia, u32 miss_val)\n"
        "{\n"
        "\tvoid __iomem *nd;\n"
        "\tu64 tb = (u64)t->table_dma;\n"
        "\tu32 w0, w1, w2, w3;\n"
        "\n"
        "\tnd = (void __iomem *)((u8 __iomem *)fman_muram_offset_to_vbase(muram, gro) +\n"
        "\t\t\t      (unsigned long)row * 16U);\n"
        "\tw0 = ((miss_is_nia ? 1U : 2U) << 30) |\n"
        "\t     ((u32)(t->key_size & 0x3fU) << 24) |\n"
        "\t     (4U << 20) |\n"
        "\t     ((u32)(t->hash_shift & 0x7U) << 16) |\n"
        "\t     ((u32)(tb >> 32) & 0xffU);\n"
        "\tw1 = (u32)(tb & 0xffffffffU);\n"
        "\tw2 = ((u32)((int_buf_off >> 8) & 0xffffU) << 16) |\n"
        "\t     (0x80U << 4) |\n"
        "\t     (u32)(t->hash_mask_bits & 0xfU);\n"
        "\tw3 = miss_val;\n",
    ),
    (
        "use port miss_rss scheme in fman_pcd_fe_class_attach when present",
        "\t/* 2. Write MURAM en_exthash_node at scaffold_gro + row*16 + readback. */\n"
        "\terr = fman_pcd_fe_class_write_node(muram, fp->scaffold_gro, row, t,\n"
        "\t\t\t\t\t   pcd->fe_int_buf_off, miss_fqid);\n",
        "\t/* 2. Write MURAM en_exthash_node at scaffold_gro + row*16 + readback.\n"
        "\t * F-332: prefer EN_EHASH_MISS_ACTION_NIA -> port's 4-core miss_rss\n"
        "\t * scheme when armed; fall back to direct ENQUE miss_fqid otherwise. */\n"
        "\t{\n"
        "\t\tu8 miss_rss_sid = 0;\n"
        "\t\tbool miss_is_nia = !fman_pcd_kg_port_get_miss_rss_scheme(pcd,\n"
        "\t\t\t\t\t\thw_port_id, &miss_rss_sid);\n"
        "\t\tu32 miss_val = miss_is_nia ?\n"
        "\t\t\t       (0x00480100U | (u32)(miss_rss_sid & 0x1FU)) :\n"
        "\t\t\t       miss_fqid;\n"
        "\n"
        "\t\terr = fman_pcd_fe_class_write_node(muram, fp->scaffold_gro, row,\n"
        "\t\t\t\t\t\t   t, pcd->fe_int_buf_off,\n"
        "\t\t\t\t\t\t   miss_is_nia, miss_val);\n"
        "\t}\n",
    ),
]

ALL_EDITS = [
    (KG_INT_H, KG_INT_H_EDITS),
    (KG_C, KG_C_EDITS),
    (PCD_INT_H, PCD_INT_H_EDITS),
    (PCD_KG_C, PCD_KG_C_EDITS),
    (PCD_C, PCD_C_EDITS),
]


def main():
    srcs = {}
    for path, _edits in ALL_EDITS:
        try:
            with open(path) as f:
                srcs[path] = f.read()
        except FileNotFoundError:
            print(f"### {MARK}: FATAL: {path} not found")
            return 1

    marked = [p for p, s in srcs.items() if MARK in s]
    if len(marked) == len(srcs):
        print(f"### {MARK}: already applied")
        return 0
    if marked:
        print(f"### {MARK}: FATAL: partially applied ({', '.join(marked)})")
        return 1

    for path, edits in ALL_EDITS:
        src = srcs[path]
        for label, old, _new in edits:
            n = src.count(old)
            if n != 1:
                print(f"### {MARK}: FATAL: [{path}] {label}: found {n} times (expected 1)")
                return 1
        for _label, old, new in edits:
            src = src.replace(old, new, 1)
        srcs[path] = src

    for path, src in srcs.items():
        with open(path, "w") as f:
            f.write(src)

    print(f"### {MARK}: 4-core HW RSS on FMan ehash MISS + F-266 per-port TCP RSS punt applied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
