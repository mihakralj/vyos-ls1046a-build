# SPDX-License-Identifier: GPL-2.0-or-later
"""Host regression checks for pinned stock VPN packages."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _vpn_package_fixtures import ROOT, build_vpn_inputs, write_vpn_rootfs

sys.path.insert(0, str(ROOT / "bin"))
import ci_vpn_packages as vpn

pytestmark = pytest.mark.host


@pytest.fixture
def vpn_deb_inputs(tmp_path):
    debs = tmp_path / "vendor"
    debs.mkdir()
    pins = vpn.load_pins()
    build_vpn_inputs(debs, pins)
    return debs, pins


def test_stage_uses_reviewed_urls_and_rejects_tampered_cache(tmp_path, monkeypatch, vpn_deb_inputs):
    debs, pins = vpn_deb_inputs
    downloads = {pin["url"]: next(debs.glob(f"{name}_*.deb")).read_bytes()
                 for name, pin in pins["packages"].items() if "source" not in pin}
    built = {name: next(debs.glob(f"{name}_*.deb")) for name, pin in pins["packages"].items() if "source" in pin}
    monkeypatch.setattr(vpn, "build_source", lambda cache, name, pin, arch: built[name])
    real_run = vpn.subprocess.run
    urls = []

    def run(cmd, **kwargs):
        if cmd[0] == "curl":
            urls.append(cmd[-1])
            Path(cmd[cmd.index("--output") + 1]).write_bytes(downloads[cmd[-1]])
            return None
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(vpn.subprocess, "run", run)
    cache, includes = tmp_path / "cache", tmp_path / "includes"
    for run_number in (1, 2):
        packages = tmp_path / f"packages-{run_number}"
        packages.mkdir()
        vpn.stage(packages, includes, cache, pins)
        vpn.verify_staged(packages, pins)
    assert sorted(urls) == sorted(downloads)
    assert (includes / vpn.STRIP_KEEP_LIST).read_text().split() == list(pins["packages"])

    cached = next((cache / pins["packages"]["headscale"]["sha256"]).glob("*.deb"))
    body = cached.read_bytes()
    cached.write_bytes(body[:-1] + bytes([body[-1] ^ 1]))
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    with pytest.raises(ValueError, match="does not match the reviewed pin"):
        vpn.stage(fresh, includes, cache, pins)
    assert not list(fresh.glob("headscale_*.deb"))
    assert sorted(urls) == sorted(downloads)


def test_stage_and_gate_reject_disguised_duplicate(tmp_path, vpn_deb_inputs):
    debs, pins = vpn_deb_inputs
    packages = tmp_path / "packages"
    packages.mkdir()
    disguised = packages / "other_1_arm64.deb"
    shutil.copyfile(next(debs.glob("headscale_*.deb")), disguised)
    with pytest.raises(ValueError, match="headscale: competing staged VPN package"):
        vpn.stage(packages, tmp_path / "includes", tmp_path / "cache", pins)
    shutil.copyfile(disguised, debs / disguised.name)
    with pytest.raises(ValueError, match=r"headscale: expected one staged .deb, found 2"):
        vpn.verify_staged(debs, pins)


def test_gate_checks_package_metadata_even_when_hash_matches(vpn_deb_inputs):
    debs, pins = vpn_deb_inputs
    pin = pins["packages"]["headscale"]
    pin["version"] = "0.0.0"
    next(debs.glob("headscale_*.deb")).rename(debs / "headscale_0.0.0_arm64.deb")
    with pytest.raises(ValueError, match="expected package metadata"):
        vpn.verify_staged(debs, pins)


def test_gate_rejects_missing_staged_deb(vpn_deb_inputs):
    debs, pins = vpn_deb_inputs
    next(debs.glob("headscale_*.deb")).unlink()
    with pytest.raises(ValueError, match=r"headscale: expected one staged .deb, found 0"):
        vpn.verify_staged(debs, pins)


FAKE_GO = r"""#!/bin/sh
# Stand-in toolchain: "build" emits the package's main.go plus the ldflags.
[ "$1 $2" = "env GOVERSION" ] && { echo go9.9.9; exit 0; }
[ "$GOTOOLCHAIN $CGO_ENABLED $GOFLAGS" = "local 0 -mod=readonly -modcacherw" ] || exit 9
while [ $# -gt 1 ]; do
  case $1 in -o) out=$2; shift ;; -ldflags) ld=$2; shift ;; esac
  shift
