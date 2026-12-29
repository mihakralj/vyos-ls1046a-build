"""F-350 (W3-1 DSCP->PCP + W3-2 QinQ 802.1ad): extend INSERT_VLAN_HDR (0x42).

Adds opt-in fields to struct fman_pcd_fe_flow_action and struct
fman_pcd_vlan_params:
  - vlan_push_tci2 / vlan_push_tpid2 (push_tci2 / push_tpid2): when non-zero,
    emits a 2-tag INSERT_VLAN_HDR (num_hdrs=2, 12B param) with inner C-tag
    first carrying running l2_eth_type and outer S-tag second carrying inner
    TPID (vlan->push_tpid), and updates INSERT_L2_HDR EtherType to outer TPID
    (vlan->push_tpid2). Refuses PPPoE-over-QinQ and non-802.1Q/802.1ad TPIDs
    fail-closed (-EOPNOTSUPP).
  - dscp_pcp_map: when true, sets bit 30 (0x40000000) of the INSERT_VLAN_HDR
    control word to enable the per-packet lookup in the FMan-global 8-byte
    dscp_vlanpcp map (en_exthash_global_mem +0, index DSCP >> 3).
    fman_pcd_fe_flow_add() refuses it here; F-354 admits it for the
    verified owner port of that map.

When push_tpid2 == 0 and dscp_pcp_map == false, the emitted record is 100%
byte-identical to existing single-tag flows.

Applies after F-349. Idempotent; count-gated anchors.
"""

import sys

MARK = "F-350"
PCD_H = "include/linux/fsl/fman_pcd.h"
PCD_C = "drivers/net/ethernet/freescale/fman/fman_pcd.c"

H_EDITS = [
    (
        "add W3-1/W3-2 fields to struct fman_pcd_fe_flow_action",
        ("\tbool sec_police;\t/* F-344 (W1-6f): 0x05 PREEMPT_POLICE_PKT */\n"
        "};\n"),
        ("\tbool sec_police;\t/* F-344 (W1-6f): 0x05 PREEMPT_POLICE_PKT */\n"
        "\t/* F-350 (W3-2): optional outer S-tag for 2-tag QinQ push (0 = single-tag). */\n"
        "\tu16  vlan_push_tci2;\n"
        "\tu16  vlan_push_tpid2;\n"
        "\t/* F-350 (W3-1): set INSERT_VLAN_HDR bit 30 (DSCP->PCP MURAM lookup). */\n"
        "\tbool dscp_pcp_map;\n"
        "};\n"),
    ),
    (
        "add W3-1/W3-2 fields to struct fman_pcd_vlan_params",
        ("\tbool sec_police;\t/* F-344: set OpMask |= 0x04 */\n"
        "};\n"),
        ("\tbool sec_police;\t/* F-344: set OpMask |= 0x04 */\n"
        "\tu16 push_tci2;\t\t/* F-350 (W3-2): outer S-tag TCI */\n"
        "\tu16 push_tpid2;\t\t/* F-350 (W3-2): outer S-tag TPID (0 = single) */\n"
        "\tbool dscp_pcp_map;\t/* F-350 (W3-1): INSERT_VLAN_HDR bit 30 */\n"
        "};\n"),
    ),
]

