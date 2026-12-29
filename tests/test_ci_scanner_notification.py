import ast
import io
import json
from pathlib import Path
import shutil
import subprocess
import urllib.parse
import urllib.request

import pytest
import yaml

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/verify-assembled.yml"


def notifier_steps():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    return workflow["jobs"]["notify"]["steps"]


def notifier_tree():
    run = next(step["run"] for step in notifier_steps() if step.get("name") == "Notify Discord CI channel")
    python = run.split("PAYLOAD=$(python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    return ast.parse(python)


def test_sonar_snapshot_is_available_when_the_run_skips_sonar():
    step = next(step for step in notifier_steps()
                if step.get("name", "").startswith("Capture Sonar snapshot"))
    assert "if" not in step


def test_scan_notification_ignores_stale_badge_image(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    (work / "sonar-badges.png").touch()
    nodes = notifier_tree().body
    start = next(index for index, node in enumerate(nodes)
                 if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "embed" for target in node.targets))
    fields = [{"name": "SonarQube main", "value": "**Coverage** `8.1%`"}]
    scope = {"title": "CI report", "color": 0, "fields": fields, "footer_time": "", "json": json, "Path": Path}
    exec(compile(ast.Module(body=nodes[start:], type_ignores=[]), "<notifier>", "exec"), scope)

    payload = json.loads(capsys.readouterr().out)
    assert payload["embeds"][0]["fields"] == fields
    assert "image" not in payload["embeds"][0]
    assert "attachments" not in payload


def test_code_scanning_query_uses_scanned_branch():
    function = next(node for node in notifier_tree().body if isinstance(node, ast.FunctionDef)
                    and node.name == "fetch_code_scanning")
    calls = []

    def gh_get(url):
        calls.append(url)
        return b"[]"

    namespace = {"gh_get": gh_get, "json": json, "urllib": urllib,
                 "repo": "example/project", "ref_name": "rolling"}
    exec(compile(ast.Module(body=[function], type_ignores=[]), "<notifier>", "exec"), namespace)

    assert namespace["fetch_code_scanning"]() == (0, False, 0)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0]).query)
    assert query["ref"] == ["refs/heads/rolling"]


def run_notifier(monkeypatch, tmp_path, capsys, *, ref="trixie", sonar_requested=False, sonar_status="",
                 coderabbit=None, findings=(), violations="0", conclusion="success", alerts=()):
    """Run the whole notifier with a fake GitHub and no AI; return the embed and the AI prompts."""
    (tmp_path / "bin").mkdir()
    shutil.copy(ROOT / "bin/ci-sonar-badges.py", tmp_path / "bin")
    (tmp_path / "work/verify-report").mkdir(parents=True)
    (tmp_path / "work/sonar-measures.json").write_text(json.dumps({"violations": violations}))
    warnings = sum(item["severity"] == "warning" for item in findings)
    (tmp_path / "work/verify-report/verify-results.json").write_text(json.dumps({
        "counts": {}, "total_errors": 0, "total_warnings": warnings,
        "coderabbit": coderabbit or {"status": "skipped", "reason": "not requested", "targets": []},
        "findings": list(findings),
    }))
    monkeypatch.chdir(tmp_path)
    for name, value in {
        "GITHUB_TOKEN": "x", "REPO": "example/project", "REF_NAME": ref, "SHA": "a" * 40, "RUN_ID": "1",
        "RUN_NUMBER": "2", "SONAR_PROJECT_KEY": "key", "SONAR_REQUESTED": str(sonar_requested).lower(),
        "SONAR_STATUS": sonar_status, "SONAR_COVERAGE": "",
    }.items():
        monkeypatch.setenv(name, value)

    class Opener:
        def open(self, request, timeout):
            jobs = {"jobs": [{"name": "Scan", "conclusion": conclusion}]}
            return io.BytesIO(json.dumps(jobs if "/jobs?" in request.full_url else list(alerts)).encode())

    prompts = []

    def fake_run(command, **kwargs):
        prompts.append(kwargs["input"])
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: Opener())
    monkeypatch.setattr(subprocess, "run", fake_run)
    exec(compile(notifier_tree(), "<notifier>", "exec"), {"__name__": "notifier"})
    embed = json.loads(capsys.readouterr().out)["embeds"][0]
    return embed, {field["name"]: field["value"] for field in embed["fields"]}, prompts


def cr_finding(severity, message="Quote the path. More detail.", line=7):
    return {"tool": "CodeRabbit", "severity": "info" if severity == "trivial" else "warning",
            "rule": f"CR-{severity.upper()}", "origin_repo_path": "bin/x.sh", "origin_line": line, "message": message}


RAN = {"status": "ran", "reason": "", "targets": []}


@pytest.mark.parametrize("ref", ["trixie", "rolling"])
def test_branch_without_sonar_gets_a_final_verdict(monkeypatch, tmp_path, capsys, ref):
    # Sonar analyses main only: neither the missing gate nor main's issues count here.
    embed, fields, prompts = run_notifier(monkeypatch, tmp_path, capsys, ref=ref, violations="3")
    assert "Scan Clean on " + ref in embed["title"]
    assert fields["Sonar Gate"] == "`not run (main only)`"
    assert prompts


def test_open_alert_is_an_open_finding_on_a_branch_without_sonar(monkeypatch, tmp_path, capsys):
    embed, _, _ = run_notifier(monkeypatch, tmp_path, capsys, alerts=[{"rule": {"severity": "warning"}}])
    assert "Open Findings" in embed["title"]


