# SPDX-License-Identifier: GPL-2.0-or-later
"""Host regression checks for pinned stock VPN packages."""

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _vpn_package_fixtures import ROOT, build_vpn_inputs, write_vpn_rootfs

sys.path.insert(0, str(ROOT / "bin"))
import ci_vpn_packages as vpn  # noqa: E402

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
                 for name, pin in pins["packages"].items()}
    notice = pins["packages"]["tailscale"]["notice"]
    notice_bytes = b"verified test notice"
    notice.update(size=len(notice_bytes), sha256=hashlib.sha256(notice_bytes).hexdigest())
    downloads[notice["url"]] = notice_bytes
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
    assert (includes / notice["path"]).read_bytes() == notice_bytes
    assert (includes / vpn.STRIP_KEEP_LIST).read_text().split() == list(pins["packages"])

    cached = next((cache / pins["packages"]["tailscale"]["sha256"]).glob("*.deb"))
    body = cached.read_bytes()
    cached.write_bytes(body[:-1] + bytes([body[-1] ^ 1]))
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    with pytest.raises(ValueError, match="does not match the reviewed pin"):
        vpn.stage(fresh, includes, cache, pins)
    assert not list(fresh.glob("*.deb"))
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


def test_strip_hook_fails_closed_on_unknown_pinned_package(strip_hook):
    result, stripped = strip_hook(["tailscale", "missing-package"])
    assert result.returncode != 0
    assert "pinned packages" in result.stderr
    assert not stripped
