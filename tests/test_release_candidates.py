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

    spdx = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"{stem}-{RELEASE_ID}-frontier",
        "documentNamespace": f"https://example.invalid/{stem}.spdx.json",
        "creationInfo": {"created": "2026-12-20T19:57:00Z", "creators": ["Tool: test"]},
        "packages": [
            {
                "SPDXID": "SPDXRef-Image",
                "name": stem,
                "versionInfo": f"{RELEASE_ID}-frontier",
                "checksums": [{"algorithm": "SHA256", "checksumValue": iso_sha}],
            }
        ],
        "relationships": [],
    }
    (directory / f"{stem}.spdx.json").write_text(json.dumps(spdx))

    qualification = {
        "iso": {
            "filename": iso.name,
            "sha256": iso_sha,
            "build_version": f"{RELEASE_ID}-{channel}",
        },
        "rig": "test rig",
        "boot_type": "cold",
        "gates": {
            gate: {"status": "PASS", "command": "run", "summary": "passed", "evidence_ref": "log"}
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
        "a5_smoketests": {"passed": 1, "failed_unreviewed": [], "expected_failures": []},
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


@pytest.mark.parametrize(
    "channel",
    ["rolling", "trixie"],
)
@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("status", "in_progress", "no longer matches"),
        ("conclusion", "failure", "no longer matches"),
        ("head_branch", "trixie", "no longer matches"),
        ("head_sha", "e" * 40, "no longer matches"),
        ("run_attempt", 2, "no longer matches"),
        ("path", ".github/workflows/other.yml@refs/heads/rolling", "not from"),
    ],
)
def test_shadow_artifacts_reject_run_metadata_drift(
    tmp_path, signing_key, monkeypatch, channel, field, value, message
):
    pair = _candidate_pair(tmp_path, signing_key)
    directory = pair[0] if channel == "rolling" else pair[2]
    stem = f"vyos-{RELEASE_ID}-{channel}-arm64"
    source_commit = ("a" if channel == "rolling" else "b") * 40
    candidate = {
        "source_commit": source_commit,
        "iso_sha256": hashlib.sha256((directory / f"{stem}.iso").read_bytes()).hexdigest(),
        "run": {"id": "1001", "attempt": "1"},
        "artifact": {"id": "2001", "name": stem},
        "scan": {
            "artifact": {"id": "3001", "name": f"verify-report-{RELEASE_ID}-{channel}"},
            "results_sha256": hashlib.sha256((directory / "verify-results.json").read_bytes()).hexdigest(),
        },
        "qualification": {"status": "PASS", "sha256": "f" * 64},
    }
    run = {
        "status": "completed",
        "conclusion": "success",
        "head_branch": channel,
        "head_sha": source_commit,
        "run_attempt": 1,
        "path": ".github/workflows/self-hosted-build.yml@refs/heads/" + channel,
    }
    run[field] = (
        "trixie" if field == "head_branch" and channel == "rolling"
        else "rolling" if field == "head_branch"
        else value
    )
    monkeypatch.setattr(ARTIFACT_MODULE, "PUBLIC_KEY", pair[4])
    monkeypatch.setattr(ARTIFACT_MODULE, "json_command", lambda _: run)

    with pytest.raises(RuntimeError, match=message):
        ARTIFACT_MODULE.download_exact(
            repo="example/repo",
            channel=channel,
            release_id=RELEASE_ID,
            candidate=candidate,
            temp=tmp_path / "download",
        )


def test_artifact_api_helpers_fail_closed(monkeypatch):
    command = ARTIFACT_MODULE.command
    monkeypatch.setattr(
        ARTIFACT_MODULE,
        "command",
        lambda _: subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout='{"id": 2001}\nnot-json\n', stderr="",
        ),
    )
    with pytest.raises(RuntimeError, match="artifact listing is invalid JSON"):
        ARTIFACT_MODULE.read_artifacts("example/repo", "1001")

    monkeypatch.setattr(ARTIFACT_MODULE, "command", command)
    monkeypatch.setattr(
        ARTIFACT_MODULE.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["gh"], returncode=1, stdout="", stderr="API unavailable",
        ),
    )
    with pytest.raises(RuntimeError, match="API unavailable"):
        ARTIFACT_MODULE.command(["gh", "api"])


