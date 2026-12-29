"""Tests for preparing paired release assets without publishing."""

import hashlib
import importlib.util
import io
import json
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

DOWNLOAD_SPEC = importlib.util.spec_from_file_location(
    "ci_download_artifact", ROOT / "bin/ci_download_artifact.py"
)
assert DOWNLOAD_SPEC is not None and DOWNLOAD_SPEC.loader is not None
download_module = importlib.util.module_from_spec(DOWNLOAD_SPEC)
DOWNLOAD_SPEC.loader.exec_module(download_module)
_extract_safely = download_module._extract_safely
ArtifactRedirectHandler = download_module._ArtifactRedirectHandler
SCRIPT = ROOT / "bin/ci-prepare-release.py"
SPEC = importlib.util.spec_from_file_location("ci_prepare_release", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
prepare_release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare_release)


NOTES = "## Highlights\n\n- **VPP** works\n\n## What's New in This Build\n\n- Everything\n"


def _notes(tmp_path, text=NOTES):
    path = tmp_path / "notes.md"
    path.write_text(text, encoding="utf-8")
    return path


def _prepare_main_args(tmp_path, **overrides):
    values = {
        "release-id": "2026.12.20-1957",
        "repo": "owner/repo",
        "output-dir": str(tmp_path / "promotion-plan"),
        "rolling-run-id": "1001",
        "rolling-run-attempt": "1",
        "rolling-artifact-id": "2001",
        "rolling-scan-artifact-id": "3001",
        "rolling-commit": "a" * 40,
        "rolling-qualification": str(tmp_path / "rolling-qualification.json"),
        "trixie-run-id": "1002",
        "trixie-run-attempt": "1",
        "trixie-artifact-id": "2002",
        "trixie-scan-artifact-id": "3002",
        "trixie-commit": "b" * 40,
        "trixie-qualification": str(tmp_path / "trixie-qualification.json"),
        "notes": str(tmp_path / "notes.md"),
    }
    values.update(overrides)
    return [part for key, value in values.items() for part in (f"--{key}", value)]


def test_promotion_plan_contains_paired_feeds_and_tag_pinned_asset_urls(tmp_path):
    release_id = "2026.12.20-1957"
    tag = f"{release_id}-frontier"
    artifact_dirs = {}
    channels = {}
    for channel in ("rolling", "trixie"):
        stem = f"vyos-{release_id}-{channel}-arm64"
        artifact_dir = tmp_path / f"{channel}-artifact"
        artifact_dir.mkdir()
        for suffix in prepare_release.ARTIFACT_SUFFIXES:
            (artifact_dir / f"{stem}{suffix}").write_text(f"{channel}{suffix}", encoding="utf-8")
        artifact_dirs[channel] = artifact_dir
        channels[channel] = {
            "source_commit": "a" * 40,
            "run": {"id": "123", "attempt": "1"},
            "iso_sha256": "b" * 64,
            "qualification": {"sha256": "c" * 64},
            "scan": {"results_sha256": "d" * 64},
        }

    output_dir = tmp_path / "promotion-plan"
    prepare_release.write_promotion_outputs(
        report={
            "release_id": release_id,
            "release_tag": tag,
            "channels": channels,
        },
        repo="owner/repo",
        output_dir=output_dir,
        artifact_dirs=artifact_dirs,
        notes_file=_notes(tmp_path),
    )

    page = (output_dir / "release-notes.md").read_text(encoding="utf-8")
    assert page.startswith(NOTES.strip())
    assert page.index("Everything") < page.index("## Images and Checksums") < page.index("b" * 64)

    rolling_feed = json.loads((output_dir / "version.json").read_text(encoding="utf-8"))
    trixie_feed = json.loads((output_dir / "version-trixie.json").read_text(encoding="utf-8"))
    assert rolling_feed[0]["version"] == f"{release_id}-rolling"
    assert trixie_feed[0]["version"] == f"{release_id}-trixie"
    assert rolling_feed[0]["url"] == (
        f"https://github.com/owner/repo/releases/download/{tag}/"
        f"vyos-{release_id}-rolling-arm64.iso"
    )
    assert trixie_feed[0]["url"] == (
        f"https://github.com/owner/repo/releases/download/{tag}/"
        f"vyos-{release_id}-trixie-arm64.iso"
    )
    plan = json.loads((output_dir / "promotion-plan.json").read_text(encoding="utf-8"))
    assert plan["publish"] is False
    assert plan["release_tag"] == tag
    assert "version.json" in plan["assets"]
    assert "version-trixie.json" in plan["assets"]
    assert not any("bench" in name.lower() or "evidence" in name.lower() for name in plan["assets"])
    assert (output_dir / "assets" / f"vyos-{release_id}-rolling-arm64.iso").read_text() == "rolling.iso"


