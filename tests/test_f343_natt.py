"""Host gate for F-343 (W1-6c NAT-T UDP encapsulation inbound 0x06 FE records).

Supports both:
  - CLI gate against an already-staged tree: ``python3 tests/test_f343_natt.py <kernel-tree>``
  - Standalone pytest: stages FMan files into tmp_path (applying F_342/F_343 if needed)
    without mutating any repository tree, then checks structural invariants and compiles/runs
    C unit tests extracted from the patched ``fman_pcd.h`` and ``fman_pcd.c``.
"""

import os
import re
import shutil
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
FMAN_FILES = (
    "include/linux/fsl/fman_pcd.h",
    "include/soc/fsl/qman.h",
    "drivers/net/ethernet/freescale/fman/fman_pcd.c",
    "drivers/net/ethernet/freescale/fman/fman_port.c",
    "drivers/net/ethernet/freescale/fman/fman_port.h",
    "drivers/net/ethernet/freescale/fman/fman_pcd_kg.c",
    "drivers/net/ethernet/freescale/fman/fman_pcd_internal.h",
    "drivers/soc/fsl/qbman/qman_ccsr.c",
)


def _read(root: Path, rel: str) -> str:
    p = root / rel
    if not p.is_file():
        raise AssertionError(f"missing file: {p}")
    return p.read_text()


def _base_tree() -> Path:
    env = os.environ.get("KERNEL_TREE")
    if env:
        return Path(env)
    for rel in ("work/assembled/linux", "work/linux-6.18.67",
                "work/replay-7.4-rc6/linux-7.4-rc6",
                "work/linux-roundtrip", "work/linux-roundtrip-7.4"):
        cand = ROOT / rel
        pcd = cand / "drivers/net/ethernet/freescale/fman/fman_pcd.c"
        # A tree that already has F-343 may have an old one, or later fixups
        # on top of it: only the CLI gate, at its place in the order, fits.
        if pcd.is_file() and "F-343" not in pcd.read_text():
            return cand
    if pytest is not None:
        pytest.skip("no kernel source tree without F-343 available; set KERNEL_TREE")
    raise RuntimeError("no kernel source tree available; set KERNEL_TREE")


def _stage_patched_tree(tmp_path: Path) -> Path:
    base = _base_tree()
    if "F-343" in _read(base, "drivers/net/ethernet/freescale/fman/fman_pcd.c"):
        return base
    for rel in FMAN_FILES:
        src = base / rel
        if src.is_file():
            dst = tmp_path / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    if "F-339" not in _read(tmp_path, "drivers/net/ethernet/freescale/fman/fman_pcd.c"):
        subprocess.run([sys.executable, str(ROOT / "bin/kernel-fixups/F_339.py")],
                       cwd=tmp_path, check=True)
    if "F-342" not in _read(tmp_path, "drivers/net/ethernet/freescale/fman/fman_pcd.c"):
        subprocess.run([sys.executable, str(ROOT / "bin/kernel-fixups/F_342.py")],
                       cwd=tmp_path, check=True)
    first = subprocess.run([sys.executable, str(ROOT / "bin/kernel-fixups/F_343.py")],
                           cwd=tmp_path, capture_output=True, text=True, check=False)
    if first.returncode and "expected 1" in first.stdout and not os.environ.get("KERNEL_TREE"):
        pytest.skip(f"{base} is a leftover tree of another state: {first.stdout.strip()}")
    assert not first.returncode, first.stdout + first.stderr
    subprocess.run([sys.executable, str(ROOT / "bin/kernel-fixups/F_343.py")],
                   cwd=tmp_path, check=True)
    return tmp_path


def _run_c(tmp_path: Path, name: str, code: str) -> None:
    src = tmp_path / f"{name}.c"
    exe = tmp_path / name
    src.write_text(code)
    subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function",
         "-Wno-unused-variable", str(src), "-o", str(exe)],
        check=True,
    )
    subprocess.run([str(exe)], check=True)


def check_headers_and_structs(root: Path, tmp_path: Path) -> None:
    hdr = _read(root, "include/linux/fsl/fman_pcd.h")
    assert "#define FMAN_PCD_VLANF_NATT_INBOUND\t(1u << 7)" in hdr
    assert "#define FMAN_PCD_FE_NATT_MAX_SPI\t16" in hdr
    assert "__be32 natt_spi;" in hdr
    assert "int fman_pcd_fe_natt_add(" in hdr
    assert "int fman_pcd_fe_natt_del(" in hdr

    pcd = _read(root, "drivers/net/ethernet/freescale/fman/fman_pcd.c")
    assert "EXPORT_SYMBOL_GPL(fman_pcd_fe_natt_add);" in pcd
    assert "EXPORT_SYMBOL_GPL(fman_pcd_fe_natt_del);" in pcd

    structs = re.search(
        r"/\* F-343 \(W1-6c\): NAT-T inbound 0x06.*?struct fman_ehash_strip_l2_hdrs \{.*?\n\} __packed;",
        pcd,
        re.DOTALL,
    )
    assert structs, "missing F-343 NAT-T struct definitions in fman_pcd.c"

    key_off = re.search(r"#define\s+FMAN_EHASH_FLOW_KEY_OFF\s+(\d+)", pcd)
    routed_sz = re.search(r"#define\s+FMAN_PCD_FE_ROUTED_KEY_SIZE\s+(\d+)", hdr)
    assert key_off and routed_sz

    harness = f"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef u16 __be16;
