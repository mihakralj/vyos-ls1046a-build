"""Host contract tests for FDO per-op generic-netlink policies (fdo_genl.c)."""

from pathlib import Path
import re

import pytest


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
GENL = ROOT / "kernel/fdo/oot-modules/fdo/fdo_genl.c"
ATTR = ROOT / "kernel/fdo/oot-modules/fdo/fdo_genl_attr.c"


def test_genl_family_uses_per_op_policies():
    genl = GENL.read_text()
    attr = ATTR.read_text()

    assert "static const struct genl_ops fdo_genl_ops[]" in genl
    assert "genl_small_ops" not in genl
    assert "GENL_DONT_VALIDATE_STRICT" not in genl
    assert "GENL_DONT_VALIDATE_DUMP" not in genl

    fam_start = genl.index("static struct genl_family fdo_genl_family")
    fam = genl[fam_start:genl.index("\n};", fam_start) + 3]
    assert ".ops" in fam and "fdo_genl_ops" in fam
    assert ".n_ops" in fam
    assert ".small_ops" not in fam
    assert ".policy" not in fam
    assert ".maxattr" not in fam
    assert ".netnsok" in fam and "false" in fam

    ops_start = genl.index("static const struct genl_ops fdo_genl_ops[]")
    ops = genl[ops_start:genl.index("\n};", ops_start) + 3]
    expected_policies = {
        "FDO_CMD_GET_INFO": "fdo_no_attr_policy",
        "FDO_CMD_GET_MURAM": "fdo_no_attr_policy",
        "FDO_CMD_DUMP_FLOWS": "fdo_no_attr_policy",
        "FDO_CMD_GET_FLOW": "fdo_get_flow_op_policy",
        "FDO_CMD_DUMP_SAS": "fdo_no_attr_policy",
        "FDO_CMD_FLUSH_FLOWS": "fdo_no_attr_policy",
        "FDO_CMD_FLUSH_SAS": "fdo_no_attr_policy",
        "FDO_CMD_SET_POLICER": "fdo_set_policer_op_policy",
        "FDO_CMD_ENGAGE": "fdo_engage_op_policy",
        "FDO_CMD_DISENGAGE": "fdo_disengage_op_policy",
        "FDO_CMD_GET_PORT_STATS": "fdo_get_port_stats_op_policy",
    }
    blocks = re.findall(r"\{[^{}]+\}", ops)
    assert len(blocks) == len(expected_policies)
    seen = {}
    for block in blocks:
        cmd = re.search(r"\.cmd\s*=\s*(\w+)", block).group(1)
        pol = re.search(r"\.policy\s*=\s*(\w+)", block).group(1)
        assert re.search(r"\.maxattr\s*=\s*\S+", block), cmd
        assert "GENL_ADMIN_PERM" in block, cmd
        seen[cmd] = pol
    assert seen == expected_policies

    for sym in (
        "fdo_no_attr_policy",
        "fdo_get_flow_op_policy",
        "fdo_set_policer_op_policy",
        "fdo_engage_op_policy",
        "fdo_disengage_op_policy",
        "fdo_get_port_stats_op_policy",
    ):
        assert f"const struct nla_policy {sym}[" in attr

    # GET_FLOW policy must validate flat FDO_FLOW_ATTR_ID as NLA_U64 (no INFO nest collision).
    gf_start = attr.index("const struct nla_policy fdo_get_flow_op_policy[")
    gf = attr[gf_start:attr.index("\n};", gf_start) + 3]
    assert "[FDO_FLOW_ATTR_ID]" in gf and "NLA_U64" in gf
    assert "[FDO_ATTR_FLOW]" in gf and "NLA_POLICY_NESTED(fdo_flow_policy)" in gf

    # SET_POLICER keeps its op policy but refuses: the tc matchall police offload owns the
    # port-wide ingress policer (G10 Phase 4), and a genl write would clobber it.
    sp_start = genl.index(
        "static int fdo_genl_set_policer_doit(struct sk_buff *skb, struct genl_info *info)\n{"
    )
    sp = genl[sp_start:genl.index("\n}\n", sp_start) + 3]
    assert "return -EOPNOTSUPP;" in sp and "NL_SET_ERR_MSG_MOD(info->extack" in sp
    assert "info->attrs" not in sp

    # GET_FLOW rejects ambiguous hybrid requests carrying both flat id and nested flow.
    gc_start = genl.index(
        "int fdo_genl_get_flow_cookie(const struct nlmsghdr *nlh, struct nlattr **attrs,\n"
        "\t\t\t     u64 *cookie, struct netlink_ext_ack *extack)\n{"
    )
    gc = genl[gc_start:genl.index("\n}\n", gc_start) + 3]
    assert "attrs[FDO_FLOW_ATTR_ID] && attrs[FDO_ATTR_FLOW]" in gc
