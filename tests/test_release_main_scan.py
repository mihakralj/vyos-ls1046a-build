"""Tests for exact-merge assembled scan pin checks."""

import hashlib
import importlib.util
import json
import subprocess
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


def test_github_helpers_report_failed_commands_and_invalid_json(monkeypatch):
    monkeypatch.setattr(
        main_scan.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["gh"], returncode=1, stdout="", stderr="API unavailable",
        ),
    )
    with pytest.raises(RuntimeError, match="API unavailable"):
        main_scan.command(["gh", "api"])

    monkeypatch.setattr(
        main_scan,
        "command",
        lambda _: subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout="not-json\n", stderr="",
        ),
    )
    with pytest.raises(RuntimeError, match="invalid JSON"):
        main_scan.api_lines("owner/repo", "actions/runs", ".workflow_runs[]")


def test_wait_for_exact_run_ignores_dispatch_and_waits_for_matching_push(monkeypatch):
    results = iter(
        [
            [
                {
                    "event": "workflow_dispatch",
                    "head_branch": "main",
                    "head_sha": "c" * 40,
                    "run_number": 99,
                },
                {
                    "event": "push",
                    "head_branch": "main",
                    "head_sha": "c" * 40,
                    "run_number": 10,
                    "status": "in_progress",
                },
            ],
            [
                {
                    "event": "push",
                    "head_branch": "main",
                    "head_sha": "c" * 40,
                    "run_number": 10,
                    "status": "completed",
                    "conclusion": "success",
                },
            ],
        ]
    )
    times = iter((10.0, 10.0))
    monkeypatch.setattr(main_scan, "api_lines", lambda *_: next(results))
    monkeypatch.setattr(main_scan.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(main_scan.time, "sleep", lambda _: None)

    run = main_scan.wait_for_exact_run("owner/repo", "c" * 40, 10)

    assert run["run_number"] == 10
    assert run["conclusion"] == "success"


def test_wait_for_exact_run_times_out_without_a_matching_push(monkeypatch):
    times = iter((10.0, 16.0))
    monkeypatch.setattr(main_scan, "api_lines", lambda *_: [])
    monkeypatch.setattr(main_scan.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(main_scan.time, "sleep", lambda _: None)

    with pytest.raises(RuntimeError, match="no successful verify-assembled run"):
        main_scan.wait_for_exact_run("owner/repo", "c" * 40, 5)


def test_wait_for_exact_run_rejects_failed_exact_push(monkeypatch):
    monkeypatch.setattr(
        main_scan,
        "api_lines",
        lambda *_: [
            {
                "event": "push",
                "head_branch": "main",
                "head_sha": "c" * 40,
                "run_number": 10,
                "status": "completed",
                "conclusion": "failure",
            }
        ],
    )

    with pytest.raises(RuntimeError, match="completed with 'failure'"):
        main_scan.wait_for_exact_run("owner/repo", "c" * 40, 10)


def test_rolling_scan_pins_verifies_recorded_report_digest(tmp_path, monkeypatch):
    data = json.dumps(_report()).encode()
    record = {
        "release_id": "2026.12.21-0457",
        "channels": {
            "rolling": {
                "scan": {
                    "status": "PASS",
                    "artifact": {
                        "id": "123",
                        "name": "verify-report-2026.12.21-0457-rolling",
                    },
                    "results_sha256": hashlib.sha256(data).hexdigest(),
                }
            }
        },
    }

    def download(repo, artifact, destination):
        assert repo == "owner/repo"
        assert artifact == "123"
        destination.mkdir()
        (destination / "verify-results.json").write_bytes(data)

    monkeypatch.setattr(main_scan, "download_artifact", download)
    pins = main_scan.rolling_scan_pins("owner/repo", record, tmp_path / "rolling")
    assert pins == _pins()

    record["channels"]["rolling"]["scan"]["results_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="digest differs"):
        main_scan.rolling_scan_pins("owner/repo", record, tmp_path / "different")


def test_rolling_scan_pins_rejects_non_object_report(tmp_path, monkeypatch):
    data = b"[]"
    record = {
        "release_id": "2026.12.21-0457",
        "channels": {
            "rolling": {
                "scan": {
                    "status": "PASS",
                    "artifact": {
                        "id": "123",
                        "name": "verify-report-2026.12.21-0457-rolling",
                    },
                    "results_sha256": hashlib.sha256(data).hexdigest(),
                }
            }
        },
    }

    def download(repo, artifact, destination):
        destination.mkdir()
        (destination / "verify-results.json").write_bytes(data)

    monkeypatch.setattr(main_scan, "download_artifact", download)
    with pytest.raises(RuntimeError, match="rolling build scan report is not a JSON object"):
        main_scan.rolling_scan_pins("owner/repo", record, tmp_path / "rolling")


def test_main_verifies_exact_main_run_and_writes_read_only_report(tmp_path, monkeypatch, capsys):
    report_bytes = json.dumps(_report()).encode()
    record = {
        "release_id": "2026.12.21-0457",
        "channels": {
            "rolling": {
                "scan": {
                    "status": "PASS",
                    "artifact": {
                        "id": "123",
                        "name": "verify-report-2026.12.21-0457-rolling",
                    },
                    "results_sha256": hashlib.sha256(report_bytes).hexdigest(),
                }
            }
        },
    }
    record_path = tmp_path / "candidate.json"
    record_path.write_text(json.dumps(record), encoding="utf-8")
    output_path = tmp_path / "output" / "main-verification.json"

    def download(repo, artifact, destination):
        assert repo == "owner/repo"
        destination.mkdir()
        (destination / "verify-results.json").write_bytes(report_bytes)

    monkeypatch.setattr(main_scan, "download_artifact", download)
    monkeypatch.setattr(
        main_scan,
        "wait_for_exact_run",
        lambda *_: {"id": 2001, "run_attempt": 2, "run_number": 42},
    )
    monkeypatch.setattr(
        main_scan,
        "api_lines",
        lambda *_: [
            {
                "id": 456,
                "name": "verify-report-main-42",
                "expired": False,
            }
        ],
    )

    result = main_scan.main(
        [
            "--repo",
            "owner/repo",
            "--record",
            str(record_path),
            "--output",
            str(output_path),
            "--head-sha",
            "c" * 40,
        ]
    )

    assert result == 0
    captured = capsys.readouterr()
    assert '"published": false' in captured.out
    saved = json.loads(output_path.read_text(encoding="utf-8"))
    assert saved["main_verification"]["run_id"] == "2001"
    assert saved["main_verification"]["run_attempt"] == "2"
    assert saved["main_verification"]["artifact_id"] == "456"
    assert saved["main_verification"]["sonar_gate"] == "PASS"


def test_main_stops_when_rolling_scan_cannot_be_bound_to_the_record(
    tmp_path, monkeypatch, capsys
):
    record_path = tmp_path / "candidate.json"
    record_path.write_text(json.dumps({"release_id": "2026.12.21-0457"}), encoding="utf-8")
    monkeypatch.setattr(
        main_scan,
        "rolling_scan_pins",
        lambda *_: (_ for _ in ()).throw(RuntimeError("rolling evidence unavailable")),
    )

    result = main_scan.main(
        [
            "--repo",
            "owner/repo",
            "--record",
            str(record_path),
            "--output",
            str(tmp_path / "output.json"),
            "--emit-pins",
        ]
    )

    assert result == 1
    assert "rolling evidence unavailable" in capsys.readouterr().err
    assert not (tmp_path / "output.json").exists()


def test_main_push_verification_keeps_its_sonar_gate_enabled():
    workflow = (ROOT / ".github/workflows/verify-assembled.yml").read_text(encoding="utf-8")

    assert "github.ref == 'refs/heads/main'" in workflow
    assert "Enforce requested Sonar quality gate" in workflow


@pytest.mark.parametrize("contents", ["not-json", "[]"])
def test_main_rejects_unreadable_or_non_object_pairing_records(
    tmp_path, capsys, contents
):
    record = tmp_path / "candidate.json"
    record.write_text(contents, encoding="utf-8")

    result = main_scan.main(
        [
            "--repo",
            "owner/repo",
            "--record",
            str(record),
            "--output",
            str(tmp_path / "output.json"),
            "--head-sha",
            "c" * 40,
        ]
    )

    assert result == 1
    assert "ERROR:" in capsys.readouterr().err


@pytest.mark.parametrize("scenario", ["invalid-run", "missing-artifact"])
def test_main_rejects_unbound_exact_run_evidence(
    tmp_path, monkeypatch, capsys, scenario
):
    record = tmp_path / "candidate.json"
    record.write_text(json.dumps({"release_id": "2026.12.21-0457"}), encoding="utf-8")
    monkeypatch.setattr(main_scan, "rolling_scan_pins", lambda *_: _pins())
    if scenario == "invalid-run":
        monkeypatch.setattr(
            main_scan,
            "wait_for_exact_run",
            lambda *_: {"id": "invalid", "run_attempt": "1", "run_number": "42"},
        )
    else:
        monkeypatch.setattr(
            main_scan,
            "wait_for_exact_run",
            lambda *_: {"id": "2001", "run_attempt": "1", "run_number": "42"},
        )
        monkeypatch.setattr(main_scan, "api_lines", lambda *_: [])

    result = main_scan.main(
        [
            "--repo",
            "owner/repo",
            "--record",
            str(record),
            "--output",
            str(tmp_path / "output.json"),
            "--head-sha",
            "c" * 40,
        ]
    )

    assert result == 1
    assert "ERROR:" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("report", "pins", "head_sha", "message"),
    [
        (None, _pins(), "c" * 40, "not a JSON object"),
        (_report(), _pins(), "invalid", "merge SHA is invalid"),
        (_report(), {"kernel_revision": "9"}, "c" * 40, "different from the rolling ISO"),
    ],
)
def test_exact_main_scan_report_requires_valid_object_pins_and_sha(
    report, pins, head_sha, message
):
    with pytest.raises(RuntimeError, match=message):
        main_scan.validate_main_scan_report(report, pins, head_sha)


def test_rolling_scan_pins_reject_unbound_or_invalid_artifact_metadata(tmp_path):
    with pytest.raises(RuntimeError, match="not recorded as PASS"):
        main_scan.rolling_scan_pins(
            "owner/repo", {"release_id": "2026.12.21-0457"}, tmp_path / "scan"
        )
    record = {
        "release_id": "2026.12.21-0457",
        "channels": {"rolling": {"scan": {"status": "PASS", "artifact": {}}}},
    }
    with pytest.raises(RuntimeError, match="artifact ID/name is invalid"):
        main_scan.rolling_scan_pins("owner/repo", record, tmp_path / "scan")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--repo", "invalid", "--record", "candidate.json", "--emit-pins"],
         "--repo must be owner/name"),
        (["--repo", "owner/repo", "--record", "candidate.json", "--timeout-seconds", "0",
          "--emit-pins"],
         "--timeout-seconds must be positive"),
        (["--repo", "owner/repo", "--record", "candidate.json", "--output", "report.json"],
         "requires --output and a full lowercase Git SHA"),
    ],
)
def test_main_rejects_invalid_verification_context(args, message, capsys):
    with pytest.raises(SystemExit):
        main_scan.main(args)
    assert message in capsys.readouterr().err
