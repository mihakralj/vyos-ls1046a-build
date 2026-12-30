"""F-362: fix 5,408 B stack frame in fman_port_oh_test_cc_arm and 5 missing FMan prototypes.

Eliminates the six compiler warnings seen in the assembled ARM64 kernel build:
  1. `fman_port.c`: `fman_port_oh_test_cc_arm()` placed `struct fman_pcd_cc_hw_spec`
     (~5.4 KiB) on the 16 KiB kernel stack (exceeding the 2,048 B frame-size limit).
     Heap-allocate with `kzalloc(sizeof(*spec), GFP_KERNEL)` and free immediately
     after `fman_pcd_cc_static_install()`.
  2. `include/linux/fsl/fman_pcd.h`: declare the five exported FMan PCD symbols
     that lacked header prototypes (`fman_pcd_fe_set_port_v6`,
     `fman_pcd_fe_context_build`, `fman_pcd_port_recover`,
     `fman_pcd_kg_detach_cc`, `fman_pcd_kg_scheme_set_ekfc`).

Applies after F-356. Idempotent; count-gated anchors.
"""

import sys
from pathlib import Path

MARK = "F-362"
PORT_C = Path("drivers/net/ethernet/freescale/fman/fman_port.c")
PCD_H = Path("include/linux/fsl/fman_pcd.h")

PORT_OLD = (
    "static ssize_t fman_port_oh_test_cc_arm(u8 port_id, u32 fqid)\n"
    "{\n"
    "\tstruct fman_pcd_cc_hw_spec spec;\n"
    "\tstruct fman_pcd *pcd;\n"
    "\tstruct fman_port *port;\n"
    "\tu32 cc_base;\n"
    "\tu8 scheme_id;\n"
    "\tint err;\n"
    "\n"
    "\tif (!fqid)\n"
    "\t\treturn -EINVAL;\n"
    "\tif (port_id >= ARRAY_SIZE(fman_port_oh_cc_scheme))\n"
    "\t\treturn -EINVAL;\n"
    "\n"
    "\tport = fman_port_oh_test_lookup(port_id, true);\n"
    "\tif (!port) {\n"
    "\t\tpr_err(\"fman_port: oh_test cc_arm 0x%02x: not configured yet (run bringup first)\\n\",\n"
    "\t\t       port_id);\n"
    "\t\treturn -ENODEV;\n"
    "\t}\n"
    "\n"
    "\tpcd = fman_get_pcd(port->fm);\n"
    "\tif (!pcd) {\n"
    "\t\tpr_err(\"fman_port: oh_test cc_arm 0x%02x: no PCD subsystem\\n\",\n"
    "\t\t       port_id);\n"
    "\t\treturn -ENXIO;\n"
    "\t}\n"
    "\n"
    "\tmemset(&spec, 0, sizeof(spec));\n"
    "\tspec.num_keys = 0;\n"
    "\tspec.miss_qband = 0;\n"
    "\tspec.miss_fqid = fqid;\n"
    "\n"
    "\terr = fman_pcd_cc_static_install(pcd, port_id, &spec);\n"
    "\tif (err) {\n"
)

PORT_NEW = (
    "static ssize_t fman_port_oh_test_cc_arm(u8 port_id, u32 fqid)\n"
    "{\n"
    "\tstruct fman_pcd_cc_hw_spec *spec;\t/* F-362: heap-alloc 5.4 KiB spec */\n"
    "\tstruct fman_pcd *pcd;\n"
    "\tstruct fman_port *port;\n"
    "\tu32 cc_base;\n"
    "\tu8 scheme_id;\n"
    "\tint err;\n"
    "\n"
    "\tif (!fqid)\n"
    "\t\treturn -EINVAL;\n"
    "\tif (port_id >= ARRAY_SIZE(fman_port_oh_cc_scheme))\n"
    "\t\treturn -EINVAL;\n"
    "\n"
    "\tport = fman_port_oh_test_lookup(port_id, true);\n"
    "\tif (!port) {\n"
    "\t\tpr_err(\"fman_port: oh_test cc_arm 0x%02x: not configured yet (run bringup first)\\n\",\n"
    "\t\t       port_id);\n"
    "\t\treturn -ENODEV;\n"
    "\t}\n"
    "\n"
    "\tpcd = fman_get_pcd(port->fm);\n"
    "\tif (!pcd) {\n"
    "\t\tpr_err(\"fman_port: oh_test cc_arm 0x%02x: no PCD subsystem\\n\",\n"
    "\t\t       port_id);\n"
    "\t\treturn -ENXIO;\n"
    "\t}\n"
    "\n"
    "\tspec = kzalloc(sizeof(*spec), GFP_KERNEL);\n"
    "\tif (!spec)\n"
    "\t\treturn -ENOMEM;\n"
    "\tspec->num_keys = 0;\n"
    "\tspec->miss_qband = 0;\n"
    "\tspec->miss_fqid = fqid;\n"
    "\n"
    "\terr = fman_pcd_cc_static_install(pcd, port_id, spec);\n"
    "\tkfree(spec);\n"
    "\tif (err) {\n"
)

PCD_H_OLD = "#endif /* __LINUX_FSL_FMAN_PCD_H */\n"
PCD_H_NEW = (
    "/* F-362: prototypes for exported FMan PCD / KeyGen helpers. */\n"
    "struct fman_pcd_fe_context_params;\n"
    "void fman_pcd_fe_set_port_v6(struct fman *fm, u8 hw_port_id, bool enable);\n"
    "int fman_pcd_fe_context_build(void __iomem *ctx, u16 offset,\n"
    "\t\t\t      const struct fman_pcd_fe_context_params *p);\n"
    "int fman_pcd_port_recover(struct fman_pcd *pcd, u8 port_id);\n"
    "int fman_pcd_kg_detach_cc(struct fman_pcd_kg_scheme *scheme);\n"
    "int fman_pcd_kg_scheme_set_ekfc(struct fman_pcd_kg_scheme *scheme, u32 ekfc);\n"
    "\n"
    "#endif /* __LINUX_FSL_FMAN_PCD_H */\n"
)


def patch_one(path: Path, old: str, new: str, label: str) -> None:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {path} not found")
        sys.exit(1)

    if MARK in text:
        print(f"### {MARK}: already applied to {path.name}")
        return

    count = text.count(old)
    if count != 1:
        print(f"### {MARK}: FATAL: anchor '{label}' in {path} found {count} times (expected 1)")
        sys.exit(1)

    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"### {MARK}: patched {path}")


def apply(root: Path) -> None:
    patch_one(root / PORT_C, PORT_OLD, PORT_NEW, "fman_port_oh_test_cc_arm stack spec")
    patch_one(root / PCD_H, PCD_H_OLD, PCD_H_NEW, "fman_pcd.h missing prototypes")


if __name__ == "__main__":
    apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
