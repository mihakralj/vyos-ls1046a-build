"""F-361 (W4-3): lab-only HC SYNC failure injection in fman_pcd_hc.c."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None

ROOT = Path(__file__).resolve().parents[1]
FILE = Path("drivers/net/ethernet/freescale/fman/fman_pcd_hc.c")
FIXUP = ROOT / "bin/kernel-fixups/F_361.py"


def check_patched_tree(tree: Path) -> None:
    text = (tree / FILE).read_text(encoding="utf-8")
    assert "F-361" in text
    assert "module_param_named(ehash_hc_sync_inject, ehash_hc_sync_inject, uint, 0600);" in text
    assert "module_param_named(ehash_hc_sync_injected, ehash_hc_sync_injected, uint, 0444);" in text
    fn = text[text.index("int fman_pcd_hc_ehash_sync("):]
    fn = fn[:fn.index("\n}\n")]
    # Injection must run AFTER real hc_sync_one() and never poison INV0.
    assert fn.index("hc_sync_one(hc)") < fn.index("fman_pcd_hc_sync_consume_inject(&left)")
    assert "fman_fpm_inv0_poison(" not in fn and "->inv0_faulted" not in fn
    assert "return -EIO;" in fn


def test_f361_applies_cleanly_and_is_idempotent(tmp_path):
    base = ROOT / "work/assembled/linux"
    if not (base / FILE).is_file():
        pytest.skip("no assembled fman_pcd_hc.c available")
    dst = tmp_path / FILE
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(base / FILE, dst)
    cmd = [sys.executable, str(FIXUP), str(tmp_path)]
    subprocess.run(cmd, check=True)
    once = dst.read_bytes()
    subprocess.run(cmd, check=True)
    assert dst.read_bytes() == once
    check_patched_tree(tmp_path)


def test_f361_refuses_drift_without_rewriting(tmp_path):
    dst = tmp_path / FILE
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("/* anchor removed */\n", encoding="utf-8")
    before = dst.read_bytes()
    res = subprocess.run([sys.executable, str(FIXUP), str(tmp_path)],
                         capture_output=True, text=True)
    assert res.returncode == 1
    assert "found 0 times (expected 1)" in res.stdout
    assert dst.read_bytes() == before


def test_f361_ci_gates_it():
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text(encoding="utf-8")
    assert setup.index('bin/kernel-fixups/F_361.py"') < setup.index(
        'tests/test_f361_hc_sync_inject.py" "$(pwd)"'
    )


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    check_patched_tree(target)
    test_f361_ci_gates_it()
    print("### F-361: lab-only W4-3 ehash_hc_sync_inject verified")
