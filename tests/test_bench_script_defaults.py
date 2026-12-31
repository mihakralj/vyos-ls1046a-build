"""Host test: bench scripts carry no lab addresses and say what is missing."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
BIN = Path(__file__).resolve().parents[1] / "bin"
VLAN = BIN / "vlan-offload-standard-test.sh"


@pytest.mark.parametrize("name", ["dev-build.sh", "vlan-offload-standard-test.sh"])
def test_no_private_addresses(name):
    assert not re.search(r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+|\bfd[0-9a-f]{2}:",
                         (BIN / name).read_text())


def test_addresses_come_from_the_environment_or_the_ignored_file(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / ".agents").mkdir()
    shutil.copy(VLAN, tmp_path / "bin")
    script = tmp_path / "bin" / VLAN.name
    ssh = tmp_path / "bin/ssh"
    ssh.write_text('#!/bin/sh\necho "$*" >> "$CALLS"\nexit 1\n')
    ssh.chmod(0o755)
    calls = tmp_path / "calls"
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "HOME": str(tmp_path),
           "OUTDIR": str(tmp_path / "out"), "CALLS": str(calls)}

    def run(**extra):
        return subprocess.run(["bash", str(script), "check"], env={**env, **extra},
                              capture_output=True, text=True, timeout=15)

    missing = run()
    assert missing.returncode == 1 and "set DUT_HOST and GEN_ADDR" in missing.stderr and not calls.exists()
    (tmp_path / ".agents/local.env").write_text(': "${DUT_HOST:=file@dut}"\n: "${GEN_ADDR:=gen}"\n')
    assert "DUT unreachable" in run().stdout and "file@dut" in calls.read_text()
    calls.unlink()
    run(DUT_HOST="env@dut")
    assert "env@dut" in calls.read_text() and "file@dut" not in calls.read_text()
