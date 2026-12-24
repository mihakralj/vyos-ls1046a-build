import ast
import json
from pathlib import Path
import urllib.parse

import pytest
import yaml

pytestmark = pytest.mark.host
WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/verify-assembled.yml"


def notifier_tree():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["notify"]["steps"]
    run = next(step["run"] for step in steps if step.get("name") == "Notify Discord CI channel")
    python = run.split("PAYLOAD=$(python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    return ast.parse(python)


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
        "cs_plus": False,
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
    scope = {"sonar_gate": "OK", "cr_status": cr_status, "sonar_total": "0", "cs_count": 0}
    exec(compile(ast.Module(body=[assignment], type_ignores=[]), "<notifier>", "exec"), scope)

    assert scope["incomplete"] is expected
