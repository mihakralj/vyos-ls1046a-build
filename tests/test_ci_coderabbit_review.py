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


def run_review(tmp_path, files, *, login, key=""):
    """Run the CodeRabbit section of verify-assembled.sh against a fake CLI."""
    repo = tmp_path / "repo"
    report = tmp_path / "report"
    assembled = tmp_path / "assembled"
    for tree in ("linux", "vyos-1x", "vyos-build"):
        (assembled / tree / ".git").mkdir(parents=True)
    report.mkdir()
    (assembled / "assembly-manifest.json").write_text('{"baseline_ref": "base"}')
    git = ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    subprocess.run([*git, "tag", "base"], check=True)
    for number in range(files):
        (repo / f"f{number}").write_text("x\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "change"], check=True)
    tools = tmp_path / "tools"
    tools.mkdir()
    cli = tools / "coderabbit"
    cli.write_text(
        "#!/bin/sh\n"
        f"if [ \"$1\" = auth ]; then echo '{{\"authenticated\": {str(login).lower()}}}'; exit; fi\n"
        f"echo \"$@\" >> {tmp_path}/calls\n"
        "echo '{\"type\":\"complete\",\"status\":\"review_completed\"}'\n"
    )
    cli.chmod(0o755)
    section = VERIFY.read_text().split("# ── 8. Optional: Run CodeRabbit", 1)[1].split("\n", 1)[1]
    section = section.split("# ── 8c. Optional: Prepare SonarQube", 1)[0]
    script = (
        "set -euo pipefail\nhdr() { :; }\nRUN_CODERABBIT=1\nREQUIRE_CODERABBIT=1\n"
        f"REPO_ROOT='{repo}'\nREPORT_DIR='{report}'\nASSEMBLED_DIR='{assembled}'\n" + section
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=30,
        env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path),
             "GITHUB_ACTIONS": "true", "CODERABBIT_KEY": key},
    )
    calls = tmp_path / "calls"
    return done, calls.read_text().splitlines() if calls.exists() else []


@pytest.mark.parametrize(("login", "key", "files"), [(True, "", 60), (False, "k", 50)])
def test_release_review_is_one_repository_review(tmp_path, login, key, files):
    done, calls = run_review(tmp_path, files, login=login, key=key)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 1
    assert "--use-credits" not in calls[0]
    assert ("--api-key" in calls[0]) == bool(key)


@pytest.mark.parametrize(("login", "key", "files"), [(True, "", 301), (False, "k", 51)])
def test_oversized_review_stops_before_it_costs_anything(tmp_path, login, key, files):
    done, calls = run_review(tmp_path, files, login=login, key=key)
    assert done.returncode != 0
    assert calls == []
    assert f"{files} files" in done.stderr


def test_builds_review_only_on_request():
    root = VERIFY.parents[1]
    build = (root / ".github/workflows/auto-build.yml").read_text()
    assert 'if [ "$RUN_CR_INPUT" = "true" ]; then' in build
    assert "IS_PUBLISH_REF" not in build
