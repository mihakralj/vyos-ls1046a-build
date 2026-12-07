"""Host tests for T-FR-C4: the weekly patch-rot check replays the real kernel and VPP patch stacks."""

import ast
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows/patch-rot-check.yml"


def _steps():
    wf = yaml.safe_load(WF.read_text())
    return {s.get("name", ""): s for s in next(iter(wf["jobs"].values()))["steps"]}


def test_pinned_kernel_replay_is_a_hard_gate():
    step = _steps()["Replay kernel patches and fixups on the pinned kernel (hard gate)"]
    assert "continue-on-error" not in step
    assert 'kernel-replay.sh "$KERNEL_VERSION"' in step["run"]


def test_frontier_and_vpp_replays_are_advisory_and_cover_all_branches():
    steps = _steps()
    fr = steps["Replay kernel patches on the newest Frontier stable kernel (advisory)"]
    assert fr["continue-on-error"] is True and "FRONTIER_KERNEL_SERIES" in fr["run"]
    vpp = steps["Replay VyOS VPP patches on stable/2510, stable/2610 and master (advisory)"]
    assert vpp["continue-on-error"] is True
    assert "for ref in stable/2510 stable/2610 master" in vpp["run"]
    # the old per-patch probe against a pristine tree failed falsely on the stacked series
    assert "Check kernel patches against pinned tag (advisory)" not in steps


def test_versions_lock_names_the_frontier_series():
    assert ': "${FRONTIER_KERNEL_SERIES:=' in (ROOT / "versions.lock").read_text()


def test_replacement_block_extracts_to_valid_shell(tmp_path):
    # Same extraction as bin/kernel-replay.sh: the REPLACEMENT literal is the shell the build runs.
    s = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    head = 'REPLACEMENT = SENTINEL + """'
    i = s.index(head) + len(head)
    body = ast.literal_eval('"""' + s[i:s.index('"""', i)] + '"""')
    out = tmp_path / "replay.sh"
    out.write_text(body)
    assert subprocess.run(["bash", "-n", str(out)], capture_output=True).returncode == 0
    assert 'git apply --3way --whitespace=nowarn "$patch"' in body
    assert head in (ROOT / "bin/kernel-replay.sh").read_text()
