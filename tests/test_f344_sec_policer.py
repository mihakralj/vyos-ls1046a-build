"""Host gate for F-344 (W1-6f SEC packet-mode policer & 0x05 PREEMPT_POLICE_PKT).

Supports both:
  - CLI gate against an already-staged tree: ``python3 tests/test_f344_sec_policer.py <kernel-tree>``
  - Standalone pytest: stages FMan files into tmp_path (applying F_339/F_342/F_343/F_344
    as needed; a fully assembled tree that already carries F-344 is staged as-is)
    without mutating any repository tree, then checks structural invariants and
    compiles/runs C unit tests extracted from patched ``fman_pcd.h``, ``fman_pcd_plcr.c``,
    and ``fman_pcd.c``.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from _c_coverage import run_harness, source_fragment

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None
ROOT = Path(__file__).resolve().parents[1]
FMAN_FILES = (
    "include/linux/fsl/fman_pcd.h",
    "include/soc/fsl/qman.h",
    "drivers/net/ethernet/freescale/fman/fman.c",
    "drivers/net/ethernet/freescale/fman/fman_pcd.c",
    "drivers/net/ethernet/freescale/fman/fman_pcd_plcr.c",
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
        hdr = cand / "include/linux/fsl/fman_pcd.h"
        kg = cand / "drivers/net/ethernet/freescale/fman/fman_pcd_kg.c"
        if not (pcd.is_file() and hdr.is_file() and kg.is_file()):
            continue
        pcd_text, hdr_text, kg_text = pcd.read_text(), hdr.read_text(), kg.read_text()
        if "F-342" in pcd_text and "F-342 (W1-6a)" not in hdr_text:
            continue
        if ("F-343" in pcd_text and
                "FMAN_PCD_VLANF_NATT_INBOUND" not in hdr_text):
            continue
        if "F-323-KG-END" not in kg_text and "F-343" not in pcd_text:
            continue
        return cand
    if pytest is not None:
        pytest.skip("no kernel source tree available; set KERNEL_TREE")
    raise RuntimeError("no kernel source tree available; set KERNEL_TREE")


def _stage_patched_tree(tmp_path: Path) -> Path:
    base = _base_tree()
    pcd = _read(base, "drivers/net/ethernet/freescale/fman/fman_pcd.c")
    plcr_source = (base / "drivers/net/ethernet/freescale/fman/"
                   "fman_pcd_plcr.c").read_text()
    if "F-344" in pcd and "uncertain;" not in plcr_source:
        reason = "staged kernel predates the current F-344 PLCR fixup; set KERNEL_TREE to a current CI-staged tree"
        if pytest is not None:
            pytest.skip(reason)
        raise RuntimeError(reason)
    for rel in FMAN_FILES:
        src = base / rel
        if src.is_file():
            dst = tmp_path / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    hdr = base / "include/linux/fsl/fman_pcd.h"
    if hdr.is_file() and "F-344" in hdr.read_text():
        # A fully assembled tree already carries F-344 plus later fixups
        # (F-350, F-352) that rewrite F-344's anchors, so F-344 cannot be
        # replayed on it. Check the assembled sources as CI built them.
        return tmp_path
    # Reapply the canonical PLCR source so this harness covers its current
    # teardown logic even when the staged tree predates the latest fixup edits.
    staged_plcr = tmp_path / "drivers/net/ethernet/freescale/fman/fman_pcd_plcr.c"
    staged_plcr.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        ROOT / "kernel/common/files/drivers/net/ethernet/freescale/fman/fman_pcd_plcr.c",
        staged_plcr,
    )
    for marker, script in (
        ("F-339", "F_339.py"),
        ("F-342", "F_342.py"),
        ("F-343", "F_343.py"),
    ):
        if marker not in _read(tmp_path, "drivers/net/ethernet/freescale/fman/fman_pcd.c"):
            subprocess.run([sys.executable, str(ROOT / "bin/kernel-fixups" / script)],
                           cwd=tmp_path, check=True)
    subprocess.run([sys.executable, str(ROOT / "bin/kernel-fixups/F_344.py")],
                   cwd=tmp_path, check=True)
    subprocess.run([sys.executable, str(ROOT / "bin/kernel-fixups/F_344.py")],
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


def test_staged_tree_includes_fman_release_caller(tmp_path, monkeypatch):
    base = tmp_path / "base"
    fman_dir = base / "drivers/net/ethernet/freescale/fman"
    fman_dir.mkdir(parents=True)
    (fman_dir / "fman.c").write_text("fman_pcd_release();\n")
    (fman_dir / "fman_pcd.c").write_text("F-339 F-342 F-343\n")
    (fman_dir / "fman_pcd_plcr.c").write_text("")
    monkeypatch.setitem(globals(), "_base_tree", lambda: base)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)

    tree = _stage_patched_tree(tmp_path / "staged")
    assert (tree / "drivers/net/ethernet/freescale/fman/fman.c").is_file()


def test_staged_tree_keeps_assembled_sources(tmp_path, monkeypatch):
    base = tmp_path / "base"
    fman_dir = base / "drivers/net/ethernet/freescale/fman"
    fman_dir.mkdir(parents=True)
    hdr = base / "include/linux/fsl/fman_pcd.h"
    hdr.parent.mkdir(parents=True)
    hdr.write_text("F-344 F-350\n")
    (fman_dir / "fman_pcd.c").write_text("F-339 F-342 F-343 F-344 F-352\n")
    (fman_dir / "fman_pcd_plcr.c").write_text("uncertain; F-352\n")
    monkeypatch.setitem(globals(), "_base_tree", lambda: base)

    def no_replay(*args, **kwargs):
        raise AssertionError(f"fixup replayed on assembled tree: {args}")

    monkeypatch.setattr(subprocess, "run", no_replay)

    tree = _stage_patched_tree(tmp_path / "staged")
    staged_plcr = tree / "drivers/net/ethernet/freescale/fman/fman_pcd_plcr.c"
    assert staged_plcr.read_text() == "uncertain; F-352\n"
    assert _read(tree, "include/linux/fsl/fman_pcd.h") == "F-344 F-350\n"


def _extract_c_function(source: str, signature: str, path: Path) -> str:
    start = source.index(signature)
    brace = source.index("{", start)
    depth = 0
    for pos in range(brace, len(source)):
        if source[pos] == "{":
            depth += 1
        elif source[pos] == "}":
            depth -= 1
            if depth == 0:
                return source_fragment(path, source, start, pos + 1)
    raise AssertionError(f"unterminated function: {signature}")


def test_plcr_destroy_all_retains_uncertain_profiles(tmp_path):
    path = ROOT / "kernel/common/files/drivers/net/ethernet/freescale/fman/fman_pcd_plcr.c"
    plcr = path.read_text()
    remove = _extract_c_function(plcr, "static int plcr_remove_profile_locked(", path)
    destroy_all = _extract_c_function(plcr, "void fman_pcd_plcr_destroy_all(", path)
    code = f"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdlib.h>
struct list_head {{ struct list_head *next, *prev; }};
struct mutex {{ int unused; }};
struct fman_pcd;
struct fman_pcd_plcr_profile {{
    struct list_head node;
    struct fman_pcd *pcd;
    unsigned char port_id, profile_id;
    bool pmr_mapped, uncertain;
}};
struct fman_pcd {{ struct mutex lock; struct list_head profiles; }};
static bool fail_invalidation;
static unsigned int cleared_windows;
static void INIT_LIST_HEAD(struct list_head *head)
{{ head->next = head; head->prev = head; }}
static void list_add_tail(struct list_head *node, struct list_head *head)
{{
    node->prev = head->prev;
    node->next = head;
    head->prev->next = node;
    head->prev = node;
}}
static void list_del(struct list_head *node)
{{
    node->next->prev = node->prev;
    node->prev->next = node->next;
}}
#define container_of(ptr, type, member) \\
    ((type *)((char *)(ptr) - offsetof(type, member)))
#define list_entry(ptr, type, member) container_of(ptr, type, member)
#define list_for_each_entry_safe(pos, next_pos, head, member) \\
    for (pos = list_entry((head)->next, __typeof__(*pos), member), \\
         next_pos = list_entry(pos->member.next, __typeof__(*pos), member); \\
         &pos->member != (head); \\
         pos = next_pos, \\
         next_pos = list_entry(next_pos->member.next, __typeof__(*next_pos), member))
#define mutex_lock(lock) ((void)(lock))
#define mutex_unlock(lock) ((void)(lock))
#define pr_err_ratelimited(...) ((void)0)
static struct mutex *fman_pcd_get_lock(struct fman_pcd *pcd)
{{ return &pcd->lock; }}
static struct list_head *fman_pcd_get_plcr_list(struct fman_pcd *pcd)
{{ return &pcd->profiles; }}
static void plcr_clear_port_window(struct fman_pcd *pcd, unsigned char port_id)
{{ (void)pcd; (void)port_id; cleared_windows++; }}
static int plcr_invalidate_profile(struct fman_pcd *pcd, unsigned char profile_id)
{{ (void)pcd; (void)profile_id; return fail_invalidation ? -5 : 0; }}
#define kfree(ptr) free(ptr)
{remove}
{destroy_all}
#line 1 "test_plcr_harness.c"
static unsigned int profile_count(struct list_head *head)
{{
    unsigned int count = 0;
    struct list_head *node;
    for (node = head->next; node != head; node = node->next)
        count++;
    return count;
}}
int main(void)
{{
    struct fman_pcd pcd = {{0}};
    struct fman_pcd_plcr_profile *first = calloc(1, sizeof(*first));
    struct fman_pcd_plcr_profile *second = calloc(1, sizeof(*second));
    assert(first && second);
    INIT_LIST_HEAD(&pcd.profiles);
    first->profile_id = 240; first->port_id = 16; first->pmr_mapped = true;
    second->profile_id = 241; second->port_id = 17; second->pmr_mapped = true;
    list_add_tail(&first->node, &pcd.profiles);
    list_add_tail(&second->node, &pcd.profiles);
    fail_invalidation = true;
    fman_pcd_plcr_destroy_all(&pcd);
    assert(profile_count(&pcd.profiles) == 2);
    assert(first->uncertain && second->uncertain);
    assert(!first->pmr_mapped && !second->pmr_mapped);
    assert(cleared_windows == 2);
    fail_invalidation = false;
    fman_pcd_plcr_destroy_all(&pcd);
    assert(profile_count(&pcd.profiles) == 0);
    assert(cleared_windows == 2);
    return 0;
}}
"""
    source = tmp_path / "test_plcr_destroy_all.c"
    source.write_text(code)
    run_harness(source, tmp_path / "test_plcr_destroy_all", path,
                extra_flags=("-Wno-unused-function", "-Wno-unused-variable"))