def test_artifact_json_and_signature_helpers_fail_closed(tmp_path, monkeypatch):
    command = ARTIFACT_MODULE.command
    monkeypatch.setattr(
        ARTIFACT_MODULE,
        "command",
        lambda _: subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout="not-json", stderr="",
        ),
    )
    with pytest.raises(RuntimeError, match="returned invalid JSON"):
        ARTIFACT_MODULE.json_command(["gh", "api"])

    message = tmp_path / "manifest.json"
    signature = tmp_path / "manifest.json.minisig"
    message.write_text("{}", encoding="utf-8")
    signature.write_text("signature", encoding="utf-8")
    monkeypatch.setattr(ARTIFACT_MODULE, "command", command)
    monkeypatch.setattr(
        ARTIFACT_MODULE.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["minisign"], returncode=1, stdout="", stderr="signature invalid",
        ),
    )
    with pytest.raises(RuntimeError, match="signature invalid"):
        ARTIFACT_MODULE.verify_signature(message)


@pytest.mark.parametrize(
    ("candidate", "message"),
    [
        (None, "candidate is malformed"),
        ({}, "metadata is malformed"),
        ({"run": {}, "artifact": {}, "scan": {"artifact": {}}}, "run ID/attempt is invalid"),
        (
            {"run": {"id": "1", "attempt": "1"}, "artifact": {}, "scan": []},
            "metadata is malformed",
        ),
        (
            {"run": {"id": "1", "attempt": "1"}, "artifact": {}, "scan": {}},
            "scan artifact is malformed",
        ),
    ],
)
def test_download_exact_rejects_malformed_pair_metadata(candidate, message):
    with pytest.raises(RuntimeError, match=message):
        ARTIFACT_MODULE.download_exact(
            repo="example/repo",
            channel="rolling",
            release_id=RELEASE_ID,
            candidate=candidate,
            temp=Path("/tmp/not-created"),
        )


@pytest.mark.parametrize("expired", [True, None])
def test_download_exact_rejects_expired_or_unknown_artifact_state(
    tmp_path, signing_key, monkeypatch, expired
):
    pair = _candidate_pair(tmp_path, signing_key)
    directory = pair[0]
    stem = f"vyos-{RELEASE_ID}-rolling-arm64"
    source_commit = "a" * 40
    candidate = {
        "source_commit": source_commit,
        "iso_sha256": hashlib.sha256((directory / f"{stem}.iso").read_bytes()).hexdigest(),
        "run": {"id": "1001", "attempt": "1"},
        "artifact": {"id": "2001", "name": stem},
        "scan": {
            "artifact": {"id": "3001", "name": f"verify-report-{RELEASE_ID}-rolling"},
            "results_sha256": hashlib.sha256((directory / "verify-results.json").read_bytes()).hexdigest(),
        },
        "qualification": {"status": "PASS", "sha256": "f" * 64},
    }
    monkeypatch.setattr(ARTIFACT_MODULE, "PUBLIC_KEY", pair[4])
    monkeypatch.setattr(
        ARTIFACT_MODULE,
        "json_command",
        lambda _: {
            "status": "completed",
            "conclusion": "success",
            "head_branch": "rolling",
            "head_sha": source_commit,
            "run_attempt": 1,
        },
    )
    monkeypatch.setattr(
        ARTIFACT_MODULE,
        "read_artifacts",
        lambda *_: [
            {"id": "2001", "name": stem, "expired": expired},
            {
                "id": "3001",
                "name": f"verify-report-{RELEASE_ID}-rolling",
                "expired": False,
            },
        ],
    )

    with pytest.raises(RuntimeError, match="missing, expired, or mismatched"):
        ARTIFACT_MODULE.download_exact(
            repo="example/repo",
            channel="rolling",
            release_id=RELEASE_ID,
            candidate=candidate,
            temp=tmp_path / "download",
        )


