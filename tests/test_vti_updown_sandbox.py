"""The VTI up/down hook must work inside strongSwan's restricted service."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
DATA = Path(__file__).resolve().parents[1] / "data"


def test_hook_does_not_inspect_processes():
    patch = (DATA / "vyos-1x-068-vti-updown-down-no-commit-lock.patch").read_text()
    added = "\n".join(l[1:] for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++"))
    code = re.sub(r"(?m)^\s*#.*$", "", added)
    assert "wait_for_commit_lock" not in code
    assert re.search(r"if not verb\.startswith\('down'\):\n\s+while commit_in_progress2\(\):", code)


def test_service_lets_the_hook_reach_its_state_and_sysctls():
    unit = (DATA / "vyos-1x-files/src/etc/systemd/system/strongswan.service.d/override.conf").read_text()
    settings = dict(l.split("=", 1) for l in unit.splitlines() if "=" in l and not l.startswith("#"))
    assert settings == {"ProcSubset": "all", "ProtectKernelTunables": "no", "PrivateTmp": "no",
                        "ReadWritePaths": "/tmp"}
