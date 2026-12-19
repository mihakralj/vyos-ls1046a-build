import json
from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.host
SCRIPT = Path(__file__).resolve().parents[1] / "bin/ci-check-coderabbit.py"
VERIFY = Path(__file__).resolve().parents[1] / "bin/verify-assembled.sh"


@pytest.mark.parametrize(
    ("status", "targets", "expected"),
    [
        ("ran", [{"target": "repo", "status": "review_completed"}], 0),
        ("skipped", [], 1),
        ("ran", [], 1),
        ("ran", [{"target": "repo", "status": "incomplete"}], 1),
        ("ran", [{"target": "repo", "status": "review_completed"},
                 {"target": "vyos-1x", "status": "error"}], 1),
    ],
)
def test_required_review_requires_all_targets_completed(tmp_path, status, targets, expected):
    report = tmp_path / "verify-results.json"
    report.write_text(json.dumps({"coderabbit": {"status": status, "targets": targets}}))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), report.name],
        cwd=tmp_path, capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == expected, result.stderr


def test_rejects_report_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report = tmp_path / "verify-results.json"
    report.write_text(json.dumps({
        "coderabbit": {
            "status": "ran",
            "targets": [{"target": "repo", "status": "review_completed"}],
        },
    }))

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(report)],
        cwd=workspace, capture_output=True, text=True, timeout=5,
    )

    assert result.returncode != 0


@pytest.mark.parametrize("error_first", [True, False])
@pytest.mark.parametrize("error_status", ["error", "review_completed"])
def test_review_error_is_not_hidden_by_completion(tmp_path, error_first, error_status):
    review_dir = tmp_path / "raw" / "coderabbit"
    review_dir.mkdir(parents=True)
    events = [
        {"type": "error", "status": error_status, "message": "review failed"},
        {"type": "complete", "status": "review_completed"},
    ]
    if not error_first:
        events.reverse()
    (review_dir / "repo.ndjson").write_text(
        "".join(json.dumps(event) + "\n" for event in events)
    )
    script = VERIFY.read_text()
    parser = script.split("# 5. Parse CodeRabbit NDJSON streams (if any)\n", 1)[1]
    parser = parser.split("# Strip internal _dedup key", 1)[0]
    scope = {
        "report": tmp_path, "repo_root": tmp_path, "assembled": tmp_path,
        "json": json, "cr_status": "ran", "cr_reason": "", "fail_on_cr": "none",
    }

    exec(compile(parser, str(VERIFY), "exec"), scope)

    assert scope["cr_status"] == "incomplete"
    assert scope["cr_reviews"][0]["status"] == "error"
