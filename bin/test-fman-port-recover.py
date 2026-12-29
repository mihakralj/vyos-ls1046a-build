#!/usr/bin/env python3
"""Fault-test the generated fman_pcd_port_recover() (W4-2) on the host."""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests/dut/fman_port_recover.c"
START = "EXPORT_SYMBOL_GPL(fman_pcd_init);\n"
END = "EXPORT_SYMBOL_GPL(fman_pcd_port_recover);\n"


def extract(pcd: str) -> str:
    start = pcd.index(START) + len(START)
    return pcd[start:pcd.index(END, start) + len(END)]


def run(kernel: Path, work: Path) -> int:
    pcd = (kernel / "drivers/net/ethernet/freescale/fman/fman_pcd.c").read_text()
    work.mkdir(parents=True, exist_ok=True)
    (work / "fman_port_recover_body.h").write_text(extract(pcd))
    binary = work / "fman_port_recover"
    build = subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
         "-Wno-unused-function", "-I", str(work), str(HARNESS), "-o", str(binary)],
        capture_output=True, text=True, check=False,
    )
    if build.returncode:
        sys.stderr.write(build.stderr)
        return build.returncode
    return subprocess.run([str(binary)], timeout=30, check=False).returncode


def main() -> None:
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: test-fman-port-recover.py <kernel-source-dir> [work-dir]")
    kernel = Path(sys.argv[1])
    work = Path(sys.argv[2]) if len(sys.argv) == 3 else kernel / ".fman-port-recover-test"
    try:
        rc = run(kernel, work)
    finally:
        if len(sys.argv) == 2:
            shutil.rmtree(work, ignore_errors=True)
    if rc:
        sys.exit(f"FAIL: fman_pcd_port_recover fault harness ({rc})")
    print("### fman_pcd.c: W4-2 port recovery fault harness passed")


if __name__ == "__main__":
    main()
