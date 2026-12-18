"""F-351 (T-FR-X3): harden tc-flower / nft ingress `flags offload` static ACL drop.

Fixes four defects in 0198 dpaa_setup_tc_flower_replace() / block_cb so that
both `tc filter ... flower` and `nft` netdev-hook `ingress` chains with
`flags offload` work safely and fail closed:
  1. Fix inverted IPv6 mask check: `!ipv6_addr_any(&m6.mask->src)` rejected
     all exact-match IPv6 rules (ffff::ffff). Check all four 32-bit mask words
     equal 0xffffffff instead.
  2. Reject unsupported match keys (`used_keys` outside CONTROL|BASIC|
     IPV4_ADDRS|IPV6_ADDRS|PORTS) so nft/tc rules matching TCP flags, VLAN,
     DSCP, MAC, etc. stay in software instead of over-matching.
  3. Require exact `FLOW_DISSECTOR_KEY_PORTS` for TCP/UDP rules (preventing a
     portless 3-tuple rule from silently matching port 0->0 in the 5-tuple ehash).
  4. Track full 64-bit `unsigned long cookie` (eliminating 32-bit pointer-cookie
     truncation collisions on ARM64) and handle `FLOW_CLS_STATS` cleanly
     (return 0 with no HW stats populated) so `nft list ruleset` succeeds.

Applies after F-350 (and F-279/F-280). Idempotent; count-gated anchors.
"""

import sys

MARK = "F-351"
DPAA_ETH_C = "drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"

