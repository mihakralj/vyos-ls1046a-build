#!/usr/bin/env python3
"""Host gate for F-342 (W1-6a IPsec FRAG_DISABLE + O/H 0x05 HXS 12 post-SEC frag).

Runs against the staged kernel tree right after F_342.py in ci-setup-kernel.sh.
Verifies:
  1. FMAN_PCD_VLANF_FRAG_DISABLE (1u << 5) and FMAN_PCD_VLANF_OH_FRAG (1u << 6)
     plus fman_pcd_fe_oh_start_with_class() are declared in fman_pcd.h.
  2. fman_pcd_ehash_add_key() compiles and emits the exact microcode 210.10.1
     ENQUEUE_PKT bytes (compiled C unit test of the extracted validation + seal
     logic against the real patched kernel source).
  3. O/H HWP init_hwp(), stop_port_hwp() error propagation, O/H port lookup
     widening, fman_pcd_fe_class_detach_port_locked() in oh_detach, and
     disabled-time class attach in fman_pcd_fe_oh_start_with_class() are intact.
"""

from pathlib import Path
import re
import subprocess
import sys
import tempfile


def read(root: Path, rel: str) -> str:
    p = root / rel
    if not p.is_file():
        raise AssertionError(f"missing file: {p}")
    return p.read_text()


def check_source(root: Path) -> None:
    hdr = read(root, "include/linux/fsl/fman_pcd.h")
    assert "#define FMAN_PCD_VLANF_FRAG_DISABLE\t(1u << 5)" in hdr
    assert "#define FMAN_PCD_VLANF_OH_FRAG\t\t(1u << 6)" in hdr
    assert "fman_pcd_fe_oh_start_with_class(" in hdr

    port = read(root, "drivers/net/ethernet/freescale/fman/fman_port.c")
    assert port.count("port->port_type != FMAN_PORT_TYPE_OH") >= 2
    assert port.count("err = stop_port_hwp(port);\n\tif (err) {\n\t\tstart_port_hwp(port);\n\t\treturn err;\n\t}") >= 2
    assert "if (port->hwp_regs)\n\t\tinit_hwp(port);" in port

    kg = read(root, "drivers/net/ethernet/freescale/fman/fman_pcd_kg.c")
    assert "if (hw_port_id < 0x02 || hw_port_id >= 0x28)\t/* F-342: allow O/H ports */" in kg

    pcd = read(root, "drivers/net/ethernet/freescale/fman/fman_pcd.c")
    assert "w2 |= (0x08U << 24);\t/* F-342: NXP FRAG_DISABLE (1<<3) */" in pcd
    assert "else if (vlan && (vlan->flags & FMAN_PCD_VLANF_OH_FRAG))" in pcd
    assert "err = fman_pcd_fe_class_detach_port_locked(pcd, hw_port_id);\t/* F-342 */" in pcd
    assert "EXPORT_SYMBOL_GPL(fman_pcd_fe_oh_start_with_class);" in pcd
    assert pcd.count("fman_port_lookup_oh(") >= 5

    # Ensure OH_FRAG validation rejects 0xffff, <576, L2 rewrite, NAT, dscp_fq_map, extra flags.
    m = re.search(
        r"/\* F-342 \(W1-6a\): validate IPsec.*?(?=\n\t/\* F-343 \(W1-6c\): validate|\n\t/\*\n\t \* F-219)",
        pcd,
        re.S,
    )
    assert m, "missing F-342 validation block in fman_pcd_ehash_add_key()"
    m_frag = re.search(
        r"/\* F-262 / F-342:.*?(?=\n\t/\*\n\t \* F-219)",
        pcd,
        re.S,
    )
    assert m_frag, "missing F-262 / F-342 block in fman_pcd_ehash_add_key()"
    val_block = m.group(0)
    if "/* F-262 / F-342:" not in val_block:
        val_block = val_block + "\n" + m_frag.group(0)
    assert "vlan->egress_mtu < 576" in val_block
    assert "vlan->egress_mtu == 0xffff" in val_block

    # Ensure seal block sets FRAG_DISABLE on pre_off and bare ENQUEUE_PKT on OH_FRAG.
    ms = re.search(
        r"if \(pre_off\) \{.*?(?=\n\t+/\* F-328:)",
        pcd,
        re.S,
    )
    assert ms, "missing F-342 seal block in fman_pcd_ehash_add_key()"
    seal_block = ms.group(0)

    # Compile and execute the exact validation + seal blocks from fman_pcd.c.
    harness = f"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <arpa/inet.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint16_t __be16;
