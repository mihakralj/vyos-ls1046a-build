import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
PATH = Path(__file__).resolve().parents[1] / "bin/ci-verify-iso-manifest.py"
SPEC = importlib.util.spec_from_file_location("ci_verify_iso_manifest", PATH)
MANIFEST = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MANIFEST)


def test_manifest_rejects_non_commit_vyos1x_revision(monkeypatch, tmp_path):
    monkeypatch.setenv("VYOS1X_COMMIT", "rolling")
    with pytest.raises(SystemExit, match="VYOS1X_COMMIT"):
        MANIFEST._vyos1x_revision(tmp_path)


def test_manifest_records_resolved_vyos1x_revision(monkeypatch, tmp_path):
    monkeypatch.setenv("VYOS1X_COMMIT", "a" * 40)
    assert MANIFEST._vyos1x_revision(tmp_path)["resolved_commit"] == "a" * 40


def test_manifest_rejects_prefix_outside_output_dir(tmp_path, capsys):
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as exc:
        MANIFEST.main(["--rootfs-dir", str(tmp_path), "--out-dir", str(out), "--prefix", "../report"])
    assert exc.value.code == 2
    assert "--prefix" in capsys.readouterr().err
    assert not out.exists()
