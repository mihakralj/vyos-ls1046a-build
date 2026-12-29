"""Tests for the read-only main-branch candidate shadow check."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
SCRIPT = ROOT / "bin/ci-check-release-candidate-merge.py"
RELEASE_ID = "2026.12.20-1957"
SPEC = importlib.util.spec_from_file_location("ci_check_release_candidate_merge", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
shadow = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(shadow)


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


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("invalid-date", "not a valid date and time"),
        ("wrong-schema", "schema-2"),
        ("wrong-tag", "release_tag"),
        ("naive-time", "ISO-8601 timestamp"),
        ("wrong-channels", "exactly rolling and trixie"),
        ("bad-channel", "candidate channel does not match"),
        ("bad-build", "build_version does not match"),
        ("bad-iso", "ISO filename does not match"),
        ("bad-iso-digest", "ISO SHA-256 is invalid"),
        ("bad-commit", "source commit is invalid"),
        ("bad-run", "run ID/attempt is invalid"),
        ("bad-artifact", "artifact ID/name is invalid"),
        ("bad-qualification", "qualification is not recorded as PASS"),
        ("bad-scan", "assembled-source scan is not recorded as PASS"),
        ("debug-build", "not recorded as a production build"),
    ],
)
def test_candidate_report_validation_rejects_bad_release_evidence(case, message):
    report = _report()
    path = Path(f"{RELEASE_ID}.json")
    channel = report["channels"]["rolling"]
    if case == "invalid-date":
        report["release_id"] = "2026.13.20-1957"
        path = Path("2026.13.20-1957.json")
    elif case == "wrong-schema":
        report["schema_version"] = 1
    elif case == "wrong-tag":
        report["release_tag"] = "other-frontier"
    elif case == "naive-time":
        report["validated_utc"] = "2026-12-20T19:57:00"
    elif case == "wrong-channels":
        del report["channels"]["trixie"]
    elif case == "bad-channel":
        channel["channel"] = "trixie"
    elif case == "bad-build":
        channel["build_version"] = "2026.12.19-0100-rolling"
    elif case == "bad-iso":
        channel["iso"] = "unexpected.iso"
    elif case == "bad-iso-digest":
        channel["iso_sha256"] = "not-a-digest"
    elif case == "bad-commit":
        channel["source_commit"] = "not-a-commit"
    elif case == "bad-run":
        channel["run"]["attempt"] = "0"
    elif case == "bad-artifact":
        channel["artifact"]["id"] = "0"
    elif case == "bad-qualification":
        channel["qualification"]["status"] = "PENDING"
    elif case == "bad-scan":
        channel["scan"]["status"] = "PENDING"
    elif case == "debug-build":
        channel["build_profile"]["kunit"] = True

    errors = []
    shadow.validate_report(path, report, errors)
    assert any(message in error for error in errors)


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
    (report_dir / f"{RELEASE_ID}.md").write_text(
        "## Highlights\n\n- One\n\n## What's New in This Build\n\n- Two\n"
    )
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


def test_candidate_merge_rejects_a_release_without_notes(candidate_merge):
    repo, source_sha, _ = candidate_merge
    _git(repo, "rm", "--quiet", f"release-candidates/{RELEASE_ID}.md")
    _git(repo, "commit", "--quiet", "-m", "drop the notes")

    result = _run(repo, source_sha, _git(repo, "rev-parse", "HEAD"))

    assert result.returncode != 0
    assert f"release notes are missing: release-candidates/{RELEASE_ID}.md" in result.stderr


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


def test_candidate_merge_allows_and_reports_release_tooling_drift(candidate_merge):
    repo, source_sha, _ = candidate_merge
    for name in (
        ".github/workflows/release-publish-pair.yml",
        "bin/ci-prepare-release.py",
        "docs/notes.md",
    ):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("tooling change\n")
        _git(repo, "add", name)
    _git(repo, "commit", "--quiet", "-m", "change release tooling")
    main_sha = _git(repo, "rev-parse", "HEAD")

    result = _run(repo, source_sha, main_sha)

    assert result.returncode == 0, result.stderr
    check = json.loads(result.stdout)["shadow_checks"][0]
    assert check["tooling_differences"] == [
        ".github/workflows/release-publish-pair.yml",
        "bin/ci-prepare-release.py",
        "docs/notes.md",
        f"release-candidates/{RELEASE_ID}.md",
    ]


@pytest.mark.parametrize(
    "name",
    [
        "bin/ci-setup-kernel.sh",
        "bin/ci-build-iso.sh",
        "bin/ci-build-packages.sh",
        "bin/ci-pick-packages.sh",
        ".github/workflows/auto-build.yml",
        ".github/workflows/self-hosted-build.yml",
        "data/vyos-1x-001.patch",
    ],
)
def test_candidate_merge_rejects_iso_content_drift(candidate_merge, name):
    repo, source_sha, _ = candidate_merge
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("iso content change\n")
    _git(repo, "add", name)
    _git(repo, "commit", "--quiet", "-m", "change iso content input")
    main_sha = _git(repo, "rev-parse", "HEAD")

    result = _run(repo, source_sha, main_sha)

    assert result.returncode != 0
    assert name in result.stderr
