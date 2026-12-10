"""Host regression for the GitHub Actions chroot shell's working directory."""

import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("fail", [False, True])
def test_step_enters_workspace_and_preserves_exit_status(tmp_path, fail):
    workspace = tmp_path / "workspace with spaces"
    workspace.mkdir()
    (workspace / "marker").write_text("workspace\n")
    step = tmp_path / "step with spaces.sh"
    step.write_text('test "$(cat marker)" = workspace\n' + ("false\n" if fail else ""))
    tools = tmp_path / "tools"
    tools.mkdir()
    chroot = tools / "chroot"
    chroot.write_text('#!/bin/bash\nshift\ncd /\nexec "$@"\n')
    chroot.chmod(0o755)
    env = dict(os.environ, GITHUB_WORKSPACE=str(workspace),
               PATH=f"{tools}:{os.environ['PATH']}")
    result = subprocess.run(
        ["bash", str(ROOT / "bin/ci-run-trixie-step.sh"), str(step)],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == (1 if fail else 0), result.stderr