def test_promotion_plan_refuses_to_overwrite_an_existing_directory(tmp_path):
    output_dir = tmp_path / "existing"
    output_dir.mkdir()

    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        prepare_release.write_promotion_outputs(
            report={"release_id": "2026.12.20-1957"},
            repo="owner/repo",
            output_dir=output_dir,
            artifact_dirs={},
            notes_file=_notes(tmp_path),
        )


def test_prepare_requires_the_recorded_artifact_id_and_name():
    artifacts = [{"id": 123, "name": "vyos-candidate-rolling-arm64", "expired": False}]

    prepare_release.resolve_artifact(
        artifacts,
        artifact_id="123",
        artifact_name="vyos-candidate-rolling-arm64",
        label="rolling ISO",
    )
    with pytest.raises(RuntimeError, match="not present"):
        prepare_release.resolve_artifact(
            artifacts,
            artifact_id="124",
            artifact_name="vyos-candidate-rolling-arm64",
            label="rolling ISO",
        )
    with pytest.raises(RuntimeError, match="not present"):
        prepare_release.resolve_artifact(
            [*artifacts, artifacts[0]],
            artifact_id="123",
            artifact_name="vyos-candidate-rolling-arm64",
            label="rolling ISO",
        )
    with pytest.raises(RuntimeError, match="unexpected name"):
        prepare_release.resolve_artifact(
            artifacts,
            artifact_id="123",
            artifact_name="vyos-candidate-trixie-arm64",
            label="rolling ISO",
        )
    with pytest.raises(RuntimeError, match="expired"):
        prepare_release.resolve_artifact(
            [{"id": 123, "name": "vyos-candidate-rolling-arm64", "expired": True}],
            artifact_id="123",
            artifact_name="vyos-candidate-rolling-arm64",
            label="rolling ISO",
        )


def test_prepare_binds_run_and_artifact_metadata_to_the_exact_candidate(monkeypatch):
    run = {
        "status": "completed",
        "conclusion": "success",
        "head_branch": "rolling",
        "head_sha": "a" * 40,
        "run_attempt": 2,
        "path": ".github/workflows/self-hosted-build.yml@refs/heads/rolling",
    }
    artifacts = [
        {"id": 123, "name": "vyos-2026.12.20-1957-rolling-arm64", "expired": False},
        {"id": 456, "name": "verify-report-2026.12.20-1957-rolling", "expired": False},
    ]
    monkeypatch.setattr(prepare_release, "json_command", lambda _: run)
    monkeypatch.setattr(prepare_release, "api_artifacts", lambda *_: artifacts)

    verified, found = prepare_release.verify_run(
        "owner/repo", "rolling", "1001", "2", "a" * 40,
        "2026.12.20-1957", "123", "456",
    )

    assert verified is run
    assert found is artifacts


def test_prepare_artifact_listing_parses_api_lines_and_rejects_invalid_json(monkeypatch):
    monkeypatch.setattr(
        prepare_release,
        "command",
        lambda _: subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout='{"id": 123}\n[]\n', stderr="",
        ),
    )
    assert prepare_release.api_artifacts("owner/repo", "1001") == [{"id": 123}]

    monkeypatch.setattr(
        prepare_release,
        "command",
        lambda _: subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout="not-json\n", stderr="",
        ),
    )
    with pytest.raises(RuntimeError, match="artifact API returned invalid JSON"):
        prepare_release.api_artifacts("owner/repo", "1001")


def test_prepare_command_helpers_preserve_failure_context(monkeypatch):
    monkeypatch.setattr(
        prepare_release.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["gh"], returncode=1, stdout="", stderr="API unavailable",
        ),
    )
    with pytest.raises(RuntimeError, match="API unavailable"):
        prepare_release.command(["gh", "api"])

    monkeypatch.setattr(
        prepare_release,
        "command",
        lambda _: subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout="{broken", stderr="",
        ),
    )
    with pytest.raises(RuntimeError, match="returned invalid JSON"):
        prepare_release.json_command(["gh", "api"])


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("status", "in_progress", "status"),
        ("conclusion", "failure", "conclusion"),
        ("head_branch", "trixie", "head_branch"),
        ("head_sha", "b" * 40, "head_sha"),
        ("run_attempt", 1, "run_attempt"),
        ("path", ".github/workflows/other.yml@refs/heads/rolling", "did not use"),
    ],
)
def test_prepare_rejects_candidate_run_metadata_mismatches(monkeypatch, field, value, message):
    run = {
        "status": "completed",
        "conclusion": "success",
        "head_branch": "rolling",
        "head_sha": "a" * 40,
        "run_attempt": 2,
        "path": ".github/workflows/self-hosted-build.yml@refs/heads/rolling",
    }
    run[field] = value
    monkeypatch.setattr(prepare_release, "json_command", lambda _: run)

    with pytest.raises(RuntimeError, match=message):
        prepare_release.verify_run(
            "owner/repo", "rolling", "1001", "2", "a" * 40,
            "2026.12.20-1957", "123", "456",
        )


