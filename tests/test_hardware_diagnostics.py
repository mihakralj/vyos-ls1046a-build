"""Host checks for diagnostics that render saved or synthetic board data."""

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
OP_MODE = ROOT / "data/vyos-1x-files/src/op_mode"


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dpaa_distinguishes_software_and_hardware_flowtables(monkeypatch):
    mod = _load(OP_MODE / "show_hardware_dpaa.py")
    output = """table inet testing {
    flowtable accelerated {
        hook ingress priority filter
        devices  =  { eth3, eth4 }
        flags offload
    }
    flowtable no_devices {
        hook ingress priority filter
        flags offload
    }
    flowtable software {
        hook ingress priority filter
        devices = { eth1 }
        comment "no flags offload on this path"
    }
}
"""

    def nft(args, **_kwargs):
        assert args == ["nft", "list", "flowtables"]
        return subprocess.CompletedProcess(args, 0, stdout=output)

    monkeypatch.setattr(mod, "_is_root", lambda: True)
    monkeypatch.setattr(mod.subprocess, "run", nft)
    assert mod.get_nft_flowtable_offloads() == {
        "eth3": "FDO", "eth4": "FDO", "eth1": "SW-Flowtable",
    }


def test_firmware_version_includes_build_stamp_after_binary_separator():
    mod = _load(OP_MODE / "show_hardware_firmware.py")
    assert mod.tfa_version_search(
        b"\0v2.10.0(release):example\0Built : 12:34:56, Dec 1 2026\0"
    ) == "v2.10.0(release):example (Built : 12:34:56, Dec 1 2026)"


def test_firmware_digest_omits_bytes_after_declared_image(tmp_path, monkeypatch, capsys):
    mod = _load(OP_MODE / "show_hardware_firmware.py")
    header = bytearray(76)
    header[:8] = b"\x00\x00\x00\x4cQEF\x01"
    image = tmp_path / "qef"
    monkeypatch.setattr(mod, "DT_FW", str(image))
    for padding in (b"padding A", b"padding B"):
        image.write_bytes(header + padding)
        assert mod.render_microcode(None) == 0
        output = capsys.readouterr().out
        assert "MD5 (first 76 B)" in output
        if padding == b"padding A":
            first = output
        else:
            assert output == first


def test_scheme_dump_distinguishes_empty_and_failed_reads(monkeypatch, capsys):
    mod = _load(ROOT / "bin/fdo-pcd-regdump.py")
    fields = dict.fromkeys((name for name, *_ in mod.SCHEME_FIELDS), 0)
    monkeypatch.setattr(mod, "kg_read_scheme", lambda *_args: (fields, 0))
    assert mod.dump_kg_scheme(None, 3) is False
    assert capsys.readouterr().out == ""
    fields["kgse_spc"] = 123
    assert mod.dump_kg_scheme(None, 3) is True
    assert "123 pkts classified" in capsys.readouterr().out
    monkeypatch.setattr(mod, "kg_read_scheme", lambda *_args: (None, 1))
    assert mod.dump_kg_scheme(None, 3) is False
    assert "read FAILED" in capsys.readouterr().out


@pytest.mark.parametrize("tick", ["nan", "inf", "-inf", "0"])
def test_led_simulation_rejects_nonpositive_or_nonfinite_tick(tick):
    result = subprocess.run(
        [sys.executable, str(ROOT / "board/scripts/led.py"), "simulate", tick],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 2
    assert "positive finite number" in result.stderr
