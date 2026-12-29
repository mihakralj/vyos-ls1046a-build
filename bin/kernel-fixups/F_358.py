"""F-358 (W3-3): INSERT_L3_HDR (0x44) tunnel encap in the FE ehash record.

Adds tnl_type / tnl_hdr_len / tnl_hdr[40] to struct fman_pcd_fe_flow_action
and struct fman_pcd_vlan_params, plus FMAN_PCD_FE_TNL_INSERT so fdo.ko can
detect the emitter at build time. With tnl_type set (1 = 4o6, 2 = 6o4, the
vendor EN_EHASH_TNL_TYPE_*), fman_pcd_ehash_add_key():
  - refuses anything but a plain routed L2/TX record: no bridge, O/H frag,
    NAT-T, FRAG_DISABLE, SEC policing, MTU check, DSCP->FQ map, VLAN push
    or PPPoE, and a header length other than 40 (4o6) or 20 (6o4);
  - forces the 04/11/12 L2 rebuild prefix (vendor rebuild_l2_hdr);
  - emits 0x44 after TTL/NAT and before INSERT_L2_HDR, with the vendor
    create_tunnel_insert_hm() parameter: word0 = type<<24 | len<<16 |
    IPID start 1 (no calc_cksum, no inherit TC), word1 = 0 (route dest
    offset 0, stats pointer 0, so no MURAM), then the outer header;
  - sets the L2 EtherType to the outer family and ENQ hdr_xpnd_sz to the
    header length.

With tnl_type == 0 the record is byte-identical. Applies after F-350.
Idempotent; count-gated anchors.
"""

import sys
from pathlib import Path

MARK = "F-358"
PCD_H = Path("include/linux/fsl/fman_pcd.h")
PCD_C = Path("drivers/net/ethernet/freescale/fman/fman_pcd.c")

TNL_FIELDS_ACTION = (
    "\t/* F-358 (W3-3): INSERT_L3_HDR (0x44) outer header; 0 = no tunnel,\n"
    "\t * 1 = 4o6 (40 B IPv6 header), 2 = 6o4 (20 B IPv4 header). */\n"
    "\tu8   tnl_type;\n"
    "\tu8   tnl_hdr_len;\n"
    "\tu8   tnl_hdr[40];\n"
)

