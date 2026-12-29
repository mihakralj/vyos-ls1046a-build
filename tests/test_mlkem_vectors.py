"""ML-KEM-768 (lib/crypto/mlkem.c): the KUnit suite and its published vectors, run on the build host.

The C2SP accumulated vectors cover key generation, encapsulation, decapsulation and implicit
rejection; FIPS 202 vectors cover the sponge. ASan and UBSan are on.
"""
import re
from pathlib import Path

import pytest
from _c_coverage import run_harness

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
CRYPTO = ROOT / "kernel/common/files/lib/crypto"


def test_kunit_suite_passes_on_the_host(tmp_path):
    kunit = (CRYPTO / "tests/mlkem_kunit.c").read_text()
    # mlkem_host.h stands in for every kernel header except crypto/mlkem.h.
    shim = tmp_path / "shim"
    for name in re.findall(r"#include <([^>]+)>", (CRYPTO / "mlkem.c").read_text() + kunit):
        if name != "crypto/mlkem.h":
            (shim / name).parent.mkdir(parents=True, exist_ok=True)
            (shim / name).touch()
    (shim / "linux/types.h").touch()
    out = run_harness(ROOT / "tests/dut/mlkem_host.c", tmp_path / "mlkem", CRYPTO / "mlkem.c",
                      extra_flags=("-O2", "-Wno-sign-compare", "-Wno-unused-parameter",
                                   "-I", str(ROOT), "-idirafter", str(shim),
                                   "-I", str(ROOT / "kernel/common/files/include")),
                      timeout=120)
    cases = re.findall(r"KUNIT_CASE(?:_SLOW)?\((\w+)\)", kunit)
    assert cases and re.findall(r"ok (\w+)", out) == [*cases, "allocation_failure"]