def check_headers_and_sources(root: Path) -> None:
    hdr = _read(root, "include/linux/fsl/fman_pcd.h")
    assert "#define FMAN_PCD_PLCR_SEC_PROFILE_ID\t254" in hdr
    assert "#define FMAN_PCD_PLCR_POST_FE_NIA\t0x26U" in hdr
    assert "bool pkt_mode;" in hdr
    assert "bool no_pmr;" in hdr
    assert "u8   sec_plcr_pp_no;" in hdr
    assert "bool sec_police;" in hdr

    plcr = _read(root, "drivers/net/ethernet/freescale/fman/fman_pcd_plcr.c")
    assert "#define FMAN_PLCR_PKT_DIV\t\t10000000000ULL" in plcr
    assert "#define FMAN_PLCR_MAX_PKT_RATE\t\t14880952ULL" in plcr
    assert "#define FMAN_PLCR_MAX_PKT_BURST\t\t2048U" in plcr
    assert "if (hw->pkt_mode)" in plcr
    assert "if (!hw->no_pmr)" in plcr

    pcd = _read(root, "drivers/net/ethernet/freescale/fman/fman_pcd.c")
    assert ".sec_plcr_pp_no = action->sec_plcr_pp_no," in pcd
    assert ".sec_police = action->sec_police," in pcd
    # Later fixups add conditions after sec_police.
    assert re.search(r"action->sec_police(?: \|\|\s+action->\w+)*\) \? &_vlan : NULL,", pcd)
    assert "op_mask |= 0x04;" in pcd
    assert "r[pre_off + 3] = vlan->sec_plcr_pp_no;" in pcd