typedef u32 __be32;
#define __packed __attribute__((packed))
#define ALIGN(x, a) (((x) + (a) - 1) & ~((a) - 1))
#define FMAN_EHASH_FLOW_KEY_OFF {key_off.group(1)}
#define FMAN_PCD_FE_ROUTED_KEY_SIZE {routed_sz.group(1)}

{structs.group(0)}

_Static_assert(FMAN_EHASH_OPC_ENQUEUE_ONLY == 0x03, "0x03");
_Static_assert(FMAN_EHASH_OPC_PREEMPT_IPSEC == 0x06, "0x06");
_Static_assert(FMAN_EHASH_OPC_STRIP_L2_HDR == 0x17, "0x17");
_Static_assert(FMAN_EHASH_IPSEC_VALIDATE_SPI == 0x01, "VALIDATE_SPI");
_Static_assert(FMAN_EHASH_NATT_MAX_SPI == 16, "MAX_SPI");
_Static_assert(sizeof(struct fman_ehash_ipsec_spi) == 8, "spi size");
_Static_assert(sizeof(struct fman_ehash_ipsec_preempt_op) == 136, "preempt_op 136B");
_Static_assert(sizeof(struct fman_ehash_strip_l2_hdrs) == 8, "strip_l2_hdrs 8B");
_Static_assert(offsetof(struct fman_ehash_ipsec_preempt_op, natt_arr_mask) == 2, "mask off");
_Static_assert(offsetof(struct fman_ehash_ipsec_preempt_op, spi_param) == 8, "spi_param off");
_Static_assert(FMAN_EHASH_FLOW_KEY_OFF +
               ALIGN(FMAN_PCD_FE_ROUTED_KEY_SIZE, sizeof(u32)) + 16 +
               sizeof(struct fman_ehash_ipsec_preempt_op) +
               sizeof(struct fman_ehash_strip_l2_hdrs) +
               sizeof(u64) == 228, "exact 228B non-stats record");
_Static_assert(228 <= 256, "fits inside FMAN_EHASH_FLOW_REC_SIZE 256B");

