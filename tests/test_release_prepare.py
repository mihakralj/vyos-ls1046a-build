"""Tests for preparing paired release assets without publishing."""

import importlib.util
import json
import sys
import zipfile
from pathlib import Path
from urllib.error import URLError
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
    )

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


def test_artifact_extraction_rejects_parent_traversal(tmp_path):
    archive_path = tmp_path / "unsafe.zip"
    destination = tmp_path / "extracted"
    destination.mkdir()
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("../outside.txt", "unsafe")

    with pytest.raises(RuntimeError, match="unsafe path"):
        _extract_safely(archive_path, destination)

    assert not (tmp_path / "outside.txt").exists()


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
