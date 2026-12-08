"""Host regression test for dedicated high-priority ask_ctrl_wq in ask.ko."""

from pathlib import Path
import re

import pytest

pytestmark = pytest.mark.host


ROOT = Path(__file__).resolve().parents[1]
ASK_DIR = ROOT / "kernel/ask/oot-modules/ask"


def test_ask_ctrl_wq_created_highpri_without_mem_reclaim():
    main_c = (ASK_DIR / "ask_main.c").read_text()
    code = re.sub(r"/\*[\s\S]*?\*/", "", main_c)
    code = re.sub(r"//.*", "", code)
    assert re.search(
        r'alloc_workqueue\s*\(\s*"ask_ctrl_wq"\s*,\s*WQ_UNBOUND\s*\|\s*WQ_HIGHPRI\s*,\s*0\s*\)',
        code,
    ), "ask_main.c must allocate ask_ctrl_wq with WQ_UNBOUND | WQ_HIGHPRI"
    assert "WQ_MEM_RECLAIM" not in code, (
        "ask_ctrl_wq must NOT set WQ_MEM_RECLAIM (workers take RTNL / GFP_KERNEL)"
    )
    assert "destroy_workqueue(ask_ctrl_wq)" in code


def test_ask_control_workers_use_ask_ctrl_wq():
    for fname in ("ask_align.c", "ask_bridge.c", "ask_neigh.c", "ask_flow_offload.c"):
        src = (ASK_DIR / fname).read_text()
        # Strip comments so explanatory comments don't trigger false positives
        code = re.sub(r"/\*[\s\S]*?\*/", "", src)
        code = re.sub(r"//.*", "", code)
        assert "schedule_work(" not in code, f"{fname} must use queue_work(ask_ctrl_wq, ...)"
        assert "schedule_delayed_work(" not in code, f"{fname} must use queue_delayed_work(ask_ctrl_wq, ...)"
        assert "system_wq" not in code, f"{fname} must use ask_ctrl_wq instead of system_wq"
        assert "system_unbound_wq" not in code, f"{fname} must use ask_ctrl_wq instead of system_unbound_wq"
        assert "ask_ctrl_wq" in code or "ask_walk_wq" in code, f"{fname} must use an ASK workqueue"


def _code(fname):
    src = (ASK_DIR / fname).read_text()
    return re.sub(r"//.*", "", re.sub(r"/\*[\s\S]*?\*/", "", src))


def test_full_table_walkers_use_nice0_walk_wq():
    """A448: work items that walk every flow run at nice 0, not on HIGHPRI."""
    main_c = _code("ask_main.c")
    assert re.search(r'alloc_workqueue\s*\(\s*"ask_walk_wq"\s*,\s*WQ_UNBOUND\s*,\s*0\s*\)', main_c)
    assert "destroy_workqueue(ask_walk_wq)" in main_c
    walkers = {
        "ask_neigh.c": ["ask_neigh_work"],
        "ask_flow_offload.c": ["ask_pppoe_flush_work", "ask_devchg_flush_work",
                               "ask_fdbchg_flush_work", "ask_fibchg_flush_work"],
    }
    for fname, works in walkers.items():
        code = _code(fname)
        for w in works:
            queued = re.findall(r"(?:queue|mod)_(?:delayed_)?work\((\w+),\s*&" + w + r"\b", code)
            assert queued and set(queued) == {"ask_walk_wq"}, (fname, w, queued)


def test_offload_walks_pause_only_under_lifecycle_lock():
    """A448: only the pausing walk, and only with the unlink lock held."""
    code = _code("ask_flow_offload.c")
    assert "ask_flow_walk(" not in code
    calls = re.findall(r"ask_flow_walk_resched\([^;]*;", code)
    assert len(calls) == 2, calls
    assert all("&ask_flow_lifecycle_lock" in c for c in calls), calls
    flow_c = _code("ask_flow.c")
    body = flow_c[flow_c.index("int ask_flow_walk_resched("):]
    body = body[:body.index("EXPORT_SYMBOL_GPL(ask_flow_walk_resched)")]
    assert "lockdep_assert_held(removal_lock)" in body
    assert body.index("rhashtable_walk_stop(&iter);") < body.index("cond_resched();") < body.index("rhashtable_walk_start(&iter);\n}")
