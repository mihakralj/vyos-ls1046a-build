"""Tests for exact-merge assembled scan pin checks."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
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
        "counts": {tool: {"error": 0} for tool in ("ShellCheck", "Ruff", "Semgrep", "VyOS-Sanity")},
        "assembly": {
            "release_channel": "rolling",
            "vyos_build_commit": "a" * 40,
            "vyos_1x_commit": "b" * 40,
            "kernel_version": "6.18.68",
            "kernel_revision": "1",
        },
        "coderabbit": {
            "status": "ran",
            "targets": [{"target": "repo", "status": "review_completed"}],
        },
    }


def _pins():
    return {name: value for name, value in _report()["assembly"].items() if name != "release_channel"}


def test_exact_main_scan_must_match_rolling_image_inputs():
    result = main_scan.validate_main_scan_report(_report(), _pins(), "c" * 40)

    assert result == {"main_commit": "c" * 40, **_pins()}


@pytest.mark.parametrize("field,value", [
    ("vyos_build_commit", "d" * 40), ("kernel_version", "6.18.69"), ("kernel_revision", "2"),
])
def test_exact_main_scan_rejects_moving_upstream_revision(field, value):
    report = _report()
    report["assembly"][field] = value

    with pytest.raises(RuntimeError, match="different from the rolling ISO"):
        main_scan.validate_main_scan_report(report, _pins(), "c" * 40)


def test_exact_main_scan_rejects_incomplete_review():
    report = _report()
    report["coderabbit"]["targets"][0]["status"] = "incomplete"

    with pytest.raises(RuntimeError, match="CodeRabbit review"):
        main_scan.validate_main_scan_report(report, _pins(), "c" * 40)


@pytest.mark.parametrize("mode,error", [
    ("valid", None),
    ("wrong-digest", "digest"),
    ("invalid-pin", "invalid kernel_version"),
    ("wrong-channel", "does not identify the rolling channel"),
])
def test_main_pins_come_from_the_reviewed_build_scan(tmp_path, monkeypatch, capsys, mode, error):
    report = _report()
    if mode == "invalid-pin":
        report["assembly"]["kernel_version"] += "\nVYOS_BUILD_COMMIT=not-a-pin"
    if mode == "wrong-channel":
        report["assembly"]["release_channel"] = "trixie"
    data = json.dumps(report).encode()
    record = {
        "release_id": "2026.12.21-0457",
        "channels": {
            "rolling": {"scan": {
                "status": "PASS",
                "artifact": {"id": 123, "name": "verify-report-2026.12.21-0457-rolling"},
                "results_sha256": hashlib.sha256(data).hexdigest() if mode != "wrong-digest" else "0" * 64,
            }},
        },
    }

    def download(repo, artifact, destination):
        assert repo == "example/repo" and artifact == "123"
        destination.mkdir()
        (destination / "verify-results.json").write_bytes(data)

    monkeypatch.setattr(main_scan, "download_artifact", download)
    path = tmp_path / "2026.12.21-0457.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    outcome = main_scan.main(["--repo", "example/repo", "--record", str(path), "--emit-pins"])
    captured = capsys.readouterr()
    if error is None:
        assert outcome == 0
        assert dict(line.split("=", 1) for line in captured.out.splitlines()) == _pins()
        assert _pins()["vyos_build_commit"] not in (ROOT / "versions.lock").read_text(encoding="utf-8")
    else:
        assert outcome == 1
        assert error in captured.err
        assert not captured.out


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
