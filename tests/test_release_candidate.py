import json
import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
VERSION_SCRIPT = ROOT / "bin/ci-set-version.sh"


def _run_version_script(tmp_path, *, release_id, build_version="", publish="false"):
    output = tmp_path / "github-output"
    env_file = tmp_path / "github-env"
    (tmp_path / "version-trixie.json").write_text(
        json.dumps([{"timestamp": "2026-12-19T00:00:00Z"}]), encoding="utf-8"
    )
    env = os.environ.copy()
    env.update({
        "GITHUB_ENV": str(env_file),
        "GITHUB_OUTPUT": str(output),
        "GITHUB_REF_NAME": "trixie",
        "INPUT_BUILD_BY": "",
        "INPUT_BUILD_VERSION": build_version,
        "INPUT_RELEASE_ID": release_id,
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


def test_shared_release_id_sets_deterministic_trixie_timestamp_and_keeps_feed_timestamp(tmp_path):
    result, values = _run_version_script(
        tmp_path, release_id="2026.12.20-2202"
    )

    assert result.returncode == 0, result.stderr
    assert values["build_version"] == "2026.12.20-2202-trixie"
    assert values["TIMESTAMP"] == "2026-12-20T22:02:00Z"
    assert values["PREVIOUS_SUCCESS_BUILD_TIMESTAMP"] == "2026-12-19T00:00:00Z"


@pytest.mark.parametrize(
    ("release_id", "build_version", "publish", "expected_error"),
    [
        ("2026.12.20-2202", "2026.12.20-2202-trixie", "false", "Do not set both"),
        ("2026.12.20-2202", "", "true", "must not publish individually"),
        ("2026.02.30-2202", "", "false", "not a valid UTC date"),
    ],
)
def test_shared_release_id_rejects_unsafe_inputs(
    tmp_path, release_id, build_version, publish, expected_error
):
    result, _ = _run_version_script(
        tmp_path,
        release_id=release_id,
        build_version=build_version,
        publish=publish,
    )

    assert result.returncode != 0
    assert expected_error in result.stderr


def test_dispatch_and_reusable_workflows_forward_candidate_inputs():
    dispatch = (ROOT / ".github/workflows/self-hosted-build.yml").read_text(encoding="utf-8")
    reusable = (ROOT / ".github/workflows/auto-build.yml").read_text(encoding="utf-8")

    assert "release_id:" in dispatch
    assert "release_id: ${{ github.event.inputs.release_id }}" in dispatch
    assert "release_id:" in reusable
    assert "INPUT_RELEASE_ID: ${{ inputs.release_id || github.event.inputs.release_id }}" in reusable
    assert "INPUT_PUBLISH: ${{ inputs.publish }}" in reusable
    assert "retention-days: ${{ inputs.release_id != '' && 90 || 15 }}" in reusable
