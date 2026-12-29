"""F-357 (X2): NATPT_4to6 (0x51) / NATPT_6to4 (0x52) one-flow probe record.

Adds opt-in fields to struct fman_pcd_fe_flow_action and struct
fman_pcd_vlan_params (natpt_dir, natpt_tmpl_len, natpt_word, natpt_tmpl[40])
and a separate record emitter for the vendor create_natpt_hm() chain
(we-are-mono/ASK cdx/cdx_ehash.c, docs/flowtable/nat64.md):

    04 UPDATE_ETH_RX_STATS   be32 stats scratch (0x11 must never lead)
    11 STRIP_ETH_HDR
    51|52 NATPT              be32 word, then the 40/20 B template, 4B aligned
    41 INSERT_L2_HDR         0x4000000e, dst, src, output EtherType
    01 ENQUEUE_PKT           generic ENQ param (mtu 0xffff, hdr_xpnd_sz 0)

fman_pcd_fe_flow_add() accepts natpt_dir only on an L2/TX record with no
NAT, VLAN, MTU, DSCP or SEC-policer edit, and enables the record's packet
counter (+256) so the probe can count HITs. natpt_dir == 0 leaves every
existing record byte-identical. Only the fdo.ko lab probe
(CONFIG_NET_FDO_DEBUG_FS, natpt_probe=1) sets natpt_dir; production
admission keeps refusing cross-family flows. UNPROVEN on 210.10.1.

Spec: specs/x2-nat64-probe-abi.md. Host gate: tests/test_f357_natpt.py.
Applies after F-350. Idempotent; count-gated anchors; refuses a partial
application.
"""

import sys
from pathlib import Path

MARK = "F-357"
PCD_H = Path("include/linux/fsl/fman_pcd.h")
PCD_C = Path("drivers/net/ethernet/freescale/fman/fman_pcd.c")

NATPT_FIELDS = (
    "\tu8   natpt_dir;\t\t/* F-357: FMAN_PCD_NATPT_4TO6/_6TO4, 0 = none */\n"
    "\tu8   natpt_tmpl_len;\t/* F-357: 40 (4to6) or 20 (6to4) */\n"
    "\tu32  natpt_word;\t/* F-357: host-order NATPT parameter word */\n"
    "\tu8   natpt_tmpl[FMAN_PCD_NATPT_TMPL_MAX];\t/* F-357: output L3 header */\n"
)

H_EDITS = [
    (
        "#define FMAN_PCD_FE_ROUTED_KEY_SIZE 50\n",
        ("#define FMAN_PCD_FE_ROUTED_KEY_SIZE 50\n"
        "/* F-357 (X2): NATPT probe record (opcodes 04 11 51|52 41 01). The word\n"
        " * holds flags in [26:24] (24 = TTL/hop limit from the replaced header,\n"
        " * 25 = 6to4 TOS copy, 26 = 6to4 template ID), the template length in\n"
        " * [23:16] and, for 6to4, the first IPv4 ID in [15:0]. */\n"
        "#define FMAN_PCD_NATPT_4TO6\t1\n"
        "#define FMAN_PCD_NATPT_6TO4\t2\n"
        "#define FMAN_PCD_NATPT_TMPL_MAX\t40\n"
        "#define FMAN_PCD_NATPT_WORD_MASK\t0x07ffffffU\n"
        "#define FMAN_PCD_NATPT_WORD_TTL\t(1U << 24)\n"
        "#define FMAN_PCD_NATPT_WORD_TPL_ID\t(1U << 26)\n"),
        "NATPT constants",
    ),
    (
        ("\t/* F-350 (W3-1): set INSERT_VLAN_HDR bit 30 (DSCP->PCP MURAM lookup). */\n"
        "\tbool dscp_pcp_map;\n"
        "};\n"),
        "\t/* F-350 (W3-1): set INSERT_VLAN_HDR bit 30 (DSCP->PCP MURAM lookup). */\n"
        "\tbool dscp_pcp_map;\n"
        "\t/* F-357 (X2): NATPT lab probe; tx_fqid only, no other edit. */\n"
        + NATPT_FIELDS + "};\n",
        "action NATPT fields",
    ),
    (
        ("\tbool dscp_pcp_map;\t/* F-350 (W3-1): INSERT_VLAN_HDR bit 30 */\n"
        "};\n"),
        "\tbool dscp_pcp_map;\t/* F-350 (W3-1): INSERT_VLAN_HDR bit 30 */\n"
        + NATPT_FIELDS + "};\n",
        "vlan_params NATPT fields",
    ),
]

