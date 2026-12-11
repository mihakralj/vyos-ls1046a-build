"""/config moved between images that number vyattacfg differently
(Debian 12: 102, Debian 13: 101) gets its old group ID moved to vyattacfg."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "board/scripts/config-gid-repair"
GIDS = sorted(set(os.getgroups()) - {0})


def run(cfg, new):
    return subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True,
                          env={**os.environ, "CONFIG_DIR": str(cfg), "VYATTACFG_GID": str(new)})


@pytest.mark.skipif(len(GIDS) < 3, reason="needs three groups to own test files")
def test_old_vyattacfg_gid_moves_to_the_current_one(tmp_path):
    old, new, other = GIDS[:3]
    cfg = tmp_path / "config"
    (cfg / "auth").mkdir(parents=True)
    (cfg / "config.boot").write_text("x")
    (cfg / "user-file").write_text("y")
    for p in (cfg, cfg / "auth", cfg / "config.boot"):
        os.chown(p, -1, old)
    os.chown(cfg / "user-file", -1, other)
    os.symlink("config.boot", cfg / "link")
    os.chown(cfg / "link", -1, old, follow_symlinks=False)

    r = run(cfg, new)
    assert r.returncode == 0, r.stderr
    for p in (cfg, cfg / "auth", cfg / "config.boot"):
        assert p.stat().st_gid == new, p
    assert os.lstat(cfg / "link").st_gid == new
    assert (cfg / "user-file").stat().st_gid == other

    assert run(cfg, new).returncode == 0  # nothing left to change


def test_matching_gid_changes_nothing(tmp_path):
    cfg = tmp_path / "config"
    cfg.mkdir()
    r = run(cfg, cfg.stat().st_gid)
    assert r.returncode == 0 and r.stdout == ""