def check_plcr_behavior(root: Path, tmp_path: Path) -> None:
    hdr = _read(root, "include/linux/fsl/fman_pcd.h")
    plcr = _read(root, "drivers/net/ethernet/freescale/fman/fman_pcd_plcr.c")

    m_hdr_plcr = re.search(
        r"#define FMAN_PCD_PLCR_SEC_PROFILE_ID.*?^struct fman_pcd_plcr_hw_profile \{.*?\};",
        hdr,
        re.MULTILINE | re.DOTALL,
    )
    assert m_hdr_plcr, "missing F-344 struct fman_pcd_plcr_hw_profile in fman_pcd.h"

    body_start = plcr.index("#define FMAN_PLCR_BLOCK_OFFSET")
    body = plcr[body_start:]
    # Stop before update_next_nia / read_nias or keep read_counters while dropping EXPORT_SYMBOL_GPL.
    body = re.sub(r"^EXPORT_SYMBOL_GPL\(.*?\);\n", "", body, flags=re.MULTILINE)
    body = re.sub(r"^static DEFINE_SPINLOCK\(plcr_hw_lock\);\n", "", body, flags=re.MULTILINE)

    c_code = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define __iomem
#define GFP_KERNEL 0
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define cpu_relax() ((void)0)
#define udelay(us) ((void)(us))
#define pr_err_ratelimited(...) ((void)0)
#define spin_lock_irqsave(l, f) ((void)(l), (f) = 0)
#define spin_unlock_irqrestore(l, f) ((void)(l), (void)(f))
#define DEFINE_SPINLOCK(name) int name = 0
static int plcr_hw_lock;

struct list_head {{ struct list_head *next, *prev; }};
static inline void INIT_LIST_HEAD(struct list_head *l) {{ l->next = l; l->prev = l; }}
static inline void list_add_tail(struct list_head *n, struct list_head *h) {{
    struct list_head *last = h->prev;
    n->next = h; n->prev = last; last->next = n; h->prev = n;
}}
static inline void list_del(struct list_head *e) {{
    e->prev->next = e->next; e->next->prev = e->prev;
}}
static inline int list_empty(const struct list_head *h) {{ return h->next == h; }}
#define list_for_each_entry(pos, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = container_of(pos->member.next, typeof(*pos), member))
#define list_for_each_entry_safe(pos, n, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member), \\
         n = container_of(pos->member.next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = n, n = container_of(n->member.next, typeof(*n), member))

