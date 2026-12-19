#!/usr/bin/env python3
"""Host verification tests for F-350 (W3-1/W3-2), F-351 (T-FR-X3), and fdo.ko wiring."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FIXUPS = ROOT / "bin/kernel-fixups"


@pytest.fixture
def f350_files(tmp_path):
    pcd_h = tmp_path / "include/linux/fsl/fman_pcd.h"
    pcd_c = tmp_path / "drivers/net/ethernet/freescale/fman/fman_pcd.c"
    pcd_h.parent.mkdir(parents=True)
    pcd_c.parent.mkdir(parents=True)

    pcd_h.write_text(
        "struct fman_pcd_fe_flow_action {\n"
        "\tbool dscp_fq_map;\n"
        "\tu8   sec_plcr_pp_no;\t/* F-344 (W1-6f): 0x05 pp_no when sec_police */\n"
        "\tbool sec_police;\t/* F-344 (W1-6f): 0x05 PREEMPT_POLICE_PKT */\n"
        "};\n"
        "struct fman_pcd_vlan_params {\n"
        "\tbool dscp_fq_map;\t/* F-328: ENQ word2 |= DSCP_FQ_MAP_ENABLE */\n"
        "\t__be32 natt_spi;\t/* F-343: initial SPI for slot 0 */\n"
        "\tu8  sec_plcr_pp_no;\t/* F-344: 0x05 PREEMPT_POLICE_PKT profile */\n"
        "\tbool sec_police;\t/* F-344: set OpMask |= 0x04 */\n"
        "};\n",
        encoding="utf-8",
    )
    pcd_c.write_text(
        "\t\t\tif (vlan && (vlan->flags & FMAN_PCD_VLANF_PUSH)) {\n"
        "\t\t\t\tr[opc_off + oi++] = FMAN_EHASH_OPC_INSERT_VLAN_HDR;\n"
        "\t\t\t\t*(__be32 *)(r + l2poff + 0) =\n"
        "\t\t\t\t\tcpu_to_be32((1u << 24) |\n"
        "\t\t\t\t\t\t    (t->pcd->fe_stats_off & 0x00ffffff));\n"
        "\t\t\t\t*(__be32 *)(r + l2poff + 4) =\n"
        "\t\t\t\t\tcpu_to_be32(((u32)vlan->push_tci << 16) |\n"
        "\t\t\t\t\t\t    l2_eth_type); /* F-272: 0x8864 after 0x43 */\n"
        "\t\t\t\tl2poff += 8;\n"
        "\t\t\t\tl2_eth_type = vlan->push_tpid;\n"
        "\t\t\t}\n"
        "\t\tstruct fman_pcd_vlan_params _vlan = {\n"
        "\t\t\t.sec_police = action->sec_police,\t/* F-344 */\n"
        "\t\t};\n",
        encoding="utf-8",
    )

    return pcd_h, pcd_c


def _apply_twice(tmp_path, script, paths):
    command = [sys.executable, str(FIXUPS / script)]
    subprocess.run(command, cwd=tmp_path, check=True)
    before = [path.read_bytes() for path in paths]
    subprocess.run(command, cwd=tmp_path, check=True)
    assert [path.read_bytes() for path in paths] == before


def test_f350_applies_cleanly_after_f344_and_is_idempotent(tmp_path, f350_files):
    pcd_h, pcd_c = f350_files
    _apply_twice(tmp_path, "F_350.py", f350_files)
    h_text = pcd_h.read_text(encoding="utf-8")
    c_text = pcd_c.read_text(encoding="utf-8")
    assert "vlan_push_tci2" in h_text and "vlan_push_tpid2" in h_text
    assert "dscp_pcp_map" in h_text
    assert "ctrl |= BIT(30);" in c_text
    assert "*(__be32 *)(r + l2poff + 4) =\n\t\t\t\t\t\tcpu_to_be32(((u32)vlan->push_tci2 << 16) |" in c_text
    assert "*(__be32 *)(r + l2poff + 12) = 0;" in c_text
    assert "l2poff += 16;" in c_text
    assert "mutex_unlock(&pcd->fe_lock);" in c_text
    assert "FMAN_PCD_VLANF_PPPOE_INSERT" in c_text


@pytest.fixture
def f351_files(tmp_path):
    dpaa_c = tmp_path / "drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"
    dpaa_c.parent.mkdir(parents=True)
    dpaa_c.write_text(
        "struct dpaa_cls_flower {\n"
        "\tstruct list_head node;\n"
        "\tu32 cookie_lo;\t/* the tc cookie's low 32 bits identify the rule */\n"
        "\tu8 key[FMAN_PCD_FE_ROUTED_KEY_SIZE];\t/* F-259 routed key */\n"
        "\tu8 key_size;\n"
        "};\n"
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
        "\t}\n"
        "\tlist_for_each_entry(pos, &priv->cls_flowers, node) {\n"
        "\t\tif (pos->cookie_lo == (u32)f->cookie)\n"
        "\t\t\told = pos;\n"
        "\t\telse if (dpaa_cls_flower_same_key(pos, key, key_size))\n"
        "\t\t\tgoto out_unlock;\n"
        "\t}\n"
        "\tfl->cookie_lo = (u32)f->cookie;\n"
        "\tlist_for_each_entry(pos, &priv->cls_flowers, node) {\n"
        "\t\tif (pos->cookie_lo == (u32)f->cookie) {\n"
        "\t\tcase FLOW_CLS_DESTROY:\n"
        "\t\t\treturn dpaa_setup_tc_flower_destroy(net_dev, clsf);\n"
        "\t\tdefault:\n",
        encoding="utf-8",
    )

    return (dpaa_c,)


def test_f351_fixes_ipv6_mask_cookie_and_nft_stats(tmp_path, f351_files):
    _apply_twice(tmp_path, "F_351.py", f351_files)
    dpaa_c, = f351_files
    text = dpaa_c.read_text(encoding="utf-8")
    assert "cookie_lo" not in text
    assert "dpaa_ipv6_mask_is_exact" in text
    assert "!ipv6_addr_any" not in text
    assert "case FLOW_CLS_STATS:" in text
    assert "rule->match.dissector->used_keys" in text
    assert "IPPROTO_SCTP" in text


@pytest.mark.parametrize(("script", "fixture"), [
    ("F_350.py", "f350_files"),
    ("F_351.py", "f351_files"),
])
@pytest.mark.parametrize("drift", ["missing-file", "missing-anchor", "duplicate-anchors"])
def test_fixup_refuses_drift_without_rewriting(tmp_path, request, script, fixture, drift):
    paths = request.getfixturevalue(fixture)
    path = paths[0]
    if drift == "missing-file":
        path.unlink()
        diagnostic = "not found"
    elif drift == "missing-anchor":
        path.write_text("/* upstream anchor removed */\n", encoding="utf-8")
        diagnostic = "found 0 times (expected 1)"
    else:
        path.write_bytes(path.read_bytes() * 2)
        diagnostic = "found 2 times (expected 1)"

    before = [p.read_bytes() if p.exists() else None for p in paths]
    result = subprocess.run(
        [sys.executable, str(FIXUPS / script)], cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert diagnostic in result.stdout
    assert [p.read_bytes() if p.exists() else None for p in paths] == before


def test_fdo_oot_safety_invariants():
    hdr = (ROOT / "kernel/fdo/oot-modules/fdo/include/fdo_internal.h").read_text(encoding="utf-8")
    flow = (ROOT / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c").read_text(encoding="utf-8")
    align = (ROOT / "kernel/fdo/oot-modules/fdo/fdo_align.c").read_text(encoding="utf-8")

    # FDO_VLANF_PUSH2 must never be passed raw into FMAN_PCD_VLANF_BRIDGE (bit 4)
    assert "FDO_VLANF_HW_MASK" in hdr
    assert "action.vlan_flags = key->vlan_edit_flags & FDO_VLANF_HW_MASK;" in flow
    # Both W3-1 and W3-2 must remain opt-in (default false) until cold-boot DUT1 gates pass
    assert "static bool fdo_dscp_pcp_offload;" in flow
    assert "static bool fdo_qinq_offload;" in flow
    # PPPoE-over-QinQ must be refused fail-closed
    assert "if (pppoe && (key.vlan_edit_flags & FDO_VLANF_PUSH2))" in flow
    # Outer-first push handling and full nested VLAN upper walk
    assert "key->vlan_push_tci2 = key->vlan_push_tci;" in flow
    assert "netdev_walk_all_upper_dev_rcu(" in flow
    # Alignment class must account for 2-tag push (-8 B => class A)
    assert "if (vlan_edit_flags & FDO_VLANF_PUSH2)" in align
