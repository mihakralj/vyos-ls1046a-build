"""Host regression for the GitHub Actions chroot shell's working directory."""

import os
from pathlib import Path
import re
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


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
