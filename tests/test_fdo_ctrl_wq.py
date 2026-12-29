"""Host regression test for dedicated high-priority fdo_ctrl_wq in fdo.ko."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host


ROOT = Path(__file__).resolve().parents[1]
FDO_DIR = ROOT / "kernel/fdo/oot-modules/fdo"


def test_fdo_ctrl_wq_created_highpri_without_mem_reclaim():
    main_c = (FDO_DIR / "fdo_main.c").read_text()
    code = re.sub(r"/\*[\s\S]*?\*/", "", main_c)
    code = re.sub(r"//.*", "", code)
    assert re.search(
        r'alloc_workqueue\s*\(\s*"fdo_ctrl_wq"\s*,\s*WQ_UNBOUND\s*\|\s*WQ_HIGHPRI\s*,\s*0\s*\)',
        code,
    ), "fdo_main.c must allocate fdo_ctrl_wq with WQ_UNBOUND | WQ_HIGHPRI"
    assert "WQ_MEM_RECLAIM" not in code, (
        "fdo_ctrl_wq must NOT set WQ_MEM_RECLAIM (workers take RTNL / GFP_KERNEL)"
    )
    assert "destroy_workqueue(fdo_ctrl_wq)" in code


def test_fdo_control_workers_use_fdo_ctrl_wq():
    users = 0
    for path in sorted(FDO_DIR.glob("*.c")):
        fname, src = path.name, path.read_text()
        # Strip comments so explanatory comments don't trigger false positives
        code = re.sub(r"/\*[\s\S]*?\*/", "", src)
        code = re.sub(r"//.*", "", code)
        assert "schedule_work(" not in code, f"{fname} must use queue_work(fdo_ctrl_wq, ...)"
        assert "schedule_delayed_work(" not in code, f"{fname} must use queue_delayed_work(fdo_ctrl_wq, ...)"
        assert "system_wq" not in code, f"{fname} must use fdo_ctrl_wq instead of system_wq"
        assert "system_unbound_wq" not in code, f"{fname} must use fdo_ctrl_wq instead of system_unbound_wq"
        users += "fdo_ctrl_wq" in code or "fdo_walk_wq" in code
    assert users >= 6, "the glob must still find the FDO workers"


def _code(fname):
    src = (FDO_DIR / fname).read_text()
    return re.sub(r"//.*", "", re.sub(r"/\*[\s\S]*?\*/", "", src))


def test_full_table_walkers_use_nice0_walk_wq():
    """A448: work items that walk every flow run at nice 0, not on HIGHPRI."""
    main_c = _code("fdo_main.c")
    assert re.search(r'alloc_workqueue\s*\(\s*"fdo_walk_wq"\s*,\s*WQ_UNBOUND\s*,\s*0\s*\)', main_c)
    assert "destroy_workqueue(fdo_walk_wq)" in main_c
    walkers = {
        "fdo_neigh.c": ["fdo_neigh_work"],
        "fdo_flow_offload.c": ["fdo_pppoe_flush_work", "fdo_devchg_flush_work",
                               "fdo_fdbchg_flush_work", "fdo_fibchg_flush_work"],
    }
    for fname, works in walkers.items():
        code = _code(fname)
        for w in works:
            queued = re.findall(r"(?:queue|mod)_(?:delayed_)?work\((\w+),\s*&" + w + r"\b", code)
            assert queued and set(queued) == {"fdo_walk_wq"}, (fname, w, queued)


def test_offload_walks_pause_only_under_lifecycle_lock():
    """A448: only the pausing walk, and only with the unlink lock held."""
    code = _code("fdo_flow_offload.c")
    assert "fdo_flow_walk(" not in code
    calls = re.findall(r"fdo_flow_walk_resched\([^;]*;", code)
    assert len(calls) == 2, calls
    assert all("&fdo_flow_lifecycle_lock" in c for c in calls), calls
    flow_c = _code("fdo_flow.c")
    body = flow_c[flow_c.index("int fdo_flow_walk_resched("):]
    body = body[:body.index("EXPORT_SYMBOL_GPL(fdo_flow_walk_resched)")]
    assert "lockdep_assert_held(removal_lock)" in body
    assert body.index("rhashtable_walk_stop(&iter);") < body.index("cond_resched();") < body.index("rhashtable_walk_start(&iter);\n}")


def test_fdo_kbuild_targets():
    kbuild = (FDO_DIR / "Kbuild").read_text()
    assert "obj-$(CONFIG_NET_FDO) += fdo.o" in kbuild
    assert "fdo-y :=" in kbuild
    assert "obj-$(CONFIG_NET_FDO_KUNIT_TEST) += tests/" in kbuild
    tests_kbuild = (FDO_DIR / "tests/Kbuild").read_text()
    assert "obj-$(CONFIG_NET_FDO_KUNIT_TEST) += fdo_kunit.o" in tests_kbuild
    assert "fdo_kunit-y :=" in tests_kbuild
