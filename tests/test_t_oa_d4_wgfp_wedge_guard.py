"""Host regression guard for #19 (T-OA-D4 / T-FR-Q3): preserve F-338 QMan PFDR PoC clean."""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_f338_qman_pfdr_poc_clean_is_present_and_manifested():
    f338 = REPO_ROOT / "bin" / "kernel-fixups" / "F_338.py"
    assert f338.is_file(), "F_338.py missing — QMan PFDR arm64 wedge protection lost"
    src = f338.read_text(encoding="utf-8")
    assert "dcache_clean_inval_poc" in src
    assert "drivers/soc/fsl/qbman/qman_ccsr.c" in src

    manifest = json.loads((REPO_ROOT / "bin" / "kernel-fixups" / "manifest.json").read_text(encoding="utf-8"))
    active = manifest.get("active", manifest)
    assert "F_338.py" in active, "F_338.py not listed in bin/kernel-fixups/manifest.json"


def test_f338_is_wired_into_ci_setup_kernel():
    setup = (REPO_ROOT / "bin" / "ci-setup-kernel.sh").read_text(encoding="utf-8")
    assert "F_338.py" in setup, "F_338.py not invoked in bin/ci-setup-kernel.sh"
