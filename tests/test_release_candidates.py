"""Tests for read-only validation of paired rolling/trixie candidates."""

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
RELEASE_ID = "2026.12.20-1957"
VALIDATOR_SPEC = importlib.util.spec_from_file_location(
    "ci_validate_release_candidates", ROOT / "bin/ci-validate-release-candidates.py"
)
VALIDATOR_MODULE = importlib.util.module_from_spec(VALIDATOR_SPEC)
VALIDATOR_SPEC.loader.exec_module(VALIDATOR_MODULE)
MINISIGN = VALIDATOR_MODULE.MINISIGN
ARTIFACT_SPEC = importlib.util.spec_from_file_location(
    "ci_check_release_candidate_artifacts", ROOT / "bin/ci-check-release-candidate-artifacts.py"
)
ARTIFACT_MODULE = importlib.util.module_from_spec(ARTIFACT_SPEC)
ARTIFACT_SPEC.loader.exec_module(ARTIFACT_MODULE)


@pytest.fixture(scope="module")
def signing_key(tmp_path_factory):
    directory = tmp_path_factory.mktemp("candidate-signing-key")
    secret, public = directory / "secret.key", directory / "public.key"
    subprocess.run(
        [str(MINISIGN), "-G", "-s", str(secret), "-p", str(public), "-W"],
        check=True,
        capture_output=True,
        text=True,
    )
    return secret, public


def _write_candidate(directory, channel, secret, *, kunit=False):
    directory.mkdir()
    stem = f"vyos-{RELEASE_ID}-{channel}-arm64"
    iso = directory / f"{stem}.iso"
    iso.write_bytes(f"test ISO bytes for {channel}".encode())
    iso_sha = hashlib.sha256(iso.read_bytes()).hexdigest()
    (directory / f"{iso.name}.sha256").write_text(f"{iso_sha}  {iso.name}\n")

    manifest = {
        "schema_version": 1,
        "build_version": f"{RELEASE_ID}-{channel}",
        "source_branch": channel,
        "build_profile": {"kunit": kunit, "kasan": False},
        "iso": {"filename": iso.name, "sha256": iso_sha, "size_bytes": iso.stat().st_size},
        "revisions": {
            "repo_commit": ("a" if channel == "rolling" else "b") * 40,
            "vyos_build_commit": "c" * 40,
            "vyos_1x": {("pinned_commit" if channel == "rolling" else "resolved_commit"): "d" * 40},
        },
        "audit": {"error_count": 0},
    }
    manifest_path = directory / f"{stem}.release-manifest.json"
    manifest_path.write_text(json.dumps(manifest))

    for path in (iso, manifest_path):
        subprocess.run(
            [str(MINISIGN), "-S", "-s", str(secret), "-m", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )

    qualification = {
        "iso": {
            "filename": iso.name,
            "sha256": iso_sha,
            "build_version": f"{RELEASE_ID}-{channel}",
        },
        "rig": "test rig",
        "boot_type": "cold",
        "gates": {
            gate: {"status": "PASS", "summary": "passed"}
            for gate in (
                "fdo-check",
                "offload-quick",
                "A5-smoketests",
                "D1-sgmii",
                "D2-upgrade-rollback",
                "D3-transitions",
                "G1-lead-gate",
            )
        },
        "a5_smoketests": {"failed_unreviewed": [], "expected_failures": []},
    }
    qualification_path = directory.parent / f"{channel}-qualification.json"
    qualification_path.write_text(json.dumps(qualification))
    return qualification_path


def _validate(rolling_dir, rolling_qual, trixie_dir, trixie_qual, public_key, monkeypatch, capsys):
    monkeypatch.setattr(VALIDATOR_MODULE, "PUBLIC_KEY", public_key)
    returncode = VALIDATOR_MODULE.main(
        [
            "--release-id",
            RELEASE_ID,
            "--rolling-dir",
            str(rolling_dir),
            "--rolling-qualification",
            str(rolling_qual),
            "--rolling-run-id",
            "1001",
            "--rolling-run-attempt",
            "1",
            "--rolling-artifact-id",
            "2001",
            "--rolling-scan-report",
            str(rolling_dir / "verify-results.json"),
            "--rolling-scan-artifact-id",
            "3001",
            "--rolling-commit",
            "a" * 40,
            "--trixie-dir",
            str(trixie_dir),
            "--trixie-qualification",
            str(trixie_qual),
            "--trixie-run-id",
            "1002",
            "--trixie-run-attempt",
            "2",
            "--trixie-artifact-id",
            "2002",
            "--trixie-scan-report",
            str(trixie_dir / "verify-results.json"),
            "--trixie-scan-artifact-id",
            "3002",
            "--trixie-commit",
            "b" * 40,
        ],
    )
    captured = capsys.readouterr()
    return SimpleNamespace(
        returncode=returncode,
        stdout=captured.out,
        stderr=captured.err,
    )


def _candidate_pair(tmp_path, signing_key):
    secret, public = signing_key
    rolling_dir, trixie_dir = tmp_path / "rolling", tmp_path / "trixie"
    rolling_qual = _write_candidate(rolling_dir, "rolling", secret)
    trixie_qual = _write_candidate(trixie_dir, "trixie", secret)
    for channel, directory in (("rolling", rolling_dir), ("trixie", trixie_dir)):
        (directory / "verify-results.json").write_text(json.dumps({
            "passed": True,
            "total_errors": 0,
            "counts": {tool: {"error": 0} for tool in ("ShellCheck", "Ruff", "Semgrep", "VyOS-Sanity")},
            "assembly": {
                "release_channel": channel,
                "vyos_build_commit": "c" * 40,
                "vyos_1x_commit": "d" * 40,
                "trees": {"linux": {}, "vyos-build": {}, "vyos-1x": {}},
            },
            "coderabbit": {
                "status": "ran",
                "targets": [{"target": "repo", "status": "review_completed"}],
            },
        }))
    return rolling_dir, rolling_qual, trixie_dir, trixie_qual, public


def test_paired_candidates_validate_without_modifying_inputs(tmp_path, signing_key, monkeypatch, capsys):
    pair = _candidate_pair(tmp_path, signing_key)
    before = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for directory in pair[:1] + pair[2:3]
        for path in directory.iterdir()
    }

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["release_id"] == RELEASE_ID
    assert summary["release_tag"] == f"{RELEASE_ID}-frontier"
    assert summary["schema_version"] == 2
    assert set(summary["channels"]) == {"rolling", "trixie"}
    assert summary["channels"]["rolling"]["run"] == {"id": "1001", "attempt": "1"}
    assert summary["channels"]["trixie"]["artifact"]["id"] == "2002"
    assert summary["channels"]["rolling"]["scan"]["artifact"]["id"] == "3001"
    after = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for directory in pair[:1] + pair[2:3]
        for path in directory.iterdir()
    }
    assert before == after


