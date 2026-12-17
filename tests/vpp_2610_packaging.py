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


def test_ci_build_vpp_script_syntax_and_pin():
    script = REPO_ROOT / "bin/ci-build-vpp.sh"
    assert script.is_file()
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    lock = (REPO_ROOT / "versions.lock").read_text(encoding="utf-8")
    assert "VPP_REF:=stable/2610" in lock
    assert "VPP_COMMIT:=69027bb0929940ae153b3267b9c5c195c0c5a543" in lock
