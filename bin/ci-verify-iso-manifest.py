#!/usr/bin/env python3
"""Post-ISO manifest extractor, handler-to-backend auditor, and release gate.

Implements Milestone 1 tasks T-OA-A4, T-OA-B1, T-OA-B2, T-OA-B4, and T-OA-B5:
  1. Extracts installed dpkg status, kernel module list (loadable + builtin),
     and shipped VyOS conf_mode handlers from a built ISO's squashfs (or from
     an unpacked root directory for offline/unit testing).
  2. Statically scans shipped VyOS conf_mode handlers via Python AST for
     check_kmod / verify_kmod / load_kmod module names and verifies every
     required module exists in the ISO (except explicitly documented non-LS1046A
     hardware/architecture exclusions).
  3. Asserts every required LS1046A package and kernel module is installed in
     the ISO before publication.
     Feed packages are compared with candidates from the live-build APT
     indexes and preferences, or an explicit FEED_PACKAGE_PINS input.
  4. Writes deterministic release-evidence files alongside the ISO:
       <prefix>.packages.txt
       <prefix>.dpkg-status
       <prefix>.modules.txt
       <prefix>.release-manifest.json
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_crypto_inventory  # noqa: E402
import ci_vpn_packages  # noqa: E402


# Modules referenced in upstream VyOS conf_mode handlers that belong solely to
# x86/non-LS1046A hardware or optional subsystems intentionally not shipped on
# ARM64 LS1046A board. Any module NOT in this map MUST exist in the ISO.
EXCLUDED_HANDLER_KMODS: Dict[str, str] = {
    "qat_c62x": "Intel QAT PCIe card (x86-only)",
    "qat_dh895xcc": "Intel QAT PCIe card (x86-only)",
    "qat_4xxx": "Intel QAT PCIe card (x86-only)",
    "intel_qat": "Intel QAT PCIe card (x86-only)",
    "mlx5_core": "Mellanox/NVIDIA ConnectX NIC (not on LS1046A)",
    "igb": "Intel PCIe NIC (not on LS1046A)",
    "ixgbe": "Intel PCIe NIC (not on LS1046A)",
    "ixgbevf": "Intel PCIe NIC VF (not on LS1046A)",
    "i40e": "Intel PCIe NIC (not on LS1046A)",
    "ice": "Intel PCIe NIC (not on LS1046A)",
    "iavf": "Intel PCIe NIC VF (not on LS1046A)",
    "r8126": "Realtek PCIe NIC (not on LS1046A)",
    "r8152": "Realtek USB NIC (not on LS1046A)",
    "hv_vmbus": "Hyper-V virtual bus (x86 cloud VM)",
    "vmw_pvscsi": "VMware virtual SCSI (x86 cloud VM)",
    "virtio_net": "VirtIO NIC (VM-only, optional)",
    "mac80211_hwsim": "Wi-Fi simulator (excluded per master plan §1.2)",
    "cfg80211": "Wi-Fi stack (excluded per master plan §1.2)",
}

# Packages that MUST be installed (`Status: install ok installed`) in every
# qualified LS1046A ISO. Prefix match is used for versioned packages (e.g.
# linux-image-, vyos-fdo-modules-).
REQUIRED_INSTALLED_PACKAGES: Tuple[str, ...] = (
    "vyos-1x",
    "vyatta-cfg",
    "libvyatta-cfg1",
    "accel-ppp-ng",
    "jool",
    "nat-rtsp",
    "vyos-ipt-netflow",
    "vpp",
    "iproute2",
    "nftables",
    "libnftnl11",
    "ethtool",
    "libbpf1",
    "libxdp1",
    "strongswan",
    "strongswan-swanctl",
    "charon-systemd",
    "libstrongswan",
    "python3-vici",
    "openssh-client",
    "openssh-server",
    "openssh-sftp-server",
    "wireguard-tools",
    "frr",
    "suricata",
    "vyos-http-api-tools",
    # No longer essential in Debian 13: boot fsck, install image, hwclock, login records.
    "e2fsprogs",
    "util-linux-extra",
    "wtmpdb",
    "libpam-wtmpdb",
    "lastlog2",
    "libpam-lastlog2",
    # `system option fips`; part of the openssl package in VyOS's Bookworm build
    "openssl-provider-fips",
    "squid",
    "squid-common",
    "haproxy",
)

# Reject apt fallback from the locally built packages without pinning releases.
REQUIRED_STAGED_PACKAGES: Tuple[str, ...] = (
    "vyatta-cfg",
    "libvyatta-cfg1",
    "strongswan",
    "strongswan-swanctl",
    "charon-systemd",
    "libstrongswan",
    "python3-vici",
    "openssh-client",
    "openssh-server",
    "openssh-sftp-server",
    "wireguard-tools",
    "vyos-http-api-tools",
    "squid",
    "squid-common",
    "haproxy",
)
VPP_SOURCE_PACKAGES: Tuple[str, ...] = ("vpp", "libvppinfra", "vpp-plugin-core")

# The local HTTP API rebuild includes the MCP SDK; stock packages do not.
REQUIRED_PACKAGE_VERSION_MARKERS: Dict[str, str] = {"vyos-http-api-tools": "+mcp"}


def staged_package_versions(packages_dir: Path) -> Dict[str, str]:
    versions = {}
    packages = REQUIRED_STAGED_PACKAGES
    if os.environ.get("BUILD_VPP_2610") == "1":
        packages += VPP_SOURCE_PACKAGES
    for package in packages:
        candidates = sorted(packages_dir.glob(f"{package}_*.deb"))
        if len(candidates) != 1:
            raise ValueError(f"{packages_dir}: expected one .deb for {package}, found {len(candidates)}")
        name, _, version = subprocess.check_output(
            ["dpkg-deb", "--show", "--showformat=${Package}\t${Version}", str(candidates[0])],
            text=True,
        ).partition("\t")
        if name != package or not version:
            raise ValueError(f"{candidates[0]} does not declare package {package} and a version")
        versions[package] = version
    return versions

REQUIRED_INSTALLED_PREFIXES: Tuple[str, ...] = (
    "linux-image-",
    "vyos-fdo-modules-",
)

# Normalized kernel module names that MUST exist in /lib/modules/<kver>/
# (loadable or builtin) in every qualified LS1046A ISO.
REQUIRED_KMODS: Tuple[str, ...] = (
    "fdo",
    "jool",
    "jool_common",
    "jool_siit",
    "nf_conntrack_rtsp",
    "nf_nat_rtsp",
    "ipt_netflow",
    "ipoe",
    "vlan_mon",
)

# Relative paths (no leading slash) that MUST exist in the ISO rootfs.
REQUIRED_ROOTFS_FILES: Tuple[str, ...] = (
    "usr/local/bin/fdo-ipfix-exporter",
    "usr/local/bin/fdo-check",
    "usr/local/bin/vyos-offload-fdo",
    "usr/share/ynl/specs/fdo.yaml",
    "etc/modules-load.d/fdo.conf",
    "usr/bin/jool",
    "usr/bin/jool_siit",
    "usr/bin/joold",
)

KMOD_CALL_NAMES = {"check_kmod", "verify_kmod", "load_kmod"}


def norm_kmod(name: str) -> str:
    """Normalize a Linux kernel module name (strip path/ext, '-' -> '_', lowercase)."""
    base = Path(name).name
    for suffix in (".ko.xz", ".ko.zst", ".ko.gz", ".ko"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base.replace("-", "_").lower()


def parse_dpkg_status(text: str) -> Dict[str, str]:
    """Parse /var/lib/dpkg/status and return {package: version} for installed pkgs."""
    installed: Dict[str, str] = {}
    for stanza in re.split(r"\n\s*\n", text.strip()):
        pkg = None
        ver = None
        status = None
        for line in stanza.splitlines():
            if line.startswith("Package:"):
                pkg = line.split(":", 1)[1].strip()
            elif line.startswith("Version:"):
                ver = line.split(":", 1)[1].strip()
            elif line.startswith("Status:"):
                status = line.split(":", 1)[1].strip()
        if pkg and ver and status and "installed" in status.split():
            installed[pkg] = ver
    return installed


def _extract_string_literals(node: ast.AST) -> List[str]:
    """Extract string literals from a Constant, List, Tuple, Set, or Dict values."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        out: List[str] = []
        for elt in node.elts:
            out.extend(_extract_string_literals(elt))
        return out
    return []


