"""bin/clone-kernel.sh must end at the requested tag or fail."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STABLE = "https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def kernel(tmp_path):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-q")
    for version in ("6.18.1", "6.18.2"):
        (upstream / "Makefile").write_text(version)
        git(upstream, "add", "Makefile")
        git(upstream, "commit", "-q", "-m", version)
        git(upstream, "tag", f"v{version}")

    def clone(version):
        env = {**os.environ, "HOME": str(tmp_path), "GITHUB_WORKSPACE": str(tmp_path / "ws"),
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.file://{upstream}.insteadOf",
               "GIT_CONFIG_VALUE_0": STABLE}
        return subprocess.run(["bash", str(ROOT / "bin/clone-kernel.sh"), version], env=env,
                              capture_output=True, text=True, timeout=60, check=False)

    clone.cache = tmp_path / "kernel-git-cache/linux"
    return clone


def test_update_moves_the_cache_to_the_tag(kernel):
    for version in ("6.18.1", "6.18.2"):
        result = kernel(version)
        assert result.returncode == 0, result.stderr
        assert (kernel.cache / "Makefile").read_text() == version


@pytest.mark.parametrize("damage", ["index.lock", "HEAD"])
def test_damaged_cache_is_cloned_again(kernel, damage):
    assert kernel("6.18.1").returncode == 0
    inode = kernel.cache.stat().st_ino
    (kernel.cache / ".git" / damage).write_text("")
    result = kernel("6.18.2")
    assert result.returncode == 0, result.stderr
    assert (kernel.cache / "Makefile").read_text() == "6.18.2"
    # The directory can be a mount point, so it is emptied and not replaced.
    assert kernel.cache.stat().st_ino == inode


def test_unavailable_tag_fails_and_keeps_the_cache(kernel):
    assert kernel("6.18.1").returncode == 0
    assert kernel("6.18.9").returncode != 0
    assert (kernel.cache / "Makefile").read_text() == "6.18.1"
