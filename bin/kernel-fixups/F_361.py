"""F-361 (W4-3): lab-only HC SYNC failure injection for same-boot orphan readmit.

After F-293, F-282's `ehash_sync_inject` poisons `inv0_faulted` until cold
boot so it exercises the fail-closed R2 path (orphans stay held and cannot
be readmitted). That left no safe way on silicon to exercise W4-3 R1
(`fman_pcd_ehash_recover()` reclaiming a quarantined ehash generation via
`fdo.fe_orphan_readmit=1` after a transient non-INV0 barrier failure).

Add a root-writable, default-off countdown `ehash_hc_sync_inject` (0600) and
counter `ehash_hc_sync_injected` (0444) to `fman_pcd_hc.c` inside
`fman_pcd_hc_ehash_sync()`. Because `fman_pcd_ehash_sync()` calls
`fman_pcd_hc_ehash_sync()` only after the real `FMFP_EXTC[INV0]` SYNC
completes (and this hook runs after `hc_sync_one()` when HC sync is enabled),
every injected failure is 100% conservative: all DDR ehash walkers have
genuinely drained, `inv0_faulted` stays clear, the table quarantines the
generation, and a subsequent `fdo.fe_orphan_readmit=1` runs a fresh barrier
to reclaim it.

Applies after F-285. Idempotent; count-gated anchors.
"""

import sys
from pathlib import Path

MARK = "F-361"
HC_C = Path("drivers/net/ethernet/freescale/fman/fman_pcd_hc.c")

PARAM_OLD = 'MODULE_PARM_DESC(ehash_hc_sync_enable, "Require HC SYNC after ehash INV0 (boot-only)");\n'
PARAM_NEW = PARAM_OLD + (
    "/* F-361 (W4-3): lab-only countdown of HC SYNC failures to inject after\n"
    " * the real INV0 barrier completes, without poisoning inv0_faulted. */\n"
    "static unsigned int ehash_hc_sync_inject;\n"
    "static unsigned int ehash_hc_sync_injected;\n"
    "module_param_named(ehash_hc_sync_inject, ehash_hc_sync_inject, uint, 0600);\n"
    "module_param_named(ehash_hc_sync_injected, ehash_hc_sync_injected, uint, 0444);\n"
    'MODULE_PARM_DESC(ehash_hc_sync_inject, "Lab only (W4-3): fail N ehash HC SYNC barriers after INV0 completes (0=off)");\n'
    "\n"
    "static bool fman_pcd_hc_sync_consume_inject(unsigned int *left_out)\n"
    "{\n"
    "\tunsigned int cur = READ_ONCE(ehash_hc_sync_inject);\n"
    "\n"
    "\twhile (cur) {\n"
    "\t\tif (cmpxchg(&ehash_hc_sync_inject, cur, cur - 1) == cur) {\n"
    "\t\t\t*left_out = cur - 1;\n"
    "\t\t\treturn true;\n"
    "\t\t}\n"
    "\t\tcur = READ_ONCE(ehash_hc_sync_inject);\n"
    "\t}\n"
    "\treturn false;\n"
    "}\n"
)

FN_OLD = (
    "int fman_pcd_hc_ehash_sync(struct fman_pcd *pcd)\n"
    "{\n"
    "\tstruct fman_pcd_hc *hc;\n"
    "\tint err;\n"
    "\n"
    "\tif (!READ_ONCE(ehash_hc_sync_enable))\n"
    "\t\treturn 0;\n"
    "\thc = smp_load_acquire(&hc_state);\n"
    "\tif (!hc || hc->pcd != pcd)\n"
    "\t\treturn -ENODEV;\n"
    "\n"
    "\tmutex_lock(&hc->lock);\n"
    "\tif (READ_ONCE(hc->failed))\n"
    "\t\terr = -EIO;\n"
    "\telse if (!hc->enabled)\n"
    "\t\terr = -ENODEV;\n"
    "\telse\n"
    "\t\terr = hc_sync_one(hc);\n"
    "\tmutex_unlock(&hc->lock);\n"
    "\tif (err)\n"
    "\t\tpr_err(\"fman_pcd: ehash HC SYNC barrier failed (%d)\\n\", err);\n"
    "\treturn err;\n"
    "}\n"
)

FN_NEW = (
    "int fman_pcd_hc_ehash_sync(struct fman_pcd *pcd)\n"
    "{\n"
    "\tstruct fman_pcd_hc *hc;\n"
    "\tunsigned int left;\n"
    "\tint err = 0;\n"
    "\n"
    "\tif (READ_ONCE(ehash_hc_sync_enable)) {\n"
    "\t\thc = smp_load_acquire(&hc_state);\n"
    "\t\tif (!hc || hc->pcd != pcd)\n"
    "\t\t\treturn -ENODEV;\n"
    "\n"
    "\t\tmutex_lock(&hc->lock);\n"
    "\t\tif (READ_ONCE(hc->failed))\n"
    "\t\t\terr = -EIO;\n"
    "\t\telse if (!hc->enabled)\n"
    "\t\t\terr = -ENODEV;\n"
    "\t\telse\n"
    "\t\t\terr = hc_sync_one(hc);\n"
    "\t\tmutex_unlock(&hc->lock);\n"
    "\t\tif (err) {\n"
    "\t\t\tpr_err(\"fman_pcd: ehash HC SYNC barrier failed (%d)\\n\", err);\n"
    "\t\t\treturn err;\n"
    "\t\t}\n"
    "\t}\n"
    "\tif (fman_pcd_hc_sync_consume_inject(&left)) {\n"
    "\t\t/* F-361: real INV0 (and HC if enabled) completed; report -EIO\n"
    "\t\t * without poisoning inv0_faulted so W4-3 readmit can reclaim. */\n"
    "\t\tWRITE_ONCE(ehash_hc_sync_injected,\n"
    "\t\t\t   READ_ONCE(ehash_hc_sync_injected) + 1);\n"
    "\t\tpr_warn(\"fman_pcd: F-361 injected ehash HC SYNC failure (%u left)\\n\",\n"
    "\t\t\tleft);\n"
    "\t\treturn -EIO;\n"
    "\t}\n"
    "\treturn 0;\n"
    "}\n"
)

EDITS = (
    ("ehash_hc_sync_inject params", PARAM_OLD, PARAM_NEW),
    ("fman_pcd_hc_ehash_sync inject hook", FN_OLD, FN_NEW),
)


def apply(root: Path) -> None:
    path = root / HC_C
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {HC_C} not found")
        sys.exit(1)

    if MARK in text:
        if text.count("fman_pcd_hc_sync_consume_inject(&left)") != 1:
            print(f"### {MARK}: FATAL: marker present but inject hook missing")
            sys.exit(1)
        print(f"### {MARK}: already applied to {HC_C}")
        return

    for label, old, new in EDITS:
        count = text.count(old)
        if count != 1:
            print(f"### {MARK}: FATAL: anchor '{label}' in {HC_C} found {count} times (expected 1)")
            sys.exit(1)
        text = text.replace(old, new, 1)

    path.write_text(text, encoding="utf-8")
    print(f"### {MARK}: patched {HC_C} (lab-only W4-3 ehash_hc_sync_inject)")


if __name__ == "__main__":
    apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
