"""Host gate for F-357 (X2 NATPT 0x51/0x52 probe record) and the fdo.ko node.

  - CLI gate against an already-staged tree: ``python3 tests/test_f357_natpt.py <kernel-tree>``
  - pytest: stages fman_pcd.{c,h} from the base tree (KERNEL_TREE or
    work/assembled/linux) into tmp_path, applies F_357 twice, compiles the
    generated record emitter and validator on the host and checks the
    record bytes, the fdo.ko natpt node invariants and the CI registration.
"""

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None
ROOT = Path(__file__).resolve().parents[1]
FIXUP = ROOT / "bin/kernel-fixups/F_357.py"
PCD_C = "drivers/net/ethernet/freescale/fman/fman_pcd.c"
PCD_H = "include/linux/fsl/fman_pcd.h"
FILES = (PCD_C, PCD_H)
FDO = ROOT / "kernel/fdo/oot-modules/fdo"

HARNESS = r"""
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint16_t __be16;
typedef uint32_t __be32;
#define cpu_to_be16(x) htons(x)
#define cpu_to_be32(x) htonl(x)
#define ALIGN(x, a) (((x) + (a) - 1) & ~((size_t)(a) - 1))
#define BIT(n) (1u << (n))
@DEFINES@
@STRUCT@
@HELPERS@

static const u8 dst[6] = {2, 0, 0, 0, 0, 0x15};
static const u8 src[6] = {2, 0, 0, 0, 0, 0x03};

static u32 be32_at(const u8 *r, size_t off)
{
	u32 v;

	memcpy(&v, r + off, 4);
	return ntohl(v);
}

static void tmpl4to6(struct fman_pcd_vlan_params *v)
{
	memset(v, 0, sizeof(*v));
	v->natpt_dir = FMAN_PCD_NATPT_4TO6;
	v->natpt_tmpl_len = 40;
	v->natpt_word = (1u << 24) | (40u << 16);
	v->natpt_tmpl[0] = 0x60;
	v->natpt_tmpl[6] = 17;
	for (int i = 8; i < 40; i++)
		v->natpt_tmpl[i] = (u8)i;
}

static void tmpl6to4(struct fman_pcd_vlan_params *v)
{
	memset(v, 0, sizeof(*v));
	v->natpt_dir = FMAN_PCD_NATPT_6TO4;
	v->natpt_tmpl_len = 20;
	v->natpt_word = (1u << 24) | (20u << 16) | 1u;
	v->natpt_tmpl[0] = 0x45;
	v->natpt_tmpl[6] = 0x40;
	for (int i = 12; i < 20; i++)
		v->natpt_tmpl[i] = (u8)i;
}

int main(void)
{
	struct fman_pcd_vlan_params v, bad;
	u8 r[320];
	/* 50 B routed key: opc_off = 8 + ALIGN(50, 4), param_off = opc_off + 16. */
	const size_t opc_off = 60, param_off = 76;
	size_t enq;

	tmpl4to6(&v);
	assert(fman_pcd_natpt_check(&v, 0x86dd) == 0);
	memset(r, 0, sizeof(r));
	enq = fman_pcd_ehash_emit_natpt(r, opc_off, param_off, 0x12345678u, &v,
					dst, src, 0x86dd);
	assert(enq == 144);
	assert(r[60] == 0x04 && r[61] == 0x11 && r[62] == 0x51 &&
	       r[63] == 0x41 && r[64] == 0x01);
	for (int i = 65; i < 76; i++)
		assert(r[i] == 0);
	assert(be32_at(r, 76) == 0x00345678u);
	assert(be32_at(r, 80) == 0x01280000u);
	assert(!memcmp(r + 84, v.natpt_tmpl, 40));
	assert(be32_at(r, 124) == 0x4000000eu);
	assert(!memcmp(r + 128, dst, 6) && !memcmp(r + 134, src, 6));
	assert(r[140] == 0x86 && r[141] == 0xdd && r[142] == 0 && r[143] == 0);
	for (size_t i = enq; i < sizeof(r); i++)
		assert(r[i] == 0);

	tmpl6to4(&v);
	assert(fman_pcd_natpt_check(&v, 0x0800) == 0);
	memset(r, 0, sizeof(r));
	enq = fman_pcd_ehash_emit_natpt(r, opc_off, param_off, 0x00abcdefu, &v,
					dst, src, 0x0800);
	assert(enq == 124);
	assert(r[60] == 0x04 && r[61] == 0x11 && r[62] == 0x52 &&
	       r[63] == 0x41 && r[64] == 0x01 && r[65] == 0);
	assert(be32_at(r, 76) == 0x00abcdefu);
	assert(be32_at(r, 80) == 0x01140001u);
	assert(!memcmp(r + 84, v.natpt_tmpl, 20));
	assert(be32_at(r, 104) == 0x4000000eu);
	assert(r[120] == 0x08 && r[121] == 0x00);

	/* Fail closed: direction, family, length, word and template. */
	tmpl4to6(&bad); bad.natpt_dir = 3;
	assert(fman_pcd_natpt_check(&bad, 0x86dd) == -EINVAL);
	tmpl4to6(&bad);
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl4to6(&bad); bad.natpt_tmpl_len = 20;
	assert(fman_pcd_natpt_check(&bad, 0x86dd) == -EINVAL);
	tmpl4to6(&bad); bad.natpt_word = (1u << 24) | (20u << 16);
	assert(fman_pcd_natpt_check(&bad, 0x86dd) == -EINVAL);
	tmpl4to6(&bad); bad.natpt_word |= 1u << 27;
	assert(fman_pcd_natpt_check(&bad, 0x86dd) == -EINVAL);
	tmpl4to6(&bad); bad.natpt_word |= 1u << 26;
	assert(fman_pcd_natpt_check(&bad, 0x86dd) == -EINVAL);
	tmpl4to6(&bad); bad.natpt_word |= 1u;
	assert(fman_pcd_natpt_check(&bad, 0x86dd) == -EINVAL);
	tmpl4to6(&bad); bad.natpt_tmpl[0] = 0x45;
	assert(fman_pcd_natpt_check(&bad, 0x86dd) == -EINVAL);
	tmpl6to4(&bad); bad.natpt_tmpl[9] = 17;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl6to4(&bad); bad.natpt_tmpl[10] = 1;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl6to4(&bad); bad.natpt_tmpl[0] = 0x46;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl6to4(&bad); bad.flags = 1;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl6to4(&bad); bad.egress_mtu = 1500;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl6to4(&bad); bad.dscp_fq_map = true;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl6to4(&bad); bad.sec_police = true;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl6to4(&bad); bad.dscp_pcp_map = true;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	tmpl6to4(&bad); bad.push_tpid2 = 0x88a8;
	assert(fman_pcd_natpt_check(&bad, 0x0800) == -EINVAL);
	puts("ok");
	return 0;
}
"""