typedef uint32_t __be32;

#define EINVAL 22
#define EOPNOTSUPP 95
#define FMAN_PCD_VLANF_POP (1u << 0)
#define FMAN_PCD_VLANF_PUSH (1u << 1)
#define FMAN_PCD_VLANF_PPPOE_STRIP (1u << 2)
#define FMAN_PCD_VLANF_PPPOE_INSERT (1u << 3)
#define FMAN_PCD_VLANF_BRIDGE (1u << 4)
#define FMAN_PCD_VLANF_FRAG_DISABLE (1u << 5)
#define FMAN_PCD_VLANF_OH_FRAG (1u << 6)

static inline __be16 cpu_to_be16(u16 v) {{ return htons(v); }}
static inline __be32 cpu_to_be32(u32 v) {{ return htonl(v); }}

struct pcd_s {{ unsigned long fe_frag_off; }};
struct tbl_s {{ struct pcd_s *pcd; }};
struct nat_s {{ u8 flags; }};
struct vlan_s {{ u8 flags; u16 egress_mtu; bool dscp_fq_map; bool sec_police; u8 sec_plcr_pp_no; }};

static int fman_pcd_frag_pool_bpid(struct pcd_s *p) {{ (void)p; return 6; }}

static int run_emit(struct tbl_s *t, const u8 *l2_dst, const u8 *l2_src, u16 eth_type,
                    const struct nat_s *nat, const struct vlan_s *vlan,
                    u8 *r, size_t pre_off, size_t enqueue_off)
{{
    int frag_bpid = 0;
    memset(r, 0, 192);
    *(__be16 *)(r + enqueue_off + 0) = cpu_to_be16(0xffff);

{val_block}

    if (vlan && vlan->dscp_fq_map) {{
        if (!(l2_dst && l2_src && eth_type) || !t->pcd->fe_frag_off)
            return -EOPNOTSUPP;
    }}

{seal_block}
    return 0;
}}

