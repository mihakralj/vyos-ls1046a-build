import importlib.util
from pathlib import Path
import shutil
import subprocess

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


def test_optional_vpp_uses_staged_version_not_feed_candidate(monkeypatch, tmp_path):
    monkeypatch.setenv("BUILD_VPP_2610", "1")
    monkeypatch.setattr(MANIFEST, "REQUIRED_STAGED_PACKAGES", ())
    for package in ("vpp", "libvppinfra", "vpp-plugin-core"):
        (tmp_path / f"{package}_26.10_arm64.deb").touch()
    monkeypatch.setattr(
        MANIFEST.subprocess, "check_output",
        lambda args, **kwargs: f"{Path(args[-1]).name.split('_')[0]}\t26.10",
    )
    staged = MANIFEST.staged_package_versions(tmp_path)
    assert staged == {"vpp": "26.10", "libvppinfra": "26.10", "vpp-plugin-core": "26.10"}
    assert MANIFEST.check_feed_pins({"vpp": "26.10"}, {"vpp": "25.10"}, staged) == []
    errors, _ = MANIFEST.verify_rootfs_state(
        {"vpp": "25.10"}, set(), set(), {}, staged,
        required_pkgs=("vpp",), required_prefixes=(), required_kmods=(), required_files=(),
    )
    assert any("staged package 'vpp'" in error for error in errors)


def test_optional_vpp_requires_staged_package(monkeypatch, tmp_path):
    monkeypatch.setenv("BUILD_VPP_2610", "1")
    monkeypatch.setattr(MANIFEST, "REQUIRED_STAGED_PACKAGES", ())
    with pytest.raises(ValueError, match="expected one .deb for vpp"):
        MANIFEST.staged_package_versions(tmp_path)


def test_optional_vpp_requires_the_complete_staged_bundle(monkeypatch, tmp_path):
    monkeypatch.setenv("BUILD_VPP_2610", "1")
    monkeypatch.setattr(MANIFEST, "REQUIRED_STAGED_PACKAGES", ())
    (tmp_path / "vpp_26.10_arm64.deb").touch()
    monkeypatch.setattr(MANIFEST.subprocess, "check_output", lambda *args, **kwargs: "vpp\t26.10")
    with pytest.raises(ValueError, match="expected one .deb for libvppinfra"):
        MANIFEST.staged_package_versions(tmp_path)


def test_optional_vpp_does_not_require_a_feed_candidate(monkeypatch, tmp_path):
    monkeypatch.setenv("BUILD_VPP_2610", "1")
    monkeypatch.setenv("FEED_PACKAGE_PINS", FEED_VERSIONS.replace("vpp=1 ", ""))
    assert "vpp" not in MANIFEST.read_feed_pins(tmp_path)


FEED_VERSIONS = (
    "vpp=1 frr=2 iproute2=3 nftables=4 libnftnl11=5 "
    "conntrack=6 ethtool=7 libbpf1=8 libxdp1=9"
)


def test_feed_versions_can_be_supplied_without_a_lock(monkeypatch, tmp_path):
    monkeypatch.setenv("FEED_PACKAGE_PINS", FEED_VERSIONS)
    pins = MANIFEST.read_feed_pins(tmp_path)
    assert pins["vpp"] == "1"
    assert pins["libxdp1"] == "9"
    assert len(pins) == 9


def test_feed_versions_use_apt_candidates_not_legacy_lock(monkeypatch, tmp_path):
    (tmp_path / "versions.lock").write_text(f': "${{FEED_PACKAGE_PINS:={FEED_VERSIONS}}}"\n')
    monkeypatch.delenv("FEED_PACKAGE_PINS", raising=False)
    candidates = dict(item.split("=") for item in FEED_VERSIONS.split())
    candidates["vpp"] = "10"
    monkeypatch.setattr(MANIFEST, "resolve_feed_candidates", lambda _: candidates)
    assert MANIFEST.read_feed_pins(tmp_path)["vpp"] == "10"


@pytest.mark.parametrize("pins", [
    "", "vpp", "vpp=", "=1", FEED_VERSIONS + " vpp=2",
    FEED_VERSIONS.replace("libxdp1=9", ""),
])
def test_feed_versions_reject_missing_or_invalid_inputs(monkeypatch, tmp_path, pins):
    monkeypatch.setenv("FEED_PACKAGE_PINS", pins)
    with pytest.raises(ValueError):
        MANIFEST.read_feed_pins(tmp_path)


