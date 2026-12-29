"""Host gate for F-358 (W3-3 INSERT_L3_HDR 0x44 tunnel encap emitter).

  - CLI gate against an already-staged tree: ``python3 tests/test_f358_tunnel_insert.py <kernel-tree>``
  - pytest: stages fman_pcd.h/.c from the base tree (KERNEL_TREE or
    work/assembled/linux) into tmp_path, applies F_358 twice and checks the
    generated sources and the CI registration.
"""

import importlib.util
import json
import re
import struct
import sys
from pathlib import Path

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None
ROOT = Path(__file__).resolve().parents[1]
FIXUP = ROOT / "bin/kernel-fixups/F_358.py"
PCD_H = "include/linux/fsl/fman_pcd.h"
PCD_C = "drivers/net/ethernet/freescale/fman/fman_pcd.c"
FILES = (PCD_H, PCD_C)

TYPE_4O6, TYPE_6O4 = 1, 2


def insert_l3_param(tnl_type: int, hdr: bytes) -> bytes:
    """Vendor en_ehash_insert_l3_hdr as create_tunnel_insert_hm() fills it:
    word0 = type<<24 | hdr_len<<16 | IPID start 1 (no calc_cksum, no
    inherit TC), word1 = route_dest_offset 0 | stats_ptr 0, then the header
    padded to 4 B."""
    word0 = (tnl_type << 24) | (len(hdr) << 16) | 1
    raw = struct.pack("!II", word0, 0) + hdr
    return raw + bytes(-len(raw) % 4)


def _body(text: str, signature: str) -> str:
    assert signature in text, f"missing {signature!r}"
    # The last occurrence is the definition; earlier ones are prototypes.
    return text.rsplit(signature, 1)[1].split("\n}\n", 1)[0]


def check_generated_sources(root: Path) -> None:
    hdr = (root / PCD_H).read_text()
    pcd = (root / PCD_C).read_text()

    assert "#define FMAN_PCD_FE_TNL_INSERT\t1" in hdr
    action = hdr.split("struct fman_pcd_fe_flow_action {", 1)[1].split("\n};", 1)[0]
    vlan = hdr.split("struct fman_pcd_vlan_params {", 1)[1].split("\n};", 1)[0]
    for block in (action, vlan):
        assert re.search(r"\bu8\s+tnl_type;", block)
        assert re.search(r"\bu8\s+tnl_hdr_len;", block)
        assert re.search(r"\bu8\s+tnl_hdr\[40\];", block)

    add_key = _body(pcd, "static int fman_pcd_ehash_add_key(struct fman_pcd_ehash_table *t,")
    # Fail-closed validation before any allocation.
    val = add_key.index("vlan && vlan->tnl_type")
    assert val < add_key.index("kzalloc(sizeof(*flow), GFP_KERNEL)")
    v = add_key[val:add_key.index("BUILD_BUG_ON(sizeof(struct fman_ehash_ipsec_preempt_op)")]
    for need in ("vlan->natpt_dir || vlan->push_tpid2 || vlan->dscp_pcp_map",
                 "eth_type != (vlan->tnl_type == 1 ? 0x0800 : 0x86dd)",
                 "tnl_type == 1 && vlan->tnl_hdr_len != 40",
                 "tnl_type == 2 && vlan->tnl_hdr_len != 20",
                 "vlan->egress_mtu", "vlan->sec_police", "vlan->dscp_fq_map",
                 "FMAN_PCD_VLANF_PUSH", "FMAN_PCD_VLANF_PPPOE_INSERT",
                 "FMAN_PCD_VLANF_BRIDGE", "FMAN_PCD_VLANF_OH_FRAG",
                 "FMAN_PCD_VLANF_NATT_INBOUND", "FMAN_PCD_VLANF_FRAG_DISABLE",
                 "> 256"):
        assert need in v, need

    # 0x44 is emitted after TTL/NAT and before PPPoE/VLAN insert and 0x41.
    emit = add_key.index("FMAN_EHASH_OPC_INSERT_L3_HDR;")
    assert add_key.index("if (nat && nat->flags) {") < emit
    assert emit < add_key.index("r[opc_off + oi++] = 0x43;\t/* INSERT_PPPoE_HDR */")
    assert emit < add_key.index("r[opc_off + oi++] = FMAN_EHASH_OPC_INSERT_L2_HDR;")
    assert "#define FMAN_EHASH_OPC_INSERT_L3_HDR\t0x44" in add_key
    blk = add_key[emit - 400:emit + 900]
    assert "((u32)vlan->tnl_type << 24) |" in blk
    assert "((u32)vlan->tnl_hdr_len << 16) | 1u" in blk
    assert "*(__be32 *)(r + l2poff + 4) = 0;" in blk
    assert "memcpy(r + l2poff + 8, vlan->tnl_hdr, vlan->tnl_hdr_len);" in blk
    assert "l2poff += ALIGN(8 + vlan->tnl_hdr_len, 4);" in blk
    assert "l2_eth_type = vlan->tnl_type == 1 ? 0x86dd : 0x0800;" in blk
    # The tunnel rebuilds L2: 04/11/12 prefix forced, as for a VLAN edit.
    assert add_key.count("FMAN_PCD_VLANF_PPPOE_INSERT))) ||\n\t\t\t    (vlan && vlan->tnl_type)) {") == 2
    # ENQ header-expansion size is the outer header length.
    assert "*(r + enqueue_off + 2) = vlan->tnl_hdr_len;\t/* F-358 hdr_xpnd_sz */" in add_key

    flow_add = _body(pcd, "int fman_pcd_fe_flow_add(")
    assert ".tnl_type    = action->tnl_type,\t/* F-358 */" in flow_add
    assert ".tnl_hdr_len = action->tnl_hdr_len,\t/* F-358 */" in flow_add
    assert "memcpy(_vlan.tnl_hdr, action->tnl_hdr, sizeof(_vlan.tnl_hdr));" in flow_add
    vlan_arg = re.search(r"action->sec_police \|\|\n(?:\t+  action->\w+ \|\|\n)*"
                         r"\t+  action->\w+\) \? &_vlan : NULL,", flow_add)
    assert vlan_arg and "action->tnl_type" in vlan_arg.group(0)


