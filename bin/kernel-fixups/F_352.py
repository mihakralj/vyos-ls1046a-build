"""F-352: arm-time per-port FDO ehash-MISS policer with F-332 RSS."""

from pathlib import Path
import sys


MARK = "F-352"
FMAN = Path("drivers/net/ethernet/freescale/fman")
PCD = FMAN / "fman_pcd.c"
KG = FMAN / "fman_pcd_kg.c"
INTERNAL = FMAN / "fman_pcd_internal.h"
PLCR = FMAN / "fman_pcd_plcr.c"
PORT = FMAN / "fman_port.c"
PORT_H = FMAN / "fman_port.h"
HDR = Path("include/linux/fsl/fman_pcd.h")

PLCR_INSTALL_SIG = """int fman_pcd_plcr_install(struct fman_pcd *pcd, u8 port_id, u8 profile_id,
\t\t\t  const struct fman_pcd_plcr_hw_profile *hw)
"""
PLCR_RESERVED = """static bool plcr_profile_id_reserved(u8 profile_id)
{
\treturn profile_id >= FMAN_PCD_PLCR_PUNT_PROFILE_BASE &&
\t       profile_id < FMAN_PCD_PLCR_PUNT_PROFILE_BASE +
\t\t\t\t    FMAN_PCD_PLCR_PUNT_PROFILE_COUNT;
}
"""

PLCR_PMR_MATCH = """static bool plcr_port_window_maps_profile(struct fman_pcd *pcd,
\t\t\t\t\t     u8 port_id, u8 profile_id)
{
\tvoid __iomem *pmr = plcr_fmpl_base(pcd) + FMAN_PLCR_PMR_OFFSET +
\t\t\t    (port_id - 1) * 4;
\tunsigned long flags;
\tu32 val;

\tspin_lock_irqsave(&plcr_hw_lock, flags);
\tval = ioread32be(pmr);
\tspin_unlock_irqrestore(&plcr_hw_lock, flags);
\treturn val == (FMAN_PLCR_PMR_V | profile_id);
}
"""

PLCR_WRAPPERS = """
int fman_pcd_plcr_install(struct fman_pcd *pcd, u8 port_id, u8 profile_id,
\t\t\t  const struct fman_pcd_plcr_hw_profile *hw)
{
\treturn __fman_pcd_plcr_install(pcd, port_id, profile_id, hw, false);
}
EXPORT_SYMBOL_GPL(fman_pcd_plcr_install);

int fman_pcd_plcr_alloc_punt(struct fman_pcd *pcd, u8 port_id,
\t\t\t   const struct fman_pcd_plcr_hw_profile *hw, u8 *id)
{
\tunsigned int slot;
\tint err;

\t*id = 0;
\tif (!hw || !hw->pkt_mode || !hw->no_pmr)
\t\treturn -EINVAL;
\tfor (slot = FMAN_PCD_PLCR_PUNT_PROFILE_BASE;
\t     slot < FMAN_PCD_PLCR_PUNT_PROFILE_BASE + FMAN_PCD_PLCR_PUNT_PROFILE_COUNT;
\t     slot++) {
\t\terr = __fman_pcd_plcr_install(pcd, port_id, slot, hw, true);
\t\tif (err == -EADDRINUSE)
\t\t\tcontinue;
\t\t/* An indeterminate commit still owns its physical slot. */
\t\tif (!err || err == -EUCLEAN)
\t\t\t*id = slot;
\t\treturn err;
\t}
\treturn -ENOSPC;
}
"""

PLCR_DESTROY = """
void fman_pcd_plcr_destroy(struct fman_pcd *pcd, u8 port_id, u8 profile_id)
{
\tif (plcr_profile_id_reserved(profile_id)) {
\t\tpr_err_ratelimited("fman_pcd: generic destroy refused for punt profile %u\\n",
\t\t\t\t   profile_id);
\t\treturn;
\t}
\tplcr_destroy(pcd, port_id, profile_id);
}
EXPORT_SYMBOL_GPL(fman_pcd_plcr_destroy);

int fman_pcd_plcr_destroy_punt(struct fman_pcd *pcd, u8 port_id, u8 profile_id)
{
\tif (!plcr_profile_id_reserved(profile_id))
\t\treturn -EINVAL;
\treturn plcr_destroy(pcd, port_id, profile_id);
}
"""