def test_prepare_rejects_symlinked_release_assets(tmp_path):
    release_id = "2026.12.20-1957"
    artifact_dirs = {}
    channels = {}
    outside = tmp_path / "outside.iso"
    outside.write_bytes(b"not an artifact")
    for channel in prepare_release.CHANNELS:
        stem = f"vyos-{release_id}-{channel}-arm64"
        artifact_dir = tmp_path / f"{channel}-artifact"
        artifact_dir.mkdir()
        for suffix in prepare_release.ARTIFACT_SUFFIXES:
            path = artifact_dir / f"{stem}{suffix}"
            if channel == "rolling" and suffix == ".iso":
                path.symlink_to(outside)
            else:
                path.write_bytes(b"artifact")
        artifact_dirs[channel] = artifact_dir
        channels[channel] = {
            "source_commit": "a" * 40,
            "run": {"id": "123", "attempt": "1"},
            "iso_sha256": "b" * 64,
            "qualification": {"sha256": "c" * 64},
            "scan": {"results_sha256": "d" * 64},
        }

    with pytest.raises(RuntimeError, match="required release asset"):
        prepare_release.write_promotion_outputs(
            report={
                "release_id": release_id,
                "release_tag": f"{release_id}-frontier",
                "channels": channels,
            },
            repo="owner/repo",
            output_dir=tmp_path / "promotion-plan",
            artifact_dirs=artifact_dirs,
            notes_file=_notes(tmp_path),
        )


def test_prepare_main_binds_run_attempts_and_builds_read_only_outputs(tmp_path, monkeypatch, capsys):
    release_id = "2026.12.20-1957"
    report = {
        "release_id": release_id,
        "release_tag": f"{release_id}-frontier",
        "channels": {
            channel: {"channel": channel}
            for channel in prepare_release.CHANNELS
        },
    }
    downloads = []
    outputs = []

    def verify_run(_repo, channel, run_id, attempt, *_):
        assert run_id == ("1001" if channel == "rolling" else "1002")
        return {"run_attempt": int(attempt)}, []

    def download(_repo, artifact_id, destination):
        downloads.append((artifact_id, destination.name))
        destination.mkdir()

    def validate(command):
        return subprocess.CompletedProcess(
            args=command, returncode=0, stdout=json.dumps(report), stderr="",
        )

    monkeypatch.setattr(prepare_release, "verify_run", verify_run)
    monkeypatch.setattr(prepare_release, "download_artifact", download)
    monkeypatch.setattr(prepare_release, "command", validate)
    monkeypatch.setattr(
        prepare_release,
        "write_promotion_outputs",
        lambda **kwargs: outputs.append(kwargs),
    )
    args = ["--release-id", release_id, "--repo", "owner/repo", "--output-dir", str(tmp_path / "plan"),
            "--notes", str(tmp_path / "notes.md")]
    for channel, run, attempt, iso, scan, commit in (
        ("rolling", "1001", "1", "2001", "3001", "a" * 40),
        ("trixie", "1002", "2", "2002", "3002", "b" * 40),
    ):
        args.extend(
            [
                f"--{channel}-run-id", run,
                f"--{channel}-run-attempt", attempt,
                f"--{channel}-artifact-id", iso,
                f"--{channel}-scan-artifact-id", scan,
                f"--{channel}-commit", commit,
                f"--{channel}-qualification", str(tmp_path / f"{channel}-qualification.json"),
            ]
        )

    assert prepare_release.main(args) == 0
    assert len(downloads) == 4
    assert [item[0] for item in downloads] == ["2001", "3001", "2002", "3002"]
    assert outputs[0]["report"] == report
    assert outputs[0]["notes_file"] == tmp_path / "notes.md"
    assert "Read-only promotion plan prepared" in capsys.readouterr().out


def test_prepare_main_rejects_invalid_release_timestamp(tmp_path):
    with pytest.raises(SystemExit):
        prepare_release.main(
            _prepare_main_args(tmp_path, **{"release-id": "2026.13.99-2500"})
        )


def test_prepare_sha256_helper_hashes_the_exact_file(tmp_path):
    artifact = tmp_path / "artifact.bin"
    artifact.write_bytes(b"verified artifact")

    assert prepare_release.sha256_file(artifact) == hashlib.sha256(b"verified artifact").hexdigest()


