"""Host checks for F-352 reserved punt-policer profile ownership."""

import ast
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


def check_reserved_profile_range_and_pcd_api_contract():
    fixup = (ROOT / "bin/kernel-fixups/F_352.py").read_text()

    assert "FMAN_PCD_PLCR_PUNT_PROFILE_BASE" in fixup
    assert "FMAN_PCD_PLCR_PUNT_PROFILE_COUNT" in fixup
    for symbol in (
        "fman_pcd_plcr_alloc_punt",
        "fman_pcd_plcr_destroy_punt",
        "fman_pcd_fe_prepare_punt",
        "fman_pcd_fe_retire_punt",
    ):
        assert symbol in fixup

    match = re.search(
        r"static bool plcr_profile_id_reserved\(u8 profile_id\)\s*\{.*?\n\}",
        fixup.replace(r"\t", "\t"),
        re.DOTALL,
    )
    assert match, "reserved-profile predicate is missing"

    c_source = f"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint8_t u8;
#define FMAN_PCD_PLCR_PUNT_PROFILE_BASE 240U
#define FMAN_PCD_PLCR_PUNT_PROFILE_COUNT 8U
{match.group(0)}
int main(void) {{
    assert(!plcr_profile_id_reserved(239));
    for (u8 id = 240; id < 248; id++)
        assert(plcr_profile_id_reserved(id));
    assert(!plcr_profile_id_reserved(248));
    assert(!plcr_profile_id_reserved(254));
    assert(!plcr_profile_id_reserved(255));
    return 0;
}}
"""
    with tempfile.TemporaryDirectory() as temp_dir:
        src = Path(temp_dir) / "reserved.c"
        exe = Path(temp_dir) / "reserved"
        src.write_text(c_source)
        subprocess.run(["cc", "-std=c11", "-Wall", "-Werror",
                        str(src), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


def check_generated_sources(root: Path):
    hdr = (root / "include/linux/fsl/fman_pcd.h").read_text()
    plcr = (root / "drivers/net/ethernet/freescale/fman/"
            "fman_pcd_plcr.c").read_text()
    pcd = (root / "drivers/net/ethernet/freescale/fman/fman_pcd.c").read_text()
    kg = (root / "drivers/net/ethernet/freescale/fman/fman_pcd_kg.c").read_text()

    assert "#define FMAN_PCD_PLCR_PUNT_PROFILE_BASE\t240" in hdr
    assert "#define FMAN_PCD_PLCR_PUNT_PROFILE_COUNT\t8" in hdr
    assert "F-352: generic PLCR APIs cannot mutate reserved punt profiles." in plcr
    install = plcr.split("static int __fman_pcd_plcr_install(", 1)[1].split(
        "\n}", 1
    )[0]
    assert (
        install.index("if (clash && err)")
        < install.index("plcr_clear_port_window(pcd, clash->port_id)")
        < install.index("p->pmr_mapped = false;")
        < install.index("list_del(&clash->node)")
    )
    assert (
        install.index("if (clash && clash->uncertain)")
        < install.index("err = plcr_commit_profile(pcd, profile_id, &regs);")
    )
    assert "plcr_port_window_maps_profile(pcd, p->port_id" in plcr
    assert "fman_pcd_fe_engage_routed_punt" in hdr
    assert "fman_pcd_fe_punt_read_counters" in hdr
    assert "fman_pcd_fe_set_miss_plcr" not in pcd
    assert "fman_pcd_fe_clear_miss_plcr" not in pcd
    assert "plcr_profile_id_reserved(profile_id) != allow_reserved" in plcr
    arm = kg.split("int fman_pcd_kg_port_arm_fe(", 1)[1]
    assert (arm.index("keygen_bind_port_to_schemes(keygen, rss_sid, true)")
            < arm.index("fman_pcd_fe_prepare_punt(")
            < arm.index("err = fman_port_set_cc_base("))
    punt_prepare = pcd.split("int fman_pcd_fe_prepare_punt(", 1)[1].split(
        "\n}", 1
    )[0]
    assert (punt_prepare.index("*unowned = false;")
            < punt_prepare.index("fman_pcd_plcr_alloc_punt(")
            < punt_prepare.index("fman_pcd_fe_node_set_miss_action("))
    punt_arm_error = arm.split("err = fman_pcd_fe_prepare_punt(", 1)[1].split(
        "\n\t\t} else {", 1
    )[0]
    assert (punt_arm_error.index("if (!unowned)\n\t\t\t\t\treturn err;")
            < punt_arm_error.index(
                "keygen_bind_port_to_schemes(keygen, rss_sid, false)"))
    port_del = pcd.split("static int fman_pcd_fe_port_del(", 1)[1].split(
        "\n}", 1
    )[0]
    assert (port_del.index("if (fp->miss_plcr_profile_id)")
            < port_del.index("if (!muram || !fman)"))
    disarm = kg.split("int fman_pcd_kg_port_disarm_fe(", 1)[1]
    assert (disarm.index("fman_port_verify_fe_detached(")
            < disarm.index("fman_pcd_fe_retire_punt(")
            < disarm.index("keygen_bind_port_to_schemes(keygen, (u8)i, false)",
                           disarm.index("fman_pcd_fe_retire_punt(")))
    # A single BSY zero on an enabled port is no drain proof: retirement needs a
    # completed SYNC issued after the port is verified detached.
    for source in (pcd, kg):
        assert "fman_port_wait_rx_idle" not in source
    retire = pcd.split("int fman_pcd_fe_retire_punt(", 1)[1].split("\n}", 1)[0]
    assert (retire.index("err = fman_pcd_fe_teardown_sync(pcd);")
            < retire.index("fman_pcd_plcr_destroy_punt("))
    release = pcd.split("void fman_pcd_release(", 1)[1].split("\n}", 1)[0]
    drain = release.index("err = fman_pcd_fe_port_drain(pcd);")
    drain_failure = release.index("if (err) {", drain)
    retain_pcd = release.index("return;", drain_failure)
    destroy_profiles = release.index("fman_pcd_plcr_destroy_all(pcd);")
    assert drain < drain_failure < retain_pcd < destroy_profiles
    check_fman_release_lifecycle(root)


def check_fman_release_lifecycle(root: Path):
    fman_dir = root / "drivers/net/ethernet/freescale/fman"
    fman = (fman_dir / "fman.c").read_text()
    driver = fman.split("static struct platform_driver fman_driver = {", 1)[1]
    driver = driver.split("\n};", 1)[0]
    assert "F-278: no sysfs unbind" in driver
    assert ".suppress_bind_attrs = true," in driver

    probe = fman.split("static int fman_probe(", 1)[1]
    probe = probe.split("\nstatic const struct of_device_id fman_match[]", 1)[0]
    action = probe.index("devm_add_action_or_reset(dev,")
    assert probe.index("fman_pcd_init(fman)") < action
    after_action = probe[action:]
    assert after_action.count("return ") == 1
    assert after_action.count("return 0;") == 1
    assert "goto " not in after_action

    caller_sites = []
    for source in (root / "drivers").rglob("*.c"):
        text = re.sub(r"/\*.*?\*/|//[^\n]*", "", source.read_text(), flags=re.DOTALL)
        caller_sites.extend(
            source.relative_to(root).as_posix()
            for _ in re.finditer(r"\bfman_pcd_release\s*\(", text)
        )
    assert sorted(caller_sites) == [
        "drivers/net/ethernet/freescale/fman/fman.c",
        "drivers/net/ethernet/freescale/fman/fman_pcd.c",
    ]

    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    config_guard = (ROOT / "kernel/common/scripts/check-fman-config.sh").read_text()
    assert "# CONFIG_OF_OVERLAY is not set" in config_guard
    assert setup.index("check-fman-config.sh") < setup.index("F_278.py")
    assert setup.index("F_278.py") < setup.index("F_352.py")
    assert (
        'if [ -f drivers/net/ethernet/freescale/fman/fman.c ]; then\n'
        '    python3 "${GITHUB_WORKSPACE}/bin/kernel-fixups/F_278.py"'
    ) not in setup

    config = root / ".config"
    if config.is_file():
        config_text = config.read_text()
        assert "CONFIG_FSL_FMAN=y" in config_text
        assert "CONFIG_FSL_DPAA=y" in config_text
        assert "# CONFIG_OF_OVERLAY is not set" in config_text


def test_reserved_profile_range_and_pcd_api_contract():
    check_reserved_profile_range_and_pcd_api_contract()


def test_fman_release_lifecycle_invariant_is_applied(tmp_path):
    from test_f344_sec_policer import _base_tree

    base = _base_tree()
    relative_paths = (
        "drivers/net/ethernet/freescale/fman/fman.c",
        "drivers/net/ethernet/freescale/fman/fman_pcd.c",
    )
    for relative in relative_paths:
        source = base / relative
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source.read_text())
    fixup_tree = ast.parse((ROOT / "bin/kernel-fixups/F_278.py").read_text())
    fixup_constants = {
        assignment.targets[0].id: ast.literal_eval(assignment.value)
        for assignment in fixup_tree.body
        if isinstance(assignment, ast.Assign)
        and len(assignment.targets) == 1
        and isinstance(assignment.targets[0], ast.Name)
        and assignment.targets[0].id in {"OLD", "NEW"}
    }
    fman_file = tmp_path / relative_paths[0]
    fman_source = fman_file.read_text()
    assert fman_source.count(fixup_constants["NEW"]) == 1
    fman_file.write_text(fman_source.replace(
        fixup_constants["NEW"], fixup_constants["OLD"], 1
    ))
    subprocess.run(
        [sys.executable, str(ROOT / "bin/kernel-fixups/F_278.py")],
        cwd=tmp_path,
        check=True,
    )
    check_fman_release_lifecycle(tmp_path)
    subprocess.run(
        [sys.executable, str(ROOT / "bin/kernel-fixups/F_278.py")],
        cwd=tmp_path,
        check=True,
    )
    rogue_caller = tmp_path / "drivers/test/unexpected.c"
    rogue_caller.parent.mkdir(parents=True)
    rogue_caller.write_text(
        "int unexpected(void) { return fman_pcd_release(NULL); }\n"
    )
    try:
        check_fman_release_lifecycle(tmp_path)
    except AssertionError:
        pass
    else:
        raise AssertionError("assigned fman_pcd_release caller was not detected")
    rogue_caller.unlink()

    fman_file.write_text(fman_file.read_text().replace(
        "fman_pcd_init(fman)", "fman_pcd_init_missing(fman)", 1
    ))
    rejected = subprocess.run(
        [sys.executable, str(ROOT / "bin/kernel-fixups/F_278.py")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert rejected.returncode != 0
    assert "PCD devres action must follow PCD initialization" in rejected.stdout


def check_fdo_integration():
    fdo_hw = (ROOT / "kernel/fdo/oot-modules/fdo/fdo_hw.c").read_text()

    assert "static bool fdo_punt_rate_enable;" in fdo_hw
    enable_setter = re.search(
        r"static int fdo_punt_rate_enable_set\(.*?^\}",
        fdo_hw,
        re.DOTALL | re.MULTILINE,
    )
    assert enable_setter
    assert "if (requested)\n\t\treturn -EOPNOTSUPP;" in enable_setter.group(0)
    assert "fdo_hw_fe_engage_locked(h, p, profile)" in fdo_hw
    assert "fdo_hw_fe_engage_locked(h, p, FMAN_PCD_FE_PROFILE_ROUTED)" in fdo_hw
    assert "fman_pcd_fe_engage_routed_punt" in fdo_hw
    assert "fman_pcd_fe_set_miss_plcr" not in fdo_hw
    assert "fman_pcd_fe_punt_read_counters" in fdo_hw
    assert "module_param_cb(punt_rate_stats" in fdo_hw


def test_fdo_punt_policer_is_opt_in_and_counted():
    check_fdo_integration()


PUNT_PARAMS_HARNESS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
typedef unsigned int u32;
#define FDO_SEC_PLCR_RATE_MIN 1U
#define FDO_SEC_PLCR_RATE_MAX 14880952U
#define FDO_SEC_PLCR_BURST_MIN 1U
#define FDO_SEC_PLCR_BURST_MAX 2048U
static int warned;
#define fdo_pr_warn(...) (warned++, printf(__VA_ARGS__))
%s
static bool run(bool on, u32 cir, u32 pir, u32 cbs, u32 pbs)
{
	fdo_punt_rate_validate = on;
	fdo_punt_rate_cir = cir; fdo_punt_rate_pir = pir;
	fdo_punt_rate_cbs = cbs; fdo_punt_rate_pbs = pbs;
	warned = 0;
	fdo_punt_rate_params_init();
	assert(warned == on);
	return fdo_punt_rate_validate;
}
int main(void)
{
	assert(!fdo_punt_rate_enable && !fdo_punt_rate_validate);
	assert(fdo_punt_rate_pir == 195312 && fdo_punt_rate_cir == 97656);
	assert(fdo_punt_rate_cbs == 1024 && fdo_punt_rate_pbs == 2048);
	assert(run(true, 97656, 195312, 1024, 2048));
	assert(run(true, 2, 2, 1, 2));
	assert(!run(false, 97656, 195312, 1024, 2048));
	assert(!run(true, 0, 2, 1, 2));
	assert(!run(true, 3, 2, 1, 2));
	assert(!run(true, 2, 14880953, 1, 2));
	assert(!run(true, 2, 2, 0, 2));
	assert(!run(true, 2, 2, 1, 0));
	assert(!run(true, 2, 2, 1, 2049));
	assert(!run(true, 2, 2, 2049, 2));
	return 0;
}
"""