EDITS = [
    (
        "widen dpaa_cls_flower cookie from u32 cookie_lo to unsigned long cookie",
        "struct dpaa_cls_flower {\n"
        "\tstruct list_head node;\n"
        "\tu32 cookie_lo;\t/* the tc cookie's low 32 bits identify the rule */\n"
        "\tu8 key[FMAN_PCD_FE_ROUTED_KEY_SIZE];\t/* F-259 routed key */\n"
        "\tu8 key_size;\n"
        "};\n",
        "struct dpaa_cls_flower {\n"
        "\tstruct list_head node;\n"
        "\tunsigned long cookie;\t/* F-351: full 64-bit tc/nft rule cookie */\n"
        "\tu8 key[FMAN_PCD_FE_ROUTED_KEY_SIZE];\t/* F-259 routed key */\n"
        "\tu8 key_size;\n"
        "};\n"
        "\n"
        "static bool dpaa_ipv6_mask_is_exact(const struct in6_addr *mask)\n"
        "{\n"
        "\treturn mask->s6_addr32[0] == cpu_to_be32(0xffffffffU) &&\n"
        "\t       mask->s6_addr32[1] == cpu_to_be32(0xffffffffU) &&\n"
        "\t       mask->s6_addr32[2] == cpu_to_be32(0xffffffffU) &&\n"
        "\t       mask->s6_addr32[3] == cpu_to_be32(0xffffffffU);\n"
        "}\n",
    ),
    (
        "reject unsupported dissector keys, fix IPv6 mask check, and require TCP/UDP ports",
        "\tif (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_BASIC))\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\tflow_rule_match_basic(rule, &mb);\n"
        "\tif (mb.mask->n_proto != cpu_to_be16(0xffff) ||\n"
        "\t    mb.mask->ip_proto != 0xff)\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\n"
        "\tis_v6 = (mb.key->n_proto == cpu_to_be16(ETH_P_IPV6));\n"
        "\tif (!is_v6 && mb.key->n_proto != cpu_to_be16(ETH_P_IP))\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\n"
        "\tif (is_v6) {\n"
        "\t\tif (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_IPV6_ADDRS))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t\tflow_rule_match_ipv6_addrs(rule, &m6);\n"
        "\t\tif (!ipv6_addr_any(&m6.mask->src) ||\n"
        "\t\t    !ipv6_addr_any(&m6.mask->dst))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t} else {\n"
        "\t\tif (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_IPV4_ADDRS))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t\tflow_rule_match_ipv4_addrs(rule, &m4);\n"
        "\t\tif (m4.mask->src != cpu_to_be32(0xffffffff) ||\n"
        "\t\t    m4.mask->dst != cpu_to_be32(0xffffffff))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t}\n"
        "\n"
        "\tif (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_PORTS)) {\n"
        "\t\tflow_rule_match_ports(rule, &mp);\n"
        "\t\tif (mp.mask->src != cpu_to_be16(0xffff) ||\n"
        "\t\t    mp.mask->dst != cpu_to_be16(0xffff))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t}\n",
        "\t/* F-351 (T-FR-X3): fail closed on any dissector key the ehash\n"
        "\t * 5-tuple cannot express (VLAN, TCP flags, DSCP, MAC, etc.). */\n"
        "\tif (rule->match.dissector->used_keys &\n"
        "\t    ~(BIT_ULL(FLOW_DISSECTOR_KEY_CONTROL) |\n"
        "\t      BIT_ULL(FLOW_DISSECTOR_KEY_BASIC) |\n"
        "\t      BIT_ULL(FLOW_DISSECTOR_KEY_IPV4_ADDRS) |\n"
        "\t      BIT_ULL(FLOW_DISSECTOR_KEY_IPV6_ADDRS) |\n"
        "\t      BIT_ULL(FLOW_DISSECTOR_KEY_PORTS)))\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\tif (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_CONTROL)) {\n"
        "\t\tstruct flow_match_control mc;\n"
        "\n"
        "\t\tflow_rule_match_control(rule, &mc);\n"
        "\t\tif (mc.mask->flags)\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t}\n"
        "\n"
        "\tif (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_BASIC))\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\tflow_rule_match_basic(rule, &mb);\n"
        "\tif (mb.mask->n_proto != cpu_to_be16(0xffff) ||\n"
        "\t    mb.mask->ip_proto != 0xff)\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\n"
        "\tis_v6 = (mb.key->n_proto == cpu_to_be16(ETH_P_IPV6));\n"
        "\tif (!is_v6 && mb.key->n_proto != cpu_to_be16(ETH_P_IP))\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\n"
        "\tif (is_v6) {\n"
        "\t\tif (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_IPV6_ADDRS))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t\tflow_rule_match_ipv6_addrs(rule, &m6);\n"
        "\t\tif (!dpaa_ipv6_mask_is_exact(&m6.mask->src) ||\n"
        "\t\t    !dpaa_ipv6_mask_is_exact(&m6.mask->dst))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t} else {\n"
        "\t\tif (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_IPV4_ADDRS))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t\tflow_rule_match_ipv4_addrs(rule, &m4);\n"
        "\t\tif (m4.mask->src != cpu_to_be32(0xffffffff) ||\n"
        "\t\t    m4.mask->dst != cpu_to_be32(0xffffffff))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t}\n"
        "\n"
        "\tif (mb.key->ip_proto == IPPROTO_TCP ||\n"
        "\t    mb.key->ip_proto == IPPROTO_UDP ||\n"
        "\t    mb.key->ip_proto == IPPROTO_SCTP) {\n"
        "\t\tif (!flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_PORTS))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t} else if (mb.key->ip_proto != IPPROTO_ICMP &&\n"
        "\t\t   mb.key->ip_proto != IPPROTO_ICMPV6) {\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\t}\n"
        "\tif (flow_rule_match_key(rule, FLOW_DISSECTOR_KEY_PORTS)) {\n"
        "\t\tflow_rule_match_ports(rule, &mp);\n"
        "\t\tif (mp.mask->src != cpu_to_be16(0xffff) ||\n"
        "\t\t    mp.mask->dst != cpu_to_be16(0xffff))\n"
        "\t\t\treturn -EOPNOTSUPP;\n"
        "\t}\n",
    ),
    (
        "use full 64-bit cookie in flower replace",
        "\tlist_for_each_entry(pos, &priv->cls_flowers, node) {\n"
        "\t\tif (pos->cookie_lo == (u32)f->cookie)\n"
        "\t\t\told = pos;\n"
        "\t\telse if (dpaa_cls_flower_same_key(pos, key, key_size))\n"
        "\t\t\tgoto out_unlock;\n"
        "\t}\n",
        "\tlist_for_each_entry(pos, &priv->cls_flowers, node) {\n"
        "\t\tif (pos->cookie == f->cookie)\n"
        "\t\t\told = pos;\n"
        "\t\telse if (dpaa_cls_flower_same_key(pos, key, key_size))\n"
        "\t\t\tgoto out_unlock;\n"
        "\t}\n",
    ),
    (
        "store full 64-bit cookie on insert",
        "\tfl->cookie_lo = (u32)f->cookie;\n",
        "\tfl->cookie = f->cookie;\n",
    ),
    (
        "match full 64-bit cookie in flower destroy",
        "\tlist_for_each_entry(pos, &priv->cls_flowers, node) {\n"
        "\t\tif (pos->cookie_lo == (u32)f->cookie) {\n",
        "\tlist_for_each_entry(pos, &priv->cls_flowers, node) {\n"
        "\t\tif (pos->cookie == f->cookie) {\n",
    ),
    (
        "handle FLOW_CLS_STATS in dpaa_setup_tc_block_cb for nft ingress flags offload",
        "\t\tcase FLOW_CLS_DESTROY:\n"
        "\t\t\treturn dpaa_setup_tc_flower_destroy(net_dev, clsf);\n"
        "\t\tdefault:\n",
        "\t\tcase FLOW_CLS_DESTROY:\n"
        "\t\t\treturn dpaa_setup_tc_flower_destroy(net_dev, clsf);\n"
        "\t\tcase FLOW_CLS_STATS:\n"
        "\t\t\t/* F-351 (T-FR-X3): nft ingress flags offload queries\n"
        "\t\t\t * FLOW_CLS_STATS on ruleset dump; no per-rule HW\n"
        "\t\t\t * counters exist, so succeed with zero delta. */\n"
        "\t\t\treturn 0;\n"
        "\t\tdefault:\n",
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
    apply_one(DPAA_ETH_C, EDITS)