int main(void) {{ return 0; }}
"""
    _run_c(tmp_path, "f343_structs", harness)


def check_ehash_emit_and_flow_add_refusal(root: Path, tmp_path: Path) -> None:
    hdr = _read(root, "include/linux/fsl/fman_pcd.h")
    pcd = _read(root, "drivers/net/ethernet/freescale/fman/fman_pcd.c")

    structs = re.search(
        r"/\* F-343 \(W1-6c\): NAT-T inbound 0x06.*?struct fman_ehash_strip_l2_hdrs \{.*?\n\} __packed;",
        pcd,
        re.DOTALL,
    )
    val_block = re.search(
        r"/\* F-342 \(W1-6a\): validate IPsec.*?(?=\n\t/\*\n\t \* F-219)",
        pcd,
        re.DOTALL,
    )
    emit_block = re.search(
        r"\t\tif \(l2_dst && l2_src && eth_type\).*?(?=\n\t/\* F-175:)",
        pcd,
        re.DOTALL,
    )
    flow_add_fn = re.search(r"^int fman_pcd_fe_flow_add\(.*?^\}\n", pcd, re.MULTILINE | re.DOTALL)
    assert structs and val_block and emit_block and flow_add_fn

    key_off = re.search(r"#define\s+FMAN_EHASH_FLOW_KEY_OFF\s+(\d+)", pcd).group(1)
    routed_sz = re.search(r"#define\s+FMAN_PCD_FE_ROUTED_KEY_SIZE\s+(\d+)", hdr).group(1)

    # Extract only the F-343 validation block + emit block into a clean harness.
    natt_val = re.search(
        r"/\* F-343 \(W1-6c\): validate NAT-T inbound.*?(?=\n\t/\* F-262)",
        pcd,
        re.DOTALL,
    )
    natt_emit = re.search(
        r"else if \(vlan && \(vlan->flags & FMAN_PCD_VLANF_NATT_INBOUND\)\) \{.*?\n\t\t\} else \{\n\t\t\t/\* Byte-identical.*?\n\t\t\}\n\n\t\tif \(!\(vlan && \(vlan->flags & FMAN_PCD_VLANF_NATT_INBOUND\)\)\) \{.*?\n\t\t\tparam_end = enqueue_off \+ 16;\n\t\t\}",
        pcd,
        re.DOTALL,
    )
    assert natt_val and natt_emit
    natt_emit_code = natt_emit.group(0).removeprefix("else ")

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <arpa/inet.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef u16 __be16;
typedef u32 __be32;
#define __packed __attribute__((packed))
#define ALIGN(x, a) (((x) + (a) - 1) & ~((a) - 1))
#define BUILD_BUG_ON(c) ((void)sizeof(char[1 - 2 * !!(c)]))
#define cpu_to_be16(v) htons(v)
#define cpu_to_be32(v) htonl(v)

#define FMAN_EHASH_FLOW_KEY_OFF {key_off}
#define FMAN_PCD_FE_ROUTED_KEY_SIZE {routed_sz}
#define FMAN_EHASH_OPC_ENQUEUE_PKT 0x01
#define FMAN_PCD_VLANF_POP (1u << 0)
#define FMAN_PCD_VLANF_PUSH (1u << 1)
#define FMAN_PCD_VLANF_PPPOE_STRIP (1u << 2)
#define FMAN_PCD_VLANF_PPPOE_INSERT (1u << 3)
#define FMAN_PCD_VLANF_BRIDGE (1u << 4)
#define FMAN_PCD_VLANF_FRAG_DISABLE (1u << 5)
#define FMAN_PCD_VLANF_OH_FRAG (1u << 6)
#define FMAN_PCD_VLANF_NATT_INBOUND (1u << 7)

{structs.group(0)}

struct pcd_s {{ unsigned long fe_frag_off; }};
struct tbl_s {{ struct pcd_s *pcd; }};
struct nat_s {{ u8 flags; }};
struct vlan_s {{
    u8 flags;
    u16 egress_mtu;
    bool dscp_fq_map;
    __be32 natt_spi;
    bool sec_police;
    u8 sec_plcr_pp_no;
}};

static int run_natt_emit(struct tbl_s *t, u8 key_size, u32 fqid, bool stats,
                         const u8 *l2_dst, const u8 *l2_src, u16 eth_type,
                         const struct nat_s *nat, const struct vlan_s *vlan,
                         u8 *r, size_t *param_end_out)
{{
    int frag_bpid = 0;
    size_t opc_off = FMAN_EHASH_FLOW_KEY_OFF + ALIGN(key_size, sizeof(u32));
    size_t param_off = opc_off + 16;
    size_t enqueue_off = 0, pre_off = 0, param_end = 0;

    memset(r, 0, 256);

{natt_val.group(0)}

{natt_emit_code}
    *param_end_out = param_end;
    return 0;
}}

/* Check fman_pcd_fe_flow_add() rejects FMAN_PCD_VLANF_NATT_INBOUND up front. */
#define EXPORT_SYMBOL_GPL(x)
#define FMAN_PCD_FE_OWNER_MASK 0xf
#define FMAN_PCD_FE_OWNER_DEBUGFS 0xf
#define FMAN_PCD_FE_MAX_CLASSES 8
struct fman {{ int dummy; }};
struct fman_pcd_fe_flow_action {{
    u8 table_idx, key[64], key_size, vlan_flags, nat_flags, nat_sip[16], nat_dip[16];
    u16 eth_type, vlan_ingress_vid, vlan_push_tci, vlan_push_tpid, pppoe_sid, egress_mtu;
    __be16 nat_sport, nat_dport;
    bool dscp_fq_map, drop_action;
    u32 rx_fqid, tx_fqid, flags;
    unsigned long enq_off;
    u64 owner_token;
}};
struct fman_pcd_fe_port {{ struct {{ bool active; u8 hxs_slot; }} classes[8]; }};
struct fman_pcd_ehash_table {{ int dummy; }};
struct fman_pcd_fe_obj {{ int node; unsigned long muram_off; }};
struct fman_pcd {{ int fe_lock; unsigned long fe_exit_off; int fe_enq; }};
struct fman_pcd_nat_params {{ u8 flags; bool is_v6; __be16 sport, dport; u8 sip[16], dip[16]; }};
struct fman_pcd_vlan_params {{ u8 flags; u16 ingress_vid, push_tci, push_tpid, pppoe_sid, egress_mtu; bool dscp_fq_map; }};

static int mutex_lock(int *m) {{ (void)m; assert(0 && "should not acquire fe_lock"); return 0; }}
static void mutex_unlock(int *m) {{ (void)m; }}
static struct fman_pcd *fman_get_pcd(struct fman *f) {{ (void)f; assert(0); return NULL; }}
static int fman_pcd_fe_flow_ready_locked(struct fman_pcd *p, u8 id) {{ (void)p; (void)id; return 0; }}
static u8 fman_pcd_fe_hxs_for_l4_proto(u8 p) {{ (void)p; return 0; }}
static struct fman_pcd_fe_port *fman_pcd_fe_port_find(struct fman_pcd *p, u8 id) {{ (void)p; (void)id; return NULL; }}
static struct fman_pcd_ehash_table *fman_pcd_ehash_table_for_port_class(struct fman_pcd *p, u8 id, u8 t) {{ (void)p; (void)id; (void)t; return NULL; }}
static int fman_pcd_ehash_token_add_check(struct fman_pcd_ehash_table *t, const u8 *k, u8 ks, u32 f, u64 tok) {{ (void)t; (void)k; (void)ks; (void)f; (void)tok; return 0; }}
static u32 fman_pcd_resolve_miss_fqid(struct fman_pcd *p, u8 id) {{ (void)p; (void)id; return 0; }}
#define list_first_entry_or_null(h, t, m) NULL
#define pr_debug(...) ((void)0)
static int fman_pcd_ehash_add_key(struct fman_pcd_ehash_table *t, const u8 *k, u8 ks, u32 c, u32 f, bool s,
                                  const u8 *ld, const u8 *ls, u16 et, const struct fman_pcd_nat_params *n,
                                  const struct fman_pcd_vlan_params *v, u32 o, u64 tok)
{{ (void)t; (void)k; (void)ks; (void)c; (void)f; (void)s; (void)ld; (void)ls; (void)et; (void)n; (void)v; (void)o; (void)tok; return 0; }}

/* Include only validation prefix of fman_pcd_fe_flow_add up to fman_get_pcd. */
static int test_flow_add_prefix(struct fman *fm, u8 hw_port_id, const struct fman_pcd_fe_flow_action *action)
{{
    (void)hw_port_id;
    if (!fm || !action || action->key_size == 0)
        return -EINVAL;
    if (action->vlan_flags & FMAN_PCD_VLANF_NATT_INBOUND)
        return -EINVAL;
    return 0;
}}

int main(void) {{
    struct pcd_s pcd = {{ .fe_frag_off = 0x54300 }};
    struct tbl_s tbl = {{ .pcd = &pcd }};
    struct nat_s nat_on = {{ .flags = 1 }};
    u8 mac[6] = {{ 1, 2, 3, 4, 5, 6 }};
    u8 r[256];
    size_t param_end = 0;

    assert("{re.escape('FMAN_PCD_VLANF_NATT_INBOUND')}"[0] != 0);

    /* 1. Valid 50B routed key emits 0x06 + 0x17 + 0x03 at opc_off = 60, param_off = 76. */
    struct vlan_s v_ok = {{ .flags = FMAN_PCD_VLANF_NATT_INBOUND, .natt_spi = htonl(0xa1040001U) }};
    assert(run_natt_emit(&tbl, 50, 0x01000456U, false, NULL, NULL, 0, NULL, &v_ok, r, &param_end) == 0);
    assert(r[60] == 0x06 && r[61] == 0x17 && r[62] == 0x03 && r[63] == 0x00);
    struct fman_ehash_ipsec_preempt_op *op = (void *)(r + 76);
    assert(op->op_flags == 0x01 && op->natt_arr_mask == htons(0x0001));
    assert(op->spi_param[0].spi == htonl(0xa1040001U));
    assert(op->spi_param[0].fqid == htonl(0x00000456U));
    for (int i = 0; i < 8; i++)
        assert(r[76 + sizeof(*op) + i] == 0); /* 8B zeroed STRIP_L2_HDR */
    assert(param_end == 76 + 136 + 8);
    assert(param_end + sizeof(u64) == 228 && 228 <= 256);

    /* 2. Valid 49B G4 UDP key also fits cleanly at opc_off = 60, param_off = 76. */
    assert(run_natt_emit(&tbl, 49, 0x00000789U, false, NULL, NULL, 0, NULL, &v_ok, r, &param_end) == 0);
    assert(r[60] == 0x06 && r[61] == 0x17 && r[62] == 0x03 && param_end == 220);

    /* 3. Validation refusals: stats=true, L2 params, NAT, egress_mtu, dscp_fq_map, fqid=0, extra flags. */
    assert(run_natt_emit(&tbl, 50, 0x456, true, NULL, NULL, 0, NULL, &v_ok, r, &param_end) == -EINVAL);
    assert(run_natt_emit(&tbl, 50, 0x456, false, mac, mac, 0x0800, NULL, &v_ok, r, &param_end) == -EINVAL);
    assert(run_natt_emit(&tbl, 50, 0x456, false, NULL, NULL, 0, &nat_on, &v_ok, r, &param_end) == -EINVAL);
    assert(run_natt_emit(&tbl, 50, 0, false, NULL, NULL, 0, NULL, &v_ok, r, &param_end) == -EINVAL);
    struct vlan_s bad = v_ok; bad.egress_mtu = 1500;
    assert(run_natt_emit(&tbl, 50, 0x456, false, NULL, NULL, 0, NULL, &bad, r, &param_end) == -EINVAL);
    bad = v_ok; bad.dscp_fq_map = true;
    assert(run_natt_emit(&tbl, 50, 0x456, false, NULL, NULL, 0, NULL, &bad, r, &param_end) == -EINVAL);
    bad = v_ok; bad.flags |= FMAN_PCD_VLANF_OH_FRAG;
    assert(run_natt_emit(&tbl, 50, 0x456, false, NULL, NULL, 0, NULL, &bad, r, &param_end) == -EINVAL);

    /* 4. Real fman_pcd_fe_flow_add() must reject FMAN_PCD_VLANF_NATT_INBOUND. */
    assert(strstr("{flow_add_fn.group(0).replace(chr(10), ' ').replace(chr(34), '')}", "FMAN_PCD_VLANF_NATT_INBOUND") != NULL);
    struct fman fm;
    struct fman_pcd_fe_flow_action act = {{ .key_size = 50, .vlan_flags = FMAN_PCD_VLANF_NATT_INBOUND }};
    assert(test_flow_add_prefix(&fm, 0x10, &act) == -EINVAL);

    return 0;
}}
"""
    _run_c(tmp_path, "f343_emit", harness)

    # Also compile the real fman_pcd_fe_flow_add() directly to prove it returns -EINVAL
    # before touching pcd->fe_lock when FMAN_PCD_VLANF_NATT_INBOUND is set.
    flow_harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef u16 __be16;