def test_prepare_run_verification_rejects_non_object_api_response(monkeypatch):
    monkeypatch.setattr(prepare_release, "json_command", lambda _: [])

    with pytest.raises(RuntimeError, match="API response is not an object"):
        prepare_release.verify_run(
            "owner/repo", "rolling", "1001", "1", "a" * 40,
            "2026.12.20-1957", "2001", "3001",
        )


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"repo": "invalid"}, "--repo must be owner/name"),
        ({"rolling-run-id": "0"}, "--rolling-run-id must be a positive integer"),
        ({"trixie-commit": "ABC"}, "--trixie-commit must be a full lowercase Git SHA"),
    ],
)
def test_prepare_main_rejects_invalid_identity_and_run_inputs(
    tmp_path, capsys, override, message
):
    with pytest.raises(SystemExit):
        prepare_release.main(_prepare_main_args(tmp_path, **override))
    assert message in capsys.readouterr().err


def test_prepare_main_reports_run_verification_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        prepare_release,
        "verify_run",
        lambda *_: (_ for _ in ()).throw(RuntimeError("run metadata changed")),
    )

    assert prepare_release.main(_prepare_main_args(tmp_path)) == 1
    assert "run metadata changed" in capsys.readouterr().err


def test_artifact_extraction_rejects_parent_traversal(tmp_path):
    archive_path = tmp_path / "unsafe.zip"
    destination = tmp_path / "extracted"
    destination.mkdir()
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("../outside.txt", "unsafe")

    with pytest.raises(RuntimeError, match="unsafe path"):
        _extract_safely(archive_path, destination)

    assert not (tmp_path / "outside.txt").exists()


def test_artifact_extraction_rejects_symlinks_and_expansion_over_limit(tmp_path, monkeypatch):
    destination = tmp_path / "extracted"
    destination.mkdir()
    symlink_archive = tmp_path / "symlink.zip"
    symlink = zipfile.ZipInfo("link")
    symlink.create_system = 3
    symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(symlink_archive, "w") as archive:
        archive.writestr(symlink, "target")

    with pytest.raises(RuntimeError, match="symbolic link"):
        _extract_safely(symlink_archive, destination)

    oversized_archive = tmp_path / "oversized.zip"
    with zipfile.ZipFile(oversized_archive, "w") as archive:
        archive.writestr("payload", "large")
    monkeypatch.setattr(download_module, "MAX_ARTIFACT_BYTES", 1)
    with pytest.raises(RuntimeError, match="2.5 GB safety limit"):
        _extract_safely(oversized_archive, destination)


def test_artifact_redirect_strips_auth_and_accepts_github_storage():
    request = Request("https://api.github.com/artifact", headers={"Authorization": "Bearer token"})
    redirected = ArtifactRedirectHandler().redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "https://productionresultssa0.blob.core.windows.net/signed-archive",
    )
    assert redirected is not None
    assert redirected.get_header("Authorization") is None


def test_download_artifact_extracts_verified_host_response_and_cleans_temp(tmp_path, monkeypatch):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("report/verify-results.json", '{"passed": true}')

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

    class Opener:
        def open(self, request, timeout):
            assert request.full_url == "https://api.github.com/repos/owner/repo/actions/artifacts/123/zip"
            assert request.get_header("Authorization") == "Bearer test-token"
            assert timeout == 60
            return Response(archive.getvalue())

    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setattr(download_module, "build_opener", lambda *_: Opener())
    destination = tmp_path / "download"

    download_module.download_artifact("owner/repo", "123", destination)

    assert (destination / "report/verify-results.json").read_text() == '{"passed": true}'
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (HTTPError("https://api.github.com/artifact", 403, "denied", {}, None), "HTTP 403"),
        (URLError("connection failed"), "connection failed"),
    ],
)
def test_download_artifact_reports_network_errors_and_removes_archive(
    tmp_path, monkeypatch, error, message
):
    class Opener:
        def open(self, *_args, **_kwargs):
            raise error

    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setattr(download_module, "build_opener", lambda *_: Opener())

    with pytest.raises(RuntimeError, match=message):
        download_module.download_artifact("owner/repo", "123", tmp_path / "download")

    assert sorted(path.name for path in tmp_path.iterdir()) == ["download"]
    assert not list((tmp_path / "download").iterdir())

def test_artifact_redirect_rejects_untrusted_hosts():
    request = Request("https://api.github.com/artifact")

    with pytest.raises(URLError, match="untrusted host"):
        ArtifactRedirectHandler().redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://evil.example/archive.zip",
        )