@pytest.mark.parametrize("channel", ["rolling", "trixie"])
@pytest.mark.parametrize("case", ["match", "mismatch", "missing", "missing-build"])
def test_shadow_artifacts_check_channel_manifest_revision(
    tmp_path, signing_key, monkeypatch, channel, case
):
    pair = _candidate_pair(tmp_path, signing_key)
    directory = pair[0] if channel == "rolling" else pair[2]
    report_path = directory / "verify-results.json"
    if case != "match":
        report = json.loads(report_path.read_text())
        if case == "missing-build":
            report["assembly"]["vyos_build_commit"] = None
        else:
            report["assembly"]["vyos_1x_commit"] = "e" * 40 if case == "mismatch" else None
        report_path.write_text(json.dumps(report))
    stem = f"vyos-{RELEASE_ID}-{channel}-arm64"
    if case in ("missing", "missing-build"):
        manifest_path = directory / f"{stem}.release-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        if case == "missing-build":
            manifest["revisions"]["vyos_build_commit"] = None
        else:
            manifest["revisions"]["vyos_1x"] = {}
        manifest_path.write_text(json.dumps(manifest))
        subprocess.run(
            [str(MINISIGN), "-S", "-s", str(signing_key[0]), "-m", str(manifest_path)],
            check=True, capture_output=True, text=True,
        )
    source_commit = ("a" if channel == "rolling" else "b") * 40
    candidate = {
        "source_commit": source_commit,
        "iso_sha256": hashlib.sha256((directory / f"{stem}.iso").read_bytes()).hexdigest(),
        "run": {"id": "1001", "attempt": "1"},
        "artifact": {"id": "2001", "name": stem},
        "scan": {
            "artifact": {"id": "3001", "name": f"verify-report-{RELEASE_ID}-{channel}"},
            "results_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        },
        "qualification": {"status": "PASS", "sha256": "f" * 64},
    }
    monkeypatch.setattr(ARTIFACT_MODULE, "PUBLIC_KEY", pair[4])
    monkeypatch.setattr(ARTIFACT_MODULE, "json_command", lambda _: {
        "status": "completed", "conclusion": "success", "head_branch": channel,
        "head_sha": source_commit, "run_attempt": 1,
    })
    monkeypatch.setattr(ARTIFACT_MODULE, "read_artifacts", lambda *_: [
        {"id": 2001, "name": stem, "expired": False},
        {"id": 3001, "name": f"verify-report-{RELEASE_ID}-{channel}", "expired": False},
    ])
    monkeypatch.setattr(
        ARTIFACT_MODULE, "download_artifact",
        lambda _repo, _id, destination: shutil.copytree(directory, destination),
    )
    kwargs = {"repo": "example/repo", "channel": channel, "release_id": RELEASE_ID,
              "candidate": candidate, "temp": tmp_path / "download"}
    if case != "match":
        with pytest.raises(RuntimeError, match="scan input revisions do not match"):
            ARTIFACT_MODULE.download_exact(**kwargs)
    else:
        ARTIFACT_MODULE.download_exact(**kwargs)


def test_paired_candidates_reject_missing_matching_input_revisions(tmp_path, signing_key, monkeypatch, capsys):
    pair = _candidate_pair(tmp_path, signing_key)
    directory = pair[2]
    manifest_path = directory / f"vyos-{RELEASE_ID}-trixie-arm64.release-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["revisions"]["vyos_1x"] = {}
    manifest_path.write_text(json.dumps(manifest))
    subprocess.run(
        [str(MINISIGN), "-S", "-s", str(signing_key[0]), "-m", str(manifest_path)],
        check=True, capture_output=True, text=True,
    )
    report_path = directory / "verify-results.json"
    report = json.loads(report_path.read_text())
    report["assembly"]["vyos_1x_commit"] = ""
    report_path.write_text(json.dumps(report))

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert "vyos-1x" in result.stderr


def test_paired_candidates_reject_debug_build(tmp_path, signing_key, monkeypatch, capsys):
    pair = list(_candidate_pair(tmp_path, signing_key))
    manifest_path = pair[2] / f"vyos-{RELEASE_ID}-trixie-arm64.release-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["build_profile"]["kunit"] = True
    manifest_path.write_text(json.dumps(manifest))
    subprocess.run(
        [str(MINISIGN), "-S", "-s", str(signing_key[0]), "-m", str(manifest_path)],
        check=True,
        capture_output=True,
        text=True,
    )

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert "production build" in result.stderr


def test_paired_candidates_reject_mismatched_qualification_digest(tmp_path, signing_key, monkeypatch, capsys):
    pair = list(_candidate_pair(tmp_path, signing_key))
    qualification_path = pair[3]
    qualification = json.loads(qualification_path.read_text())
    qualification["iso"]["sha256"] = "0" * 64
    qualification_path.write_text(json.dumps(qualification))

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert "qualification SHA-256 does not match" in result.stderr


def test_paired_candidates_reject_invalid_iso_signature(tmp_path, signing_key, monkeypatch, capsys):
    pair = _candidate_pair(tmp_path, signing_key)
    iso_path = pair[2] / f"vyos-{RELEASE_ID}-trixie-arm64.iso"
    iso_path.write_bytes(b"tampered ISO")

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert "Minisign verification failed" in result.stderr


def test_paired_candidates_reject_invalid_manifest_signature(tmp_path, signing_key, monkeypatch, capsys):
    pair = _candidate_pair(tmp_path, signing_key)
    manifest_path = pair[0] / f"vyos-{RELEASE_ID}-rolling-arm64.release-manifest.json"
    manifest_path.write_text('{"tampered": true}')

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert "Minisign verification failed" in result.stderr


def test_paired_candidates_reject_unexpected_source_commit(tmp_path, signing_key, monkeypatch, capsys):
    pair = list(_candidate_pair(tmp_path, signing_key))

    monkeypatch.setattr(VALIDATOR_MODULE, "PUBLIC_KEY", pair[4])
    returncode = VALIDATOR_MODULE.main(
        [
            "--release-id",
            RELEASE_ID,
            "--rolling-dir",
            str(pair[0]),
            "--rolling-qualification",
            str(pair[1]),
            "--rolling-run-id",
            "1001",
            "--rolling-run-attempt",
            "1",
            "--rolling-artifact-id",
            "2001",
            "--rolling-scan-report",
            str(pair[0] / "verify-results.json"),
            "--rolling-scan-artifact-id",
            "3001",
            "--rolling-commit",
            "c" * 40,
            "--trixie-dir",
            str(pair[2]),
            "--trixie-qualification",
            str(pair[3]),
            "--trixie-run-id",
            "1002",
            "--trixie-run-attempt",
            "1",
            "--trixie-artifact-id",
            "2002",
            "--trixie-scan-report",
            str(pair[2] / "verify-results.json"),
            "--trixie-scan-artifact-id",
            "3002",
            "--trixie-commit",
            "b" * 40,
        ]
    )
    stderr = capsys.readouterr().err

    assert returncode != 0
    assert "manifest commit does not match" in stderr


def test_paired_candidates_reject_incomplete_scan(tmp_path, signing_key, monkeypatch, capsys):
    pair = _candidate_pair(tmp_path, signing_key)
    report_path = pair[2] / "verify-results.json"
    report = json.loads(report_path.read_text())
    report["coderabbit"]["targets"][0]["status"] = "error"
    report_path.write_text(json.dumps(report))

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert "CodeRabbit review was incomplete" in result.stderr


@pytest.mark.parametrize("missing", [False, True])
def test_paired_candidates_accept_only_complete_static_evidence_without_coderabbit(
    tmp_path, signing_key, monkeypatch, capsys, missing
):
    pair = _candidate_pair(tmp_path, signing_key)
    path = pair[2] / "verify-results.json"
    report = json.loads(path.read_text())
    report["coderabbit"] = {
        "status": "skipped",
        "reason": "not requested (pass --coderabbit to run)",
        "targets": [],
    }
    if missing:
        del report["counts"]["Semgrep"]
    path.write_text(json.dumps(report))

    result = _validate(*pair, monkeypatch, capsys)
    assert (result.returncode != 0) == missing
