"""W4-2 (M3-3f): Host test reproducing the fman_pcd_port_recover() MURAM pool-offset bug.

Patch 0163 derives the workspace pool MURAM offset by subtracting `tnums * 512`
from `idx_off`, whereas fman_pcd_fe_port_set() allocates the pool and the
management index independently and records the real 24-bit big-endian pool
offset in index bytes 1..3.

This test:
  1. Verifies the buggy subtraction formula is present in patch 0163.
  2. Reproduces the exact 256-byte shift on the board-documented layout
     (tnums=16, idx_off=0x56500, real pool_off=0x54400 -> 0x54500).
  3. Reproduces out-of-bounds MURAM writes on non-contiguous and reversed
     gen_pool allocations.
  4. Verifies the safe ownership contract (decode index bytes 1..3 and check
     against the port's owned allocation bounds before writing MURAM).
  5. Verifies F-291 currently fences fman_pcd_port_recover() with -EOPNOTSUPP.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
REPO_ROOT = Path(__file__).resolve().parent.parent
PATCH_0163 = REPO_ROOT / "kernel/common/patches/board/0163-fman-pcd-port-recover.patch"
FIXUP_F291 = REPO_ROOT / "bin/kernel-fixups/F_291.py"


def _buggy_0163_pool_off(idx_off: int, tnums: int) -> int:
    """Exact formula from 0163-fman-pcd-port-recover.patch line 95."""
    return (idx_off - (tnums * 512)) & ~0xFF


def _decode_index_pool_off(idx_header_be32: int) -> int:
    """Real 24-bit big-endian pool offset stored in index bytes 1..3."""
    return idx_header_be32 & 0x00FFFFFF


def _validate_owned_pool(
    idx_header_be32: int,
    tnums: int,
    owned_pool_off: int,
    owned_pool_size: int,
) -> int:
    """Safe W4-2 ownership contract: read index bytes 1..3 and verify bounds."""
    pool_size = tnums * 512
    idx_pool_off = _decode_index_pool_off(idx_header_be32)
    if idx_pool_off == 0 or (idx_pool_off & 0xFF) != 0:
        raise ValueError(f"misaligned or zero pool offset 0x{idx_pool_off:x}")
    if idx_pool_off < owned_pool_off or (idx_pool_off + pool_size) > (owned_pool_off + owned_pool_size):
        raise ValueError(
            f"pool [0x{idx_pool_off:x}, 0x{idx_pool_off + pool_size:x}) "
            f"escapes owned [0x{owned_pool_off:x}, 0x{owned_pool_off + owned_pool_size:x})"
        )
    return idx_pool_off


def test_patch_0163_contains_buggy_subtraction_formula():
    text = PATCH_0163.read_text(encoding="utf-8")
    assert re.search(
        r"pool_off\s*=\s*\(idx_off\s*-\s*\(u32\)tnums\s*\*\s*512u\)\s*&\s*~0xFFu;",
        text,
    ), "Expected 0163 buggy pool_off subtraction formula not found"


def test_reproduces_256_byte_shift_on_documented_board_layout():
    """Arch RM §10.5 / key-spec §6.1.2 layout: tnums=16, idx=0x56500, pool=0x54400."""
    tnums = 16
    pool_size = tnums * 512  # 0x2000 (8192 bytes)
    idx_off = 0x56500
    real_pool_off = 0x54400
    real_pool_end = real_pool_off + pool_size  # 0x56400

    buggy_off = _buggy_0163_pool_off(idx_off, tnums)
    buggy_end = buggy_off + pool_size

    # Buggy formula starts 256 bytes late (0x54500 vs 0x54400)...
    assert buggy_off == 0x54500
    assert buggy_off - real_pool_off == 0x100
    # ...leaving [0x54400, 0x54500) uncleared and overwriting [0x56400, 0x56500) past pool end.
    assert buggy_end > real_pool_end
    assert buggy_end == idx_off


@pytest.mark.parametrize(
    "idx_off, real_pool_off, tnums",
    [
        (0x56500, 0x48000, 16),  # non-contiguous independent gen_pool allocs
        (0x4C000, 0x50000, 16),  # reversed order: index below pool
    ],
)
def test_reproduces_out_of_bounds_muram_write_on_noncontiguous_allocs(
    idx_off: int, real_pool_off: int, tnums: int
):
    pool_size = tnums * 512
    buggy_off = _buggy_0163_pool_off(idx_off, tnums)
    # Entire buggy clear range misses the owned pool.
    assert buggy_off != real_pool_off
    assert buggy_off < real_pool_off or (buggy_off + pool_size) > (real_pool_off + pool_size)


def test_safe_ownership_contract_reads_index_bytes_and_enforces_bounds():
    tnums = 16
    real_pool_off = 0x54400
    owned_raw_off = 0x54380
    owned_raw_size = 0x2100  # over-sized aligned allocation covering 0x54400..0x56400
    idx_header = (0x04 << 24) | real_pool_off  # byte 0 = cursor 0x04, bytes 1..3 = 0x54400

    assert _validate_owned_pool(idx_header, tnums, owned_raw_off, owned_raw_size) == 0x54400

    # Corrupted index pointing outside owned allocation must be refused before any write.
    bad_header = (0x04 << 24) | 0x54500
    with pytest.raises(ValueError, match="escapes owned"):
        _validate_owned_pool(bad_header, tnums, owned_raw_off, owned_raw_size)


def test_f291_currently_fences_port_recover_with_eopnotsupp():
    text = FIXUP_F291.read_text(encoding="utf-8")
    assert "fman_pcd_port_recover" in text
    assert "-EOPNOTSUPP" in text


def _load(path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _synthetic_kernel(tmp_path: Path, transform=None) -> Path:
    source = (
        "EXPORT_SYMBOL_GPL(fman_pcd_init);\n\n"
        + _load(FIXUP_F291).RECOVERY_DISABLED
        + "\nEXPORT_SYMBOL_GPL(fman_pcd_port_recover);\n"
    )
    if transform:
        source = transform(source)
    pcd = tmp_path / "linux/drivers/net/ethernet/freescale/fman/fman_pcd.c"
    pcd.parent.mkdir(parents=True)
    pcd.write_text(source)
    return tmp_path / "linux"


def _run_recover_harness(kernel: Path, work: Path):
    import subprocess
    import sys

    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "bin/test-fman-port-recover.py"), str(kernel), str(work)],
        capture_output=True, text=True, timeout=120, check=False,
    )


def test_f291_refusal_alone_has_no_recovery(tmp_path):
    """The F-291 tree cannot recover at all, so the opt-in fault cases fail."""
    result = _run_recover_harness(_synthetic_kernel(tmp_path), tmp_path / "work")
    assert result.returncode != 0
    assert "fman_pcd_port_recover_inject" in result.stderr or "no opt-in" in result.stderr


def test_f356_recovery_fault_injection(tmp_path):
    """F-356 on the F-291 tree: default off, owned and applicable only, fail-safe, read back."""
    f356 = _load(REPO_ROOT / "bin/kernel-fixups/F_356.py")
    assert f356.RECOVERY_DISABLED in _load(FIXUP_F291).RECOVERY_DISABLED
    kernel = _synthetic_kernel(tmp_path, f356.transform_recover)
    source = (kernel / f356.PCD).read_text()
    assert f356.MARK in source and f356.RECOVERY_DISABLED not in source
    result = _run_recover_harness(kernel, tmp_path / "work")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fman_port_recover: OK" in result.stdout


def test_f356_applies_once_to_every_file_and_refuses_partial_trees(tmp_path):
    f356 = _load(REPO_ROOT / "bin/kernel-fixups/F_356.py")
    sources = {f356.PCD: f356.INCLUDE_OLD + f356.RECOVERY_DISABLED + f356.DEBUGFS_OLD}
    sources.update({rel: "".join(old for old, _new, _label in changes) for rel, changes in f356.EDITS.items()})
    for rel, text in sources.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    f356.apply(tmp_path)
    applied = {rel: (tmp_path / rel).read_text() for rel in sources}
    assert all(f356.MARK in text for text in applied.values())
    f356.apply(tmp_path)
    assert {rel: (tmp_path / rel).read_text() for rel in sources} == applied

    (tmp_path / f356.PORT_H).write_text(sources[f356.PORT_H])
    with pytest.raises(ValueError, match="partial F-356"):
        f356.apply(tmp_path)
    for rel, text in sources.items():
        (tmp_path / rel).write_text(text)
    (tmp_path / f356.PORT_H).write_text("")
    with pytest.raises(ValueError, match="expected one anchor, found 0"):
        f356.apply(tmp_path)
    assert (tmp_path / f356.PCD).read_text() == sources[f356.PCD], "a refused fixup must write nothing"