def check_registration() -> None:
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    assert setup.index('kernel-fixups/F_353.py"') < setup.index('kernel-fixups/F_358.py"')
    assert 'tests/test_f358_tunnel_insert.py" "$(pwd)"' in setup
    manifest = json.loads((ROOT / "bin/kernel-fixups/manifest.json").read_text())
    assert "F_358.py" in manifest["active"]


def _load_fixup():
    spec = importlib.util.spec_from_file_location("f_358", FIXUP)
    assert spec and spec.loader, f"fixup missing: {FIXUP}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _stage(tmp_path: Path) -> None:
    from test_f344_sec_policer import _base_tree

    base = _base_tree()
    if "F-358" in (base / PCD_C).read_text():
        pytest.skip("base tree already has F-358; CLI gate verifies assembled tree")
    for rel in FILES:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((base / rel).read_text())


def test_insert_l3_param_golden():
    v4 = bytes.fromhex("45000000000000004029000000000000") + bytes(4)
    p = insert_l3_param(TYPE_6O4, v4)
    assert len(p) == 28 and p[:8] == bytes.fromhex("0214000100000000")
    p6 = insert_l3_param(TYPE_4O6, bytes(40))
    assert len(p6) == 48 and p6[:4] == bytes.fromhex("01280001")


def test_fixup_generates_insert_l3_emitter(tmp_path):
    _stage(tmp_path)
    fixup = _load_fixup()
    fixup.apply(tmp_path)
    first = {rel: (tmp_path / rel).read_text() for rel in FILES}
    fixup.apply(tmp_path)
    assert first == {rel: (tmp_path / rel).read_text() for rel in FILES}, "not idempotent"
    check_generated_sources(tmp_path)


def test_fixup_refuses_partial_application(tmp_path):
    _stage(tmp_path)
    hdr = tmp_path / PCD_H
    hdr.write_text(hdr.read_text() + "\n/* F-358 */\n")
    with pytest.raises(ValueError, match="partial"):
        _load_fixup().apply(tmp_path)


def test_fixup_is_registered_in_ci():
    check_registration()


if __name__ == "__main__":
    tree = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    check_generated_sources(tree)
    check_registration()
    print("### F-358: INSERT_L3_HDR tunnel encap emitter verified")
