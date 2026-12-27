# SPDX-License-Identifier: GPL-2.0-or-later
"""Synthetic, offline VPN inputs for the package and ISO gates."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def write_vpn_rootfs(root, pins):
    status = root / "var/lib/dpkg/status"
    with status.open("a", encoding="utf-8") as stream:
        for name, pin in pins["packages"].items():
            stream.write(f"\nPackage: {name}\nStatus: install ok installed\n"
                         f"Version: {pin['version']}\nArchitecture: {pins['architecture']}\n")
            for rel in pin["files"]:
                file = root / rel
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(rel.encode())
                pin["files"][rel] = hashlib.sha256(rel.encode()).hexdigest()
            if notice := pin.get("notice"):
                file = root / notice["path"]
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"test notice")
                notice["sha256"] = hashlib.sha256(b"test notice").hexdigest()
            for unit in pin["units"]:
                vendor = root / "usr/lib/systemd/system" / unit
                vendor.parent.mkdir(parents=True, exist_ok=True)
                vendor.touch()
                mask = root / "etc/systemd/system" / unit
                mask.parent.mkdir(parents=True, exist_ok=True)
                mask.symlink_to("/dev/null")


def build_vpn_inputs(debs, pins):
    for name, pin in pins["packages"].items():
        arch = pins["architecture"]
        source = debs.parent / f"{name}-source"
        control = source / "DEBIAN/control"
        control.parent.mkdir(parents=True)
        control.write_text(f"Package: {name}\nVersion: {pin['version']}\nArchitecture: {arch}\n"
                           "Maintainer: test <test@local>\nDescription: test\n")
        if layout := pin.get("source"):
            for rel in (*layout["binaries"], *layout["install"]):
                (source / rel).parent.mkdir(parents=True, exist_ok=True)
                (source / rel).write_bytes(rel.encode())
            pin["files"] = {rel: hashlib.sha256(rel.encode()).hexdigest() for rel in pin["files"]}
        dest = debs / f"{name}_{pin['version']}_{arch}.deb"
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(source), str(dest)],
                       check=True, capture_output=True)
        if "source" not in pin:
            pin.update(sha256=hashlib.sha256(dest.read_bytes()).hexdigest(), size=dest.stat().st_size)


def required_gate_with_vpn_fixtures(tmp_path, debs):
    pins = json.loads((ROOT / "data/vpn-packages.json").read_text())
    build_vpn_inputs(debs, pins)
    test_repo = tmp_path / "gate"
    (test_repo / "bin").mkdir(parents=True)
    (test_repo / "data").mkdir()
    for fn in ("ci-check-required-packages.sh", "ci_vpn_packages.py"):
        shutil.copyfile(ROOT / "bin" / fn, test_repo / "bin" / fn)
    (test_repo / "data/vpn-packages.json").write_text(json.dumps(pins))
    return test_repo / "bin/ci-check-required-packages.sh"