def scan_handler_kmods(source: str, filename: str = "<handler>") -> Set[str]:
    """Statically scan a Python VyOS conf_mode handler for required kmod names."""
    found: Set[str] = set()
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        return found

    # Track simple module-level constant lists/dicts of strings so patterns like
    # `KMODS = ['jool']; check_kmod(KMODS)` are resolved too.
    const_lists: Dict[str, List[str]] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            tgt = stmt.targets[0]
            if isinstance(tgt, ast.Name):
                vals = _extract_string_literals(stmt.value)
                if vals:
                    const_lists[tgt.id] = vals

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = None
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            func_name = node.func.attr
        if func_name not in KMOD_CALL_NAMES:
            continue
        if not node.args:
            continue
        arg0 = node.args[0]
        if isinstance(arg0, ast.Name) and arg0.id in const_lists:
            for item in const_lists[arg0.id]:
                found.add(norm_kmod(item))
        else:
            for item in _extract_string_literals(arg0):
                found.add(norm_kmod(item))
    return found


def scan_handlers_dir(handlers_dir: Path) -> Dict[str, List[str]]:
    """Scan all *.py handlers in a directory and return {kmod: [handler_names]}."""
    kmod_to_handlers: Dict[str, List[str]] = {}
    if not handlers_dir.is_dir():
        return kmod_to_handlers
    for py_file in sorted(handlers_dir.glob("*.py")):
        try:
            src = py_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for kmod in sorted(scan_handler_kmods(src, str(py_file))):
            kmod_to_handlers.setdefault(kmod, []).append(py_file.name)
    return kmod_to_handlers