EDITS = {
    PCD_H: [
        (
            "\tbool sec_police;\t/* F-344 (W1-6f): 0x05 PREEMPT_POLICE_PKT */\n",
            "\tbool sec_police;\t/* F-344 (W1-6f): 0x05 PREEMPT_POLICE_PKT */\n"
            + TNL_FIELDS_ACTION,
            "tunnel fields in struct fman_pcd_fe_flow_action",
        ),
        (
            "\tbool sec_police;\t/* F-344: set OpMask |= 0x04 */\n",
            ("\tbool sec_police;\t/* F-344: set OpMask |= 0x04 */\n"
            "\tu8  tnl_type;\t\t/* F-358 (W3-3): 1 = 4o6, 2 = 6o4 */\n"
            "\tu8  tnl_hdr_len;\t/* F-358: 40 (4o6) or 20 (6o4) */\n"
            "\tu8  tnl_hdr[40];\t/* F-358: outer header template */\n"),
            "tunnel fields in struct fman_pcd_vlan_params",
        ),
        (
            "struct fman_pcd_fe_flow_action {\n",
            ("/* F-358 (W3-3): the FE record emitter builds INSERT_L3_HDR (0x44). */\n"
            "#define FMAN_PCD_FE_TNL_INSERT\t1\n"
            "\n"
            "struct fman_pcd_fe_flow_action {\n"),
            "FMAN_PCD_FE_TNL_INSERT feature macro",
        ),
    ],
    PCD_C: [
        (
            "\tBUILD_BUG_ON(sizeof(struct fman_ehash_ipsec_preempt_op) != 136);\n",
            ("\t/* F-358 (W3-3): a tunnel encap record is a plain routed L2/TX\n"
            "\t * record plus 0x44; refuse every other combination and check the\n"
            "\t * 256 B budget: key, 16 B opcodes, 04/12 prefix, the TTL or\n"
            "\t * worst-case v6 NAT params, 0x44, L2, ENQ and the ctx pointer. */\n"
            "\tif (vlan && vlan->tnl_type) {\n"
            "\t\tsize_t tnl_end = FMAN_EHASH_FLOW_KEY_OFF +\n"
            "\t\t\t\t ALIGN(key_size, sizeof(u32)) + 16 + 4 + 12 +\n"
            "\t\t\t\t ((nat && nat->flags) ? 4 + 4 + 32 : 4) +\n"
            "\t\t\t\t ALIGN(8 + vlan->tnl_hdr_len, 4) + 20 + 16 +\n"
            "\t\t\t\t sizeof(u64);\n"
            "\n"
            "\t\tif (!(l2_dst && l2_src && eth_type) ||\n"
            "\t\t    (vlan->tnl_type == 1 && vlan->tnl_hdr_len != 40) ||\n"
            "\t\t    (vlan->tnl_type == 2 && vlan->tnl_hdr_len != 20) ||\n"
            "\t\t    vlan->tnl_type > 2 || vlan->egress_mtu ||\n"
            "\t\t    vlan->sec_police || vlan->dscp_fq_map ||\n"
            "\t\t    vlan->natpt_dir || vlan->push_tpid2 || vlan->dscp_pcp_map ||\n"
            "\t\t    eth_type != (vlan->tnl_type == 1 ? 0x0800 : 0x86dd) ||\n"
            "\t\t    (vlan->flags & (FMAN_PCD_VLANF_PUSH |\n"
            "\t\t\t\t    FMAN_PCD_VLANF_PPPOE_STRIP |\n"
            "\t\t\t\t    FMAN_PCD_VLANF_PPPOE_INSERT |\n"
            "\t\t\t\t    FMAN_PCD_VLANF_BRIDGE |\n"
            "\t\t\t\t    FMAN_PCD_VLANF_OH_FRAG |\n"
            "\t\t\t\t    FMAN_PCD_VLANF_NATT_INBOUND |\n"
            "\t\t\t\t    FMAN_PCD_VLANF_FRAG_DISABLE)))\n"
            "\t\t\treturn -EOPNOTSUPP;\n"
            "\t\tif (tnl_end > 256)\n"
            "\t\t\treturn -E2BIG;\n"
            "\t}\n"
            "\tBUILD_BUG_ON(sizeof(struct fman_ehash_ipsec_preempt_op) != 136);\n"),
            "tunnel validation and record budget",
        ),
        (
            ("\t\t\tif (vlan && (vlan->flags &\n"
            "\t\t\t\t     (FMAN_PCD_VLANF_POP | FMAN_PCD_VLANF_PUSH |\n"
            "\t\t\t\t      FMAN_PCD_VLANF_PPPOE_STRIP |\n"
            "\t\t\t\t      FMAN_PCD_VLANF_PPPOE_INSERT))) { /* F-260/F-261 */\n"
            "\t\t\t\tr[opc_off + oi++] = FMAN_EHASH_OPC_UPDATE_ETH_RX_STATS;\n"),
            ("\t\t\tif ((vlan && (vlan->flags &\n"
            "\t\t\t\t     (FMAN_PCD_VLANF_POP | FMAN_PCD_VLANF_PUSH |\n"
            "\t\t\t\t      FMAN_PCD_VLANF_PPPOE_STRIP |\n"
            "\t\t\t\t      FMAN_PCD_VLANF_PPPOE_INSERT))) ||\n"
            "\t\t\t    (vlan && vlan->tnl_type)) { /* F-260/F-261, F-358 */\n"
            "\t\t\t\tr[opc_off + oi++] = FMAN_EHASH_OPC_UPDATE_ETH_RX_STATS;\n"),
            "force 04/11 prefix for a tunnel",
        ),
        (
            ("\t\t\tif (vlan && (vlan->flags &\n"
            "\t\t\t\t     (FMAN_PCD_VLANF_POP | FMAN_PCD_VLANF_PUSH |\n"
            "\t\t\t\t      FMAN_PCD_VLANF_PPPOE_STRIP |\n"
            "\t\t\t\t      FMAN_PCD_VLANF_PPPOE_INSERT))) { /* F-260/F-261 */\n"
            "\t\t\t\tr[opc_off + oi++] = FMAN_EHASH_OPC_STRIP_ALL_VLAN;\n"),
            ("\t\t\tif ((vlan && (vlan->flags &\n"
            "\t\t\t\t     (FMAN_PCD_VLANF_POP | FMAN_PCD_VLANF_PUSH |\n"
            "\t\t\t\t      FMAN_PCD_VLANF_PPPOE_STRIP |\n"
            "\t\t\t\t      FMAN_PCD_VLANF_PPPOE_INSERT))) ||\n"
            "\t\t\t    (vlan && vlan->tnl_type)) { /* F-260/F-261, F-358 */\n"
            "\t\t\t\tr[opc_off + oi++] = FMAN_EHASH_OPC_STRIP_ALL_VLAN;\n"),
            "force 12 prefix for a tunnel",
        ),
        (
            ("\t\t\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_PPPOE_INSERT)) {\n"
            "\t\t\t\tr[opc_off + oi++] = 0x43;\t/* INSERT_PPPoE_HDR */\n"),
            ("\t\t\t/* F-358 (W3-3): vendor create_tunnel_insert_hm(): 0x44\n"
            "\t\t\t * after TTL/NAT (which act on the inner header), before\n"
            "\t\t\t * the L2 rebuild, which then carries the outer family. */\n"
            "\t\t\tif (vlan && vlan->tnl_type) {\n"
            "\t\t\t\t#define FMAN_EHASH_OPC_INSERT_L3_HDR\t0x44\n"
            "\t\t\t\tr[opc_off + oi++] = FMAN_EHASH_OPC_INSERT_L3_HDR;\n"
            "\t\t\t\t*(__be32 *)(r + l2poff + 0) =\n"
            "\t\t\t\t\tcpu_to_be32(((u32)vlan->tnl_type << 24) |\n"
            "\t\t\t\t\t\t    ((u32)vlan->tnl_hdr_len << 16) | 1u);\n"
            "\t\t\t\t*(__be32 *)(r + l2poff + 4) = 0;\n"
            "\t\t\t\tmemcpy(r + l2poff + 8, vlan->tnl_hdr, vlan->tnl_hdr_len);\n"
            "\t\t\t\tl2poff += ALIGN(8 + vlan->tnl_hdr_len, 4);\n"
            "\t\t\t\tl2_eth_type = vlan->tnl_type == 1 ? 0x86dd : 0x0800;\n"
            "\t\t\t}\n"
            "\t\t\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_PPPOE_INSERT)) {\n"
            "\t\t\t\tr[opc_off + oi++] = 0x43;\t/* INSERT_PPPoE_HDR */\n"),
            "0x44 emission before PPPoE/VLAN insert",
        ),
        (
            ("\t\t\t\t\tcpu_to_be32(t->pcd->fe_frag_off & 0x00ffffffU);\n"
            "\t\t\t}\n"
            "\t\t\t/* F-328: vendor create_enque_hm() word2"),
            ("\t\t\t\t\tcpu_to_be32(t->pcd->fe_frag_off & 0x00ffffffU);\n"
            "\t\t\t}\n"
            "\t\t\tif (vlan && vlan->tnl_type)\n"
            "\t\t\t\t*(r + enqueue_off + 2) = vlan->tnl_hdr_len;\t/* F-358 hdr_xpnd_sz */\n"
            "\t\t\t/* F-328: vendor create_enque_hm() word2"),
            "ENQ hdr_xpnd_sz",
        ),
        (
            "\t\t\t.sec_police = action->sec_police,\t/* F-344 */\n",
            ("\t\t\t.sec_police = action->sec_police,\t/* F-344 */\n"
            "\t\t\t.tnl_type    = action->tnl_type,\t/* F-358 */\n"
            "\t\t\t.tnl_hdr_len = action->tnl_hdr_len,\t/* F-358 */\n"),
            "thread tunnel fields in fman_pcd_fe_flow_add",
        ),
        (
            "\t\tmemcpy(_nat.sip, action->nat_sip, 16);\n",
            ("\t\tmemcpy(_vlan.tnl_hdr, action->tnl_hdr, sizeof(_vlan.tnl_hdr));\t/* F-358 */\n"
            "\t\tmemcpy(_nat.sip, action->nat_sip, 16);\n"),
            "copy tunnel header in fman_pcd_fe_flow_add",
        ),
        (
            "\t\t\t\t\t\t  action->sec_police) ? &_vlan : NULL,\n",
            ("\t\t\t\t\t\t  action->sec_police ||\n"
            "\t\t\t\t\t\t  action->tnl_type) ? &_vlan : NULL,\n"),
            "pass vlan params for a tunnel",
        ),
    ],
}


F357_VLAN_ARG = (
    "\t\t\t\t\t\t  action->sec_police ||\n"
    "\t\t\t\t\t\t  action->natpt_dir) ? &_vlan : NULL,\n"
)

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
            if label == "pass vlan params for a tunnel" and F357_VLAN_ARG in sources[rel]:
                # F-357 runs first in CI and ends this condition with natpt_dir.
                old, new = F357_VLAN_ARG, F357_VLAN_ARG.replace(
                    "action->natpt_dir)",
                    "action->natpt_dir ||\n\t\t\t\t\t\t  action->tnl_type)", 1)
            sources[rel] = replace_once(sources[rel], old, new, f"{rel.name}: {label}")
    for rel, text in sources.items():
        (root / rel).write_text(text)
    print(f"### {MARK}: INSERT_L3_HDR (0x44) tunnel encap emitter applied")


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
    except (FileNotFoundError, ValueError) as exc:
        print(f"### {MARK}: FATAL: {exc}", file=sys.stderr)
        sys.exit(1)
