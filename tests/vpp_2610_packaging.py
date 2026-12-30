"""T-FR-V1: VPP 26.10 patch series and startup.conf.j2 plugin enablement gate."""
from pathlib import Path
import subprocess

import pytest

pytestmark = pytest.mark.host
REPO_ROOT = Path(__file__).resolve().parent.parent


def test_vpp_2610_patch_series_complete_and_ordered():
    patch_dir = REPO_ROOT / "data/vpp-2610-patches"
    patches = sorted(patch_dir.glob("*.patch"))
    assert len(patches) == 41
    prefixes = [p.name[:4] for p in patches]
    assert prefixes == [f"{i:04d}" for i in range(1, 42)]


def test_vyos1x_083_enables_vpp_2610_split_plugins():
    patch = REPO_ROOT / "data/vyos-1x-083-vpp-2610-plugins.patch"
    text = patch.read_text(encoding="utf-8")
    assert "a/data/templates/vpp/startup.conf.j2" in text
    for plugin in ("tap_plugin.so", "ipip_plugin.so", "policer_plugin.so"):
        assert f"+    plugin {plugin} {{ enable }}" in text


def test_ci_build_vpp_script_syntax():
    script = REPO_ROOT / "bin/ci-build-vpp.sh"
    assert script.is_file()
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("plugins, rc", [(("af_xdp", "linux_cp"), 0), (("af_xdp",), 1), (("linux_cp",), 1)])
def test_bundle_without_a_needed_plugin_is_refused(tmp_path, plugins, rc):
    """VPP's CMake only warns when a plugin's library is missing; the packages then look complete."""
    for name in ("vpp", "libvppinfra", "vpp-plugin-core"):
        root = tmp_path / name
        (root / "DEBIAN").mkdir(parents=True)
        (root / "DEBIAN/control").write_text(
            f"Package: {name}\nVersion: 26.10-1\nArchitecture: all\nMaintainer: t <t@example.com>\nDescription: t\n")
        (root / "usr/lib/vpp_plugins").mkdir(parents=True)
        for plugin in plugins:
            (root / f"usr/lib/vpp_plugins/{plugin}_plugin.so").touch()
        subprocess.run(["dpkg-deb", "--root-owner-group", "-b", str(root), str(tmp_path / f"{name}_26.10-1_all.deb")],
                       check=True, capture_output=True)
    text = (REPO_ROOT / "bin/ci-build-vpp.sh").read_text(encoding="utf-8")
    func = text[text.index("verify_bundle() {"):text.index("\n}\n", text.index("verify_bundle() {")) + 3]
    res = subprocess.run(["bash", "-c", f"set -euo pipefail\n{func}\nverify_bundle {tmp_path}"], capture_output=True, text=True)
    assert res.returncode == rc, res.stderr


def test_ci_can_switch_it_on():
    flows = REPO_ROOT / ".github/workflows"
    assert "vpp_2610: ${{ github.event.inputs.vpp_2610 == 'true' }}" in (flows / "self-hosted-build.yml").read_text()
    assert "BUILD_VPP_2610: ${{ inputs.vpp_2610 && '1' || '0' }}" in (flows / "auto-build.yml").read_text()