HELPERS = r"""/* F-357-HELPERS-BEGIN */
/* F-357 (X2): vendor create_natpt_hm() record, emitted on its own so no
 * other branch changes. Each check fails closed: the handler loses the
 * frame on a wrong template length (nat64.md), and nothing else may share
 * the record. */
#define FMAN_PCD_NATPT_OPC_STATS	0x04
#define FMAN_PCD_NATPT_OPC_STRIP_ETH	0x11
#define FMAN_PCD_NATPT_OPC_4TO6		0x51
#define FMAN_PCD_NATPT_OPC_6TO4		0x52
#define FMAN_PCD_NATPT_OPC_INSERT_L2	0x41
#define FMAN_PCD_NATPT_OPC_ENQUEUE	0x01

static int fman_pcd_natpt_check(const struct fman_pcd_vlan_params *v,
				u16 eth_type)
{
	bool v6out = v->natpt_dir == FMAN_PCD_NATPT_4TO6;
	u8 len = v6out ? 40 : 20;
	u32 w = v->natpt_word;
	const u8 *h = v->natpt_tmpl;

	if (v->natpt_dir != FMAN_PCD_NATPT_4TO6 &&
	    v->natpt_dir != FMAN_PCD_NATPT_6TO4)
		return -EINVAL;
	if (eth_type != (v6out ? 0x86dd : 0x0800) || v->natpt_tmpl_len != len)
		return -EINVAL;
	if ((w & ~FMAN_PCD_NATPT_WORD_MASK) || ((w >> 16) & 0xff) != len ||
	    !(w & FMAN_PCD_NATPT_WORD_TTL))
		return -EINVAL;
	if (v6out && ((w & FMAN_PCD_NATPT_WORD_TPL_ID) || (w & 0xffff) ||
		      (h[0] >> 4) != 6))
		return -EINVAL;
	/* The microcode adds protocol, length and checksum to the template's
	 * sum: those fields must be zero. */
	if (!v6out && (h[0] != 0x45 || h[2] || h[3] || h[9] || h[10] || h[11]))
		return -EINVAL;
	if (v->flags || v->egress_mtu || v->dscp_fq_map || v->sec_police ||
	    v->dscp_pcp_map || v->push_tpid2)
		return -EINVAL;
	return 0;
}

/* Returns the ENQUEUE parameter offset. */
static size_t fman_pcd_ehash_emit_natpt(u8 *r, size_t opc_off, size_t param_off,
					u32 stats_off,
					const struct fman_pcd_vlan_params *v,
					const u8 *l2_dst, const u8 *l2_src,
					u16 eth_type)
{
	size_t p = param_off;

	r[opc_off + 0] = FMAN_PCD_NATPT_OPC_STATS;
	*(__be32 *)(r + p) = cpu_to_be32(stats_off & 0x00ffffff);
	p += 4;
	r[opc_off + 1] = FMAN_PCD_NATPT_OPC_STRIP_ETH;
	r[opc_off + 2] = v->natpt_dir == FMAN_PCD_NATPT_4TO6 ?
			 FMAN_PCD_NATPT_OPC_4TO6 : FMAN_PCD_NATPT_OPC_6TO4;
	*(__be32 *)(r + p) = cpu_to_be32(v->natpt_word);
	memcpy(r + p + 4, v->natpt_tmpl, v->natpt_tmpl_len);
	p += 4 + ALIGN(v->natpt_tmpl_len, sizeof(u32));
	r[opc_off + 3] = FMAN_PCD_NATPT_OPC_INSERT_L2;
	r[opc_off + 4] = FMAN_PCD_NATPT_OPC_ENQUEUE;
	*(__be32 *)(r + p) = cpu_to_be32(0x4000000e);
	memcpy(r + p + 4, l2_dst, 6);
	memcpy(r + p + 10, l2_src, 6);
	*(__be16 *)(r + p + 16) = cpu_to_be16(eth_type);
	return p + 20;
}
/* F-357-HELPERS-END */

"""

