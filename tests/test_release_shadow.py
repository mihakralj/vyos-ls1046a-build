"""Tests for the read-only main-branch candidate shadow check."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/ci-check-release-candidate-merge.py"
RELEASE_ID = "2026.12.20-1957"


def _git(repo, *args):
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _report():
    return {
        "schema_version": 2,
        "validated_utc": "2026-12-20T19:57:00Z",
        "release_id": RELEASE_ID,
        "release_tag": f"{RELEASE_ID}-frontier",
        "validation_status": "PASS",
        "channels": {
            channel: {
                "channel": channel,
                "build_version": f"{RELEASE_ID}-{channel}",
                "iso": f"vyos-{RELEASE_ID}-{channel}-arm64.iso",
                "iso_sha256": "a" * 64,
                "source_commit": "0" * 40,
                "run": {"id": "1001", "attempt": "1"},
                "artifact": {
                    "id": "2001",
                    "name": f"vyos-{RELEASE_ID}-{channel}-arm64",
                },
                "qualification": {
                    "status": "PASS",
                    "filename": f"{channel}.qual.json",
                    "sha256": "b" * 64,
                },
                "scan": {
                    "status": "PASS",
                    "run": {"id": "1001", "attempt": "1"},
                    "artifact": {
                        "id": "3001",
                        "name": f"verify-report-{RELEASE_ID}-{channel}",
                    },
                    "results_sha256": "c" * 64,
                },
                "build_profile": {"kunit": False, "kasan": False},
            }
            for channel in ("rolling", "trixie")
        },
    }


@pytest.fixture
def candidate_merge(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--quiet")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "README").write_text("candidate build source\n")
    _git(repo, "add", "README")
    _git(repo, "commit", "--quiet", "-m", "candidate source")
    source_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/trixie", source_sha)

    report_dir = repo / "release-candidates"
    report_dir.mkdir()
    report = _report()
    for candidate in report["channels"].values():
        candidate["source_commit"] = source_sha
    (report_dir / f"{RELEASE_ID}.json").write_text(json.dumps(report))
    (repo / "version.json").write_text("legacy feed\n")
    _git(repo, "add", "release-candidates", "version.json")
    _git(repo, "commit", "--quiet", "-m", "merge candidate report")
    main_sha = _git(repo, "rev-parse", "HEAD")
    return repo, source_sha, main_sha


def _run(repo, base_sha, head_sha):
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--base-sha",
            base_sha,
            "--head-sha",
            head_sha,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def test_candidate_report_on_main_passes_without_publish_side_effects(candidate_merge):
    repo, source_sha, main_sha = candidate_merge

    result = _run(repo, source_sha, main_sha)

    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["shadow_checks"][0]["shadow_status"] == "PASS"
    assert summary["shadow_checks"][0]["published"] is False


def test_candidate_merge_rejects_build_input_drift(candidate_merge):
    repo, source_sha, _ = candidate_merge
    (repo / "versions.lock").write_text("changed build pin\n")
    _git(repo, "add", "versions.lock")
    _git(repo, "commit", "--quiet", "-m", "change build input")
    main_sha = _git(repo, "rev-parse", "HEAD")

    result = _run(repo, source_sha, main_sha)

    assert result.returncode != 0
    assert "main differs from the ISO's rolling source" in result.stderr


def test_candidate_merge_rejects_unmerged_trixie_source(candidate_merge):
    repo, source_sha, main_sha = candidate_merge
    report_path = repo / "release-candidates" / f"{RELEASE_ID}.json"
    report = json.loads(report_path.read_text())
    report["channels"]["trixie"]["source_commit"] = main_sha
    report_path.write_text(json.dumps(report))
    _git(repo, "add", str(report_path.relative_to(repo)))
    _git(repo, "commit", "--quiet", "-m", "tamper source reference")
    head = _git(repo, "rev-parse", "HEAD")

    result = _run(repo, source_sha, head)

    assert result.returncode != 0
    assert "trixie: source commit is not an ancestor" in result.stderr


def test_candidate_merge_rejects_trixie_build_input_drift(candidate_merge):
    repo, source_sha, main_sha = candidate_merge
    _git(repo, "checkout", "--quiet", "--detach", source_sha)
    (repo / "versions.lock").write_text("changed trixie build pin\n")
    _git(repo, "add", "versions.lock")
    _git(repo, "commit", "--quiet", "-m", "change trixie build input")
    trixie_tip = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/trixie", trixie_tip)
    _git(repo, "checkout", "--quiet", main_sha)

    result = _run(repo, source_sha, main_sha)

    assert result.returncode != 0
    assert "trixie differs from the ISO's source in build inputs" in result.stderr
