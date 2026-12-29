"""Host gate for F-355 (W3-5 multicast replication roots and member chains).

  - CLI gate against an already-staged tree: ``python3 tests/test_f355_mc_replicate.py <kernel-tree>``
  - pytest: stages fman_pcd.c from the base tree (KERNEL_TREE or
    work/assembled/linux) into tmp_path, applies F_355 twice and checks the
    generated source and the CI registration.
"""

import importlib.util
import json
import re
import sys
from pathlib import Path

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None
ROOT = Path(__file__).resolve().parents[1]
FIXUP = ROOT / "bin/kernel-fixups/F_355.py"
PCD = "drivers/net/ethernet/freescale/fman/fman_pcd.c"


def _body(text: str, signature: str) -> str:
    assert signature in text, f"missing {signature!r}"
    return text.split(signature, 1)[1].split("\n}\n", 1)[0]


def _code(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def check_generated_source(root: Path) -> None:
    src = (root / PCD).read_text()
    assert "#include <linux/fsl/fman_pcd_mc.h>" in src
    assert "INIT_LIST_HEAD(&t->quarantined_mc);" in src
    assert "struct fman_pcd_mc_chain *mc;" in src

    # Every path that frees a flow record frees its chain first.
    for rec in ("flow", "x"):
        free = f"dma_pool_free(t->rec_pool, {rec}->record, {rec}->record_dma);"
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if line.strip() == free:
                assert lines[i - 1].strip().startswith(
                    f"fman_pcd_mc_chain_release({rec}->mc);"), (rec, i)
    assert src.count("fman_pcd_mc_chain_release(flow->mc);") == 3
    assert src.count("fman_pcd_mc_chain_release(x->mc);") == 1
    # Quarantined chains are freed only after a successful barrier.
    assert src.count("fman_pcd_mc_quarantine_free(t);") == 2

    add = _code(_body(src, "int fman_pcd_fe_mc_root_add(struct fman *fm,"))
    upd = _code(_body(src, "int fman_pcd_fe_mc_root_update(struct fman *fm,"))
    build = _code(_body(src, "static int fman_pcd_mc_chain_build("))
    for body in (add, upd, build):
        # D1: DDR records only; no MURAM or CC match-row write.
        for banned in ("muram_offset_to_vbase", "iowrite", "fman_muram_alloc"):
            assert banned not in body, banned
    for body in (add, upd):
        assert "mutex_lock(&pcd->fe_lock);" in body
        assert "fman_pcd_mc_table_locked(pcd, hw_port_id, key, &t)" in body
    assert "FMAN_PCD_FE_OWNER_MC, owner_token" in add
    assert "fman_pcd_ehash_bucket_publish(t, index, NULL, &old_cu)" in add
    assert "if (fman_pcd_ehash_sync(t, &extc))" in add
    assert "ehash_insert_sync_timeouts++;" in add
    assert "flow->mc = c;" in add
    assert "fman_pcd_mc_addr_ok(" in build
    assert build.index("for (i = n; i-- > 0;)") > build.index("dma_pool_zalloc")

    # Swap: new chain fully written, one 64-bit store, SYNC, then free or
    # quarantine the old chain -- never free before the barrier.
    i_wmb = upd.index("dma_wmb();")
    i_store = upd.index("WRITE_ONCE(*(__be64 *)((u8 *)f->record + FMAN_PCD_MC_ROOT_REPL_OFF)")
    i_sync = upd.index("fman_pcd_ehash_sync(t, &extc)")
    i_q = upd.index("list_add_tail(&old->qnode, &t->quarantined_mc);")
    i_free = upd.index("fman_pcd_mc_chain_release(old);")
    assert i_wmb < i_store < i_sync < i_q < i_free
    assert "t->poisoned = true;" in upd[i_sync:i_free]
    assert "f->owner != FMAN_PCD_FE_OWNER_MC" in upd and "f->owner_token != owner_token" in upd
    assert "EXPORT_SYMBOL_GPL(fman_pcd_fe_mc_root_add);" in src
    assert "EXPORT_SYMBOL_GPL(fman_pcd_fe_mc_root_update);" in src
    # F-323: a G4 class owning the UDP HXS makes row 0 unreachable.
    table = _code(_body(src, "static int fman_pcd_mc_table_locked("))
    assert "return -EBUSY;" in table and "fman_pcd_fe_hxs_for_l4_proto(key[41])" in table


def check_registration() -> None:
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    assert setup.index('kernel-fixups/F_353.py"') < setup.index('kernel-fixups/F_355.py"')
    assert 'tests/test_f355_mc_replicate.py" "$(pwd)"' in setup
    manifest = json.loads((ROOT / "bin/kernel-fixups/manifest.json").read_text())
    assert "F_355.py" in manifest["active"]
    hdr = ROOT / "kernel/common/files/include/linux/fsl/fman_pcd_mc.h"
    assert "fman_pcd_fe_mc_root_update(" in hdr.read_text()


def _load_fixup():
    spec = importlib.util.spec_from_file_location("f_355", FIXUP)
    assert spec and spec.loader, f"fixup missing: {FIXUP}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _stage(tmp_path: Path) -> Path:
    from test_f344_sec_policer import _base_tree

    src_text = (_base_tree() / PCD).read_text()
    if "F-355" in src_text:
        pytest.skip("base tree already has F-355; CLI gate verifies assembled tree")
    target = tmp_path / PCD
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(src_text)
    return target


def test_fixup_generates_mc_roots(tmp_path):
    target = _stage(tmp_path)
    fixup = _load_fixup()
    fixup.apply(tmp_path)
    first = target.read_text()
    fixup.apply(tmp_path)
    assert first == target.read_text(), "not idempotent"
    check_generated_source(tmp_path)


def test_fixup_refuses_partial_application(tmp_path):
    target = _stage(tmp_path)
    target.write_text(target.read_text() + "\n/* F-355 */\n")
    with pytest.raises(ValueError, match="partial"):
        _load_fixup().apply(tmp_path)


def test_fixup_fails_on_anchor_drift(tmp_path):
    target = _stage(tmp_path)
    text = target.read_text()
    target.write_text(text.replace("\tINIT_LIST_HEAD(&t->quarantined_flows);\n", "", 1))
    with pytest.raises(ValueError, match="init quarantined_mc"):
        _load_fixup().apply(tmp_path)
    assert "F-355" not in target.read_text()


def test_fixup_is_registered_in_ci():
    check_registration()


if __name__ == "__main__":
    tree = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    check_generated_source(tree)
    check_registration()
    print("### F-355: multicast replication roots verified")