def collect_modules_from_listing(
    file_paths: Iterable[str],
    modules_builtin_text: str = "",
) -> Tuple[Optional[str], Set[str], List[str]]:
    """Collect normalized module names and sorted raw paths from a rootfs listing."""
    kver: Optional[str] = None
    modules: Set[str] = set()
    raw_paths: List[str] = []

    mod_re = re.compile(r"^(?:usr/)?lib/modules/([^/]+)/(.+\.ko(?:\.(?:xz|zst|gz))?)$")
    for raw in file_paths:
        rel = raw.lstrip("./").lstrip("/")
        m = mod_re.match(rel)
        if m:
            if kver is None:
                kver = m.group(1)
            raw_paths.append(rel)
            modules.add(norm_kmod(rel))

    for line in modules_builtin_text.splitlines():
        line = line.strip()
        if not line:
            continue
        modules.add(norm_kmod(line))

    raw_paths.sort()
    return kver, modules, raw_paths


def verify_rootfs_state(
    installed_pkgs: Dict[str, str],
    available_kmods: Set[str],
    rootfs_files: Set[str],
    handler_kmods: Dict[str, List[str]],
    staged_versions: Dict[str, str],
    required_pkgs: Sequence[str] = REQUIRED_INSTALLED_PACKAGES,
    required_prefixes: Sequence[str] = REQUIRED_INSTALLED_PREFIXES,
    required_kmods: Sequence[str] = REQUIRED_KMODS,
    required_files: Sequence[str] = REQUIRED_ROOTFS_FILES,
) -> Tuple[List[str], Dict[str, object]]:
    """Validate packages, required kmods, required files, and handler backends.

    Returns `(errors, report)`. `errors` is empty on PASS.
    """
    errors: List[str] = []
    norm_files = {p.lstrip("./").lstrip("/") for p in rootfs_files}

    # 1. Required installed packages and versions of locally staged builds
    for pkg in required_pkgs:
        if pkg not in installed_pkgs:
            errors.append(f"MISSING required installed package: {pkg}")

    for pkg, expected_version in staged_versions.items():
        ver = installed_pkgs.get(pkg)
        if ver is not None and ver != expected_version:
            errors.append(
                f"VERSION MISMATCH for staged package '{pkg}': installed '{ver}', "
                f"expected '{expected_version}'"
            )

    for pkg, marker in REQUIRED_PACKAGE_VERSION_MARKERS.items():
        ver = installed_pkgs.get(pkg)
        if ver is not None and marker not in ver:
            errors.append(
                f"STOCK package '{pkg}' installed '{ver}', expected the local "
                f"'{marker}' rebuild"
            )

    for prefix in required_prefixes:
        matches = [p for p in installed_pkgs if p.startswith(prefix) and not p.endswith("-dbg")]
        if not matches:
            errors.append(f"MISSING required installed package matching prefix: {prefix}*")

    # 2. Required kernel modules
    for kmod in required_kmods:
        nk = norm_kmod(kmod)
        if nk not in available_kmods:
            errors.append(f"MISSING required kernel module: {kmod}")

    # 3. Required rootfs files/binaries
    for rel in required_files:
        norm_rel = rel.lstrip("./").lstrip("/")
        if norm_rel not in norm_files:
            errors.append(f"MISSING required rootfs binary/file: /{norm_rel}")

    # 3b. Negative rootfs assertions (no stale legacy ask-modules / ask.ko / ask.conf)
    legacy_pkgs = sorted(p for p in installed_pkgs if p.startswith("ask-modules-"))
    if legacy_pkgs:
        errors.append(
            f"FORBIDDEN legacy package(s) installed: {', '.join(legacy_pkgs)}"
        )
    for kmod_name in ("ask", "ask_kunit"):
        if kmod_name in available_kmods:
            errors.append(f"FORBIDDEN legacy kernel module present: {kmod_name}")
    legacy_ko_re = re.compile(
        r"^(?:usr/)?lib/modules/[^/]+/extra/ask[^/]*\.ko(?:\.(?:xz|zst|gz))?$"
    )
    for rel_path in sorted(norm_files):
        if legacy_ko_re.match(rel_path):
            errors.append(f"FORBIDDEN legacy module file in rootfs: /{rel_path}")
    if "etc/modules-load.d/ask.conf" in norm_files:
        errors.append("FORBIDDEN legacy autoload config in rootfs: /etc/modules-load.d/ask.conf")
    if "usr/share/ynl/specs/ask.yaml" in norm_files:
        errors.append("FORBIDDEN legacy YNL spec in rootfs: /usr/share/ynl/specs/ask.yaml")

    # 4. T-OA-A4 static handler-to-backend audit
    excluded_hits: Dict[str, Dict[str, object]] = {}
    missing_handler_kmods: Dict[str, List[str]] = {}
    verified_handler_kmods: List[str] = []

    for kmod, handlers in sorted(handler_kmods.items()):
        if kmod in available_kmods:
            verified_handler_kmods.append(kmod)
        elif kmod in EXCLUDED_HANDLER_KMODS:
            excluded_hits[kmod] = {
                "handlers": handlers,
                "reason": EXCLUDED_HANDLER_KMODS[kmod],
            }
        else:
            missing_handler_kmods[kmod] = handlers
            errors.append(
                f"HANDLER BACKEND MISSING: kmod '{kmod}' required by "
                f"{', '.join(handlers)} is absent from the ISO"
            )

    report: Dict[str, object] = {
        "installed_package_count": len(installed_pkgs),
        "available_kmod_count": len(available_kmods),
        "handler_kmods_verified": verified_handler_kmods,
        "handler_kmods_excluded": excluded_hits,
        "handler_kmods_missing": missing_handler_kmods,
        "error_count": len(errors),
        "errors": errors,
    }
    return errors, report


