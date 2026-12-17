"""Machine-readable canonical FDO namespace contract and verification gates.

Defines CONTRACT (the single source of truth for FDO module, Kconfig, UAPI, YNL,
package, helper, sysfs, autoload, snapshot, FMan owner, and exemption names)
and @pytest.mark.host tests validating the repository against it.

Supports FDO_CONTRACT_PHASE={1,2,3,4,5} (default "5" = full strict contract).
On the pre-rename tree (Phase 0), the default Phase 5 run must fail.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Dict, Tuple

import pytest

pytestmark = pytest.mark.host

REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class NamespaceContract:
    module: str
    kunit_module: str
    kconfig: Tuple[str, ...]
    package_prefix: str
    oot_dir: str
    uapi_header: str
    uapi_include: str
    uapi_header_rel: str
    uapi_guard: str
    ynl_spec: str
    installed_ynl_spec: str
    genl_family: str
    genl_version: int
    genl_mcgrps: Tuple[str, ...]
    driver_version_prefix: str
    helpers: Tuple[str, ...]
    compat_wrappers: Tuple[str, ...]
    sysfs_prefix: str
    autoload_conf: str
    autoload_hook: str
    snapshot_dir: str
    fman_owner_macro: str
    fman_owner_value: str
    exemptions: Dict[str, Tuple[str, ...]]


CONTRACT = NamespaceContract(
    module="fdo",
    kunit_module="fdo_kunit",
    kconfig=(
        "CONFIG_NET_FDO",
        "CONFIG_NET_FDO_DEBUG_FS",
        "CONFIG_NET_FDO_KUNIT_TEST",
    ),
    package_prefix="vyos-fdo-modules-",
    oot_dir="kernel/fdo/oot-modules/fdo",
    uapi_header="kernel/fdo/oot-modules/fdo/include/uapi/linux/fdo/fdo.h",
    uapi_include="#include <linux/fdo/fdo.h>",
    uapi_header_rel="linux/fdo/fdo.h",
    uapi_guard="_UAPI_LINUX_FDO_H",
    ynl_spec="kernel/fdo/uapi/fdo.yaml",
    installed_ynl_spec="/usr/share/ynl/specs/fdo.yaml",
    genl_family="fdo",
    genl_version=1,
    genl_mcgrps=("events", "flows", "sas"),
    driver_version_prefix="fdo ",
    helpers=("vyos-offload-fdo", "fdo-check", "fdo-ipfix-exporter"),
    compat_wrappers=("vyos-offload-ask", "ask-check", "ask-ipfix-exporter"),
    sysfs_prefix="/sys/module/fdo/parameters",
    autoload_conf="/etc/modules-load.d/fdo.conf",
    autoload_hook="data/hooks/97-fdo-modules.chroot",
    snapshot_dir="oot-kernel-snapshot",
    fman_owner_macro="FMAN_PCD_FE_OWNER_FDO",
    fman_owner_value="0x00U",
    exemptions={
        "nxp_mono_ask": (
            "build-ask-modules.sh",
            "build-ask-iptables.sh",
            "build-ask-ppp.sh",
            "ask_flowtable",
            "/proc/ASK",
            "/etc/ask",
            "specs/reference/nxp-ask-fmc/",
            "nxp-ask",
            "version-nxp.json",
        ),
        "imported_suites": (
            "tests/ask_orch/",
            "tests/askd_agent/",
            "tests/abi_snapshot.py",
        ),
        "frozen_patches": (
            "kernel/ask/patches/archive-*/",
            "kernel/common/patches/*",
        ),
        "vyos_migrations_and_upstream": (
            "36-to-37",
            "37-to-38",
            "006",
            "007",
            "039",
        ),
        "shared_trust": (
            "ask-persistent-keys",
        ),
        "legacy_chroot_guards": (
            "92-livescripts-defensive-mount-list.chroot",
            "96-enable-services.chroot",
            "00-pin-ask-kernel.pref.chroot",
        ),
    },
)


def _contract_phase() -> int:
    raw = os.environ.get("FDO_CONTRACT_PHASE", "5").strip()
    if raw not in {"1", "2", "3", "4", "5"}:
        raise ValueError(f"FDO_CONTRACT_PHASE must be 1..5, got {raw!r}")
    return int(raw)


def _read(rel: str) -> str:
    path = REPO_ROOT / rel
    assert path.is_file(), f"missing expected file: {rel}"
    return path.read_text(encoding="utf-8", errors="replace")


def _skip_below(min_phase: int) -> None:
    phase = _contract_phase()
    if phase < min_phase:
        pytest.skip(f"requires FDO_CONTRACT_PHASE >= {min_phase} (current={phase})")


def test_contract_structure_is_consistent():
    assert CONTRACT.module == "fdo"
    assert CONTRACT.kunit_module == "fdo_kunit"
    assert CONTRACT.kconfig == (
        "CONFIG_NET_FDO",
        "CONFIG_NET_FDO_DEBUG_FS",
        "CONFIG_NET_FDO_KUNIT_TEST",
    )
    assert CONTRACT.package_prefix == "vyos-fdo-modules-"
    assert CONTRACT.oot_dir == "kernel/fdo/oot-modules/fdo"
    assert CONTRACT.uapi_header == "kernel/fdo/oot-modules/fdo/include/uapi/linux/fdo/fdo.h"
    assert CONTRACT.ynl_spec == "kernel/fdo/uapi/fdo.yaml"
    assert CONTRACT.installed_ynl_spec == "/usr/share/ynl/specs/fdo.yaml"
    assert CONTRACT.genl_family == "fdo"
    assert CONTRACT.genl_version == 1
    assert CONTRACT.helpers == ("vyos-offload-fdo", "fdo-check", "fdo-ipfix-exporter")
    assert CONTRACT.compat_wrappers == ("vyos-offload-ask", "ask-check", "ask-ipfix-exporter")
    assert CONTRACT.sysfs_prefix == "/sys/module/fdo/parameters"
    assert CONTRACT.autoload_conf == "/etc/modules-load.d/fdo.conf"
    assert CONTRACT.autoload_hook == "data/hooks/97-fdo-modules.chroot"
    assert CONTRACT.snapshot_dir == "oot-kernel-snapshot"
    assert CONTRACT.fman_owner_macro == "FMAN_PCD_FE_OWNER_FDO"
    assert CONTRACT.fman_owner_value == "0x00U"

    flat_exemptions = {item for items in CONTRACT.exemptions.values() for item in items}
    for required in (
        "build-ask-modules.sh",
        "build-ask-iptables.sh",
        "build-ask-ppp.sh",
        "ask_flowtable",
        "/proc/ASK",
        "/etc/ask",
        "specs/reference/nxp-ask-fmc/",
        "nxp-ask",
        "version-nxp.json",
        "tests/ask_orch/",
        "tests/askd_agent/",
        "tests/abi_snapshot.py",
        "kernel/ask/patches/archive-*/",
        "kernel/common/patches/*",
        "36-to-37",
        "37-to-38",
        "006",
        "007",
        "039",
        "ask-persistent-keys",
        "92-livescripts-defensive-mount-list.chroot",
        "96-enable-services.chroot",
        "00-pin-ask-kernel.pref.chroot",
    ):
        assert required in flat_exemptions, f"missing exemption {required!r}"


def test_phase1_kernel_source_layout():
    _skip_below(1)
    oot = REPO_ROOT / CONTRACT.oot_dir
    assert oot.is_dir(), f"missing OOT dir: {CONTRACT.oot_dir}"
    for rel in (
        "Kconfig",
        "Kbuild",
        "Makefile",
        "ci-build.sh",
        "fdo_main.c",
        "fdo_genl.c",
        "fdo_hw.c",
        "fdo_flow.c",
        "fdo_flow_offload.c",
        "include/fdo_internal.h",
        "include/fdo_fman_caps.h",
        "fdo_trace.h",
        "tests/Kbuild",
        "tests/fdo_test_main.c",
        "tests/fdo_test_genl.c",
    ):
        assert (oot / rel).is_file(), f"missing Phase 1 file: {CONTRACT.oot_dir}/{rel}"

    for stale in (
        "kernel/ask/oot-modules",
        "kernel/ask/uapi",
        "kernel/ask/kernel-config",
        "kernel/ask/kasan-config",
        "kernel/ask/userspace",
    ):
        assert not (REPO_ROOT / stale).exists(), f"stale pre-rename path remains: {stale}"

    assert (REPO_ROOT / "kernel/fdo/kernel-config/90-kunit.config").is_file()
    assert (REPO_ROOT / "kernel/fdo/kasan-config/91-kasan.config").is_file()
    assert (REPO_ROOT / "kernel/ask/patches/README.md").is_file()


def test_phase2_module_kconfig_and_package():
    _skip_below(2)
    oot = CONTRACT.oot_dir
    kconfig = _read(f"{oot}/Kconfig")
    for sym in CONTRACT.kconfig:
        short = sym.removeprefix("CONFIG_")
        assert re.search(rf"^config\s+{re.escape(short)}\b", kconfig, re.M), short
    assert "config NET_ASK" not in kconfig

    kbuild = _read(f"{oot}/Kbuild")
    assert f"obj-$(CONFIG_NET_FDO) += {CONTRACT.module}.o" in kbuild
    assert f"{CONTRACT.module}-y :=" in kbuild
    assert "CONFIG_NET_FDO_DEBUG_FS" in kbuild
    assert "FDO_KUNIT_EXPORTS" in kbuild
    assert "obj-$(CONFIG_NET_FDO_KUNIT_TEST) += tests/" in kbuild
    assert "ask.o" not in kbuild
    assert "CONFIG_NET_ASK" not in kbuild

    tests_kbuild = _read(f"{oot}/tests/Kbuild")
    assert f"obj-$(CONFIG_NET_FDO_KUNIT_TEST) += {CONTRACT.kunit_module}.o" in tests_kbuild
    assert f"{CONTRACT.kunit_module}-y :=" in tests_kbuild
    assert "ask_kunit" not in tests_kbuild

    makefile = _read(f"{oot}/Makefile")
    assert "CONFIG_NET_FDO" in makefile
    assert "CONFIG_NET_ASK" not in makefile

    internal_h = _read(f"{oot}/include/fdo_internal.h")
    assert f'#define FDO_DRV_NAME\t\t"{CONTRACT.module}"' in internal_h or (
        f'FDO_DRV_NAME "{CONTRACT.module}"' in internal_h
        or re.search(rf'#define\s+FDO_DRV_NAME\s+"{CONTRACT.module}"', internal_h)
    )
    fdo_main = _read(f"{oot}/fdo_main.c")
    fdo_genl = _read(f"{oot}/fdo_genl.c")
    assert (
        f'"{CONTRACT.driver_version_prefix}"' in fdo_genl
        or f'"{CONTRACT.driver_version_prefix}"' in fdo_main
        or f'"{CONTRACT.driver_version_prefix}"' in internal_h
        or 'DRIVER_VERSION' in fdo_main
    )

    ci_build = _read(f"{oot}/ci-build.sh")
    assert f"{CONTRACT.package_prefix}${{KVER}}" in ci_build or (
        f"{CONTRACT.package_prefix}$KVER" in ci_build
    )
    assert "Conflicts: ask-modules-" in ci_build
    assert "Replaces: ask-modules-" in ci_build
    assert "Provides: ask-modules-" not in ci_build
    assert f"{CONTRACT.module}.ko" in ci_build
    assert f"{CONTRACT.kunit_module}.ko" in ci_build


def test_phase2_snapshot_and_ci_packages():
    _skip_below(2)
    for rel in (
        f"{CONTRACT.oot_dir}/ci-build.sh",
        "bin/ci-build-packages.sh",
        "bin/ci-build-oot-kmods.sh",
        "bin/ci-setup-kernel.sh",
    ):
        text = _read(rel)
        assert CONTRACT.snapshot_dir in text, f"{rel} missing {CONTRACT.snapshot_dir}"
        assert "ask-kernel-snapshot" not in text, f"{rel} still references ask-kernel-snapshot"

    assert CONTRACT.package_prefix in _read("bin/ci-pick-packages.sh")
    assert CONTRACT.package_prefix in _read("bin/ci-check-required-packages.sh")
    assert "fdo-mod" in _read("bin/local-build.sh")


def test_phase2_autoload_and_sysfs_writers():
    _skip_below(2)
    assert not (REPO_ROOT / "data/hooks/97-ask-modules.chroot").exists()
    hook = _read(CONTRACT.autoload_hook)
    assert CONTRACT.autoload_conf in hook
    assert "ask-modules-" in hook
    assert "/etc/modules-load.d/ask.conf" in hook
    assert f"extra/{CONTRACT.module}.ko" in hook

    setup_vyos = _read("bin/ci-setup-vyos-build.sh")
    assert CONTRACT.autoload_hook in setup_vyos
    assert "97-ask-modules.chroot" in setup_vyos  # explicit stale cleanup before lb build

    for rel in (
        "data/vyos-1x-055-firewall-hardware-offload-delay.patch",
        "data/vyos-1x-063-flowtable-min-packets.patch",
        "data/vyos-1x-files/src/op_mode/show_offload.py",
        "tests/ask_orch/lab.py",
    ):
        text = _read(rel)
        assert "/sys/module/fdo" in text, f"{rel} missing /sys/module/fdo"
        assert "/sys/module/ask" not in text, f"{rel} still reads/writes /sys/module/ask"


def test_phase2_helpers_and_fail_closed_compat_wrappers():
    _skip_below(2)
    for helper in CONTRACT.helpers:
        script_name = f"{helper}.py" if helper == "fdo-ipfix-exporter" else helper
        path = REPO_ROOT / "board/scripts" / script_name
        assert path.is_file(), f"missing canonical helper: {path}"
        assert not path.is_symlink(), f"helper must be a regular file: {path}"

    for wrapper, target in zip(CONTRACT.compat_wrappers, CONTRACT.helpers):
        wpath = REPO_ROOT / "board/scripts" / wrapper
        assert wpath.is_file(), f"missing compat wrapper: {wpath}"
        assert not wpath.is_symlink(), (
            f"compat wrapper {wpath} must be a regular script (vyos-build shutil.copytree fails on symlinks)"
        )
        content = wpath.read_text(encoding="utf-8")
        assert f"exec /usr/local/bin/{target}" in content, (
            f"{wrapper} must unconditionally exec /usr/local/bin/{target}"
        )

    offload_ask = _read("board/scripts/vyos-offload-ask")
    assert "/sys/module/ask" not in offload_ask, (
        "vyos-offload-ask must never check /sys/module/ask; it must delegate unconditionally"
    )
    assert re.search(r"exec\s+/usr/local/bin/vyos-offload-fdo\b", offload_ask)

    setup_vyos = _read("bin/ci-setup-vyos-build.sh")
    for name in (*CONTRACT.helpers, *CONTRACT.compat_wrappers):
        assert f"/usr/local/bin/{name}" in setup_vyos


def test_phase2_and_phase3_iso_manifest_contract():
    _skip_below(2)
    manifest = _read("bin/ci-verify-iso-manifest.py")
    assert CONTRACT.package_prefix in manifest
    assert f'"{CONTRACT.module}"' in manifest
    assert "etc/modules-load.d/fdo.conf" in manifest
    for helper in CONTRACT.helpers:
        assert f"usr/local/bin/{helper}" in manifest
    assert "ask-modules-" in manifest  # negative assertion
    assert "etc/modules-load.d/ask.conf" in manifest  # negative assertion

    if _contract_phase() >= 3:
        assert "usr/share/ynl/specs/fdo.yaml" in manifest
        assert "usr/share/ynl/specs/ask.yaml" in manifest  # negative assertion


def test_phase3_uapi_ynl_and_single_genl_family():
    _skip_below(3)
    assert not (REPO_ROOT / "kernel/fdo/oot-modules/fdo/include/uapi/linux/ask").exists()
    assert not (REPO_ROOT / "kernel/fdo/uapi/ask.yaml").exists()

    uapi = _read(CONTRACT.uapi_header)
    assert f"#ifndef {CONTRACT.uapi_guard}" in uapi
    assert f"#define {CONTRACT.uapi_guard}" in uapi
    assert f'#define FDO_GENL_NAME' in uapi and f'"{CONTRACT.genl_family}"' in uapi
    assert f"#define FDO_GENL_VERSION" in uapi and str(CONTRACT.genl_version) in uapi
    for mcgrp in CONTRACT.genl_mcgrps:
        assert f'"{mcgrp}"' in uapi

    for src in (REPO_ROOT / CONTRACT.oot_dir).rglob("*"):
        if src.is_file() and src.suffix in {".c", ".h"}:
            text = src.read_text(encoding="utf-8", errors="replace")
            assert "<linux/ask/ask.h>" not in text, f"{src} still includes <linux/ask/ask.h>"

    ynl = _read(CONTRACT.ynl_spec)
    assert re.search(rf"^name:\s*{re.escape(CONTRACT.genl_family)}\s*$", ynl, re.M)
    assert re.search(rf"^uapi-header:\s*{re.escape(CONTRACT.uapi_header_rel)}\s*$", ynl, re.M)
    assert "name-prefix: fdo-" in ynl
    assert re.search(r"name:\s*family-name\s*\n\s*value:\s*fdo\b", ynl)

    genl_c = _read(f"{CONTRACT.oot_dir}/fdo_genl.c")
    assert "FDO_GENL_NAME" in genl_c
    assert "ASK_GENL_NAME" not in genl_c
    assert "legacy_family" not in genl_c
    assert not re.search(r'\.name\s*=\s*"ask"', genl_c), "dual 'ask' genl family is forbidden"

    setup_vyos = _read("bin/ci-setup-vyos-build.sh")
    assert CONTRACT.ynl_spec in setup_vyos
    assert CONTRACT.installed_ynl_spec in setup_vyos
    assert "cp kernel/ask/uapi/ask.yaml" not in setup_vyos
    assert "cp kernel/fdo/uapi/ask.yaml" not in setup_vyos
    assert "/usr/share/ynl/specs/ask.yaml" in setup_vyos  # explicit rm -f cleanup

    hook = _read(CONTRACT.autoload_hook)
    assert "/usr/share/ynl/specs/ask.yaml" in hook

    for helper_rel in (
        "board/scripts/vyos-offload-fdo",
        "board/scripts/fdo-check",
        "board/scripts/fdo-ipfix-exporter.py",
        "board/scripts/caam-check",
    ):
        text = _read(helper_rel)
        assert "--family ask" not in text, f"{helper_rel} still passes --family ask"
        assert "/usr/share/ynl/specs/ask.yaml" not in text, f"{helper_rel} still uses ask.yaml"


def test_phase3_vyos_stack_and_preserved_migrations():
    _skip_below(3)
    assert (REPO_ROOT / "data/vyos-1x-files/python/vyos/fdo_inspection_guard.py").is_file()
    assert not (REPO_ROOT / "data/vyos-1x-files/python/vyos/ask_inspection_guard.py").exists()
    assert (REPO_ROOT / "data/vyos-1x-files/src/op_mode/show_fdo_offload.py").is_file()
    assert not (REPO_ROOT / "data/vyos-1x-files/src/op_mode/show_ask_offload.py").exists()

    for old_patch, new_patch in (
        ("031-offload-ask-cli.patch", "031-offload-fdo-cli.patch"),
        ("033-op-mode-ask-flows.patch", "033-op-mode-fdo-flows.patch"),
        ("036-ask-offload-mtu-guard.patch", "036-fdo-offload-mtu-guard.patch"),
        ("037-flowtable-ask-mtu-guard.patch", "037-flowtable-fdo-mtu-guard.patch"),
        ("044-offload-ask-vlan-cli.patch", "044-offload-fdo-vlan-cli.patch"),
    ):
        assert not (REPO_ROOT / "data" / f"vyos-1x-{old_patch}").exists()
        assert (REPO_ROOT / "data" / f"vyos-1x-{new_patch}").is_file()

    for preserved in (
        "data/vyos-1x-files/src/migration-scripts/interfaces/36-to-37",
        "data/vyos-1x-files/src/migration-scripts/interfaces/37-to-38",
        "data/vyos-1x-006-install-image-reserve-gap.patch",
        "data/vyos-1x-007-prefer-emmc-default.patch",
        "data/vyos-1x-039-offload-ask-to-family-migration.patch",
    ):
        assert (REPO_ROOT / preserved).is_file(), f"preserved file missing: {preserved}"


def test_phase4_fman_owner_macro():
    _skip_below(4)
    f280 = _read("bin/kernel-fixups/F_280.py")
    assert re.search(
        rf"#define\s+{re.escape(CONTRACT.fman_owner_macro)}\\t+{re.escape(CONTRACT.fman_owner_value)}",
        f280,
    ) or f"{CONTRACT.fman_owner_macro}" in f280 and CONTRACT.fman_owner_value in f280
    assert f"fman_pcd_fe_flow_del_owner" in f280 and CONTRACT.fman_owner_macro in f280

    for rel in (
        "bin/kernel-fixups/F_286.py",
        "bin/kernel-fixups/F_287.py",
        f"{CONTRACT.oot_dir}/fdo_hw.c",
        f"{CONTRACT.oot_dir}/fdo_flow_offload.c",
        f"{CONTRACT.oot_dir}/fdo_xfrm.c",
    ):
        text = _read(rel)
        assert CONTRACT.fman_owner_macro in text, f"{rel} missing {CONTRACT.fman_owner_macro}"
        assert "FMAN_PCD_FE_OWNER_ASK" not in text, f"{rel} still uses FMAN_PCD_FE_OWNER_ASK"


def test_phase5_tests_docs_and_exemptions():
    _skip_below(5)
    for rel in (
        "tests/fdo_offload.py",
        "tests/fdo_matrix_table.py",
        "tests/fdo_check_klog.py",
        "tests/vpp_fdo_mutex.py",
        "tests/test_fdo_steer.py",
        "tests/test_fdo_ctrl_wq.py",
        "tests/test_fdo_bridge_nf_guard.py",
        "bin/fdo-pcd-regdump.py",
        "bin/fdo-ladder-sampler.py",
        "bin/fdo-matrix-table.py",
        "bin/test-g10-ceetm-fdo.py",
        "bin/verify-fdo-flow-offload.sh",
        "plans/FDO-MASTER-PLAN.md",
        "specs/fdo-rewrite-spec.md",
        "arch/software-stack-fdo.md",
        "arch/nxp-ask-vs-fdo-module-comparison.md",
    ):
        assert (REPO_ROOT / rel).is_file(), f"missing Phase 5 renamed artifact: {rel}"

    assert (REPO_ROOT / "specs/reference/fdo-sp").is_dir()
    assert not (REPO_ROOT / "specs/reference/ask2-sp").exists()

    pyproject = _read("tests/pyproject.toml")
    assert '"fdo:' in pyproject
    bench = _read("tests/bench.json")
    assert '"kind": "fdo"' in bench

    plugin = _read("tests/ask_orch/pytest_plugin.py")
    assert "FDO_INCLUDE_NON_FDO" in plugin
    assert '"fdo"' in plugin

    # Preserved exemptions must remain intact
    for rel in (
        "kernel/common/scripts/build-ask-modules.sh",
        "kernel/common/scripts/build-ask-iptables.sh",
        "kernel/common/scripts/build-ask-ppp.sh",
        "tests/ask_orch/pytest_plugin.py",
        "tests/askd_agent/agent.py",
        "tests/abi_snapshot.py",
        "kernel/ask/patches/README.md",
        "specs/reference/nxp-ask-fmc/README.md",
        "version-nxp.json",
        "data/hooks/92-livescripts-defensive-mount-list.chroot",
        "data/hooks/96-enable-services.chroot",
    ):
        assert (REPO_ROOT / rel).is_file(), f"exempt artifact missing: {rel}"
    assert "ask-persistent-keys" in _read("bin/ci-build-packages.sh")
    assert "00-pin-ask-kernel.pref.chroot" in _read("bin/ci-setup-vyos-build.sh")
