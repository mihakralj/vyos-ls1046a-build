"""Host tests for the no-pin versions.lock resolver and sync-kernel-version.sh."""

import os
import re
from pathlib import Path
import subprocess

import pytest
import yaml

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SYNC_SCRIPT = ROOT / "kernel/common/scripts/sync-kernel-version.sh"
VERSIONS_LOCK = ROOT / "versions.lock"
AUTO_BUILD_YML = ROOT / ".github/workflows/auto-build.yml"
PATCH_ROT_YML = ROOT / ".github/workflows/patch-rot-check.yml"

# Every resolver input supplied, so the tests never touch the network.
OFFLINE = {
    "VYOS_BUILD_COMMIT": "0" * 40,
    "STRONGSWAN_TAG": "debian/6.2.0-2",
    "STRONGSWAN_COMMIT": "1" * 40,
    "OPENSSH_COMMIT": "2" * 40,
    "OPENSSH_DEB_VER": "1:10.6p2-1",
    "WIREGUARD_TOOLS_TAG": "debian/1.0.20260223-2",
    "WIREGUARD_TOOLS_COMMIT": "3" * 40,
}
RESOLVED = set(OFFLINE) | {
    "KERNEL_VERSION", "KERNEL_SERIES", "KERNEL_REVISION", "VYOS_BUILD_REF",
    "VYOS1X_REF", "STRONGSWAN_PKG_VER", "OPENSSH_PKG_VER",
    "WIREGUARD_TOOLS_PKG_VER", "DEBIAN_DIST", "ARCH",
}


def _env(extra):
    env = {k: v for k, v in os.environ.items() if k not in RESOLVED}
    env.update(OFFLINE)
    env.update(extra)
    return env


def _run_sync(*args, **extra):
    return subprocess.run(
        ["bash", str(SYNC_SCRIPT), *args],
        capture_output=True, text=True, env=_env(extra), timeout=30,
    )


@pytest.mark.parametrize(
    "version,series",
    [("7.4-rc6", "7.4"), ("7.4", "7.4"), ("7.4.2", "7.4")],
)
def test_env_kernel_version_wins_and_derives_series(version, series):
    res = _run_sync(KERNEL_VERSION=version)
    assert res.returncode == 0, res.stderr
    assert f"KERNEL_VERSION={version}\n" in res.stdout
    assert f"KERNEL_SERIES={series}\n" in res.stdout
    assert "KERNEL_REVISION=1\n" in res.stdout
    assert "SOURCE=env\n" in res.stdout


def test_invalid_kernel_version_fails():
    res = _run_sync(KERNEL_VERSION="7.4-banana")
    assert res.returncode != 0
    assert "invalid KERNEL_VERSION" in res.stderr


@pytest.mark.parametrize("flag", ["--check", "--update"])
def test_pin_maintenance_flags_are_gone(flag):
    assert _run_sync(flag, KERNEL_VERSION="7.4").returncode == 2


def test_resolver_derives_package_versions_and_defaults():
    res = subprocess.run(
        ["bash", "-c", f'. "{VERSIONS_LOCK}" && printf "%s|%s|%s|%s|%s|%s|%s\\n" '
         '"$STRONGSWAN_PKG_VER" "$OPENSSH_PKG_VER" "$WIREGUARD_TOOLS_PKG_VER" '
         '"$VYOS_BUILD_REF" "$VYOS1X_REF" "$DEBIAN_DIST" "$KERNEL_SERIES"'],
        capture_output=True, text=True, env=_env({"KERNEL_VERSION": "7.4-rc6"}), timeout=30,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == (
        "6.2.0-2+vyos0|1:10.6p2-1+vyos0|1.0.20260223-2+vyos0|rolling|rolling|trixie|7.4"
    )


def test_versions_lock_contains_no_pins():
    pin = re.compile(r"\b[0-9a-f]{40}\b|\b\d+\.\d+\.\d+\b|debian/\d")
    for line in VERSIONS_LOCK.read_text().splitlines():
        if not line.lstrip().startswith("#"):
            assert not pin.search(line), line


def test_common_sh_exports_kernel_triplet():
    res = subprocess.run(
        ["bash", "-c", f'BC_QUIET=1 . "{ROOT}/bin/common.sh" && '
         'printf "%s:%s:%s\\n" "$KERNEL_VERSION" "$KERNEL_SERIES" "$KERNEL_REVISION"'],
        capture_output=True, text=True, env=_env({"KERNEL_VERSION": "7.4-rc6"}), timeout=30,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "7.4-rc6:7.4:1"


def test_ci_never_writes_back_a_pin():
    assert not (ROOT / ".github/workflows/sync-versions-lock.yml").exists()
    text = AUTO_BUILD_YML.read_text()
    assert "sync-kernel-version.sh --update" not in text
    wf = yaml.safe_load(text)
    for step in wf["jobs"]["publish"]["steps"]:
        assert "versions.lock" not in str(step.get("with", {}).get("file_pattern", ""))
    on_block = wf.get("on") or wf.get(True)
    assert "workflow_dispatch" not in on_block


def test_patch_rot_gates_rolling_without_pins():
    text = PATCH_ROT_YML.read_text()
    assert "VYOS1X_COMMIT=" not in text
    assert "vyos-1x.git rolling" in text and "vyos-build.git rolling" in text


def test_vyos1x_resolved_from_rolling():
    text = (ROOT / "bin/ci-setup-vyos1x.sh").read_text()
    assert "VYOS1X_COMMIT=$(git ls-remote" in text
    assert "VYOS1X_COMMIT_DATE=" not in text
