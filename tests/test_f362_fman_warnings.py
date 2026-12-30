"""F-362: heap-allocate fman_port_oh_test_cc_arm spec and declare 5 FMan prototypes."""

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
PORT_C = Path("drivers/net/ethernet/freescale/fman/fman_port.c")
PCD_H = Path("include/linux/fsl/fman_pcd.h")
FIXUP = ROOT / "bin/kernel-fixups/F_362.py"


def check_patched_tree(tree: Path) -> None:
    port = (tree / PORT_C).read_text(encoding="utf-8")
    hdr = (tree / PCD_H).read_text(encoding="utf-8")
    fn = port[port.index("static ssize_t fman_port_oh_test_cc_arm("):]
    fn = fn[:fn.index("\n}\n")]
    assert "struct fman_pcd_cc_hw_spec spec;" not in fn
    assert "spec = kzalloc(sizeof(*spec), GFP_KERNEL);" in fn
    assert "kfree(spec);" in fn
    for proto in (
        "void fman_pcd_fe_set_port_v6(",
        "int fman_pcd_fe_context_build(",
        "int fman_pcd_port_recover(",
        "int fman_pcd_kg_detach_cc(",
        "int fman_pcd_kg_scheme_set_ekfc(",
    ):
        assert proto in hdr, proto


def test_f362_applies_cleanly_and_is_idempotent(tmp_path):
    base = ROOT / "work/assembled/linux"
    if not ((base / PORT_C).is_file() and (base / PCD_H).is_file()):
        pytest.skip("no assembled kernel tree available")
    for rel in (PORT_C, PCD_H):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base / rel, dst)
    cmd = [sys.executable, str(FIXUP), str(tmp_path)]
    subprocess.run(cmd, check=True)
    once = [(tmp_path / rel).read_bytes() for rel in (PORT_C, PCD_H)]
    subprocess.run(cmd, check=True)
    assert [(tmp_path / rel).read_bytes() for rel in (PORT_C, PCD_H)] == once
    check_patched_tree(tmp_path)


def test_f362_ci_gates_it():
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text(encoding="utf-8")
    assert setup.index('bin/kernel-fixups/F_362.py"') < setup.index(
        'tests/test_f362_fman_warnings.py" "$(pwd)"'
    )


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    check_patched_tree(target)
    test_f362_ci_gates_it()
    print("### F-362: fman_port_oh_test_cc_arm heap alloc and 5 prototypes verified")