struct mutex {{ int held; }};
static void mutex_lock(struct mutex *m) {{ assert(!m->held++); }}
static void mutex_unlock(struct mutex *m) {{ assert(!--m->held); }}
static void *kzalloc(size_t sz, int gfp) {{ (void)gfp; return calloc(1, sz); }}
static void kfree(const void *p) {{ free((void *)p); }}
static u64 div64_u64(u64 a, u64 b) {{ return a / b; }}
static u32 order_base_2(u32 v) {{
    u32 r = 0; while ((1u << r) < v) r++; return r;
}}

{m_hdr_plcr.group(0)}

struct fman {{ u8 *base_addr; }};
struct fman_pcd {{
    struct fman *fman;
    struct mutex lock;
    struct list_head plcr_list;
}};

static u8 sim_ccsr[0x000C1000u];
static u32 sim_profiles[256][16];
static u32 sim_pmr_writes[64];
static u32 sim_g_cnt[256], sim_y_cnt[256], sim_r_cnt[256];
static unsigned int sim_par_reads, sim_window_writes;
static bool sim_stall, sim_drop_commit;

static struct fman *fman_pcd_get_fman(struct fman_pcd *p) {{ return p->fman; }}
static struct mutex *fman_pcd_get_lock(struct fman_pcd *p) {{ return &p->lock; }}
static struct list_head *fman_pcd_get_plcr_list(struct fman_pcd *p) {{ return &p->plcr_list; }}

static u32 ioread32be(const void *addr) {{
    size_t off = (const u8 *)addr - sim_ccsr;
    assert(off + 4 <= sizeof(sim_ccsr));
    u32 val;
    memcpy(&val, addr, 4);
    if (off == 0x000C008Cu && (val & 0x80000000u))
        assert(++sim_par_reads <= 1000);
    return val;
}}

static void iowrite32be(u32 val, void *addr) {{
    size_t off = (u8 *)addr - sim_ccsr;
    assert(off + 4 <= sizeof(sim_ccsr));
    memcpy(addr, &val, 4);
    if (off >= 0x000C0204u && off < 0x000C0204u + 63 * 4) {{
        size_t idx = (off - 0x000C0204u) / 4;
        sim_pmr_writes[idx]++;
    }}
    if (off >= 0x000C0090u && off <= 0x000C00CCu)
        sim_window_writes++;
    if (off == 0x000C008Cu && (val & 0x80000000u)) {{
        sim_par_reads = 0;
        u8 pid = (u8)((val >> 16) & 0xff);
        u16 sel = (u16)(val & 0xffff);
        if (sim_stall)
            return;
        if (val & 0x40000000u) {{
            for (int w = 0; w < 16; w++)
                if (sel & (1u << (15 - w)))
                    memcpy(sim_ccsr + 0x000C0090u + w * 4, &sim_profiles[pid][w], 4);
            if (sel & 0x0010u) memcpy(sim_ccsr + 0x000C00BCu, &sim_g_cnt[pid], 4);
            if (sel & 0x0008u) memcpy(sim_ccsr + 0x000C00C0u, &sim_y_cnt[pid], 4);
            if (sel & 0x0004u) memcpy(sim_ccsr + 0x000C00C4u, &sim_r_cnt[pid], 4);
        }} else if (!sim_drop_commit) {{
            for (int w = 0; w < 16; w++) {{
                if (sel & (1u << (15 - w)))
                    memcpy(&sim_profiles[pid][w], sim_ccsr + 0x000C0090u + w * 4, 4);
            }}
        }}
        u32 cleared = val & ~0x80000000u;
        memcpy(addr, &cleared, 4);
    }}
}}

{body}