int main(void) {{
    struct pcd_s pcd = {{ .fe_frag_off = 0x54300 }};
    struct tbl_s tbl = {{ .pcd = &pcd }};
    u8 mac[6] = {{ 1, 2, 3, 4, 5, 6 }};
    u8 r[192];
    struct nat_s nat_on = {{ .flags = 1 }};

    /* 1. LAN->SEC with FRAG_DISABLE (untagged and VLAN POP) */
    struct vlan_s v_fd = {{ .flags = FMAN_PCD_VLANF_FRAG_DISABLE | FMAN_PCD_VLANF_POP, .egress_mtu = 1438 }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, &v_fd, r, 76, 132) == 0);
    assert(r[76] == 56 && r[77] == 0x03);
    assert(ntohs(*(__be16 *)(r + 132)) == 1438);
    assert(r[135] == 6);
    assert(ntohl(*(__be32 *)(r + 144)) == ((0x08U << 24) | 0x54300U));

    /* 2. Plain routed F-262 (no FRAG_DISABLE -> word2[31:24] == 0) */
    struct vlan_s v_plain = {{ .flags = 0, .egress_mtu = 1492 }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, &v_plain, r, 76, 132) == 0);
    assert(ntohl(*(__be32 *)(r + 144)) == 0x54300U);

    /* 3. O/H 0x05 outbound ESP bare ENQUEUE_PKT with OH_FRAG (no 05, no FRAG_DISABLE) */
    struct vlan_s v_oh = {{ .flags = FMAN_PCD_VLANF_OH_FRAG, .egress_mtu = 1500 }};
    assert(run_emit(&tbl, NULL, NULL, 0, NULL, &v_oh, r, 0, 76) == 0);
    assert(ntohs(*(__be16 *)(r + 76)) == 1500);
    assert(r[79] == 6);
    assert(ntohl(*(__be32 *)(r + 88)) == 0x54300U);

    /* 4. Reject invalid combinations */
    struct vlan_s bad_mtu_hi = {{ .flags = FMAN_PCD_VLANF_OH_FRAG, .egress_mtu = 0xffff }};
    assert(run_emit(&tbl, NULL, NULL, 0, NULL, &bad_mtu_hi, r, 0, 76) == -EINVAL);

    struct vlan_s bad_mtu_lo = {{ .flags = FMAN_PCD_VLANF_OH_FRAG, .egress_mtu = 500 }};
    assert(run_emit(&tbl, NULL, NULL, 0, NULL, &bad_mtu_lo, r, 0, 76) == -EINVAL);

    struct vlan_s bad_oh_l2 = {{ .flags = FMAN_PCD_VLANF_OH_FRAG, .egress_mtu = 1500 }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, &bad_oh_l2, r, 76, 132) == -EINVAL);

    struct vlan_s bad_oh_nat = {{ .flags = FMAN_PCD_VLANF_OH_FRAG, .egress_mtu = 1500 }};
    assert(run_emit(&tbl, NULL, NULL, 0, &nat_on, &bad_oh_nat, r, 0, 76) == -EINVAL);

    struct vlan_s bad_fd_dscp = {{ .flags = FMAN_PCD_VLANF_FRAG_DISABLE, .egress_mtu = 1438, .dscp_fq_map = true }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, &bad_fd_dscp, r, 76, 132) == -EINVAL);

    struct vlan_s bad_fd_nomtu = {{ .flags = FMAN_PCD_VLANF_FRAG_DISABLE, .egress_mtu = 0 }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, &bad_fd_nomtu, r, 0, 132) == -EINVAL);

    struct vlan_s bad_plain_ffff = {{ .flags = 0, .egress_mtu = 0xffff }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, &bad_plain_ffff, r, 76, 132) == -EINVAL);

    puts("PASS test_f342_ipsec_frag");
    return 0;
}}
"""
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "t.c"
        exe = Path(td) / "t"
        src.write_text(harness)
        subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", str(src), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)

    check_port_hwp_recovery(port)
    check_oh_start_with_class(pcd)


def check_port_hwp_recovery(port_src: str) -> None:
    disarm = re.search(r"^int fman_port_sp_disarm\(.*?^\}\n", port_src, re.M | re.S)
    attach = re.search(r"^#define FMAN_PORT_SSA_SW_PRS_EN.*?^int fman_port_sp_attach\(.*?^\}\n",
                       port_src, re.M | re.S)
    assert disarm and attach, "missing fman_port_sp_{disarm,attach}() in fman_port.c"

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint32_t u32;
#define __iomem
#define EXPORT_SYMBOL_GPL(x)
#define HWP_HXS_COUNT 16
#define dev_err(...) ((void)0)
#define dev_info(...) ((void)0)
enum fman_port_type {{ FMAN_PORT_TYPE_TX, FMAN_PORT_TYPE_RX, FMAN_PORT_TYPE_OH }};
struct fman_port_hwp_regs {{
    struct {{ u32 ssa; u32 lcv; }} pmda[HWP_HXS_COUNT];
}};
struct fman_port {{
    enum fman_port_type port_type;
    void *dev;
    struct fman_port_hwp_regs *hwp_regs;
}};

static int inject_stop_err;
static int stop_calls, start_calls;
static int stop_port_hwp(struct fman_port *p) {{ (void)p; stop_calls++; return inject_stop_err; }}
static void start_port_hwp(struct fman_port *p) {{ (void)p; start_calls++; }}
static u32 ioread32be(const void *p) {{ return *(const u32 *)p; }}
static void iowrite32be(u32 v, void *p) {{ *(u32 *)p = v; }}

{disarm.group(0)}
{attach.group(0)}

int main(void) {{
    struct fman_port_hwp_regs hwp;
    struct fman_port oh = {{ .port_type = FMAN_PORT_TYPE_OH, .hwp_regs = &hwp }};
    u32 saved_ssa = 0xdeadbeefU;

    memset(&hwp, 0, sizeof(hwp));
    hwp.pmda[12].ssa = 0x80000000U;

    /* 1. stop_port_hwp() returning -ETIMEDOUT must call start_port_hwp() and leave PMDA untouched. */
    inject_stop_err = -ETIMEDOUT;
    stop_calls = start_calls = 0;
    assert(fman_port_sp_attach(&oh, 12, 0x100, &saved_ssa) == -ETIMEDOUT);
    assert(stop_calls == 1 && start_calls == 1);
    assert(hwp.pmda[12].ssa == 0x80000000U && saved_ssa == 0xdeadbeefU);

    stop_calls = start_calls = 0;
    assert(fman_port_sp_disarm(&oh, 12, 0x12345678U) == -ETIMEDOUT);
    assert(stop_calls == 1 && start_calls == 1);
    assert(hwp.pmda[12].ssa == 0x80000000U);

    /* 2. Normal attach & disarm on FMAN_PORT_TYPE_OH succeed and bracket with stop/start. */
    inject_stop_err = 0;
    stop_calls = start_calls = 0;
    assert(fman_port_sp_attach(&oh, 12, 0x100, &saved_ssa) == 0);
    assert(stop_calls == 1 && start_calls == 1);
    assert(saved_ssa == 0x80000000U);
    assert(hwp.pmda[12].ssa == (0x80000000U | FMAN_PORT_SSA_SW_PRS_EN | 0x100));

    stop_calls = start_calls = 0;
    assert(fman_port_sp_disarm(&oh, 12, saved_ssa) == 0);
    assert(stop_calls == 1 && start_calls == 1);
    assert(hwp.pmda[12].ssa == 0x80000000U);

    /* 3. Unsupported port type fails before touching HWP. */
    oh.port_type = FMAN_PORT_TYPE_TX;
    stop_calls = start_calls = 0;
    assert(fman_port_sp_attach(&oh, 12, 0x100, &saved_ssa) == -EINVAL);
    assert(fman_port_sp_disarm(&oh, 12, saved_ssa) == -EINVAL);
    assert(stop_calls == 0 && start_calls == 0);

    puts("PASS test_f342_port_hwp_recovery");
    return 0;
}}
"""
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "p.c"
        exe = Path(td) / "p"
        src.write_text(harness)
        subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function",
                        str(src), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


