"""ask-check's kernel-log scan: an out-of-memory kill is not a datapath error."""

from pathlib import Path
import subprocess

import pytest


pytestmark = pytest.mark.host
SCRIPT = Path(__file__).resolve().parents[1] / "board/scripts/ask-check"
OOM = """\
vyview invoked oom-killer: gfp_mask=0x100cca(GFP_HIGHUSER_MOVABLE), order=0, oom_score_adj=0
CPU: 1 UID: 1002 PID: 1274 Comm: vyview Tainted: G           O        6.18.67-1-vyos
Tainted: [O]=OOT_MODULE
Hardware name: LS1046A board (DT)
Call trace:
 show_stack+0x20/0x38 (C)
"""
WARN = """\
WARNING: CPU: 1 PID: 0 at lib/refcount.c:28 refcount_warn_saturate+0xf4/0x148
Call trace:
 refcount_warn_saturate+0xf4/0x148 (P)
"""


def fatal(klog):
    source = SCRIPT.read_text()
    start = source.index("    fatal=$(")
    end = source.index("|| true)\n", start) + len("|| true)\n")
    result = subprocess.run(["bash", "-c", source[start:end] + 'echo -n "$fatal"'],
                            env={"KLOG": klog, "PATH": "/usr/bin:/bin"},
                            capture_output=True, text=True, check=True)
    return result.stdout.splitlines()


def test_oom_kill_is_not_fatal():
    assert fatal(OOM) == []


@pytest.mark.parametrize("log", [WARN, OOM + WARN, WARN + OOM])
def test_other_traces_stay_fatal(log):
    assert fatal(log) == ["Call trace:"]
