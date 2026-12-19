#!/usr/bin/env python3
"""T-FR-PQ8: Post-quantum crypto inventory and default-hybrid enforcement.

Inspects an unpacked VyOS rootfs (or extracted subset from a built ISO) and:
  1. Records installed versions of OpenSSH, OpenSSL, strongSwan (and its `ml`
     plugin), and wireguard-tools.
  2. Lists default/configured algorithms for SSH, IPsec, TLS, and WireGuard.
  3. Fails if a post-quantum hybrid is removed from a shipped default.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

PQ_SSH_KEX_MARKERS: Tuple[str, ...] = (
    "mlkem768x25519-sha256",
    "mlkem768nistp256-sha256",
    "mlkem1024nistp384-sha384",
    "sntrup761x25519-sha512",
    "sntrup761x25519-sha512@openssh.com",
)

PQ_TLS_GROUP_MARKERS: Tuple[str, ...] = (
    "x25519mlkem768",
    "secp256r1mlkem768",
    "secp384r1mlkem1024",
    "mlkem",
)

STRONGSWAN_ML_PLUGIN_REL = "usr/lib/ipsec/plugins/libstrongswan-ml.so"
STRONGSWAN_ML_CONF_REL = "etc/strongswan.d/charon/ml.conf"
SSHD_CONFIG_REL = "etc/ssh/sshd_config"
OPENSSL_CNF_REL = "etc/ssl/openssl.cnf"
VYOS_SSH_HANDLER_REL = "usr/libexec/vyos/conf_mode/service_ssh.py"
VYOS_WG_HANDLER_REL = "usr/libexec/vyos/conf_mode/interfaces_wireguard.py"
VYOS_TEMPLATE_REL = "usr/lib/python3/dist-packages/vyos/template.py"

EXTRA_ISO_EXTRACT_PATHS: Tuple[str, ...] = (
    STRONGSWAN_ML_CONF_REL,
    SSHD_CONFIG_REL,
    OPENSSL_CNF_REL,
    VYOS_TEMPLATE_REL,
)


def _parse_version_tuple(ver: Optional[str]) -> Optional[Tuple[int, ...]]:
    """Extract leading numeric upstream version tuple, stripping Debian epoch."""
    if not ver:
        return None
    s = ver.split(":", 1)[-1]
    m = re.match(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", s)
    if not m:
        return None
    return tuple(int(g) for g in m.groups() if g is not None)


def _read_optional(rootfs_dir: Optional[Path], rel: str) -> Optional[str]:
    if rootfs_dir is None:
        return None
    p = rootfs_dir / rel
    if not p.is_file():
        return None
    return p.read_text(encoding="utf-8", errors="replace")


def _parse_sshd_kex(sshd_cfg: Optional[str]) -> Optional[List[str]]:
    if not sshd_cfg:
        return None
    for raw in sshd_cfg.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"(?i)^KexAlgorithms[ \t]+(\S.*)$", line)
        if m:
            val = m.group(1).strip()
            return [a.strip() for a in val.split(",") if a.strip()]
    return None


def _parse_openssl_groups(openssl_cnf: Optional[str]) -> Optional[List[str]]:
    if not openssl_cnf:
        return None
    for raw in openssl_cnf.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"(?i)^Groups[ \t]*=[ \t]*(\S.*)$", line)
        if m:
            val = m.group(1).strip()
            return [g.strip() for g in val.split(":") if g.strip()]
    return None


def _ml_conf_disabled(ml_conf: Optional[str]) -> bool:
    if not ml_conf:
        return False
    for raw in ml_conf.splitlines():
        line = raw.split("#", 1)[0].strip()
        if re.match(r"(?i)^load\s*=\s*(no|false|0)\b", line):
            return True
    return False


def build_crypto_inventory(
    installed_pkgs: Dict[str, str],
    rootfs_files: Set[str],
    rootfs_dir: Optional[Path],
    *,
    is_rolling: bool = False,
) -> Tuple[Dict[str, object], List[str]]:
    """Build PQ8 crypto inventory dict and return (inventory, errors)."""
    errors: List[str] = []

    openssh_ver = installed_pkgs.get("openssh-server")
    openssl_ver = installed_pkgs.get("openssl")
    libssl_ver = installed_pkgs.get("libssl3t64") or installed_pkgs.get("libssl3")
    strongswan_ver = installed_pkgs.get("strongswan")
    libstrongswan_ver = installed_pkgs.get("libstrongswan")
    wg_tools_ver = installed_pkgs.get("wireguard-tools")

    # --- SSH ---
    ssh_vt = _parse_version_tuple(openssh_ver)
    if ssh_vt and ssh_vt >= (9, 9):
        ssh_default_kex = "mlkem768x25519-sha256"
    elif ssh_vt and ssh_vt >= (9, 0):
        ssh_default_kex = "sntrup761x25519-sha512@openssh.com"
    else:
        ssh_default_kex = None

    sshd_cfg = _read_optional(rootfs_dir, SSHD_CONFIG_REL)
    configured_kex = _parse_sshd_kex(sshd_cfg)
    if configured_kex is not None:
        ssh_pq_present = any(
            any(marker in algo.lower() for marker in PQ_SSH_KEX_MARKERS)
            for algo in configured_kex
        )
        if not ssh_pq_present:
            errors.append(
                f"PQ8: {SSHD_CONFIG_REL} overrides KexAlgorithms without any "
                f"post-quantum hybrid ({','.join(configured_kex)})"
            )
    else:
        ssh_pq_present = ssh_default_kex is not None

    if not is_rolling and (not ssh_vt or ssh_vt < (9, 9)):
        errors.append(
            f"PQ8: openssh-server version '{openssh_ver}' is below 9.9 "
            "(default mlkem768x25519-sha256 hybrid KEX missing)"
        )

    ssh_handler_src = _read_optional(rootfs_dir, VYOS_SSH_HANDLER_REL)
    vyos_pq_kex_handler = (
        "mlkem768x25519-sha256" in ssh_handler_src if ssh_handler_src is not None else None
    )
    if not is_rolling and vyos_pq_kex_handler is False:
        errors.append(
            f"PQ8: {VYOS_SSH_HANDLER_REL} does not include mlkem768x25519-sha256 "
            "(vyos-1x patch 066 missing)"
        )

    # --- IPsec (strongSwan) ---
    ml_plugin_present = STRONGSWAN_ML_PLUGIN_REL in rootfs_files
    ml_conf_src = _read_optional(rootfs_dir, STRONGSWAN_ML_CONF_REL)
    ml_plugin_enabled = ml_plugin_present and not _ml_conf_disabled(ml_conf_src)
    if not is_rolling:
        if not ml_plugin_present:
            errors.append(
                f"PQ8: strongSwan ML-KEM plugin missing ({STRONGSWAN_ML_PLUGIN_REL})"
            )
        elif not ml_plugin_enabled:
            errors.append(
                f"PQ8: strongSwan ML-KEM plugin disabled in {STRONGSWAN_ML_CONF_REL}"
            )

    template_src = _read_optional(rootfs_dir, VYOS_TEMPLATE_REL)
    vyos_hybrid_ke_template = (
        "ke1_" in template_src if template_src is not None else None
    )
    if not is_rolling and vyos_hybrid_ke_template is False:
        errors.append(
            f"PQ8: {VYOS_TEMPLATE_REL} does not render RFC 9370 ke1_ ML-KEM "
            "proposals (vyos-1x patch 067 missing)"
        )

    # --- TLS (OpenSSL) ---
    ssl_vt = _parse_version_tuple(openssl_ver or libssl_ver)
    tls_default_hybrid = "X25519MLKEM768" if (ssl_vt and ssl_vt >= (3, 5)) else None
    openssl_cnf = _read_optional(rootfs_dir, OPENSSL_CNF_REL)
    configured_groups = _parse_openssl_groups(openssl_cnf)
    if configured_groups is not None:
        tls_pq_present = any(
            any(marker in grp.lower() for marker in PQ_TLS_GROUP_MARKERS)
            for grp in configured_groups
        )
        if not tls_pq_present:
            errors.append(
                f"PQ8: {OPENSSL_CNF_REL} overrides Groups without a post-quantum "
                f"hybrid ({':'.join(configured_groups)})"
            )
    else:
        tls_pq_present = tls_default_hybrid is not None

    if not is_rolling and (not ssl_vt or ssl_vt < (3, 5)):
        errors.append(
            f"PQ8: OpenSSL version '{openssl_ver or libssl_ver}' is below 3.5 "
            "(default TLS 1.3 X25519MLKEM768 hybrid missing)"
        )

    # --- WireGuard ---
    wg_handler_src = _read_optional(rootfs_dir, VYOS_WG_HANDLER_REL)
    wg_psk_policy_present = (
        "verify_wireguard_preshared_keys" in wg_handler_src
        if wg_handler_src is not None
        else None
    )
    if wg_psk_policy_present is False:
        errors.append(
            f"PQ8: {VYOS_WG_HANDLER_REL} is missing verify_wireguard_preshared_keys "
            "(vyos-1x patch 082 missing)"
        )

    inventory: Dict[str, object] = {
        "channel_mode": "rolling" if is_rolling else "trixie",
        "packages": {
            "openssh-server": openssh_ver,
            "openssl": openssl_ver,
            "libssl": libssl_ver,
            "strongswan": strongswan_ver,
            "libstrongswan": libstrongswan_ver,
            "wireguard-tools": wg_tools_ver,
        },
        "ssh": {
            "openssh_version": openssh_ver,
            "default_kex_hybrid": ssh_default_kex,
            "configured_kex": configured_kex,
            "pq_hybrid_present": ssh_pq_present,
            "vyos_pq_kex_handler": vyos_pq_kex_handler,
        },
        "ipsec": {
            "strongswan_version": strongswan_ver,
            "ml_plugin_present": ml_plugin_present,
            "ml_plugin_enabled": ml_plugin_enabled,
            "vyos_hybrid_ke_template": vyos_hybrid_ke_template,
        },
        "tls": {
            "openssl_version": openssl_ver or libssl_ver,
            "default_group_hybrid": tls_default_hybrid,
            "configured_groups": configured_groups,
            "pq_hybrid_present": tls_pq_present,
        },
        "wireguard": {
            "wireguard_tools_version": wg_tools_ver,
            "psk_policy_present": wg_psk_policy_present,
        },
        "error_count": len(errors),
    }
    return inventory, errors


def _parse_dpkg_status(text: str) -> Dict[str, str]:
    installed: Dict[str, str] = {}
    for stanza in re.split(r"\n\s*\n", text.strip()):
        pkg = ver = status = None
        for line in stanza.splitlines():
            if line.startswith("Package: "):
                pkg = line.split(": ", 1)[1].strip()
            elif line.startswith("Version: "):
                ver = line.split(": ", 1)[1].strip()
            elif line.startswith("Status: "):
                status = line.split(": ", 1)[1].strip()
        if pkg and ver and status == "install ok installed":
            installed[pkg] = ver
    return installed


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rootfs-dir", type=Path, required=True)
    parser.add_argument("--rolling", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    dpkg_text = (args.rootfs_dir / "var/lib/dpkg/status").read_text(
        encoding="utf-8", errors="replace"
    )
    installed_pkgs = _parse_dpkg_status(dpkg_text)
    rootfs_files: Set[str] = set()
    for root, _dirs, files in os.walk(args.rootfs_dir):
        root_p = Path(root)
        for name in files:
            rootfs_files.add(str((root_p / name).relative_to(args.rootfs_dir)))

    inv, errors = build_crypto_inventory(
        installed_pkgs, rootfs_files, args.rootfs_dir, is_rolling=args.rolling
    )
    if args.json_out:
        args.json_out.write_text(json.dumps(inv, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    else:
        print(json.dumps(inv, indent=2, sort_keys=True))
    if errors:
        for err in errors:
            print(f"::error::{err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
