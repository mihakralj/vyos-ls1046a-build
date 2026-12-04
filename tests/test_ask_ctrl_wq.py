"""Host regression test for dedicated high-priority ask_ctrl_wq in ask.ko."""

from pathlib import Path
import re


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
        assert "ask_ctrl_wq" in code, f"{fname} must reference ask_ctrl_wq"