def _load_fixup():
    spec = importlib.util.spec_from_file_location("f357", FIXUP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _body(text: str, signature: str) -> str:
    assert signature in text, f"missing {signature!r}"
    return text.split(signature, 1)[1].split("\n}\n", 1)[0]


def _harness_source(root: Path) -> str:
    pcd = (root / PCD_C).read_text()
    hdr = (root / PCD_H).read_text()
    helpers = pcd.split("/* F-357-HELPERS-BEGIN */", 1)[1].split(
        "/* F-357-HELPERS-END */", 1)[0]
    defines = "\n".join(re.findall(r"^#define FMAN_PCD_NATPT_\w+.*$", hdr, re.MULTILINE))
    struct = re.search(r"struct fman_pcd_vlan_params \{.*?\n\};", hdr, re.DOTALL)
    assert struct, "struct fman_pcd_vlan_params missing"
    return (HARNESS.replace("@DEFINES@", defines)
            .replace("@STRUCT@", struct.group(0))
            .replace("@HELPERS@", helpers))


def check_record_bytes(root: Path, work: Path) -> None:
    src = work / "f357_natpt.c"
    exe = work / "f357_natpt"
    src.write_text(_harness_source(root))
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", str(src), "-o", str(exe)],
                   check=True)
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
    assert out.stdout.strip() == "ok"