PCD_HELPERS = """
/* F-352: absolute profile, not the per-port FMPL_PMR window. */
#define FE_MISS_PLCR_NIA\t0x004C8000U

int fman_pcd_fe_prepare_punt(struct fman_pcd *pcd, u8 port_id, u32 node_off,
\t\t\t    u8 rss_sid,
\t\t\t    const struct fman_pcd_plcr_hw_profile *punt,
\t\t\t    bool *unowned)
{
\tstruct fman_pcd_plcr_hw_profile hw = *punt;
\tstruct fman_pcd_fe_port *fp;
\tint err;

\tlockdep_assert_held(&pcd->fe_lock);
\t*unowned = false;
\tfp = fman_pcd_fe_port_find(pcd, port_id);
\tif (!fp || !node_off || fp->scaffold_gro != node_off ||
\t    !pcd->fe_int_buf_off || list_empty(&pcd->fe_ehash_tables))
\t\treturn -ENXIO;
\tif (test_bit(port_id, pcd->fe_port_armed) || fp->miss_plcr_profile_id)
\t\treturn -EBUSY;
\tif (rss_sid >= FM_KG_MAX_NUM_OF_SCHEMES)
\t\treturn -EINVAL;

\thw.next_nia = 0x00480100U | rss_sid;
\terr = fman_pcd_plcr_alloc_punt(pcd, port_id, &hw, &fp->miss_plcr_profile_id);
\tif (err) {
\t\t*unowned = !fp->miss_plcr_profile_id;
\t\treturn err;
\t}
\treturn fman_pcd_fe_node_set_miss_action(pcd, node_off,
\t\t\t\t\t       FE_MISS_PLCR_NIA | fp->miss_plcr_profile_id);
}

int fman_pcd_fe_retire_punt(struct fman_pcd *pcd, u8 port_id,
\t\t\t   struct fman_port *rxport)
{
\tstruct fman_pcd_fe_port *fp;
\tint err;

\tlockdep_assert_held(&pcd->fe_lock);
\tfp = fman_pcd_fe_port_find(pcd, port_id);
\tif (!fp || !fp->miss_plcr_profile_id)
\t\treturn 0;

\t/* With all MISS producers detached, even a momentary RX idle
\t * proves no old frame is between PLCR and the secondary RSS SID.
\t */
\terr = fman_port_wait_rx_idle(rxport);
\tif (err)
\t\treturn err;
\terr = fman_pcd_plcr_destroy_punt(pcd, port_id, fp->miss_plcr_profile_id);
\tif (!err)
\t\tfp->miss_plcr_profile_id = 0;
\treturn err;
}

int fman_pcd_fe_punt_read_counters(struct fman *fm, u8 port_id, u8 *profile_id,
\t\t\t\t  u32 *green, u32 *yellow, u32 *red)
{
\tstruct fman_pcd_fe_port *fp;
\tstruct fman_pcd *pcd;
\tint err = -ENOENT;

\tif (!fm || !profile_id)
\t\treturn -EINVAL;
\tpcd = fman_get_pcd(fm);
\tif (!pcd)
\t\treturn -ENXIO;
\tmutex_lock(&pcd->fe_lock);
\tfp = fman_pcd_fe_port_find(pcd, port_id);
\tif (fp && fp->miss_plcr_profile_id) {
\t\t*profile_id = fp->miss_plcr_profile_id;
\t\tif (test_bit(port_id, pcd->fe_port_faulted))
\t\t\terr = -ESHUTDOWN;
\t\telse
\t\t\terr = fman_pcd_plcr_read_counters(pcd, port_id, *profile_id,
\t\t\t\t\t\t\tgreen, yellow, red);
\t}
\tmutex_unlock(&pcd->fe_lock);
\treturn err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_punt_read_counters);
"""

PCD_ENGAGE = """
int fman_pcd_fe_engage_routed_punt(struct fman *fm, u8 port_id,
\t\t\t\t  const struct fman_pcd_plcr_hw_profile *punt)
{
\tstruct fman_pcd *pcd;
\tint err;

\tif (!fm || !punt || port_id < 0x08 || port_id >= 0x28)
\t\treturn -EINVAL;
\tpcd = fman_get_pcd(fm);
\tif (!pcd)
\t\treturn -ENXIO;
\tmutex_lock(&pcd->fe_lock);
\terr = __fman_pcd_fe_engage_profile_locked(fm, port_id, 0,
\t\t\t\t\t\tFMAN_PCD_FE_PROFILE_ROUTED, punt);
\tmutex_unlock(&pcd->fe_lock);
\treturn err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_engage_routed_punt);
"""