def test_shadow_artifact_cli_writes_read_only_report(tmp_path, monkeypatch, capsys):
    record = {
        "schema_version": 2,
        "release_id": RELEASE_ID,
        "release_tag": f"{RELEASE_ID}-frontier",
        "validation_status": "PASS",
        "channels": {channel: {} for channel in ("rolling", "trixie")},
    }
    record_path = tmp_path / "pair.json"
    record_path.write_text(json.dumps(record), encoding="utf-8")
    key = tmp_path / "public.key"
    key.write_text("test key", encoding="utf-8")
    minisign = tmp_path / "minisign"
    minisign.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    minisign.chmod(0o755)
    monkeypatch.setattr(ARTIFACT_MODULE, "PUBLIC_KEY", key)
    monkeypatch.setattr(ARTIFACT_MODULE, "MINISIGN", minisign)

    def download_exact(*, channel, temp, **_kwargs):
        asset_dir = temp / channel
        scan_dir = temp / f"{channel}-scan"
        asset_dir.mkdir()
        scan_dir.mkdir()
        iso = asset_dir / f"{channel}.iso"
        manifest = asset_dir / f"{channel}.manifest.json"
        scan_report = scan_dir / "verify-results.json"
        iso.write_bytes(channel.encode())
        manifest.write_text("{}", encoding="utf-8")
        scan_report.write_text("{}", encoding="utf-8")
        return iso, manifest, {}

    monkeypatch.setattr(ARTIFACT_MODULE, "download_exact", download_exact)
    output = tmp_path / "shadow" / "report.json"

    result = ARTIFACT_MODULE.main(
        [
            "--record",
            str(record_path),
            "--repo",
            "example/repo",
            "--output",
            str(output),
        ]
    )

    assert result == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["shadow_status"] == "PASS"
    assert report["published"] is False
    assert [item["channel"] for item in report["channels"]] == ["rolling", "trixie"]
    assert '"published": false' in capsys.readouterr().out


def test_shadow_artifact_cli_rejects_malformed_pair_record(tmp_path, monkeypatch, capsys):
    key = tmp_path / "public.key"
    key.write_text("test key", encoding="utf-8")
    minisign = tmp_path / "minisign"
    minisign.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    minisign.chmod(0o755)
    monkeypatch.setattr(ARTIFACT_MODULE, "PUBLIC_KEY", key)
    monkeypatch.setattr(ARTIFACT_MODULE, "MINISIGN", minisign)
    record_path = tmp_path / "pair.json"
    record_path.write_text('{"release_id":"invalid"}', encoding="utf-8")

    result = ARTIFACT_MODULE.main(
        [
            "--record",
            str(record_path),
            "--repo",
            "example/repo",
            "--output",
            str(tmp_path / "report.json"),
        ]
    )

    assert result == 1
    assert "schema, tag, or channels are invalid" in capsys.readouterr().err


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


def test_validator_json_and_regular_file_checks_report_invalid_inputs(tmp_path):
    errors = []
    assert VALIDATOR_MODULE.read_json(tmp_path / "missing.json", "record", errors) is None
    invalid_json = tmp_path / "invalid.json"
    invalid_json.write_text("{", encoding="utf-8")
    assert VALIDATOR_MODULE.read_json(invalid_json, "record", errors) is None
    invalid_encoding = tmp_path / "invalid-encoding.json"
    invalid_encoding.write_bytes(b"\xff")
    assert VALIDATOR_MODULE.read_json(invalid_encoding, "record", errors) is None
    array = tmp_path / "array.json"
    array.write_text("[]", encoding="utf-8")
    assert VALIDATOR_MODULE.read_json(array, "record", errors) is None
    assert not VALIDATOR_MODULE.require_regular_file(tmp_path / "missing", "missing", errors)
    symlink = tmp_path / "symlink"
    symlink.symlink_to(array)
    assert not VALIDATOR_MODULE.require_regular_file(symlink, "symlink", errors)
    assert len(errors) == 6


def test_validator_signature_errors_are_reported(tmp_path, monkeypatch):
    message = tmp_path / "message"
    signature = tmp_path / "message.minisig"
    message.write_text("candidate", encoding="utf-8")
    signature.write_text("signature", encoding="utf-8")
    errors = []
    monkeypatch.setattr(
        VALIDATOR_MODULE.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("minisign unavailable")),
    )
    VALIDATOR_MODULE.verify_signature(
        message, signature, "ISO", Path("minisign"), Path("key"), errors
    )
    assert "could not run Minisign" in errors[0]

    monkeypatch.setattr(
        VALIDATOR_MODULE.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["minisign"], returncode=1, stdout="", stderr="invalid signature",
        ),
    )
    VALIDATOR_MODULE.verify_signature(
        message, signature, "ISO", Path("minisign"), Path("key"), errors
    )
    assert "Minisign verification failed: invalid signature" in errors[1]


