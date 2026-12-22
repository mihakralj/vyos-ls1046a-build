"""Tests for reservation of shared rolling/trixie candidate stamps."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/ci-check-release-id.py"
RELEASE_ID = "2026.12.20-1957"


@pytest.fixture
def fake_gh(tmp_path):
    executable = tmp_path / "gh"
    executable.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
joined = " ".join(args)
if os.environ.get("MOCK_API_ERROR") == "true":
    print("API unavailable", file=sys.stderr)
    sys.exit(1)
if "actions/artifacts?per_page=100" in joined:
    if os.environ.get("MOCK_BAD_ARTIFACT_JSON") == "true":
        print("not-json")
        sys.exit(0)
    for item in json.loads(os.environ["MOCK_ARTIFACTS"]):
        print(json.dumps(item))
elif "git/ref/tags/" in joined:
    if os.environ.get("MOCK_BAD_TAG_JSON") == "true":
        print("not-json")
        sys.exit(0)
    if os.environ.get("MOCK_TAG") == "true":
        print(json.dumps({"ref": "refs/tags/2026.12.20-1957-frontier"}))
    else:
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        sys.exit(1)
elif "contents/release-candidates/" in joined:
    if os.environ.get("MOCK_RECORD") == "true":
        print(json.dumps({"name": "2026.12.20-1957.json"}))
    else:
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        sys.exit(1)
else:
    print("unexpected gh arguments: " + joined, file=sys.stderr)
    sys.exit(2)
"""
    )
    executable.chmod(0o755)
    return executable.parent


def _run(fake_gh, **overrides):
    env = {
        **os.environ,
        "PATH": f"{fake_gh}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "owner/repo",
        "MOCK_ARTIFACTS": "[]",
        "MOCK_TAG": "false",
        "MOCK_RECORD": "false",
        **overrides,
    }
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--release-id", RELEASE_ID, "--channel", "rolling"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_candidate_stamp_is_available_when_no_prior_evidence_exists(fake_gh):
    result = _run(fake_gh)

    assert result.returncode == 0, result.stderr
    assert "is unused for rolling" in result.stdout


def test_candidate_stamp_cannot_replace_an_existing_iso_artifact(fake_gh):
    artifact = {
        "id": 123,
        "name": f"vyos-{RELEASE_ID}-rolling-arm64",
        "expired": True,
    }
    result = _run(fake_gh, MOCK_ARTIFACTS=json.dumps([artifact]))

    assert result.returncode != 0
    assert "already reserved" in result.stderr


@pytest.mark.parametrize("variable", ["MOCK_TAG", "MOCK_RECORD"])
def test_candidate_stamp_cannot_reuse_published_tag_or_pairing_record(fake_gh, variable):
    result = _run(fake_gh, **{variable: "true"})

    assert result.returncode != 0
    assert "already" in result.stderr


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"MOCK_API_ERROR": "true"}, "cannot list workflow artifacts: API unavailable"),
        ({"MOCK_BAD_ARTIFACT_JSON": "true"}, "artifact API returned invalid JSON"),
        ({"MOCK_BAD_TAG_JSON": "true"}, "gh api returned invalid JSON"),
        ({"GITHUB_REPOSITORY": "invalid"}, "--repo must be owner/name"),
    ],
)
def test_candidate_stamp_fails_closed_on_invalid_api_or_repository(fake_gh, override, message):
    result = _run(fake_gh, **override)

    assert result.returncode != 0
    assert message in result.stderr


def test_candidate_stamp_rejects_impossible_calendar_date(fake_gh):
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--release-id",
            "2026.99.99-1957",
            "--channel",
            "rolling",
        ],
        env={
            **os.environ,
            "PATH": f"{fake_gh}:{os.environ['PATH']}",
            "GITHUB_REPOSITORY": "owner/repo",
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "must be a valid UTC date and time" in result.stderr