def check_generated_sources(root: Path) -> None:
    pcd = (root / PCD_C).read_text()
    hdr = (root / PCD_H).read_text()

    action = hdr.split("struct fman_pcd_fe_flow_action {", 1)[1].split("\n};", 1)[0]
    for field in ("u8   natpt_dir;", "u8   natpt_tmpl_len;", "u32  natpt_word;",
                  "u8   natpt_tmpl[FMAN_PCD_NATPT_TMPL_MAX];"):
        assert field in action, field
    params = hdr.split("struct fman_pcd_vlan_params {", 1)[1].split("\n};", 1)[0]
    assert "natpt_tmpl[FMAN_PCD_NATPT_TMPL_MAX];" in params
    assert "#define FMAN_PCD_NATPT_TMPL_MAX\t40" in hdr
    assert hdr.index("#define FMAN_PCD_NATPT_TMPL_MAX") < hdr.index(
        "struct fman_pcd_fe_flow_action {")

    add_key = _body(pcd, "static int fman_pcd_ehash_add_key(struct fman_pcd_ehash_table *t,\n"
                         "\t\t\t\t  const u8 *key, u8 key_size,\n"
                         "\t\t\t\t  u32 enq_off, u32 fqid, bool stats,\n"
                         "\t\t\t\t  const u8 *l2_dst, const u8 *l2_src,\n"
                         "\t\t\t\t  u16 eth_type,\n"
                         "\t\t\t\t  const struct fman_pcd_nat_params *nat,\n"
                         "\t\t\t\t  const struct fman_pcd_vlan_params *vlan,\n"
                         "\t\t\t\t  u8 owner, u64 owner_token)\n{")
    gate = add_key.index("if (vlan && vlan->natpt_dir) {\n\t\tif (!(l2_dst && l2_src && eth_type)")
    assert gate < add_key.index("fman_pcd_ehash_del_key(t, key, key_size)")
    natpt_branch = add_key.index("if (vlan && vlan->natpt_dir) {\n\t\t\tenqueue_off = "
                                 "fman_pcd_ehash_emit_natpt(")
    legacy = add_key.index("} else if (l2_dst && l2_src && eth_type) {")
    assert natpt_branch < legacy
    assert "FMAN_EHASH_FLOW_KEY_OFF + ALIGN(FMAN_EHASH_FLOW_KEY_MAX, sizeof(u32))" in add_key
    assert "((vlan && vlan->natpt_dir) ? 0x1000 : 0x3000)" in add_key

    flow_add = _body(pcd, "int fman_pcd_fe_flow_add(struct fman *fm, u8 hw_port_id,")
    check = flow_add.index("if (action->natpt_dir &&")
    assert check < flow_add.index("F-350: unlock fe_lock")
    natpt_check = flow_add[check:flow_add.index("return -EINVAL;", check)]
    for field in ("!action->tx_fqid", "action->rx_fqid", "action->drop_action",
                  "action->nat_flags", "action->vlan_flags", "action->egress_mtu",
                  "action->sec_police", "action->dscp_fq_map", "action->dscp_pcp_map",
                  "fman_pcd_natpt_check(&_vlan, action->eth_type)"):
        assert field in natpt_check, field
    assert "action->natpt_dir != 0 /* F-357: probe counts HITs */," in flow_add
    assert "false /* F-189(genl-stats-false) */" not in flow_add
    vlan_arg = re.search(r"action->sec_police \|\|\n(?:\t+  action->\w+ \|\|\n)*"
                         r"\t+  action->\w+\) \? &_vlan : NULL,", flow_add)
    assert vlan_arg and "action->natpt_dir" in vlan_arg.group(0)


def check_legacy_branch_unchanged(base: Path, root: Path) -> None:
    """natpt_dir == 0 keeps every existing record byte-identical."""
    end = "} else if (vlan && (vlan->flags & FMAN_PCD_VLANF_NATT_INBOUND)) {"
    old = (base / PCD_C).read_text().split("\t\tif (l2_dst && l2_src && eth_type) {", 1)[1]
    new = (root / PCD_C).read_text().split("\t\t} else if (l2_dst && l2_src && eth_type) {", 1)[1]
    assert old.split(end, 1)[0] == new.split(end, 1)[0]


