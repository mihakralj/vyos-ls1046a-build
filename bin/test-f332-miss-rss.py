#!/usr/bin/env python3
"""Host ASan/UBSan verification gate for F-332 (4-core HW RSS on ehash MISS + F-266 TCP punt)."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "tests" / "dut" / "fman_miss_rss.c"
FDO_HW_C = ROOT / "kernel" / "fdo" / "oot-modules" / "fdo" / "fdo_hw.c"

KG_INT_H = Path("drivers/net/ethernet/freescale/fman/fman_keygen_internal.h")
KG_C = Path("drivers/net/ethernet/freescale/fman/fman_keygen.c")
PCD_KG_C = Path("drivers/net/ethernet/freescale/fman/fman_pcd_kg.c")
PCD_INT_H = Path("drivers/net/ethernet/freescale/fman/fman_pcd_internal.h")
PCD_C = Path("drivers/net/ethernet/freescale/fman/fman_pcd.c")


def extract_fn(source: str, name: str) -> str:
    m = re.search(
        rf"(?m)^(?:static )?(?:struct [a-zA-Z0-9_]+ \*\s*\n|(?:bool|int|void) ){re.escape(name)}\([^;]*?\n\{{\n",
        source,
    )
    if not m:
        raise ValueError(f"function {name} not found")
    return source[m.start():source.index("\n}\n", m.end()) + 3]


def check_tree(ktree: Path) -> None:
    kg_int = (ktree / KG_INT_H).read_text()
    kg_c = (ktree / KG_C).read_text()
    pcd_kg = (ktree / PCD_KG_C).read_text()
    pcd_int = (ktree / PCD_INT_H).read_text()
    pcd_c = (ktree / PCD_C).read_text()
    fdo_hw = FDO_HW_C.read_text()

    assert "bool miss_rss;" in kg_int, "struct keygen_scheme missing miss_rss"
    assert "fman_pcd_kg_port_get_miss_rss_scheme(" in pcd_int, "missing get_miss_rss_scheme decl"
    assert "fman_pcd_fe_node_set_miss_kg(" in pcd_int, "missing fe_node_set_miss_kg decl"
    assert "rb.kgse_hc !=" in kg_c, "keygen_scheme_setup_verified missing kgse_hc readback check"
    assert "slot->miss_rss" in pcd_kg, "fman_pcd_kg missing miss_rss guards"
    assert "fman_pcd_fe_begin_disarm_punt_fence(" in pcd_c, "missing fman_pcd_fe_begin_disarm_punt_fence guard in disarm"

    # fdo_hw.c: prepare_disengage must ALWAYS disarm punt (including fdo_hw_fe_reengage),
    # and fdo_hw_fe_reengage must re-apply punt after re-engage.
    prep_fn = extract_fn(fdo_hw, "fdo_hw_fe_prepare_disengage")
    reeng_fn = extract_fn(fdo_hw, "fdo_hw_fe_reengage")
    assert prep_fn.index("fdo_hw_punt_apply(") < prep_fn.index("if (transition->remove_dependents)"), (
        "fdo_hw_fe_prepare_disengage must disarm punt unconditionally before remove_dependents"
    )
    assert "fdo_hw_punt_apply(h, p, fdo_hw_punt_wanted(p))" in reeng_fn, (
        "fdo_hw_fe_reengage must re-arm punt after fman_pcd_fe_engage"
    )

    kg_fns = "\n".join(
        extract_fn(pcd_kg, fn)
        for fn in (
            "kg_find_port_scheme",
            "fman_pcd_kg_port_get_miss_rss_scheme",
            "fman_pcd_kg_port_detach_cc",
            "fman_pcd_kg_port_arm_fe",
            "fman_pcd_kg_port_disarm_fe",
        )
    )
    punt = "F-352" in pcd_kg
    punt_fns = (
        "fman_pcd_fe_node_set_miss_action",
        "fman_pcd_fe_prepare_punt",
        "fman_pcd_fe_retire_punt",
    ) if punt else ()
    pcd_fns = "\n".join(
        extract_fn(pcd_c, fn)
        for fn in (
            *punt_fns,
            "fman_pcd_fe_node_set_miss_kg",
            "fman_pcd_punt_build_tcp_rss",
            "fman_pcd_fe_begin_disarm_punt_fence",
            "fman_pcd_ctl_punt_set",
        )
    )
    if punt:
        define = re.search(r"^#define FE_MISS_PLCR_NIA\s+\S+", pcd_c, re.M)
        assert define, "missing FE MISS PLCR NIA"
        pcd_fns = define[0] + "\n" + pcd_fns
    # Strip EXPORT_SYMBOL_GPL lines
    kg_fns = re.sub(r"^EXPORT_SYMBOL_GPL\([^)]+\);\s*$", "", kg_fns, flags=re.MULTILINE)
    pcd_fns = re.sub(r"^EXPORT_SYMBOL_GPL\([^)]+\);\s*$", "", pcd_fns, flags=re.MULTILINE)

    with tempfile.TemporaryDirectory(prefix="f332-miss-rss-") as td:
        td_p = Path(td)
        (td_p / "f332_kg_body.h").write_text(kg_fns)
        (td_p / "f332_pcd_body.h").write_text(pcd_fns)
        binary = td_p / "fman_miss_rss"
        subprocess.run(
            [
                "cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-parameter", "-Wno-unused-function",
                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                *(["-DFMAN_F352=1"] if punt else []),
                "-I", str(td_p), str(HARNESS), "-o", str(binary),
            ],
            check=True,
        )
        subprocess.run([str(binary)], check=True, timeout=15)


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <kernel-tree>", file=sys.stderr)
        return 2
    check_tree(Path(sys.argv[1]))
    print("PASS test-f332-miss-rss (ASan/UBSan)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"FAIL test-f332-miss-rss: {exc}", file=sys.stderr)
        sys.exit(1)