def check_oh_start_with_class(pcd_src: str) -> None:
    begin, end = "/* F-339-START-BEGIN */", "/* F-339-START-END */"
    assert pcd_src.count(begin) == pcd_src.count(end) == 1, "missing F-339-START section"
    start_sec = pcd_src.split(begin)[1].split(end)[0]

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef uint8_t u8;
typedef uint32_t u32;
#define __iomem
#define EXPORT_SYMBOL_GPL(x)
#define ERR_PTR(e) ((void *)(long)(e))
#define IS_ERR(p) ((unsigned long)(p) >= (unsigned long)-4095)
#define PTR_ERR(p) ((int)(long)(p))

struct fman {{ int dummy; }};
struct fman_port {{ int dummy; }};
struct muram_info {{ int dummy; }};
struct fman_pcd_fe_class_cfg {{ int dummy; }};

static struct fman fm;
static struct fman_port oh_port;
static struct muram_info mur;
static u32 page_buf[16];
static int prepare_calls, attach_calls, detach_calls, class_attach_calls, enable_on_calls, enable_off_calls;
static int inject_prepare_err, inject_attach_err, inject_adv_err, inject_class_err, inject_enable_err;
static u8 inject_class_idx;

static struct fman_port *fman_port_oh_prepare(struct fman *f, u8 id, u32 q)
{{ (void)f; (void)id; (void)q; prepare_calls++; return inject_prepare_err ? ERR_PTR(inject_prepare_err) : &oh_port; }}
static int fman_pcd_fe_oh_attach(struct fman *f, u8 id, u32 q)
{{ (void)f; (void)id; (void)q; attach_calls++; return inject_attach_err; }}
static int fman_pcd_fe_oh_detach(struct fman *f, u8 id)
{{ (void)f; (void)id; detach_calls++; return 0; }}
static u32 fman_port_get_qman_channel_id(struct fman_port *p) {{ (void)p; return 0x80b; }}
static struct muram_info *fman_get_muram(struct fman *f) {{ (void)f; return &mur; }}
static unsigned long fman_muram_offset_to_vbase(struct muram_info *m, unsigned long off)
{{ (void)m; (void)off; return (unsigned long)page_buf; }}
static u32 fman_port_get_params_page(struct fman_port *p) {{ (void)p; return 0x5b500; }}
static int fman_port_oh_adv_offload(struct fman_port *p, void __iomem *pg)
{{ (void)p; (void)pg; return inject_adv_err; }}
static int fman_pcd_fe_class_attach(struct fman *f, u8 id, const struct fman_pcd_fe_class_cfg *c, u8 *out)
{{ (void)f; (void)id; (void)c; class_attach_calls++; *out = inject_class_idx; return inject_class_err; }}
static int fman_port_oh_enable(struct fman_port *p, bool on)
{{ (void)p; if (on) {{ enable_on_calls++; return inject_enable_err; }} enable_off_calls++; return 0; }}
static struct fman_port *fman_port_lookup_oh(struct fman *f, u8 id) {{ (void)f; (void)id; return &oh_port; }}
static u32 fman_port_oh_discards(struct fman_port *p) {{ (void)p; return 0; }}