REQUIRED_FEED_PACKAGES = frozenset({
    "vpp", "frr", "iproute2", "nftables", "libnftnl11",
    "conntrack", "ethtool", "libbpf1", "libxdp1",
})


def required_feed_packages() -> Set[str]:
    packages = set(REQUIRED_FEED_PACKAGES)
    if os.environ.get("BUILD_VPP_2610") == "1":
        packages.remove("vpp")
    return packages


def resolve_feed_candidates(workspace: Path) -> Dict[str, str]:
    """Resolve feed candidates from the live-build APT indexes and preferences."""
    root = workspace / "vyos-build" / "build" / "chroot"
    if not root.is_dir():
        raise ValueError(f"{root} is missing; cannot resolve feed candidates")
    required = required_feed_packages()
    result = subprocess.run(
        ["apt-cache", "-o", f"Dir={root}", "-o", "Dir::State::status=/dev/null",
         "-o", "APT::Architecture=arm64", "policy", *sorted(required)],
        check=True, capture_output=True, text=True, timeout=30,
        env={**os.environ, "LC_ALL": "C"},
    )
    pins: Dict[str, str] = {}
    seen: Set[str] = set()
    package = None
    for line in result.stdout.splitlines():
        heading = re.fullmatch(r"([a-z0-9][a-z0-9+.-]*):", line)
        if heading:
            package = heading.group(1)
            if package in seen:
                raise ValueError(f"duplicate APT package entry: {package}")
            seen.add(package)
            continue
        candidate = re.fullmatch(r"\s+Candidate:\s+(\S+)", line)
        if candidate and package in required:
            version = candidate.group(1)
            if package in pins or not re.fullmatch(r"[A-Za-z0-9.+:~_-]+", version):
                raise ValueError(f"invalid or duplicate APT candidate for {package}: {version}")
            pins[package] = version
    missing = required - pins.keys()
    if missing:
        raise ValueError(f"missing APT feed candidates: {', '.join(sorted(missing))}")
    return pins