@pytest.mark.parametrize(("status", "violations", "title"), [
    ("", "0", "Incomplete Results"), ("NONE", "0", "Incomplete Results"), ("OK", "", "Incomplete Results"),
    ("ERROR", "0", "Open Findings"), ("OK", "3", "Open Findings"), ("OK", "0", "Scan Clean"),
])
def test_requested_sonar_gate_still_decides_on_main(monkeypatch, tmp_path, capsys, status, violations, title):
    embed, _, _ = run_notifier(monkeypatch, tmp_path, capsys, ref="main", sonar_requested=True,
                               sonar_status=status, violations=violations)
    assert title in embed["title"]


def test_main_scan_without_sonar_says_it_was_not_requested(monkeypatch, tmp_path, capsys):
    embed, fields, _ = run_notifier(monkeypatch, tmp_path, capsys, ref="main")
    assert fields["Sonar Gate"] == "`not requested`"
    assert "Scan Clean" in embed["title"]


@pytest.mark.parametrize("conclusion", ["success", "failure"])
def test_coderabbit_findings_are_listed_worst_first(monkeypatch, tmp_path, capsys, conclusion):
    findings = [cr_finding("trivial"), cr_finding("minor", "Rename\nthis"), cr_finding("major"),
                cr_finding("critical", "Leaks the key.", 3), cr_finding("minor"), cr_finding("minor")]
    embed, fields, _ = run_notifier(monkeypatch, tmp_path, capsys, coderabbit=RAN, findings=findings,
                                    conclusion=conclusion)
    lines = fields["CodeRabbit review"].splitlines()
    assert "1 critical, 1 major, 3 minor, 1 trivial" in lines[0]
    assert lines[1].startswith("**Decision:** fix or dismiss the 2 critical/major")
    assert "critical" in lines[2] and "`bin/x.sh:3`" in lines[2] and "Leaks the key." in lines[2]
    assert "major" in lines[3] and "Rename this" in lines[4]
    assert lines[-1] == "• …and 2 more in the run report"
    assert "Clean" not in embed["title"]


def test_finding_in_patched_code_names_the_patched_file(monkeypatch, tmp_path, capsys):
    finding = cr_finding("major") | {"tree": "linux", "file": "net/a.c", "line": 12, "origin_line": 1,
                                     "origin_repo_path": "kernel/common/patches/board/1.patch"}
    _, fields, _ = run_notifier(monkeypatch, tmp_path, capsys, coderabbit=RAN, findings=[finding])
    assert "`linux/net/a.c:12`" in fields["CodeRabbit review"]


def test_long_coderabbit_suggestions_fit_the_field(monkeypatch, tmp_path, capsys):
    findings = [cr_finding("major", "x" * 5000) for _ in range(9)]
    _, fields, _ = run_notifier(monkeypatch, tmp_path, capsys, coderabbit=RAN, findings=findings)
    assert len(fields["CodeRabbit review"]) <= 1024
    assert fields["CodeRabbit review"].endswith("• …and 5 more in the run report")


@pytest.mark.parametrize(("review", "findings", "text"), [
    ({"status": "skipped"}, [], "Not run"),
    ({"status": "n/a"}, [], "No report"),
    (RAN, [], "Decision:** nothing to do"),
    (RAN, [cr_finding("minor")], "Decision:** does not block a release"),
    ({"status": "incomplete", "targets": [{"note": "rate limit"}]}, [cr_finding("minor")], "No verdict"),
])
def test_coderabbit_decision(monkeypatch, tmp_path, capsys, review, findings, text):
    embed, fields, _ = run_notifier(monkeypatch, tmp_path, capsys, coderabbit=review, findings=findings)
    assert text in fields["CodeRabbit review"]
    if review["status"] == "incomplete":
        assert "rate limit" in fields["CodeRabbit review"]
        assert "Incomplete Results" in embed["title"]


@pytest.mark.parametrize("warning", ["v_warns", "sg_ci_warn", "advisory_notes", "cs_count",
                                     "sonar_total"])
def test_warnings_do_not_produce_clean_verdict(warning):
    assignment = next(node for node in notifier_tree().body
                      if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "has_open_risks"
                              for target in node.targets))
    scope = {
        "v_errs": 0, "v_warns": 0, "gl_total": 0, "sg_ci_err": 0,
        "sg_ci_warn": 0, "advisory_notes": "", "sonar_vulns": "0",
        "sonar_bugs": "0", "sonar_total": "0", "cs_count": 0, "cs_high_eff": 0,
        "cs_plus": False, "ref_name": "main",
    }
    scope[warning] = {"advisory_notes": "actionlint", "sonar_total": "1"}.get(warning, 1)
    exec(compile(ast.Module(body=[assignment], type_ignores=[]), "<notifier>", "exec"), scope)

    assert scope["has_open_risks"]


@pytest.mark.parametrize(("cr_status", "expected"), [
    ("ran", False), ("skipped", False),
    ("incomplete", True), ("unavailable", True), ("unauthenticated", True), ("n/a", True),
])
def test_unrequested_coderabbit_review_is_not_incomplete(cr_status, expected):
    assignment = next(node for node in notifier_tree().body
                      if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "incomplete"
                              for target in node.targets))
    scope = {"sonar_requested": True, "sonar_gate": "OK", "cr_status": cr_status, "sonar_total": "0", "cs_count": 0}
    exec(compile(ast.Module(body=[assignment], type_ignores=[]), "<notifier>", "exec"), scope)

    assert scope["incomplete"] is expected