done
mkdir -p "$(dirname "$out")" && { cat "$1/main.go"; echo "$ld"; } > "$out"
"""


@pytest.fixture
def source_pin(tmp_path, monkeypatch):
    """A local upstream repo, a one-patch series and a fake Go tarball pinned like the real one."""
    upstream = tmp_path / "upstream"
    (upstream / "cmd/tool").mkdir(parents=True)
    (upstream / "cmd/tool/main.go").write_text("upstream\n")
    (upstream / "LICENSE").write_text("license\n")
    git = ["git", "-C", str(upstream), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True, env={**os.environ, "GIT_COMMITTER_DATE": "1700000000 +0000",
                                                                    "GIT_AUTHOR_DATE": "1700000000 +0000"})
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()

    repo = tmp_path / "repo"
    (repo / "data/pkg").mkdir(parents=True)
    (repo / "data/pkg/0001-wgfp.patch").write_text(
        "--- a/cmd/tool/main.go\n+++ b/cmd/tool/main.go\n@@ -1 +1 @@\n-upstream\n+patched\n")
    (repo / "data/pkg/series").write_text("# comment\n0001-wgfp.patch\n")
    monkeypatch.setattr(vpn, "REPO_ROOT", repo)

    gotree = tmp_path / "gotree"
    (gotree / "go/bin").mkdir(parents=True)
    (gotree / "go/bin/go").write_text(FAKE_GO)
    (gotree / "go/bin/go").chmod(0o755)
    tarball = tmp_path / "go.tgz"
    subprocess.run(["tar", "-czf", str(tarball), "-C", str(gotree), "go"], check=True)
    go = {"version": "go9.9.9", "url": "https://example.invalid/go.tgz",
          "sha256": vpn.sha256(tarball), "size": tarball.stat().st_size}
    cache = tmp_path / "cache"
    (cache / go["sha256"]).mkdir(parents=True)
    shutil.copyfile(tarball, cache / go["sha256"] / "go.tgz")

    payload = b"patched\n-s -w -X example/version.short=1.0\n"
    pin = {
        "version": "1.0+frontier1",
        "source": {"repository": upstream.as_uri(), "commit": commit, "patches": "data/pkg", "go": go,
                   "tags": ["netgo"], "stamps": {"example/version.short": "1.0"},
                   "binaries": {"usr/bin/tool": "./cmd/tool"},
                   "install": {"usr/share/doc/tool/copyright": "LICENSE"}, "conffiles": [],
                   "control": {"Section": "net", "Description": "test tool"}},
        "files": {"usr/bin/tool": hashlib.sha256(payload).hexdigest(),
                  "usr/share/doc/tool/copyright": hashlib.sha256(b"license\n").hexdigest()},
        "units": [],
    }
    return cache, pin, gotree / "go/bin/go"


def test_source_build_applies_series_stamps_and_reuses_cache(source_pin, monkeypatch):
    cache, pin, _ = source_pin
    monkeypatch.chdir(cache.parent)
    deb = vpn.build_source(Path(cache.name), "tool", pin, "arm64")
    assert vpn.deb_fields(deb) == ["tool", "1.0+frontier1", "arm64"]
    assert vpn.payload_digests(deb) == pin["files"]

    shutil.rmtree(next(cache.glob("go-*")))  # a cache hit must not need the toolchain again
    assert vpn.build_source(cache, "tool", pin, "arm64") == deb


def test_source_build_rejects_output_that_differs_from_pin(source_pin):
    cache, pin, _ = source_pin
    pin["files"]["usr/bin/tool"] = "0" * 64
    with pytest.raises(ValueError, match="differs from the reviewed pin"):
        vpn.build_source(cache, "tool", pin, "arm64")
    assert not list(cache.glob("source-*/*.deb"))


def test_source_gate_rejects_unexpected_payload(source_pin, tmp_path):
    cache, pin, _ = source_pin
    deb = vpn.build_source(cache, "tool", pin, "arm64")
    root = tmp_path / "extracted"
    subprocess.run(["dpkg-deb", "-R", str(deb), str(root)], check=True)
    (root / "usr/bin/extra").write_bytes(b"smuggled")
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(deb)],
                   check=True, capture_output=True)
    with pytest.raises(ValueError, match="differs from the source layout"):
        vpn.verify_source_deb(deb, pin)


@pytest.mark.parametrize(("change", "error"), [
    ("version", "expected Version"),
    ("architecture", "expected Architecture"),
    ("duplicate", "expected one dpkg stanza, found 2"),
    ("unmasked", "is not masked to /dev/null"),
    ("enabled", "unexpected boot dependency"),
    ("stale", "missing or differs from pinned payload"),
])
def test_installed_gate_rejects_drift(tmp_path, change, error):
    status = tmp_path / "var/lib/dpkg/status"
    status.parent.mkdir(parents=True)
    status.touch()
    pins = vpn.load_pins()
    write_vpn_rootfs(tmp_path, pins)
    text = status.read_text()
    if change == "version":
        text = text.replace(pins["packages"]["headscale"]["version"], "0.0.0")
    elif change == "architecture":
        text = text.replace("Architecture: arm64", "Architecture: amd64")
    elif change == "duplicate":
        text += "\n" + text.strip().split("\n\n")[0] + "\n"
    elif change == "unmasked":
        (tmp_path / vpn.UNIT_DIR / "headscale.service").unlink()
    elif change == "enabled":
        enabled = tmp_path / vpn.UNIT_DIR / "multi-user.target.wants/headscale.service"
        enabled.parent.mkdir()
        enabled.symlink_to("/usr/lib/systemd/system/headscale.service")
    else:
        (tmp_path / "usr/sbin/tailscaled").write_bytes(b"same version, wrong bytes")
    paths = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if not p.is_dir()}
    _, errors = vpn.verify_installed(text, paths, tmp_path, pins)
    assert any(error in entry for entry in errors), errors


STRIP_HOOK = "data/live-build-config/hooks/live/92-strip-symbols.chroot"
STRIP_PATCH = ROOT / "data/vyos-build-018-strip-keep-pinned-packages.patch"


def _shim(bin_dir, name, body):
    path = bin_dir / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def strip_hook(tmp_path):
    vyos_build = ROOT / "vyos-build"
    if not (vyos_build / ".git").exists():
        pytest.skip("vyos-build checkout not present")
    tree = tmp_path / "vb"
    (tree / STRIP_HOOK).parent.mkdir(parents=True)
    (tree / STRIP_HOOK).write_bytes(subprocess.check_output(
        ["git", "-C", str(vyos_build), "show", f"HEAD:{STRIP_HOOK}"]))
    subprocess.run(["git", "apply", str(STRIP_PATCH)], cwd=tree, check=True)

    bin_dir, log = tmp_path / "bin", tmp_path / "stripped"
    bin_dir.mkdir()
    _shim(bin_dir, "find", 'for f in tailscale headscale other; do echo "$1/$f: ELF, not stripped"; done\n')
    _shim(bin_dir, "strip", f'eval "echo \\${{$#}}" >> {log}\n')
    _shim(bin_dir, "apt-get", "exit 0\n")
    _shim(bin_dir, "dpkg-query", '''shift
for p; do case $p in
  libbinutils) echo /usr/lib/libbfd.so ;;
  tailscale|headscale) printf '/.\\n/usr/bin\\n/usr/bin/%s\\n/usr/sbin/%s\\n' "$p" "$p" ;;
  *) echo "dpkg-query: package '$p' is not installed" >&2; exit 1 ;;
esac; done
''')

    def run(keep_names):
        keep = tmp_path / "keep"
        keep.write_text("".join(f"{name}\n" for name in keep_names), encoding="utf-8")
        log.unlink(missing_ok=True)
        result = subprocess.run(["sh", str(tree / STRIP_HOOK)], capture_output=True, text=True, check=False,
                                env={"PATH": f"{bin_dir}:/usr/bin:/bin", "STRIP_KEEP_PACKAGES": str(keep)})
        return result, set(log.read_text().split()) if log.exists() else set()
    return run


def test_strip_hook_keeps_pinned_package_payload(strip_hook):
    result, stripped = strip_hook(vpn.load_pins()["packages"])
    assert result.returncode == 0, result.stderr
    assert {"/usr/bin/other", "/usr/sbin/other", "/usr/lib/openvpn/tailscale"} <= stripped
    assert not stripped & {f"/usr/{d}/{p}" for d in ("bin", "sbin") for p in ("tailscale", "headscale")}


def test_pinned_docs_survive_rootfs_excludes():
    # vyos-build data/live-build-config/rootfs/excludes drops
    # usr/share/doc/*/!(copyright*|README*) from the squashfs.
    for name, pin in vpn.load_pins()["packages"].items():
        shipped = {*vpn.payload_hashes(pin), *pin.get("source", {}).get("install", {})}
        for rel in shipped:
            parts = rel.split("/")
            if parts[:3] == ["usr", "share", "doc"]:
                assert parts[-1].startswith(("copyright", "README")), f"{name}: {rel} is excluded from the image"


def test_strip_hook_fails_closed_on_unknown_pinned_package(strip_hook):
    result, stripped = strip_hook(["tailscale", "missing-package"])
    assert result.returncode != 0
    assert "pinned packages" in result.stderr
    assert not stripped


def test_command_line_reports_the_gate_result(monkeypatch, capsys, vpn_deb_inputs, tmp_path):
    debs, pins = vpn_deb_inputs
    monkeypatch.setattr(vpn, "load_pins", lambda: pins)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["ci_vpn_packages.py", *map(str, args)])
        return vpn.main()
    assert run("check", debs) == 0
    assert "gate PASSED" in capsys.readouterr().out
    assert run("apt-specs", debs) == 0
    specs = capsys.readouterr().out.split()
    assert specs == [f"{name}={pin['version']}" for name, pin in pins["packages"].items()]

    calls = []
    monkeypatch.setattr(vpn, "build_source", lambda cache, name, pin, arch: calls.append((name, arch)))
    assert run("build", tmp_path / "cache") == 0
    assert calls == [(name, "arm64") for name, pin in pins["packages"].items() if "source" in pin]
    assert run("stage", debs, tmp_path / "includes", tmp_path / "cache") == 1
    assert "::error::FATAL: VPN packages:" in capsys.readouterr().err
    assert run("check", tmp_path / "missing") == 1


def test_pins_need_both_packages_and_one_origin_each(monkeypatch, tmp_path):
    path = tmp_path / "pins.json"
    monkeypatch.setattr(vpn, "PIN_PATH", path)
    good = json.loads((ROOT / "data/vpn-packages.json").read_text())
    path.write_text(json.dumps({**good, "architecture": "amd64"}))
    with pytest.raises(ValueError, match="expected ARM64 pins"):
        vpn.load_pins()
    for pin in good["packages"].values():
        pin.pop("source", None)
        pin.pop("url", None)
    path.write_text(json.dumps(good))
    with pytest.raises(ValueError, match="exactly one of a vendor DEB or a source build"):
        vpn.load_pins()


def test_artifact_must_be_a_regular_file(tmp_path):
    (tmp_path / "link").symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="regular pinned artifact"):
        vpn.verify_artifact(tmp_path / "link", {"size": 0, "sha256": ""})
