"""Tests for reservation of shared rolling/trixie candidate stamps."""

import importlib.util
import io
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/ci-check-release-id.py"
RELEASE_ID = "2026.12.20-1957"
SPEC = importlib.util.spec_from_file_location("ci_check_release_id", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
CHECK_RELEASE_ID = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK_RELEASE_ID)


@pytest.fixture
def mock_github_api(monkeypatch):
    state = {"artifacts": [], "tag": False, "record": False, "error": None}

    class Response:
        def __init__(self, value):
            self.value = value

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps(self.value).encode()

    def fake_urlopen(request, timeout):
        assert timeout == 30
        assert request.get_header("Authorization") == "Bearer test-token"
        parsed = urlparse(request.full_url)
        if parsed.path.endswith("/actions/artifacts"):
            assert parse_qs(parsed.query)["name"] == [
                f"vyos-{RELEASE_ID}-trixie-arm64"
            ]
            if state["error"]:
                raise HTTPError(
                    request.full_url, state["error"], "API failure", {}, io.BytesIO()
                )
            return Response({"artifacts": state["artifacts"]})
        if parsed.path.endswith(f"/git/ref/tags/{RELEASE_ID}-frontier"):
            if state["tag"]:
                return Response({"ref": f"refs/tags/{RELEASE_ID}-frontier"})
            raise HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO())
        if parsed.path.endswith(f"/contents/release-candidates/{RELEASE_ID}.json"):
            if state["record"]:
                return Response({"name": f"{RELEASE_ID}.json"})
            raise HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO())
        raise AssertionError(f"Unexpected GitHub API URL: {request.full_url}")

    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setattr(CHECK_RELEASE_ID, "urlopen", fake_urlopen)
    return state


def _run(monkeypatch):
    return CHECK_RELEASE_ID.main(
        ["--release-id", RELEASE_ID, "--channel", "trixie"]
    )


def test_candidate_stamp_is_available_when_no_prior_evidence_exists(
    mock_github_api, capsys, monkeypatch
):
    result = _run(monkeypatch)

    assert result == 0
    assert "is unused for trixie" in capsys.readouterr().out


def test_candidate_stamp_requires_github_token(monkeypatch, capsys):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    assert _run(monkeypatch) == 1
    assert "GH_TOKEN or GITHUB_TOKEN is required" in capsys.readouterr().err


def test_candidate_stamp_fails_closed_when_artifact_api_is_unavailable(
    mock_github_api, capsys, monkeypatch
):
    mock_github_api["error"] = 403

    assert _run(monkeypatch) == 1
    assert "failed with HTTP 403" in capsys.readouterr().err


def test_candidate_stamp_cannot_replace_an_existing_iso_artifact(
    mock_github_api, capsys, monkeypatch
):
    artifact = {
        "id": 123,
        "name": f"vyos-{RELEASE_ID}-trixie-arm64",
        "expired": True,
    }
    mock_github_api["artifacts"] = [artifact]

    assert _run(monkeypatch) == 1
    assert "already reserved" in capsys.readouterr().err


@pytest.mark.parametrize("existing", ["tag", "record"])
def test_candidate_stamp_cannot_reuse_published_tag_or_pairing_record(
    mock_github_api, capsys, monkeypatch, existing
):
    mock_github_api[existing] = True

    assert _run(monkeypatch) == 1
    assert "already" in capsys.readouterr().err


def test_candidate_stamp_fails_closed_on_malformed_artifact_list(mock_github_api, capsys, monkeypatch):
    mock_github_api["artifacts"] = None

    assert _run(monkeypatch) == 1
    assert "response is malformed" in capsys.readouterr().err


@pytest.mark.parametrize(("release_id", "repo", "message"), [
    (RELEASE_ID, "invalid", "--repo must be owner/name"),
    ("2026.99.99-1957", "owner/repo", "must be a valid UTC date and time"),
])
def test_candidate_stamp_rejects_invalid_repository_or_date(
    mock_github_api, capsys, release_id, repo, message
):
    with pytest.raises(SystemExit):
        CHECK_RELEASE_ID.main(["--release-id", release_id, "--channel", "trixie", "--repo", repo])
    assert message in capsys.readouterr().err