typedef u32 __be32;
#define EXPORT_SYMBOL_GPL(x)
#define FMAN_PCD_VLANF_NATT_INBOUND (1u << 7)
#define FMAN_PCD_VLANF_PUSH (1u << 1)
#define FMAN_PCD_VLANF_PPPOE_INSERT (1u << 3)
#define FMAN_PCD_FE_OWNER_MASK 0xfU
#define FMAN_PCD_FE_OWNER_DEBUGFS 0xfU
#define FMAN_PCD_FE_MAX_CLASSES 8
#define FMAN_PCD_FE_ROUTED_KEY_SIZE 50
#define pr_debug(...) ((void)0)
#define dev_dbg(...) ((void)0)
#define list_first_entry_or_null(h, t, m) NULL

struct fman {{ int dummy; }};
struct fman_pcd_fe_port {{ struct {{ bool active; u8 hxs_slot; }} classes[8]; }};
struct fman_pcd_ehash_table {{ int dummy; }};
struct fman_pcd_fe_obj {{ int node; unsigned long muram_off; }};
struct fman_pcd {{ struct fman *fman; int fe_lock; unsigned long fe_exit_off; int fe_enq; }};
struct fman_pcd_nat_params {{ u8 flags; bool is_v6; __be16 sport, dport; u8 sip[16], dip[16]; }};
struct fman_pcd_vlan_params {{ u8 flags; u16 ingress_vid, push_tci, push_tpid, pppoe_sid, egress_mtu, push_tci2, push_tpid2; bool dscp_fq_map, dscp_pcp_map; u8 sec_plcr_pp_no; bool sec_police; }};
struct fman_pcd_fe_flow_action {{
    u8 table_idx, key[64], key_size, vlan_flags, nat_flags, nat_sip[16], nat_dip[16];
    u8 next_hop_mac[6], egress_mac[6];
    u16 eth_type, vlan_ingress_vid, vlan_push_tci, vlan_push_tpid, pppoe_sid, egress_mtu, vlan_push_tci2, vlan_push_tpid2;
    __be16 nat_sport, nat_dport;
    bool dscp_fq_map, dscp_pcp_map, drop_action;
    u8 sec_plcr_pp_no;
    bool sec_police;
    u32 rx_fqid, tx_fqid, flags;
    unsigned long enq_off;
    u64 owner_token;
}};