def test_punt_validation_switch_is_load_time_and_checked(tmp_path):
    fdo_hw = (ROOT / "kernel/fdo/oot-modules/fdo/fdo_hw.c").read_text()
    assert "module_param_named(punt_rate_validate, fdo_punt_rate_validate, bool, 0444);" in fdo_hw
    init = fdo_hw[fdo_hw.index("int fdo_hw_init(void)\n{"):]
    assert init.index("fdo_punt_rate_params_init();") < init.index("fdo_hw_pcd_bringup();")

    variables = re.findall(r"^static (?:bool|unsigned int) fdo_punt_rate_\w+(?: = \d+)?;$", fdo_hw, re.M)
    assert len(variables) == 6
    checker = re.search(r"^static void fdo_punt_rate_params_init\(void\)\n\{.*?^\}", fdo_hw, re.S | re.M)
    assert checker
    source = tmp_path / "punt.c"
    source.write_text(PUNT_PARAMS_HARNESS.replace("%s", "\n".join([*variables, checker.group(0)])))
    subprocess.run(["cc", "-Wall", "-Werror", "-o", str(tmp_path / "punt"), str(source)], check=True)
    subprocess.run([str(tmp_path / "punt")], check=True)


def test_f352_fixup_applies_after_f344(tmp_path):
    from test_f344_sec_policer import _stage_patched_tree, check_plcr_behavior

    tree = _stage_patched_tree(tmp_path)
    subprocess.run(
        [sys.executable, str(ROOT / "bin/kernel-fixups/F_352.py")],
        cwd=tree,
        check=True,
    )
    check_generated_sources(tree)
    check_plcr_behavior(tree, tmp_path)


def main(argv: list[str]) -> int:
    check_reserved_profile_range_and_pcd_api_contract()
    check_fdo_integration()
    if len(argv) == 2:
        root = Path(argv[1])
        check_generated_sources(root)
        from test_f344_sec_policer import check_plcr_behavior

        with tempfile.TemporaryDirectory() as temp_dir:
            check_plcr_behavior(root, Path(temp_dir))
    elif len(argv) != 1:
        print(f"usage: {argv[0]} [kernel-tree]", file=sys.stderr)
        return 2
    print("PASS test_f352_punt_plcr")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