int main(void) {{
    struct fman fm = {{ .base_addr = sim_ccsr }};
    struct fman_pcd pcd = {{ .fman = &fm }};
    INIT_LIST_HEAD(&pcd.plcr_list);

    assert(FMAN_PCD_PLCR_SEC_PROFILE_ID == 254);
    assert(FMAN_PCD_PLCR_POST_FE_NIA == 0x26U);

    /* 1. F-329 byte-mode port-windowed policer on port 0x10 slot 0x10. */
    struct fman_pcd_plcr_hw_profile f329 = {{
        .trtcm = false, .color_aware = false, .drop_yellow = true,
        .pkt_mode = false, .no_pmr = false, .next_nia = 0x00480200u,
        .cir_bps = 100000000ULL, .cbs_bytes = 65536U,
        .pir_bps = 100000000ULL, .pbs_bytes = 65536U,
    }};
    assert(fman_pcd_plcr_install(&pcd, 0x10, 0x10, &f329) == 0);
    assert(sim_pmr_writes[0x10 - 1] == 1);
    u32 pmr10 = ioread32be(sim_ccsr + 0x000C0204u + (0x10 - 1) * 4);
    assert(pmr10 == (FMAN_PLCR_PMR_V | 0x10u));
    assert((sim_profiles[0x10][0] & FMAN_PLCR_PEMODE_FLS_L2) == FMAN_PLCR_PEMODE_FLS_L2);
    assert(!(sim_profiles[0x10][0] & FMAN_PLCR_PEMODE_PKT));

    /* 2. F-344 pkt_mode + no_pmr SEC profile on slot 254 with port_id = 0. */
    struct fman_pcd_plcr_hw_profile sec = {{
        .trtcm = true, .color_aware = false, .drop_yellow = false,
        .pkt_mode = true, .no_pmr = true, .next_nia = FMAN_PCD_PLCR_POST_FE_NIA,
        .cir_bps = 740000ULL, .cbs_bytes = 32U,
        .pir_bps = 1060000ULL, .pbs_bytes = 64U,
    }};
    assert(fman_pcd_plcr_install(&pcd, 0, FMAN_PCD_PLCR_SEC_PROFILE_ID, &sec) == 0);
    assert(sim_pmr_writes[0x10 - 1] == 1); /* F-329 PMR untouched! */
    for (int i = 0; i < 63; i++)
        if (i != 0x10 - 1) assert(sim_pmr_writes[i] == 0);

    u32 *prof = sim_profiles[254];
    assert(prof[0] & FMAN_PLCR_PEMODE_PI);
    assert(prof[0] & FMAN_PLCR_PEMODE_PKT);
    assert(!(prof[0] & FMAN_PLCR_PEMODE_FLS_L2)); /* FLS_L2 MUST be clear in pkt_mode */
    assert(prof[1] == (FMAN_PLCR_NIA_VALID | 0x26U)); /* PEGNIA = 0x80000026 */
    assert(prof[2] == (FMAN_PLCR_NIA_VALID | 0x26U)); /* PEYNIA = 0x80000026 */
    assert(prof[3] == FMAN_PLCR_NIA_DISCARD);          /* PERNIA = 0x805000C1 */
    assert(prof[5] == 32U && prof[7] == 64U);          /* unscaled cbs/pbs */

    /* Verify FMAN_PLCR_PKT_DIV (1e10) math vs byte mode (8e10): at equal shift, ratio is 8x. */
    u32 c_pkt, cbs_p, p_pkt, pbs_p, fpp_p;
    plcr_calc_rates(1000000ULL, 1000000ULL, 32U, 64U, true, &c_pkt, &cbs_p, &p_pkt, &pbs_p, &fpp_p);
    u64 tmp = 1000000ULL * FMAN_PLCR_TSU_TENTH_NANO; /* 39_000_000 */
    assert(tmp / FMAN_PLCR_PKT_DIV == 0);
    /* Shift check: 39_000_000 << 8 = 9.984e9 < 1e10; << 9 = 1.9968e10 -> integer 1 */
    assert(fpp_p == plcr_calc_fpp(24) || (c_pkt != 0));
    u64 chk_int, chk_frac;
    plcr_get_inforate(1060000ULL, 8, true, &chk_int, &chk_frac);
    assert(chk_int == (1060000ULL * 39ULL * 256ULL) / 10000000000ULL);

    /* 3. Boundary rejection in pkt_mode + no_pmr. */
    struct fman_pcd_plcr_hw_profile bad = sec;
    bad.cir_bps = 0; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -EINVAL);
    bad = sec; bad.cbs_bytes = 0; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -EINVAL);
    bad = sec; bad.cir_bps = 14880953ULL; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -ERANGE);
    bad = sec; bad.pir_bps = 14880953ULL; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -ERANGE);
    bad = sec; bad.cbs_bytes = 2049U; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -ERANGE);
    bad = sec; bad.pbs_bytes = 2049U; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -ERANGE);
    bad = sec; bad.pir_bps = bad.cir_bps - 1; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -ERANGE);
    bad = sec; bad.pbs_bytes = 0; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -ERANGE);
    bad = sec; bad.no_pmr = false; assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == -EINVAL);

    /* Min/max exact bounds accepted. */
    bad = sec; bad.cir_bps = 1; bad.pir_bps = 14880952ULL; bad.cbs_bytes = 1; bad.pbs_bytes = 2048U;
    assert(fman_pcd_plcr_install(&pcd, 0, 254, &bad) == 0);

    /* Cross-mode / cross-port slot collision -> -EBUSY. */
    bad = f329;
    assert(fman_pcd_plcr_install(&pcd, 0x10, 254, &bad) == -EBUSY);
    bad = sec;
    assert(fman_pcd_plcr_install(&pcd, 0x10, 0x10, &bad) == -EBUSY);

    /* 4. Counter readback. */
    sim_g_cnt[254] = 1000; sim_y_cnt[254] = 50; sim_r_cnt[254] = 7;
    u32 g = 0, y = 0, r = 0;
    assert(fman_pcd_plcr_read_counters(&pcd, 0, 254, &g, &y, &r) == 0);
    assert(g == 1000 && y == 50 && r == 7);
    assert(fman_pcd_plcr_read_counters(&pcd, 0x10, 254, &g, &y, &r) == -ENOENT);

    /* A stuck command must not clobber a later caller's shared window. */
    sim_stall = true;
    unsigned int pmr_writes = sim_pmr_writes[0x11 - 1];
    assert(fman_pcd_plcr_install(&pcd, 0x11, 0x11, &f329) == -EUCLEAN);
    assert(sim_pmr_writes[0x11 - 1] == pmr_writes);
    unsigned int window_writes = sim_window_writes;
    sim_par_reads = 0;
    assert(fman_pcd_plcr_install(&pcd, 0x12, 0x12, &f329) == -EBUSY);
    assert(sim_window_writes == window_writes);
    g = 123;
    sim_par_reads = 0;
    assert(fman_pcd_plcr_read_counters(&pcd, 0, 254, &g, NULL, NULL) == -EBUSY);
    assert(g == 123);
    sim_stall = false;
    iowrite32be(0, sim_ccsr + 0x000C008Cu);
    assert(fman_pcd_plcr_install(&pcd, 0x12, 0x11, &f329) == -EBUSY);
    fman_pcd_plcr_destroy(&pcd, 0x11, 0x11);
    assert(fman_pcd_plcr_install(&pcd, 0x12, 0x11, &sec) == 0);

    /* GO completion alone is not proof of commit or invalidation. */
    sim_drop_commit = true;
    assert(fman_pcd_plcr_install(&pcd, 0x13, 0x13, &f329) == -EUCLEAN);
    assert(sim_pmr_writes[0x13 - 1] == 0);
    fman_pcd_plcr_destroy(&pcd, 0x12, 0x11);
    assert(sim_profiles[0x11][0] & FMAN_PLCR_PEMODE_PI);
    assert(fman_pcd_plcr_install(&pcd, 0x13, 0x11, &sec) == -EBUSY);
    sim_drop_commit = false;
    fman_pcd_plcr_destroy(&pcd, 0x12, 0x11);
    assert(!(sim_profiles[0x11][0] & FMAN_PLCR_PEMODE_PI));
    fman_pcd_plcr_destroy(&pcd, 0x13, 0x13);