{start_sec}

static void reset_counters(void) {{
    prepare_calls = attach_calls = detach_calls = class_attach_calls = enable_on_calls = enable_off_calls = 0;
    inject_prepare_err = inject_attach_err = inject_adv_err = inject_class_err = inject_enable_err = 0;
    inject_class_idx = 3;
}}

int main(void) {{
    struct fman_pcd_fe_class_cfg cfg = {{ 1 }};
    u32 ch = 0;
    u8 cls_idx = 0x55;

    /* 1. cls_cfg != NULL && cls_idx_out == NULL -> -EINVAL before prepare/attach. */
    reset_counters();
    assert(fman_pcd_fe_oh_start_with_class(&fm, 5, 0x777, &cfg, NULL, &ch) == -EINVAL);
    assert(prepare_calls == 0 && attach_calls == 0 && class_attach_calls == 0);

    /* 2. Error on fman_port_oh_prepare() clears *cls_idx_out to 0. */
    reset_counters();
    inject_prepare_err = -ENODEV;
    cls_idx = 0x55;
    assert(fman_pcd_fe_oh_start_with_class(&fm, 5, 0x777, &cfg, &cls_idx, &ch) == -ENODEV);
    assert(prepare_calls == 1 && attach_calls == 0 && cls_idx == 0);

    /* 3. Error on fman_pcd_fe_oh_attach() keeps *cls_idx_out == 0. */
    reset_counters();
    inject_attach_err = -EAGAIN;
    cls_idx = 0x55;
    assert(fman_pcd_fe_oh_start_with_class(&fm, 5, 0x777, &cfg, &cls_idx, &ch) == -EAGAIN);
    assert(prepare_calls == 1 && attach_calls == 1 && cls_idx == 0);

    /* 4. Error on fman_pcd_fe_class_attach() (even if it wrote *out) resets *cls_idx_out = 0. */
    reset_counters();
    inject_class_idx = 9;
    inject_class_err = -ENOSPC;
    cls_idx = 0x55;
    assert(fman_pcd_fe_oh_start_with_class(&fm, 5, 0x777, &cfg, &cls_idx, &ch) == -ENOSPC);
    assert(class_attach_calls == 1 && enable_on_calls == 0 && enable_off_calls == 1 && detach_calls == 1);
    assert(cls_idx == 0);

    /* 5. Error on fman_port_oh_enable(true) after class attach resets *cls_idx_out = 0. */
    reset_counters();
    inject_class_idx = 4;
    inject_enable_err = -EIO;
    cls_idx = 0x55;
    assert(fman_pcd_fe_oh_start_with_class(&fm, 5, 0x777, &cfg, &cls_idx, &ch) == -EIO);
    assert(class_attach_calls == 1 && enable_on_calls == 1 && enable_off_calls == 1 && detach_calls == 1);
    assert(cls_idx == 0);

    /* 6. Success path populates *cls_idx_out and *channel. */
    reset_counters();
    inject_class_idx = 2;
    cls_idx = 0;
    ch = 0;
    assert(fman_pcd_fe_oh_start_with_class(&fm, 5, 0x777, &cfg, &cls_idx, &ch) == 0);
    assert(cls_idx == 2 && ch == 0x80b && enable_on_calls == 1 && detach_calls == 0);

    puts("PASS test_f342_oh_start_with_class");
    return 0;
}}
"""
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "s.c"
        exe = Path(td) / "s"
        src.write_text(harness)
        subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function",
                        str(src), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <kernel-tree>", file=sys.stderr)
        return 2
    check_source(Path(sys.argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
