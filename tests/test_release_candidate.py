import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
VERSION_SCRIPT = ROOT / "bin/ci-set-version.sh"


def _run_version_script(tmp_path, *, build_version="", publish="false", branch="trixie"):
    output = tmp_path / "github-output"
    env_file = tmp_path / "github-env"
    env = os.environ.copy()
    env.update({
        "GITHUB_ENV": str(env_file),
        "GITHUB_OUTPUT": str(output),
        "GITHUB_REF_NAME": branch,
        "INPUT_BUILD_BY": "",
        "INPUT_BUILD_VERSION": build_version,
        "INPUT_PUBLISH": publish,
        "REPO_OWNER_ID": "12345",
        "REPO_OWNER": "mihakralj",
    })
    result = subprocess.run(
        ["bash", str(VERSION_SCRIPT)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    values = {}
    if output.exists():
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    return result, values


def test_shared_build_version_sets_deterministic_trixie_timestamp_without_feed_read(tmp_path):
    result, values = _run_version_script(
        tmp_path, build_version="2026.12.20-2202"
    )

    assert result.returncode == 0, result.stderr
    assert values["build_version"] == "2026.12.20-2202-trixie"
    assert values["TIMESTAMP"] == "2026-12-20T22:02:00Z"
    assert values["candidate_id"] == "2026.12.20-2202"
    assert "PREVIOUS_SUCCESS_BUILD_TIMESTAMP" not in values


@pytest.mark.parametrize(
    ("build_version", "publish", "branch", "expected_error"),
    [
        ("2026.12.20-2202-trixie", "false", "trixie", "Use the shared"),
        ("2026.12.20-2202", "true", "trixie", "must not publish individually"),
        ("2026.02.30-2202", "false", "trixie", "not a valid UTC date"),
        ("2026.12.20-2202", "false", "rolling", "matching trixie branch"),
    ],
)
def test_shared_build_version_rejects_unsafe_inputs(
    tmp_path, build_version, publish, branch, expected_error
):
    result, _ = _run_version_script(
        tmp_path,
        build_version=build_version,
        publish=publish,
        branch=branch,
    )

    assert result.returncode != 0
    assert expected_error in result.stderr


def test_dispatch_and_reusable_workflows_forward_shared_stamp():
    dispatch = (ROOT / ".github/workflows/self-hosted-build.yml").read_text(encoding="utf-8")
    reusable = (ROOT / ".github/workflows/auto-build.yml").read_text(encoding="utf-8")

    assert "build_version:" in dispatch
    assert "build_version: ${{ github.event.inputs.build_version }}" in dispatch
    assert "INPUT_BUILD_VERSION: ${{ inputs.build_version || github.event.inputs.build_version }}" in reusable
    assert "INPUT_PUBLISH: ${{ inputs.publish }}" in reusable
    assert "retention-days: ${{ steps.set_env_variables.outputs.candidate_id != '' && 90 || 15 }}" in reusable
    assert "PREVIOUS_SUCCESS_BUILD_TIMESTAMP" not in (ROOT / "bin/ci-set-version.sh").read_text()