ARM_ARGS = """\t\t\t    u32 ekfc, bool *programming_started"""
ARM_ARGS_NEW = ARM_ARGS + """,
\t\t\t    const struct fman_pcd_plcr_hw_profile *punt"""
ROOT_SETTER = """int fman_pcd_fe_node_set_miss_kg(struct fman_pcd *pcd, u32 node_off,
\t\t\t\t u8 rss_sid)
"""
KG_ROOT = """\t\terr = fman_pcd_fe_node_set_miss_kg(pcd, fe_enter_off, rss_sid);
"""
PCD_ENGAGE_SIG = """static int __fman_pcd_fe_engage_profile_locked(struct fman *fm, u8 hw_port_id,
\t\t\t       u32 enq_fqid, enum fman_pcd_fe_profile profile)
"""
PCD_DISPATCH = """\t\t\t\t      &kg_programming_started);
"""


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise ValueError(f"{label}: expected one anchor, found {count}")
    return source.replace(old, new, 1)


def apply(root: Path) -> None:
    paths = (PLCR, HDR, PCD, KG, INTERNAL, PORT, PORT_H)
    sources = {rel: (root / rel).read_text() for rel in paths}
    if all(MARK in sources[rel] for rel in paths):
        return
    if any(MARK in sources[rel] for rel in paths):
        raise ValueError("partial F-352 application detected")

    edits = {
        PLCR: (
            (PLCR_INSTALL_SIG, PLCR_RESERVED + """
/* F-352: generic PLCR APIs cannot mutate reserved punt profiles. */
static int __fman_pcd_plcr_install(struct fman_pcd *pcd, u8 port_id, u8 profile_id,
\t\t\t\t   const struct fman_pcd_plcr_hw_profile *hw,
\t\t\t\t   bool allow_reserved)
""", "reserve the punt profile range"),
            ("\t/* Reject zero/out-of-range rates and zero bursts before touching HW. */",
             "\tif (plcr_profile_id_reserved(profile_id) != allow_reserved)\n"
             "\t\treturn -EPERM;\n\n"
             "\t/* Reject zero/out-of-range rates and zero bursts before touching HW. */",
             "reject generic install on a reserved slot"),
            ("\tif (clash && (clash->port_id != port_id || clash->no_pmr != hw->no_pmr)) {\n"
             "\t\tmutex_unlock(pcd_lock);\n\t\tkfree(p);\n\t\treturn -EBUSY;\n\t}",
             "\tif (clash && (allow_reserved || clash->port_id != port_id ||\n"
             "\t\t      clash->no_pmr != hw->no_pmr)) {\n"
             "\t\tmutex_unlock(pcd_lock);\n\t\tkfree(p);\n"
             "\t\treturn allow_reserved ? -EADDRINUSE : -EBUSY;\n\t}",
             "exclude slots still owned by any port"),
            ("\n/* Find an installed profile for (@port_id, @profile_id).",
             "\n" + PLCR_PMR_MATCH +
             "\n/* Find an installed profile for (@port_id, @profile_id).",
             "read back the current PMR owner before clearing a window"),
            ("\terr = plcr_commit_profile(pcd, profile_id, &regs);",
             "\tif (clash && clash->uncertain) {\n"
             "\t\tmutex_unlock(pcd_lock);\n\t\tkfree(p);\n"
             "\t\treturn -EUCLEAN;\n\t}\n"
             "\terr = plcr_commit_profile(pcd, profile_id, &regs);",
             "refuse same-slot replacement while profile state is uncertain"),
            ("\tif (clash) {\n"
             "\t\tp->pmr_mapped = clash->pmr_mapped;\n"
             "\t\tlist_del(&clash->node);\n"
             "\t\tkfree(clash);\n"
             "\t}",
             "\tif (clash && err) {\n"
             "\t\tif (clash->pmr_mapped &&\n"
             "\t\t    plcr_port_window_maps_profile(pcd, clash->port_id,\n"
             "\t\t\t\t\t\t  clash->profile_id))\n"
             "\t\t\tplcr_clear_port_window(pcd, clash->port_id);\n"
             "\t\tp->pmr_mapped = false;\n"
             "\t} else if (clash) {\n"
             "\t\tp->pmr_mapped = clash->pmr_mapped;\n"
             "\t}\n"
             "\tif (clash) {\n"
             "\t\tlist_del(&clash->node);\n"
             "\t\tkfree(clash);\n"
             "\t}",
             "close only the failed profile's live PMR window"),
            ("\tif (p->pmr_mapped) {\n"
             "\t\tplcr_clear_port_window(pcd, p->port_id);\n"
             "\t\tp->pmr_mapped = false;\n\t}",
             "\tif (p->pmr_mapped) {\n"
             "\t\tif (plcr_port_window_maps_profile(pcd, p->port_id,\n"
             "\t\t\t\t\t\t   p->profile_id))\n"
             "\t\t\tplcr_clear_port_window(pcd, p->port_id);\n"
             "\t\tp->pmr_mapped = false;\n\t}",
             "do not clear a PMR window now owned by another profile"),
            ("EXPORT_SYMBOL_GPL(fman_pcd_plcr_install);\n", PLCR_WRAPPERS,
             "separate generic install and PCD-owned allocation"),
            ("void fman_pcd_plcr_destroy(struct fman_pcd *pcd, u8 port_id, u8 profile_id)",
             "static int plcr_destroy(struct fman_pcd *pcd, u8 port_id, u8 profile_id)",
             "share checked PLCR destroy"),
            ("\tstruct mutex *pcd_lock;\n\n\tif (!pcd)\n\t\treturn;\n\n"
             "\tpcd_lock = fman_pcd_get_lock(pcd);\n\tmutex_lock(pcd_lock);\n"
             "\tp = plcr_find_locked(pcd, port_id, profile_id);\n"
             "\tif (p)\n\t\tplcr_remove_profile_locked(pcd, p);\n"
             "\tmutex_unlock(pcd_lock);\n}\nEXPORT_SYMBOL_GPL(fman_pcd_plcr_destroy);\n",
             "\tstruct mutex *pcd_lock;\n\tint err = -ENOENT;\n\n"
             "\tif (!pcd)\n\t\treturn -EINVAL;\n\n"
             "\tpcd_lock = fman_pcd_get_lock(pcd);\n\tmutex_lock(pcd_lock);\n"
             "\tp = plcr_find_locked(pcd, port_id, profile_id);\n"
             "\tif (p)\n\t\terr = plcr_remove_profile_locked(pcd, p);\n"
             "\tmutex_unlock(pcd_lock);\n\treturn err;\n}\n" + PLCR_DESTROY,
             "return a checked result for punt profile retirement"),
            ("\tif (!pcd || !next_nia)\n\t\treturn -EINVAL;\n",
             "\tif (!pcd || !next_nia)\n\t\treturn -EINVAL;\n"
             "\tif (plcr_profile_id_reserved(profile_id))\n\t\treturn -EPERM;\n",
             "protect punt profiles from live generic NIA updates"),
        ),
        HDR: (
            ("struct fman_pcd;\n",
             "struct fman_pcd;\nstruct fman_pcd_plcr_hw_profile;\n", "forward PLCR type"),
            (ARM_ARGS + ");", ARM_ARGS_NEW + ");", "thread optional punt profile through KG arm"),
            ("#define FMAN_PCD_PLCR_SEC_PROFILE_ID\t254\n",
             "#define FMAN_PCD_PLCR_SEC_PROFILE_ID\t254\n"
             "#define FMAN_PCD_PLCR_PUNT_PROFILE_BASE\t240\n"
             "#define FMAN_PCD_PLCR_PUNT_PROFILE_COUNT\t8\n", "reserve FMPL slots"),
            ("int fman_pcd_fe_disengage(struct fman *fm, u8 hw_port_id);",
             "/* F-352: request ehash-MISS policing when the routed profile first arms. */\n"
             "int fman_pcd_fe_engage_routed_punt(struct fman *fm, u8 port_id,\n"
             "\t\t\t\t  const struct fman_pcd_plcr_hw_profile *punt);\n"
             "int fman_pcd_fe_punt_read_counters(struct fman *fm, u8 port_id, u8 *profile_id,\n"
             "\t\t\t\t  u32 *green, u32 *yellow, u32 *red);\n"
             "int fman_pcd_fe_disengage(struct fman *fm, u8 hw_port_id);", "publish FE-only APIs"),
        ),
        INTERNAL: (
            ("struct list_head *fman_pcd_get_cc_list(", """/* F-352: FE owns the profile and its secondary RSS continuation. */
struct fman_port;
struct fman_pcd_plcr_hw_profile;

int fman_pcd_plcr_alloc_punt(struct fman_pcd *pcd, u8 port_id,
\t\t\t   const struct fman_pcd_plcr_hw_profile *hw, u8 *id);
int fman_pcd_plcr_destroy_punt(struct fman_pcd *pcd, u8 port_id, u8 profile_id);
int fman_pcd_fe_prepare_punt(struct fman_pcd *pcd, u8 port_id, u32 node_off,
\t\t\t    u8 rss_sid,
\t\t\t    const struct fman_pcd_plcr_hw_profile *punt, bool *unowned);
int fman_pcd_fe_retire_punt(struct fman_pcd *pcd, u8 port_id,
\t\t\t   struct fman_port *rxport);
struct list_head *fman_pcd_get_cc_list(""", "declare internal lifecycle methods"),
        ),
        PCD: (
            ("\tstruct fman_pcd_fe_class classes[FMAN_PCD_FE_MAX_CLASSES]; /* F-323 */\n};\n",
             "\tstruct fman_pcd_fe_class classes[FMAN_PCD_FE_MAX_CLASSES]; /* F-323 */\n"
             "\tu8 miss_plcr_profile_id;\t/* Zero if no slot is owned. */\n};\n", "track FE slot"),
            ("\tfp = fman_pcd_fe_port_find(pcd, port_id);\n"
             "\tif (!fp)\n\t\treturn -ENOENT;\n"
             "\tif (!muram || !fman) {",
             "\tfp = fman_pcd_fe_port_find(pcd, port_id);\n"
             "\tif (!fp)\n\t\treturn -ENOENT;\n"
             "\tif (fp->miss_plcr_profile_id) {\n"
             "\t\tpr_err(\"fman_pcd: FE port 0x%02x still owns its MISS policer\\n\", port_id);\n"
             "\t\treturn -EBUSY;\n\t}\n"
             "\tif (!muram || !fman) {", "workspace release requires a retired policer"),
            ("\t/* F-329: reap any surviving policer profiles on PCD unbind. */\n"
             "\tfman_pcd_plcr_destroy_all(pcd);\n"
             "\tWARN_ON(!list_empty(&pcd->plcr_profiles));\n", "",
             "do not invalidate PLCR while an FE owner may still dispatch"),
            ("\tWARN_ON(!list_empty(&pcd->fe_ports));\n\tWARN_ON(!list_empty(&pcd->fe_ehash_tables));",
             "\t/* F-352: all FE owners must be drained before reaping PLCR. */\n"
             "\tfman_pcd_plcr_destroy_all(pcd);\n"
             "\tWARN_ON(!list_empty(&pcd->plcr_profiles));\n"
             "\tWARN_ON(!list_empty(&pcd->fe_ports));\n\tWARN_ON(!list_empty(&pcd->fe_ehash_tables));",
             "reap unreferenced profiles after FE teardown"),
            ("\t\t\t\t    u32 ekfc)\n{\n\tu8 saved_engine = 0;",
             "\t\t\t\t    u32 ekfc,\n"
             "\t\t\t\t    const struct fman_pcd_plcr_hw_profile *punt)\n"
             "{\n\tu8 saved_engine = 0;", "pass optional profile to FE arm"),
            (PCD_DISPATCH, PCD_DISPATCH.replace(");", ", punt);"), "pass profile to KG arm"),
            ("\tif (err) {\n\t\tfman_pcd_fe_fault_arm(pcd, (u8)port_id, kg_programming_started);",
             "\tif (err) {\n"
             "\t\tif (punt && !kg_programming_started) {\n"
             "\t\t\tint cleanup = fman_pcd_fe_port_del(pcd, (u8)port_id);\n"
             "\n\t\t\tif (!cleanup)\n\t\t\t\treturn err;\n"
             "\t\t\tpr_err(\"fman_pcd: FE port 0x%02x punt arm failed (%d), workspace cleanup failed (%d)\\n\",\n"
             "\t\t\t       port_id, err, cleanup);\n"
             "\t\t\terr = cleanup;\n\t\t}\n"
             "\t\tfman_pcd_fe_fault_arm(pcd, (u8)port_id, kg_programming_started);",
             "delete only the unreachable workspace when KG is clean"),
            (ROOT_SETTER, "static int fman_pcd_fe_node_set_miss_action(struct fman_pcd *pcd,\n"
             "\t\t\t\t\t\t u32 node_off, u32 nia)\n", "reuse verified MISS writer"),
            ("\tif (!pcd || !pcd->fman || !node_off || rss_sid >= FM_KG_MAX_NUM_OF_SCHEMES)",
             "\tif (!pcd || !pcd->fman || !node_off)", "validate RSS SID at RSS-specific entry"),
            ("\tw3 = 0x00480100U | (u32)(rss_sid & 0x1FU);", "\tw3 = nia;", "write passed NIA"),
            ("/* F-211(v6-miss-nia): write word3", ROOT_SETTER + """{
\tif (rss_sid >= FM_KG_MAX_NUM_OF_SCHEMES)
\t\treturn -EINVAL;
\treturn fman_pcd_fe_node_set_miss_action(pcd, node_off, 0x00480100U | rss_sid);
}
""" + PCD_HELPERS + "\n/* F-211(v6-miss-nia): write word3", "add arm-only PLCR setup"),
            (PCD_ENGAGE_SIG, PCD_ENGAGE_SIG.replace("profile)", "profile,\n"
             "\t\t\t       const struct fman_pcd_plcr_hw_profile *punt)"),
             "carry requested profile through locked engage"),
            ("\tif (test_bit(hw_port_id, pcd->fe_port_armed)) {\n"
             "\t\tif (pcd->fe_port_profile[hw_port_id] != profile)",
             "\tif (test_bit(hw_port_id, pcd->fe_port_armed)) {\n"
             "\t\tif (punt)\n\t\t\treturn -EBUSY;\n"
             "\t\tif (pcd->fe_port_profile[hw_port_id] != profile)",
             "reject converting an already active port"),
            ("fman_pcd_fe_profiles[profile].ekfc); /* F-255 */",
             "fman_pcd_fe_profiles[profile].ekfc, punt); /* F-255 */", "arm with requested profile"),
            ("\t\t\t\t\t\t    profile);\n\tmutex_unlock(&pcd->fe_lock);",
             "\t\t\t\t\t\t    profile, NULL);\n\tmutex_unlock(&pcd->fe_lock);",
             "preserve ordinary FE arm"),
            ("EXPORT_SYMBOL_GPL(fman_pcd_fe_engage_profile);\n",
             "EXPORT_SYMBOL_GPL(fman_pcd_fe_engage_profile);\n" + PCD_ENGAGE, "add punt arm entry"),
            ("\t\terr = fman_pcd_fe_class_write_node(muram, fp->scaffold_gro, row,",
             "\t\tif (fp->miss_plcr_profile_id) {\n"
             "\t\t\tmiss_is_nia = true;\n"
             "\t\t\tmiss_val = FE_MISS_PLCR_NIA | fp->miss_plcr_profile_id;\n"
             "\t\t}\n"
             "\t\terr = fman_pcd_fe_class_write_node(muram, fp->scaffold_gro, row,",
             "prepare class MISS before binding its scheme"),
        ),
        KG: (
            (ARM_ARGS + ")", ARM_ARGS_NEW + ")", "accept optional punt configuration"),
            ("\t\tif (!rss_slot) {\n", "\t\tif (!rss_slot && punt) {\n"
             "\t\t\tmutex_unlock(lock);\n\t\t\treturn -ENOSPC;\n\t\t}\n"
             "\t\tif (!rss_slot) {\n", "never silently fall back under punt policing"),
            ("\tif (want_rss) {\n\t\tmemset(rss_slot, 0, sizeof(*rss_slot));",
             "\tif (!want_rss && punt) {\n\t\tmutex_unlock(lock);\n\t\treturn -EOPNOTSUPP;\n\t}\n"
             "\tif (want_rss) {\n\t\tmemset(rss_slot, 0, sizeof(*rss_slot));",
             "require an RSS continuation"),
            ("\t\terr = keygen_bind_port_to_schemes(keygen, rss_sid, true);\n"
             "\t\tif (err) {\n\t\t\tif (keygen_scheme_clear(keygen, rss_sid)) {",
             "\t\terr = keygen_bind_port_to_schemes(keygen, rss_sid, true);\n"
             "\t\tif (err) {\n"
             "\t\t\tif (punt) {\n\t\t\t\tmutex_unlock(lock);\n\t\t\t\treturn err;\n\t\t\t}\n"
             "\t\t\tif (keygen_scheme_clear(keygen, rss_sid)) {",
             "retain a secondary scheme after an ambiguous bind"),
            (KG_ROOT, """\t\tif (punt) {
\t\t\tbool unowned;

\t\t\terr = fman_pcd_fe_prepare_punt(pcd, hw_port_id, fe_enter_off,
\t\t\t\t\t\t       rss_sid, punt, &unowned);
\t\t\tif (err) {
\t\t\t\tint cleanup;

\t\t\t\t/* Nothing references PLCR on an allocation failure with
\t\t\t\t * no slot. Only return a clean arm error if the newly
\t\t\t\t * bound RSS scheme can also be withdrawn and cleared.
\t\t\t\t */
\t\t\t\tif (!unowned)
\t\t\t\t\treturn err;
\t\t\t\tmutex_lock(lock);
\t\t\t\tcleanup = keygen_bind_port_to_schemes(keygen, rss_sid, false);
\t\t\t\tif (!cleanup)
\t\t\t\t\tcleanup = fman_port_wait_rx_idle(rxport);
\t\t\t\tif (!cleanup)
\t\t\t\t\tcleanup = keygen_scheme_clear(keygen, rss_sid);
\t\t\t\tmutex_unlock(lock);
\t\t\t\tif (cleanup) {
\t\t\t\t\tpr_err("fman_pcd: F-352 port 0x%02x punt arm failed (%d), RSS rollback failed (%d)\\n",
\t\t\t\t\t       hw_port_id, err, cleanup);
\t\t\t\t\treturn cleanup;
\t\t\t\t}
\t\t\t\t*programming_started = false;
\t\t\t\treturn err;
\t\t\t}
\t\t} else {
""" + "\t" + KG_ROOT + "\t\t}\n", "program PLCR and root while unpublished"),
            ("\terr = fman_port_set_cc_base(rxport, fe_enter_off);\n\tif (err) {\n",
             "\terr = fman_port_set_cc_base(rxport, fe_enter_off);\n\tif (err) {\n"
             "\t\tif (punt)\n\t\t\treturn err;\n", "retain profile and SID if publication fails"),
            ("\t\terr = slot ? -EBUSY : -ENODEV;\n\t\tmutex_unlock(lock);\n"
             "\t\tpr_err(\"fman_pcd: F-311",
             "\t\terr = slot ? -EBUSY : -ENODEV;\n\t\tmutex_unlock(lock);\n"
             "\t\tif (punt)\n\t\t\treturn err;\n"
             "\t\tpr_err(\"fman_pcd: F-311", "retain if primary scheme changed"),
            ("\t/* F-332: allow any frame redispatched",
             "\terr = fman_pcd_fe_retire_punt(pcd, hw_port_id, rxport);\n"
             "\tif (err)\n\t\treturn err;\n"
             "\t/* F-332: allow any frame redispatched", "retire PLCR before clearing RSS SID"),
        ),
        PORT_H: (
            ("int fman_port_verify_fe_detached(struct fman_port *port);",
             "int fman_port_verify_fe_detached(struct fman_port *port);\n"
             "int fman_port_wait_rx_idle(struct fman_port *port);\t/* F-352 */", "declare RX drain"),
        ),
        PORT: (
            ("#include <linux/delay.h>\n", "#include <linux/delay.h>\n#include <linux/iopoll.h>\n",
             "use bounded register polling"),
            ("EXPORT_SYMBOL_GPL(fman_port_verify_fe_detached);\n",
             "EXPORT_SYMBOL_GPL(fman_port_verify_fe_detached);\n" + """
/* F-352: RM 5.5.4.5.2, BSY is asserted while RX frames are in process. */
int fman_port_wait_rx_idle(struct fman_port *port)
{
\tu32 status;

\tif (!port || port->port_type != FMAN_PORT_TYPE_RX)
\t\treturn -EINVAL;
\treturn read_poll_timeout(ioread32be, status, !(status & BMI_PORT_STATUS_BSY),
\t\t\t\t 10, 5000, false, &port->bmi_regs->rx.fmbm_rst);
}
""", "wait for RX idle without toggling the port"),
        ),
    }

    for rel, changes in edits.items():
        for old, new, label in changes:
            sources[rel] = replace_once(sources[rel], old, new, f"{rel.name}: {label}")
    for rel, text in sources.items():
        (root / rel).write_text(text)


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
    except (FileNotFoundError, ValueError) as exc:
        print(f"### {MARK}: FATAL: {exc}", file=sys.stderr)
        sys.exit(1)
