"""vpp-check reports how af_xdp_plugin.so gets libxdp: VPP links it statically, so ldd alone cannot tell."""
import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
SCRIPT = Path(__file__).resolve().parent.parent / "board/scripts/vpp-check"


@pytest.mark.parametrize("ldd_out, content, level, words", [
    ("libc.so.6 => /lib/libc.so.6", b"\0xsk_socket__create\0", "ok", "static"),
    ("libxdp.so.1 => /lib/libxdp.so.1", b"\0xsk_socket__create\0", "ok", "libxdp.so"),
    ("libc.so.6 => /lib/libc.so.6", b"\0other\0", "warn", "no XSK socket API"),
])
def test_linkage(tmp_path, ldd_out, content, level, words):
    body = re.search(r"^xdp_linkage\(\) \{\n.*?^\}\n", SCRIPT.read_text(), re.M | re.S)
    assert body, "xdp_linkage() missing"
    plugin = tmp_path / "af_xdp_plugin.so"
    plugin.write_bytes(content)
    ldd = tmp_path / "ldd"
    ldd.write_text(f"#!/bin/sh\necho '{ldd_out}'\n")
    ldd.chmod(0o755)
    run = subprocess.run(
        ["bash", "-c", 'ok() { echo "ok $*"; }; warn() { echo "warn $*"; }\n' + body.group(0) + 'xdp_linkage "$1"', "-", str(plugin)],
        capture_output=True, text=True, check=True, env={"PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert run.stdout.startswith(level) and words in run.stdout


def test_plugin_section_uses_it():
    assert re.search(r'^\s+xdp_linkage "\$PLUGIN_PATH"$', SCRIPT.read_text(), re.M)
