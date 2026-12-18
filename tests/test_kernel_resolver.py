"""Host tests for T-FR-C1 / T-FR-C2 authoritative kernel resolver."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RESOLVER = REPO_ROOT / "kernel" / "common" / "scripts" / "sync-kernel-version.sh"


def _run_resolver(env_extra: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        **env_extra,
    }
    return subprocess.run(
        ["bash", str(RESOLVER), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _parse_kv(output: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in output.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def test_resolves_stable_version_from_lock(tmp_path: Path):
    lock = tmp_path / "versions.lock"
    lock.write_text(
        ': "${KERNEL_VERSION:=6.18.68}"\n'
        ': "${KERNEL_SERIES:=6.18}"\n'
        ': "${KERNEL_REVISION:=1}"\n',
        encoding="utf-8",
    )
    res = _run_resolver({"VERSIONS_LOCK": str(lock)}, "print")
    assert res.returncode == 0, res.stderr
    kv = _parse_kv(res.stdout)
    assert kv["KERNEL_VERSION"] == "6.18.68"
    assert kv["KERNEL_SERIES"] == "6.18"
    assert kv["KERNEL_REVISION"] == "1"
    assert kv["SOURCE"] == "versions.lock"


def test_resolves_rc_versions_and_derives_xy_series(tmp_path: Path):
    for rc_ver in ("7.4-rc6", "7.4.0-rc7"):
        lock = tmp_path / f"versions-{rc_ver}.lock"
        lock.write_text(
            f': "${{KERNEL_VERSION:={rc_ver}}}"\n'
            ': "${KERNEL_SERIES:=7.4}"\n'
            ': "${KERNEL_REVISION:=1}"\n',
            encoding="utf-8",
        )
        res = _run_resolver({"VERSIONS_LOCK": str(lock)}, "print")
        assert res.returncode == 0, res.stderr
        kv = _parse_kv(res.stdout)
        assert kv["KERNEL_VERSION"] == rc_ver
        assert kv["KERNEL_SERIES"] == "7.4"
        chk = _run_resolver({"VERSIONS_LOCK": str(lock)}, "--check")
        assert chk.returncode == 0, chk.stderr


def test_rejects_invalid_version_and_invalid_source_hashes(tmp_path: Path):
    lock = tmp_path / "versions.lock"
    lock.write_text(
        ': "${KERNEL_VERSION:=7.4-rc6}"\n'
        ': "${KERNEL_SERIES:=7.4}"\n'
        ': "${KERNEL_REVISION:=1}"\n',
        encoding="utf-8",
    )
    bad_ver = _run_resolver({"VERSIONS_LOCK": str(lock), "KERNEL_VERSION": "not-a-ver"}, "print")
    assert bad_ver.returncode != 0

    bad_sha1 = _run_resolver({"VERSIONS_LOCK": str(lock), "KERNEL_SOURCE_COMMIT": "xyz"}, "print")
    assert bad_sha1.returncode != 0

    bad_sha256 = _run_resolver({"VERSIONS_LOCK": str(lock), "KERNEL_SOURCE_SHA256": "1234"}, "print")
    assert bad_sha256.returncode != 0

    good_sha1 = "a" * 40
    good_sha256 = "b" * 64
    ok = _run_resolver(
        {
            "VERSIONS_LOCK": str(lock),
            "KERNEL_SOURCE_COMMIT": good_sha1,
            "KERNEL_SOURCE_SHA256": good_sha256,
        },
        "print",
    )
    assert ok.returncode == 0, ok.stderr
    kv = _parse_kv(ok.stdout)
    assert kv["KERNEL_SOURCE_COMMIT"] == good_sha1
    assert kv["KERNEL_SOURCE_SHA256"] == good_sha256