def read_feed_pins(workspace: Path) -> Dict[str, str]:
    """Read explicit feed versions or resolve them from the build's APT indexes."""
    value = os.environ.get("FEED_PACKAGE_PINS")
    if value is None:
        return resolve_feed_candidates(workspace)

    pins: Dict[str, str] = {}
    for item in value.split():
        name, sep, version = item.partition("=")
        if (not sep or not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name)
                or not re.fullmatch(r"[A-Za-z0-9.+:~_-]+", version) or name in pins):
            raise ValueError(f"invalid or duplicate feed package version: {item!r}")
        pins[name] = version
    missing = required_feed_packages() - pins.keys()
    if missing:
        raise ValueError(f"missing feed package versions: {', '.join(sorted(missing))}")
    return pins


def check_feed_pins(
    installed_pkgs: Dict[str, str], pins: Dict[str, str], staged_versions: Dict[str, str]
) -> List[str]:
    """TX-1 / T-FR-C1: feed packages must match the resolved build inputs."""
    return [
        f"FEED package '{pkg}' is '{installed_pkgs.get(pkg)}', expected '{want}'"
        for pkg, want in pins.items()
        if pkg not in staged_versions and installed_pkgs.get(pkg) != want
    ]


def _read_debian_snapshot(workspace: Path) -> str:
    return os.environ.get("DEBIAN_SNAPSHOT", "")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_cmd(repo: Path, *args: str) -> str:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else ""
    except OSError:
        return ""


def _vyos1x_revision(workspace: Path) -> Dict[str, object]:
    v1x_repo = workspace / "vyos-build/scripts/package-build/vyos-1x/vyos-1x"
    # Cache hits can reuse the package without checking out its source.
    pin = os.environ.get("VYOS1X_COMMIT", "")
    if pin and not re.fullmatch(r"[0-9a-f]{40}", pin):
        sys.exit("::error::VYOS1X_COMMIT must be a full lowercase Git commit ID")
    if not pin and (v1x_repo / ".git").exists():
        pin = _git_cmd(v1x_repo, "rev-parse", "HEAD")
    info: Dict[str, object] = {"resolved_commit": pin}
    iso_date = ""
    if pin and (v1x_repo / ".git").exists():
        iso_date = _git_cmd(v1x_repo, "show", "-s", "--format=%cI", "--end-of-options", pin, "--")
    if iso_date:
        info["commit_date"] = iso_date
        try:
            commit_dt = dt.datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
            if commit_dt.tzinfo is None:
                commit_dt = commit_dt.replace(tzinfo=dt.timezone.utc)
            age_days = (dt.datetime.now(dt.timezone.utc) - commit_dt).days
            info["base_age_days"] = max(age_days, 0)
        except ValueError:
            pass
    return info


