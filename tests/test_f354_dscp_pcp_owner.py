#!/usr/bin/env python3
"""Host checks for F-354 (W3-1): FMan-global DSCP->PCP owner map.

Covers the encode-node template layout, the 8-byte map compiler, byte-only
MURAM writes with readback, the flow_add bit-30 gate, the fdo.ko owner-port
decision, fixup application, and (with a tree path) the generated sources.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None

ROOT = Path(__file__).resolve().parents[1]
FIXUP = ROOT / "bin/kernel-fixups/F_354.py"
FDO_C = ROOT / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c"

C_PRELUDE = """
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint64_t dma_addr_t;
#define __iomem
#define FMAN_EHASH_INT_BUF_POOL_SIZE (256 * 128)
#define FMAN_EHASH_GLOBAL_MEM_SIZE 256
#define FMAN_EHASH_PCP_MAP_OFF FMAN_EHASH_INT_BUF_POOL_SIZE
#define FMAN_EHASH_PCP_MAP_COUNT 8
#define FMAN_PCD_VLANF_PUSH (1u << 1)
"""


def _load_fixup():
    spec = importlib.util.spec_from_file_location("f354", FIXUP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _function(text: str, name: str) -> str:
    match = re.search(
        r"^static [^\n]*\b" + re.escape(name) + r"\(.*?^\}\n",
        text, re.S | re.M)
    assert match, f"{name} not found"
    return match.group(0)


def _new_text(mod) -> str:
    return "".join(new for _, _, new in mod.H_EDITS + mod.C_EDITS)


def _old_text(mod) -> str:
    return "".join(old for _, old, _ in mod.H_EDITS + mod.C_EDITS)


def _run_c(body: str, name: str) -> str:
    with tempfile.TemporaryDirectory() as temp_dir:
        src = Path(temp_dir) / f"{name}.c"
        exe = Path(temp_dir) / name
        src.write_text(C_PRELUDE + body)
        subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", str(src),
                        "-o", str(exe)], check=True)
        return subprocess.run([str(exe)], check=True, capture_output=True,
                              text=True).stdout


ENCODE_HARNESS = """
struct fman_pcd_ehash_table {
    u8 key_size;
    u8 hash_shift;
    u8 hash_mask_bits;
    u32 ad[4];
};
%s
int main(void) {
    struct fman_pcd_ehash_table t = { .key_size = 0x32, .hash_shift = 0,
                                      .hash_mask_bits = 0xf };
    fman_pcd_ehash_encode_node(&t, 0xf7080000ULL, 0x4c100UL);
    printf("%%08x %%08x %%08x %%08x\\n", t.ad[0], t.ad[1], t.ad[2], t.ad[3]);
    return 0;
}
"""

# Live eth4 root AD dump (MURAM, written by fe_enter_write_vendor_node).
LIVE_ROOT_AD = "b2400000 f7080000 04c1080f"


def check_encode_node_matches_live_root_ad():
    mod = _load_fixup()
    new = _function(_new_text(mod), "fman_pcd_ehash_encode_node")
    old = _function(_old_text(mod), "fman_pcd_ehash_encode_node")

    out = _run_c(ENCODE_HARNESS % new, "encode_new").split()
    assert " ".join(out[:3]) == LIVE_ROOT_AD
    assert out[3] == "00000000"
    # The harness must tell the pre-F-354 template apart from the live AD.
    old_out = _run_c(ENCODE_HARNESS % old, "encode_old").split()
    assert " ".join(old_out[:3]) != LIVE_ROOT_AD


MAP_HARNESS = """
static u8 mem[16];
static int stuck = -1;
static void iowrite8(u8 v, void *p)
{
    long i = (u8 *)p - mem;
    assert(i >= 0 && i < 8);
    mem[i] = (i == stuck) ? (v ^ 1) : v;
}
static u8 ioread8(void *p) { return *(u8 *)p; }
%s
%s
int main(void) {
    u8 in64[64], out[8], g8[8] = {0, 1, 2, 3, 4, 5, 6, 7};
    bool usable;
    int i;

    assert(fman_pcd_pcp_map_compile(g8, 8, out, &usable) == 0);
    assert(usable && !memcmp(out, g8, 8));
    for (i = 0; i < 64; i++)
        in64[i] = (u8)(7 - i / 8);
    assert(fman_pcd_pcp_map_compile(in64, 64, out, &usable) == 0);
    for (i = 0; i < 8; i++)
        assert(usable && out[i] == 7 - i);
    in64[46] = 5;           /* EF differs from CS5 group neighbours */
    assert(fman_pcd_pcp_map_compile(in64, 64, out, &usable) == 0);
    assert(!usable);
    for (i = 0; i < 8; i++)
        assert(out[i] == 0);
    g8[3] = 8;
    assert(fman_pcd_pcp_map_compile(g8, 8, out, &usable) == -EINVAL);
    assert(fman_pcd_pcp_map_compile(in64, 7, out, &usable) == -EINVAL);
    assert(fman_pcd_pcp_map_compile(in64, 32, out, &usable) == -EINVAL);

    for (i = 8; i < 16; i++)
        mem[i] = (u8)(0xa0 + i);       /* SEC failure counters */
    g8[3] = 3;
    assert(fman_pcd_pcp_map_write(mem, g8) == 0);
    assert(!memcmp(mem, g8, 8));
    for (i = 8; i < 16; i++)
        assert(mem[i] == 0xa0 + i);
    stuck = 5;
    assert(fman_pcd_pcp_map_write(mem, g8) == -EIO);
    for (i = 8; i < 16; i++)
        assert(mem[i] == 0xa0 + i);
    puts("ok");
    return 0;
}
"""


def check_map_compile_and_byte_write():
    text = _new_text(_load_fixup())
    out = _run_c(MAP_HARNESS % (_function(text, "fman_pcd_pcp_map_compile"),
                                _function(text, "fman_pcd_pcp_map_write")),
                 "pcp_map")
    assert out.strip() == "ok"


FLOW_OK_HARNESS = """
struct fman_pcd {
    unsigned long fe_int_buf_off;
    u8 fe_pcp_owner;
    bool fe_pcp_usable;
    bool fe_pcp_verified;
};
struct fman_pcd_vlan_params {
    u32 flags;
    u16 push_tpid2;
};
%s
int main(void) {
    struct fman_pcd p = { 0x4c100, 0x09, true, true };
    struct fman_pcd_vlan_params v = { FMAN_PCD_VLANF_PUSH, 0 };

    assert(fman_pcd_pcp_flow_ok_locked(&p, &v, 0x09));
    assert(!fman_pcd_pcp_flow_ok_locked(&p, &v, 0x08));
    assert(!fman_pcd_pcp_flow_ok_locked(&p, &v, 0x00));
    v.push_tpid2 = 0x88a8;
    assert(!fman_pcd_pcp_flow_ok_locked(&p, &v, 0x09));
    v.push_tpid2 = 0;
    v.flags = 0;
    assert(!fman_pcd_pcp_flow_ok_locked(&p, &v, 0x09));
    v.flags = FMAN_PCD_VLANF_PUSH;
    p.fe_pcp_verified = false;
    assert(!fman_pcd_pcp_flow_ok_locked(&p, &v, 0x09));
    p.fe_pcp_verified = true;
    p.fe_pcp_usable = false;
    assert(!fman_pcd_pcp_flow_ok_locked(&p, &v, 0x09));
    p.fe_pcp_usable = true;
    p.fe_int_buf_off = 0;
    assert(!fman_pcd_pcp_flow_ok_locked(&p, &v, 0x09));
    p.fe_int_buf_off = 0x4c100;
    p.fe_pcp_owner = 0;
    assert(!fman_pcd_pcp_flow_ok_locked(&p, &v, 0x00));
    puts("ok");
    return 0;
}
"""


def check_flow_add_bit30_gate():
    text = _new_text(_load_fixup())
    out = _run_c(FLOW_OK_HARNESS % _function(text,
                                             "fman_pcd_pcp_flow_ok_locked"),
                 "flow_ok")
    assert out.strip() == "ok"


FDO_HARNESS = """
%s
int main(void) {
    assert(fdo_dscp_pcp_decide(true, 1) == 1);
    assert(fdo_dscp_pcp_decide(false, 1) == -EOPNOTSUPP);
    assert(fdo_dscp_pcp_decide(true, 0) == 0);
    assert(fdo_dscp_pcp_decide(false, 0) == 0);
    assert(fdo_dscp_pcp_decide(true, -EOPNOTSUPP) == -EOPNOTSUPP);
    assert(fdo_dscp_pcp_decide(true, -ENODEV) == -EOPNOTSUPP);
    puts("ok");
    return 0;
}
"""


def check_fdo_owner_port_decision():
    fdo = FDO_C.read_text()
    out = _run_c(FDO_HARNESS % _function(fdo, "fdo_dscp_pcp_decide"),
                 "fdo_decide")
    assert out.strip() == "ok"
    build = fdo.split("W3-1: opt-in DSCP->PCP", 1)[1].split(
        "G10 Phase 3", 1)[0]
    assert "fman_pcd_dscp_pcp_port_state(" in build
    assert "action.dscp_pcp_port" in build
    assert "action.dscp_pcp_map = has_map" not in build


def check_registration():
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    assert setup.index("kernel-fixups/F_353.py") < setup.index(
        "kernel-fixups/F_354.py") < setup.index(
        "tests/test_f354_dscp_pcp_owner.py")
    manifest = json.loads(
        (ROOT / "bin/kernel-fixups/manifest.json").read_text())
    assert "F_354.py" in manifest["active"]
    f350 = (ROOT / "bin/kernel-fixups/F_350.py").read_text()
    assert "64-entry" not in f350
    assert "F-354" not in "".join(new for _, _, new in
                                  _load_module("F_350.py").C_EDITS)


def _load_module(name: str):
    spec = importlib.util.spec_from_file_location(
        name[:-3], ROOT / "bin/kernel-fixups" / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_fixup_applies_once(tmp_path: Path):
    mod = _load_fixup()
    pcd_h = tmp_path / mod.PCD_H
    pcd_c = tmp_path / mod.PCD_C
    pcd_h.parent.mkdir(parents=True)
    pcd_c.parent.mkdir(parents=True)
    pcd_h.write_text("".join(old + "\n" for _, old, _ in mod.H_EDITS))
    pcd_c.write_text("".join(old + "\n" for _, old, _ in mod.C_EDITS))
    cmd = [sys.executable, str(FIXUP)]
    first = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True,
                           check=True)
    assert first.stdout.count("### F-354: patched") == 2
    snapshot = (pcd_h.read_text(), pcd_c.read_text())
    second = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True,
                            check=True)
    assert second.stdout.count("already applied") == 2
    assert (pcd_h.read_text(), pcd_c.read_text()) == snapshot


def check_generated_sources(root: Path):
    hdr = (root / "include/linux/fsl/fman_pcd.h").read_text()
    pcd = (root / "drivers/net/ethernet/freescale/fman/fman_pcd.c").read_text()
    assert "64-entry DSCP->PCP" not in pcd
    for symbol in ("fman_pcd_dscp_pcp_map_set", "fman_pcd_dscp_pcp_map_clear",
                   "fman_pcd_dscp_pcp_port_state"):
        assert f"EXPORT_SYMBOL_GPL({symbol});" in pcd
        assert symbol + "(" in hdr
    assert "u8   dscp_pcp_port;" in hdr
    get = pcd.split("static int fman_pcd_ehash_int_buf_get(", 1)[1].split(
        "\n}\n", 1)[0]
    assert (get.index("memset_io(v, 0,")
            < get.index("fman_pcd_pcp_map_sync_locked(pcd,")
            < get.index("pcd->fe_int_buf_off = aligned_off;"))
    flow_add = pcd.split("int fman_pcd_fe_flow_add(", 1)[1].split(
        "EXPORT_SYMBOL_GPL(fman_pcd_fe_flow_add);", 1)[0]
    assert "!fman_pcd_pcp_flow_ok_locked(pcd, &_vlan," in flow_add
    encode = pcd.split("static void fman_pcd_ehash_encode_node(", 1)[1].split(
        "\n}\n", 1)[0]
    assert "<< 12" not in encode
    assert "(2U << 30)" in encode


def test_encode_node_matches_live_root_ad():
    check_encode_node_matches_live_root_ad()


def test_map_compile_and_byte_write():
    check_map_compile_and_byte_write()


def test_flow_add_bit30_gate():
    check_flow_add_bit30_gate()


def test_fdo_owner_port_decision():
    check_fdo_owner_port_decision()


def test_registration():
    check_registration()


def test_fixup_applies_once(tmp_path):
    check_fixup_applies_once(tmp_path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <kernel-tree>", file=sys.stderr)
        sys.exit(2)
    check_encode_node_matches_live_root_ad()
    check_map_compile_and_byte_write()
    check_flow_add_bit30_gate()
    check_generated_sources(Path(sys.argv[1]))
    print("### F-354: DSCP->PCP owner map host checks passed")
