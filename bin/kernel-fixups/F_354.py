"""F-354 (W3-1): FMan-global DSCP->PCP owner map for INSERT_VLAN_HDR bit 30.

Microcode 210.10.1 INSERT_VLAN_HDR (0x42) bit 30 enables a lookup in the
8-byte dscp_vlanpcp[8] map (index DSCP >> 3, one PCP per byte), member 0
of en_exthash_global_mem at int_buf + global_mem_offset (0x80 << 8 =
+0x8000). The record carries no table pointer, so the map is per FMan.

  1. include/linux/fsl/fman_pcd.h: add fman_pcd_fe_flow_action.dscp_pcp_port
     (egress hw port id) and declare fman_pcd_dscp_pcp_map_set/_clear and
     fman_pcd_dscp_pcp_port_state.
  2. drivers/net/ethernet/freescale/fman/fman_pcd.c:
     - shadow fe_pcp_map[8] + one owner port in struct fman_pcd, replayed on
       every fman_pcd_ehash_int_buf_get() after F-328's DSCP->FQID replay;
     - byte stores to +0x8000..+0x8007 only (SEC failure counters from +8
       are microcode-owned), read back with ioread8, -EIO on mismatch;
     - an 8-entry map, or a 64-entry map constant within each DSCP group of
       8; a 64-entry map that is not stays registered but unusable, so the
       owner port fails closed to software;
     - second owner -EBUSY; clear and unusable updates refuse (-EBUSY) while
       any record with bit 30 is live;
     - fman_pcd_fe_flow_add() replaces F-350's unconditional dscp_pcp_map
       refusal: bit 30 needs a single-tag PUSH flow, a live int buf and the
       verified owner as dscp_pcp_port;
     - debugfs fe_pcp_map ("set <port> <8|64 PCPs>", "clear <port>") and a
       read-only map + SEC byte dump in fe_pcp_map and fe_ehash;
     - fman_pcd_ehash_encode_node() emits the live root AD layout. The old
       template put hash_mask_bits in word2[15:12] and global_mem_offset in
       [11:0]; it was only printed by debugfs, never written to hardware.

Applies after F-350. Idempotent; count-gated anchors.
"""

import sys

MARK = "F-354"
PCD_H = "include/linux/fsl/fman_pcd.h"
PCD_C = "drivers/net/ethernet/freescale/fman/fman_pcd.c"

H_EDITS = [
    (
        "add dscp_pcp_port to struct fman_pcd_fe_flow_action",
        ("\t/* F-350 (W3-1): set INSERT_VLAN_HDR bit 30 (DSCP->PCP MURAM lookup). */\n"
        "\tbool dscp_pcp_map;\n"
        "};\n"),
        ("\t/* F-350 (W3-1): set INSERT_VLAN_HDR bit 30 (DSCP->PCP MURAM lookup). */\n"
        "\tbool dscp_pcp_map;\n"
        "\t/* F-354 (W3-1): egress hw port id; bit 30 needs the PCP map owner. */\n"
        "\tu8   dscp_pcp_port;\n"
        "};\n"),
    ),
    (
        "declare the DSCP->PCP owner map API",
        ("int fman_pcd_dscp_map_set(struct fman *fm, u8 dscp, u32 fqid);\n"
        "void fman_pcd_dscp_map_clear_all(struct fman *fm);\n"),
        ("int fman_pcd_dscp_map_set(struct fman *fm, u8 dscp, u32 fqid);\n"
        "void fman_pcd_dscp_map_clear_all(struct fman *fm);\n"
        "\n"
        "/* F-354 (W3-1): FMan-global 8-byte DSCP group -> PCP map read by\n"
        " * INSERT_VLAN_HDR bit 30; one owner port per FMan. @n is 8 (one PCP\n"
        " * per DSCP >> 3 group) or 64 (per DSCP, must be constant per group).\n"
        " * port_state: 1 owner with usable map, 0 not the owner, <0 owner whose\n"
        " * map cannot be represented (flows must stay in software). */\n"
        "int fman_pcd_dscp_pcp_map_set(struct fman *fm, u8 hw_port_id,\n"
        "\t\t\t      const u8 *map, unsigned int n);\n"
        "int fman_pcd_dscp_pcp_map_clear(struct fman *fm, u8 hw_port_id);\n"
        "int fman_pcd_dscp_pcp_port_state(struct fman *fm, u8 hw_port_id);\n"),
    ),
]

