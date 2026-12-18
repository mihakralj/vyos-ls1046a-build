"""Host model tests for P0-6 (T-M6-A4) pre-allocation fault injection & production guards.

Verifies:
  1. Rollback model for isolated allocation failures before DDR, MURAM, FQ,
     cookie, and SA publication leaves zero leaked objects, zero MURAM delta,
     and zero in_hw publications.
  2. kernel/fdo/oot-modules/fdo/ci-build.sh enforces that debug-only fault
     knobs never appear in production builds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class AllocRollbackModel:
    """Reference rollback model for FDO flow/SA admission (P0-6)."""

    ddr_allocs: int = 0
    muram_bytes: int = 0
    fq_allocs: int = 0
    sa_allocs: int = 0
    cookies: int = 0
    fe_records: int = 0
    in_hw: int = 0
    hw_errors: int = 0
    fail_stage: Optional[str] = None
    history: list[str] = field(default_factory=list)

    def admit_flow(self, *, need_muram: int = 0, need_fq: bool = False, need_sa: bool = False) -> int:
        got_ddr = False
        got_muram = 0
        got_fq = False
        got_sa = False
        got_cookie = False
        try:
            if self.fail_stage == "ddr":
                raise MemoryError("injected DDR alloc failure")
            self.ddr_allocs += 1
            got_ddr = True

            if need_muram:
                if self.fail_stage == "muram":
                    raise MemoryError("injected MURAM alloc failure")
                self.muram_bytes += need_muram
                got_muram = need_muram

            if need_fq:
                if self.fail_stage == "fq":
                    raise MemoryError("injected FQ alloc failure")
                self.fq_allocs += 1
                got_fq = True

            if need_sa:
                if self.fail_stage == "sa":
                    raise MemoryError("injected SA alloc failure")
                self.sa_allocs += 1
                got_sa = True

            if self.fail_stage == "cookie":
                raise MemoryError("injected cookie alloc failure")
            self.cookies += 1
            got_cookie = True

            if self.fail_stage == "fe_install":
                raise RuntimeError("injected FE install refusal")
            self.fe_records += 1
            self.in_hw += 1
            return 0
        except (MemoryError, RuntimeError) as exc:
            self.history.append(str(exc))
            self.hw_errors += 1
            # Reverse-order rollback: never publish in_hw, never leak any resource
            if got_cookie:
                self.cookies -= 1
            if got_sa:
                self.sa_allocs -= 1
            if got_fq:
                self.fq_allocs -= 1
            if got_muram:
                self.muram_bytes -= got_muram
            if got_ddr:
                self.ddr_allocs -= 1
            return -11


def test_isolated_alloc_faults_leave_zero_leaks_and_zero_in_hw():
    for stage in ("ddr", "muram", "fq", "sa", "cookie", "fe_install"):
        m = AllocRollbackModel(fail_stage=stage)
        rc = m.admit_flow(need_muram=256, need_fq=True, need_sa=True)
        assert rc == -11
        assert m.ddr_allocs == 0
        assert m.muram_bytes == 0
        assert m.fq_allocs == 0
        assert m.sa_allocs == 0
        assert m.cookies == 0
        assert m.fe_records == 0
        assert m.in_hw == 0
        assert m.hw_errors == 1

        # Subsequent clean retry succeeds
        m.fail_stage = None
        assert m.admit_flow(need_muram=256, need_fq=True, need_sa=True) == 0
        assert m.in_hw == 1
        assert m.fe_records == 1


def test_ci_build_forbids_debug_fault_knobs_in_production_module():
    ci_build = (REPO_ROOT / "kernel" / "fdo" / "oot-modules" / "fdo" / "ci-build.sh").read_text(encoding="utf-8")
    xfrm_c = (REPO_ROOT / "kernel" / "fdo" / "oot-modules" / "fdo" / "fdo_xfrm.c").read_text(encoding="utf-8")
    for knob in (
        "fault_cookie_nth",
        "fault_fe_add_tcp",
        "fault_fe_delete_tcp",
        "fault_sa_alloc_nth",
        "fault_fq_alloc_nth",
    ):
        assert knob in ci_build
    assert "fdo_fault_sa_alloc_nth" in xfrm_c
    assert "fdo_fault_fq_alloc_nth" in xfrm_c