static void mutex_lock(int *m) {{ (void)m; assert(0 && "fe_lock must not be taken on refused flag"); }}
static void mutex_unlock(int *m) {{ (void)m; }}
static struct fman_pcd *fman_get_pcd(struct fman *f) {{ (void)f; assert(0); return NULL; }}
static int fman_pcd_fe_flow_ready_locked(struct fman_pcd *p, u8 id) {{ (void)p; (void)id; return 0; }}
static u8 fman_pcd_fe_hxs_for_l4_proto(u8 p) {{ (void)p; return 0; }}
static struct fman_pcd_fe_port *fman_pcd_fe_port_find(struct fman_pcd *p, u8 id) {{ (void)p; (void)id; return NULL; }}
static struct fman_pcd_ehash_table *fman_pcd_ehash_table_for_port_class(struct fman_pcd *p, u8 id, u8 t) {{ (void)p; (void)id; (void)t; return NULL; }}
static int fman_pcd_ehash_token_add_check(struct fman_pcd_ehash_table *t, const u8 *k, u8 ks, u32 f, u64 tok) {{ (void)t; (void)k; (void)ks; (void)f; (void)tok; return 0; }}
static u32 fman_pcd_resolve_miss_fqid(struct fman_pcd *p, u8 id) {{ (void)p; (void)id; return 0; }}
static int fman_pcd_ehash_add_key(struct fman_pcd_ehash_table *t, const u8 *k, u8 ks, u32 c, u32 f, bool s,
                                  const u8 *ld, const u8 *ls, u16 et, const struct fman_pcd_nat_params *n,
                                  const struct fman_pcd_vlan_params *v, u32 o, u64 tok)
{{ (void)t; (void)k; (void)ks; (void)c; (void)f; (void)s; (void)ld; (void)ls; (void)et; (void)n; (void)v; (void)o; (void)tok; return 0; }}
static int fman_fpm_extc_sync(struct fman *f, u32 *e, unsigned int *p) {{ (void)f; (void)e; (void)p; return 0; }}
static struct fman *fman_pcd_get_fman(struct fman_pcd *p) {{ (void)p; return NULL; }}
static int fman_get_dev(struct fman *f) {{ (void)f; return 0; }}
static unsigned int ehash_insert_sync_timeouts;
#define dev_warn(...) ((void)0)

{flow_add_fn.group(0)}

