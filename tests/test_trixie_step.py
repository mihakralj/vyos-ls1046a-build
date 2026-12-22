"""Host regression for the GitHub Actions chroot shell's working directory."""

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_trixie_has_no_versions_lock():
    assert not (ROOT / "versions.lock").exists()


def test_local_build_resolves_inputs_before_using_them():
    script = (ROOT / "bin/local-build.sh").read_text()
    resolve = script.index('step "Resolve current trixie source inputs"')
    assert resolve < script.index('step "Clone vyos-build')
    assert resolve < script.index('step "Setup vyos-1x patches"')
    assert 'git -C vyos-build checkout --detach "$VYOS_BUILD_COMMIT"' in script


def test_pinned_verification_resolves_inputs_before_assembly():
    workflow = (ROOT / ".github/workflows/verify-assembled.yml").read_text()
    resolve = workflow.index("name: Resolve pinned trixie source inputs")
    assert resolve < workflow.index("name: Assemble final post-patch sources")
    assert "python3 bin/ci-resolve-trixie-inputs.py" in workflow[resolve:]


@pytest.mark.parametrize("fail", [False, True])
def test_step_enters_workspace_and_preserves_exit_status(tmp_path, fail):
    workspace = tmp_path / "workspace with spaces"
    workspace.mkdir()
    (workspace / "marker").write_text("workspace\n")
    step = tmp_path / "step with spaces.sh"
    step.write_text('test "$(cat marker)" = workspace\n' + ("false\n" if fail else ""))
    tools = tmp_path / "tools"
    tools.mkdir()
    chroot = tools / "chroot"
    chroot.write_text('#!/bin/bash\nshift\ncd /\nexec "$@"\n')
    chroot.chmod(0o755)
    env = dict(os.environ, GITHUB_WORKSPACE=str(workspace),
               PATH=f"{tools}:{os.environ['PATH']}")
    result = subprocess.run(
        ["bash", str(ROOT / "bin/ci-run-trixie-step.sh"), str(step)],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == (1 if fail else 0), result.stderr


def test_module_xz_uses_kernel_compatible_options():
    # Trixie's kmod lets the kernel unpack .ko.xz, and the kernel's xz decoder
    # rejects xz's default CRC64 streams: "decompression failed with status 6".
    bad = []
    for script in sorted((ROOT / "bin").glob("*.sh")):
        for n, line in enumerate(script.read_text().splitlines(), 1):
            cmd = line.split("#", 1)[0].strip()
            if re.match(r"xz\b", cmd) and not re.search(r"\s-(d|-decompress|l|-list|t|-test)\b", cmd):
                if "--check=crc32" not in cmd or "--lzma2=dict=1MiB" not in cmd:
                    bad.append(f"{script.name}:{n}: {cmd}")
    assert bad == []


def test_strongswan_keeps_the_vici_socket_where_vyos_looks():
    # Debian 6.2.0-2 moved piddir to /run/strongswan; VyOS connects to /var/run/charon.vici.
    patches = sorted((ROOT / 'data/strongswan-patches').glob('*.patch'))
    assert any('+\t\t--with-piddir=/run \\\n' in p.read_text() for p in patches)
    assert 'unix:///run/charon.vici' in (ROOT / 'bin/ci-build-strongswan.sh').read_text()


def test_module_signing_key_survives_the_workspace_wipe():
    # The workflow deletes .git before checkout, which wipes the workspace; a key kept
    # only there was regenerated every run, so the kernel cache key never matched.
    script = (ROOT / 'bin/ci-build-packages.sh').read_text()
    assert 'ASK_KEY_STORE="${RUNNER_TOOL_CACHE:-/tmp}/ask-persistent-keys"' in script
    assert script.index('cp -p "$ASK_KEY_STORE/signing_key.pem"') < script.index('openssl req -new')


@pytest.mark.parametrize(
    "script,inputs,marker",
    [
        ("ci-build-openssh.sh", {
            "OPENSSH_COMMIT": "a" * 40, "OPENSSH_DEB_VER": "1.0-1",
            "OPENSSH_PKG_VER": "1.0-1+vyos0",
        }, "TEST_INPUTS_ACCEPTED"),
        ("ci-build-strongswan.sh", {
            "STRONGSWAN_TAG": "debian/1.0-1", "STRONGSWAN_COMMIT": "b" * 40,
            "STRONGSWAN_PKG_VER": "1.0-1+vyos0",
        }, "TEST_INPUTS_ACCEPTED"),
        ("ci-build-wireguard-tools.sh", {
            "WIREGUARD_TOOLS_TAG": "debian/1.0-1",
            "WIREGUARD_TOOLS_COMMIT": "c" * 40,
            "WIREGUARD_TOOLS_PKG_VER": "1.0-1+vyos0",
        }, "TEST_INPUTS_ACCEPTED"),
        ("ci-build-vpp.sh", {"VPP_COMMIT": "d" * 40}, "vpp-2610-patches missing"),
    ],
)
def test_package_builders_accept_resolved_inputs_without_lock(
    tmp_path, monkeypatch, script, inputs, marker
):
    tools = tmp_path / "tools"
    tools.mkdir()
    for command in ("nproc", "sha256sum"):
        stub = tools / command
        stub.write_text('#!/bin/sh\necho TEST_INPUTS_ACCEPTED >&2\nexit 91\n')
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    for name, value in inputs.items():
        monkeypatch.setenv(name, value)
    result = subprocess.run(
        ["bash", str(ROOT / "bin" / script), str(tmp_path / "dest")],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert marker in result.stderr
    missing = next(iter(inputs))
    monkeypatch.delenv(missing)
    result = subprocess.run(
        ["bash", str(ROOT / "bin" / script), str(tmp_path / "dest")],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert missing in result.stderr


@pytest.mark.parametrize("commit", ["e" * 40, "rolling"])
def test_vyos1x_setup_uses_resolved_commit_without_lock(tmp_path, commit):
    data = tmp_path / "data"
    data.mkdir()
    (data / "vyos-1x-001.patch").write_text("test patch\n")
    (data / "reftree.cache").write_text("test cache\n")
    (data / "vyos-1x-files").mkdir()
    env = dict(os.environ, GITHUB_WORKSPACE=str(tmp_path), MOK_KEY="",
               MINISIGN_PRIVATE_KEY="", VYOS1X_COMMIT=commit)
    result = subprocess.run(
        ["bash", str(ROOT / "bin/ci-setup-vyos1x.sh")],
        env=env, capture_output=True, text=True, timeout=10,
    )
    if commit == "rolling":
        assert result.returncode != 0
        assert "VYOS1X_COMMIT must be a full commit SHA" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        package = tmp_path / "vyos-build/scripts/package-build/vyos-1x/package.toml"
        assert f'commit_id = "{commit}"' in package.read_text()


def test_pinned_assembly_accepts_resolved_inputs_without_lock(tmp_path):
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    scripts = repo / "kernel/common/scripts"
    scripts.mkdir(parents=True)
    shutil.copy(ROOT / "bin/assemble-sources.sh", repo / "bin")
    shutil.copy(ROOT / "kernel/common/scripts/sync-kernel-version.sh", scripts)
    tools = tmp_path / "tools"
    tools.mkdir()
    git = tools / "git"
    git.write_text('#!/bin/sh\necho ASSEMBLY_REACHED >&2\nexit 91\n')
    git.chmod(0o755)
    env = dict(os.environ, KERNEL_VERSION="7.4-rc6", VYOS_BUILD_COMMIT="a" * 40,
               VYOS1X_COMMIT="b" * 40, VERIFY_CACHE_DIR=str(tmp_path / "cache"),
               PATH=f"{tools}:{os.environ['PATH']}")
    env.pop("VERSIONS_LOCK", None)
    result = subprocess.run(
        ["bash", str(repo / "bin/assemble-sources.sh"), "--pinned",
         "--out", str(tmp_path / "output")],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert "ASSEMBLY_REACHED" in result.stderr


def test_clone_kernel_uses_resolved_version_without_lock(tmp_path):
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "bin/clone-kernel.sh", repo / "bin")
    tools = tmp_path / "tools"
    tools.mkdir()
    git = tools / "git"
    git.write_text('#!/bin/sh\nprintf "GIT_ARGS=%s\\n" "$*" >&2\nexit 91\n')
    git.chmod(0o755)
    env = dict(os.environ, KERNEL_VERSION="7.4-rc6", HOME=str(tmp_path),
               PATH=f"{tools}:{os.environ['PATH']}")
    result = subprocess.run(
        ["bash", str(repo / "bin/clone-kernel.sh")],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert "--branch v7.4-rc6" in result.stderr


def test_snapshot_mirrors_are_exported_without_lock(tmp_path):
    env_file = tmp_path / "github-env"
    output_file = tmp_path / "github-output"
    env = dict(os.environ, GITHUB_ENV=str(env_file), GITHUB_OUTPUT=str(output_file),
               INPUT_BUILD_BY="", INPUT_BUILD_VERSION="", REPO_OWNER_ID="1",
               REPO_OWNER="test", GITHUB_REF_NAME="trixie",
               DEBIAN_SNAPSHOT="20261201T000000Z",
               DEBIAN_MIRROR="http://deb.debian.org/debian/",
               DEBIAN_SECURITY_MIRROR="http://deb.debian.org/debian-security")
    result = subprocess.run(
        ["bash", str(ROOT / "bin/ci-set-version.sh")],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    content = env_file.read_text()
    assert "DEBIAN_SNAPSHOT=20261201T000000Z\n" in content
    assert "DEBIAN_MIRROR=https://snapshot.debian.org/archive/debian/20261201T000000Z/\n" in content
    assert "DEBIAN_SECURITY_MIRROR=https://snapshot.debian.org/archive/debian-security/20261201T000000Z/\n" in content


@pytest.mark.parametrize(
    "version,url",
    [
        ("7.4-rc6", "https://cdn.kernel.org/pub/linux/kernel/v7.x/testing/linux-7.4-rc6.tar.xz"),
        ("7.4.2", "https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-7.4.2.tar.xz"),
    ],
)
def test_fetch_kernel_uses_correct_release_url(tmp_path, version, url):
    (tmp_path / "work").mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    curl = tools / "curl"
    curl.write_text('#!/bin/sh\nprintf "CURL_ARGS=%s\\n" "$*" >&2\nexit 91\n')
    curl.chmod(0o755)
    env = dict(os.environ, REPO_ROOT=str(tmp_path), PATH=f"{tools}:{os.environ['PATH']}")
    result = subprocess.run(
        ["bash", str(ROOT / "kernel/common/scripts/fetch-kernel.sh"), version],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert url in result.stderr
