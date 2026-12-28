"""Host tests for T-FR-C4: the weekly patch-rot check replays the real kernel and VPP patch stacks."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows/patch-rot-check.yml"
pytestmark = pytest.mark.host


def _steps():
    wf = yaml.safe_load(WF.read_text())
    return {s.get("name", ""): s for s in next(iter(wf["jobs"].values()))["steps"]}


def test_pinned_kernel_replay_is_a_hard_gate():
    step = _steps()["Replay kernel patches and fixups on the pinned kernel (hard gate)"]
    assert "continue-on-error" not in step
    assert 'kernel-replay.sh "$KERNEL_VERSION"' in step["run"]


def test_target_checkout_and_replays_use_isolated_shell():
    wf = yaml.safe_load(WF.read_text())
    job = wf["jobs"]["check"]
    assert job["defaults"]["run"]["shell"] == "bash .github/scripts/patch-rot-sandbox.sh {0}"
    steps = _steps()
    assert "shell" not in steps["Check out branch under test"]
    prep = steps["Prepare isolated replay workspace"]
    assert prep["shell"] == "bash"
    assert "/etc/apparmor.d/bwrap" in prep["run"]
    assert "apparmor_parser -r /etc/apparmor.d/bwrap" in prep["run"]
    assert "bwrap --unshare-all --unshare-user --disable-userns" in prep["run"]
    assert all("ref" not in step.get("with", {}) for step in job["steps"]
               if "actions/checkout@" in step.get("uses", ""))


def test_sandbox_exposes_mergiraf_config_with_fresh_home(tmp_path):
    bwrap = tmp_path / "bwrap"
    bwrap.write_text(f"""#!{sys.executable}
import os
import subprocess
import sys

args = sys.argv[1:]
env = {{args[i + 1]: args[i + 2] for i, arg in enumerate(args) if arg == "--setenv"}}
env.update(HOME={str(tmp_path)!r}, GIT_CONFIG_NOSYSTEM="1")
subprocess.run(["git", "config", "--get", "merge.mergiraf.driver"],
               cwd=env["HOME"], env=env, check=True)
""")
    bwrap.chmod(0o755)
    result = subprocess.run(
        ["bash", ".github/scripts/patch-rot-sandbox.sh", "/dev/null"],
        cwd=ROOT, capture_output=True, text=True, timeout=5,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}",
             "RUNNER_TEMP": str(tmp_path), "PATCH_ROT_SCRATCH": str(tmp_path),
             "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
             "GITHUB_REPOSITORY": "owner/repo", "CHECK_BRANCH": "rolling"},
    )
    assert result.returncode == 0, result.stderr
    assert "mergiraf merge --git %O %A %B -l %L" in result.stdout.splitlines()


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
