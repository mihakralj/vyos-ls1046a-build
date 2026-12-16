"""Host-only regressions for the PPPoE churn gate's completion verdict."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.host

FAKE_RIG = r"""
ssh() {
  while [ "$#" -gt 2 ]; do shift; done
  local host=$1 cmd=$2
  case "$host" in
    fake-dut)
      case "$cmd" in
        *'ip -4 addr show'*)
          SESSION_CHECKS=$((SESSION_CHECKS + 1))
          # First client stop drops the session; optionally fail the wait
          # before the next cycle, but allow recovery during final drain.
          [ "$SESSION_CHECKS" != 3 ] || return 1
          [ "$FAIL_WAIT" != 1 ] || [ "$SESSION_CHECKS" != 5 ] || return 1 ;;
        'cat /sys/module/ask/parameters/pppoe_offload') echo Y ;;
        *'echo $r') echo 0 ;;
        *'grep -c'*fe_ehash_stats) echo 0 ;;
        *muram_budget) echo 52922 ;;
        *'/proc/net/pppoe') echo 0001 ;;
        *'pkt_count='*) echo "$HW_HITS" ;;
        *journalctl*) echo '-- cursor: fake-cursor' ;;
        *'pcd-snapshot diff'*) echo '[OK] unchanged' ;;
        uname*|*conntrack*|*'pcd-snapshot capture'*|*systemctl*|*'sudo tee'*) ;;
        *) echo "Unexpected DUT command: $cmd" >&2; return 91 ;;
      esac ;;
    fake-gen1|fake-gen2)
      case "$cmd" in
        *'python3 -c'*) echo 'flow 200' ;;
        ping*|*iperf3*) ;;
        *) echo "Unexpected generator command: $cmd" >&2; return 91 ;;
      esac ;;
    *) echo "Unexpected SSH target: $host" >&2; return 91 ;;
  esac
}
sleep() { :; }
SESSION_CHECKS=0
export SESSION_CHECKS
export -f ssh sleep
exec bash "$1"
"""


def run_churn(cycles, *, fail_wait=False, hw_hits=100):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(ROOT),
        "TESTRIG_ENV": "/dev/null",
        "ASK2_DUT": "fake-dut",
        "GEN1": "fake-gen1",
        "GEN2": "fake-gen2",
        "CYCLES": cycles,
        "MODE": "client",
        "FAMILIES": "4",
        "UP_S": "1",
        "FAIL_WAIT": str(int(fail_wait)),
        "HW_HITS": str(hw_hits),
    }
    return subprocess.run(
        ["bash", "-c", FAKE_RIG, "fake-rig", str(ROOT / "bin/testrig-pppoe-churn.sh")],
        env=env, capture_output=True, text=True, timeout=15, check=False,
    )


def test_incomplete_churn_fails_even_when_final_drain_is_clean():
    result = run_churn("2", fail_wait=True)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "STOP at cycle 2: session not up before cycle" in result.stdout
    assert "cycles completed: 1/2" in result.stdout
    assert "[OK] unchanged" in result.stdout
    assert result.stdout.splitlines()[-1] == "FAIL"


def test_complete_churn_passes():
    result = run_churn("1")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "cycles completed: 1/1" in result.stdout
    assert result.stdout.splitlines()[-1] == "PASS"


def test_last_failed_cycle_is_not_counted_as_complete():
    result = run_churn("1", hw_hits=0)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "STOP at cycle 1: no hardware hits before the flap" in result.stdout
    assert "cycles completed: 0/1" in result.stdout
    assert result.stdout.splitlines()[-1] == "FAIL"


@pytest.mark.parametrize("cycles", ["0", "-1", "two"])
def test_invalid_cycle_count_is_a_setup_error(cycles):
    result = run_churn(cycles)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "CYCLES must be a positive decimal integer" in result.stderr
    assert "baseline:" not in result.stdout