C_EDITS = [
    (
        "add the DSCP->PCP shadow and owner to struct fman_pcd",
        "\tu32 fe_dscp_map[64];\t\t  /* F-328: shadow of MURAM dscp_fqid_map */\n",
        ("\tu32 fe_dscp_map[64];\t\t  /* F-328: shadow of MURAM dscp_fqid_map */\n"
        "\tu8 fe_pcp_map[8];\t\t  /* F-354: shadow of global dscp_vlanpcp */\n"
        "\tu8 fe_pcp_owner;\t\t  /* F-354: owner hw port id, 0 = none */\n"
        "\tbool fe_pcp_usable;\t\t  /* F-354: map constant per DSCP group */\n"
        "\tbool fe_pcp_verified;\t\t  /* F-354: MURAM bytes read back */\n"),
    ),
    (
        "define the dscp_vlanpcp map location",
        ("#define FMAN_EHASH_INT_BUF_TOTAL \\\n"
        "\t(FMAN_EHASH_INT_BUF_POOL_SIZE + FMAN_EHASH_GLOBAL_MEM_SIZE)\n"),
        ("#define FMAN_EHASH_INT_BUF_TOTAL \\\n"
        "\t(FMAN_EHASH_INT_BUF_POOL_SIZE + FMAN_EHASH_GLOBAL_MEM_SIZE)\n"
        "/* F-354: en_exthash_global_mem starts at global_mem_offset (0x80 << 8)\n"
        " * past the pool; member 0 is dscp_vlanpcp[8] (DSCP >> 3 -> PCP), the\n"
        " * microcode-owned SEC failure counters follow at +8. */\n"
        "#define FMAN_EHASH_PCP_MAP_OFF\t\tFMAN_EHASH_INT_BUF_POOL_SIZE\n"
        "#define FMAN_EHASH_PCP_MAP_COUNT\t8\n"),
    ),
    (
        "encode the ehash node template in the live root AD layout",
        ("/*\n"
        " * Encode the en_exthash_node DDR template in the lf-5.4 native little-endian\n"
        " * bitfield order (first field in the least-significant bits):\n"
        " *   word0: table_base_hi:16 | hash_bytes_offset:2 | rsv:6 | key_size:6 |\n"
        " *          miss_action_type:2\n"
        " *   word1: table_base_lo (full 32 bits)\n"
        " *   word2: global_mem_offset:12 | hash_mask_bits:4 | int_buf_pool_addr:16\n"
        " *   word3: miss NIA (deferred to the FE_ENTER increment)\n"
        " */\n"
        "static void fman_pcd_ehash_encode_node(struct fman_pcd_ehash_table *t,\n"
        "\t\t\t\t       dma_addr_t tblphys,\n"
        "\t\t\t\t       unsigned long int_buf_off)\n"
        "{\n"
        "\tu32 base_hi = (u32)(((u64)tblphys >> 32) & 0xffff);\n"
        "\tu32 ibp = (u32)((int_buf_off >> 8) & 0xffff);\n"
        "\tu32 gmo = (FMAN_EHASH_INT_BUF_POOL_SIZE >> 8) & 0xfff;\n"
        "\n"
        "\tt->ad[0] = base_hi |\n"
        "\t\t   ((u32)(t->hash_shift & 0x3) << 16) |\n"
        "\t\t   ((u32)(t->key_size & 0x3f) << 24);\n"
        "\t\t   /* miss_action_type (bits 30-31) = 0, deferred */\n"
        "\tt->ad[1] = (u32)((u64)tblphys & 0xffffffff);\n"
        "\tt->ad[2] = gmo |\n"
        "\t\t   ((u32)(t->hash_mask_bits & 0xf) << 12) |\n"
        "\t\t   (ibp << 16);\n"
        "\tt->ad[3] = 0;\n"
        "}\n"),
        ("/*\n"
        " * F-354: encode the en_exthash_node template exactly as the live root AD\n"
        " * is written by fman_pcd_fe_enter_write_vendor_node() and read back from\n"
        " * MURAM on the board (b2400000 f7080000 04c1080f ...), as host-order\n"
        " * words that are stored big-endian:\n"
        " *   word0: miss_action_type:2 (2) | key_size:6 | 0x4:4 | hash_shift:4 |\n"
        " *          rsv:8 | table_base_hi:8\n"
        " *   word1: table_base_lo (full 32 bits)\n"
        " *   word2: int_buf_pool_addr:16 | global_mem_offset:12 | hash_mask_bits:4\n"
        " *   word3: miss action (0 here; the arming path writes it)\n"
        " * The template is only shown by debugfs fe_ehash; it is never copied to\n"
        " * hardware.\n"
        " */\n"
        "static void fman_pcd_ehash_encode_node(struct fman_pcd_ehash_table *t,\n"
        "\t\t\t\t       dma_addr_t tblphys,\n"
        "\t\t\t\t       unsigned long int_buf_off)\n"
        "{\n"
        "\tu32 ibp = (u32)((int_buf_off >> 8) & 0xffff);\n"
        "\tu32 gmo = (FMAN_EHASH_INT_BUF_POOL_SIZE >> 8) & 0xfff;\n"
        "\n"
        "\tt->ad[0] = (2U << 30) |\n"
        "\t\t   ((u32)(t->key_size & 0x3f) << 24) |\n"
        "\t\t   (4U << 20) |\n"
        "\t\t   ((u32)(t->hash_shift & 0x7) << 16) |\n"
        "\t\t   ((u32)((u64)tblphys >> 32) & 0xffU);\n"
        "\tt->ad[1] = (u32)((u64)tblphys & 0xffffffff);\n"
        "\tt->ad[2] = (ibp << 16) | (gmo << 4) |\n"
        "\t\t   (u32)(t->hash_mask_bits & 0xf);\n"
        "\tt->ad[3] = 0;\n"
        "}\n"),
    ),
    (
        "add the DSCP->PCP map helpers before the internal-buffer pool",
        "/* Table teardown cascades to its inserted flow records (defined below). */\n",
        ("/* F-354: compile an 8-group or 64-DSCP map into the 8-byte hardware map.\n"
        " * A 64-entry map that differs inside a group of 8 cannot be represented:\n"
        " * *usable is false and @out is zeroed, so the owner port fails closed. */\n"
        "static int fman_pcd_pcp_map_compile(const u8 *in, unsigned int n, u8 *out,\n"
        "\t\t\t\t    bool *usable)\n"
        "{\n"
        "\tunsigned int g, i, stride;\n"
        "\n"
        "\tif (!in || (n != FMAN_EHASH_PCP_MAP_COUNT && n != 64))\n"
        "\t\treturn -EINVAL;\n"
        "\tfor (i = 0; i < n; i++)\n"
        "\t\tif (in[i] > 7)\n"
        "\t\t\treturn -EINVAL;\n"
        "\tstride = n / FMAN_EHASH_PCP_MAP_COUNT;\n"
        "\t*usable = true;\n"
        "\tfor (g = 0; g < FMAN_EHASH_PCP_MAP_COUNT; g++) {\n"
        "\t\tout[g] = in[g * stride];\n"
        "\t\tfor (i = 1; i < stride; i++)\n"
        "\t\t\tif (in[g * stride + i] != out[g])\n"
        "\t\t\t\t*usable = false;\n"
        "\t}\n"
        "\tif (!*usable)\n"
        "\t\tmemset(out, 0, FMAN_EHASH_PCP_MAP_COUNT);\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "/* F-354: byte stores to dscp_vlanpcp[0..7] only, never the SEC failure\n"
        " * counters the microcode updates from +8, then read every byte back. */\n"
        "static int fman_pcd_pcp_map_write(void __iomem *map_v, const u8 *map)\n"
        "{\n"
        "\tunsigned int i;\n"
        "\n"
        "\tfor (i = 0; i < FMAN_EHASH_PCP_MAP_COUNT; i++)\n"
        "\t\tiowrite8(map[i], map_v + i);\n"
        "\tfor (i = 0; i < FMAN_EHASH_PCP_MAP_COUNT; i++)\n"
        "\t\tif (ioread8(map_v + i) != map[i])\n"
        "\t\t\treturn -EIO;\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "static void __iomem *fman_pcd_pcp_map_vbase(struct fman_pcd *pcd)\n"
        "{\n"
        "\tstruct muram_info *muram = fman_get_muram(pcd->fman);\n"
        "\n"
        "\tBUILD_BUG_ON(FMAN_EHASH_PCP_MAP_OFF + 16 >\n"
        "\t\t     FMAN_EHASH_INT_BUF_POOL_SIZE + FMAN_EHASH_GLOBAL_MEM_SIZE);\n"
        "\tBUILD_BUG_ON((FMAN_EHASH_PCP_MAP_OFF >> 8) != 0x80);\n"
        "\tif (!muram || !pcd->fe_int_buf_off)\n"
        "\t\treturn NULL;\n"
        "\treturn (void __iomem *)(void *)fman_muram_offset_to_vbase(muram,\n"
        "\t\t\tpcd->fe_int_buf_off + FMAN_EHASH_PCP_MAP_OFF);\n"
        "}\n"
        "\n"
        "/* F-354: publish the shadow (zeros unless owned and usable) to the live\n"
        " * map at @map_v; fe_lock held. fe_pcp_verified is true only after the\n"
        " * owner's bytes read back equal. */\n"
        "static int fman_pcd_pcp_map_sync_locked(struct fman_pcd *pcd,\n"
        "\t\t\t\t\tvoid __iomem *map_v)\n"
        "{\n"
        "\tstatic const u8 zero[FMAN_EHASH_PCP_MAP_COUNT];\n"
        "\tbool live = pcd->fe_pcp_owner && pcd->fe_pcp_usable;\n"
        "\tint err;\n"
        "\n"
        "\tpcd->fe_pcp_verified = false;\n"
        "\tif (!map_v)\n"
        "\t\treturn 0;\n"
        "\terr = fman_pcd_pcp_map_write(map_v, live ? pcd->fe_pcp_map : zero);\n"
        "\tif (err) {\n"
        "\t\tdev_err(fman_get_dev(pcd->fman),\n"
        "\t\t\t\"fman_pcd: F-354 DSCP->PCP map readback mismatch (owner 0x%02x)\\n\",\n"
        "\t\t\tpcd->fe_pcp_owner);\n"
        "\t\treturn err;\n"
        "\t}\n"
        "\tpcd->fe_pcp_verified = live;\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "/* F-354: bit 30 only for a single-tag PUSH flow egressing the verified\n"
        " * owner port; the 2-tag rewrite target is not proven on silicon. */\n"
        "static bool fman_pcd_pcp_flow_ok_locked(struct fman_pcd *pcd,\n"
        "\t\t\t\t\tconst struct fman_pcd_vlan_params *vlan,\n"
        "\t\t\t\t\tu8 egress_port)\n"
        "{\n"
        "\treturn (vlan->flags & FMAN_PCD_VLANF_PUSH) && !vlan->push_tpid2 &&\n"
        "\t       pcd->fe_int_buf_off && pcd->fe_pcp_owner &&\n"
        "\t       egress_port == pcd->fe_pcp_owner && pcd->fe_pcp_usable &&\n"
        "\t       pcd->fe_pcp_verified;\n"
        "}\n"
        "\n"
        "static void fman_pcd_pcp_map_show_locked(struct seq_file *s,\n"
        "\t\t\t\t\t struct fman_pcd *pcd)\n"
        "{\n"
        "\tvoid __iomem *v = fman_pcd_pcp_map_vbase(pcd);\n"
        "\tu8 live[16];\n"
        "\tunsigned int i;\n"
        "\n"
        "\tseq_printf(s, \"pcp_map owner=0x%02x usable=%d verified=%d shadow=%8phN\\n\",\n"
        "\t\t   pcd->fe_pcp_owner, pcd->fe_pcp_usable, pcd->fe_pcp_verified,\n"
        "\t\t   pcd->fe_pcp_map);\n"
        "\tif (!v)\n"
        "\t\treturn;\n"
        "\tfor (i = 0; i < sizeof(live); i++)\n"
        "\t\tlive[i] = ioread8(v + i);\n"
        "\tseq_printf(s, \"  global_mem+0x00 dscp_vlanpcp=%8phN sec=%8phN\\n\",\n"
        "\t\t   live, live + 8);\n"
        "}\n"
        "\n"
        "/* Table teardown cascades to its inserted flow records (defined below). */\n"),
    ),
    (
        "replay the DSCP->PCP shadow when the internal buffer is (re)built",
        ("\t\t\tiowrite32be(pcd->fe_dscp_map[di] & 0x00ffffffU,\n"
        "\t\t\t\t    dscp_v + di * 4);\n"
        "\t}\n"
        "\n"
        "\tpcd->fe_int_buf_raw_off = raw_off;\n"),
        ("\t\t\tiowrite32be(pcd->fe_dscp_map[di] & 0x00ffffffU,\n"
        "\t\t\t\t    dscp_v + di * 4);\n"
        "\t}\n"
        "\t/* F-354: replay the DSCP->PCP owner map; a readback mismatch leaves\n"
        "\t * fe_pcp_verified false so bit-30 flows fail closed. */\n"
        "\tfman_pcd_pcp_map_sync_locked(pcd, v + FMAN_EHASH_PCP_MAP_OFF);\n"
        "\n"
        "\tpcd->fe_int_buf_raw_off = raw_off;\n"),
    ),
    (
        "drop DSCP->PCP verification when the internal buffer is freed",
        ("\tpcd->fe_int_buf_raw_size = 0;\n"
        "\tpcd->fe_int_buf_off = 0;\n"),
        ("\tpcd->fe_int_buf_raw_size = 0;\n"
        "\tpcd->fe_int_buf_off = 0;\n"
        "\tpcd->fe_pcp_verified = false;\t/* F-354: replayed on next get */\n"),
    ),
    (
        "dump the DSCP->PCP map and SEC bytes in fe_ehash",
        ("\t\t   FMAN_EHASH_GLOBAL_MEM_SIZE);\n"
        "\tif (list_empty(&pcd->fe_ehash_tables)) {\n"),
        ("\t\t   FMAN_EHASH_GLOBAL_MEM_SIZE);\n"
        "\tfman_pcd_pcp_map_show_locked(s, pcd);\t/* F-354 */\n"
        "\tif (list_empty(&pcd->fe_ehash_tables)) {\n"),
    ),
    (
        "record bit-30 use per flow",
        ("\tu64 owner_token;\t\t/* F-286: software owner identity */\n"
        "};\n"),
        ("\tu64 owner_token;\t\t/* F-286: software owner identity */\n"
        "\tbool dscp_pcp;\t\t\t/* F-354: record has INSERT_VLAN bit 30 */\n"
        "};\n"),
    ),
    (
        "mark flows inserted with INSERT_VLAN bit 30",
        ("\tflow->owner = owner;\n"
        "\tflow->owner_token = owner_token;\n"),
        ("\tflow->owner = owner;\n"
        "\tflow->owner_token = owner_token;\n"
        "\tflow->dscp_pcp = vlan && (vlan->flags & FMAN_PCD_VLANF_PUSH) &&\n"
        "\t\t\t vlan->dscp_pcp_map;\t/* F-354 */\n"),
    ),
    (
        "admit dscp_pcp_map only for the verified owner port",
        ("\t\t    _vlan.dscp_pcp_map) {\n"
        "\t\t\t/* F-350: unlock fe_lock before returning; dscp_pcp_map\n"
        "\t\t\t * fails closed unless the FMan-global 8-byte DSCP->PCP\n"
        "\t\t\t * map has a verified owner port. */\n"),
        ("\t\t    (_vlan.dscp_pcp_map &&\n"
        "\t\t     !fman_pcd_pcp_flow_ok_locked(pcd, &_vlan,\n"
        "\t\t\t\t\t\t  action->dscp_pcp_port))) {\n"
        "\t\t\t/* F-350: unlock fe_lock before returning. F-354: bit 30\n"
        "\t\t\t * needs the verified owner of the FMan-global map. */\n"),
    ),
    (
        "add the DSCP->PCP owner API and debugfs fe_pcp_map",
        "EXPORT_SYMBOL_GPL(fman_pcd_dscp_map_clear_all);\n",
        ("EXPORT_SYMBOL_GPL(fman_pcd_dscp_map_clear_all);\n"
        "\n"
        "/* F-354: any live or quarantined record still carrying bit 30? */\n"
        "static bool fman_pcd_pcp_flows_live_locked(struct fman_pcd *pcd)\n"
        "{\n"
        "\tstruct fman_pcd_ehash_table *t;\n"
        "\tstruct fman_pcd_ehash_flow *flow;\n"
        "\n"
        "\tlist_for_each_entry(t, &pcd->fe_ehash_tables, node) {\n"
        "\t\tlist_for_each_entry(flow, &t->flows, node)\n"
        "\t\t\tif (flow->dscp_pcp)\n"
        "\t\t\t\treturn true;\n"
        "\t\tlist_for_each_entry(flow, &t->quarantined_flows, node)\n"
        "\t\t\tif (flow->dscp_pcp)\n"
        "\t\t\t\treturn true;\n"
        "\t}\n"
        "\treturn false;\n"
        "}\n"
        "\n"
        "static int fman_pcd_pcp_map_set_locked(struct fman_pcd *pcd, u8 port,\n"
        "\t\t\t\t       const u8 *in, unsigned int n)\n"
        "{\n"
        "\tu8 map[FMAN_EHASH_PCP_MAP_COUNT];\n"
        "\tbool usable, flows;\n"
        "\tint err;\n"
        "\n"
        "\tif (port < 0x02 || port >= 0x28)\n"
        "\t\treturn -EINVAL;\n"
        "\terr = fman_pcd_pcp_map_compile(in, n, map, &usable);\n"
        "\tif (err)\n"
        "\t\treturn err;\n"
        "\tif (pcd->fe_pcp_owner && pcd->fe_pcp_owner != port)\n"
        "\t\treturn -EBUSY;\n"
        "\tflows = fman_pcd_pcp_flows_live_locked(pcd);\n"
        "\tif (flows && !usable)\n"
        "\t\treturn -EBUSY;\n"
        "\tmemcpy(pcd->fe_pcp_map, map, sizeof(map));\n"
        "\tpcd->fe_pcp_owner = port;\n"
        "\tpcd->fe_pcp_usable = usable;\n"
        "\terr = fman_pcd_pcp_map_sync_locked(pcd, fman_pcd_pcp_map_vbase(pcd));\n"
        "\tif (err && !flows) {\n"
        "\t\tmemset(pcd->fe_pcp_map, 0, sizeof(pcd->fe_pcp_map));\n"
        "\t\tpcd->fe_pcp_owner = 0;\n"
        "\t\tpcd->fe_pcp_usable = false;\n"
        "\t\tfman_pcd_pcp_map_sync_locked(pcd, fman_pcd_pcp_map_vbase(pcd));\n"
        "\t}\n"
        "\treturn err;\n"
        "}\n"
        "\n"
        "static int fman_pcd_pcp_map_clear_locked(struct fman_pcd *pcd, u8 port)\n"
        "{\n"
        "\tif (!pcd->fe_pcp_owner || pcd->fe_pcp_owner != port)\n"
        "\t\treturn -ENOENT;\n"
        "\tif (fman_pcd_pcp_flows_live_locked(pcd))\n"
        "\t\treturn -EBUSY;\n"
        "\tmemset(pcd->fe_pcp_map, 0, sizeof(pcd->fe_pcp_map));\n"
        "\tpcd->fe_pcp_owner = 0;\n"
        "\tpcd->fe_pcp_usable = false;\n"
        "\treturn fman_pcd_pcp_map_sync_locked(pcd, fman_pcd_pcp_map_vbase(pcd));\n"
        "}\n"
        "\n"
        "/* F-354 (W3-1): register @hw_port_id as the FMan's DSCP->PCP owner. */\n"
        "int fman_pcd_dscp_pcp_map_set(struct fman *fm, u8 hw_port_id,\n"
        "\t\t\t      const u8 *map, unsigned int n)\n"
        "{\n"
        "\tstruct fman_pcd *pcd;\n"
        "\tint err;\n"
        "\n"
        "\tif (!fm || !map)\n"
        "\t\treturn -EINVAL;\n"
        "\tpcd = fman_get_pcd(fm);\n"
        "\tif (!pcd)\n"
        "\t\treturn -ENODEV;\n"
        "\tmutex_lock(&pcd->fe_lock);\n"
        "\terr = fman_pcd_pcp_map_set_locked(pcd, hw_port_id, map, n);\n"
        "\tmutex_unlock(&pcd->fe_lock);\n"
        "\treturn err;\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(fman_pcd_dscp_pcp_map_set);\n"
        "\n"
        "/* F-354 (W3-1): zero the map and release ownership; -EBUSY while any\n"
        " * record with bit 30 is still installed. */\n"
        "int fman_pcd_dscp_pcp_map_clear(struct fman *fm, u8 hw_port_id)\n"
        "{\n"
        "\tstruct fman_pcd *pcd;\n"
        "\tint err;\n"
        "\n"
        "\tif (!fm)\n"
        "\t\treturn -EINVAL;\n"
        "\tpcd = fman_get_pcd(fm);\n"
        "\tif (!pcd)\n"
        "\t\treturn -ENODEV;\n"
        "\tmutex_lock(&pcd->fe_lock);\n"
        "\terr = fman_pcd_pcp_map_clear_locked(pcd, hw_port_id);\n"
        "\tmutex_unlock(&pcd->fe_lock);\n"
        "\treturn err;\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(fman_pcd_dscp_pcp_map_clear);\n"
        "\n"
        "int fman_pcd_dscp_pcp_port_state(struct fman *fm, u8 hw_port_id)\n"
        "{\n"
        "\tstruct fman_pcd *pcd;\n"
        "\tint state;\n"
        "\n"
        "\tif (!fm)\n"
        "\t\treturn -EINVAL;\n"
        "\tpcd = fman_get_pcd(fm);\n"
        "\tif (!pcd)\n"
        "\t\treturn -ENODEV;\n"
        "\tmutex_lock(&pcd->fe_lock);\n"
        "\tif (!pcd->fe_pcp_owner || pcd->fe_pcp_owner != hw_port_id)\n"
        "\t\tstate = 0;\n"
        "\telse\n"
        "\t\tstate = pcd->fe_pcp_usable ? 1 : -EOPNOTSUPP;\n"
        "\tmutex_unlock(&pcd->fe_lock);\n"
        "\treturn state;\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(fman_pcd_dscp_pcp_port_state);\n"
        "\n"
        "static int fman_pcd_pcp_map_dbg_show(struct seq_file *s, void *unused)\n"
        "{\n"
        "\tstruct fman_pcd *pcd = s->private;\n"
        "\n"
        "\tmutex_lock(&pcd->fe_lock);\n"
        "\tfman_pcd_pcp_map_show_locked(s, pcd);\n"
        "\tmutex_unlock(&pcd->fe_lock);\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "static int fman_pcd_pcp_map_dbg_open(struct inode *inode, struct file *file)\n"
        "{\n"
        "\treturn single_open(file, fman_pcd_pcp_map_dbg_show, inode->i_private);\n"
        "}\n"
        "\n"
        "/* \"set <port> <8 or 64 PCPs>\" or \"clear <port>\". */\n"
        "static ssize_t fman_pcd_pcp_map_dbg_write(struct file *file,\n"
        "\t\t\t\t\t  const char __user *ubuf,\n"
        "\t\t\t\t\t  size_t count, loff_t *ppos)\n"
        "{\n"
        "\tstruct seq_file *s = file->private_data;\n"
        "\tstruct fman_pcd *pcd = s->private;\n"
        "\tchar buf[256], *p = buf, *tok, *cmd = NULL;\n"
        "\tunsigned int n = 0, port = 0;\n"
        "\tbool have_port = false;\n"
        "\tu8 vals[64];\n"
        "\tint err;\n"
        "\n"
        "\tif (count == 0 || count >= sizeof(buf))\n"
        "\t\treturn -EINVAL;\n"
        "\tif (copy_from_user(buf, ubuf, count))\n"
        "\t\treturn -EFAULT;\n"
        "\tbuf[count] = '\\0';\n"
        "\twhile ((tok = strsep(&p, \" \\t\\n\")) != NULL) {\n"
        "\t\tif (!*tok)\n"
        "\t\t\tcontinue;\n"
        "\t\tif (!cmd) {\n"
        "\t\t\tcmd = tok;\n"
        "\t\t} else if (!have_port) {\n"
        "\t\t\tif (kstrtouint(tok, 0, &port) || port > 0xff)\n"
        "\t\t\t\treturn -EINVAL;\n"
        "\t\t\thave_port = true;\n"
        "\t\t} else {\n"
        "\t\t\tif (n >= ARRAY_SIZE(vals) || kstrtou8(tok, 0, &vals[n]))\n"
        "\t\t\t\treturn -EINVAL;\n"
        "\t\t\tn++;\n"
        "\t\t}\n"
        "\t}\n"
        "\tif (!cmd || !have_port)\n"
        "\t\treturn -EINVAL;\n"
        "\n"
        "\tmutex_lock(&pcd->fe_lock);\n"
        "\tif (!strcmp(cmd, \"set\"))\n"
        "\t\terr = fman_pcd_pcp_map_set_locked(pcd, (u8)port, vals, n);\n"
        "\telse if (!strcmp(cmd, \"clear\") && !n)\n"
        "\t\terr = fman_pcd_pcp_map_clear_locked(pcd, (u8)port);\n"
        "\telse\n"
        "\t\terr = -EINVAL;\n"
        "\tmutex_unlock(&pcd->fe_lock);\n"
        "\n"
        "\treturn err ? err : count;\n"
        "}\n"
        "\n"
        "static const struct file_operations fman_pcd_pcp_map_fops = {\n"
        "\t.owner\t\t= THIS_MODULE,\n"
        "\t.open\t\t= fman_pcd_pcp_map_dbg_open,\n"
        "\t.read\t\t= seq_read,\n"
        "\t.write\t\t= fman_pcd_pcp_map_dbg_write,\n"
        "\t.llseek\t\t= seq_lseek,\n"
        "\t.release\t= single_release,\n"
        "};\n"),
    ),
    (
        "create debugfs fe_pcp_map next to fe_ehash",
        "\t\t\t\t\t\t    &fman_pcd_ehash_fops);\n",
        ("\t\t\t\t\t\t    &fman_pcd_ehash_fops);\n"
        "\t\t\t\tdebugfs_create_file(\"fe_pcp_map\", 0644,\n"
        "\t\t\t\t\t\t    pcd->debugfs_dir, pcd,\n"
        "\t\t\t\t\t\t    &fman_pcd_pcp_map_fops);\t/* F-354 */\n"),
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
        print(f"### {MARK}: already applied to {path}")
        return

    for label, old, new in edits:
        n = s.count(old)
        if n != 1:
            print(f"### {MARK}: FATAL: anchor '{label}' in {path} found {n} times (expected 1)")
            sys.exit(1)
        s = s.replace(old, new, 1)

    with open(path, "w") as f:
        f.write(s)
    print(f"### {MARK}: patched {path}")


if __name__ == "__main__":
    apply_one(PCD_H, H_EDITS)
    apply_one(PCD_C, C_EDITS)