#ifdef FMAN_PCD_PLCR_PUNT_PROFILE_BASE
    u8 slots[FMAN_PCD_PLCR_PUNT_PROFILE_COUNT], slot;
    struct fman_pcd_plcr_hw_profile punt = sec;
    punt.next_nia = 0x0048011FU;
    for (unsigned int i = 0; i < sizeof(slots); i++)
        assert(fman_pcd_plcr_alloc_punt(&pcd, 0x10 + i, &punt, &slots[i]) == 0);
    assert(fman_pcd_plcr_alloc_punt(&pcd, 0x20, &punt, &slot) == -ENOSPC && !slot);
    slot = slots[0];
    assert(fman_pcd_plcr_install(&pcd, 0x10, slot, &punt) == -EPERM);
    assert(fman_pcd_plcr_update_next_nia(&pcd, 0x10, slot, 0x0048011EU) == -EPERM);
    fman_pcd_plcr_destroy(&pcd, 0x10, slot);
    assert(sim_profiles[slot][0] & FMAN_PLCR_PEMODE_PI);
    assert(sim_profiles[slot][1] == (FMAN_PLCR_NIA_VALID | punt.next_nia));
    assert(fman_pcd_plcr_destroy_punt(&pcd, 0x10, slot) == 0);
    assert(fman_pcd_plcr_alloc_punt(&pcd, 0x20, &punt, &slots[0]) == 0);
    assert(slots[0] == slot && sim_pmr_writes[0x10 - 1] == 1);
#endif

    /* Failed invalidation keeps uncertain profiles owned and unavailable cross-port. */
    assert(fman_pcd_plcr_install(&pcd, 0x14, 0x14, &f329) == 0);
    sim_drop_commit = true;
    fman_pcd_plcr_destroy_all(&pcd);
    struct fman_pcd_plcr_profile *uncertain = plcr_find_slot_locked(&pcd, 0x14);
    assert(uncertain && uncertain->uncertain);
    assert(fman_pcd_plcr_install(&pcd, 0x15, 0x14, &f329) == -EBUSY);
    sim_drop_commit = false;

    /* 6. Destroy SEC no_pmr profile: leaves F-329 PMR untouched; destroy_all clears F-329 PMR. */
    fman_pcd_plcr_destroy(&pcd, 0, 254);
    assert(sim_pmr_writes[0x10 - 1] == 2);
    assert(!(sim_profiles[254][0] & FMAN_PLCR_PEMODE_PI));
    assert(fman_pcd_plcr_install(&pcd, 0, 254, &sec) == 0);
    fman_pcd_plcr_destroy_all(&pcd);
    assert(sim_pmr_writes[0x10 - 1] == 2);
    assert(ioread32be(sim_ccsr + 0x000C0204u + (0x10 - 1) * 4) == 0);
    assert(list_empty(&pcd.plcr_list));
    assert(!pcd.lock.held);