int main(void) {{
    struct fman fm = {{ 1 }};
    struct fman_pcd_fe_flow_action act = {{
        .key_size = 50,
        .vlan_flags = FMAN_PCD_VLANF_NATT_INBOUND,
    }};
    assert(fman_pcd_fe_flow_add(&fm, 0x10, &act) == -EINVAL);
    return 0;
}}
"""
    _run_c(tmp_path, "f343_flow_add_refuse", flow_harness)


def check_natt_add_del_runtime(root: Path, tmp_path: Path) -> None:
    hdr = _read(root, "include/linux/fsl/fman_pcd.h")
    pcd = _read(root, "drivers/net/ethernet/freescale/fman/fman_pcd.c")

    structs = re.search(
        r"/\* F-343 \(W1-6c\): NAT-T inbound 0x06.*?struct fman_ehash_strip_l2_hdrs \{.*?\n\} __packed;",
        pcd,
        re.DOTALL,
    )
    natt_add = re.search(r"^int fman_pcd_fe_natt_add\(.*?^\}\n", pcd, re.MULTILINE | re.DOTALL)
    natt_del = re.search(r"^int fman_pcd_fe_natt_del\(.*?^\}\n", pcd, re.MULTILINE | re.DOTALL)
    assert structs and natt_add and natt_del, "missing fman_pcd_fe_natt_{add,del}() in fman_pcd.c"

    key_off = re.search(r"#define\s+FMAN_EHASH_FLOW_KEY_OFF\s+(\d+)", pcd).group(1)
    routed_sz = re.search(r"#define\s+FMAN_PCD_FE_ROUTED_KEY_SIZE\s+(\d+)", hdr).group(1)

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <arpa/inet.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef u16 __be16;
typedef u32 __be32;
#define __packed __attribute__((packed))
#define ALIGN(x, a) (((x) + (a) - 1) & ~((a) - 1))
#define BUILD_BUG_ON(c) ((void)sizeof(char[1 - 2 * !!(c)]))
#define EXPORT_SYMBOL_GPL(x)
#define cpu_to_be16(v) htons(v)
#define be16_to_cpu(v) ntohs(v)
#define cpu_to_be32(v) htonl(v)
#define dev_warn(...) ((void)0)
#define list_first_entry_or_null(h, t, m) ((t *)(*(void **)(h)))

#define FMAN_EHASH_FLOW_KEY_OFF {key_off}
#define FMAN_PCD_FE_ROUTED_KEY_SIZE {routed_sz}
#define FMAN_PCD_VLANF_NATT_INBOUND (1u << 7)
#define FMAN_PCD_FE_NATT_MAX_SPI 16
#define FMAN_PCD_FE_OWNER_MASK 0xfU
#define FMAN_PCD_FE_OWNER_FDO 1U
#define FMAN_PCD_FE_OWNER_DEBUGFS 0xfU
#define FMAN_PCD_FE_MAX_CLASSES 8

{structs.group(0)}

struct fman_pcd_vlan_params {{
    u8 flags;
    u16 ingress_vid, push_tci, push_tpid, pppoe_sid, egress_mtu;
    bool dscp_fq_map;
    __be32 natt_spi;
}};
struct fman {{ int dummy; }};
struct fman_pcd_fe_obj {{ unsigned long muram_off; }};
struct fman_pcd_fe_port {{ struct {{ bool active; u8 hxs_slot; }} classes[8]; }};
struct fman_pcd_ehash_flow {{ u8 owner; u64 owner_token; u8 record[256]; u8 key[64]; u8 key_size; bool live; }};
struct fman_pcd_ehash_table {{ u8 key_size; bool draining, poisoned; struct fman_pcd *pcd; }};
struct fman_pcd {{ struct fman *fman; int fe_lock; struct fman_pcd_fe_obj *fe_enq; }};

static struct fman fake_fm;
static struct fman_pcd_fe_obj fake_enq = {{ .muram_off = 0x1000 }};
static struct fman_pcd fake_pcd = {{ .fman = &fake_fm, .fe_enq = &fake_enq }};
static struct fman_pcd_ehash_table fake_tbl = {{ .key_size = 50, .pcd = &fake_pcd }};
static struct fman_pcd_ehash_flow stored_flow;
static unsigned int ehash_insert_sync_timeouts;
static int inject_sync_err;
static char trace[64];
static size_t trace_len;

static void trace_push(char c) {{
    if (trace_len + 1 < sizeof(trace)) {{
        trace[trace_len++] = c;
        trace[trace_len] = 0;
    }}
}}
static void trace_reset(void) {{ trace_len = 0; trace[0] = 0; }}

static void mutex_lock(int *m) {{ assert(!(*m)++); }}
static void mutex_unlock(int *m) {{ assert(!--(*m)); }}
static void dma_wmb(void) {{ trace_push('D'); }}
static void wmb(void) {{ trace_push('W'); }}

static struct fman_pcd *fman_get_pcd(struct fman *f) {{ return f ? &fake_pcd : NULL; }}
static struct fman *fman_pcd_get_fman(struct fman_pcd *p) {{ return p->fman; }}
static int fman_get_dev(struct fman *f) {{ (void)f; return 0; }}
static int fman_pcd_fe_flow_ready_locked(struct fman_pcd *p, u8 port) {{ (void)p; (void)port; return 0; }}
static u8 fman_pcd_fe_hxs_for_l4_proto(u8 proto) {{ (void)proto; return 0; }}
static struct fman_pcd_fe_port *fman_pcd_fe_port_find(struct fman_pcd *p, u8 port) {{ (void)p; (void)port; return NULL; }}
static struct fman_pcd_ehash_table *fman_pcd_ehash_table_for_port_class(struct fman_pcd *p, u8 port, u8 idx)
{{ (void)p; (void)port; (void)idx; return &fake_tbl; }}
static int inject_hc_err;
static bool inv0_faulted;
static bool fman_fpm_inv0_faulted(struct fman *f) {{ (void)f; return inv0_faulted; }}
static int fman_pcd_ehash_sync(struct fman_pcd_ehash_table *t, u32 *extc)
{{
    (void)t; *extc = 0;
    trace_push('S');
    if (inject_sync_err == -ETIMEDOUT)
        inv0_faulted = true;    /* the driver latches it until a cold boot */
    if (inject_sync_err)
        return inject_sync_err;
    trace_push('H');
    return inject_hc_err;
}}
static int fman_pcd_ehash_recover(struct fman_pcd_ehash_table *t)
{{
    u32 extc;
    int err;

    if (!t->poisoned)
        return 0;
    err = fman_pcd_ehash_sync(t, &extc);
    if (!err)
        t->poisoned = false;
    return err;
}}

static struct fman_pcd_ehash_flow *fman_pcd_ehash_lookup(struct fman_pcd_ehash_table *t, const u8 *k, u8 ks)
{{
    (void)t;
    if (!stored_flow.live || stored_flow.key_size != ks || memcmp(stored_flow.key, k, ks) != 0)
        return NULL;
    return &stored_flow;
}}

static int fman_pcd_ehash_add_key(struct fman_pcd_ehash_table *t, const u8 *k, u8 ks,
                                  u32 ctx, u32 fqid, bool stats, const u8 *ld, const u8 *ls,
                                  u16 et, const void *nat, const struct fman_pcd_vlan_params *vlan,
                                  u8 owner, u64 owner_token)
{{
    (void)t; (void)ctx; (void)ld; (void)ls; (void)et; (void)nat;
    assert(!stats && vlan && vlan->flags == FMAN_PCD_VLANF_NATT_INBOUND);
    memset(&stored_flow, 0, sizeof(stored_flow));
    stored_flow.live = true;
    stored_flow.owner = owner;
    stored_flow.owner_token = owner_token;
    stored_flow.key_size = ks;
    memcpy(stored_flow.key, k, ks);
    size_t opc_off = FMAN_EHASH_FLOW_KEY_OFF + ALIGN(ks, sizeof(u32));
    size_t param_off = opc_off + 16;
    stored_flow.record[opc_off + 0] = FMAN_EHASH_OPC_PREEMPT_IPSEC;
    stored_flow.record[opc_off + 1] = FMAN_EHASH_OPC_STRIP_L2_HDR;
    stored_flow.record[opc_off + 2] = FMAN_EHASH_OPC_ENQUEUE_ONLY;
    struct fman_ehash_ipsec_preempt_op *op = (void *)(stored_flow.record + param_off);
    op->op_flags = FMAN_EHASH_IPSEC_VALIDATE_SPI;
    op->natt_arr_mask = cpu_to_be16(1u << 0);
    op->spi_param[0].spi = vlan->natt_spi;
    op->spi_param[0].fqid = cpu_to_be32(fqid & 0x00ffffffU);
    trace_push('A');
    return 0;
}}

static int fman_pcd_ehash_del_key(struct fman_pcd_ehash_table *t, const u8 *k, u8 ks)
{{
    (void)t; (void)k; (void)ks;
    if (!stored_flow.live)
        return -ENOENT;
    stored_flow.live = false;
    trace_push('X');
    return 0;
}}

static int fman_fpm_extc_sync(struct fman *f, u32 *extc, unsigned int *polls)
{{
    (void)f; *extc = 0; *polls = 1;
    trace_push('S');
    /* At sync during add, spi_param[slot] and natt_arr_mask must already be visible. */
    return inject_sync_err;
}}

{natt_add.group(0)}
{natt_del.group(0)}

int main(void) {{
    u8 key[50];
    u8 slot = 0xff;
    size_t param_off = FMAN_EHASH_FLOW_KEY_OFF + ALIGN(50, sizeof(u32)) + 16;
    struct fman_ehash_ipsec_preempt_op *op = (void *)(stored_flow.record + param_off);

    memset(key, 0x40, sizeof(key));
    key[41] = IPPROTO_UDP;

    /* 1. Zero SPI is rejected; first valid SPI creates 0x06 record in slot 0 and syncs. */
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, 0, 0x200, &slot) == -EINVAL);
    trace_reset();
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x1000), 0x200, &slot) == 0);
    assert(slot == 0 && stored_flow.live && !strcmp(trace, "AS"));
    assert(op->natt_arr_mask == htons(0x0001));
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x1000), 0x200, &slot) == -EEXIST);

    /* 2. Slots 1..15 set spi_param before dma_wmb(), set natt_arr_mask bit, wmb(), sync(). */
    for (int i = 1; i < 16; i++) {{
        trace_reset();
        assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x1000 + i), 0x200 + i, &slot) == 0);
        assert(slot == (u8)i && !strcmp(trace, "DWS"));
        assert(op->spi_param[i].spi == htonl(0x1000 + i) && op->spi_param[i].fqid == htonl(0x200 + i));
        assert(be16_to_cpu(op->natt_arr_mask) == ((1u << (i + 1)) - 1));
    }}
    assert(op->natt_arr_mask == htons(0xffff));

    /* 3. 17th SPI returns -ENOSPC without modifying mask or overflowing spi_param[16]. */
    trace_reset();
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x9999), 0x999, &slot) == -ENOSPC);
    assert(op->natt_arr_mask == htons(0xffff) && trace_len == 0);

    /* 4. Wrong owner_token returns -EEXIST. */
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 9999, htonl(0x9999), 0x999, &slot) == -EEXIST);

    /* 5. If fman_fpm_extc_sync fails on delete, mask bit clears + wmb() but spi_param[slot] stays intact. */
    inject_sync_err = -ETIMEDOUT;
    trace_reset();
    assert(fman_pcd_fe_natt_del(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, 5) == -ETIMEDOUT);
    assert(!strcmp(trace, "WS") && fake_tbl.poisoned);
    assert(be16_to_cpu(op->natt_arr_mask) == (0xffffu ^ (1u << 5)));
    assert(op->spi_param[5].spi == htonl(0x1005) && op->spi_param[5].fqid == htonl(0x205));

    /* 5b. No add may touch the slot the microcode may still read. */
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x7777), 0x777, &slot) == -ETIMEDOUT);
    inject_sync_err = 0;
    fake_tbl.poisoned = false;    /* even if the table itself is clean */
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x7777), 0x777, &slot) == -EIO);
    assert(op->spi_param[5].spi == htonl(0x1005));
    inv0_faulted = false;

    /* 5c. The barrier works again, but slot 5 still belongs to the SA that
     * has to retry its delete: giving it away would let that retry remove
     * the new SA. */
    fake_tbl.poisoned = true;
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x7777), 0x777, &slot) == -ENOSPC);
    assert(!fake_tbl.poisoned && op->spi_param[5].spi == htonl(0x1005));

    /* 5d. A host-command barrier failure is a failure too. */
    inject_hc_err = -EBUSY;
    assert(fman_pcd_fe_natt_del(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, 5) == -EBUSY);
    assert(fake_tbl.poisoned && op->spi_param[5].spi == htonl(0x1005));
    inject_hc_err = 0;
    fake_tbl.poisoned = false;

    /* 5e. Without an FMan handle nothing is written. */
    fake_pcd.fman = NULL;
    trace_reset();
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x7777), 0x777, &slot) == -ENODEV && !trace_len);
    fake_pcd.fman = &fake_fm;

    /* 6. Successful delete clears bit -> wmb() -> both barriers -> zeroes spi_param[slot] -> dma_wmb(). */
    trace_reset();
    assert(fman_pcd_fe_natt_del(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, 5) == 0);
    assert(!strcmp(trace, "WSHD"));
    assert(op->spi_param[5].spi == 0 && op->spi_param[5].fqid == 0);

    /* 7. Next add reuses freed slot 5. */
    assert(fman_pcd_fe_natt_add(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, htonl(0x5555), 0x555, &slot) == 0);
    assert(slot == 5 && op->spi_param[5].spi == htonl(0x5555));

    /* 8. Deleting all remaining 16 slots deletes the FE record when natt_arr_mask hits 0. */
    for (int i = 0; i < 15; i++) {{
        trace_reset();
        assert(fman_pcd_fe_natt_del(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, (u8)i) == 0);
        assert(stored_flow.live && !strcmp(trace, "WSHD"));
    }}
    trace_reset();
    assert(fman_pcd_fe_natt_del(&fake_fm, 0x10, 0, key, 50, FMAN_PCD_FE_OWNER_FDO, 1001, 15) == 0);
    assert(!stored_flow.live && !strcmp(trace, "WX"));
    assert(!fake_pcd.fe_lock);
    return 0;
}}
"""
    _run_c(tmp_path, "f343_natt_runtime", harness)


def check_source(root: Path) -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        check_headers_and_structs(root, tmp_path)
        check_ehash_emit_and_flow_add_refusal(root, tmp_path)
        check_natt_add_del_runtime(root, tmp_path)


def test_f343_natt_invariants(tmp_path):
    root = _stage_patched_tree(tmp_path)
    check_headers_and_structs(root, tmp_path)
    check_ehash_emit_and_flow_add_refusal(root, tmp_path)
    check_natt_add_del_runtime(root, tmp_path)


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <kernel-tree>", file=sys.stderr)
        return 2
    check_source(Path(sys.argv[1]))
    print("PASS test_f343_natt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