ADD_KEY_DEF = (
    "\t\t\t\t  u8 owner, u64 owner_token)\n"
    "{\n"
    "\tint frag_bpid = 0;\t/* F-262 */\n"
)

C_EDITS = [
    (
        "/* F-189(add-key-stats-param): stats flag requests the 320B extended\n",
        HELPERS + "/* F-189(add-key-stats-param): stats flag requests the 320B extended\n",
        "NATPT helpers before add_key",
    ),
    (
        "\tBUILD_BUG_ON(sizeof(struct fman_ehash_ipsec_preempt_op) != 136);\n",
        ("\t/* F-357 (X2): NATPT is an L2/TX record with no other edit. */\n"
        "\tif (vlan && vlan->natpt_dir) {\n"
        "\t\tif (!(l2_dst && l2_src && eth_type) || (nat && nat->flags) ||\n"
        "\t\t    fman_pcd_natpt_check(vlan, eth_type))\n"
        "\t\t\treturn -EINVAL;\n"
        "\t}\n"
        "\tBUILD_BUG_ON(FMAN_EHASH_FLOW_KEY_OFF + ALIGN(FMAN_EHASH_FLOW_KEY_MAX, sizeof(u32)) +\n"
        "\t\t     16 + 4 + 4 + FMAN_PCD_NATPT_TMPL_MAX + 20 + 16 + sizeof(u64) >\n"
        "\t\t     FMAN_EHASH_REC_PKT_COUNT_OFF);\n"
        "\tBUILD_BUG_ON(sizeof(struct fman_ehash_ipsec_preempt_op) != 136);\n"),
        "add_key NATPT gate",
    ),
    (
        "\t\tu16 flags = stats ? 0x3000 : 0;\n",
        ("\t\t/* F-357: NATPT probe has no MURAM timestamp_counter at +280;\n"
        "\t\t * set SET_STATS_ENABLE (0x1000) without SET_TIMESTAMP_ENABLE. */\n"
        "\t\tu16 flags = stats ? ((vlan && vlan->natpt_dir) ? 0x1000 : 0x3000) : 0;\n"),
        "add_key NATPT stats-only flag",
    ),
    (
        ("\t\tif (l2_dst && l2_src && eth_type) {\n"
        "\t\t\t/* F-200 (T-M7-2 S3): for routed IPv4, prepend UPDATE_TTL\n"),
        ("\t\tif (vlan && vlan->natpt_dir) {\n"
        "\t\t\tenqueue_off = fman_pcd_ehash_emit_natpt(r, opc_off, param_off,\n"
        "\t\t\t\t\t\t\t\tt->pcd->fe_stats_off,\n"
        "\t\t\t\t\t\t\t\tvlan, l2_dst, l2_src,\n"
        "\t\t\t\t\t\t\t\teth_type);\t/* F-357 */\n"
        "\t\t} else if (l2_dst && l2_src && eth_type) {\n"
        "\t\t\t/* F-200 (T-M7-2 S3): for routed IPv4, prepend UPDATE_TTL\n"),
        "emitter NATPT branch",
    ),
    (
        ("\t\t\t.dscp_pcp_map = action->dscp_pcp_map,\t/* F-350 */\n"
        "\t\t};\n"),
        ("\t\t\t.dscp_pcp_map = action->dscp_pcp_map,\t/* F-350 */\n"
        "\t\t\t.natpt_dir = action->natpt_dir,\t/* F-357 */\n"
        "\t\t\t.natpt_tmpl_len = action->natpt_tmpl_len,\n"
        "\t\t\t.natpt_word = action->natpt_word,\n"
        "\t\t};\n"
        "\t\tmemcpy(_vlan.natpt_tmpl, action->natpt_tmpl,\n"
        "\t\t       sizeof(_vlan.natpt_tmpl));\n"
        "\t\t/* F-357 (X2): unlock fe_lock before refusing a NATPT record\n"
        "\t\t * that is not a bare L2/TX probe record. */\n"
        "\t\tif (action->natpt_dir &&\n"
        "\t\t    (!action->tx_fqid || action->rx_fqid || action->drop_action ||\n"
        "\t\t     action->nat_flags || action->vlan_flags || action->egress_mtu ||\n"
        "\t\t     action->sec_police || action->dscp_fq_map ||\n"
        "\t\t     action->dscp_pcp_map || action->vlan_push_tpid2 ||\n"
        "\t\t     fman_pcd_natpt_check(&_vlan, action->eth_type))) {\n"
        "\t\t\tmutex_unlock(&pcd->fe_lock);\n"
        "\t\t\treturn -EINVAL;\n"
        "\t\t}\n"),
        "flow_add NATPT params",
    ),
    (
        "\t\t\t\t\t\t false /* F-189(genl-stats-false) */,\n",
        "\t\t\t\t\t\t action->natpt_dir != 0 /* F-357: probe counts HITs */,\n",
        "flow_add NATPT stats",
    ),
    (
        "\t\t\t\t\t\t  action->sec_police) ? &_vlan : NULL,\n",
        ("\t\t\t\t\t\t  action->sec_police ||\n"
        "\t\t\t\t\t\t  action->natpt_dir) ? &_vlan : NULL,\n"),
        "flow_add NATPT vlan params",
    ),
]