#ifdef FMAN_PCD_PLCR_PUNT_PROFILE_BASE
    /* A failed same-slot replacement must not leave the old PMR active. */
    struct fman_pcd_plcr_hw_profile replacement = f329;
    u32 *pmr16 = (u32 *)(sim_ccsr + 0x000C0204u + (0x16 - 1) * 4);
    assert(fman_pcd_plcr_install(&pcd, 0x16, 0x16, &f329) == 0);
    replacement.next_nia = 0x00480201u;
    sim_drop_commit = true;
    unsigned int pmr16_writes = sim_pmr_writes[0x16 - 1];
    assert(fman_pcd_plcr_install(&pcd, 0x16, 0x16, &replacement) == -EUCLEAN);
    sim_drop_commit = false;
    assert(*pmr16 == 0);
    assert(sim_pmr_writes[0x16 - 1] == pmr16_writes + 1);
    unsigned int profile_window_writes_before = sim_window_writes;
    unsigned int pmr_writes_before_retry = sim_pmr_writes[0x16 - 1];
    assert(fman_pcd_plcr_install(&pcd, 0x16, 0x16, &f329) == -EUCLEAN);
    assert(sim_window_writes == profile_window_writes_before);
    assert(sim_pmr_writes[0x16 - 1] == pmr_writes_before_retry);
    fman_pcd_plcr_destroy(&pcd, 0x16, 0x16);
    assert(*pmr16 == 0);

    /* Retiring an uncertain slot must preserve a different current PMR owner. */
    u32 *pmr17 = (u32 *)(sim_ccsr + 0x000C0204u + (0x17 - 1) * 4);
    assert(fman_pcd_plcr_install(&pcd, 0x17, 0x17, &f329) == 0);
    iowrite32be(FMAN_PLCR_PMR_V | 0x18u, pmr17);
    replacement = f329;
    replacement.next_nia = 0x00480201u;
    sim_drop_commit = true;
    assert(fman_pcd_plcr_install(&pcd, 0x17, 0x17, &replacement) == -EUCLEAN);
    sim_drop_commit = false;
    assert(*pmr17 == (FMAN_PLCR_PMR_V | 0x18u));
    fman_pcd_plcr_destroy(&pcd, 0x17, 0x17);
    assert(*pmr17 == (FMAN_PLCR_PMR_V | 0x18u));
    iowrite32be(0, pmr17);
    assert(list_empty(&pcd.plcr_list));
