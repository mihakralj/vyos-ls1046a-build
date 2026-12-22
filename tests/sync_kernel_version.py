"""Host tests for Trixie's dynamic build input resolvers."""

import os
import re
import importlib.util
from pathlib import Path
import subprocess

import pytest
import yaml

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SYNC_SCRIPT = ROOT / "kernel/common/scripts/sync-kernel-version.sh"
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


def test_resolved_kernel_version_does_not_require_lock(tmp_path):
    res = _run_sync(KERNEL_VERSION="7.4-rc6", VERSIONS_LOCK=str(tmp_path / "missing"))
    assert res.returncode == 0, res.stderr
    assert "KERNEL_VERSION=7.4-rc6\n" in res.stdout
    assert "KERNEL_SERIES=7.4\n" in res.stdout
    assert "KERNEL_REVISION=1\n" in res.stdout


def test_missing_kernel_input_resolves_latest_without_lock(tmp_path):
    python = tmp_path / "python3"
    python.write_text('#!/bin/sh\nprintf "7.5-rc2\\n"\n')
    python.chmod(0o755)
    res = _run_sync(VERSIONS_LOCK=str(tmp_path / "missing"),
                    PATH=f"{tmp_path}:{os.environ['PATH']}")
    assert res.returncode == 0, res.stderr
    assert "KERNEL_VERSION=7.5-rc2\n" in res.stdout
    assert "KERNEL_SERIES=7.5\n" in res.stdout
    assert "SOURCE=kernel.org\n" in res.stdout


def test_missing_kernel_input_fails_when_resolution_fails(tmp_path):
    python = tmp_path / "python3"
    python.write_text("#!/bin/sh\nexit 1\n")
    python.chmod(0o755)
    res = _run_sync(VERSIONS_LOCK=str(tmp_path / "missing"),
                    PATH=f"{tmp_path}:{os.environ['PATH']}")
    assert res.returncode != 0
    assert "cannot resolve latest kernel version" in res.stderr


@pytest.mark.parametrize("flag", ["--check", "--update"])
def test_pin_maintenance_flags_are_gone(flag):
    assert _run_sync(flag, KERNEL_VERSION="7.4").returncode == 2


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
    # Guardrail: auto-build.yml stays reusable-only
    on_block = wf.get("on") or wf.get(True)
    assert "workflow_dispatch" not in on_block


def test_patch_rot_gates_rolling_without_pins():
    text = PATCH_ROT_YML.read_text()
    assert "VYOS1X_COMMIT=" not in text
    assert "vyos-1x.git rolling" in text and "vyos-build.git rolling" in text


def test_vyos1x_resolved_from_rolling(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "trixie_inputs", ROOT / "bin/ci-resolve-trixie-inputs.py"
    )
    resolver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resolver)
    calls = []

    def fake_refs(repo, ref):
        calls.append((repo, ref))
        return {ref: "a" * 40}

    monkeypatch.setattr(resolver, "git_refs", fake_refs)
    assert resolver.rolling_commit("vyos-1x") == "a" * 40
    assert calls == [("https://github.com/vyos/vyos-1x.git", "refs/heads/rolling")]


@pytest.mark.parametrize("requested", [None, "d" * 40, "rolling"])
def test_optional_vpp_source_is_resolved_once(monkeypatch, requested):
    spec = importlib.util.spec_from_file_location(
        "trixie_vpp_inputs", ROOT / "bin/ci-resolve-trixie-inputs.py"
    )
    resolver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resolver)
    monkeypatch.setenv("BUILD_VPP_2610", "1")
    if requested is None:
        monkeypatch.delenv("VPP_COMMIT", raising=False)
    else:
        monkeypatch.setenv("VPP_COMMIT", requested)
    monkeypatch.delenv("VPP_REF", raising=False)
    monkeypatch.setattr(resolver, "kernel_version", lambda: "7.4")
    monkeypatch.setattr(resolver, "rolling_commit", lambda _: "a" * 40)
    monkeypatch.setattr(resolver, "debian_source", lambda _: ("debian/1-1", "b" * 40, "1-1"))
    calls = []

    def fake_refs(repo, ref):
        calls.append((repo, ref))
        return {ref: "c" * 40}

    monkeypatch.setattr(resolver, "git_refs", fake_refs)
    if requested == "rolling":
        with pytest.raises(ValueError, match="VPP_COMMIT"):
            resolver.resolve()
        assert calls == []
        return
    inputs = resolver.resolve()
    assert inputs["VPP_REF"] == "stable/2610"
    assert inputs["VPP_COMMIT"] == (requested or "c" * 40)
    assert calls == ([] if requested else [
        ("https://github.com/FDio/vpp.git", "refs/heads/stable/2610")
    ])