EDITS = {PCD_H: H_EDITS, PCD_C: C_EDITS}
DSCP_MAP_LINE = "\tbool dscp_pcp_map;\n"
F354_ACTION_TAIL = (
    "\t/* F-354 (W3-1): egress hw port id; bit 30 needs the PCP map owner. */\n"
    "\tu8   dscp_pcp_port;\n"
)


def replace_once(text: str, old: str, new: str, label: str) -> str:
    n = text.count(old)
    if n != 1:
        raise ValueError(f"anchor '{label}' found {n} times (expected 1)")
    return text.replace(old, new, 1)


def apply(root: Path) -> None:
    sources = {rel: (root / rel).read_text() for rel in EDITS}
    if all(MARK in text for text in sources.values()):
        print(f"### {MARK}: already applied")
        return
    if any(MARK in text for text in sources.values()):
        raise ValueError(f"partial {MARK} application detected")
    if sources[PCD_C].count(ADD_KEY_DEF) != 1:
        raise ValueError("fman_pcd_ehash_add_key definition anchor not unique")
    for rel, changes in EDITS.items():
        for old, new, label in changes:
            if label == "action NATPT fields" and F354_ACTION_TAIL in sources[rel]:
                # F-354 runs first in CI and appends dscp_pcp_port.
                old = old.replace(DSCP_MAP_LINE, DSCP_MAP_LINE + F354_ACTION_TAIL, 1)
                new = new.replace(DSCP_MAP_LINE, DSCP_MAP_LINE + F354_ACTION_TAIL, 1)
            sources[rel] = replace_once(sources[rel], old, new, f"{rel.name}: {label}")
    for rel, text in sources.items():
        (root / rel).write_text(text)
    print(f"### {MARK}: NATPT 0x51/0x52 probe record emitter applied")


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
    except (FileNotFoundError, ValueError) as exc:
        print(f"### {MARK}: FATAL: {exc}", file=sys.stderr)
        sys.exit(1)
