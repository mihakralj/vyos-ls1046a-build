"""Tests for exact-merge assembled scan pin checks."""

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ci_check_release_candidate_main_scan",
    ROOT / "bin/ci-check-release-candidate-main-scan.py",
)
assert SPEC is not None and SPEC.loader is not None
main_scan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(main_scan)


def _report():
    return {
        "passed": True,
        "total_errors": 0,
        "assembly": {
            "release_channel": "rolling",
            "vyos_build_commit": "a" * 40,
            "vyos_1x_commit": "b" * 40,
        },
        "coderabbit": {
            "status": "ran",
            "targets": [{"target": "repo", "status": "review_completed"}],
        },
    }


def _manifest():
    return {
        "revisions": {
            "vyos_build_commit": "a" * 40,
            "vyos_1x": {"pinned_commit": "b" * 40},
        },
    }


def test_exact_main_scan_must_match_rolling_image_inputs():
    result = main_scan.validate_main_scan_report(_report(), _manifest(), "c" * 40)

    assert result == {
        "main_commit": "c" * 40,
        "vyos_build_commit": "a" * 40,
        "vyos_1x_commit": "b" * 40,
    }


def test_exact_main_scan_rejects_moving_upstream_revision():
    report = _report()
    report["assembly"]["vyos_build_commit"] = "d" * 40

    with pytest.raises(RuntimeError, match="different from the rolling ISO"):
        main_scan.validate_main_scan_report(report, _manifest(), "c" * 40)


def test_exact_main_scan_rejects_incomplete_review():
    report = _report()
    report["coderabbit"]["targets"][0]["status"] = "incomplete"

    with pytest.raises(RuntimeError, match="CodeRabbit review"):
        main_scan.validate_main_scan_report(report, _manifest(), "c" * 40)


def test_only_exact_push_run_can_satisfy_the_main_gate():
    runs = [
        {"event": "workflow_dispatch", "head_branch": "main", "head_sha": "a" * 40, "run_number": 99},
        {"event": "push", "head_branch": "main", "head_sha": "b" * 40, "run_number": 10},
        {"event": "push", "head_branch": "main", "head_sha": "c" * 40, "run_number": 11},
    ]

    selected = main_scan.exact_push_run(runs, "c" * 40)

    assert selected is runs[2]
    assert main_scan.exact_push_run(runs, "a" * 40) is None


def test_main_push_verification_keeps_its_sonar_gate_enabled():
    workflow = (ROOT / ".github/workflows/verify-assembled.yml").read_text(encoding="utf-8")

    assert "github.ref == 'refs/heads/main'" in workflow
    assert "Enforce requested Sonar quality gate" in workflow