#endif
    return 0;
}}
"""
    _run_c(tmp_path, "test_f344_plcr", c_code)


def check_pcd_0x05_emit(root: Path, tmp_path: Path) -> None:
    pcd = _read(root, "drivers/net/ethernet/freescale/fman/fman_pcd.c")
    m_val = re.search(
        r"/\* F-342 \(W1-6a\): validate IPsec.*?(?=\n\t/\*\n\t \* F-219)",
        pcd,
        re.DOTALL,
    )
    assert m_val, "missing F-342..F-344 validation block in fman_pcd.c"
    m_seal = re.search(
        r"if \(pre_off\) \{.*?(?=\n\t+/\* F-328:)",
        pcd,
        re.DOTALL,
    )
    assert m_seal, "missing PREEMPTIVE_CHECKS seal block in fman_pcd.c"

    c_code = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <arpa/inet.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint16_t __be16;
typedef uint32_t __be32;

#define BUILD_BUG_ON(c) ((void)sizeof(char[1 - 2 * !!(c)]))
#define ALIGN(x, a) (((x) + ((a) - 1)) & ~((a) - 1))
#define FMAN_PCD_FE_ROUTED_KEY_SIZE 48
#define FMAN_EHASH_FLOW_KEY_OFF 16
#define FMAN_EHASH_FLOW_KEY_MAX 56
#define FMAN_EHASH_REC_PKT_COUNT_OFF 256
#define FMAN_PCD_NATPT_TMPL_MAX 40
#define FMAN_PCD_VLANF_POP (1u << 0)
#define FMAN_PCD_VLANF_PUSH (1u << 1)
#define FMAN_PCD_VLANF_PPPOE_STRIP (1u << 2)
#define FMAN_PCD_VLANF_PPPOE_INSERT (1u << 3)
#define FMAN_PCD_VLANF_BRIDGE (1u << 4)
#define FMAN_PCD_VLANF_FRAG_DISABLE (1u << 5)
#define FMAN_PCD_VLANF_OH_FRAG (1u << 6)
#define FMAN_PCD_VLANF_NATT_INBOUND (1u << 7)

static inline __be16 cpu_to_be16(u16 v) {{ return htons(v); }}
static inline __be32 cpu_to_be32(u32 v) {{ return htonl(v); }}

struct fman_ehash_ipsec_preempt_op {{ u8 raw[136]; }};
struct fman_ehash_strip_l2_hdrs {{ u8 raw[8]; }};
struct pcd_s {{ u32 fe_frag_off; }};
struct tbl_s {{ struct pcd_s *pcd; }};
struct nat_s {{ u8 flags; }};
struct vlan_s {{ u8 flags; u16 egress_mtu; bool dscp_fq_map; bool sec_police; u8 sec_plcr_pp_no;
    u8 natpt_dir; u8 tnl_type; u8 tnl_hdr_len;
    u16 push_tpid2; bool dscp_pcp_map; }};

/* NAT-PT and tunnel records (F-357, F-358) are not exercised here. */
static bool fman_pcd_natpt_check(const struct vlan_s *v, u16 e) {{ (void)v; (void)e; return true; }}
static const u8 key_size = 48;
static int fman_pcd_frag_pool_bpid(struct pcd_s *p) {{ (void)p; return 6; }}

static int run_emit(struct tbl_s *t, const u8 *l2_dst, const u8 *l2_src, u16 eth_type,
                    const void *stats, u32 fqid, const struct nat_s *nat,
                    const struct vlan_s *vlan, u8 *r, size_t pre_off, size_t enqueue_off)
{{
    int frag_bpid = 0;
    memset(r, 0, 192);
{m_val.group(0)}
    if (vlan && (vlan->flags & FMAN_PCD_VLANF_FRAG_DISABLE))
        frag_bpid = fman_pcd_frag_pool_bpid(t->pcd);
    else if (vlan && vlan->egress_mtu)
        frag_bpid = fman_pcd_frag_pool_bpid(t->pcd);
{m_seal.group(0)}
    return 0;
}}

int main(void) {{
    struct pcd_s pcd = {{ .fe_frag_off = 0x54300U }};
    struct tbl_s tbl = {{ .pcd = &pcd }};
    u8 mac[6] = {{ 1, 2, 3, 4, 5, 6 }};
    u8 r[192];

    /* 1. IPv4 outbound IPsec + sec_police=true -> OpMask |= 0x04 (0x07), r[pre+3] = 254. */
    struct vlan_s v_pol = {{
        .flags = FMAN_PCD_VLANF_FRAG_DISABLE,
        .egress_mtu = 1438,
        .sec_police = true,
        .sec_plcr_pp_no = 254,
    }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, 0x100, NULL, &v_pol, r, 76, 132) == 0);
    assert(r[76] == 56);
    assert(r[77] == 0x07); /* 0x01 | 0x02 (IPv4) | 0x04 (PREEMPT_POLICE_PKT) */
    assert(r[79] == 254);  /* sec_plcr_pp_no */
    assert(ntohl(*(__be32 *)(r + 144)) == ((0x08U << 24) | 0x54300U));

    /* 2. IPv6 inner outbound IPsec + sec_police=true -> OpMask = 0x05 (no IPv4 0x02), r[pre+3] = 254. */
    assert(run_emit(&tbl, mac, mac, 0x86dd, NULL, 0x100, NULL, &v_pol, r, 76, 132) == 0);
    assert(r[77] == 0x05);
    assert(r[79] == 254);

    /* 3. sec_police=false leaves OpMask = 0x03 and r[pre+3] = 0. */
    v_pol.sec_police = false;
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, 0x100, NULL, &v_pol, r, 76, 132) == 0);
    assert(r[77] == 0x03);
    assert(r[79] == 0);

    /* 4. Rejections: OH_FRAG + sec_police, NATT_INBOUND + sec_police, BRIDGE + sec_police, missing L2. */
    struct vlan_s bad = {{ .flags = FMAN_PCD_VLANF_OH_FRAG, .egress_mtu = 1500, .sec_police = true, .sec_plcr_pp_no = 254 }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, 0x100, NULL, &bad, r, 0, 76) == -EINVAL);
    bad = (struct vlan_s){{ .flags = FMAN_PCD_VLANF_NATT_INBOUND, .sec_police = true }};
    assert(run_emit(&tbl, NULL, NULL, 0, NULL, 0x100, NULL, &bad, r, 0, 76) == -EINVAL);
    bad = (struct vlan_s){{ .flags = FMAN_PCD_VLANF_BRIDGE, .egress_mtu = 1438, .sec_police = true }};
    assert(run_emit(&tbl, mac, mac, 0x0800, NULL, 0x100, NULL, &bad, r, 76, 132) == -EINVAL);
    bad = (struct vlan_s){{ .flags = FMAN_PCD_VLANF_FRAG_DISABLE, .egress_mtu = 1438, .sec_police = true }};
    assert(run_emit(&tbl, NULL, mac, 0x0800, NULL, 0x100, NULL, &bad, r, 76, 132) == -EINVAL);
    return 0;
}}
"""
    _run_c(tmp_path, "test_f344_pcd", c_code)


def run_all(root: Path, tmp_path: Path) -> None:
    check_headers_and_sources(root)
    check_plcr_behavior(root, tmp_path)
    check_pcd_0x05_emit(root, tmp_path)


def test_f344_sec_policer_invariants(tmp_path):
    root = _stage_patched_tree(tmp_path)
    run_all(root, tmp_path)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: {argv[0]} <kernel-tree>", file=sys.stderr)
        return 2
    root = Path(argv[1])
    with tempfile.TemporaryDirectory() as td:
        run_all(root, Path(td))
    print("PASS test_f344_sec_policer")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