def check_fdo_node() -> None:
    flow = (FDO / "fdo_flow_offload.c").read_text()
    main = (FDO / "fdo_main.c").read_text()
    debugfs = (FDO / "fdo_debugfs.c").read_text()
    internal = (FDO / "include/fdo_internal.h").read_text()

    block = flow.split("/* X2 NATPT probe: begin */", 1)[1].split("/* X2 NATPT probe: end */", 1)[0]
    gated = block.split("#ifdef CONFIG_NET_FDO_DEBUG_FS", 1)[1]
    assert "static bool fdo_natpt_enabled;" in gated
    assert "module_param_cb(natpt_probe, &fdo_natpt_param_ops, &fdo_natpt_enabled, 0600);" in gated
    assert 'debugfs_create_file("natpt", 0600, root, NULL, &fdo_natpt_fops);' in gated
    write = _body(gated, "static ssize_t fdo_natpt_write(struct file *file,")
    assert write.index("if (!READ_ONCE(fdo_natpt_enabled))") < write.index("fdo_natpt_parse(")
    assert "return -EPERM;" in write
    add = _body(gated, "static int fdo_natpt_add(const struct fdo_natpt_req *req)")
    assert "rtnl_lock" not in add
    assert (add.index("mutex_lock(&fdo_natpt_lock);")
            < add.index("mutex_lock(&fdo_flow_lifecycle_lock);")
            < add.index("fdo_fe_flow_publish("))
    assert "FMAN_PCD_FE_OWNER_FDO" in add or "fman_pcd_fe_alloc_token()" in add
    teardown = _body(gated, "static int fdo_natpt_teardown_locked(void)")
    assert "fdo_fe_flow_remove_one_retain(" in teardown
    assert "fdo_fe_del_settled(" in teardown or "NATPT_ORPHANED" in teardown

    withdraw = _body(flow, "int fdo_flow_port_withdraw(u8 hw_port_id, int ifindex)\n{")
    assert withdraw.index("fdo_natpt_port_withdraw(hw_port_id, ifindex);") < withdraw.index(
        "mutex_lock(&fdo_flow_lifecycle_lock);")
    exit_fn = main.split("static void __exit fdo_exit(void)", 1)[1]
    assert exit_fn.index("fdo_natpt_exit();") < exit_fn.index("fdo_debugfs_exit();")
    assert "fdo_natpt_debugfs_init(fdo_debugfs_root);" in debugfs
    for sym in ("int fdo_natpt_parse(const char *line, struct fdo_natpt_req *req);",
                "int fdo_natpt_build(const struct fdo_natpt_req *req, u32 *word,"):
        assert sym in internal, sym

    kbuild = (FDO / "tests/Kbuild").read_text()
    assert "fdo_test_natpt.o" in kbuild
    assert "fdo_natpt_suite" in (FDO / "tests/fdo_test_main.c").read_text()


def check_registration() -> None:
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    assert setup.index('bin/kernel-fixups/F_353.py"') < setup.index(
        'bin/kernel-fixups/F_357.py"') < setup.index('tests/test_f357_natpt.py" "$(pwd)"')
    manifest = json.loads((ROOT / "bin/kernel-fixups/manifest.json").read_text())
    assert "F_357.py" in manifest["active"]


def _stage(tmp_path: Path) -> Path:
    from test_f344_sec_policer import _base_tree

    base = _base_tree()
    if "F-357" in (base / PCD_C).read_text():
        pytest.skip("base tree already has F-357; CLI gate verifies assembled tree")
    for rel in FILES:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((base / rel).read_text())
    return base


def test_fixup_applies_idempotently_and_emits_the_natpt_record(tmp_path):
    base = _stage(tmp_path / "tree")
    root = tmp_path / "tree"
    fixup = _load_fixup()
    fixup.apply(root)
    first = {rel: (root / rel).read_text() for rel in FILES}
    fixup.apply(root)
    assert first == {rel: (root / rel).read_text() for rel in FILES}, "not idempotent"
    check_generated_sources(root)
    check_legacy_branch_unchanged(base, root)
    check_record_bytes(root, tmp_path)


def test_fixup_refuses_partial_application(tmp_path):
    _stage(tmp_path)
    hdr = tmp_path / PCD_H
    hdr.write_text(hdr.read_text() + "\n/* F-357 */\n")
    with pytest.raises(ValueError, match="partial"):
        _load_fixup().apply(tmp_path)


def test_fdo_natpt_node_is_lab_only_and_torn_down():
    check_fdo_node()


def test_fixup_is_registered_in_ci():
    check_registration()


if __name__ == "__main__":
    tree = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    check_generated_sources(tree)
    with tempfile.TemporaryDirectory(dir=tree) as work:
        check_record_bytes(tree, Path(work))
    check_registration()
    print("### F-357: NATPT 0x51/0x52 probe record verified")
