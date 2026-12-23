import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/ci-codacy-report.py"


@pytest.fixture
def reports(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", root], check=True)
    for name in ("script.sh", "module.py", "driver.c", "local.py"):
        (root / name).write_text("tracked or local\n")
    (root / "link.py").symlink_to(tmp_path / "outside.py")
    subprocess.run(
        ["git", "-C", root, "add", "script.sh", "module.py", "driver.c", "link.py"], check=True,
    )
    subprocess.run(
        ["git", "-C", root, "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "commit", "-qm", "test inputs"],
        check=True,
    )
    report = tmp_path / "report"
    report.mkdir()
    (report / "python-coverage.xml").write_text(
        '<coverage><packages><package><classes>'
        '<class filename="module.py"><lines><line number="1" hits="4"/>'
        '<line number="2" hits="0"/></lines></class>'
        '<class filename="local.py"><lines><line number="1" hits="9"/></lines></class>'
        '<class filename="link.py"><lines><line number="1" hits="9"/></lines></class>'
        '</classes></package></packages></coverage>'
    )
    (report / "driver-coverage.xml").write_text(
        '<coverage version="1"><file path="driver.c"><lineToCover lineNumber="1" covered="true"/>'
        '<lineToCover lineNumber="2" covered="false"/></file></coverage>'
    )
    (report / "verify-results.json").write_text(json.dumps({"findings": [
        {"tool": "ShellCheck", "tree": "repo", "file": "script.sh", "line": 2,
         "severity": "warning", "rule": "SC2086", "message": "do not export diagnostic text"},
        {"tool": "Ruff", "tree": "repo", "file": "module.py", "line": 3,
         "severity": "error", "rule": "F821"},
        {"tool": "Ruff", "tree": "repo", "file": "local.py", "line": 1,
         "severity": "warning", "rule": "F821"},
        {"tool": "Ruff", "tree": "linux", "file": "module.py", "line": 1,
         "severity": "warning", "rule": "F821"},
        {"tool": "CodeRabbit", "tree": "repo", "file": "script.sh", "line": 1,
         "severity": "warning", "rule": "CR-MAJOR"},
    ]}))
    return root, report, tmp_path / "upload"


def test_exports_tracked_line_coverage_and_supported_local_findings(reports):
    root, report, output = reports
    result = subprocess.run(
        [sys.executable, SCRIPT, report, output], cwd=root,
        capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (output / "c.lcov").read_text().splitlines() == [
        "SF:driver.c", "DA:1,1", "DA:2,0", "end_of_record",
    ]
    assert (output / "python.lcov").read_text().splitlines() == [
        "SF:module.py", "DA:1,4", "DA:2,0", "end_of_record",
    ]
    sarif = (output / "analysis.sarif").read_text()
    runs = {run["tool"]["driver"]["name"]: run["results"] for run in json.loads(sarif)["runs"]}
    assert set(runs) == {"ShellCheck", "ruff"}
    for tool, rule, level, uri, line in (
        ("ShellCheck", "SC2086", "warning", "script.sh", 2),
        ("ruff", "F821", "error", "module.py", 3),
    ):
        finding, = runs[tool]
        assert finding["ruleId"] == rule
        assert finding["level"] == level
        location, = finding["locations"]
        assert location["physicalLocation"] == {
            "artifactLocation": {"uri": uri}, "region": {"startLine": line},
        }
    assert "do not export diagnostic text" not in sarif


def test_refuses_to_export_malformed_coverage(reports):
    root, report, output = reports
    (report / "driver-coverage.xml").write_text(
        '<coverage><file path="driver.c"><lineToCover lineNumber="1" covered="unknown"/>'
        '</file></coverage>'
    )
    result = subprocess.run(
        [sys.executable, SCRIPT, report, output], cwd=root,
        capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 1
    assert "invalid covered value" in result.stderr
    assert not output.exists()


def test_refuses_coverage_with_entity_declarations(reports):
    root, report, output = reports
    (report / "python-coverage.xml").write_text(
        '<!DOCTYPE coverage [<!ENTITY n "1">]>'
        '<coverage><packages><package><classes><class filename="module.py"><lines>'
        '<line number="&n;" hits="1"/></lines></class></classes></package></packages></coverage>'
    )
    result = subprocess.run(
        [sys.executable, SCRIPT, report, output], cwd=root,
        capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 1
    assert not output.exists()


@pytest.mark.parametrize(("account", "exit_code", "message", "expected"), [
    ("", 0, "Uploaded 2 issues", 0),
    ("account-fixture", 0, "Uploaded 2 issues", 0),
    ("", 0, "Note: results were sent but finalization did not confirm", 1),
    ("", 2, "Could not upload findings", 2),
])
def test_upload_requires_confirmed_finalization(tmp_path, account, exit_code, message, expected):
    workflow = yaml.safe_load((ROOT / ".github/workflows/verify-assembled.yml").read_text())
    upload = next(step for step in workflow["jobs"]["codacy"]["steps"] if step.get("id") == "analysis")
    client = tmp_path / "codacy-cli/node_modules/.bin/codacy-analysis"
    client.parent.mkdir(parents=True)
    client.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$RUNNER_TEMP/args"\n'
        'printf "%s\\n" "$CLI_MESSAGE"\nexit "$CLI_EXIT"\n'
    )
    client.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", upload["run"]],
        env={**os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_SHA": "a" * 40,
             "CODACY_API_TOKEN": account, "GITHUB_REPOSITORY_OWNER": "owner",
             "GITHUB_REPOSITORY": "owner/project",
             "CLI_MESSAGE": message, "CLI_EXIT": str(exit_code)},
        capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert message in result.stdout
    args = (tmp_path / "args").read_text().splitlines()
    assert args[4:] == (["--repository", "gh", "owner", "project"] if account else [])


@pytest.mark.parametrize(("project", "account", "expected"), [
    ("project-fixture", "account-fixture", "auth=repository\n"),
    ("", "account-fixture", "auth=account\n"),
    ("", "", ""),
])
def test_selects_codacy_credentials_without_exporting_tokens(tmp_path, project, account, expected):
    workflow = yaml.safe_load((ROOT / ".github/workflows/verify-assembled.yml").read_text())
    step = next(step for step in workflow["jobs"]["codacy"]["steps"] if step.get("id") == "credentials")
    output = tmp_path / "github-output"
    output.touch()
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={**os.environ, "GITHUB_OUTPUT": str(output), "CODACY_PROJECT_TOKEN": project,
             "CODACY_API_TOKEN": account},
        capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text() == expected
    assert result.stdout == ""
