import importlib.util
import io
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
PATH = Path(__file__).resolve().parents[1] / "bin/ci-sonar-gate.py"
SPEC = importlib.util.spec_from_file_location("ci_sonar_gate", PATH)
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)


def test_cloud_api_uses_bearer_auth_and_reports_failing_endpoint():
    class RejectRequest:
        def open(self, request, timeout):
            assert request.get_header("Authorization") == "Bearer test-token"
            raise GATE.urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    with pytest.raises(OSError, match=r"ce/task returned HTTP 403") as error:
        GATE.fetch_json(RejectRequest(), GATE.HOSTS["us"], "test-token", "ce/task", id="test-task")
    assert "test-token" not in str(error.value)
    assert "test-task" not in str(error.value)


@pytest.mark.parametrize(("body", "reason"), [
    (b'{"errors":[{"msg":"Organization is not allowed to access data from non main branches."}]}',
     ": organization does not allow access to non-main branch data"),
    (b'{"errors":[{"msg":"private diagnostic"}]}', ""),
    (b"private diagnostic", ""),
])
def test_gate_forbidden_explains_known_policy_without_logging_response(body, reason):
    class RejectRequest:
        def open(self, request, timeout):
            raise GATE.urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, io.BytesIO(body))

    with pytest.raises(OSError) as error:
        GATE.fetch_json(
            RejectRequest(), GATE.HOSTS["us"], "test-token", "qualitygates/project_status",
            analysisId="test-analysis",
        )
    assert str(error.value) == "qualitygates/project_status returned HTTP 403" + reason


def test_gate_is_bound_to_scanner_task_and_analysis(monkeypatch):
    results = iter([
        {"task": {"status": "PENDING"}},
        {"task": {"status": "SUCCESS", "analysisId": "this-analysis"}},
        {"projectStatus": {"status": "ERROR", "conditions": [
            {"metricKey": "new_coverage", "actualValue": "79.5"},
        ]}},
    ])
    calls = []

    def fake_fetch(_opener, base, _credentials, endpoint, **query):
        calls.append((base, endpoint, query))
        return next(results)

    monkeypatch.setattr(GATE, "fetch_json", fake_fetch)
    monkeypatch.setattr(GATE.time, "sleep", lambda _: None)
    assert GATE.gate_result(
        "ceTaskId=this-task\nceTaskUrl=https://example.invalid/ignore", "us", "test-token",
    ) == ("ERROR", "79.5")
    assert calls == [
        ("https://sonarqube.us", "ce/task", {"id": "this-task"}),
        ("https://sonarqube.us", "ce/task", {"id": "this-task"}),
        ("https://sonarqube.us", "qualitygates/project_status", {"analysisId": "this-analysis"}),
    ]


@pytest.mark.parametrize(("status", "error", "match"), [
    ("PENDING", TimeoutError, "did not finish"),
    ("FAILED", ValueError, "ended with status FAILED"),
])
def test_unfinished_or_failed_task_never_falls_back_to_project_gate(monkeypatch, status, error, match):
    def fake_fetch(_opener, _base, _credentials, endpoint, **_query):
        assert endpoint == "ce/task"
        return {"task": {"status": status}}

    monkeypatch.setattr(GATE, "fetch_json", fake_fetch)
    with pytest.raises(error, match=match):
        GATE.gate_result("ceTaskId=this-task", "eu", "test-token", timeout=0)


def test_missing_metadata_does_not_publish_success(tmp_path, monkeypatch):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "25")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("CI_SONAR_REGION", "us")
    monkeypatch.setenv("SONAR_TOKEN", "test-token")
    (tmp_path / "sonar-25-1.txt").write_text("ceTaskId=old-attempt", encoding="utf-8")
    assert GATE.main() == 1
    assert not output.exists()


@pytest.mark.parametrize(("status", "expected"), [
    ("OK", 0),
    ("ERROR", 1),
    ("WARN", 1),
    ("NONE", 1),
])
def test_main_only_passes_an_ok_gate(tmp_path, monkeypatch, status, expected):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "25")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("CI_SONAR_REGION", "us")
    monkeypatch.setenv("SONAR_TOKEN", "test-token")
    (tmp_path / "sonar-25-1.txt").write_text("ceTaskId=this-task", encoding="utf-8")
    monkeypatch.setattr(GATE, "gate_result", lambda *args: (status, "79.5"))

    assert GATE.main() == expected
    assert f"status={status}" in output.read_text(encoding="utf-8")


def test_missing_gate_reader_token_fails_explicitly(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "25")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("CI_SONAR_REGION", "us")
    monkeypatch.setenv("SONAR_TOKEN", "")
    (tmp_path / "sonar-25-1.txt").write_text("ceTaskId=this-task", encoding="utf-8")

    assert GATE.main() == 1
    assert "gate reader token" in capsys.readouterr().out
    assert not (tmp_path / "output").exists()