def extract_from_iso(
    iso_path: Path, work_dir: Path, vpn_pins: ci_vpn_packages.Pins
) -> Tuple[str, Set[str], str, Path, Path]:
    """Extract squashfs dpkg/status, file listing, modules.builtin, and handlers."""
    sqfs = work_dir / "filesystem.squashfs"
    subprocess.run(
        [
            "xorriso",
            "-osirrox",
            "on",
            "-indev",
            str(iso_path.absolute()),
            "-extract",
            "/live/filesystem.squashfs",
            str(sqfs),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    if not sqfs.is_file():
        raise RuntimeError("Failed to extract /live/filesystem.squashfs from ISO")

    # Full path listing inside squashfs
    lc = subprocess.run(
        ["unsquashfs", "-lc", str(sqfs)],
        check=True,
        capture_output=True,
        text=True,
    )
    rootfs_files = {
        line.strip().removeprefix("squashfs-root/").lstrip("/")
        for line in lc.stdout.splitlines()
        if line.strip() and line.strip() != "squashfs-root"
    }

    # Extract only the files needed for manifest checks.
    extract_dir = work_dir / "extracted"
    targets = ["var/lib/dpkg/status", "usr/libexec/vyos/conf_mode"]
    builtin_targets: List[str] = []
    for rel in rootfs_files:
        if re.match(r"^(?:usr/)?lib/modules/[^/]+/modules\.builtin$", rel):
            builtin_targets.append(rel)
            targets.append(rel)
    for extra_rel in ci_crypto_inventory.EXTRA_ISO_EXTRACT_PATHS:
        if extra_rel in rootfs_files:
            targets.append(extra_rel)
    targets.extend(sorted(ci_vpn_packages.iso_targets(vpn_pins) & rootfs_files))

    subprocess.run(
        ["unsquashfs", "-f", "-d", str(extract_dir), str(sqfs), *targets],
        check=True,
        capture_output=True,
        text=True,
    )
    dpkg_text = (extract_dir / "var/lib/dpkg/status").read_text(
        encoding="utf-8", errors="replace"
    )
    builtin_text = ""
    for rel in builtin_targets:
        p = extract_dir / rel
        if p.is_file():
            builtin_text += p.read_text(encoding="utf-8", errors="replace") + "\n"
    handlers_dir = extract_dir / "usr/libexec/vyos/conf_mode"
    return dpkg_text, rootfs_files, builtin_text, handlers_dir, extract_dir


def extract_from_rootfs_dir(rootfs_dir: Path) -> Tuple[str, Set[str], str, Path]:
    """Read dpkg/status, file listing, modules.builtin, and handlers from a dir."""
    dpkg_text = (rootfs_dir / "var/lib/dpkg/status").read_text(
        encoding="utf-8", errors="replace"
    )
    rootfs_files: Set[str] = set()
    builtin_text = ""
    for root, _dirs, files in os.walk(rootfs_dir):
        root_p = Path(root)
        for name in files:
            rel = str((root_p / name).relative_to(rootfs_dir))
            rootfs_files.add(rel)
            if re.match(r"^(?:usr/)?lib/modules/[^/]+/modules\.builtin$", rel):
                builtin_text += (root_p / name).read_text(
                    encoding="utf-8", errors="replace"
                ) + "\n"
    handlers_dir = rootfs_dir / "usr/libexec/vyos/conf_mode"
    return dpkg_text, rootfs_files, builtin_text, handlers_dir, rootfs_dir


def load_board_env(workspace: Path, board_id: str) -> Dict[str, str]:
    """Load key=value pairs from boards/<board_id>/board.env if present (T-FR-P1)."""
    env_path = workspace / "boards" / board_id / "board.env"
    if not env_path.is_file():
        return {}
    out: Dict[str, str] = {}
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        out[key] = val
    return out


def _board_list(board_env: Dict[str, str], key: str, default: Sequence[str]) -> Tuple[str, ...]:
    if key not in board_env:
        return tuple(default)
    return tuple(tok for tok in board_env[key].split() if tok)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--iso", type=Path, help="Path to built hybrid ISO")
    src.add_argument("--rootfs-dir", type=Path, help="Path to unpacked rootfs (for tests)")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for manifest files")
    parser.add_argument("--prefix", type=str, required=True, help="Output filename prefix (e.g. image_name)")
    parser.add_argument("--workspace", type=Path, default=Path("."), help="Repo root for provenance metadata")
    parser.add_argument("--build-version", type=str, default=os.environ.get("BUILD_VERSION", ""))
    parser.add_argument(
        "--kunit", choices=("true", "false"), default=os.environ.get("KUNIT", "false").lower()
    )
    parser.add_argument(
        "--kasan", choices=("true", "false"), default=os.environ.get("KASAN", "false").lower()
    )
    parser.add_argument("--board", type=str, default=os.environ.get("BOARD_ID", "ls1046a"),
                        help="Board layer identifier under boards/<id>/board.env (default: ls1046a)")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.prefix):
        parser.error("--prefix must be a filename prefix, not a path")

    board_env = load_board_env(args.workspace, args.board)
    req_prefixes = _board_list(board_env, "REQUIRED_INSTALLED_PREFIXES", REQUIRED_INSTALLED_PREFIXES)
    req_kmods = _board_list(board_env, "REQUIRED_KMODS", REQUIRED_KMODS)
    req_files = _board_list(board_env, "REQUIRED_ROOTFS_FILES", REQUIRED_ROOTFS_FILES)
    offload_backend = board_env.get("OFFLOAD_BACKEND", "fdo-dpaa1")
    req_pkgs = REQUIRED_INSTALLED_PACKAGES
    if os.environ.get("BUILD_VPP_2610") == "1":
        req_pkgs += tuple(pkg for pkg in VPP_SOURCE_PACKAGES if pkg not in req_pkgs)

    try:
        staged_versions = staged_package_versions(args.workspace / "vyos-build" / "packages")
    except (ValueError, OSError, subprocess.CalledProcessError) as err:
        parser.exit(1, f"::error::Cannot read locally staged package versions: {err}\n")
    try:
        feed_pins = read_feed_pins(args.workspace)
    except (ValueError, OSError, subprocess.SubprocessError) as err:
        parser.exit(1, f"::error::Cannot read feed package versions: {err}\n")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="iso-verify."))
    try:
        vpn_pins = ci_vpn_packages.load_pins()
        if args.iso:
            dpkg_text, rootfs_files, builtin_text, handlers_dir, inspect_root = extract_from_iso(
                args.iso, work_dir, vpn_pins
            )
        else:
            dpkg_text, rootfs_files, builtin_text, handlers_dir, inspect_root = extract_from_rootfs_dir(args.rootfs_dir)

        installed_pkgs = parse_dpkg_status(dpkg_text)
        kver, available_kmods, raw_mod_paths = collect_modules_from_listing(
            rootfs_files, builtin_text
        )
        handler_kmods = scan_handlers_dir(handlers_dir)
        errors, audit_report = verify_rootfs_state(
            installed_pkgs,
            available_kmods,
            rootfs_files,
            handler_kmods,
            staged_versions,
            required_pkgs=req_pkgs,
            required_prefixes=req_prefixes,
            required_kmods=req_kmods,
            required_files=req_files,
        )
        errors += check_feed_pins(installed_pkgs, feed_pins, staged_versions)
        crypto_inventory, crypto_errors = ci_crypto_inventory.build_crypto_inventory(
            installed_pkgs, rootfs_files, inspect_root, is_rolling=False
        )
        errors += crypto_errors
        vpn_inventory, vpn_errors = ci_vpn_packages.verify_installed(
            dpkg_text, rootfs_files, inspect_root, vpn_pins
        )
        errors += vpn_errors
        audit_report["error_count"] = len(errors)
        audit_report["feed_package_candidates"] = feed_pins
        # Write artifacts alongside the ISO (even on failure, for forensics)
        (args.out_dir / f"{args.prefix}.dpkg-status").write_text(dpkg_text, encoding="utf-8")
        (args.out_dir / f"{args.prefix}.packages.txt").write_text(
            "\n".join(f"{k}={v}" for k, v in sorted(installed_pkgs.items())) + "\n",
            encoding="utf-8",
        )
        (args.out_dir / f"{args.prefix}.modules.txt").write_text(
            "\n".join(raw_mod_paths) + "\n",
            encoding="utf-8",
        )

        key_pkgs = {
            k: installed_pkgs.get(k)
            for k in (
                "vyos-1x",
                "tailscale",
                "headscale",
                "vpp",
                "strongswan",
                "frr",
                "suricata",
                "accel-ppp-ng",
                "jool",
                "nat-rtsp",
                "vyos-ipt-netflow",
                # T-FR-C1: every Frontier userland layer is recorded per image
                "openssh-server",
                "wireguard-tools",
                "vyos-http-api-tools",
                "nftables",
                "libnftnl11",
                "conntrack",
                "iproute2",
                "libbpf1",
                "libxdp1",
            )
        }
        for pfx in req_prefixes:
            for p, v in sorted(installed_pkgs.items()):
                if p.startswith(pfx) and not p.endswith("-dbg"):
                    key_pkgs[p] = v

        vyos_build_repo = args.workspace / "vyos-build"
        package_source_commits = {
            package: os.environ[var]
            for package, var in (
                ("strongswan", "STRONGSWAN_COMMIT"),
                ("openssh", "OPENSSH_COMMIT"),
                ("wireguard-tools", "WIREGUARD_TOOLS_COMMIT"),
            )
            if var in os.environ
        }
        if os.environ.get("BUILD_VPP_2610") == "1":
            vpp_commit = os.environ.get("VPP_COMMIT", "")
            if not re.fullmatch(r"[0-9a-f]{40}", vpp_commit):
                parser.exit(1, "::error::VPP_COMMIT must be a full commit SHA\n")
            package_source_commits["vpp"] = vpp_commit
        manifest: Dict[str, object] = {
            "schema_version": 1,
            "board_id": args.board,
            "offload_backend": offload_backend,
            "generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "build_version": args.build_version,
            "source_branch": os.environ.get("GITHUB_REF_NAME", ""),
            "build_profile": {
                "kunit": args.kunit == "true",
                "kasan": args.kasan == "true",
            },
            "iso": {
                "filename": args.iso.name if args.iso else None,
                "size_bytes": args.iso.stat().st_size if args.iso and args.iso.is_file() else None,
                "sha256": _sha256_file(args.iso) if args.iso and args.iso.is_file() else None,
            },
            "kernel_release": kver,
            "revisions": {
                "repo_commit": _git_cmd(args.workspace, "rev-parse", "HEAD"),
                "repo_branch": _git_cmd(args.workspace, "rev-parse", "--abbrev-ref", "HEAD"),
                "vyos_build_commit": _git_cmd(vyos_build_repo, "rev-parse", "HEAD"),
                "vyos_1x": _vyos1x_revision(args.workspace),
                "debian_snapshot": _read_debian_snapshot(args.workspace) or None,
                "package_source_commits": package_source_commits,
            },
            "key_packages": key_pkgs,
            "installed_packages": installed_pkgs,
            "crypto_inventory": crypto_inventory,
            "vpn_packages": vpn_inventory,
            "audit": audit_report,
        }
        manifest_path = args.out_dir / f"{args.prefix}.release-manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        print(
            f"### ISO manifest: {len(installed_pkgs)} packages, "
            f"{len(raw_mod_paths)} loadable modules, "
            f"{len(handler_kmods)} handler kmod refs (kver={kver})"
        )
        if errors:
            for err in errors:
                print(f"::error::{err}", file=sys.stderr)
            print(
                f"::error::FATAL: Post-ISO manifest/handler assertion FAILED ({len(errors)} error(s))",
                file=sys.stderr,
            )
            return 1
        print(f"### T-OA-A4 / T-OA-B2 post-ISO manifest assertion PASSED -> {manifest_path.name}")
        return 0
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