def test_paired_candidates_reject_unreadable_checksum(
    tmp_path, signing_key, monkeypatch, capsys
):
    pair = _candidate_pair(tmp_path, signing_key)
    checksum = pair[2] / f"vyos-{RELEASE_ID}-trixie-arm64.iso.sha256"
    checksum.write_bytes(b"\xff")

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert "ISO checksum: cannot read" in result.stderr


def test_paired_candidates_reject_missing_or_mismatched_spdx_sbom(
    tmp_path, signing_key, monkeypatch, capsys
):
    pair = _candidate_pair(tmp_path, signing_key)
    spdx_path = pair[0] / f"vyos-{RELEASE_ID}-rolling-arm64.spdx.json"
    spdx = json.loads(spdx_path.read_text(encoding="utf-8"))
    spdx["packages"][0]["checksums"][0]["checksumValue"] = "0" * 64
    spdx_path.write_text(json.dumps(spdx), encoding="utf-8")

    result = _validate(*pair, monkeypatch, capsys)
    assert result.returncode != 0
    assert "SPDX SBOM does not record matching ISO SHA-256" in result.stderr

    spdx_path.unlink()
    result = _validate(*pair, monkeypatch, capsys)
    assert result.returncode != 0
    assert "rolling SPDX SBOM: required regular file is missing" in result.stderr


def test_paired_candidates_reject_missing_iso_before_hashing(
    tmp_path, signing_key, monkeypatch, capsys
):
    pair = _candidate_pair(tmp_path, signing_key)
    (pair[0] / f"vyos-{RELEASE_ID}-rolling-arm64.iso").unlink()

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert "rolling ISO: required regular file is missing" in result.stderr


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("schema_version", "1", "schema_version must be 1"),
        ("source_branch", "trixie", "source_branch must be rolling"),
        ("audit", {"error_count": 1}, "audit must report zero errors"),
        ("revisions", [], "revisions field must be an object"),
    ],
)
def test_paired_candidates_reject_malformed_manifest_provenance(
    tmp_path, signing_key, monkeypatch, capsys, field, value, message
):
    pair = _candidate_pair(tmp_path, signing_key)
    manifest_path = pair[0] / f"vyos-{RELEASE_ID}-rolling-arm64.release-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest[field] = value
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    subprocess.run(
        [str(MINISIGN), "-S", "-s", str(signing_key[0]), "-m", str(manifest_path)],
        check=True,
        capture_output=True,
        text=True,
    )

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert message in result.stderr


@pytest.mark.parametrize(
    ("target", "value", "message"),
    [
        ("scan", False, "assembled-source scan did not pass"),
        ("trees", {"linux": {}, "vyos-build": {}}, "must contain all assembled source trees"),
        ("coderabbit", "incomplete", "static scan evidence failed"),
        ("gates", [], "qualification gates field must be an object"),
        ("smoke", [], "qualification A5 fields have an invalid shape"),
        ("smoke", {"passed": 0}, "a5_smoketests.passed must be a positive count"),
        ("smoke", {}, "a5_smoketests.passed must be a positive count"),
        ("command", "", "Gate 'D1-sgmii' missing non-empty command"),
        ("evidence_ref", "", "Gate 'D1-sgmii' missing non-empty evidence_ref"),
    ],
)
def test_paired_candidates_reject_invalid_scan_or_qualification_evidence(
    tmp_path, signing_key, monkeypatch, capsys, target, value, message
):
    pair = _candidate_pair(tmp_path, signing_key)
    if target in {"scan", "trees", "coderabbit"}:
        report_path = pair[2] / "verify-results.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if target == "scan":
            report["passed"] = value
        elif target == "trees":
            report["assembly"]["trees"] = value
        else:
            report["coderabbit"]["status"] = value
        report_path.write_text(json.dumps(report), encoding="utf-8")
    else:
        qualification_path = pair[3]
        qualification = json.loads(qualification_path.read_text(encoding="utf-8"))
        if target == "gates":
            qualification["gates"] = value
        elif target in {"command", "evidence_ref"}:
            qualification["gates"]["D1-sgmii"][target] = value
        else:
            qualification["a5_smoketests"] = value
        qualification_path.write_text(json.dumps(qualification), encoding="utf-8")

    result = _validate(*pair, monkeypatch, capsys)

    assert result.returncode != 0
    assert message in result.stderr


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