def test_feed_versions_reject_missing_lock_and_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("FEED_PACKAGE_PINS", raising=False)
    with pytest.raises(ValueError):
        MANIFEST.read_feed_pins(tmp_path)


def test_feed_candidates_use_build_apt_indexes_not_installed_status(monkeypatch, tmp_path):
    root = tmp_path / "vyos-build/build/chroot"
    root.mkdir(parents=True)
    lines = "\n".join(f"{item.split('=')[0]}:\n  Candidate: {item.split('=')[1]}"
                      for item in FEED_VERSIONS.split())
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=lines)

    monkeypatch.setattr(MANIFEST.subprocess, "run", fake_run)
    assert MANIFEST.resolve_feed_candidates(tmp_path)["vpp"] == "1"
    assert "Dir::State::status=/dev/null" in calls[0]
    assert f"Dir={root}" in calls[0]


def test_trixie_apt_prefers_newer_available_package(tmp_path):
    if not shutil.which("apt-get") or not shutil.which("apt-cache"):
        pytest.skip("APT tools are required")
    root = tmp_path / "apt"
    for directory in ("etc/apt/preferences.d", "var/lib/apt/lists/partial",
                      "var/cache/apt/archives/partial", "var/lib/dpkg"):
        (root / directory).mkdir(parents=True)
    (root / "var/lib/dpkg/status").touch()
    prefs = Path(__file__).resolve().parents[1] / "data/apt-preferences/upstream-vyos"
    shutil.copyfile(prefs, root / "etc/apt/preferences.d/upstream-vyos")
    sources = []
    for suite, version in (("trixie", "2.0"), ("rolling", "1.0")):
        repo = tmp_path / suite
        distribution = repo / "dists" / suite
        packages = distribution / "main/binary-arm64/Packages"
        packages.parent.mkdir(parents=True)
        packages.write_text(
            f"Package: test-feed-package\nVersion: {version}\nArchitecture: arm64\n"
            "Filename: pool/test.deb\nDescription: test package\n\n"
            f"Package: test-newer-rolling\nVersion: {'1.0' if suite == 'trixie' else '2.0'}\n"
            "Architecture: arm64\nFilename: pool/test.deb\nDescription: test package\n\n"
            f"Package: openssl\nVersion: {'1.0' if suite == 'trixie' else '2.0'}\n"
            "Architecture: arm64\nFilename: pool/test.deb\nDescription: test package\n\n"
        )
        (distribution / "Release").write_text(
            f"Suite: {suite}\nCodename: {suite}\nArchitectures: arm64\nComponents: main\n"
        )
        sources.append(f"deb [trusted=yes] {repo.as_uri()} {suite} main\n")
    (root / "etc/apt/sources.list").write_text("".join(sources))
    options = ["-o", f"Dir={root}", "-o", "Dir::Etc::sourceparts=-",
               "-o", "APT::Architecture=arm64", "-o", "APT::Sandbox::User=root"]
    subprocess.run(["apt-get", *options, "update"], check=True, capture_output=True, timeout=30)
    policy = subprocess.run(
        ["apt-cache", *options, "policy", "test-feed-package", "test-newer-rolling", "openssl"],
        check=True, capture_output=True, text=True, timeout=10,
    )
    candidates = {}
    for line in policy.stdout.splitlines():
        if line and not line.startswith(" ") and line.endswith(":"):
            package = line[:-1]
        elif line.strip().startswith("Candidate: "):
            candidates[package] = line.split()[-1]
    assert candidates["test-feed-package"] == "2.0"
    assert candidates["test-newer-rolling"] == "2.0"
    assert candidates["openssl"] == "1.0"


@pytest.mark.parametrize("output", [
    "vpp:\n  Candidate: (none)\n",
    "vpp:\n  Candidate: 1\nvpp:\n  Candidate: 2\n",
    "",
])
def test_feed_candidates_reject_missing_or_ambiguous_metadata(monkeypatch, tmp_path, output):
    root = tmp_path / "vyos-build/build/chroot"
    root.mkdir(parents=True)
    monkeypatch.setattr(
        MANIFEST.subprocess, "run",
        lambda args, **kwargs: subprocess.CompletedProcess(args, 0, stdout=output),
    )
    with pytest.raises(ValueError):
        MANIFEST.resolve_feed_candidates(tmp_path)


def test_manifest_rejects_prefix_outside_output_dir(tmp_path, capsys):
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as exc:
        MANIFEST.main(["--rootfs-dir", str(tmp_path), "--out-dir", str(out), "--prefix", "../report"])
    assert exc.value.code == 2
    assert "--prefix" in capsys.readouterr().err
    assert not out.exists()