C_EDITS = [
    (
        "extend INSERT_VLAN_HDR (0x42) emitter for W3-1 bit 30 and W3-2 2-tag QinQ",
        ("\t\t\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_PUSH)) {\n"
        "\t\t\t\tr[opc_off + oi++] = FMAN_EHASH_OPC_INSERT_VLAN_HDR;\n"
        "\t\t\t\t*(__be32 *)(r + l2poff + 0) =\n"
        "\t\t\t\t\tcpu_to_be32((1u << 24) |\n"
        "\t\t\t\t\t\t    (t->pcd->fe_stats_off & 0x00ffffff));\n"
        "\t\t\t\t*(__be32 *)(r + l2poff + 4) =\n"
        "\t\t\t\t\tcpu_to_be32(((u32)vlan->push_tci << 16) |\n"
        "\t\t\t\t\t\t    l2_eth_type); /* F-272: 0x8864 after 0x43 */\n"
        "\t\t\t\tl2poff += 8;\n"
        "\t\t\t\tl2_eth_type = vlan->push_tpid;\n"
        "\t\t\t}\n"),
        ("\t\t\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_PUSH)) {\n"
        "\t\t\t\tbool qinq = vlan->push_tpid2 != 0;\n"
        "\t\t\t\tu32 ctrl = ((qinq ? 2u : 1u) << 24) |\n"
        "\t\t\t\t\t   (t->pcd->fe_stats_off & 0x00ffffff);\n"
        "\n"
        "\t\t\t\tif (vlan->dscp_pcp_map)\n"
        "\t\t\t\t\tctrl |= BIT(30); /* F-350 (W3-1): DSCP->PCP */\n"
        "\t\t\t\tr[opc_off + oi++] = FMAN_EHASH_OPC_INSERT_VLAN_HDR;\n"
        "\t\t\t\t*(__be32 *)(r + l2poff + 0) = cpu_to_be32(ctrl);\n"
        "\t\t\t\tif (qinq) {\n"
        "\t\t\t\t\t/* F-350 (W3-2): vlanhdr[0] is outer S-tag carrying\n"
        "\t\t\t\t\t * inner TPID, vlanhdr[1] is inner C-tag carrying\n"
        "\t\t\t\t\t * l2_eth_type, followed by ALIGN(2,4)=4B zero\n"
        "\t\t\t\t\t * vlan_stats_offsets (cdx_ehash.c:2246-2283). */\n"
        "\t\t\t\t\t*(__be32 *)(r + l2poff + 4) =\n"
        "\t\t\t\t\t\tcpu_to_be32(((u32)vlan->push_tci2 << 16) |\n"
        "\t\t\t\t\t\t\t    vlan->push_tpid);\n"
        "\t\t\t\t\t*(__be32 *)(r + l2poff + 8) =\n"
        "\t\t\t\t\t\tcpu_to_be32(((u32)vlan->push_tci << 16) |\n"
        "\t\t\t\t\t\t\t    l2_eth_type);\n"
        "\t\t\t\t\t*(__be32 *)(r + l2poff + 12) = 0;\n"
        "\t\t\t\t\tl2poff += 16;\n"
        "\t\t\t\t\tl2_eth_type = vlan->push_tpid2;\n"
        "\t\t\t\t} else {\n"
        "\t\t\t\t\t*(__be32 *)(r + l2poff + 4) =\n"
        "\t\t\t\t\t\tcpu_to_be32(((u32)vlan->push_tci << 16) |\n"
        "\t\t\t\t\t\t\t    l2_eth_type); /* F-272: 0x8864 after 0x43 */\n"
        "\t\t\t\t\tl2poff += 8;\n"
        "\t\t\t\t\tl2_eth_type = vlan->push_tpid;\n"
        "\t\t\t\t}\n"
        "\t\t\t}\n"),
    ),
    (
        "thread W3-1/W3-2 fields and fail-closed QinQ validation in fman_pcd_fe_flow_add",
        ("\t\t\t.sec_police = action->sec_police,\t/* F-344 */\n"
        "\t\t};\n"),
        ("\t\t\t.sec_police = action->sec_police,\t/* F-344 */\n"
        "\t\t\t.push_tci2   = action->vlan_push_tci2,\t/* F-350 */\n"
        "\t\t\t.push_tpid2  = action->vlan_push_tpid2,\t/* F-350 */\n"
        "\t\t\t.dscp_pcp_map = action->dscp_pcp_map,\t/* F-350 */\n"
        "\t\t};\n"
        "\t\tif ((_vlan.push_tpid2 &&\n"
        "\t\t     (!(_vlan.flags & FMAN_PCD_VLANF_PUSH) ||\n"
        "\t\t      (_vlan.flags & FMAN_PCD_VLANF_PPPOE_INSERT) ||\n"
        "\t\t      (_vlan.push_tpid2 != 0x88a8 /* ETH_P_8021AD */ &&\n"
        "\t\t       _vlan.push_tpid2 != 0x8100 /* ETH_P_8021Q */) ||\n"
        "\t\t      _vlan.push_tpid != 0x8100 /* ETH_P_8021Q */)) ||\n"
        "\t\t    _vlan.dscp_pcp_map) {\n"
        "\t\t\t/* F-350: unlock fe_lock before returning; dscp_pcp_map\n"
        "\t\t\t * fails closed unless the FMan-global 8-byte DSCP->PCP\n"
        "\t\t\t * map has a verified owner port. */\n"
        "\t\t\tmutex_unlock(&pcd->fe_lock);\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t\t}\n"),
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
