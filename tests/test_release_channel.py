"""-rolling builds exactly upstream's versions; -trixie builds the newest.

versions.lock names the channel. On rolling, CI takes vyos-build and the kernel
from upstream's rolling branch at build time and builds none of its own
package versions.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))


def channel():
    out = subprocess.run(
        ["bash", "-c", '. ./versions.lock >/dev/null; echo "${RELEASE_CHANNEL:-trixie}"'],
        cwd=ROOT, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def test_versions_lock_names_a_channel():
    assert channel() in ("rolling", "trixie")


def test_build_version_carries_the_channel(tmp_path):
    out, env = tmp_path / "out", tmp_path / "env"
    subprocess.run(
        ["bash", "bin/ci-set-version.sh"], cwd=ROOT, check=True, capture_output=True,
        env={**os.environ, "GITHUB_OUTPUT": str(out), "GITHUB_ENV": str(env),
             "INPUT_BUILD_BY": "", "INPUT_BUILD_VERSION": "",
             "REPO_OWNER_ID": "1", "REPO_OWNER": "x"})
    assert re.search(rf"^build_version=\d{{4}}\.\d\d\.\d\d-\d{{4}}-{channel()}$",
                     out.read_text(), re.M)
    assert f"RELEASE_CHANNEL={channel()}\n" in env.read_text()


@pytest.mark.parametrize("release_channel", ["rolling", "trixie"])
def test_shared_release_stamp_carries_the_channel_and_fixed_timestamp(tmp_path, release_channel):
    out, env = tmp_path / "out", tmp_path / "env"
    (tmp_path / "versions.lock").write_text(
        f"RELEASE_CHANNEL={release_channel}\nexport RELEASE_CHANNEL\n"
    )
    subprocess.run(
        ["bash", str(ROOT / "bin/ci-set-version.sh")], cwd=tmp_path, check=True, capture_output=True,
        env={**os.environ, "GITHUB_OUTPUT": str(out), "GITHUB_ENV": str(env),
             "GITHUB_REF_NAME": release_channel, "INPUT_BUILD_BY": "",
             "INPUT_BUILD_VERSION": "2026.12.20-1957", "INPUT_PUBLISH": "false",
             "REPO_OWNER_ID": "1", "REPO_OWNER": "x"})
    assert f"build_version=2026.12.20-1957-{release_channel}" in out.read_text()
    assert "TIMESTAMP=2026-12-20T19:57:00Z" in out.read_text()
    assert "candidate_id=2026.12.20-1957" in out.read_text()


@pytest.mark.parametrize(
    ("build_version", "publish"),
    [
        ("2026.02.30-1957", "false"),
        ("2026.12.20-1957-rolling", "false"),
        ("2026.12.20-1957", "true"),
    ],
)
def test_shared_release_stamp_rejects_invalid_or_publishing_inputs(tmp_path, build_version, publish):
    env = {
        **os.environ,
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_ENV": str(tmp_path / "env"),
        "GITHUB_REF_NAME": channel(),
        "INPUT_BUILD_BY": "",
        "INPUT_BUILD_VERSION": build_version,
        "INPUT_PUBLISH": publish,
        "REPO_OWNER_ID": "1",
        "REPO_OWNER": "x",
    }
    result = subprocess.run(
        ["bash", "bin/ci-set-version.sh"], cwd=ROOT, env=env, capture_output=True, text=True,
        check=False,
    )
    assert result.returncode != 0


def test_shared_candidate_stamp_rejects_wrong_channel_branch(tmp_path):
    env = {
        **os.environ,
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GITHUB_ENV": str(tmp_path / "env"),
        "GITHUB_REF_NAME": "trixie" if channel() == "rolling" else "rolling",
        "INPUT_BUILD_BY": "",
        "INPUT_BUILD_VERSION": "2026.12.20-1957",
        "INPUT_PUBLISH": "false",
        "REPO_OWNER_ID": "1",
        "REPO_OWNER": "x",
    }
    result = subprocess.run(
        ["bash", "bin/ci-set-version.sh"], cwd=ROOT, env=env, capture_output=True, text=True,
        check=False,
    )
    assert result.returncode != 0


def test_legacy_main_publish_can_still_take_an_explicit_image_version(tmp_path):
    out = tmp_path / "out"
    subprocess.run(
        ["bash", "bin/ci-set-version.sh"], cwd=ROOT, check=True, capture_output=True,
        env={**os.environ, "GITHUB_OUTPUT": str(out), "GITHUB_ENV": str(tmp_path / "env"),
             "GITHUB_REF_NAME": "main", "INPUT_BUILD_BY": "", "INPUT_PUBLISH": "false",
             "INPUT_BUILD_VERSION": "2026.12.20-1957-rolling", "REPO_OWNER_ID": "1",
             "REPO_OWNER": "x"},
    )
    result = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert result["build_version"] == "2026.12.20-1957-rolling"
    assert result["candidate_id"] == ""


def test_rolling_checks_no_feed_pins():
    import importlib
    m = importlib.import_module("ci-verify-iso-manifest")
    pins = m.read_feed_pins(ROOT)
    assert (pins == {}) == (channel() == "rolling")


def test_rolling_carries_no_package_builds_of_its_own():
    s = (ROOT / "bin/ci-build-packages.sh").read_text()
    for pkg in ("strongswan", "openssh", "wireguard-tools", "squid"):
        assert f"ci-build-{pkg}.sh" not in s, pkg


def test_rolling_resolves_vyos_build_and_kernel_from_upstream():
    wf = (ROOT / ".github/workflows/auto-build.yml").read_text()
    assert "refs/heads/rolling" in wf
    assert "vyos_build_commit: ${{ steps.resolve_vyos_build_pin.outputs.vyos_build_commit }}" in wf
    assert "needs.build_iso.outputs.vyos_build_commit" in wf


def test_rolling_builds_vyos1x_rolling_head(monkeypatch):
    s = (ROOT / "bin/ci-setup-vyos1x.sh").read_text()
    assert "git ls-remote https://github.com/vyos/vyos-1x.git refs/heads/rolling" in s
    assert 'echo "VYOS1X_COMMIT=$VYOS1X_COMMIT" >> "${GITHUB_ENV:-/dev/null}"' in s
    # The manifest records the commit CI resolved, not the trixie pin.
    import importlib
    m = importlib.import_module("ci-verify-iso-manifest")
    monkeypatch.setenv("VYOS1X_COMMIT", "a" * 40)
    info = m._resolve_vyos1x_pin(ROOT)
    assert info["pinned_commit"] == "a" * 40 and "commit_date" not in info


@pytest.mark.host
def test_manifest_rejects_non_commit_vyos1x_pin(monkeypatch):
    import importlib
    m = importlib.import_module("ci-verify-iso-manifest")
    monkeypatch.setenv("VYOS1X_COMMIT", "rolling")
    with pytest.raises(SystemExit, match="VYOS1X_COMMIT"):
        m._resolve_vyos1x_pin(ROOT)


@pytest.mark.host
def test_manifest_git_workspace_is_not_a_command_argument(tmp_path, monkeypatch):
    import importlib
    m = importlib.import_module("ci-verify-iso-manifest")
    workspace = tmp_path / "build workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=workspace, check=True)
    run = subprocess.run

    def run_git(argv, *, cwd, **kwargs):
        assert argv == ["git", "rev-parse", "--show-toplevel"]
        return run(argv, cwd=cwd, **kwargs)

    monkeypatch.setattr(m.subprocess, "run", run_git)
    assert m._git_cmd(workspace, "rev-parse", "--show-toplevel") == str(workspace)


@pytest.mark.host
def test_manifest_rejects_prefix_outside_output_dir(tmp_path, capsys):
    import importlib
    m = importlib.import_module("ci-verify-iso-manifest")
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as exc:
        m.main(["--rootfs-dir", str(tmp_path), "--out-dir", str(out), "--prefix", "../report"])
    assert exc.value.code == 2
    assert "--prefix" in capsys.readouterr().err
    assert not out.exists()


def test_module_signing_key_survives_the_workspace_wipe():
    # The workflow deletes .git before checkout, which wipes the workspace; a key kept
    # only there was regenerated every run, so the kernel cache key never matched.
    script = (ROOT / 'bin/ci-build-packages.sh').read_text()
    assert 'ASK_KEY_STORE="${RUNNER_TOOL_CACHE:-/tmp}/ask-persistent-keys"' in script
    assert script.index('cp -p "$ASK_KEY_STORE/signing_key.pem"') < script.index('openssl req -new')


def test_rolling_drops_packages_left_by_a_trixie_build(tmp_path):
    # One checkout builds both branches, and vyos-build keeps untracked files.
    s = (ROOT / "bin/ci-build-packages.sh").read_text()
    start = s.index("### Leftovers of a trixie build")
    block = s[start:s.index("\n\n", start)]
    build = tmp_path / "vyos-build/scripts/package-build"
    stray = [build / "strongswan/squid_7.8_arm64.deb", build / "vyatta-cfg/vyatta-cfg_1_arm64.deb"]
    kept = [build / "strongswan/package.toml", build / "linux-kernel/linux-image-6.18_arm64.deb"]
    for f in stray + kept:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.touch()
    subprocess.run(["bash", "-euc", block], env={**os.environ, "GITHUB_WORKSPACE": str(tmp_path)}, check=True)
    assert [f for f in stray + kept if f.exists()] == kept
